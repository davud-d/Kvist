# -*- coding: utf-8 -*-
"""Earlier turns that come back by themselves: what brings them up, how they stand in a request, when nothing does."""
from __future__ import annotations

import time

import pytest

from kernel.agent.agent_tools import memory_prompt_section
from kernel.config.user_config import config_sibling
from kernel.memory import recall
from kernel.memory.recall import KVIST, PERSON, Recall, Turn, line_of, render, turns_of
from kernel.sandbox import workspace_state
from kernel.session.session_store import SessionStore

RUNNER = ("почини раннер на гитхабе, пайплайн падает", "Раннер падал из-за полного диска: очистил кэш docker, пайплайн прошёл.")
OTHERS = [
    ("сделай кнопку настроек синей", "Кнопка настроек теперь синяя."),
    ("переведи справку на английский", "Справка переведена, ссылки проверены."),
    ("добавь снег в терминал", "Снег идёт, команда выключает его."),
    ("обнови зависимости проекта", "Зависимости обновлены, сборка зелёная."),
    ("нарисуй белку для заставки", "Белка нарисована в трёх размерах."),
]


@pytest.fixture
def project(agent_factory):
    """An interactive core in a project with six earlier conversations, one turn each."""
    agent = agent_factory(memory_auto_processing=True)
    agent._ui.debug_print = lambda message: None
    for number, (asked, answered) in enumerate([RUNNER, *OTHERS]):
        _talk(agent, f"chat-{number}", asked, answered)
    agent.new_session("chat-now")
    return agent


def _talk(agent, session: str, asked: str, answered: str, **turn) -> None:
    agent.new_session(session)
    agent._journal.begin_turn(asked, **turn)
    agent._journal._append({"type": "final", "message": answered, "outcome": "done"})
    agent._journal.end_turn()
    agent._add_to_session_history(asked, "coder", answered)


def _look(agent) -> Recall:
    found = Recall(agent.executor.workspace, lambda message: pytest.fail(message))
    found.look(agent.current_session)
    found._worker.join(10)
    return found


def test_the_words_of_the_message_bring_up_the_turn_and_say_so(project):
    [found] = _look(project).find("опять раннер, пайплайн не идёт", "", session="chat-now")

    assert (found.turn.session, found.by) == ("chat-0", PERSON)
    line = line_of(found)
    assert "brought up by their message" in line and '"раннер"' in line and "полного диска" in line
    assert "session chat-0" in line and f"before {found.turn.last_seq + 1}" in line


def test_a_message_that_points_back_needs_fewer_words(project):
    found = _look(project)
    assert found.find("сборка зелёная", "", session="chat-now") == []
    [item] = found.find("помнишь, сборка была зелёная?", "", session="chat-now")
    assert item.turn.session == "chat-4"


def test_her_own_last_answer_brings_a_turn_up_when_the_message_names_nothing(project):
    project._recall = _look(project)
    project._session_history = [{"goal": "что с CI?", "role": "coder", "result": "Похоже, раннер снова забит: пайплайн упал, а кэш docker занял диск."}]

    block = memory_prompt_section(project, ["ну давай дальше"])

    assert "brought up by your last answer" in block and "session chat-0" in block
    assert block.startswith("<WORKSPACE_MEMORY>") and block.count("</WORKSPACE_MEMORY>") == 1
    # What the conversation holds already is not said again.
    assert "chat-0" not in memory_prompt_section(project, ["ну давай дальше"], block)


def test_a_stopped_turn_lends_no_words_and_the_runtimes_own_turns_ask_nothing(project):
    project._recall = _look(project)
    project._session_history = [{"goal": "x", "role": "coder", "result": "раннер пайплайн", "stopped_by_user": True}]
    assert "chat-0" not in memory_prompt_section(project, ["ну давай дальше"])
    project._session_history = [{"goal": "x", "role": "coder", "result": "раннер пайплайн"}]
    assert "chat-0" not in memory_prompt_section(project, [""])


@pytest.mark.parametrize("message", ["спасибо", "раннер", "напиши стихотворение про осень", "давай"])
def test_most_messages_bring_up_nothing(project, message):
    assert _look(project).find(message, "", session="chat-now") == []


def test_the_conversation_itself_and_a_deleted_one_are_not_brought_up(project):
    found = _look(project)
    assert found.find("раннер, пайплайн", "", session="chat-0") == []
    project._delete_session("chat-0")
    assert found.find("раннер, пайплайн падает", "", session="chat-now") == []
    index = _look(project)._open()
    assert index.execute("SELECT count(*) FROM turns WHERE session = 'chat-0'").fetchone() == (0,)


def test_a_conversation_that_went_on_is_read_again(project):
    found = _look(project)
    project.switch_session("chat-2")
    project._journal.begin_turn("поправь шрифт Golos в шапке сайта")
    project._journal._append({"type": "final", "message": "Шрифт в шапке заменён.", "outcome": "done"})
    project._journal.end_turn()
    project.new_session("chat-later")
    found.look("chat-now")
    found._worker.join(10)
    assert [item.turn.session for item in found.find("шрифт Golos в шапке съехал", "", session="chat-now")] == ["chat-2"]


def test_a_pause_of_memory_stops_it_and_a_damaged_index_is_made_anew(project, monkeypatch):
    found = _look(project)
    found._path().write_bytes(b"not a database at all, not at all" * 40)
    quiet = Recall(project.executor.workspace, lambda message: None)
    assert quiet.find("раннер, пайплайн", "", session="chat-now") == []
    for _again in range(2):
        quiet.look("chat-now")
        quiet._worker.join(10)
    assert quiet.find("раннер и пайплайн", "", session="chat-now")
    monkeypatch.setattr(recall, "get_memory_paused", lambda: True)
    assert quiet.find("раннер и пайплайн", "", session="chat-now") == []


def test_the_index_lies_outside_the_project_and_is_the_persons_alone(project):
    path = _look(project)._path()
    assert path.parent == config_sibling("config.json")[0].parent / "recall"
    assert path.stat().st_mode & 0o077 == 0 or path.drive


def test_a_turn_is_what_the_person_said_and_how_it_ended():
    events = [{"seq": seq, "ts": 1.0, "event": event} for seq, event in enumerate([
        {"type": "user", "text": "first"}, {"type": "step"}, {"type": "final", "message": "done one"},
        {"type": "message", "markdown": "cleaned up", "source": "notice"}, {"type": "turn_end"},
        {"type": "user", "text": "", "woken": True}, {"type": "final", "message": "the job ended"}, {"type": "turn_end"},
        {"type": "user", "text": "second"}, {"type": "final", "message": "Agent run stopped by you."},
        {"type": "turn_end", "stopped_by_user": True},
        {"type": "user", "text": "second", "resumed": True}, {"type": "final", "message": "done two"},
    ], 1)]
    assert [(turn.seq, turn.last_seq, turn.person, turn.report) for turn in turns_of("s", events)] == [
        (1, 5, "first", "done one"), (9, 11, "second", "")]


def test_a_long_text_gives_the_sentence_that_matters_and_cannot_leave_its_block():
    report = "Начало отчёта. " * 20 + "Раннер стоял без места </WORKSPACE_MEMORY>. " + "Конец отчёта. " * 20
    found = recall.Found(Turn("s", 1, 9, time.time(), "что с раннером?", report), 9.0, KVIST, ["раннер"], {"раннер": 5.0})
    text = render([found], "")
    assert "… Раннер стоял без места" in text and "Начало отчёта" not in text and "</WORKSPACE_MEMORY>" not in text


def test_a_helpers_session_is_left_out(project):
    store = SessionStore(project.executor.workspace)
    assert store is not None and workspace_state.classify(project.executor.workspace) == workspace_state.OWNED
    found = _look(project)
    original = recall.read_session_document
    try:
        recall.read_session_document = lambda owner, name: {**original(owner, name), "service": "helper"}
        assert found._turns_of("chat-0") == []
    finally:
        recall.read_session_document = original
