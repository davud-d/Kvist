# -*- coding: utf-8 -*-
"""Questions the person left behind: found on the next visit, answered once, and only by their owner."""
from __future__ import annotations

import json

from conftest import eventually
from test_screens import sign_in_as
from test_tasks_api import relay, runner, signed_in

ASK = {"type": "input_request", "request_id": "d1", "kind": "confirm", "title": "Dangerous command", "body": "",
       "timeout_seconds": 120, "subject": {"kind": "command", "command": "rm -rf build", "reason": "deletes"}}
CLOSED = {"type": "input_closed", "request_id": "d1", "reason": "timeout"}


def receive(ws, kind: str) -> dict:
    return next(message for message in iter(ws.receive_json, None) if message["type"] == kind)


def left(client) -> list[tuple[str, bool]]:
    return [(item["request"]["request_id"], item["open"]) for item in client.get("/api/questions").json()]


def test_a_late_yes_is_a_message_that_allows_exactly_that_command(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    client.post("/api/tasks", json={"goal": "first"})
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        receive(ws, "start_task")
        task_id = client.get("/api/tasks").json()[0]["id"]
        relay(ws, task_id, {"type": "task_state", "state": "awaiting_input"})
        relay(ws, task_id, ASK)
        eventually(lambda: left(client) == [("d1", True)])
        # While it is open the answer goes to the agent itself, not here.
        assert client.post(f"/api/questions/{task_id}/d1", json={"approved": True}).status_code == 409

        relay(ws, task_id, CLOSED)
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        eventually(lambda: left(client) == [("d1", False)])
        assert client.post(f"/api/questions/{task_id}/d1", json={"approved": True}).json() == {"ok": True}

        sent = json.loads(receive(ws, "message")["text"])
        assert sent["type"] == "kvist-approved-goal" and sent["command"] == "rm -rf build"
        shown = [e["event"]["text"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]
                 if e["event"]["type"] == "user"]
        assert "rm -rf build" in shown[-1] and "kvist-approved-goal" not in shown[-1]
        assert left(client) == []
        assert client.post(f"/api/questions/{task_id}/d1", json={"approved": True}).status_code == 409


def test_a_late_no_is_remembered_and_sends_nothing(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    client.post("/api/tasks", json={"goal": "first"})
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        receive(ws, "start_task")
        task_id = client.get("/api/tasks").json()[0]["id"]
        for event in (ASK, CLOSED):
            relay(ws, task_id, event)
        eventually(lambda: left(client) == [("d1", False)])
        before = len(client.get(f"/api/tasks/{task_id}/events").json()["events"])
        assert client.post(f"/api/questions/{task_id}/d1", json={"approved": False}).json() == {"ok": True}
        assert left(client) == []
        assert len(client.get(f"/api/tasks/{task_id}/events").json()["events"]) == before + 1

        # Someone else neither sees the question nor may answer it.
        relay(ws, task_id, {**ASK, "request_id": "d2"})
        relay(ws, task_id, {**CLOSED, "request_id": "d2"})
        eventually(lambda: left(client) == [("d2", False)])
        sign_in_as(client, engine, "other", 2)
        assert left(client) == []
        assert client.post(f"/api/questions/{task_id}/d2", json={"approved": True}).status_code == 404
