# -*- coding: utf-8 -*-
"""Esc and what is written while Kvist works: the stop is at once, words join the run, a hasty message comes back."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from kernel.agent import agent_model
from kernel.agent.steering import Steering
from kernel.protocol.event_session import EventSession
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.frontend_protocol import FrontendChannel
from kernel.session.agent_logging import get_btw_path, get_journal_path, get_native_path, get_state_path
from kernel.session.session_events import JournalingUI
from kernel.tests.conftest import AllowAllApprovals
from kernel.tests.test_event_stdio_commands import _Agent, _finish, _serve
from kernel.tests.test_native_tools import _call, _response


def _wait(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert condition()


def _delta(content=None, reasoning=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


class _Provider:
    """Each turn is a response, a list of stream chunks, or a function giving either; ``None`` in a list hangs."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        if "response_format" in kwargs or "page now" in str(kwargs["messages"][-1]["content"]):
            # The memory's own reading of the person's messages, on its own thread.
            return _response("{}")
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        turn = self.turns.pop(0)
        turn = turn() if callable(turn) else turn
        return self._stream(turn) if isinstance(turn, list) else turn

    @staticmethod
    def _stream(chunks):
        for chunk in chunks:
            if chunk is None:
                time.sleep(8)
                return
            yield chunk


@pytest.fixture
def live(agent_factory, tmp_path, monkeypatch):
    """An agent behind an event session, as an interface drives it."""
    monkeypatch.setattr(agent_model, "native_tools_verdict", lambda agent, model: (True, "probe_ok"))
    (tmp_path / "a.py").write_text("print(1)\n", encoding="utf-8")
    agent = agent_factory(provider="openrouter", fast_model="m", smart_model="m", stream=True, interactive=True, max_steps=8)
    channel = FrontendChannel()
    agent._ui = JournalingUI(EventStreamUI(channel), agent._journal)
    session = EventSession(channel, agent)
    seen: list[dict] = []

    def ask(goal: str, role: str = "coder", stop_when=None, unsend: bool = True) -> list[dict]:
        events: list[dict] = []
        session.submit(goal, routed_role=role)
        stopped = False
        for event in session.events():
            events.append(event.to_dict())
            if stop_when is not None and not stopped and stop_when(events[-1]):
                stopped = True
                session.interrupt(unsend=unsend)
        seen.extend(events)
        return events

    return SimpleNamespace(agent=agent, session=session, ask=ask)


def _files(agent) -> dict:
    return {
        name: path(agent, agent.current_session).read_bytes() if path(agent, agent.current_session).exists() else b""
        for name, path in (("document", get_state_path), ("native", get_native_path), ("journal", get_journal_path), ("card", get_btw_path))
    }


def _kinds(events) -> list[str]:
    return [event["type"] for event in events]


THINKING = [_delta(reasoning="Let me think about it at length"), None]


# ── the stop ────────────────────────────────────────────────────────────────


def test_a_cut_answer_stays_in_the_conversation_and_the_next_message_goes_on(live):
    live.agent.client = _Provider([_delta("The answer begins"), None], [_delta("Fine, shorter.")])

    began = time.monotonic()
    events = live.ask("explain a.py", stop_when=lambda e: "The answer begins" in json.dumps(e))

    assert time.monotonic() - began < 5, "a silent stream does not hold the stop"
    final = next(e for e in events if e["type"] == "final")
    assert final["paused"] and final["message"] == "Stopped · What should Kvist do instead?"
    assert "unsent" not in _kinds(events), "words were shown: this is a stop"

    live.ask("shorter")
    sent = live.agent.client.requests[-1]["messages"]
    cut = next(i for i, m in enumerate(sent) if m["role"] == "assistant" and m["content"] == "The answer begins")
    assert "stopped you" in sent[cut + 1]["content"] and "shorter" in sent[-1]["content"]


def test_the_running_command_ends_and_background_jobs_stay(live):
    slow = {"command": ["sleep", "30"], "purpose": "wait", "network": True, "justification": "test"}
    live.agent.executor._approvals = live.agent.executor._terminal._approvals = SimpleNamespace(
        **{name: (lambda *a, **k: True) for name in ("confirm_command", "confirm", "confirm_capability")},
        commit_remembered_rule=lambda: None, waiting_confirm_command=lambda: None, auto_active=False,
    )
    live.agent.config.stream = False
    live.agent.client = _Provider(
        _response(calls=[_call("c1", "run_shell", **{**slow, "background": True})]),
        _response(calls=[_call("c2", "run_shell", **slow)]),
    )

    threading.Timer(2.5, lambda: live.session.interrupt()).start()
    began = time.monotonic()
    live.ask("run it")

    assert time.monotonic() - began < 15
    assert live.agent.control.state == "paused"
    jobs = live.agent.executor.jobs
    assert [jobs.get(i).status for i in jobs.ids()] == ["running"]
    jobs.stop_all()


@pytest.mark.parametrize(("code", "told"), [
    ("import time; time.sleep(30)", ["It had printed nothing by then", '"stdout": "no output"']),
    ("import time; print('3 passed, error 503', flush=True); time.sleep(30)", ["what it had printed by then", "3 passed, error 503"]),
])
def test_the_model_is_told_that_the_person_stopped_the_command(live, trusted_python_name, code, told):
    live.agent.executor._approvals = live.agent.executor._terminal._approvals = AllowAllApprovals()
    live.agent.config.stream = False
    command = {"command": [trusted_python_name, "-c", code], "purpose": "wait", "network": True, "justification": "test"}
    live.agent.client = _Provider(_response(calls=[_call("c1", "run_shell", **command)]), _response("fine"))

    threading.Timer(2.0, lambda: live.session.interrupt()).start()
    events = live.ask("run it")
    live.ask("what did it print?")

    result = next(m["content"] for m in live.agent.client.requests[-1]["messages"] if m["role"] == "tool")
    assert "Stopped by the person: the command did not complete" in result
    assert "neither failed nor was refused" in result and all(part in result for part in told)
    assert next(e for e in events if e["type"] == "action_result")["summary"] == "Command stopped"


def test_an_open_dialog_closes_and_allows_nothing(live):
    answers = []

    def ask():
        answers.append(live.agent._ui.confirm("Delete it?", "a.py"))
        return _response("done")

    live.agent.config.stream = False
    live.agent.client = _Provider(ask)
    events = live.ask("delete a.py", stop_when=lambda e: e["type"] == "input_request")

    assert answers in ([], [False]) and "input_closed" in _kinds(events)


# ── taking a message back ───────────────────────────────────────────────────


@pytest.mark.parametrize("role", ["coder", "chat"])
def test_a_message_stopped_while_the_model_thinks_never_was(live, role):
    live.agent.client = _Provider([_delta("Hello.")], list(THINKING), [_delta("Good.")])
    live.ask("hello", role=role)
    before, history, state = _files(live.agent), list(live.agent._session_history), live.agent.control.state

    began = time.monotonic()
    # By the clock: a chat may hold its thinking back, so no event says that the model has begun.
    threading.Timer(0.7, lambda: live.session.interrupt(unsend=True)).start()
    events = live.ask("a mesage with a typo", role=role)

    assert time.monotonic() - began < 5, "a model that thinks in silence does not hold the stop"
    assert [e["text"] for e in events if e["type"] == "unsent"] == ["a mesage with a typo"]
    assert _files(live.agent) == before
    assert live.agent._session_history == history and live.agent.control.state == state
    assert live.agent._peek_checkpoint() is None

    live.ask("a message without one", role=role)
    sent = json.dumps(live.agent.client.requests[-1]["messages"])
    assert "mesage" not in sent and "Hello." in sent and "without one" in sent


def test_a_correction_taken_back_leaves_the_stopped_task_as_it_stood(live):
    live.agent.client = _Provider([_delta("The answer begins"), None], list(THINKING), [_delta("Blue.")])
    live.ask("paint it red", stop_when=lambda e: "The answer begins" in json.dumps(e))
    _wait(lambda: live.agent._listener._thread is None)
    before = _files(live.agent)

    events = live.ask("no, bleu", stop_when=lambda e: e["type"] == "reasoning_chunk")

    assert "unsent" in _kinds(events) and _files(live.agent) == before
    assert live.agent.control.state == "paused"
    live.ask("no, blue")
    sent = json.dumps(live.agent.client.requests[-1]["messages"])
    assert "bleu" not in sent and "The answer begins" in sent and "no, blue" in sent


def test_a_first_meeting_with_a_model_does_not_hold_the_stop(live, monkeypatch):
    monkeypatch.setattr(agent_model, "native_tools_verdict", lambda agent, model: (time.sleep(4), (True, "probe_ok"))[1])
    live.agent.client = _Provider()

    def stop():
        live.session.steer("s1", "one more thing")
        live.session.interrupt(unsend=True)

    threading.Timer(0.7, stop).start()
    began = time.monotonic()
    events = live.ask("hello there")

    assert time.monotonic() - began < 3 and "unsent" in _kinds(events)
    assert live.session.unheard() == ["s1"], "a stopped turn takes no more words"


def test_an_interface_that_does_not_ask_for_it_only_stops(live):
    live.agent.client = _Provider(list(THINKING))
    events = live.ask("hi there", stop_when=lambda e: e["type"] == "reasoning_chunk", unsend=False)
    assert "unsent" not in _kinds(events) and live.agent._peek_checkpoint() is not None


def test_a_turn_that_did_something_is_not_taken_back(live):
    live.agent.client = _Provider(_response(calls=[_call("c1", "read_file", path="a.py")]), list(THINKING))
    live.agent.config.stream = False
    live.agent.client.turns[1] = lambda: (live.session.interrupt(unsend=True), time.sleep(3), _response("x"))[2]
    events = live.ask("read a.py")
    assert "unsent" not in _kinds(events) and live.agent.control.state == "paused"


# ── words for a running turn ────────────────────────────────────────────────


def test_what_the_person_writes_reaches_the_next_request(live):
    live.agent.config.stream = False
    live.agent.client = _Provider(
        lambda: (live.agent.steering.offer("s1", "and keep the comments"), _response(calls=[_call("c1", "read_file", path="a.py")]))[1],
        _response("done"),
    )
    events = live.ask("tidy a.py")

    first, second = live.agent.client.requests
    assert "keep the comments" not in json.dumps(first["messages"])
    assert "the person wrote: and keep the comments" in second["messages"][-1]["content"]
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert [(e["id"], e["state"]) for e in events if e["type"] == "steer"] == [("s1", "taken")]
    assert b"keep the comments" in _files(live.agent)["journal"], "a reopened session shows it"


def test_the_persons_ban_on_changes_holds_from_the_next_step(live):
    live.agent.config.stream = False
    live.agent.client = _Provider(
        lambda: (live.agent.steering.offer("s1", "stop, do not modify anything"), _response(calls=[_call("c1", "read_file", path="a.py")]))[1],
        _response(calls=[_call("c2", "write_file", path="b.py", content="x")]),
        _response("left as it is"),
    )
    live.ask("create b.py")
    assert not (live.agent.executor.workspace / "b.py").exists()


@pytest.mark.parametrize("text", ["!ls", "/council what now", '{"type": "kvist-image-goal", "text": "x"}', "  "])
def test_what_needs_its_own_turn_is_not_kept(text):
    assert Steering().offer("s1", text) is False


def test_a_path_is_ordinary_words():
    assert Steering().offer("s1", "/home/me/a.py is the one") is True


class _SteeredAgent(_Agent):
    def __init__(self) -> None:
        super().__init__()
        self.steering = Steering()


def _steer(message_id: str, text: str) -> str:
    return json.dumps({"type": "steer", "id": message_id, "text": text})


def test_every_message_gets_one_answer_and_none_leaks_into_the_next_turn():
    agent, reader, out, thread = _serve({}, _SteeredAgent())
    reader.push(_steer("idle", "nobody works"))
    out.wait_for(lambda e: e["type"] == "steer" and e["id"] == "idle")
    agent.release.clear()
    reader.push("long goal")
    _wait(lambda: agent.goals)
    reader.push(_steer("late", "too late"))
    reader.push(_steer("own", "!ls"))
    reader.push(_steer("back", "on second thought"))
    reader.push(json.dumps({"type": "unsteer", "id": "back"}))
    out.wait_for(lambda e: e["type"] == "steer" and e["id"] == "back")
    agent.release.set()
    out.wait_for(lambda e: e["type"] == "steer" and e["id"] == "late")

    said = [(e["id"], e["state"]) for e in out.events() if e["type"] == "steer"]
    assert sorted(said) == [(name, "returned") for name in ("back", "idle", "late", "own")]
    assert agent.steering.take() == []
    _finish(reader, thread)
