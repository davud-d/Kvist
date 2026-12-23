# -*- coding: utf-8 -*-
"""Tasks API and the browser's event stream, with a hand-driven runner on the gateway."""
from __future__ import annotations

import httpx
import pytest
from conftest import dev_login, eventually, make_subscription, settle
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from kvist_cloud import tasks
from kvist_cloud.db import make_session_factory, session_scope, utcnow
from kvist_cloud.models import FunnelEvent, Task, TaskStatus, User

KEY = "sk-tasks-canary-0123456789abcdef"
ORIGIN = {"origin": "http://127.0.0.1:8740"}


def deepseek_ok(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"is_available": True})


def signed_in(client_factory, engine, subscription: bool = True, key: bool = True):
    client = client_factory(deepseek_ok, AUTH_DEV_LOGIN="true")
    dev_login(client)
    settle(client)
    if subscription:
        with session_scope(make_session_factory(engine)) as db:
            make_subscription(db, db.scalars(select(User)).one(), "trial")
    if key:
        assert client.post("/api/model-key", json={"provider": "deepseek", "key": KEY}).json()["ok"]
    return client


def browser_headers(client) -> dict[str, str]:
    """What a browser sends with a WebSocket; the test client does not add cookies by itself."""
    cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    return {**ORIGIN, "cookie": cookie}


def runner(client, fake_provider):
    return client.websocket_connect("/gateway/ws", headers={"Authorization": f"Bearer {fake_provider.tokens['m1']}"})


def status(engine, task_id: int) -> str:
    with session_scope(make_session_factory(engine)) as db:
        return db.get(Task, task_id).status


def relay(ws, task_id: int, event: dict) -> None:
    ws.send_json({"type": "event", "task_id": task_id, "event": event})


WRITE = {"type": "action_result", "step": 1, "action_type": "write_file", "ok": True, "summary": "Wrote 1 line",
         "path": "app.py", "lines_added": 1, "lines_removed": 0, "call_id": "c1",
         "patch": "--- /dev/null\n+++ b/app.py\n@@ -0,0 +1 @@\n+print(1)\n"}


def test_a_task_needs_a_subscription_and_a_key(client_factory, engine):
    client = signed_in(client_factory, engine, subscription=False, key=False)
    assert client.post("/api/tasks", json={"goal": "x"}).json()["error"]["code"] == "no_subscription"
    with session_scope(make_session_factory(engine)) as db:
        user = db.scalars(select(User)).one()
        make_subscription(db, user, "trial")
        # An account that chose a provider but has no key; one that chose nothing runs on the built-in model.
        user.model_provider = "deepseek"
    assert client.post("/api/tasks", json={"goal": "x"}).json()["error"]["code"] == "no_key"


def test_used_up_hours_refuse_a_new_task(client_factory, engine):
    client = signed_in(client_factory, engine, subscription=False)
    with session_scope(make_session_factory(engine)) as db:
        make_subscription(db, db.scalars(select(User)).one(), "trial", hours=0)
    response = client.post("/api/tasks", json={"goal": "x"})
    assert (response.status_code, response.json()["error"]["code"]) == (402, "no_hours")


@pytest.mark.parametrize("url", ["ftp://example.com/r", "git@github.com:a/b.git", "https://user:pw@github.com/a/b"])
def test_repository_link_must_be_https(client_factory, engine, url):
    client = signed_in(client_factory, engine)
    assert client.post("/api/tasks", json={"goal": "x", "repo_url": url}).json()["error"]["code"] == "bad_repo"


def test_new_task_wakes_a_sleeping_machine(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    fake_provider.calls.clear()
    created = client.post("/api/tasks", json={"goal": "explain the project"})
    assert created.status_code == 201
    assert created.json()["status"] == TaskStatus.STARTING
    settle(client)
    assert ("wake", "m1") in fake_provider.calls
    with session_scope(make_session_factory(engine)) as db:
        steps = [row.step for row in db.scalars(select(FunnelEvent))]
    assert steps == ["signed_in", "terms_accepted", "key_valid", "first_task_started"]


def test_task_life_through_the_runner(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "write app.py", "repo_url": ""}).json()["id"]
        start = ws.receive_json()
        assert (start["type"], start["task_id"], start["goal"]) == ("start_task", task_id, "write app.py")
        relay(ws, task_id, {"type": "hello", "protocol_version": 1})
        relay(ws, task_id, {"type": "stream_chunk", "stream_id": "s", "text": "thinking"})
        relay(ws, task_id, WRITE)
        relay(ws, task_id, {"type": "final", "message": "Wrote app.py", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)
    task = client.get(f"/api/tasks/{task_id}").json()
    assert (task["final_message"], task["outcome"]) == ("Wrote app.py", "done")
    events = client.get(f"/api/tasks/{task_id}/events").json()["events"]
    # The live snapshot (stream_chunk) is not kept; the significant events are.
    assert [item["event"]["type"] for item in events] == ["user", "hello", "action_result", "final"]
    assert client.get(f"/api/tasks/{task_id}/events?after=2").json()["events"][0]["seq"] == 3
    changes = client.get(f"/api/tasks/{task_id}/changes").json()
    assert changes == [{"path": "app.py", "lines_added": 1, "lines_removed": 0, "patches": [WRITE["patch"]]}]
    assert [row["id"] for row in client.get("/api/tasks").json()] == [task_id]


def test_browser_stream_sends_history_then_live_events(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
        ws.receive_json()
        relay(ws, task_id, {"type": "hello", "protocol_version": 1})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        with client.websocket_connect(f"/api/tasks/{task_id}/stream", headers=browser_headers(client)) as browser:
            first = browser.receive_json()
            assert first["type"] == "task" and first["task"]["status"] == "running"
            assert "balance_seconds" in first["task"]
            # What the person wrote is the first thing in the history, then what the agent did.
            said = browser.receive_json()
            assert said.pop("at") > 0
            assert said == {"type": "event", "seq": 1, "event": {"type": "user", "text": "go"}}
            history = browser.receive_json()
            assert history.pop("at") >= 0
            assert history == {"type": "event", "seq": 2, "event": {"type": "hello", "protocol_version": 1}}
            assert browser.receive_json() == {"type": "history_end"}
            relay(ws, task_id, {"type": "action_output", "step": 1, "output": "building...", "call_id": "c"})
            live = browser.receive_json()
            assert live.pop("at") > 0
            assert live == {"type": "event", "seq": None,
                            "event": {"type": "action_output", "step": 1, "output": "building...", "call_id": "c"}}
            relay(ws, task_id, {"type": "task_state", "state": "awaiting_input", "reason": ""})
            assert browser.receive_json()["event"]["type"] == "task_state"
            change = browser.receive_json()
            assert change["type"] == "task" and change["task"]["status"] == TaskStatus.WAITING_FOR_USER


def test_stream_refuses_other_origins_and_other_people(client_factory, engine):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect(
        f"/api/tasks/{task_id}/stream", headers={**browser_headers(client), "origin": "https://evil.example"}
    ) as browser:
        browser.receive_json()
    assert refused.value.code == 4403
    client.post("/auth/logout")
    with pytest.raises(WebSocketDisconnect) as anonymous, client.websocket_connect(
        f"/api/tasks/{task_id}/stream", headers=ORIGIN
    ) as browser:
        browser.receive_json()
    assert anonymous.value.code == 4401
    assert client.get(f"/api/tasks/{task_id}").status_code == 401


def test_someone_elses_task_is_not_found(client_factory, engine):
    client = signed_in(client_factory, engine)
    with session_scope(make_session_factory(engine)) as db:
        stranger = User(github_id=99, github_login="stranger", terms_accepted_at=utcnow())
        db.add(stranger)
        db.flush()
        machine_id = db.scalars(select(Task.machine_id)).first()
        task = Task(user_id=stranger.id, machine_id=machine_id or 1, goal="secret")
        db.add(task)
        db.flush()
        foreign = task.id
    assert client.get(f"/api/tasks/{foreign}").status_code == 404
    assert client.get(f"/api/tasks/{foreign}/events").status_code == 404
    assert client.post(f"/api/tasks/{foreign}/cancel").status_code == 404
    assert client.patch(f"/api/tasks/{foreign}", json={"title": "mine now"}).status_code == 404
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Task, foreign).title == ""


def test_a_task_can_be_renamed_and_the_name_cleared(client_factory, engine):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "explain the project"}).json()["id"]
    assert client.get(f"/api/tasks/{task_id}").json()["title"] == ""
    renamed = client.patch(f"/api/tasks/{task_id}", json={"title": "  Docs   pass\n"})
    assert renamed.json()["title"] == "Docs pass"
    assert client.get("/api/tasks").json()[0]["title"] == "Docs pass"
    assert client.patch(f"/api/tasks/{task_id}", json={"title": "x" * 121}).json()["error"]["code"] == "title_too_long"
    assert client.get(f"/api/tasks/{task_id}").json()["title"] == "Docs pass"
    assert client.patch(f"/api/tasks/{task_id}", json={"title": ""}).json()["title"] == ""


def test_cancel_before_the_runner_has_it(client_factory, engine):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    assert client.post(f"/api/tasks/{task_id}/cancel").json()["status"] == TaskStatus.CANCELLED


def test_cancel_and_answer_go_to_the_runner(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "ask me"}).json()["id"]
        ws.receive_json()
        relay(ws, task_id, {"type": "hello", "protocol_version": 1})
        early = client.post(f"/api/tasks/{task_id}/input", json={"request_id": "r1", "approved": True})
        assert early.status_code == 409
        relay(ws, task_id, {"type": "task_state", "state": "awaiting_input", "reason": ""})
        eventually(lambda: status(engine, task_id) == TaskStatus.WAITING_FOR_USER)
        assert client.post(f"/api/tasks/{task_id}/input", json={"request_id": "r1", "approved": True}).json()["ok"]
        assert ws.receive_json() == {"type": "input_response", "task_id": task_id,
                                     "response": {"request_id": "r1", "approved": True}}
        # The answer closes the request in the stored history, so a page that reloads it does not ask again.
        closed = [row["event"] for row in client.get(f"/api/tasks/{task_id}/events?after=0").json()["events"]
                  if row["event"]["type"] == "input_closed"]
        assert closed == [{"type": "input_closed", "request_id": "r1", "reason": "answered"}]
        client.post(f"/api/tasks/{task_id}/cancel")
        assert ws.receive_json() == {"type": "control", "task_id": task_id, "action": "cancel"}
        relay(ws, task_id, {"type": "task_state", "state": "cancelled", "reason": ""})
        eventually(lambda: status(engine, task_id) == TaskStatus.CANCELLED)


def test_pause_and_resume(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "long job"}).json()["id"]
        ws.receive_json()
        relay(ws, task_id, {"type": "hello", "protocol_version": 1})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        client.post(f"/api/tasks/{task_id}/pause")
        assert ws.receive_json() == {"type": "control", "task_id": task_id, "action": "pause"}
        relay(ws, task_id, {"type": "final", "message": "Paused.", "user_messages": [], "outcome": "incomplete",
                            "paused": True})
        eventually(lambda: status(engine, task_id) == TaskStatus.PAUSED)
        ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": "finished"})
        resumed = client.post(f"/api/tasks/{task_id}/resume").json()
        assert resumed["status"] == TaskStatus.STARTING
        again = ws.receive_json()
        assert (again["type"], again["task_id"], again["resume"]) == ("start_task", task_id, True)


def legacy(engine, task_id: int) -> None:
    """Make it a task from before projects (no folder of its own choosing): those still run on their old session."""
    with session_scope(make_session_factory(engine)) as db:
        db.get(Task, task_id).project_id = None


def test_a_task_is_a_conversation_it_takes_more_messages(client_factory, engine, fake_provider):
    """After the first answer the person writes again: the same task starts a new run that switches back into
    the conversation (by the core's own session name) and takes the new message."""
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "write app.py", "repo_url": ""}).json()["id"]
        ws.receive_json()
        legacy(engine, task_id)
        relay(ws, task_id, {"type": "hello", "protocol_version": 1, "session": "chat-1"})
        relay(ws, task_id, {"type": "final", "message": "Wrote app.py", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)

        answer = client.post(f"/api/tasks/{task_id}/messages", json={"text": "  now add a test  "})
        assert answer.status_code == 200 and answer.json()["status"] == TaskStatus.STARTING
        start = ws.receive_json()
        assert (start["type"], start["task_id"], start["goal"]) == ("start_task", task_id, "now add a test")
        # The conversation is the session the first run opened, not the fresh one each run begins with.
        assert start["session"] == "chat-1" and start["resume"] is False
        with session_scope(make_session_factory(engine)) as db:
            assert db.get(Task, task_id).pending_text == "now add a test"

        # The old run's exit arriving late must not end the new run.
        ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": "finished"})
        relay(ws, task_id, {"type": "hello", "protocol_version": 1, "session": "chat-2"})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        with session_scope(make_session_factory(engine)) as db:
            assert db.get(Task, task_id).pending_text == ""
        relay(ws, task_id, {"type": "final", "message": "Added the test", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)

        # A third message switches into the same conversation again, whatever session the second run began in.
        client.post(f"/api/tasks/{task_id}/messages", json={"text": "and a README"})
        assert ws.receive_json()["session"] == "chat-1"
        relay(ws, task_id, {"type": "session", "session": "chat-1", "has_checkpoint": True})
        relay(ws, task_id, {"type": "hello", "protocol_version": 1, "session": "chat-3"})
        relay(ws, task_id, {"type": "final", "message": "Done", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)

    events = client.get(f"/api/tasks/{task_id}/events").json()["events"]
    assert [item["event"]["text"] for item in events if item["event"]["type"] == "user"] == [
        "write app.py", "now add a test", "and a README"]


def test_a_message_during_a_turn_goes_to_the_running_agent(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
        ws.receive_json()
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "early"}).status_code == 200
        relay(ws, task_id, {"type": "hello", "protocol_version": 1})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        assert ws.receive_json() == {"type": "message", "task_id": task_id, "text": "early"}
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "also this"}).status_code == 200
        assert ws.receive_json() == {"type": "message", "task_id": task_id, "text": "also this"}
        # The run ended a moment before the message reached it: the message starts the next run instead.
        relay(ws, task_id, {"type": "final", "message": "ok", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)
        ws.send_json({"type": "message_undelivered", "task_id": task_id, "text": "also this"})
        assert ws.receive_json()["goal"] == "also this"


def test_messages_are_for_the_owner_and_need_hours_and_words(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    assert client.post(f"/api/tasks/{task_id + 50}/messages", json={"text": "hi"}).status_code == 404
    assert client.post(f"/api/tasks/{task_id}/messages", json={"text": ""}).status_code == 422
    assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "   "}).status_code == 400


def test_a_command_runs_in_the_conversation_and_what_the_cloud_owns_is_refused(client_factory, engine, fake_provider):
    """`/memory` is Kvist's own command, run in the task's session; the cloud's own (`/provider`) never reach it."""
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
        first = ws.receive_json()
        # Kvist starts without what the cloud runs itself; the runner's own session commands stay.
        assert {"provider", "full-reset", "permissions", "update"} <= set(first["commands_off"])
        assert not {"new", "session", "resume", "memory"} & set(first["commands_off"])
        assert first["command"] is False
        legacy(engine, task_id)

        for name in ("provider", "full-reset", "session", "new", "resume"):
            refused = client.post(f"/api/tasks/{task_id}/commands", json={"name": name})
            assert refused.status_code == 403 and refused.json()["error"]["code"] == "command_unavailable"
        assert client.post(f"/api/tasks/{task_id}/commands", json={"name": "../x"}).status_code == 422

        relay(ws, task_id, {"type": "hello", "protocol_version": 1, "session": "chat-1"})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        sent = client.post(f"/api/tasks/{task_id}/commands", json={"name": "memory", "args": ["list"]})
        assert sent.status_code == 200
        assert ws.receive_json() == {"type": "message", "task_id": task_id, "text": "/memory list", "command": True}

        # Between runs the command starts the next one, in the same session, as a command.
        relay(ws, task_id, {"type": "final", "message": "ok", "user_messages": [], "outcome": "done"})
        eventually(lambda: status(engine, task_id) == TaskStatus.DONE)
        client.post(f"/api/tasks/{task_id}/commands", json={"name": "context"})
        start = ws.receive_json()
        assert (start["goal"], start["command"], start["session"]) == ("/context", True, "chat-1")


def test_the_page_learns_the_commands_from_kvist_less_what_the_cloud_takes_away(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    policy = client.get("/api/commands").json()
    assert policy["manifest"] is None
    assert {"provider", "session", "remote"} <= set(policy["hidden"]) and "memory" not in policy["hidden"]
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
        ws.receive_json()
        commands = [{"name": "memory", "description": "Inspect memory", "via": "core"}]
        mentions = ["@skill:docs", "@mcp-skill:browser", "@file:README.md"]
        relay(ws, task_id, {"type": "manifest", "slash_commands": commands, "plugin_commands": [], "mentions": mentions,
                            "providers": [{"id": "x"}], "themes": {"big": True}})
        eventually(lambda: client.get("/api/commands").json()["manifest"] is not None)
    # The composer needs commands and mentions only.
    assert client.get("/api/commands").json()["manifest"] == {
        "type": "manifest", "slash_commands": commands, "plugin_commands": [], "mentions": mentions}


def test_a_next_message_whose_project_cannot_be_cloned_fails_instead_of_starting_for_ever(
    client_factory, engine, fake_provider
):
    """Dec 10 on prod: the GitHub token stopped working, the first run failed to clone, the person wrote again,
    and that run's clone failure was taken for the previous run ending: the task stayed "starting"."""
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "look at stocks", "repo_url": ""}).json()["id"]
        ws.receive_json()
        ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": None, "reason": "repo_access"})
        eventually(lambda: status(engine, task_id) == TaskStatus.FAILED)

        client.post(f"/api/tasks/{task_id}/messages", json={"text": "look at stocks"})
        assert ws.receive_json()["type"] == "start_task"
        ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": None, "reason": "repo_access"})
        eventually(lambda: status(engine, task_id) == TaskStatus.FAILED)
        assert client.get(f"/api/tasks/{task_id}").json()["reason"] == "repo_access"


@pytest.mark.parametrize("after_reply", [False, True])
def test_generated_title_reaches_list_and_open_session(client_factory, engine, fake_provider, after_reply):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task = client.post("/api/tasks", json={"goal": "What is a quasar?"}).json()
        task_id = task["id"]
        ws.receive_json()
        relay(ws, task_id, {"type": "hello", "session": "core"})
        expected = TaskStatus.RUNNING
        if after_reply:
            relay(ws, task_id, {"type": "message", "markdown": "A bright galactic nucleus."})
            relay(ws, task_id, {"type": "turn_end"})
            expected = TaskStatus.DONE
        eventually(lambda: status(engine, task_id) == expected)
        with client.websocket_connect(f"/api/tasks/{task_id}/stream", headers=browser_headers(client)) as browser:
            while browser.receive_json()["type"] != "history_end":
                pass
            relay(ws, task_id, {"type": "session_title", "session": "core", "title": "  Про\n квазары "})
            assert browser.receive_json()["event"]["type"] == "session_title"
            update = browser.receive_json()
            assert update["type"] == "task"
            assert (update["task"]["title"], update["task"]["status"]) == ("Про квазары", expected)
        assert client.get("/api/tasks").json()[0]["title"] == "Про квазары"
        assert client.get(f"/api/sessions/{task['public_id']}").json()["title"] == "Про квазары"
        relay(ws, task_id, {"type": "session_title", "session": "core", "title": "New topic"})
        eventually(lambda: client.get("/api/tasks").json()[0]["title"] == "New topic")
        client.patch(f"/api/tasks/{task_id}", json={"title": "Mine"})
        relay(ws, task_id, {"type": "session_title", "session": "core", "title": "Late"})
        events_url = f"/api/tasks/{task_id}/events"
        eventually(lambda: client.get(events_url).json()["events"][-1]["event"].get("title") == "Late")
        assert client.get(f"/api/tasks/{task_id}").json()["title"] == "Mine"


def test_title_migration_recovers_only_unnamed_sessions(database_url, db):
    from alembic import command
    from conftest import make_machine, make_task, make_user

    from kvist_cloud.db import alembic_config
    from kvist_cloud.models import TaskEvent

    config = alembic_config(database_url)
    user = make_user(db)
    machine = make_machine(db, user)
    for name in ("", "Mine"):
        task = make_task(db, user, machine)
        task.title = name
        db.add(TaskEvent(task_id=task.id, seq=1, type="session_title", payload={"title": "Generated"}))
    db.commit()
    command.downgrade(config, "0022")
    command.upgrade(config, "head")
    assert list(db.scalars(select(Task.title).order_by(Task.id))) == ["Generated", "Mine"]
    assert list(db.scalars(select(Task.title_manual).order_by(Task.id))) == [False, True]


def test_messages_written_while_the_agent_starts_wait_and_go_to_it_in_order(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "first"}).json()["id"]
    for text in ("second", "third"):
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": text}).status_code == 200
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        start = next(message for message in iter(ws.receive_json, None) if message["type"] == "start_task")
        assert start["goal"] == "first"
        relay(ws, task_id, {"type": "hello", "session": "s1"})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
        # One written between the agent's hello and its turn stands behind the two that already wait.
        client.post(f"/api/tasks/{task_id}/messages", json={"text": "between"})
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        # (the folder of the default project may be announced to the machine in between)
        said = (m for m in iter(ws.receive_json, None) if m["type"] == "message")
        assert [next(said)["text"] for _ in range(3)] == ["second", "third", "between"]
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        client.post(f"/api/tasks/{task_id}/messages", json={"text": "fourth"})
        fourth = next(m for m in iter(ws.receive_json, None) if m["type"] == "message")
        assert fourth["text"] == "fourth", "each goes once"
    shown = [e["event"]["text"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]
             if e["event"]["type"] == "user"]
    assert shown == ["first", "second", "third", "between", "fourth"]


def test_only_the_tasks_own_machine_gets_what_waits_and_a_stopped_task_forgets_it(client_factory, engine):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "first"}).json()["id"]
    for _ in range(20):
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "more"}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "more"}).json()["error"]["code"] == "not_ready"
    with session_scope(make_session_factory(engine)) as db:
        machine_id = db.get(Task, task_id).machine_id
    client.portal.call(tasks.send_held, client.app, machine_id + 1, task_id)
    with session_scope(make_session_factory(engine)) as db:
        assert len(db.get(Task, task_id).held_messages) == 20
    client.post(f"/api/tasks/{task_id}/cancel")
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Task, task_id).held_messages == []


def test_task_view_carries_paused_at_and_it_changes_with_each_pause(client_factory, engine):
    from kvist_cloud.models import TaskStatus

    client = signed_in(client_factory, engine)
    task = client.post("/api/tasks", json={"goal": "x"}).json()
    assert task["paused_at"] is None
    with session_scope(make_session_factory(engine)) as db:
        row = db.get(Task, task["id"])
        row.status = TaskStatus.PAUSED
    first = client.get(f"/api/tasks/{task['id']}").json()["paused_at"]
    assert first
    with session_scope(make_session_factory(engine)) as db:
        row = db.get(Task, task["id"])
        row.status = TaskStatus.RUNNING
    assert client.get(f"/api/tasks/{task['id']}").json()["paused_at"] is None


def _paused_before_it_ran(client, engine, goal: str) -> int:
    """A task that waited for a slot when the hours ran out: paused, and Kvist has never seen it."""
    task_id = client.post("/api/tasks", json={"goal": goal}).json()["id"]
    with session_scope(make_session_factory(engine)) as db:
        task = db.get(Task, task_id)
        task.status, task.status_reason, task.started_at = TaskStatus.PAUSED, "hours_exhausted", None
    return task_id


def _next(ws, kind: str) -> dict:
    return next(message for message in iter(ws.receive_json, None) if message["type"] == kind)


def test_continue_starts_a_task_kvist_never_saw_from_its_own_words(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = _paused_before_it_ran(client, engine, "count the invoices")
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        assert client.post(f"/api/tasks/{task_id}/resume").status_code == 200
        start = _next(ws, "start_task")
        # Told to resume, Kvist would find no checkpoint and the task would fail.
        assert (start["goal"], start["resume"]) == ("count the invoices", False)
        relay(ws, task_id, {"type": "hello", "session": "s1"})
        relay(ws, task_id, {"type": "task_state", "state": "paused"})
        eventually(lambda: status(engine, task_id) == TaskStatus.PAUSED)
        ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": "finished"})
        client.post(f"/api/tasks/{task_id}/resume")
        assert _next(ws, "start_task")["resume"] is True  # now there is one


def test_a_message_to_a_task_kvist_never_saw_does_not_replace_the_task(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = _paused_before_it_ran(client, engine, "count the invoices")
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": "in euros"}).status_code == 200
        start = _next(ws, "start_task")
        assert (start["goal"], start["follow_up"]) == ("count the invoices", False)
        relay(ws, task_id, {"type": "hello", "session": "s1"})
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        assert _next(ws, "message")["text"] == "in euros"


@pytest.mark.parametrize("path, body, waiting", [
    ("messages", {"text": "and this"}, False),
    ("input", {"request_id": "q1", "value": "yes"}, True),
])
def test_events_that_come_while_a_message_travels_do_not_break_it(
    client_factory, engine, fake_provider, path, body, waiting
):
    """The machine's connection can be busy (a file on its way), so sending waits and the task goes on meanwhile."""
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    app = client.app
    with session_scope(make_session_factory(engine)) as db:
        db.get(Task, task_id).status = TaskStatus.WAITING_FOR_USER if waiting else TaskStatus.RUNNING

    async def slow_send(_machine_id, _message):
        with session_scope(app.state.session_factory) as db:
            tasks.ingest_event(app, db, db.get(Task, task_id), {"type": "notice", "text": "meanwhile"})
        return True

    app.state.gateway.send = slow_send
    assert client.post(f"/api/tasks/{task_id}/{path}", json=body).status_code == 200
    kinds = [e["event"]["type"] for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]]
    assert kinds == ["user", "notice", "input_closed" if waiting else "user"]


def _heard(client, ws, task_id: int) -> None:
    """Everything the machine has said so far is dealt with."""
    relay(ws, task_id, {"type": "sandbox_notice"})
    eventually(lambda: [e for e in client.get(f"/api/tasks/{task_id}/events").json()["events"]
                        if e["event"]["type"] == "sandbox_notice"])


def _running(client, ws, engine, goal: str = "long work") -> int:
    task_id = client.post("/api/tasks", json={"goal": goal}).json()["id"]
    _next(ws, "start_task")
    relay(ws, task_id, {"type": "hello", "session": "s1"})
    relay(ws, task_id, {"type": "task_state", "state": "running"})
    eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)
    return task_id


def _exits(ws, task_id: int, reason: str, **more) -> None:
    ws.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": reason, **more})


def _task(engine, task_id: int) -> Task:
    with session_scope(make_session_factory(engine)) as db:
        task = db.get(Task, task_id)
        db.expunge(task)
        return task


@pytest.mark.parametrize("more", [{"said_hello": True}, {}], ids=["runner", "older runner"])
def test_continue_right_after_a_pause_is_not_ended_by_the_run_before(client_factory, engine, fake_provider, more):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        client.post(f"/api/tasks/{task_id}/pause")
        relay(ws, task_id, {"type": "task_state", "state": "paused"})
        eventually(lambda: status(engine, task_id) == TaskStatus.PAUSED)
        assert client.post(f"/api/tasks/{task_id}/resume").status_code == 200
        assert _next(ws, "start_task")["resume"] is True
        # The paused run is still saying its last words.
        relay(ws, task_id, {"type": "final", "message": "Paused.", "outcome": "incomplete", "paused": True})
        relay(ws, task_id, {"type": "turn_end"})
        _exits(ws, task_id, "finished", **more)
        _heard(client, ws, task_id)
        assert client.get(f"/api/tasks/{task_id}").json()["status"] == "starting"
        if not more:
            assert _next(ws, "start_task")["resume"] is True  # that one may have dropped the first
        relay(ws, task_id, {"type": "hello", "session": "s2"})
        eventually(lambda: status(engine, task_id) == TaskStatus.RUNNING)


@pytest.mark.parametrize("reason", ["start_failed", "crashed", "clone_failed"])
@pytest.mark.parametrize("path, body", [("resume", {}), ("messages", {"text": "go on"})])
def test_a_next_run_that_cannot_start_is_reported(client_factory, engine, fake_provider, reason, path, body):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        relay(ws, task_id, {"type": "task_state", "state": "paused"})
        _exits(ws, task_id, "finished", said_hello=True)
        eventually(lambda: status(engine, task_id) == TaskStatus.PAUSED)
        client.post(f"/api/tasks/{task_id}/{path}", json=body)
        _next(ws, "start_task")
        _exits(ws, task_id, reason, said_hello=False)
        eventually(lambda: status(engine, task_id) == TaskStatus.FAILED)
        assert client.get(f"/api/tasks/{task_id}").json()["reason"] == reason


@pytest.mark.parametrize("text, waiting", [("try again", ["try again"]), ("count the invoices", [])])
def test_a_message_after_a_start_that_failed_keeps_the_task(client_factory, engine, fake_provider, text, waiting):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = client.post("/api/tasks", json={"goal": "count the invoices"}).json()["id"]
        _next(ws, "start_task")
        _exits(ws, task_id, "repo_access", said_hello=False)
        eventually(lambda: status(engine, task_id) == TaskStatus.FAILED)
        assert client.post(f"/api/tasks/{task_id}/messages", json={"text": text}).status_code == 200
        assert _next(ws, "start_task")["goal"] == "count the invoices"
        # The same words sent again, as the page asks, are not the work asked for twice.
        assert [message["text"] for message in _task(engine, task_id).held_messages] == waiting


def test_a_message_after_a_stop_begins_a_run_of_its_own(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        client.post(f"/api/tasks/{task_id}/cancel")
        assert _next(ws, "control")["action"] == "cancel"
        for text in ("do this instead", "and that"):
            assert client.post(f"/api/tasks/{task_id}/messages", json={"text": text}).status_code == 200
        relay(ws, task_id, {"type": "task_state", "state": "cancelled"})
        relay(ws, task_id, {"type": "turn_end"})
        eventually(lambda: status(engine, task_id) == TaskStatus.CANCELLED)
        _exits(ws, task_id, "cancelled", said_hello=True)
        # The stopped run got neither: the next thing the machine hears is the start.
        start = ws.receive_json()
        assert (start["type"], start["goal"], start["follow_up"]) == ("start_task", "do this instead", True)
        relay(ws, task_id, {"type": "hello", "session": "s2"})
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        assert _next(ws, "message")["text"] == "and that"
        assert status(engine, task_id) == TaskStatus.RUNNING


def test_a_stop_takes_back_the_run_that_was_asked_for(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        relay(ws, task_id, {"type": "task_state", "state": "paused"})
        eventually(lambda: status(engine, task_id) == TaskStatus.PAUSED)
        client.post(f"/api/tasks/{task_id}/messages", json={"text": "go on"})
        _next(ws, "start_task")
        client.post(f"/api/tasks/{task_id}/cancel")
        _exits(ws, task_id, "finished", said_hello=True)
        eventually(lambda: status(engine, task_id) == TaskStatus.CANCELLED)
        assert _task(engine, task_id).pending_text == ""


def test_two_messages_the_ended_run_did_not_take_are_both_kept(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        for text in ("one", "two"):
            ws.send_json({"type": "message_undelivered", "task_id": task_id, "text": text})
        assert _next(ws, "start_task")["goal"] == "one"
        relay(ws, task_id, {"type": "hello", "session": "s2"})
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        assert _next(ws, "message")["text"] == "two"


def test_a_new_message_goes_behind_the_ones_that_wait(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        task_id = _running(client, ws, engine)
        _heard(client, ws, task_id)
        with session_scope(make_session_factory(engine)) as db:
            task = db.get(Task, task_id)
            task.held_messages = [{"text": "second", "command": False}]
            task.status, task.status_reason = TaskStatus.PAUSED, "machine_restarted"
        client.post(f"/api/tasks/{task_id}/messages", json={"text": "third"})
        assert _next(ws, "start_task")["goal"] == "second"
        relay(ws, task_id, {"type": "task_state", "state": "running"})
        assert _next(ws, "message")["text"] == "third"
