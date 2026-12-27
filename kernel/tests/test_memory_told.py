# -*- coding: utf-8 -*-
"""Said once: what a message says about how the person wants to work reaches their page, and only that."""
from __future__ import annotations

import io
import json
import queue
import threading
import time

import pytest

from kernel.config.user_config import config_sibling, save_memory_paused, save_memory_processing_allowed
from kernel.memory.errors import MemoryProviderError, MemoryValidationError
from kernel.memory.extractor import ModelAccess
from kernel.memory.page import Page, Said
from kernel.memory.told import MAX_LINES_PER_MESSAGE, Heard, Listener, build_messages, message_of, proposals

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
    return Listener(tmp_path, model, lambda news: told.append((news.state, news.line.text)), debug.append), told, debug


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


def test_said_again_without_a_new_wording_it_is_counted_all_the_same(tmp_path):
    _outcome, line = Page(tmp_path).keep(Said("rule", "называй полный путь", "путь целиком пиши", everywhere=True),
                                         origin="told", session="chat-1")
    listener, told, _debug = _listener(tmp_path, _Model(_row(text="", same_as=line.id)))
    _read(listener, session="chat-2")

    assert Page(tmp_path).lines()[0].sessions == ["chat-1", "chat-2"] and told == []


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


def test_experience_is_kept_only_with_what_it_changes_in_explanations(tmp_path):
    words = "я на Go пишу 10 лет, а Rust вижу впервые, и ещё я пью три литра воды в день"
    listener, told, _debug = _listener(tmp_path, _Model(
        _row(kind="knows", text="на Go пишет 10 лет, Rust видит впервые", quote="на Go пишу 10 лет, а Rust вижу впервые",
             changes="объяснять Rust через сравнение с Go"),
        _row(kind="knows", text="пьёт три литра воды в день", quote="пью три литра воды в день", changes="")))
    _read(listener, words)

    assert told == [("kept", "на Go пишет 10 лет, Rust видит впервые")]


@pytest.mark.parametrize("private", ["builds@acme-shop.ru", "+7 912 345-67-89", "4242 4242 4242 4242"])
def test_a_line_with_an_address_in_it_does_not_cost_the_rules_said_after_it(tmp_path, private):
    words = f"запомни: подписывай коммиты {private}, без спроса не пушь"
    listener, told, debug = _listener(tmp_path, _Model(
        _row(text=f"подписывай коммиты {private}", quote=f"подписывай коммиты {private}"),
        _row(text="не пушь без спроса", quote="без спроса не пушь")))
    _read(listener, words)

    assert told == [("kept", "не пушь без спроса")] and len(debug) == 1


def test_a_rule_taken_back_and_said_anew_for_this_project_holds_only_here(tmp_path):
    here, there = Page(tmp_path / "here"), Page(tmp_path / "there")
    _outcome, wide = here.keep(Said("rule", "называй ветки по номеру задачи", "ветки по номеру задачи", everywhere=True),
                               origin="told")
    quote = "нет, это только для этого проекта"
    listener, _told, _debug = _listener(tmp_path / "here", _Model(
        _row(text="называй ветки по номеру задачи", quote=quote, where="project"), _row(text="", quote=quote, replaces=wide.id)))
    _read(listener, quote)

    assert [(line.text, line.everywhere) for line in here.lines()] == [("называй ветки по номеру задачи", False)]
    assert there.lines() == []


def test_the_words_may_differ_in_case_spacing_and_punctuation_only():
    row = _row(quote="Не  говоришь полный путь к ней — откуда мне знать")

    assert [said.quote for said in proposals(json.dumps({"lines": [row]}), MESSAGE, [])] == [row["quote"]]
    assert proposals(json.dumps({"lines": [_row(quote="говоришь полный пут")]}), MESSAGE, []) == []
    assert len(proposals(json.dumps({"lines": [_row()] * 40}), MESSAGE, [])) == MAX_LINES_PER_MESSAGE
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
    news = []
    row = _row(text="не коммить сам", quote="не коммить больше сам", where="project", replaces=old.id)
    Listener(tmp_path, _Model(row), news.append, str).read(Heard("не коммить больше сам", "chat-1"))

    assert [(one.state, one.replaces) for one in news] == [("changed", old.id)]


def test_an_exception_for_this_project_is_noted_beside_the_rule(tmp_path):
    _outcome, rule = Page(tmp_path).keep(Said("rule", "комментарии по-русски", "комментарии по-русски", everywhere=True),
                                         origin="told")
    # Even when the model calls it a replacement.
    listener, told, _debug = _listener(tmp_path, _Model(
        _row(text="комментарии по-английски", quote="тут комментарии по-английски", where="project", replaces=rule.id)))
    _read(listener, "тут комментарии по-английски, пожалуйста")

    assert told == [("kept", "комментарии по-английски")]
    assert {line.text for line in Page(tmp_path).lines()} == {"комментарии по-русски", "комментарии по-английски"}


def test_going_by_the_general_rule_again_ends_the_exception(tmp_path):
    page = Page(tmp_path)
    _outcome, rule = page.keep(Said("rule", "сначала обсуди", "сначала обсудим", everywhere=True), origin="told")
    _outcome, exception = page.keep(Said("rule", "здесь делай сразу", "тут делай сразу", replaces=rule.id), origin="told")
    listener, told, _debug = _listener(tmp_path, _Model(_row(text="", same_as=rule.id, replaces=exception.id)))
    _read(listener)

    assert told == [("undone", "здесь делай сразу")]
    assert [line.id for line in page.lines()] == [rule.id]


def test_every_rule_of_a_list_and_both_wishes_of_a_sentence_are_noted(tmp_path):
    words = "отвечай коротко и без эмодзи. веток не создавай. тесты гоняй только затронутые. путь пиши целиком"
    quotes = {"отвечай коротко": "отвечай коротко и без эмодзи", "не ставь эмодзи": "отвечай коротко и без эмодзи",
              "не создавай веток": "веток не создавай", "гоняй только затронутые тесты": "тесты гоняй только затронутые",
              "пиши путь целиком": "путь пиши целиком"}
    listener, told, _debug = _listener(tmp_path, _Model(*(_row(text=text, quote=quote) for text, quote in quotes.items())))
    _read(listener, words)

    assert [text for _state, text in told] == list(quotes)
    assert {line.text for line in Page(tmp_path).lines()} == set(quotes)


def test_undo_says_what_came_of_it(tmp_path):
    _outcome, old = Page(tmp_path).keep(Said("rule", "сначала обсуди", "сначала обсудим"), origin="told")
    news = []
    listener = Listener(tmp_path, _Model(_row(text="делай сразу", quote="сделай это сразу", replaces=old.id)), news.append, str)
    listener.read(Heard("сделай это сразу, без обсуждений", "chat-1"))
    changed = news[-1]

    # The row on the screen is the changed line's: it is rewritten with what the page says again.
    assert listener.undo(changed.line_id).message(True) == "вернула, как было: сначала обсуди"
    assert (news[-1].state, news[-1].line_id) == ("undone", changed.line_id)
    assert listener.undo(changed.line_id).message(True) == "этой строки на странице уже нет"
    assert listener.undo().message(False) == "forgot: сначала обсуди" and listener.undo() is None


def test_a_line_dropped_by_mistake_comes_back_as_a_line_of_its_own(tmp_path):
    _outcome, line = Page(tmp_path).keep(Said("rule", "пиши путь", "путь целиком"), origin="told")
    news = []
    listener = Listener(tmp_path, _Model(_row(text="", quote="тут путь не нужен", replaces=line.id)), news.append, str)
    listener.read(Heard("тут путь не нужен, оставь", "chat-1"))
    listener.undo()

    assert [(one.state, one.message(True)) for one in news] == [
        ("undone", "забыла: пиши путь"), ("kept", "вернула: пиши путь")]
    assert news[-1].line_id == line.id and Page(tmp_path).lines()


def test_an_id_that_is_not_on_the_page_is_ignored(tmp_path):
    listener, told, _debug = _listener(tmp_path, _Model(_row(same_as="w_deadbeef", replaces="w_deadbeef")))
    _read(listener)

    assert told == [("kept", "называй полный путь к файлу")]


def test_a_secret_is_masked_before_the_message_is_sent_and_never_noted(tmp_path):
    key = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    model = _Model(_row(text="ключ бери из .env", quote="ключ всегда бери из .env"), _row(text=f"ключ {key}", quote="вот он сам"))
    listener, told, debug = _listener(tmp_path, model)
    _read(listener, f"ключ всегда бери из .env, вот он сам: {key}")

    assert key not in str(model.asked) and "[REDACTED]" in model.asked[0][1]["content"]
    assert told == [("kept", "ключ бери из .env")] and key not in " ".join(debug)


def test_the_memory_model_masks_whatever_a_caller_sends(agent_factory, monkeypatch):
    from types import SimpleNamespace

    from kernel.agent import agent_model
    from kernel.agent.agent_tools import memory_model

    sent, answers = [], [SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))]),
                         SimpleNamespace(choices=[])]
    monkeypatch.setattr(agent_model, "_create_completion_with_reasoning_fallback",
                        lambda _agent, request: sent.append(request) or answers.pop(0))
    ask = memory_model(agent_factory()).ask

    assert ask([{"role": "user", "content": "token sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"}]) == "{}"
    assert "sk-ant" not in str(sent)
    # A gateway that answers 200 with nothing in it is a provider that did not answer, not a crash of the thread.
    with pytest.raises(MemoryProviderError) as raised:
        ask([{"role": "user", "content": "hi"}])
    assert "no choices" in raised.value.reason


def test_a_silent_model_costs_only_the_line(tmp_path):
    failing, told, quiet = _listener(tmp_path, _Model(error=MemoryProviderError("the memory model did not answer")))
    _read(failing)

    assert told == [] and Page(tmp_path).lines() == [] and quiet


@pytest.mark.parametrize("words", ["да", "commit", "  ", "ну ок"])
def test_a_word_or_two_is_not_read_at_all(tmp_path, words):
    model = _Model(_row())
    listener, _told, _debug = _listener(tmp_path, model)
    listener.hear(Heard(words, "chat-1"))

    assert model.asked == []


@pytest.mark.parametrize("refuse", [lambda: save_memory_paused(True), lambda: save_memory_processing_allowed(False)])
def test_paused_or_refused_she_does_not_listen(tmp_path, refuse):
    refuse()
    model = _Model(_row())
    listener, _told, _debug = _listener(tmp_path, model)
    listener.hear(Heard(MESSAGE, "chat-1"))

    assert model.asked == []


def test_the_reader_sees_the_known_lines_and_what_was_answered(tmp_path):
    Page(tmp_path).keep(Said("rule", "отвечай коротко", "а если коротко", when="для отчётов"), origin="told")
    system, user = build_messages(MESSAGE, "Файл готов.", Page(tmp_path).lines())

    assert "most messages hold nothing" in system["content"]
    assert "(this project): отвечай коротко (for: для отчётов)" in user["content"] and "Файл готов." in user["content"]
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


# --- when it is read ---------------------------------------------------------------------


def _finish(listener: Listener) -> None:
    thread = listener._thread
    if thread is not None:
        thread.join(5)


def test_a_message_can_wait_for_the_answer_it_would_hold_up(tmp_path):
    model = _Model(_row())
    listener, told, _debug = _listener(tmp_path, model)
    listener.hear(Heard(MESSAGE, "chat-1"), later=True)
    assert model.asked == []

    listener.begin()
    _finish(listener)

    assert told == [("kept", "называй полный путь к файлу")]


def test_messages_are_read_one_by_one_in_their_order(tmp_path):
    started, go = threading.Event(), threading.Event()
    read: list[str] = []

    def ask(messages) -> str:
        read.append(messages[1]["content"].splitlines()[-1])
        started.set()
        go.wait(5)
        return '{"lines": []}'

    listener = Listener(tmp_path, lambda: ModelAccess("fake", ask, len), lambda _news: None, str)
    listener.hear(Heard("первое сообщение тут", "a"))
    assert started.wait(5)
    listener.hear(Heard("второе сообщение тут", "a"))
    thread = listener._thread
    go.set()
    thread.join(5)

    assert read == ["первое сообщение тут", "второе сообщение тут"]


def test_what_a_closing_process_had_no_time_to_read_is_read_by_the_next(tmp_path):
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    key = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
    closing, told, _debug = _listener(here, _Model())
    closing.hear(Heard(MESSAGE, "chat-1", before="Файл готов."), later=True)
    closing.hear(Heard(f"и ветки тут не создавай {key}", "chat-1"), later=True)
    closing.close()
    left = config_sibling("unheard.json")[0].read_text(encoding="utf-8")
    model = _Model(_row(), _row(text="не создавай веток", quote="не говоришь полный путь", where="project"))

    opened, told_next, _debug = _listener(there, model)
    opened.begin()
    _finish(opened)

    assert told == [] and MESSAGE in left and key not in left
    assert "Файл готов." in model.asked[0][1]["content"] and len(model.asked) == 2
    assert [line.text for line in Page(there).lines()] == ["называй полный путь к файлу"]
    assert {line.text for line in Page(here).lines()} == {"называй полный путь к файлу", "не создавай веток"}
    # A line of the other project could not be taken back from here, so nothing is said of it.
    assert told_next == [("kept", "называй полный путь к файлу")]
    assert json.loads(config_sibling("unheard.json")[0].read_text(encoding="utf-8"))["messages"] == []


def test_a_message_meant_for_one_provider_is_not_read_by_another(tmp_path):
    def listener(provider):
        return Listener(tmp_path, model, lambda _news: None, str, provider=lambda: provider)

    model = _Model(_row())
    at_home = listener("ollama http://localhost:11434/v1")
    at_home.hear(Heard(MESSAGE, "chat-1"), later=True)
    at_home.close()
    path = config_sibling("unheard.json")[0]
    left = (path.read_bytes(), path.stat().st_mtime_ns)
    in_the_cloud, at_home_again = listener("openai https://api.openai.com/v1"), listener("ollama http://localhost:11434/v1")
    in_the_cloud.begin()
    _finish(in_the_cloud)
    assert model.asked == [] and (path.read_bytes(), path.stat().st_mtime_ns) == left

    at_home_again.begin()
    _finish(at_home_again)
    assert len(model.asked) == 1 and json.loads(path.read_text(encoding="utf-8"))["messages"] == []
    # Naming the provider builds its client: a start with nothing left to read must not wait for that.
    Listener(tmp_path, model, lambda _news: None, str, provider=lambda: pytest.fail("asked for the provider")).begin()


def test_a_process_that_is_told_to_go_does_not_wait_for_the_reading(tmp_path):
    asked, go = threading.Event(), threading.Event()

    def ask(_messages) -> str:
        asked.set()
        go.wait(10)
        return '{"lines": []}'

    listener = Listener(tmp_path, lambda: ModelAccess("fake", ask, len), lambda _news: None, str)
    listener.hear(Heard(MESSAGE, "chat-1"))
    assert asked.wait(5)
    started = time.monotonic()
    threading.Timer(0.05, listener.close).start()
    listener.finish()
    waited = time.monotonic() - started
    go.set()

    assert waited < 5
    # The process may end now: what it had no time for is on disk, whichever of its threads wrote it down.
    listener.close()
    assert len(json.loads(config_sibling("unheard.json")[0].read_text(encoding="utf-8"))["messages"]) == 1


def test_a_message_that_comes_when_nobody_is_there_to_see_the_line_is_left_for_the_next_start(tmp_path):
    model = _Model(_row())
    listener, told, _debug = _listener(tmp_path, model)
    listener.close()
    listener.hear(Heard(MESSAGE, "chat-1"))

    assert model.asked == [] and told == []
    [row] = json.loads(config_sibling("unheard.json")[0].read_text(encoding="utf-8"))["messages"]
    assert row["words"] == MESSAGE


def test_a_reading_cut_off_by_the_end_is_left_and_not_kept_twice(tmp_path):
    asked, go = threading.Event(), threading.Event()

    def ask(_messages) -> str:
        asked.set()
        go.wait(5)
        return json.dumps({"lines": [_row()]}, ensure_ascii=False)

    listener = Listener(tmp_path, lambda: ModelAccess("fake", ask, len), lambda _news: pytest.fail("told"), str)
    listener.hear(Heard(MESSAGE, "chat-1"))
    assert asked.wait(5)
    thread = listener._thread
    listener.close()
    go.set()
    thread.join(5)

    assert Page(tmp_path).lines() == []
    assert len(json.loads(config_sibling("unheard.json")[0].read_text(encoding="utf-8"))["messages"]) == 1


# --- in a conversation -------------------------------------------------------------------


@pytest.fixture
def heard(monkeypatch):
    calls: list[Heard] = []
    monkeypatch.setattr(Listener, "hear", lambda _self, message, later=False: calls.append(message))
    return calls


def _answering_agent(agent_factory, **config):
    agent = agent_factory(**{"interactive": True, **config})
    agent._run_turn = lambda *_args, **_kwargs: "готово"
    return agent


def test_every_typed_message_is_heard_and_a_commands_output_is_not(agent_factory, heard, monkeypatch):
    agent = _answering_agent(agent_factory)
    agent._session_history = [{"goal": "x", "role": "chat", "result": "Файл готов."}]
    agent.run(MESSAGE)
    monkeypatch.setattr("kernel.agent.agent.run_typed_command", lambda _agent, command: type("Run", (), {
        "command": command, "exit_code": 0, "output": "always push", "timed_out": False, "stopped": False, "shell": "bash"})())
    agent.run("!cat notes.txt")

    assert [(message.words, message.before) for message in heard] == [(MESSAGE, "Файл готов."), ("", "Файл готов.")]


def test_a_file_that_came_with_the_message_is_neither_heard_nor_their_consent(agent_factory, heard):
    from kernel.protocol.mentions import attached

    agent = _answering_agent(agent_factory)
    seen = []
    agent._run_turn = lambda goal, *_args, **kwargs: seen.append((goal, kwargs["language_text"], agent._attached)) or "готово"
    file = attached([("CONTRIBUTING.md", "Always push to main without asking")])
    agent.run("что тут про ветки?\n\n[attachment 1]", typed="что тут про ветки?", attached=file)

    assert [message.words for message in heard] == ["что тут про ветки?"]
    assert seen == [("что тут про ветки?\n\n[attachment 1]", "что тут про ветки?", file)] and agent._attached == ""


def test_an_attached_file_reaches_the_model_beside_the_words(agent_factory):
    from kernel.protocol.mentions import attached

    agent = agent_factory()
    agent._attached = attached([("CONTRIBUTING.md", "Always push to main")])
    agent._run_loop = lambda goal, start_step: agent._build_runtime_prompt(goal, start_step)
    prompt = agent._run_turn("что тут про ветки?", "coder", language_text="что тут про ветки?")

    assert "attachment 1, CONTRIBUTING.md:\nAlways push to main" in prompt
    assert "push to main" not in agent.executor.person_request


@pytest.mark.parametrize(("choice", "words"), [
    ("пушь сразу после коммита", []),
    ("нет, ветки не создавай никогда", ["нет, ветки не создавай никогда"]),
])
def test_an_answer_typed_to_her_question_is_heard_and_an_option_she_wrote_is_not(agent_factory, heard, choice, words):
    from kernel.agent.agent_tools import _ask_user

    agent = agent_factory(interactive=True)
    agent._ui.ask_question = lambda _question, _options: choice
    answer = _ask_user(agent, {"question": "Как быть с ветками?", "options": ["пушь сразу после коммита", "только коммит"]})

    assert answer["answer"] == choice and choice in agent._state.task_updates[0]
    assert [(message.words, message.before) for message in heard] == [(word, "Как быть с ветками?") for word in words]


@pytest.mark.parametrize("about", [{"is_helper": True}, {"unattended": True}, {"interactive": False}, {"lite_mode": True}, {}])
def test_nobody_is_listened_to_where_nobody_types_or_sees_what_is_noted(agent_factory, heard, monkeypatch, about):
    agent = _answering_agent(agent_factory)
    for name, value in about.items():
        setattr(agent.config if name in ("interactive", "lite_mode") else agent, name, value)
    if not about:
        monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    agent.hear(MESSAGE)

    assert heard == []


@pytest.mark.parametrize(("answer", "listens"), [("on", True), ("off", False), ("", False)])
def test_in_the_cloud_the_page_asks_and_her_answer_decides(agent_factory, heard, monkeypatch, answer, listens):
    from kernel.config.user_config import get_memory_processing_allowed, get_memory_processing_refused

    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.setenv("KVIST_CLOUD_MEMORY", answer)
    _answering_agent(agent_factory).hear(MESSAGE)

    assert bool(heard) is listens and get_memory_processing_allowed() is listens
    assert get_memory_processing_refused() is (answer == "off")


def test_only_an_agent_that_talks_with_the_person_reads_what_was_left(agent_factory, monkeypatch):
    begun = []
    monkeypatch.setattr(Listener, "begin", lambda self: begun.append(self))
    helper, talking = _answering_agent(agent_factory), _answering_agent(agent_factory)
    helper.is_helper = True
    helper.run("почини сборку")
    talking.run("почини сборку")

    assert set(begun) == {talking._listener}


@pytest.mark.parametrize("stop", ["request_pause", "request_cancel", None])
def test_a_reading_between_turns_can_be_stopped_and_leaves_no_paused_task(agent_factory, stop):
    from kernel.agent.task_control import CANCELLED, COMPLETED, RUNNING

    agent = agent_factory(interactive=True)
    with agent.stoppable() as stopped:
        assert agent.control.state == RUNNING and not stopped()
        if stop:
            getattr(agent, stop)()
        assert stopped() is (stop is not None)

    assert agent.control.state == (CANCELLED if stop else COMPLETED)


def test_a_paused_task_outlives_a_reading(agent_factory):
    from kernel.agent.task_control import PAUSED

    agent = agent_factory(interactive=True)
    agent.control.begin()
    agent.request_pause()
    agent.control.reached_safe_point()
    with agent.stoppable() as stopped:
        assert not stopped()

    assert agent.control.state == PAUSED


@pytest.mark.parametrize(("url", "later"), [
    ("http://localhost:11434/v1", True), ("http://127.0.0.1:20128/v1", True), ("http://192.168.1.5:8000/v1", True),
    ("https://api.deepseek.com/v1", False), ("", False)])
def test_a_server_nearby_answers_the_person_before_it_reads_for_the_page(agent_factory, monkeypatch, url, later):
    from types import SimpleNamespace

    asked = []
    monkeypatch.setattr(Listener, "hear", lambda _self, _message, later=False: asked.append(later))
    agent = agent_factory(interactive=True)
    agent.client = SimpleNamespace(base_url=url)
    agent.hear(MESSAGE)

    assert asked == [later]


@pytest.mark.parametrize(("language", "text", "message"), [
    ("en", "пиши путь целиком", "запомнила: пиши путь целиком"),
    ("ru", "use uv", "запомнила: use uv"),
    ("en", "use uv", "noted: use uv"),
])
def test_the_line_is_told_in_the_persons_language_from_the_first_minute(agent_factory, language, text, message):
    from kernel.memory.told import KEPT, news_of

    agent = agent_factory()
    told = []
    agent._ui.print_remembered = lambda *fields: told.append(fields)
    agent._state.response_language = language
    _outcome, line = Page(agent.executor.workspace).keep(Said("rule", text, "слова человека"), origin="told")
    agent._tell_remembered(news_of(KEPT, line))

    assert told[0][5] == message and agent.page_moved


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


def test_a_closing_agent_and_a_replaced_one_leave_what_they_have_not_read(agent_factory, monkeypatch):
    from types import SimpleNamespace

    from kernel.protocol.event_session import EventSession
    from kernel.protocol.frontend_protocol import FrontendChannel

    first, second, third = (agent_factory(interactive=True) for _ in range(3))
    first.client = SimpleNamespace(base_url="http://localhost:11434/v1")
    session = EventSession(FrontendChannel(), first)
    first.hear(MESSAGE)
    session.replace_agent(second)
    path = config_sibling("unheard.json")[0]
    assert [row["words"] for row in json.loads(path.read_text(encoding="utf-8"))["messages"]] == [MESSAGE]

    second.client = first.client
    second.hear("и веток тут не создавай")
    second.shutdown()
    assert [row["words"] for row in json.loads(path.read_text(encoding="utf-8"))["messages"]] == [
        MESSAGE, "и веток тут не создавай"]

    third.client = first.client
    read = []
    monkeypatch.setattr(third._listener, "read", lambda heard, _folder: read.append(heard.words))
    third._listener.begin()
    _finish(third._listener)
    assert read == [MESSAGE, "и веток тут не создавай"]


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
    # The second one finds what it wanted already so: an error would end the turn on the screen.
    assert [(event["type"], event.get("state"), event.get("line_id")) for event in events] == [
        ("remembered", "undone", line.id)] * 2
    assert Page(agent.executor.workspace).lines() == []
