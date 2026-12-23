# -*- coding: utf-8 -*-
"""A stdin line that is a JSON object but no known message is refused, never run as a goal.

Plain text lines (and JSON that is not an object) stay goals; every message shape the frontends write keeps
its route. The reader is driven directly with a recording session, then once end to end.
"""
from __future__ import annotations

import json
import queue

import pytest

from kernel.protocol import event_stdio
from kernel.protocol.event_stdio import CommandResultEvent
from kernel.tests.test_event_stdio_commands import _finish, _serve


class _Session:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.emitted: list = []

    def cancel(self) -> None:
        self.calls.append(("cancel",))

    def pause(self) -> None:
        self.calls.append(("pause",))

    def stop_helper(self, agent_id: str) -> None:
        self.calls.append(("stop_helper", agent_id))

    def respond(self, request_id, value=None, approved=None, remember=False) -> None:
        self.calls.append(("respond", request_id, value, approved, remember))

    def emit(self, event) -> None:
        self.emitted.append(event)

    def expect_turn(self) -> None:
        pass

    def abandon_turn(self) -> None:
        pass

    def close(self) -> None:
        self.calls.append(("close",))


def _read(*lines: str):
    session = _Session()
    goal_queue: queue.Queue = queue.Queue()
    event_stdio._read_multi(session, iter(lines), goal_queue)
    items = []
    while not goal_queue.empty():
        items.append(goal_queue.get())
    assert items.pop() is event_stdio._STDIN_EOF
    return session, items


@pytest.mark.parametrize(
    "line",
    [
        {"type": "cancle"},
        {"type": "goal"},
        {"type": "goal", "text": 5},
        {"type": "nonsense", "text": "do things"},
        {"text": "no type at all"},
        {"type": 7},
        {"type": "helper_stop"},
    ],
)
def test_unknown_json_object_is_refused_and_queues_no_goal(line):
    session, items = _read(json.dumps(line))
    refusals = [item for item in items if isinstance(item, CommandResultEvent)]
    assert len(refusals) == 1
    assert refusals[0].ok is False
    assert [item for item in items if isinstance(item, str)] == []
    assert not [c for c in session.calls if c[0] not in ("close",)]


@pytest.mark.parametrize("line", ["plain words", '"hello"', "42", "[1, 2]", "true", "{not json"])
def test_text_and_non_object_json_stay_goals(line):
    _, items = _read(line)
    assert items == [line]


def test_goal_message_with_text_is_a_goal_and_blank_text_is_ignored():
    _, items = _read(json.dumps({"type": "goal", "text": " a\nb "}), json.dumps({"type": "goal", "text": "  "}))
    assert items == ["a\nb"]


def test_every_control_shape_keeps_its_route():
    session, items = _read(
        json.dumps({"type": "cancel"}),
        json.dumps({"type": "pause"}),
        json.dumps({"type": "helper_stop", "agent_id": "h1"}),
        json.dumps({"request_id": "r1", "value": "x"}),
        json.dumps({"request_id": "r2", "approved": True, "remember": True}),
        json.dumps({"type": "takeover"}),
    )
    assert [c for c in session.calls if c[0] != "close"] == [
        ("cancel",),
        ("pause",),
        ("stop_helper", "h1"),
        ("respond", "r1", "x", None, False),
        ("respond", "r2", None, True, True),
    ]
    assert items == []


def test_command_and_turn_goal_shapes_keep_their_route():
    _, items = _read(
        json.dumps({"type": "command", "name": "role", "args": ["coder"]}),
        "/council what now",
        json.dumps({"type": "goal", "text": "/council again"}),
    )
    assert [(i.name, i.args) for i in items] == [("role", ["coder"]), ("council", ["what now"]), ("council", ["again"])]


def test_end_to_end_typo_is_answered_and_the_process_keeps_serving():
    agent, reader, out, thread = _serve({})
    reader.push(json.dumps({"type": "cancle"}))
    refusal = out.wait_for(lambda e: e["type"] == "command_result" and e["ok"] is False)
    assert "cancle" in refusal["message"]
    reader.push("real goal")
    out.wait_for(lambda e: e["type"] == "turn_end")
    _finish(reader, thread)
    assert agent.goals == [("real goal", None)]
