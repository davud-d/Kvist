# -*- coding: utf-8 -*-
"""/compact and the ``compaction`` event: queued during a run, between turns, cancel, failure, journal, context."""
from __future__ import annotations

import json
from typing import Any

import pytest

from kernel.agent import agent_runtime, compaction_command, compaction_events, compaction_run
from kernel.agent.agent_state import RunCancelled
from kernel.agent.conversation_items import to_items
from kernel.agent.native_tools import RUNTIME_KEY
from kernel.agent.system_prompt import build_role_system_prompt
from kernel.session.agent_logging import get_native_path
from kernel.session.session_events import JOURNAL_SUFFIX, JournalingUI, native_run_identity, read_native_conversation
from kernel.tests.test_compaction_run import (  # noqa: F401 - fixtures
    RUN,
    Screen,
    _no_pinned_limit,
    assistant,
    conversation,
    cut_stale_reads,
    exchange,
    make_agent,
    model,
    sized,
)


class EventScreen(Screen):
    """A UI that draws the compaction event itself."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    def print_compaction(self, payload):
        self.events.append(json.loads(json.dumps(payload)))

    def states(self) -> list[str]:
        return [event["state"] for event in self.events]


def with_events(agent) -> EventScreen:
    screen = EventScreen()
    agent._ui = JournalingUI(screen, agent._journal)
    return screen


def finished_run(agent, *, exchanges: int = 6) -> list[dict[str, Any]]:
    """A run that ended on its answer: its record is on disk and the session history points at it."""
    system = {"role": "system", "content": build_role_system_prompt(agent, "coder", native_tools=True)}
    messages = [system, {"role": "user", "content": agent._build_runtime_prompt("first task", 1)}]
    for serial in range(1, exchanges + 1):
        messages += exchange(True, serial, 150)
    messages.append(assistant("all done"))
    agent._state.native_messages = messages
    agent_runtime._persist_native_conversation(agent)
    agent._state.native_messages = []
    agent._run_id = "run-2"
    agent._session_history = [{"goal": "first task", "result": "all done", "native_run_id": RUN}]
    return messages


# ── the event's life ────────────────────────────────────────────────────────


def test_one_id_through_started_progress_and_finished_and_no_text_beside_it(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    cuts = cut_stale_reads(messages)
    model.say(cuts[:1], cuts[1:])

    agent_runtime._compact_if_due(agent)

    assert screen.states() == ["started", "progress", "finished"], "the second round is inside the rate limit"
    assert {event["id"] for event in screen.events} == {"c1"}
    started, progress, finished = screen.events
    assert started["reason"] == "limit" and started["tokens_before"] > 0 and started["limit"] > started["tokens_before"]
    assert (progress["part"], progress["parts"]) == (1, 1)
    assert finished["tokens_after"] < finished["tokens_before"] and finished["cost_usd"] is None
    assert finished["seconds"] >= 0 and finished["changed"] == 6
    # Every item, in order, with its fate; no item text.
    items = to_items(messages, native=True).items
    assert [row["number"] for row in finished["items"]] == [item.number for item in items]
    dropped = [row for row in finished["items"] if row["state"] == "dropped"]
    assert len(dropped) == 6 and all(row["tokens_after"] == 0 for row in dropped) and any(row["note"] == "stale reads" for row in dropped)
    assert all(row["archive"].startswith(".kvist/compact/default/c1/") for row in dropped)
    kept = [row for row in finished["items"] if row["state"] == "kept"]
    assert kept and all(row["tokens_before"] == row["tokens_after"] and row["archive"] == "" for row in kept)
    assert "text" not in finished["items"][0]
    assert screen.said == [] and screen.errors == []


def test_a_ui_that_does_not_draw_the_event_gets_the_text_lines_and_nothing_else(make_agent, model):
    agent = make_agent()
    plain = Screen()
    agent._ui = JournalingUI(plain, agent._journal)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    assert len(plain.said) == 2 and plain.said[0].startswith("Compacting") and plain.said[1].startswith("Conversation compacted")


def test_the_event_is_in_russian_for_a_russian_run(make_agent, model):
    agent = make_agent()
    agent._state.response_language = "ru"
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))

    agent_runtime._compact_if_due(agent)

    assert screen.events[0]["message"].startswith("Сжимаю разговор") and screen.events[-1]["message"].startswith("Разговор сжат")


def test_a_failure_is_one_failed_event_and_the_conversation_is_as_it_was(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    before = json.loads(json.dumps(messages))
    sized(agent, messages, 0.95)
    model.say(RuntimeError("the surgeon's model does not exist"))

    agent_runtime._compact_if_due(agent)

    assert screen.states() == ["started", "progress", "failed"]
    assert "does not exist" in screen.events[-1]["error"] and "\n" not in screen.events[-1]["message"]
    assert agent._state.native_messages == before and screen.errors == []


def test_cancelled_by_esc_in_a_run_leaves_the_conversation_and_stops_the_run(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    before = json.loads(json.dumps(messages))
    sized(agent, messages, 0.95)
    model.say(RunCancelled())

    with pytest.raises(RunCancelled):
        agent_runtime._compact_if_due(agent)

    assert screen.states()[-1] == "cancelled" and agent._state.native_messages == before


def test_labels_and_notes_of_the_event_are_redacted(make_agent):
    from kernel.protocol.event_stream_ui import EventStreamUI
    from kernel.protocol.frontend_protocol import FrontendChannel

    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    secret = "sk-" + "a" * 40
    ui.print_compaction({"id": "c1", "state": "finished", "message": "m",
                         "items": [{"label": f"curl -H 'Authorization: Bearer {secret}'", "note": f"key {secret}"}]})

    event = channel.drain()[0].to_dict()
    assert event["type"] == "compaction" and secret not in json.dumps(event)


# ── during a run ────────────────────────────────────────────────────────────


def test_asked_during_a_run_it_waits_for_the_next_request_whatever_the_size(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.8)  # far below the trigger
    agent.control.begin()
    model.say(cut_stale_reads(messages))

    assert agent.request_compaction() == "queued" and agent.request_compaction() == "queued"
    assert screen.states() == ["queued"] and screen.events[0]["reason"] == "command" and screen.events[0]["id"] == "c1"
    assert model.surgeon_requests == [], "nothing happens in the middle of a step"

    agent_runtime._call_native_turn(agent, "fix the build", 2)

    assert screen.states() == ["queued", "started", "progress", "finished"]
    assert {event["id"] for event in screen.events} == {"c1"} and screen.events[1]["reason"] == "command"
    sent = model.main_requests[0]
    assert "the person ran /compact" in sent[-1]["content"] and RUNTIME_KEY in sent[-1]
    assert not agent._compaction_queued
    # It is carried out once: the next request is not compacted again.
    agent_runtime._call_native_turn(agent, "fix the build", 3)
    assert len(model.surgeon_requests) == 1


def test_with_nothing_running_the_request_is_for_the_caller_to_carry_out(make_agent):
    agent = make_agent()
    with_events(agent)

    assert agent.request_compaction() == "idle" and not agent._compaction_queued


def test_a_small_conversation_is_not_compacted_and_the_person_is_told_so(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent, exchanges=1, rows=5)
    agent.config.max_context_tokens = 1_000_000
    agent.control.begin()
    agent.request_compaction()

    agent_runtime._call_native_turn(agent, "fix the build", 2)

    assert model.surgeon_requests == []
    done = screen.events[-1]
    assert done["state"] == "finished" and done["changed"] == 0 and "already small" in done["message"]
    assert all(row["state"] == "kept" for row in done["items"]) and agent._state.native_messages[:len(messages)] == messages


def test_a_surgeon_that_finds_nothing_is_an_answer_for_the_person_not_an_error(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.8)
    agent.control.begin()
    agent.request_compaction()
    model.say([("done", {})])

    agent_runtime._call_native_turn(agent, "fix the build", 2)

    assert screen.events[-1]["state"] == "finished" and screen.events[-1]["changed"] == 0
    assert "found nothing" in screen.events[-1]["message"] and screen.errors == []


# ── between turns, and after a run that ended first ─────────────────────────


def replayed(agent, goal: str = "second task"):
    agent.config.max_context_tokens = 10_000_000
    agent._state.native_note_sent = ""
    return agent_runtime._native_opening_messages(agent, goal, 1)


def test_between_turns_the_next_turn_replays_the_compacted_conversation(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    model.say(cut_stale_reads(earlier[:-1], count=6))

    line = compaction_command.compact_between_turns(agent)

    assert line.startswith("Conversation compacted") and screen.states()[-1] == "finished"
    path = get_native_path(agent, agent.current_session)
    identity = native_run_identity(path, agent.executor.workspace, RUN)
    stored = read_native_conversation(path, agent.executor.workspace, run_id=RUN, provider=identity[0],
                                      model=identity[1], tools=identity[2], require_intact_prefix=True)
    assert stored[-1] == earlier[-1] and stored[0] == earlier[0] and len(stored) < len(earlier)
    assert stored[-2][RUNTIME_KEY] == "compaction", "the notice goes before the pinned last answer"
    assert identity == (agent.config.provider, "main-m", identity[2])

    opened = replayed(agent)  # the real opening of the next turn

    assert opened[:len(stored)] == stored, "the next turn replays what was compacted, not a rebuilt prompt"
    assert opened[-1]["role"] == "user" and "second task" in opened[-1]["content"]
    assert len(model.surgeon_requests) == 1


def test_a_request_the_run_ended_before_reaching_is_carried_out_right_after_the_turn(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    agent.control.begin()
    assert agent.request_compaction() == "queued"
    agent.control.finish()
    model.say(cut_stale_reads(earlier[:-1], count=6))

    agent._compact_after_turn()

    assert screen.states() == ["queued", "started", "progress", "finished"]
    assert any(m.get(RUNTIME_KEY) == "compaction" for m in replayed(agent))
    assert not agent._compaction_queued


def test_run_ends_by_carrying_out_the_queued_request(make_agent, model, monkeypatch):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    model.say(cut_stale_reads(earlier[:-1], count=6))

    def turn(*_args, **_kwargs):
        agent.control.begin()
        assert agent.request_compaction() == "queued"
        agent.control.finish()
        return "x"

    monkeypatch.setattr(type(agent), "_run_turn", turn)
    agent.run("whatever")

    assert screen.states()[-1] == "finished" and len(model.surgeon_requests) == 1


def test_nothing_to_compact_without_a_usable_record_is_said_in_one_line(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)

    line = compaction_command.compact_between_turns(agent)

    assert "Nothing to compact" in line and screen.states() == ["finished"]
    assert screen.events[0]["changed"] == 0 and screen.errors == [] and model.surgeon_requests == []

    agent._session_history = [{"goal": "g", "result": "r", "native_run_id": "gone"}]
    assert "Nothing to compact" in compaction_command.compact_between_turns(agent)


def test_a_small_conversation_between_turns_is_left_alone(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent, exchanges=1)
    agent.config.max_context_tokens = 10_000_000

    line = compaction_command.compact_between_turns(agent)

    assert "already small" in line and model.surgeon_requests == []
    path = get_native_path(agent, agent.current_session)
    assert screen.events[-1]["changed"] == 0 and path.read_text(encoding="utf-8").count("\n") == len(earlier)


def test_esc_between_turns_leaves_the_record_as_it_was(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    path = get_native_path(agent, agent.current_session)
    kept = path.read_bytes()
    model.say(RunCancelled())

    line = compaction_command.compact_between_turns(agent)

    assert screen.states()[-1] == "cancelled" and "stopped" in line and path.read_bytes() == kept
    assert agent.control.state == "cancelled"
    model.say(cut_stale_reads(earlier[:-1], count=6))
    assert compaction_command.compact_between_turns(agent).startswith("Conversation compacted")


def test_a_failure_between_turns_leaves_the_record_as_it_was(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    path = get_native_path(agent, agent.current_session)
    kept = path.read_bytes()
    model.say(RuntimeError("the surgeon's model does not exist"))

    line = compaction_command.compact_between_turns(agent)

    assert screen.states()[-1] == "failed" and "could not be compacted" in line and path.read_bytes() == kept


def test_a_message_while_it_runs_waits_the_second_compaction_is_refused(make_agent, model):
    agent = make_agent()
    screen = with_events(agent)
    finished_run(agent)
    agent._idle_compaction.acquire()
    try:
        line = compaction_command.compact_between_turns(agent)
    finally:
        agent._idle_compaction.release()

    assert "already running" in line and screen.states() == ["finished"]


# ── the journal ─────────────────────────────────────────────────────────────


def events_of(agent) -> list[dict]:
    path = agent.executor.workspace / ".kvist" / "sessions" / f"{agent.current_session}{JOURNAL_SUFFIX}"
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_journal_replays_finished_and_keeps_queued_started_and_progress_out(make_agent, model):
    agent = make_agent()
    with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))
    agent._journal.begin_turn("fix the build")
    agent._ui.print_user_markdown("hi")
    agent.control.begin()
    agent.request_compaction()
    agent_runtime._compact_if_due(agent)
    agent._journal.end_turn()

    recorded = [event for event in events_of(agent) if event["type"] == "compaction"]

    assert [event["state"] for event in recorded] == ["finished"]
    assert recorded[0]["items"] and recorded[0]["id"] == "c1"


def test_a_compaction_between_turns_is_journaled_too(make_agent, model):
    agent = make_agent()
    with_events(agent)
    agent._journal.begin_turn("first task")
    agent._ui.print_user_markdown("hi")
    agent._journal.end_turn()
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    model.say(cut_stale_reads(earlier[:-1], count=6))

    compaction_command.compact_between_turns(agent)

    assert [e["state"] for e in events_of(agent) if e["type"] == "compaction"] == ["finished"]


# ── the context the cut left ────────────────────────────────────────────────


def test_context_txt_holds_the_conversation_after_the_cut_without_the_system_prompt(make_agent, model):
    agent = make_agent()
    with_events(agent)
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.95)
    model.say(cut_stale_reads(messages))
    agent_runtime._compact_if_due(agent)

    page = compaction_events.read_context(agent, "c1")

    assert page["ok"] and page["offset"] == 0 and page["next_offset"] is None
    assert "== context compacted ==" in page["text"] and "── PERSON OR RUNTIME ──" in page["text"]
    assert "You are" not in page["text"] and "system environment" not in page["text"].split("fix the build")[0][:5]
    assert "stale reads" in page["text"]


def test_context_is_paged(make_agent, monkeypatch):
    agent = make_agent()
    folder = agent.executor.workspace / ".kvist" / "compact" / agent.current_session / "c1"
    folder.mkdir(parents=True)
    (folder / "context.txt").write_text("x" * 100, encoding="utf-8")
    monkeypatch.setattr(compaction_events, "CONTEXT_PAGE_CHARS", 40)

    first = compaction_events.read_context(agent, "c1")
    second = compaction_events.read_context(agent, "c1", first["next_offset"])
    last = compaction_events.read_context(agent, "c1", second["next_offset"])

    assert (first["next_offset"], second["next_offset"], last["next_offset"]) == (40, 80, None)
    assert first["total"] == 100 and len(last["text"]) == 20


@pytest.mark.parametrize("bad", ["../c1", "c1/../../x", "c0", "c01", "", "C1", "c1 ", None, 7, "context.txt"])
def test_a_bad_id_is_refused(make_agent, bad):
    assert compaction_events.read_context(make_agent(), bad)["ok"] is False


def test_another_sessions_compaction_is_not_served(make_agent):
    agent = make_agent()
    other = agent.executor.workspace / ".kvist" / "compact" / "other-session" / "c1"
    other.mkdir(parents=True)
    (other / "context.txt").write_text("secret of another session", encoding="utf-8")

    answer = compaction_events.read_context(agent, "c1")

    assert answer["ok"] is False and "no such compaction" in answer["error"]


def test_a_bad_offset_is_refused(make_agent):
    assert compaction_events.read_context(make_agent(), "c1", -1)["ok"] is False
    assert compaction_events.read_context(make_agent(), "c1", "0")["ok"] is False


# ── the event frontends' transport (stdio-multi) ────────────────────────────


class _Serving:
    """A real agent served by ``serve_session_multi`` on in-memory streams."""

    def __init__(self, agent) -> None:
        import threading

        from kernel import main as kernel_main
        from kernel.protocol import event_stdio
        from kernel.protocol.event_session import EventSession
        from kernel.protocol.event_stream_ui import EventStreamUI
        from kernel.protocol.frontend_protocol import FrontendChannel
        from kernel.tests.test_event_stdio_multi import _Collector, _ScriptedReader

        channel = FrontendChannel()
        ui = EventStreamUI(channel)
        agent._ui = JournalingUI(ui, agent._journal)
        self.reader, self.out = _ScriptedReader(), _Collector()
        self.thread = threading.Thread(
            target=event_stdio.serve_session_multi,
            args=(EventSession(channel, agent),),
            kwargs={"out_stream": self.out, "in_reader": self.reader, "commands": {"compact": kernel_main.STDIO_COMMANDS["compact"]}, "ui": ui},
            daemon=True,
        )
        self.thread.start()

    def send(self, message: dict) -> None:
        self.reader.push(json.dumps(message) + "\n")

    def close(self) -> None:
        self.reader.eof()
        self.thread.join(5)


def test_the_command_between_turns_streams_the_event_then_answers(make_agent, model):
    agent = make_agent()
    earlier = finished_run(agent)
    agent.config.max_context_tokens = int(compaction_run.request_size(agent, earlier) / 0.9)
    model.say(cut_stale_reads(earlier[:-1], count=6))
    serving = _Serving(agent)
    try:
        serving.send({"type": "command", "name": "compact", "args": []})
        result = serving.out.wait_for(lambda e: e.get("type") == "command_result")
        events = serving.out.events()
        states = [e["state"] for e in events if e["type"] == "compaction"]
        assert states == ["started", "progress", "finished"] and result["ok"] and result["message"].startswith("Conversation compacted")
        assert events.index(result) > max(i for i, e in enumerate(events) if e["type"] == "compaction")
        assert [e for e in events if e["type"] in ("result", "error")] == [], "no text beside the event"
        done = next(e for e in events if e["type"] == "compaction" and e["state"] == "finished")

        serving.send({"type": "compaction_context", "id": done["id"]})
        page = serving.out.wait_for(lambda e: e.get("type") == "compaction_context")
        assert page["ok"] and "== context compacted ==" in page["text"] and page["next_offset"] is None
        serving.send({"type": "compaction_context", "id": "../c1"})
        refused = serving.out.wait_for(lambda e: e.get("type") == "compaction_context" and e["id"] == "../c1")
        assert refused["ok"] is False and "text" not in refused
        manifest = next(e for e in serving.out.events() if e["type"] == "manifest")
        assert manifest["compaction_context"] is True and any(c["name"] == "compact" and c.get("via") == "core" for c in manifest["slash_commands"])
    finally:
        serving.close()


def test_the_command_during_a_turn_is_queued_and_done_before_that_turns_next_request(make_agent, model):
    import threading

    agent = make_agent()
    messages = agent._state.native_messages = conversation(agent)
    sized(agent, messages, 0.8)
    model.say(cut_stale_reads(messages))
    release, started = threading.Event(), threading.Event()

    def run(goal, routed_role=None):
        agent.control.begin()
        started.set()
        assert release.wait(5)
        agent_runtime._call_native_turn(agent, goal, 2)
        agent.control.finish()
        return "done"

    agent.run = run
    serving = _Serving(agent)
    try:
        serving.send({"type": "goal", "text": "fix the build"})
        assert started.wait(5)
        serving.send({"type": "command", "name": "compact", "args": []})
        answer = serving.out.wait_for(lambda e: e.get("type") == "command_result")
        assert answer["ok"] and answer["effects"] == {"queued": True}
        assert model.surgeon_requests == []
        release.set()
        serving.out.wait_for(lambda e: e.get("type") == "turn_end")
        types = [(e["type"], e.get("state")) for e in serving.out.events() if e["type"] in ("compaction", "turn_end")]
        assert types == [("compaction", "queued"), ("compaction", "started"), ("compaction", "progress"),
                         ("compaction", "finished"), ("turn_end", None)]
    finally:
        release.set()
        serving.close()
