from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace

import pytest

from kvist_web.events import EventBroker
from kvist_web.processes import SessionProcess
from kvist_web.protocol import ExecutionState
from kvist_web.runtime.local import LocalRuntime

# `/council` and `/best-of` reach the core as a goal line (UI_API.md section 8c). The core answers with the turn's
# events, `turn_end`, then `command_result`; a refused command answers with `command_result` alone.

_CORE = r'''
import json
import sys

def emit(event):
    print(json.dumps(event), flush=True)

emit({"type": "hello", "protocol_version": 1, "session": "one"})
for line in sys.stdin:
    payload = json.loads(line)
    if payload.get("type") != "goal":
        continue
    text = payload["text"].strip()
    if text == "/council":
        emit({"type": "command_result", "name": "council", "ok": False, "message": "Usage: /council <question>", "effects": {}})
        continue
    emit({"type": "council_started", "council_id": "c1", "question": "q", "members": []})
    emit({"type": "bestof_status", "run_id": "r1", "executor_id": "e1", "state": "running"})
    emit({"type": "council_verdict", "council_id": "c1", "chosen": "security", "decision": "d", "reason": "r", "dissent": []})
    emit({"type": "final", "message": "## council\n\nuse security", "user_messages": [], "outcome": "done"})
    emit({"type": "turn_end"})
    emit({"type": "command_result", "name": "council", "ok": True, "message": "council: decision chosen", "effects": {}})
'''


def _process(tmp_path):
    core = tmp_path / "council-core"
    core.write_text(f"#!{sys.executable}\n{_CORE}", encoding="utf-8")
    core.chmod(0o755)
    broker = EventBroker()
    process = SessionProcess(server_id="local", workspace=tmp_path, session="one", broker=broker,
                             command=[sys.executable, str(core)])
    return process, broker


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true")


def _types(broker):
    return [envelope.event["type"] for envelope in broker.after(0, timeout=0)]


def test_a_council_turn_ends_finished_and_its_command_result_changes_nothing(tmp_path):
    process, broker = _process(tmp_path)
    try:
        process.send_goal("/council which one?")
        _wait_for(lambda: "command_result" in _types(broker))
        assert process.snapshot().state == ExecutionState.FINISHED
        assert _types(broker).index("turn_end") < _types(broker).index("command_result")
    finally:
        process.terminate()


def test_a_refused_turn_command_leaves_the_session_idle_not_running(tmp_path):
    process, broker = _process(tmp_path)
    try:
        process.send_goal("/council")
        _wait_for(lambda: "command_result" in _types(broker))
        _wait_for(lambda: process.snapshot().state == ExecutionState.IDLE)
        assert "turn_end" not in _types(broker)
        # The session takes the next goal: nothing is waiting for a turn that never began.
        process.send_goal("/council now with a question")
        _wait_for(lambda: process.snapshot().state == ExecutionState.FINISHED)
    finally:
        process.terminate()


def test_the_live_only_best_of_events_are_not_marked_durable(tmp_path):
    process, broker = _process(tmp_path)
    try:
        process.send_goal("/council which one?")
        _wait_for(lambda: "command_result" in _types(broker))
        durable = {envelope.event["type"]: envelope.durable for envelope in broker.after(0, timeout=0)}
        assert durable["bestof_status"] is False
        assert durable["council_verdict"] is True
        assert durable["final"] is True
        for kind in ("executor_activity", "bestof_diff"):
            process._handle_event({"type": kind, "run_id": "r1"})
        assert [envelope.durable for envelope in broker.after(0, timeout=0)][-2:] == [False, False]
    finally:
        process.terminate()


_UNDO_CORE = r'''
import json
import sys

def emit(event):
    print(json.dumps(event), flush=True)

emit({"type": "hello", "protocol_version": 1, "session": "one"})
for line in sys.stdin:
    payload = json.loads(line)
    emit({"type": "debug", "message": json.dumps(payload)})
    if payload.get("type") == "goal":
        emit({"type": "live_start"})
        emit({"type": "status", "status": "working", "step": 1})
'''


def test_an_undo_reaches_an_idle_core_as_a_command_and_a_working_one_as_a_control_message(tmp_path):
    core = tmp_path / "undo-core"
    core.write_text(f"#!{sys.executable}\n{_UNDO_CORE}", encoding="utf-8")
    broker = EventBroker()
    process = SessionProcess(server_id="local", workspace=tmp_path, session="one", broker=broker,
                             command=[sys.executable, str(core)])
    received = lambda: [json.loads(envelope.event["message"]) for envelope in broker.after(0, timeout=0)
                        if envelope.event["type"] == "debug"]
    try:
        process.start()
        process.undo_remembered("w_1")
        _wait_for(lambda: len(received()) == 1)
        assert received()[0] == {"type": "command", "name": "memory", "args": ["undo", "w_1"]}
        assert process.snapshot().state == ExecutionState.IDLE

        process.send_goal("write full paths")
        process.undo_remembered("w_2")
        _wait_for(lambda: len(received()) == 3)
        assert received()[2] == {"type": "undo_remembered", "line_id": "w_2"}
    finally:
        process.terminate()


def test_an_undo_starts_the_core_of_a_conversation_that_has_none(tmp_path, monkeypatch):
    core = tmp_path / "undo-core"
    core.write_text(f"#!{sys.executable}\n{_UNDO_CORE}", encoding="utf-8")
    asked = []
    runtime = LocalRuntime.__new__(LocalRuntime)
    process = SessionProcess(server_id="local", workspace=tmp_path, session="one", broker=EventBroker(),
                             command=[sys.executable, str(core)])
    runtime.supervisor = SimpleNamespace(get_or_start=lambda *_: process, find=lambda *_: None)
    monkeypatch.setattr(runtime, "_workspace", lambda workspace: tmp_path)
    monkeypatch.setattr(process, "undo_remembered", asked.append)
    try:
        assert runtime.control("w", "one", "undo_remembered", line_id="w_1")["state"] == ExecutionState.IDLE
        assert asked == ["w_1"]
        with pytest.raises(ValueError, match="no running process"):
            runtime.control("w", "one", "pause")
    finally:
        process.terminate()


_SIDE_CORE = r'''
import json
import sys

def emit(event):
    print(json.dumps(event), flush=True)

emit({"type": "hello", "protocol_version": 1, "session": "one"})
for line in sys.stdin:
    payload = json.loads(line)
    emit({"type": "debug", "message": json.dumps(payload)})
    if payload.get("type") == "goal":
        emit({"type": "live_start"})
        emit({"type": "status", "status": "working", "step": 1})
    if payload.get("name") == "btw":
        emit({"type": "btw", "btw_id": "b1", "question": payload["args"][0], "state": "started", "text": ""})
        emit({"type": "btw", "btw_id": "b1", "question": payload["args"][0], "state": "done", "text": "fine"})
        emit({"type": "command_result", "name": "btw", "ok": True, "message": "fine", "effects": {"btw_id": "b1"}})
'''


def test_btw_goes_to_a_working_core_and_changes_nothing_about_its_turn(tmp_path):
    core = tmp_path / "side-core"
    core.write_text(f"#!{sys.executable}\n{_SIDE_CORE}", encoding="utf-8")
    broker = EventBroker()
    process = SessionProcess(server_id="local", workspace=tmp_path, session="one", broker=broker,
                             command=[sys.executable, str(core)])
    received = lambda: [json.loads(envelope.event["message"]) for envelope in broker.after(0, timeout=0)
                        if envelope.event["type"] == "debug"]
    try:
        process.start()
        # A core started only to be asked about its conversation does not leave the page "starting".
        states = [envelope.event["state"] for envelope in broker.after(0, timeout=0)
                  if envelope.event["type"] == "agent.state_changed"]
        assert states[-1] == "idle"
        process.send_goal("work")
        _wait_for(lambda: process.snapshot().last_event_type == "status")
        process.command("btw", ["how is it / going?"])
        _wait_for(lambda: "command_result" in _types(broker))
        assert received()[1] == {"type": "command", "name": "btw", "args": ["how is it / going?"]}
        assert process.snapshot().state == ExecutionState.RUNNING
        side = [envelope for envelope in broker.after(0, timeout=0)
                if envelope.event["type"] in ("btw", "command_result")]
        assert [envelope.durable for envelope in side] == [False, False, False]
        process.command("btw_stop", ["b1"])
        _wait_for(lambda: len(received()) == 3)
        assert received()[2] == {"type": "btw_stop", "btw_id": "b1"}
    finally:
        process.terminate()


def test_a_btw_result_does_not_unlock_a_model_change_in_flight(tmp_path):
    process, _broker = _process(tmp_path)
    try:
        process.start()
        process.command("effort", ["low"])
        process._handle_event({"type": "command_result", "name": "btw", "ok": True, "message": "", "effects": {}})
        with pytest.raises(ValueError, match="model change"):
            process.send_goal("next")
    finally:
        process.terminate()


def test_btw_starts_the_core_of_a_conversation_that_has_none_and_stop_does_not(tmp_path, monkeypatch):
    asked = []
    runtime = LocalRuntime.__new__(LocalRuntime)
    process = SimpleNamespace(command=lambda name, args: asked.append((name, args)))
    runtime.supervisor = SimpleNamespace(get_or_start=lambda *_: process, find=lambda *_: None)
    monkeypatch.setattr(runtime, "_workspace", lambda workspace: tmp_path)
    assert runtime.command("w", "one", "btw_stop", ["b1"]) == {"ok": True}
    assert asked == []
    runtime.command("w", "one", "btw", ["how"])
    assert asked == [("btw", ["how"])]
