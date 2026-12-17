# -*- coding: utf-8 -*-
"""Compaction in the run loop: when it starts, what the run does with the result, and what happens when it fails."""
from __future__ import annotations

import json
from typing import Any

import pytest

from kernel.agent import agent_model, agent_runtime, compaction, compaction_run
from kernel.agent.agent_state import RunCancelled
from kernel.agent.conversation_items import to_items
from kernel.agent.native_tools import RUNTIME_KEY, NativeTurn, ToolCall, assistant_message, tool_message
from kernel.session.agent_logging import get_native_path
from kernel.session.session_events import read_native_conversation
from kernel.tests.conftest import NullUI
from kernel.tests.test_conversation_items import (
    SYSTEM,
    assistant,
    call_dict,
    file_text,
    prompt_text,
    read_output,
    wrapped,
)

RUN = "run-1"
TOOL_DEFS = [{"type": "function", "function": {"name": "read_file", "description": "r", "parameters": {"type": "object", "properties": {}}}}]
SURGEON_MODEL = "surgeon-m"


class Screen(NullUI):
    def __init__(self) -> None:
        self.said: list[str] = []
        self.errors: list[str] = []

    def print_result(self, message, *args, **kwargs):
        self.said.append(message)

    def print_error(self, message, *args, **kwargs):
        self.errors.append(message)


class Model:
    """Both models of a run: the surgeon plays a script, the agent's own turns are answered with ``main``."""

    def __init__(self) -> None:
        self.surgeon_replies: list[Any] = []
        self.surgeon_requests: list[list[dict]] = []
        self.main_requests: list[list[dict]] = []
        self.main = NativeTurn(content="all done", input_tokens=10, output_tokens=2)

    def say(self, *replies: Any) -> None:
        self.surgeon_replies.extend(replies)

    def __call__(self, _agent, _model, messages, _tools, **_ignored):
        if messages[0].get("content") == compaction.load_compact_prompt():
            self.surgeon_requests.append(json.loads(json.dumps(messages)))
            reply = self.surgeon_replies.pop(0) if self.surgeon_replies else [("done", {})]
            if isinstance(reply, Exception):
                raise reply
            calls = [ToolCall(f"s{len(self.surgeon_requests)}-{i}", name, json.dumps(args)) for i, (name, args) in enumerate(reply)]
            return NativeTurn(content="", tool_calls=calls, input_tokens=100, output_tokens=10)
        self.main_requests.append(json.loads(json.dumps(messages)))
        return self.main


@pytest.fixture(autouse=True)
def _no_pinned_limit(monkeypatch):
    monkeypatch.delenv("AGENT_MAX_CONTEXT_TOKENS", raising=False)


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(agent_model, "_request_native_turn", fake)
    return fake


@pytest.fixture
def make_agent(agent_factory):
    def build(*, native: bool = True):
        agent = agent_factory(fast_model=SURGEON_MODEL, stream=False)
        agent._ui = Screen()
        # The real tokenizer loads in the background and counts by estimate until it lands: sizes would drift.
        agent._count_tokens = lambda text: len(text) // 4
        agent._run_id = RUN
        agent._state.native_tools = native
        agent._state.response_language = "en"
        agent._state.selected_action_model = "main-m"
        agent._state.native_tool_defs = TOOL_DEFS if native else []
        agent._set_environment_facts()
        return agent

    return build


def exchange(native: bool, serial: int, rows: int) -> list[dict[str, Any]]:
    """One assistant step that read a file of *rows* lines, on either protocol."""
    call_id, path = f"id{serial}", f"f{serial}.py"
    result = read_output(call_id, path, file_text(rows, f"f{serial}"))
    if native:
        return [assistant("", call_dict(call_id, "read_file", path=path)), tool_message(call_id, result)]
    block = json.dumps({"name": "read_file", "arguments": {"path": path}})
    return [assistant(f"reading\n<tool_call>{block}</tool_call>"), {**tool_message(call_id, result), "name": "read_file"}]


def conversation(agent, *, native: bool = True, exchanges: int = 6, rows: int = 120) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [SYSTEM, {"role": "user", "content": agent._build_runtime_prompt("fix the build", 1)}]
    for serial in range(1, exchanges + 1):
        messages += exchange(native, serial, rows)
    return messages


def sized(agent, messages, share: float) -> None:
    """Pick the context limit so that *messages* come to *share* of it."""
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, messages) / share)


def reads(messages_or_conversation) -> list[int]:
    items = messages_or_conversation.items
    return [i.number for i in items if i.kind == "output" and i.label.startswith("read_file") and not i.pinned]


def cut_stale_reads(messages: list[dict[str, Any]], native: bool = True, count: int = 3) -> list[tuple[str, dict]]:
    """What a surgeon might do: drop the oldest reads, with a note."""
    found = to_items(messages, native=native)
    numbers = reads(found)[:count]
    return [("drop", {"items": numbers, "note": "stale reads"}), ("done", {})]


# ── marked at the source ────────────────────────────────────────────────────


def test_the_runtimes_own_user_messages_are_marked_where_they_are_written(make_agent):
    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "the person's task"}, assistant("ok")]
    agent._state.pending_instruction = "check b.py as well"
    agent._state.job_note = "background job 1 finished"

    agent_runtime._grow_conversation(agent, "task", 2)

    instruction, jobs = agent._state.native_messages[3:5]
    assert instruction[RUNTIME_KEY] == "instruction" and instruction["content"].startswith("Additional instruction:")
    assert jobs[RUNTIME_KEY] == "jobs" and jobs["content"] == "background job 1 finished"
    assert RUNTIME_KEY not in agent._state.native_messages[1]


def test_the_persons_follow_ups_of_a_resumed_run_stay_unmarked(make_agent):
    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "task"}, *exchange(True, 1, 5)]
    agent_runtime._persist_native_conversation(agent)

    resumed = make_agent()
    resumed._state.task_updates = ["and also tidy the imports"]
    agent_runtime._restore_native_conversation(resumed)

    last = resumed._state.native_messages[-1]
    assert last["role"] == "user" and "tidy the imports" in last["content"] and RUNTIME_KEY not in last
    assert to_items(resumed._state.native_messages, native=True).items[-1].kind == "person"


# ── when ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("native", [True, False])
def test_it_starts_at_ninety_percent_of_the_limit_and_not_below(make_agent, model, native):
    agent = make_agent(native=native)
    messages = agent._state.native_messages = conversation(agent, native=native)
    sized(agent, messages, 0.85)

    agent_runtime._compact_if_due(agent)

    assert model.surgeon_requests == [] and agent._state.native_messages is messages

    sized(agent, messages, 0.91)
    model.say(cut_stale_reads(messages, native))
    agent_runtime._compact_if_due(agent)

    assert len(model.surgeon_requests) == 1
    assert agent._state.native_messages is not messages
    assert agent._state.native_messages[-1][RUNTIME_KEY] == "compaction"


def test_the_target_is_thirty_percent_of_the_room_the_system_prompt_leaves(make_agent, model, monkeypatch):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    agent._context_ledger.scale = 1.25
    seen = {}
    real = compaction.compact

    def spy(agent_, items, **kwargs):
        seen.update(kwargs)
        return real(agent_, items, **kwargs)

    monkeypatch.setattr(compaction, "compact", spy)
    limit = agent_model.context_token_limit(agent)
    fixed = agent_model.native_input_tokens(agent, [SYSTEM], TOOL_DEFS)

    compaction_run.compacted(agent, messages)

    assert seen["reason"] == "limit"
    assert seen["target_tokens"] == int((limit / 1.25 - fixed) * 0.3)


def test_the_steps_after_a_compaction_are_not_charged_for_it_until_the_limit_is_near_again(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)
    agent_runtime._compact_if_due(agent)

    assert len(model.surgeon_requests) == 1


# ── what the run does with the result ───────────────────────────────────────


def test_the_compacted_conversation_goes_to_the_next_request_on_both_protocols(make_agent, model):
    native_agent = make_agent()
    messages = native_agent._state.native_messages = conversation(native_agent)
    sized(native_agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._call_native_turn(native_agent, "fix the build", 2)

    sent = model.main_requests[0]
    assert sent[-1]["content"].startswith("== context compacted ==") and RUNTIME_KEY in sent[-1]
    assert len(sent) < len(messages)

    text_agent = make_agent(native=False)
    text_messages = text_agent._state.native_messages = conversation(text_agent, native=False)
    sized(text_agent, text_messages, 0.95)
    model.say(cut_stale_reads(text_messages, native=False))
    seen: list[list[dict]] = []
    text_agent._call_action_model = lambda conv: seen.append(json.loads(json.dumps(conv))) or "the answer"

    agent_runtime._call_text_turn(text_agent, "fix the build", 2)

    assert seen[0][-1]["content"].startswith("== context compacted ==")
    stubs = [m for m in seen[0] if m["role"] == "tool" and m["content"].startswith("✂")]
    assert stubs and all(m["name"] == "read_file" for m in stubs)


def test_the_person_is_told_when_it_starts_and_when_it_ends_in_their_language(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    start, end = agent._ui.said
    assert start.startswith("Compacting the conversation:") and "minute" in start
    assert end.startswith("Conversation compacted: ~") and "→" in end and "items changed" in end
    assert agent._ui.errors == []

    russian = make_agent()
    russian._state.response_language = "ru"
    messages = russian._state.native_messages = conversation(russian)
    sized(russian, messages, 0.95)
    model.say(cut_stale_reads(messages))
    agent_runtime._compact_if_due(russian)
    assert russian._ui.said[0].startswith("Сжимаю разговор") and russian._ui.said[1].startswith("Разговор сжат")


def test_the_session_file_is_written_again_with_the_compacted_conversation(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    agent_runtime._persist_native_conversation(agent)
    saved_before = agent._native_log.saved
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    path = get_native_path(agent, "default")
    stored = read_native_conversation(
        path, agent.executor.workspace, run_id=RUN, provider=agent.config.provider, model="main-m",
        tools=agent_runtime.digest_of(TOOL_DEFS),
    )
    assert stored == agent._state.native_messages
    assert len(stored) < saved_before
    assert agent._native_log.saved == len(stored)


def test_a_resumed_run_continues_from_the_compacted_conversation(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    agent_runtime._persist_native_conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))
    agent_runtime._compact_if_due(agent)
    compacted = agent._state.native_messages

    resumed = make_agent()
    agent_runtime._restore_native_conversation(resumed)

    assert resumed._state.native_messages == compacted
    assert resumed._state.native_messages[-1][RUNTIME_KEY] == "compaction"
    assert len(resumed._state.native_messages) < len(messages)


def test_the_next_turn_replays_the_compacted_conversation(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))
    agent_runtime._compact_if_due(agent)
    agent._state.native_messages.append(assistant_message(NativeTurn(content="all done")))
    agent_runtime._persist_native_conversation(agent)
    stored = list(agent._state.native_messages)

    later = make_agent()
    later._run_id = "run-2"
    later._session_history = [{"goal": "fix the build", "result": "all done", "native_run_id": RUN}]

    assert agent_runtime._previous_native_turn(later, SYSTEM) == stored


def test_a_previous_conversation_that_does_not_fit_is_compacted_before_it_is_given_up(make_agent, model):
    from kernel.agent.system_prompt import build_role_system_prompt

    agent = make_agent()
    system = {"role": "system", "content": build_role_system_prompt(agent, "coder", native_tools=True)}
    earlier = [system, {"role": "user", "content": agent._build_runtime_prompt("first task", 1)}]
    for serial in range(1, 7):
        earlier += exchange(True, serial, 150)
    earlier.append(assistant("all done"))
    agent._state.native_messages = earlier
    agent_runtime._persist_native_conversation(agent)
    agent._state.native_messages = []
    agent._run_id = "run-2"
    agent._session_history = [{"goal": "first task", "result": "all done", "native_run_id": RUN}]
    new_prompt = agent._build_runtime_prompt("second task", 1, include_history=False)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, [*earlier, {"role": "user", "content": new_prompt}]) * 0.97)
    model.say(cut_stale_reads(earlier, count=6))
    agent._state.native_note_sent = ""

    opened = agent_runtime._native_opening_messages(agent, "second task", 1)

    assert len(model.surgeon_requests) == 1
    assert opened[0] == system and any("second task" in str(m["content"]) for m in opened)
    assert any(m.get(RUNTIME_KEY) == "compaction" for m in opened)
    assert len(opened) > 3, "the earlier turns' conversation was thrown away instead of cut"


def test_when_the_surgeon_fails_the_opening_falls_back_to_the_rebuilt_prompt(make_agent, model):
    from kernel.agent.system_prompt import build_role_system_prompt

    agent = make_agent()
    system = {"role": "system", "content": build_role_system_prompt(agent, "coder", native_tools=True)}
    earlier = [system, {"role": "user", "content": agent._build_runtime_prompt("first task", 1)}]
    for serial in range(1, 7):
        earlier += exchange(True, serial, 150)
    earlier.append(assistant("all done"))
    agent._state.native_messages = earlier
    agent_runtime._persist_native_conversation(agent)
    agent._state.native_messages = []
    agent._run_id = "run-2"
    agent._session_history = [{"goal": "first task", "result": "all done", "native_run_id": RUN}]
    new_prompt = agent._build_runtime_prompt("second task", 1, include_history=False)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, [*earlier, {"role": "user", "content": new_prompt}]) * 0.97)
    model.say(RuntimeError("the model does not exist"))

    opened = agent_runtime._native_opening_messages(agent, "second task", 1)

    assert [m["role"] for m in opened] == ["system", "user"]
    assert agent._ui.errors and "could not be compacted" in agent._ui.errors[0]


# ── failures ────────────────────────────────────────────────────────────────


def test_a_failed_compaction_leaves_the_conversation_alone_and_says_why_in_one_line(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    before = json.loads(json.dumps(messages))
    sized(agent, messages, 0.95)
    model.say(RuntimeError("the surgeon's model does not exist"))

    agent_runtime._call_native_turn(agent, "fix the build", 2)

    assert model.main_requests[0] == before
    assert len(agent._ui.errors) == 1 and "\n" not in agent._ui.errors[0]
    assert "could not be compacted" in agent._ui.errors[0] and "the surgeon's model does not exist" in agent._ui.errors[0]
    assert agent._ui.said == [agent._ui.said[0]]  # only the start line: no "compacted" claim


def test_a_surgeon_that_cuts_nothing_is_reported_as_a_failure(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say([("done", {})])

    agent_runtime._compact_if_due(agent)

    assert agent._state.native_messages is messages
    assert "nothing in it could be cut" in agent._ui.errors[0]


def test_no_second_attempt_until_the_conversation_has_grown_by_a_tenth_of_the_limit(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(RuntimeError("down: the model does not exist"), RuntimeError("still down: the model does not exist"))
    limit = agent_model.context_token_limit(agent)

    agent_runtime._compact_if_due(agent)
    agent_runtime._compact_if_due(agent)
    attempts = len(model.surgeon_requests)
    assert attempts == 1

    base = compaction_run.request_size(agent, agent._state.native_messages)
    serial = 100

    def grow_by(share: float) -> None:
        nonlocal serial
        while compaction_run.request_size(agent, agent._state.native_messages) - base < limit * share:
            agent._state.native_messages += exchange(True, serial, 30)
            serial += 1

    grow_by(0.07)
    agent_runtime._compact_if_due(agent)
    assert len(model.surgeon_requests) == attempts, "tried again before +10%"

    grow_by(0.11)
    agent_runtime._compact_if_due(agent)
    assert len(model.surgeon_requests) == attempts + 1


def test_cancelling_during_the_surgeons_work_stops_the_run_and_changes_nothing(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    before = json.loads(json.dumps(messages))
    sized(agent, messages, 0.95)
    model.say(RunCancelled())

    with pytest.raises(RunCancelled):
        agent_runtime._compact_if_due(agent)

    assert agent._state.native_messages == before and agent._ui.errors == []


# ── what the surgeon is offered ─────────────────────────────────────────────


def test_results_the_model_has_not_read_are_never_offered_for_cutting(make_agent, model, monkeypatch):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent) + [
        assistant("", call_dict("idlast", "read_file", path="last.py")),
        tool_message("idlast", read_output("idlast", "last.py", file_text(400, "last"))),
    ]
    sized(agent, messages, 0.95)
    offered = []
    real = compaction.compact

    def spy(agent_, items, **kwargs):
        offered.extend(items)
        return real(agent_, items, **kwargs)

    monkeypatch.setattr(compaction, "compact", spy)
    model.say([("trim", {"item": offered_last(messages), "keep": [[1, 2]], "note": "nope"})], cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    last = [i for i in offered if "last.py" in i.label]
    assert last and all(i.pinned for i in last)
    assert agent._state.native_messages[-2:-1] == messages[-1:]
    assert any(r.startswith("error") and "pinned" in r for r in tool_results(model.surgeon_requests[-1]))


def offered_last(messages) -> int:
    return len(to_items(messages, native=True).items)


def tool_results(request: list[dict]) -> list[str]:
    return [m["content"] for m in request if m["role"] == "tool"]


# ── where the originals go ──────────────────────────────────────────────────


def test_the_originals_are_archived_where_the_agents_read_file_finds_them(
    make_agent, model, tmp_path, tmp_path_factory, monkeypatch
):
    # The tests' home is the workspace, which would make ~/.kvist the config folder and close the archive.
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
    agent = make_agent()
    elsewhere = tmp_path / "sessions-home"
    elsewhere.mkdir()
    # A best-of executor works in a worktree; its sessions are kept beside its parent's.
    agent.session_workspace = elsewhere
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    archive = agent.executor.workspace / ".kvist" / "compact" / agent.current_session / "c1"
    assert (archive / "index.txt").is_file()
    assert not (elsewhere / ".kvist" / "compact").exists()
    notice = agent._state.native_messages[-1]["content"]
    relative = f".kvist/compact/{agent.current_session}/c1/"
    assert relative in notice
    first = sorted(p.name for p in archive.iterdir() if p.suffix == ".txt" and not p.name.startswith(".") and p.name != "index.txt")[0]
    assert agent.executor._read_file(relative + first).data["content"].startswith("#")


# ── words that came from people stay the persons ────────────────────────────


def test_a_helpers_instructions_from_the_main_agent_are_not_marked_as_the_runtimes(make_agent):
    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "the task"}, assistant("ok")]
    agent.inbox_source = lambda: ["use the staging database, not production"]

    agent_runtime._drain_inbox(agent)
    agent_runtime._grow_conversation(agent, "task", 2)

    message = agent._state.native_messages[3]
    assert "staging database" in message["content"] and RUNTIME_KEY not in message
    assert to_items(agent._state.native_messages, native=True).items[-1].kind == "person"


def test_the_persons_words_in_a_plan_instruction_are_not_marked_either(make_agent, monkeypatch):
    from kernel.plan import plan_mode
    from kernel.plan.plan_mode import PlanStep
    from kernel.tests.conftest import make_command

    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "the task"}, assistant("ok")]
    words = 'The person did not accept the plan and wrote: "keep the old API". Change the plan accordingly.'
    step = PlanStep({"ok": True, "action_type": "propose_plan", "data": {"decision": "not accepted"}}, instruction=words)
    monkeypatch.setattr(plan_mode, "propose_plan", lambda _agent, _command: step)

    agent_runtime._run_plan_action(agent, 1, make_command("propose_plan", {"plan": "x"}))
    agent_runtime._grow_conversation(agent, "task", 2)

    message = agent._state.native_messages[3]
    assert "keep the old API" in message["content"] and RUNTIME_KEY not in message


def test_a_pending_instruction_restored_from_a_checkpoint_is_not_trusted_to_be_the_runtimes(make_agent):
    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "the task"}, assistant("ok")]
    agent._state.pending_instruction = "something a checkpoint carried over"
    agent._save_checkpoint("task", 2)
    agent._state.pending_instruction = ""

    assert agent._load_checkpoint() == ("task", 2)
    agent_runtime._grow_conversation(agent, "task", 2)

    assert RUNTIME_KEY not in agent._state.native_messages[3]


def test_a_purely_runtime_instruction_is_still_marked(make_agent):
    agent = make_agent()
    agent._state.native_messages = [SYSTEM, {"role": "user", "content": "the task"}, assistant("ok")]
    agent._state.pending_instruction = "The previous action failed. Do not repeat the same step."

    agent_runtime._grow_conversation(agent, "task", 2)

    assert agent._state.native_messages[3][RUNTIME_KEY] == "instruction"


# ── a failure is not forever ────────────────────────────────────────────────


def test_after_a_failure_the_surgeon_comes_back_when_the_size_has_fallen_and_grown_again(make_agent, model, monkeypatch):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    agent.config.max_context_tokens = 1000
    size = [0]
    monkeypatch.setattr(compaction_run, "request_size", lambda _agent, _messages, _native=None: size[0])
    model.say(*[RuntimeError("the model does not exist")] * 4)

    called = []
    for percent in (91, 75, 88, 92, 96, 99):
        size[0] = percent * 10
        before = len(model.surgeon_requests)
        agent_runtime._compact_if_due(agent)
        called.append((percent, len(model.surgeon_requests) > before))

    assert called == [(91, True), (75, False), (88, False), (92, True), (96, False), (99, False)]
    assert agent._state.native_messages is messages


# ── the notice, where a turn opens ──────────────────────────────────────────


def test_the_notice_comes_before_the_new_request_when_a_turn_opens(make_agent, model):
    from kernel.agent.system_prompt import build_role_system_prompt

    agent = make_agent()
    system = {"role": "system", "content": build_role_system_prompt(agent, "coder", native_tools=True)}
    earlier = [system, {"role": "user", "content": agent._build_runtime_prompt("first task", 1)}]
    for serial in range(1, 7):
        earlier += exchange(True, serial, 150)
    earlier.append(assistant("all done"))
    agent._state.native_messages = earlier
    agent_runtime._persist_native_conversation(agent)
    agent._state.native_messages = []
    agent._run_id = "run-2"
    agent._session_history = [{"goal": "first task", "result": "all done", "native_run_id": RUN}]
    new_prompt = agent._build_runtime_prompt("second task", 1, include_history=False)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, [*earlier, {"role": "user", "content": new_prompt}]) * 0.97)
    model.say(cut_stale_reads(earlier, count=6))

    opened = agent_runtime._native_opening_messages(agent, "second task", 1)

    assert "second task" in opened[-1]["content"] and RUNTIME_KEY not in opened[-1]
    assert opened[-2][RUNTIME_KEY] == "compaction"


# ── no model for the surgeon ────────────────────────────────────────────────


def test_without_a_model_for_the_surgeon_the_person_hears_it_once_per_run(make_agent, model):
    agent = make_agent()
    agent.config.fast_model = ""
    agent.config.compact_model = ""
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    limit = agent_model.context_token_limit(agent)

    agent_runtime._compact_if_due(agent)
    for serial in range(300, 330):
        agent._state.native_messages += exchange(True, serial, 120)
    assert compaction_run.request_size(agent, agent._state.native_messages) > limit * 1.2
    agent_runtime._compact_if_due(agent)

    assert len(agent._ui.errors) == 1 and "model" in agent._ui.errors[0]
    assert model.surgeon_requests == [] and agent._ui.said == []


# ── what a step costs when nothing is near the limit ────────────────────────


def test_far_below_the_limit_only_the_messages_added_since_the_last_request_are_counted(make_agent, model, monkeypatch):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.5)
    model.main = NativeTurn(content="all done", input_tokens=compaction_run.request_size(agent, messages), output_tokens=2)
    agent_runtime._call_native_turn(agent, "fix the build", 2)
    messages.append(assistant("a thought"))
    counted = []
    real = compaction_run.request_size
    monkeypatch.setattr(compaction_run, "request_size", lambda a, m: counted.append(len(m)) or real(a, m))

    assert compaction_run.due(agent, messages) is False
    assert counted == [], "the whole conversation was tokenized for a step far below the limit"

    sized(agent, messages, 0.85)  # near the trigger the exact count decides
    counted.clear()
    compaction_run.due(agent, messages)
    assert counted == [len(messages)]


def test_a_replaced_conversation_is_measured_in_full(make_agent, model):
    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    agent_runtime._call_native_turn(agent, "fix the build", 2)

    assert compaction_run.estimated_size(agent, messages) is not None
    assert compaction_run.estimated_size(agent, list(messages)) is None
