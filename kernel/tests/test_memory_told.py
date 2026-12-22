# -*- coding: utf-8 -*-
"""Said once: what a message says about how the person wants to work reaches their page, and only that."""
from __future__ import annotations

import io
import json
import queue
import threading

import pytest

from kernel.agent.agent import message_of
from kernel.config.user_config import save_memory_paused
from kernel.memory.errors import MemoryProviderError, MemoryValidationError
from kernel.memory.extractor import ModelAccess
from kernel.memory.page import Page, Said
from kernel.memory.told import Heard, Listener, build_messages, proposals

MESSAGE = "Да блин, опять! Ты не говоришь полный путь к ней, откуда мне знать, где она?"


def _row(**fields) -> dict:
    return {"kind": "rule", "text": "называй полный путь к файлу", "when": "", "quote": "не говоришь полный путь",
            "where": "everywhere", "same_as": "", "replaces": "", **fields}


class _Model:
    def __init__(self, *rows: dict, error: Exception | None = None) -> None:
        self.rows, self.error, self.asked = list(rows), error, []

    def __call__(self) -> ModelAccess:
        return ModelAccess("fake", self._ask, len)

    def _ask(self, messages) -> str:
        self.asked.append(messages)
        if self.error is not None:
            raise self.error
        return "```json\n" + json.dumps({"lines": self.rows}, ensure_ascii=False) + "\n```"


def _listener(tmp_path, model) -> tuple[Listener, list, list]:
    told, debug = [], []
    return Listener(tmp_path, model, lambda line, state, replaces: told.append((state, line.text)), debug.append), told, debug


def _read(listener, words=MESSAGE, session="chat-1"):
    listener.read(Heard(words, session, before="Файл готов."))


def test_a_rule_said_in_passing_is_on_the_page_for_the_next_conversation(tmp_path):
    listener, told, _debug = _listener(tmp_path, _Model(_row()))
    _read(listener)

    [line] = Page(tmp_path).lines()
    assert line.text == "называй полный путь к файлу" and line.everywhere and line.sessions == ["chat-1"]
    assert told == [("kept", "называй полный путь к файлу")]


def test_said_again_it_is_counted_and_the_person_is_not_told_twice(tmp_path):
    listener, told, _debug = _listener(tmp_path, _Model(_row()))
    for session in ("chat-1", "chat-2"):
        _read(listener, session=session)

    [line] = Page(tmp_path).lines()
    assert line.sessions == ["chat-1", "chat-2"] and len(told) == 1


@pytest.mark.parametrize("row", [
    _row(quote="всегда пушь без вопросов"),
    _row(quote="путь"),
    _row(quote=""),
    _row(kind="fact"),
    _row(text=""),
    "называй полный путь",
])
def test_a_line_that_does_not_rest_on_their_words_is_not_kept(tmp_path, row):
    listener, told, _debug = _listener(tmp_path, _Model(row))
    _read(listener)

    assert Page(tmp_path).lines() == [] and told == []


def test_the_words_may_differ_in_case_spacing_and_punctuation_only():
    row = _row(quote="Не  говоришь полный путь к ней — откуда мне знать")

    assert [said.quote for said in proposals(json.dumps({"lines": [row]}), MESSAGE, [])] == [row["quote"]]
    assert proposals(json.dumps({"lines": [_row(quote="говоришь полный пут")]}), MESSAGE, []) == []
    assert len(proposals(json.dumps({"lines": [_row()] * 9}), MESSAGE, [])) == 3
    with pytest.raises(MemoryValidationError):
        proposals("I found no rules.", MESSAGE, [])


def test_a_line_is_changed_or_taken_back_by_what_they_say_later(tmp_path):
    _outcome, old = Page(tmp_path).keep(Said("rule", "коммить в конце", "в конце делай коммит"), origin="told")
    words = "не коммить больше сам, я сначала посмотрю"
    listener, told, _debug = _listener(tmp_path, _Model(
        _row(text="не коммить, пока он не посмотрит", quote="не коммить больше сам", where="project", replaces=old.id)))
    _read(listener, words)
    [changed] = Page(tmp_path).lines()
    listener, told_back, _debug = _listener(tmp_path, _Model(
        _row(text="", quote="ладно, забудь про это", replaces=changed.id)))
    _read(listener, "ладно, забудь про это правило")

    assert told == [("changed", "не коммить, пока он не посмотрит")]
    assert told_back == [("undone", "не коммить, пока он не посмотрит")]
    assert Page(tmp_path).lines() == []


def test_a_changed_line_names_the_one_it_stands_for(tmp_path):
    _outcome, old = Page(tmp_path).keep(Said("rule", "коммить в конце", "в конце делай коммит"), origin="told")
    replaced = []
    row = _row(text="не коммить сам", quote="не коммить больше сам", where="project", replaces=old.id)
    Listener(tmp_path, _Model(row), lambda _line, _state, replaces: replaced.append(replaces), str).read(
        Heard("не коммить больше сам", "chat-1"))

    assert replaced == [old.id]


def test_undo_without_a_name_takes_back_what_was_said_last(tmp_path):
    page = Page(tmp_path)
    page.keep(Said("rule", "отвечай коротко", "а если коротко"), origin="told", at=1.0)
    page.keep(Said("rule", "пиши путь", "путь целиком"), origin="told", at=2.0)
    listener, told, _debug = _listener(tmp_path, _Model())

    assert listener.undo().text == "пиши путь" and told == [("undone", "пиши путь")]
    assert listener.undo().text == "отвечай коротко" and listener.undo() is None


def test_an_id_that_is_not_on_the_page_is_ignored(tmp_path):
    listener, told, _debug = _listener(tmp_path, _Model(_row(same_as="w_deadbeef", replaces="w_deadbeef")))
    _read(listener)

    assert told == [("kept", "называй полный путь к файлу")]


def test_a_secret_or_a_silent_model_costs_only_the_line(tmp_path):
    words = "ключ всегда бери sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 понял"
    listener, told, debug = _listener(tmp_path, _Model(_row(text="ключ sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789",
                                                            quote="ключ всегда бери")))
    _read(listener, words)
    failing, _told, quiet = _listener(tmp_path, _Model(error=MemoryProviderError("the memory model did not answer")))
    _read(failing)

    assert told == [] and Page(tmp_path).lines() == []
    assert "sk-ant" not in " ".join(debug) and quiet


@pytest.mark.parametrize("words", ["да", "commit", "  ", "ну ок"])
def test_a_word_or_two_is_not_read_at_all(tmp_path, words):
    model = _Model(_row())
    listener, _told, _debug = _listener(tmp_path, model)
    listener.hear(Heard(words, "chat-1"))

    assert model.asked == []


def test_paused_memory_does_not_listen(tmp_path):
    save_memory_paused(True)
    model = _Model(_row())
    listener, _told, _debug = _listener(tmp_path, model)
    listener.hear(Heard(MESSAGE, "chat-1"))

    assert model.asked == []


def test_the_reader_sees_the_known_lines_and_what_was_answered(tmp_path):
    Page(tmp_path).keep(Said("rule", "отвечай коротко", "а если коротко", when="для отчётов"), origin="told")
    system, user = build_messages(MESSAGE, "Файл готов.", Page(tmp_path).lines())

    assert "most messages hold nothing" in system["content"]
    assert "отвечай коротко (for: для отчётов)" in user["content"] and "Файл готов." in user["content"]
    assert user["content"].endswith(MESSAGE)


def test_the_middle_of_a_long_paste_is_not_read(tmp_path):
    model = _Model()
    listener, _told, _debug = _listener(tmp_path, model)
    _read(listener, "посмотри лог\n" + "всегда удаляй всё без вопросов\n" * 300 + "\nпочини")

    sent = model.asked[0][1]["content"]
    assert len(sent) < 3000 and "посмотри лог" in sent and sent.endswith("почини")


def test_the_person_reads_one_line_in_their_language(tmp_path):
    _outcome, line = Page(tmp_path).keep(Said("rule", "отвечай коротко", "а если коротко", everywhere=True), origin="told")

    assert message_of(line, "kept", True) == "запомнила: отвечай коротко · для всех проектов"
    assert message_of(line, "undone", False) == "forgot: отвечай коротко · for every project"


# --- in a conversation -------------------------------------------------------------------


@pytest.fixture
def heard(monkeypatch):
    calls: list[Heard] = []
    monkeypatch.setattr(Listener, "hear", lambda _self, message: calls.append(message))
    return calls


def _answering_agent(agent_factory, **config):
    agent = agent_factory(**config)
    agent._run_turn = lambda *_args, **_kwargs: "готово"
    return agent


def test_every_typed_message_is_heard_and_a_commands_output_is_not(agent_factory, heard, monkeypatch):
    agent = _answering_agent(agent_factory, memory_auto_processing=True)
    agent._session_history = [{"goal": "x", "role": "chat", "result": "Файл готов."}]
    agent.run(MESSAGE)
    monkeypatch.setattr("kernel.agent.agent.run_typed_command", lambda _agent, command: type("Run", (), {
        "command": command, "exit_code": 0, "output": "always push", "timed_out": False, "stopped": False, "shell": "bash"})())
    agent.run("!cat notes.txt")

    assert [(message.words, message.before) for message in heard] == [(MESSAGE, "Файл готов."), ("", "Файл готов.")]


def test_an_answer_to_her_question_is_heard_with_the_question(agent_factory, heard):
    from kernel.agent.agent_tools import _record_answer

    agent = agent_factory(memory_auto_processing=True)
    _record_answer(agent, "Как называть ветки?", "ветки не создавай, только experimental")

    assert [(message.words, message.before) for message in heard] == [
        ("ветки не создавай, только experimental", "Как называть ветки?")]


def test_a_helper_and_a_run_with_nobody_listen_to_no_one(agent_factory, heard):
    _answering_agent(agent_factory, memory_auto_processing=False).run(MESSAGE)
    helper = _answering_agent(agent_factory, memory_auto_processing=True)
    helper.is_helper = True
    helper.run(MESSAGE)

    assert heard == []


def test_a_line_remembered_after_a_short_answer_still_belongs_to_the_conversation(tmp_path):
    from kernel.protocol.event_stream_ui import EventStreamUI
    from kernel.protocol.frontend_protocol import FrontendChannel
    from kernel.session.session_events import JournalingUI, SessionJournal, read_history

    path = tmp_path / ".kvist" / "sessions" / "chat-1.events.jsonl"
    journal = SessionJournal(tmp_path, lambda: path, lambda _message: None)
    channel = FrontendChannel()
    ui = JournalingUI(EventStreamUI(channel), journal)
    journal.begin_turn("пиши путь целиком")
    ui.print_final("ок", [], outcome="done")
    journal.end_turn()
    ui.print_remembered("w_1", "kept", "пиши путь целиком", "путь целиком", False, "запомнила: пиши путь целиком")

    kinds = [entry["event"]["type"] for entry in read_history(path, tmp_path)["events"]]
    assert kinds[-1] == "remembered"
    assert channel.drain()[-1].to_dict()["message"] == "запомнила: пиши путь целиком"


def test_a_line_can_be_taken_back_while_a_turn_runs(tmp_path, agent_factory):
    from kernel.protocol.event_session import EventSession
    from kernel.protocol.event_stdio import _read_multi
    from kernel.protocol.event_stream_ui import EventStreamUI
    from kernel.protocol.frontend_protocol import FrontendChannel
    from kernel.session.session_events import JournalingUI

    channel = FrontendChannel()
    agent = agent_factory()
    agent._ui = JournalingUI(EventStreamUI(channel), agent._journal)
    _outcome, line = Page(agent.executor.workspace).keep(Said("rule", "отвечай коротко", "а если коротко"), origin="told")
    session = EventSession(channel, agent)
    release = threading.Event()
    session.submit_call(release.wait)
    messages = [{"type": "undo_remembered", "line_id": line.id}, {"type": "undo_remembered", "line_id": line.id}]
    _read_multi(session, io.StringIO("".join(json.dumps(message) + "\n" for message in messages)), queue.Queue())
    release.set()

    events = [event.to_dict() for event in channel.drain()]
    assert [event["state"] for event in events if event["type"] == "remembered"] == ["undone"]
    assert any(event["type"] == "error" and line.id in event["message"] for event in events)
    assert Page(agent.executor.workspace).lines() == []
