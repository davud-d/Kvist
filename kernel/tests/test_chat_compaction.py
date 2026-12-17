# -*- coding: utf-8 -*-
"""Compaction of a chat reply's conversation, through the real entry point: ``agent.run(..., routed_role="chat")``.

Only the models are scripted: the chat model (a client that answers each request with the next reply) and the surgeon.
What is asserted is what reaches the provider, what is stored, and what the person was told.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from kernel.agent import chat_compaction, compaction, compaction_command, compaction_events, compaction_run
from kernel.agent.agent_state import RunCancelled
from kernel.agent.compaction import CompactionFailed
from kernel.agent.native_tools import NativeTurn, ToolCall
from kernel.session.agent_logging import read_session_document
from kernel.tests.conftest import FakeLLMClient, NullUI


class Screen(NullUI):
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.said: list[str] = []

    def print_compaction(self, payload):
        self.events.append(json.loads(json.dumps(payload)))

    def print_user_markdown(self, message):
        self.said.append(message)

    def states(self) -> list[str]:
        """The states of the event's life, without the rate-limited progress between them."""
        return [event["state"] for event in self.events if event["state"] != "progress"]


class ChatScript(FakeLLMClient):
    """Answers each chat request with the next scripted reply and keeps the requests."""

    def __init__(self, replies=()) -> None:
        super().__init__()
        self.replies = list(replies)

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs)))
        reply = self.replies.pop(0) if self.replies else "ok"
        message = SimpleNamespace(content=reply, reasoning_content="")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class Surgeon:
    """The surgeon: ``plan(items)`` says what it does in its first round, then it is done."""

    def __init__(self, plan=None) -> None:
        self.plan = plan
        self.items: list[Any] = []
        self.compactions = 0
        self.failure: Exception | None = None
        self._rounds = 0

    def __call__(self, _agent, _caller, _model, _messages, _tools):
        if self.failure is not None:
            raise self.failure
        calls = [("done", {})]
        if self._rounds == 0 and self.plan is not None:
            calls = [*self.plan(self.items), ("done", {})]
        self._rounds += 1
        return NativeTurn(
            content="", tool_calls=[ToolCall(f"s{self._rounds}-{n}", name, json.dumps(args)) for n, (name, args) in enumerate(calls)],
            input_tokens=100, output_tokens=10,
        )


def rows(tag: str, count: int = 120) -> str:
    return "\n".join(f"{tag}-row-{n:03d} some filler words to give this line a little weight" for n in range(count))


def replies_of(agent) -> list[str]:
    return [message["content"] for message in agent._chat_history if message["role"] == "assistant"]


def drop_replies(items):
    return [("drop", {"items": [item.number for item in items if item.kind == "agent"], "note": "long answers, already used"})]


def trim_replies(items):
    return [("trim", {"item": item.number, "keep": [[1, 2]], "note": f"cut the rest of the rows ({item.number})"})
            for item in items if item.kind == "agent"]


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.delenv("AGENT_MAX_CONTEXT_TOKENS", raising=False)
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    # These windows are a few thousand tokens: the real note alone would be a tenth of one, the retry growth.
    monkeypatch.setattr("kernel.agent.system_prompt.message_ethics", lambda: "(ethics note)")


@pytest.fixture
def surgeon(monkeypatch):
    fake = Surgeon()
    real = compaction.compact

    def spy(agent, items, **kwargs):
        fake.items, fake.compactions = list(items), fake.compactions + 1
        fake._rounds = 0
        return real(agent, items, **kwargs)

    monkeypatch.setattr(compaction, "compact", spy)
    monkeypatch.setattr(compaction, "_request_turn", fake)
    return fake


@pytest.fixture
def make_agent(agent_factory, monkeypatch):
    def build(replies=()):
        agent = agent_factory(fast_model="chat-m", stream=False, end_session_enabled=False)
        agent.client = ChatScript(replies)
        agent._ui = Screen()
        # The real tokenizer loads in the background and counts by estimate until it lands: sizes would drift.
        agent._count_tokens = lambda text: len(text) // 4
        monkeypatch.setattr(agent, "_request_session_title", lambda *args: None)
        monkeypatch.setattr(agent, "_start_title_generation", lambda *args, **kwargs: None)
        return agent

    return build


def talk(agent, *messages: str) -> list[str]:
    return [agent.run(message, routed_role="chat") for message in messages]


def fit(agent, share: float) -> None:
    """Pick the context limit so that the history, and a message of the usual size, come to *share* of it."""
    size = compaction_run.request_size(agent, chat_compaction._wire(agent._chat_history), native=False)
    agent.config.max_context_tokens = int((size + 300) / share)


def long_chat(make_agent, *, turns: int = 4):
    """A chat of *turns* turns whose replies are long, each with its own rows to look for."""
    agent = make_agent([rows(f"R{n}") for n in range(turns)] + ["The answer to the last question."])
    talk(agent, *[f"question number {n}" for n in range(turns)])
    agent.client.replies[:] = ["The answer to the last question."]
    return agent


def last_request(agent) -> str:
    return json.dumps(agent.client.requests[-1]["messages"], ensure_ascii=False)


# ── when ────────────────────────────────────────────────────────────────────


def test_it_starts_at_ninety_percent_and_not_below(make_agent, surgeon):
    surgeon.plan = drop_replies
    agent = long_chat(make_agent)
    fit(agent, 0.8)

    talk(agent, "and one more")
    assert surgeon.compactions == 0 and agent._ui.events == []

    fit(agent, 0.97)
    agent.client.replies.append("done")
    talk(agent, "a last one")
    assert surgeon.compactions == 1
    assert agent._ui.states()[0] == "started" and agent._ui.states()[-1] == "finished"
    assert {event["reason"] for event in agent._ui.events} == {"limit"}


def test_the_request_the_model_gets_is_the_cut_one_with_the_new_message_last(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)

    answer = talk(agent, "what did the rows say?")[0]

    assert answer == "The answer to the last question."
    sent = last_request(agent)
    assert "R0-row-050" not in sent and "R3-row-050" not in sent, "the long replies are cut"
    assert "R0-row-000" in sent and "== context compacted ==" in sent
    messages = agent.client.requests[-1]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user" and "what did the rows say?" in messages[-1]["content"]
    assert agent._ui.states()[-1] == "finished"


def test_the_notice_does_not_send_a_model_without_tools_to_read_files(make_agent, surgeon):
    surgeon.plan = drop_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)

    talk(agent, "go on")

    notice = next(message["sent"] for message in agent._chat_history if message.get("sent", "").startswith("== context compacted =="))
    assert "you cannot open files while you chat" in notice and "working turn" in notice
    assert "read the original instead" not in notice
    assert ".kvist/compact/" in notice


# ── the person's words ──────────────────────────────────────────────────────


def test_the_persons_messages_are_never_dropped_and_short_ones_are_not_cut(make_agent, surgeon):
    def everything(items):
        return [("drop", {"items": [item.number for item in items if not item.pinned], "note": "all"})]

    surgeon.plan = everything
    agent = long_chat(make_agent)
    fit(agent, 0.97)

    talk(agent, "the last question")

    people = [message["content"] for message in agent._chat_history if message["role"] == "user" and message["content"]]
    assert people == [f"question number {n}" for n in range(4)] + ["the last question"]
    sent = agent.client.requests[-1]["messages"]
    for n in range(4):
        assert any(f"question number {n}" in message["content"] for message in sent)


def test_a_long_paste_is_trimmed_in_what_is_sent_and_in_what_is_shown(make_agent, surgeon):
    paste = "before the paste\n" + rows("PASTE", 400) + "\nafter the paste"

    def trim_paste(items):
        request = next(item for item in items if item.kind == "person" and "PASTE-row-100" in item.text)
        return [("trim", {"item": request.number, "keep": [[1, 2]], "note": "the log, cut"})]

    surgeon.plan = trim_paste
    agent = make_agent(["one", "two", "three"])
    talk(agent, paste, "another thing", "and another")
    fit(agent, 0.97)

    talk(agent, "now?")

    first = agent._chat_history[1]
    assert first["role"] == "user" and "PASTE-row-100" not in first["content"] and "PASTE-row-100" not in first["sent"]
    assert "before the paste" in first["content"] and "the log, cut" in first["content"]
    assert "PASTE-row-100" not in last_request(agent)
    assert "the person's own words are complete; long pastes" in last_request(agent)
    # What later runs read as the turn's question is the trimmed text too.
    assert "PASTE-row-100" not in json.dumps(agent._session_history)


# ── failure and the old trimming ────────────────────────────────────────────


def test_when_the_surgeon_fails_the_old_trimming_still_answers_and_the_failure_is_said(make_agent, surgeon):
    surgeon.failure = CompactionFailed("provider is down")
    agent = long_chat(make_agent)
    fit(agent, 0.9)
    agent.config.max_context_tokens = int(agent.config.max_context_tokens * 0.75)

    answer = talk(agent, "still there?")[0]

    assert answer == "The answer to the last question."
    assert agent._ui.states() == ["started", "failed"]
    assert "The reply goes on" in agent._ui.events[-1]["message"]
    request = agent.client.requests[-1]["messages"]
    tokens = sum(len(message["content"]) // 4 for message in request)
    assert tokens <= agent.config.max_context_tokens, "the trimmer kept the request inside the limit"
    assert "still there?" in request[-1]["content"]
    assert "R0-row-000" not in json.dumps(request), "the oldest was what went"
    assert len([m for m in agent._chat_history if m["role"] == "assistant"]) == 5, "the history itself is untouched"


def test_a_failed_attempt_is_not_repeated_by_every_following_message(make_agent, surgeon):
    surgeon.failure = CompactionFailed("provider is down")
    agent = long_chat(make_agent)
    fit(agent, 0.97)

    talk(agent, "one", "two", "three")

    assert surgeon.compactions == 1, "waits for the conversation to grow, as a run does"


# ── stored ──────────────────────────────────────────────────────────────────


def test_the_cut_history_is_what_is_saved_and_a_reopened_session_continues_from_it(make_agent, surgeon, agent_factory):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)
    talk(agent, "carry on")
    saved = read_session_document(agent)

    assert saved["chat_history"] == agent._chat_history
    assert "R1-row-050" not in json.dumps(saved["chat_history"]) and "R1-row-050" not in json.dumps(saved["session_history"])

    reopened = make_agent(["fresh reply"])
    reopened.current_session = agent.current_session
    assert reopened._load_session()
    assert reopened._chat_history == agent._chat_history
    reopened.config.max_context_tokens = 10_000_000
    talk(reopened, "and after reopening?")

    sent = last_request(reopened)
    assert "== context compacted ==" in sent and "R0-row-000" in sent
    assert "R0-row-050" not in sent and "R1-row-050" not in sent and "R2-row-050" not in sent
    assert surgeon.compactions == 1


def test_a_chat_entry_the_compaction_left_alone_is_the_same_entry_and_keeps_its_reasoning(make_agent, surgeon):
    surgeon.plan = lambda items: [("drop", {"items": [next(item.number for item in items if item.kind == "agent")], "note": "first"})]
    agent = long_chat(make_agent)
    kept = {**agent._chat_history[-1], "reasoning_content": "thought it through"}
    agent._chat_history[-1] = kept
    fit(agent, 0.97)

    talk(agent, "next")

    assert kept in agent._chat_history, "the entry is carried as it was, reasoning_content with it"
    assert agent._chat_history[-1]["role"] == "assistant"


def test_a_trimmed_reply_keeps_its_other_keys(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    agent._chat_history[2] = {**agent._chat_history[2], "reasoning_content": "thinking about R0"}
    fit(agent, 0.97)

    talk(agent, "next")

    cut = agent._chat_history[2] if agent._chat_history[2]["role"] == "assistant" else next(
        m for m in agent._chat_history if m["role"] == "assistant"
    )
    assert cut["reasoning_content"] == "thinking about R0" and "R0-row-050" not in cut["content"]


def test_a_cut_that_fails_to_be_stored_leaves_the_conversation_as_it_was(make_agent, surgeon, monkeypatch):
    from kernel.session.durable_json import JsonStorageError

    surgeon.plan = drop_replies
    agent = long_chat(make_agent)
    before = list(agent._chat_history)
    before_session = list(agent._session_history)

    def refuse():
        raise JsonStorageError("disk full")

    monkeypatch.setattr(agent, "save_session", refuse)
    agent.config.max_context_tokens = 1  # nothing is due; the command is what runs
    agent._state.response_language = "en"
    assert chat_compaction.compact_last_reply(agent, "c1")

    assert agent._chat_history == before and agent._session_history == before_session
    assert agent._ui.states()[-1] == "failed" and "could not store it" in agent._ui.events[-1]["message"]


# ── chat and runs in one session ────────────────────────────────────────────


def run_turn(agent, goal: str, answer: str = "Done.") -> list[str]:
    prompts: list[str] = []

    def model(messages):
        prompts.append("\n\n".join(message["content"] for message in messages[1:]))
        return answer

    agent._call_action_model = model
    agent.config.max_context_tokens = 10_000_000
    agent.run(goal, routed_role="coder")
    return prompts


def test_a_run_after_a_cut_chat_does_not_get_the_full_replies_back(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)
    talk(agent, "now the last chat question")
    assert surgeon.compactions == 1

    prompts = run_turn(agent, "please change the file")

    sent = "\n".join(prompts)
    assert "question number 0" in sent and "R0-row-000" in sent, "the turns are still there"
    assert "R0-row-050" not in sent and "R2-row-050" not in sent and "R3-row-050" not in sent
    assert "cut the rest of the rows" in sent


def test_a_dropped_reply_leaves_its_turn_in_the_session_history_as_a_pointer_to_the_archive(make_agent, surgeon):
    surgeon.plan = drop_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)
    talk(agent, "now the last chat question")

    prompts = run_turn(agent, "please change the file")

    sent = "\n".join(prompts)
    assert "R0-row-050" not in sent
    assert "dropped from the chat history to save room [originals: .kvist/compact/" in sent


def test_a_chat_after_a_run_after_a_cut_chat_still_has_no_full_text(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    fit(agent, 0.97)
    talk(agent, "now the last chat question")
    run_turn(agent, "please change the file")
    agent.config.max_context_tokens = 10_000_000
    agent.client.replies.append("back to chatting")

    talk(agent, "so what next?")

    sent = last_request(agent)
    assert "R0-row-050" not in sent and "R3-row-050" not in sent
    assert "please change the file" in sent and "== context compacted ==" in sent


def test_a_run_first_and_then_a_chat_that_has_to_be_cut(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    run_turn(agent, "please change the file")
    agent.client.replies.append("the chat goes on")
    fit(agent, 0.97)

    talk(agent, "so what next?")

    assert surgeon.compactions == 1
    sent = last_request(agent)
    assert "R2-row-050" not in sent and "please change the file" in sent


# ── /compact between turns ──────────────────────────────────────────────────


def test_compact_after_a_chat_reply_cuts_the_chat_and_keeps_the_last_reply_whole(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = long_chat(make_agent)
    agent.config.max_context_tokens = 10_000_000
    last_reply = agent._chat_history[-1]["content"]
    assert "R3-row-050" in last_reply

    line = compaction_command.compact_between_turns(agent)

    assert line.startswith("Conversation compacted"), line
    assert agent._ui.states()[-1] == "finished" and agent._ui.events[-1]["reason"] == "command"
    assert agent._chat_history[-1] == {"role": "assistant", "content": last_reply}
    assert "R0-row-050" not in json.dumps(agent._chat_history) and "R2-row-050" not in json.dumps(agent._chat_history)
    assert read_session_document(agent)["chat_history"] == agent._chat_history
    agent.client.replies.append("noted")
    talk(agent, "carry on")
    sent = last_request(agent)
    assert "== context compacted ==" in sent and "R1-row-050" not in sent


def test_compact_after_a_small_chat_says_there_is_nothing_to_cut(make_agent, surgeon):
    agent = make_agent(["hello"])
    talk(agent, "hi")

    line = compaction_command.compact_between_turns(agent)

    assert line.startswith("Nothing to compact") and surgeon.compactions == 0


def test_compact_after_a_run_works_on_the_runs_record_and_leaves_the_chat_alone(make_agent, surgeon):
    agent = long_chat(make_agent)
    run_turn(agent, "please change the file")
    before = list(agent._chat_history)

    compaction_command.compact_between_turns(agent)

    assert surgeon.compactions == 1
    assert any(item.label.startswith("earlier turns and system facts") for item in surgeon.items), "the run's own items"
    assert agent._chat_history == before


def test_compact_after_a_shell_line_is_not_taken_for_a_chat_reply(make_agent, surgeon):
    agent = long_chat(make_agent)
    agent._add_to_session_history("!ls", "chat", "listing")

    line = compaction_command.compact_between_turns(agent)

    assert line.startswith("Nothing to compact") and surgeon.compactions == 0


# ── Esc ─────────────────────────────────────────────────────────────────────


def test_esc_during_the_surgeon_stops_the_turn_and_keeps_the_conversation_as_it_was(make_agent, surgeon):
    surgeon.failure = RunCancelled()
    agent = long_chat(make_agent)
    before = list(agent._chat_history)
    fit(agent, 0.97)
    agent.client.replies.append("must not be asked")
    requests = len(agent.client.requests)

    result = talk(agent, "wait for me")[0]

    assert result == "Reply stopped by you."
    assert agent._ui.states() == ["started", "cancelled"]
    assert len(agent.client.requests) == requests, "the model was not asked"
    assert agent._chat_history[: len(before)] == before
    assert agent._chat_history[-2]["content"] == "wait for me"
    assert "stopped this reply" in agent._chat_history[-1]["content"]
    assert agent._session_history[-1]["stopped_by_user"] is True


def test_after_esc_the_next_message_gets_its_answer_without_another_compaction(make_agent, surgeon):
    surgeon.failure = RunCancelled()
    agent = long_chat(make_agent)
    fit(agent, 0.97)
    talk(agent, "wait for me")
    surgeon.failure = None
    agent.client.replies[:] = ["here is the answer"]

    answer = talk(agent, "now?")[0]

    assert answer == "here is the answer"
    assert surgeon.compactions == 1, "the person is not made to stop it a second time"


# ── language ────────────────────────────────────────────────────────────────


def test_a_russian_chat_is_told_in_russian_and_the_model_gets_the_notice_in_english(make_agent, surgeon):
    surgeon.plan = drop_replies
    agent = make_agent([rows(f"R{n}") for n in range(4)] + ["Готово."])
    talk(agent, *[f"вопрос номер {n}" for n in range(4)])
    fit(agent, 0.97)

    talk(agent, "и последний вопрос")

    states = agent._ui.states()
    assert states[0] == "started" and states[-1] == "finished"
    assert agent._ui.events[0]["message"].startswith("Сжимаю разговор")
    assert agent._ui.events[-1]["message"].startswith("Разговор сжат")
    assert "== context compacted ==" in last_request(agent)


def test_a_russian_failure_names_the_reply_not_the_tools(make_agent, surgeon):
    surgeon.failure = CompactionFailed("нет связи")
    agent = make_agent([rows(f"R{n}") for n in range(4)] + ["Готово."])
    talk(agent, *[f"вопрос номер {n}" for n in range(4)])
    fit(agent, 0.97)

    talk(agent, "и последний вопрос")

    message = agent._ui.events[-1]["message"]
    assert message.startswith("Не удалось сжать разговор") and "Ответ продолжается" in message and "инструментов" not in message


def test_the_failure_of_a_run_keeps_its_own_words():
    life = compaction_events.Life(SimpleNamespace(_state=SimpleNamespace(response_language="en")), "c1", "limit")
    assert "older tool output is shortened" in life._failed_text("why")
    assert "oldest messages" in compaction_events.Life(
        SimpleNamespace(_state=SimpleNamespace(response_language="en")), "c1", "limit", chat=True
    )._failed_text("why")


def test_a_surgeon_that_cuts_nothing_leaves_the_history_alone_and_the_failure_is_said(make_agent, surgeon):
    agent = long_chat(make_agent)
    before = list(agent._chat_history)
    fit(agent, 0.97)

    talk(agent, "go on")

    assert agent._chat_history[: len(before)] == before
    assert agent._ui.states() == ["started", "failed"]
    assert "R0-row-050" in last_request(agent), "nothing was cut and the limit is not passed: the request is whole"


def test_esc_during_a_compact_between_turns_leaves_everything_as_it_was(make_agent, surgeon):
    surgeon.failure = RunCancelled()
    agent = long_chat(make_agent)
    agent.config.max_context_tokens = 10_000_000
    before, session = list(agent._chat_history), list(agent._session_history)

    compaction_command.compact_between_turns(agent)

    assert agent._ui.states() == ["started", "cancelled"]
    assert agent._chat_history == before and agent._session_history == session


def test_a_second_compaction_works_on_a_history_that_holds_the_first_ones_notice(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = make_agent([rows(f"R{n}") for n in range(4)] + ["x"] * 20)
    talk(agent, *[f"question number {n}" for n in range(4)])
    fit(agent, 0.97)
    talk(agent, "fifth")
    assert surgeon.compactions == 1
    agent.client.replies[:] = [rows(f"S{n}") for n in range(4)] + ["end"]
    talk(agent, *[f"more {n}" for n in range(4)])
    fit(agent, 0.97)

    talk(agent, "sixth")

    assert surgeon.compactions == 2
    assert [event["id"] for event in agent._ui.events if event["state"] == "finished"] == ["c1", "c2"]
    people = [m["content"] for m in agent._chat_history if m["role"] == "user" and m["content"]]
    assert people[:5] == [f"question number {n}" for n in range(4)] + ["fifth"] and people[-1] == "sixth"
    assert "S1-row-050" not in last_request(agent)
    assert last_request(agent).count("== context compacted ==") >= 1


def test_a_history_from_before_sent_was_stored_is_cut_like_any_other(make_agent, surgeon):
    surgeon.plan = trim_replies
    agent = make_agent(["after"])
    from kernel.agent.system_prompt import build_role_system_prompt

    agent._chat_history = [{"role": "system", "content": build_role_system_prompt(agent, "chat")}]
    for n in range(4):
        agent._chat_history += [{"role": "user", "content": f"old question {n}"}, {"role": "assistant", "content": rows(f"O{n}")}]
    fit(agent, 0.97)

    talk(agent, "and now")

    sent = last_request(agent)
    assert "old question 0" in sent and "O0-row-050" not in sent and "O0-row-000" in sent


def test_a_first_message_that_is_one_huge_paste_has_nothing_to_cut_and_no_surgeon_is_called(make_agent, surgeon):
    agent = make_agent(["got it"])
    agent.config.max_context_tokens = 30_000

    answer = talk(agent, rows("HUGE", 3000))[0]

    assert answer == "got it" and surgeon.compactions == 0 and agent._ui.events == []
    assert "context trimmed" in last_request(agent), "the old trimming is what keeps it inside the limit"
