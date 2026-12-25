# -*- coding: utf-8 -*-
"""Connecting a site is a task that runs Kvist's own command; which sites are connected is what the machine says."""
from __future__ import annotations

import contextlib
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from conftest import MASTER_KEY, accept_terms, eventually, make_machine, make_user, settle
from sqlalchemy import inspect, select
from test_pages import received
from test_screens import sign_in_as
from test_tasks_api import relay, runner, signed_in

from kvist_cloud import db as dbmod
from kvist_cloud import ledger, services, uploads
from kvist_cloud.db import make_session_factory, session_scope
from kvist_cloud.models import Machine, Project, Task, TaskStatus, User
from kvist_cloud.secrets import Vault

NOTHING = [{"service": "eda", "connected": False, "country": ""}, {"service": "wb", "connected": False, "country": ""}]
EDA = [{"service": "eda", "connected": True, "country": "kg"}, {"service": "wb", "connected": False, "country": ""}]


def hello(machine, connections: list | None = None, features: tuple = ("connections",)) -> None:
    said = {} if connections is None else {"connections": connections}
    machine.send_json({"type": "hello", "tasks": [], "features": list(features), **said})


def says(machine, *connections: dict) -> None:
    machine.send_json({"type": "connections", "connections": list(connections)})


def listed(client) -> list:
    return client.get("/api/services").json()


def connect(client, service: str = "eda", language: str = "ru"):
    return client.post(f"/api/services/{service}/connect", json={"language": language})


def task_of(engine, task_id: int) -> Task:
    with session_scope(make_session_factory(engine)) as db:
        task = db.get(Task, task_id)
        db.expunge(task)
        return task


def test_the_list_is_what_the_machine_says(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    assert listed(client) == NOTHING
    with runner(client, fake_provider) as machine:
        hello(machine, [{"service": "eda", "country": "kg"}, {"service": "gmail", "country": "us"}, "wb",
                        {"service": "wb", "country": "<script>"}])
        eventually(lambda: listed(client)[0]["connected"])
        assert listed(client) == [EDA[0], {"service": "wb", "connected": True, "country": ""}]
        says(machine)
        eventually(lambda: listed(client) == NOTHING)
        says(machine, {"service": "eda", "country": "kg"})
        eventually(lambda: listed(client) == EDA)
    # Kept while the machine sleeps, and a runner that says nothing about it changes nothing.
    assert listed(client) == EDA
    with runner(client, fake_provider) as machine:
        hello(machine, None, features=())
        eventually(lambda: client.app.state.gateway.connected(1))
        assert listed(client) == EDA


def test_connecting_starts_a_task_that_runs_the_command(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine)
        made = connect(client)
        assert made.status_code == 201, made.text
        task = made.json()
        assert task["goal"] == task["title"] == "Подключить Яндекс Еду" and task["status"] == TaskStatus.STARTING
        with session_scope(make_session_factory(engine)) as db:
            assert db.get(Project, task["project_id"]).is_default
        start = received(machine, "start_task")
        assert (start["goal"], start["command"], start["follow_up"]) == ("/food ru", True, False)
        # A second press finds the same task, whatever the language of the page now.
        assert connect(client, language="en").json()["id"] == task["id"]
        # The other site waits for a free slot, and is found while it waits.
        other = connect(client, "wb", "en").json()
        assert (other["goal"], other["status"]) == ("Connect Wildberries", TaskStatus.QUEUED)
        assert connect(client, "wb").json()["id"] == other["id"]

        relay(machine, task["id"], {"type": "hello", "protocol_version": 1})
        relay(machine, task["id"], {"type": "task_state", "state": "awaiting_input", "reason": ""})
        eventually(lambda: task_of(engine, task["id"]).status == TaskStatus.WAITING_FOR_USER)
        assert connect(client).json()["id"] == task["id"]
        relay(machine, task["id"], {"type": "task_state", "state": "running", "reason": ""})
        relay(machine, task["id"], {"type": "command_result", "name": "food", "ok": True,
                                    "message": "Яндекс Еда подключена.", "effects": {}})
        machine.send_json({"type": "task_exit", "task_id": task["id"], "exit_code": 0, "reason": "finished"})
        eventually(lambda: task_of(engine, task["id"]).status == TaskStatus.DONE)
        done = client.get(f"/api/tasks/{task['id']}").json()
        assert (done["final_message"], done["outcome"], done["reason"]) == ("Яндекс Еда подключена.", "replied", "")
        second = received(machine, "start_task")
        assert (second["goal"], second["command"]) == ("/wildberries en", True)
        assert connect(client).json()["id"] not in (task["id"], other["id"])


def test_a_command_that_failed_leaves_its_reason(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine)
        task_id = connect(client).json()["id"]
        relay(machine, task_id, {"type": "hello", "protocol_version": 1})
        relay(machine, task_id, {"type": "command_result", "name": "food", "ok": False,
                                 "message": "Command failed: no browser", "effects": {}})
        machine.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": "finished"})
        eventually(lambda: task_of(engine, task_id).status == TaskStatus.FAILED)
    assert task_of(engine, task_id).final_message == "Command failed: no browser"


def test_a_command_after_the_answer_leaves_the_conversation_done(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine)
        task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
        relay(machine, task_id, {"type": "hello", "protocol_version": 1, "session": f"task-{task_id}"})
        relay(machine, task_id, {"type": "final", "message": "ok", "user_messages": [], "outcome": "done"})
        eventually(lambda: task_of(engine, task_id).status == TaskStatus.DONE)
        assert client.post(f"/api/tasks/{task_id}/commands", json={"name": "context"}).status_code == 200
        relay(machine, task_id, {"type": "hello", "protocol_version": 1})
        # The runner's own switch back into the session is not the answer.
        relay(machine, task_id, {"type": "command_result", "name": "session", "ok": True, "message": "",
                                 "effects": {}})
        relay(machine, task_id, {"type": "command_result", "name": "context", "ok": True, "message": "12%",
                                 "effects": {}})
        machine.send_json({"type": "task_exit", "task_id": task_id, "exit_code": 0, "reason": "finished"})
        eventually(lambda: task_of(engine, task_id).status == TaskStatus.DONE)
        assert task_of(engine, task_id).final_message == "12%"


@pytest.mark.parametrize("goal", ["/food please", "/food ru", "/wildberries", "/provider"])
def test_a_goal_the_person_typed_stays_a_goal(client_factory, engine, fake_provider, goal):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine)
        client.post("/api/tasks", json={"goal": goal})
        start = received(machine, "start_task")
    assert (start["goal"], start["command"]) == (goal, False)


def test_only_known_sites_and_languages(client_factory, engine):
    client = signed_in(client_factory, engine)
    assert connect(client, "gmail").status_code == 404
    assert client.delete("/api/services/gmail").status_code == 404
    assert connect(client, language="de").status_code == 422
    assert client.post("/api/services/eda/connect", json={}).status_code == 422
    assert client.post("/api/services/eda/connect", json={"language": "ru", "goal": "x"}).status_code == 422


def test_connecting_needs_what_any_task_needs(client_factory, engine):
    client = signed_in(client_factory, engine, subscription=False)
    assert connect(client).json()["error"]["code"] == "no_subscription"


def test_strangers_and_the_signed_out_learn_and_change_nothing(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine, [{"service": "eda", "country": "kg"}])
        eventually(lambda: listed(client) == EDA)
        sign_in_as(client, engine, "stranger", 60)
        assert listed(client) == NOTHING
        assert client.delete("/api/services/eda").json() == NOTHING
        client.cookies.clear()
        for response in (client.get("/api/services"), connect(client), client.delete("/api/services/eda")):
            assert response.status_code == 401
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Machine, 1).connections == [{"service": "eda", "country": "kg"}]


@contextlib.contextmanager
def forgetting(client, machine, service: str = "eda"):
    """The DELETE, held open while the test plays the machine: yields the waiting response."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.delete, f"/api/services/{service}")
        assert received(machine, "forget_connection") == {"type": "forget_connection", "service": service}
        yield pending


def test_forgetting_answers_once_the_machine_says_it_is_gone(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    both = [{"service": "eda", "country": "kg"}, {"service": "wb", "country": ""}]
    with runner(client, fake_provider) as machine:
        hello(machine, both)
        eventually(lambda: listed(client)[1]["connected"])
        with forgetting(client, machine) as pending:
            says(machine, *both)  # not yet
            says(machine, both[1])
            response = pending.result(10)
    assert response.status_code == 200
    assert response.json() == [NOTHING[0], {"service": "wb", "connected": True, "country": ""}]
    assert client.app.state.gateway.forget_waiters == {}


def test_a_machine_that_does_not_forget_keeps_the_truth(client_factory, engine, fake_provider, monkeypatch):
    client = signed_in(client_factory, engine)
    monkeypatch.setattr(services, "FORGET_SECONDS", 0.3)
    with runner(client, fake_provider) as machine:
        hello(machine, [{"service": "eda", "country": "kg"}])
        eventually(lambda: listed(client) == EDA)
        with forgetting(client, machine) as pending:
            response = pending.result(10)
        assert response.status_code == 503 and response.json()["error"]["code"] == "machine_offline"
        monkeypatch.setattr(services, "FORGET_SECONDS", 30.0)
        with forgetting(client, machine) as pending:
            machine.close()
            response = pending.result(10)
        assert response.status_code == 503
    assert listed(client) == EDA


def test_an_old_runner_is_not_asked_to_forget(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        hello(machine, None, features=("upload",))
        eventually(lambda: client.app.state.gateway.features.get(1))
        response = client.delete("/api/services/eda")
    assert response.json()["error"]["code"] == "runner_update_needed"


def test_forgetting_wakes_a_sleeping_machine(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    settle(client)
    eventually(lambda: fake_provider.states.get("m1") == "running")
    with session_scope(make_session_factory(engine)) as db:
        machine = db.get(Machine, 1)
        machine.status = "asleep"
        machine.connections = [{"service": "eda", "country": "kg"}]
    fake_provider.calls.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.delete, "/api/services/eda")
        eventually(lambda: ("wake", "m1") in fake_provider.calls)
        with runner(client, fake_provider) as machine:
            hello(machine, [{"service": "eda", "country": "kg"}])
            received(machine, "forget_connection")
            says(machine)
            response = pending.result(10)
    assert response.json() == NOTHING


def test_taking_the_sign_in_back_needs_no_hours(client_factory, engine, fake_provider, monkeypatch):
    client = signed_in(client_factory, engine)
    settle(client)
    eventually(lambda: fake_provider.states.get("m1") == "running")
    with session_scope(make_session_factory(engine)) as db:
        machine = db.get(Machine, 1)
        machine.status = "asleep"
        machine.connections = [{"service": "eda", "country": "kg"}]
    monkeypatch.setattr(ledger, "has_hours", lambda *_: False)
    assert connect(client).status_code == 402, "work does"
    fake_provider.calls.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.delete, "/api/services/eda")
        eventually(lambda: ("wake", "m1") in fake_provider.calls)
        with runner(client, fake_provider) as machine:
            hello(machine, [{"service": "eda", "country": "kg"}])
            received(machine, "forget_connection")
            says(machine)
            response = pending.result(10)
    assert response.json() == NOTHING


def test_a_machine_that_never_comes_is_said_so(client_factory, engine, monkeypatch):
    client = signed_in(client_factory, engine)
    monkeypatch.setattr(uploads, "WAKE_WAIT_SECONDS", 0.3)
    response = client.delete("/api/services/eda")
    assert response.status_code == 503 and response.json()["error"]["code"] == "machine_offline"


def test_the_column_is_added_and_removed_keeping_the_machines(database_url, engine):
    with session_scope(make_session_factory(engine)) as db:
        machine_id = make_machine(db, make_user(db)).id
    config = dbmod.alembic_config(database_url)
    command.downgrade(config, "0033")
    assert "connections" not in {column["name"] for column in inspect(engine).get_columns("machines")}
    command.upgrade(config, "head")
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Machine, machine_id).connections == []
        assert db.scalars(select(User)).one()


def test_the_whole_way_with_a_real_runner(live_stack, engine):
    """Server, runner and the fake Kvist: sign in through the window, forget it, order and pay on the page."""
    stack = live_stack()
    http = stack.http
    http.get("/auth/github/login", follow_redirects=True)
    accept_terms(http)
    with session_scope(make_session_factory(engine)) as db:
        user = db.scalars(select(User)).one()
        user.model_provider, user.model_key_enc = "deepseek", Vault(MASTER_KEY).encrypt("sk-services-canary-012345")
    assert http.post("/api/billing/dev/skip-checkout").status_code == 200
    eventually(lambda: [machine for machine in http.get("/api/machines").json() if machine["connected"]], timeout=30)

    def status(task_id: int) -> str:
        return http.get(f"/api/tasks/{task_id}").json()["status"]

    def shown(task_id: int, purpose: str) -> dict:
        def find():
            views = http.get(f"/api/tasks/{task_id}/screens").json()
            return next((view for view in views if view["purpose"] == purpose and view["state"] == "running"), None)

        return eventually(find, timeout=30)

    made = http.post("/api/services/eda/connect", json={"language": "ru"})
    assert made.status_code == 201, made.text
    task_id = made.json()["id"]
    window = shown(task_id, "sign_in")
    assert (window["service"], window["control"], window["address"]) == ("eda", "person", "passport.yandex.kg")
    assert [field["kind"] for field in window["fields"]] == ["tel", "code"]
    eventually(lambda: status(task_id) == TaskStatus.WAITING_FOR_USER)
    picture = eventually(lambda: (lambda r: r if r.status_code == 200 else None)(http.get(window["frame_url"])))
    assert picture.content.startswith(b"\xff\xd8\xff")
    base = f"/api/tasks/{task_id}/screens/window-eda"
    assert http.post(f"{base}/input", json={"events": [{"t": "text", "text": "+996"}]}).status_code == 200
    assert http.post(f"{base}/done", json={}).status_code == 200
    eventually(lambda: status(task_id) == TaskStatus.DONE, timeout=30)
    assert http.get(f"/api/tasks/{task_id}").json()["final_message"] == "Яндекс Еда подключена."
    eventually(lambda: http.get("/api/services").json() == EDA)
    assert http.delete("/api/services/eda").json() == NOTHING

    task_id = http.post("/api/tasks", json={"goal": "order 60"}).json()["id"]
    page = eventually(lambda: http.get(f"/api/tasks/{task_id}/pages").json(), timeout=30)[0]["address"]
    state = http.get(page + "state").json()
    assert (state["phase"], state["currency"], len(state["lines"])) == ("confirm", "KGS", 2)
    assert http.post(page + "quantity", json={"round": state["round"], "line": "2", "quantity": 1}).json() == {
        "refused": ""}
    changed = http.get(page + "state").json()
    assert changed["round"] == state["round"] + 1 and changed["total"] != state["total"]
    assert http.post(page + "pay", json={"round": state["round"]}).json() == {"refused": "late"}
    assert http.post(page + "pay", json={"round": changed["round"]}).json() == {"refused": ""}
    assert shown(task_id, "pay")["control"] == "person"
    eventually(lambda: http.get(page + "state").json().get("phase") == "ordered", timeout=30)
    assert http.post(page + "close", json={}).json() == {"refused": ""}
    eventually(lambda: status(task_id) == TaskStatus.DONE, timeout=30)
    assert http.get(f"/api/tasks/{task_id}/pages").json() == []
    assert http.get(page + "state").status_code == 204
