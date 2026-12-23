# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import json
import threading

import pytest

from kernel.protocol import event_stdio
from kernel.agent.agent import LocalAgent
from kernel.agent.agent_state import AgentConfig
from kernel.agent.task_control import AWAITING_INPUT, RUNNING, TaskControl
from kernel.protocol.event_session import EventApprovalGate, EventSession
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.sandbox.executor import SafeExecutor
from kernel.sandbox.permission_policy import load_policy
from kernel.protocol.frontend_protocol import (
    ErrorEvent,
    FinalEvent,
    FrontendChannel,
    InputRequestEvent,
    MessageEvent,
    StreamCommitEvent,
)
from kernel.tests.conftest import FakeLLMClient

_TERMINAL_EVENTS = (FinalEvent, StreamCommitEvent, MessageEvent)


class _ChoiceAgent:
    """Minimal agent whose run blocks on a single choose_option request."""

    def __init__(self, ui: EventStreamUI) -> None:
        self._ui = ui
        self.used: str | None = None
        self.control = TaskControl()

    def run(self, user_goal: str, routed_role: str | None = None) -> str:
        _ = user_goal, routed_role
        value = self._ui.choose_option("Pick one", ["a", "b"])
        self.used = value
        self._ui.print_final(f"picked {value}")
        return value


class _FinalAgent:
    """Minimal read-only agent that emits one terminal event."""

    def __init__(self, ui: EventStreamUI) -> None:
        self._ui = ui
        self.control = TaskControl()

    def run(self, user_goal: str, routed_role: str | None = None) -> str:
        _ = user_goal, routed_role
        self._ui.print_final("done")
        return "done"


def _drain(session: EventSession, timeout: float = 30.0) -> list:
    """Collect every event, failing loudly if the stream does not end in time.

    The run probes the host (lsb_release, bwrap) before answering; on a loaded
    machine that alone can pass a few seconds, and the deadline only has to tell
    a hang from a slow start.
    """
    collected: list = []
    error: list[BaseException] = []

    def run() -> None:
        try:
            for event in session.events():
                collected.append(event)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the main thread
            error.append(exc)

    consumer = threading.Thread(target=run, daemon=True)
    consumer.start()
    consumer.join(timeout=timeout)
    assert not consumer.is_alive(), "event stream did not terminate"
    if error:
        raise error[0]
    return collected


def test_in_process_chat_run_streams_terminal_event(tmp_path):
    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    agent = LocalAgent(
        FakeLLMClient(content="Hello **world**"),
        SafeExecutor(tmp_path),
        AgentConfig(persist_logs=False, api_request_interval=0, stream=False),
        ui=ui,
    )
    session = EventSession(channel, agent)
    session.submit("hello", routed_role="chat")

    events = _drain(session)

    assert events, "expected a non-empty event stream"
    assert any(isinstance(event, _TERMINAL_EVENTS) for event in events)
    assert session.error is None
    assert session.result == "Hello **world**"


def _stopped_on_its_way(tmp_path, stop: str, role: str) -> tuple[LocalAgent, list]:
    """A turn the person stops after it was handed over and before the agent has begun it."""
    channel = FrontendChannel()
    agent = LocalAgent(
        FakeLLMClient(content="Hello"), SafeExecutor(tmp_path),
        AgentConfig(persist_logs=False, api_request_interval=0, stream=False), ui=EventStreamUI(channel),
    )
    on_its_way, run = threading.Event(), agent.run
    agent.run = lambda *args, **kwargs: on_its_way.wait(10) and run(*args, **kwargs)
    session = EventSession(channel, agent)
    session.submit("write the file", routed_role=role)
    getattr(session, stop)()
    on_its_way.set()
    return agent, _drain(session)


@pytest.mark.parametrize("role", ["coder", "chat"])
@pytest.mark.parametrize(("stop", "state"), [("cancel", "cancelled"), ("pause", "paused")])
def test_a_stop_that_comes_before_the_turn_has_begun_is_for_it(tmp_path, stop, state, role):
    agent, _events = _stopped_on_its_way(tmp_path, stop, role)

    assert agent.client.requests == []
    assert agent._session_history[-1]["stopped_by_user"] is True
    assert role == "chat" or agent.control.state == state
    # The stop is over with that turn: the next one runs, and knows of it.
    agent.run("hello", "chat")
    assert "write the file" in json.dumps(agent.client.requests[-1]["messages"])


def test_a_turn_that_never_began_leaves_a_paused_task_paused():
    control = TaskControl()
    control.begin()
    control.request_pause()
    control.reached_safe_point()

    control.expect()
    assert control.state == RUNNING and control.request_cancel()
    control.settle()
    assert control.state == "paused" and not control.interrupted()


def test_input_request_round_trip_delivers_value():
    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    agent = _ChoiceAgent(ui)
    session = EventSession(channel, agent)
    session.submit("pick")

    events: list = []
    for event in session.events():
        events.append(event)
        if isinstance(event, InputRequestEvent):
            assert event.kind == "choice"
            session.respond(event.request_id, value="x")

    assert agent.used == "x"
    assert session.result == "x"
    assert any(isinstance(event, FinalEvent) for event in events)


def test_any_open_request_reports_awaiting_input_until_the_last_is_answered():
    channel = FrontendChannel()
    agent = _ChoiceAgent(EventStreamUI(channel))
    EventSession(channel, agent)
    agent.control.begin()
    states: list[str] = []
    agent.control.listeners.append(lambda state, _reason: states.append(state))
    answers: list[object] = []

    def ask() -> None:
        answers.append(channel.request("confirm", "Run it?").approved)

    first, second = threading.Thread(target=ask), threading.Thread(target=ask)
    first.start()
    second.start()
    requests = []
    while len(requests) < 2:
        requests.append(channel.get(timeout=2))
    assert agent.control.state == AWAITING_INPUT
    channel.respond(requests[0].request_id, approved=True)
    first.join(2)
    assert agent.control.state == AWAITING_INPUT
    channel.respond(requests[1].request_id, approved=False)
    first.join(2)
    second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert agent.control.state == RUNNING
    assert states == [AWAITING_INPUT, RUNNING]


def test_event_approval_gate_approves_and_fails_closed():
    channel = FrontendChannel()
    gate = EventApprovalGate(channel)

    approved: dict[str, bool] = {}

    def confirm() -> None:
        approved["value"] = gate.confirm_command(["rm", "-rf", "/"], "cleanup")

    worker = threading.Thread(target=confirm, daemon=True)
    worker.start()
    request = channel.get(timeout=2.0)
    assert isinstance(request, InputRequestEvent)
    assert request.kind == "confirm"
    channel.respond(request.request_id, approved=True)
    worker.join(timeout=2.0)
    assert approved["value"] is True

    # Closing the channel resolves the pending request as a denial.
    denied: dict[str, bool] = {}

    def confirm_denied() -> None:
        denied["value"] = gate.confirm_command(["rm", "-rf", "/"], "cleanup")

    worker2 = threading.Thread(target=confirm_denied, daemon=True)
    worker2.start()
    assert isinstance(channel.get(timeout=2.0), InputRequestEvent)
    channel.close()
    worker2.join(timeout=2.0)
    assert denied["value"] is False


def test_event_approval_gate_remember_saves_allow_rule_once_the_command_ran(tmp_path):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)
    approved: dict[str, bool] = {}

    def confirm() -> None:
        approved["value"] = gate.confirm_command(["node", "tools/check.js"], "needs approval")

    worker = threading.Thread(target=confirm, daemon=True)
    worker.start()
    request = channel.get(timeout=2.0)
    assert isinstance(request, InputRequestEvent)
    channel.respond(request.request_id, approved=True, remember=True)
    worker.join(timeout=2.0)

    assert approved["value"] is True
    assert load_policy(tmp_path)[0].allow == ()

    gate.commit_remembered_rule()
    policy, note = load_policy(tmp_path)
    assert note == ""
    assert policy.allow == ("node tools/check.js",)

    gate.commit_remembered_rule()
    assert load_policy(tmp_path)[0].allow == ("node tools/check.js",)


def test_a_remembered_choice_does_not_leak_into_the_next_approval(tmp_path):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)

    def answer(**response) -> None:
        worker = threading.Thread(
            target=lambda: gate.confirm_command(["node", "tools/check.js"], "needs approval"), daemon=True
        )
        worker.start()
        request = channel.get(timeout=2.0)
        channel.respond(request.request_id, **response)
        worker.join(timeout=2.0)

    answer(approved=True, remember=True)
    answer(approved=True, remember=False)
    gate.commit_remembered_rule()

    assert load_policy(tmp_path)[0].allow == ()


def test_remembering_an_approval_does_not_invalidate_the_approved_run(tmp_path):
    # The rule used to be saved while the person answered, so the policy digest
    # bound to the approval no longer matched at spawn and the command was
    # refused with "approved execution context changed".
    from kernel.sandbox.terminal import TerminalExecutor

    (tmp_path / "notes.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    channel = FrontendChannel()
    executor = TerminalExecutor(tmp_path, approvals=EventApprovalGate(channel, workspace=tmp_path))

    def approve_and_remember() -> None:
        request = channel.get(timeout=5.0)
        channel.respond(request.request_id, approved=True, remember=True)

    responder = threading.Thread(target=approve_and_remember, daemon=True)
    responder.start()
    result = executor.run(["sed", "-n", "1,2p", "notes.txt"])
    responder.join(timeout=5.0)

    assert result.denied is False
    assert result.stdout == "one\ntwo\n"
    assert load_policy(tmp_path)[0].allow == ("sed -n 1,2p notes.txt",)


def test_event_approval_gate_deny_mode_never_prompts():
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, mode="deny")

    assert gate.confirm_command(["rm", "generated.tmp"], "destructive") is False
    assert gate.confirm("Overwrite file", "body", "continue?") is False
    assert channel.get(timeout=0.01) is None


def test_stdio_pump_writes_jsonl_ending_in_terminal_event():
    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    session = EventSession(channel, _FinalAgent(ui))
    session.submit("read-only task")

    out = io.StringIO()
    event_stdio.pump(session, out, io.StringIO(""))

    lines = [line for line in out.getvalue().splitlines() if line]
    assert lines, "expected at least one serialized event line"
    payloads = [json.loads(line) for line in lines]
    for payload in payloads:
        assert "type" in payload
    assert payloads[0] == {"type": "hello", "protocol_version": 1}
    assert payloads[-1]["type"] == "final"


if __name__ == "__main__":  # pragma: no cover - manual smoke helper
    pytest.main([__file__, "-q"])


class _ResumableAgent:
    """Minimal agent standing in for LocalAgent.resume()."""

    def __init__(self, result: str | None) -> None:
        self._result = result
        self.control = TaskControl()

    def resume(self) -> str | None:
        return self._result


def test_submit_resume_returns_agent_result():
    channel = FrontendChannel()
    session = EventSession(channel, _ResumableAgent("finished the task"))
    session.submit_resume()

    _drain(session)

    assert session.error is None
    assert session.result == "finished the task"


def test_submit_resume_without_checkpoint_emits_error_event():
    channel = FrontendChannel()
    session = EventSession(channel, _ResumableAgent(None))
    session.submit_resume()

    events = _drain(session)

    assert session.result is None
    assert any(
        isinstance(event, ErrorEvent) and "checkpoint" in event.message
        for event in events
    )


def test_frontend_gate_reminds_when_a_command_approval_waits_unanswered(monkeypatch):
    sent = []
    monkeypatch.setattr("kernel.sandbox.approvals._REMINDER_DELAY", 0.01)
    monkeypatch.setattr("kernel.sandbox.approvals.subprocess.Popen", lambda *a, **k: sent.append(a))
    monkeypatch.setattr("kernel.sandbox.approvals.subprocess.run", lambda *a, **k: sent.append(a))

    timer = EventApprovalGate(FrontendChannel()).waiting_confirm_command()
    timer.join(2)

    assert sent


def test_frontend_gate_reminder_is_cancelled_once_the_answer_arrived(monkeypatch):
    sent = []
    monkeypatch.setattr("kernel.sandbox.approvals._REMINDER_DELAY", 0.05)
    monkeypatch.setattr("kernel.sandbox.approvals.subprocess.Popen", lambda *a, **k: sent.append(a))
    monkeypatch.setattr("kernel.sandbox.approvals.subprocess.run", lambda *a, **k: sent.append(a))

    timer = EventApprovalGate(FrontendChannel()).waiting_confirm_command()
    timer.cancel()
    timer.join(1)

    assert not sent


_HIDDEN = "\x1b[8mhidden\x1b[28m \u202egpj.exe\u200b"


def _requested(channel: FrontendChannel, call, **response):
    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    request = channel.get(timeout=2.0)
    channel.respond(request.request_id, **response)
    worker.join(timeout=2.0)
    return request


def _assert_visible(*texts: str) -> None:
    for text in texts:
        assert not {"\x1b", "\u202e", "\u200b"} & set(text), repr(text)
        assert "\\x1b" in text, repr(text)


def test_event_approval_gate_shows_control_characters_and_saves_no_escaped_text(tmp_path):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)
    command = ["node", "a\x1b.js"]

    request = _requested(channel, lambda: gate.confirm_command(command, _HIDDEN), approved=True, remember=True)
    gate.commit_remembered_rule()

    _assert_visible(request.subject["command"], request.subject["reason"], request.remember_pattern)
    assert load_policy(tmp_path)[0].decide(command) == "allow"


def test_event_approval_gate_shows_control_characters_in_file_and_fetch_dialogs():
    channel = FrontendChannel()
    gate = EventApprovalGate(channel)

    plain = _requested(channel, lambda: gate.confirm(_HIDDEN, f"a\r\n\tb {_HIDDEN}", "q"), approved=False)
    _assert_visible(plain.title, plain.body)
    assert plain.body.startswith("a\n\tb ")

    body = f"The agent wants to overwrite a{_HIDDEN}.py:\n\n+x = 1 {_HIDDEN}"
    overwrite = _requested(channel, lambda: gate.confirm("File overwrite", body, "q"), approved=False)
    _assert_visible(overwrite.subject["path"], overwrite.subject["diff"])

    fetch = _requested(channel, lambda: gate.confirm_fetch_domain(_HIDDEN, _HIDDEN), value="deny")
    _assert_visible(fetch.title, fetch.body, fetch.options[1]["label"])
    assert [option["value"] for option in fetch.options] == ["once", "always", "deny"]


def test_a_question_about_a_command_in_a_subfolder_names_the_folder(tmp_path):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)

    request = _requested(channel, lambda: gate.confirm_command(["make", "all"], "r", folder="b\u202e"), approved=False)

    assert request.subject["command"] == "make all  # in folder / в папке: 'b\\u202e'"


@pytest.mark.parametrize("argument, other", [("*", "other.py"), ("a?.js", "ab.js"), ("[ab].js", "a.js")])
def test_a_remembered_rule_covers_only_the_approved_argv(tmp_path, argument, other):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)
    command = ["python3", argument]

    request = _requested(channel, lambda: gate.confirm_command(command, "r"), approved=True, remember=True)
    gate.commit_remembered_rule()

    policy = load_policy(tmp_path)[0]
    assert policy.allow == (request.remember_pattern,)
    assert policy.decide(command) == "allow"
    assert policy.decide(["python3", other]) is None


@pytest.mark.parametrize("argument", ["old backup", "", "a\nb"])
def test_no_rule_is_offered_for_an_argument_that_a_rule_would_split(tmp_path, argument):
    channel = FrontendChannel()
    gate = EventApprovalGate(channel, workspace=tmp_path)

    request = _requested(channel, lambda: gate.confirm_command(["node", argument, "x"], "r"), approved=False)

    assert request.remember_pattern is None
