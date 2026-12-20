# -*- coding: utf-8 -*-
"""Pause time, the person's own time estimate and the files a turn made."""
from __future__ import annotations

import pytest
from conftest import eventually
from sqlalchemy import select
from test_projects import receive
from test_tasks_api import relay, runner, signed_in

from kvist_cloud.db import make_session_factory, session_scope
from kvist_cloud.models import Task, TaskStatus


def _task(engine, task_id: int) -> Task:
    with session_scope(make_session_factory(engine)) as db:
        task = db.get(Task, task_id)
        db.expunge(task)
        return task


def _finished_task(client, ws) -> int:
    created = client.post("/api/tasks", json={"goal": "x"}).json()
    receive(ws, "start_task")
    relay(ws, created["id"], {"type": "hello", "protocol_version": 1})
    relay(ws, created["id"], {"type": "final", "message": "ok", "user_messages": [], "outcome": "done"})
    eventually(lambda: client.get(f"/api/tasks/{created['id']}").json()["status"] == "done")
    return created["id"]


def test_paused_at_is_set_on_every_way_into_paused_and_cleared_after(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with session_scope(make_session_factory(engine)) as db:
        from kvist_cloud import tasks
        from kvist_cloud.models import User

        user = db.scalars(select(User)).one()
        from conftest import make_machine, make_task

        task = make_task(db, user, make_machine(db, user))
        db.flush()
        assert task.paused_at is None
        tasks._finish(task, TaskStatus.PAUSED, "user")
        assert task.paused_at is not None
        task.status = TaskStatus.RUNNING
        assert task.paused_at is None
        task.status = TaskStatus.PAUSED  # as limits.py / abuse.py set it, bypassing _finish
        assert task.paused_at is not None
        db.rollback()
    assert client


def test_estimate_is_kept_and_summed_by_lower_bounds(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    assert client.get("/api/me").json()["estimated_saved_seconds"] == 0
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        ids = []
        for _ in range(4):
            ids.append(_finished_task(client, ws))
    for task_id, bucket in zip(ids, ("10m", "1h", "4h", "unknown"), strict=True):
        answer = client.post(f"/api/tasks/{task_id}/estimate", json={"bucket": bucket})
        assert answer.status_code == 200 and answer.json()["human_estimate"] == bucket
    assert client.get("/api/me").json()["estimated_saved_seconds"] == 300 + 2700 + 10800
    # An answer can be changed.
    client.post(f"/api/tasks/{ids[0]}/estimate", json={"bucket": "1h"})
    assert client.get("/api/me").json()["estimated_saved_seconds"] == 2700 + 2700 + 10800


@pytest.mark.parametrize("bucket", ["", "2h", "10M", "<script>", "x" * 50, 5])
def test_a_bad_estimate_is_refused(client_factory, engine, bucket):
    client = signed_in(client_factory, engine)
    task = client.post("/api/tasks", json={"goal": "x"}).json()
    assert client.post(f"/api/tasks/{task['id']}/estimate", json={"bucket": bucket}).status_code in (400, 422)


def test_nobody_estimates_someone_elses_task(client_factory, engine):
    from test_screens import sign_in_as

    client = signed_in(client_factory, engine)
    task = client.post("/api/tasks", json={"goal": "x"}).json()
    sign_in_as(client, engine, "stranger", 73)
    assert client.post(f"/api/tasks/{task['id']}/estimate", json={"bucket": "1h"}).status_code == 404


def test_files_made_is_counted_at_the_end_of_each_turn(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as ws:
        ws.send_json({"type": "hello", "tasks": []})
        created = client.post("/api/tasks", json={"goal": "x"}).json()
        receive(ws, "start_task")
        relay(ws, created["id"], {"type": "hello", "protocol_version": 1})
        write = {"type": "action_result", "ok": True, "patch": "@@"}
        relay(ws, created["id"], {**write, "path": "a.xlsx"})
        relay(ws, created["id"], {**write, "path": "a.xlsx"})  # the same file twice is one file
        relay(ws, created["id"], {**write, "path": "b.docx"})
        relay(ws, created["id"], {"type": "action_result", "ok": False, "path": "c.txt", "patch": "@@"})
        assert client.get(f"/api/tasks/{created['id']}").json()["files_made"] == 0  # not before the turn ends
        relay(ws, created["id"], {"type": "final", "message": "ok", "user_messages": [], "outcome": "done"})
        eventually(lambda: client.get(f"/api/tasks/{created['id']}").json()["files_made"] == 2)
