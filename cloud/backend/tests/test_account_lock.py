# -*- coding: utf-8 -*-
"""The account's lock is never held while the event loop does something else.

A machine's events are handled on the loop and take the same lock. One that waits there for a request that needs the
loop to end stops the whole server: on SQLite for its 30 seconds, on PostgreSQL for good.
"""
from __future__ import annotations

import asyncio
import inspect
import sys

import httpx
import pytest
from conftest import LOOPBACK_PEER, settle
from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError
from test_tasks_api import signed_in

from kvist_cloud import db as dbmod
from kvist_cloud.db import get_db, lock_account, make_session_factory, session_scope
from kvist_cloud.models import Task, TaskStatus

# What an endpoint calls that takes the lock on the request's own session.
TAKES_LOCK = ("lock_account(", "settle_region(", "_open_dispute(")


def _blocked(client, method: str, path: str, body: dict) -> tuple[int, set[int]]:
    """How often something on the loop, wanting the same lock all the time, had to wait for a request that was over."""
    app = client.app

    async def scenario():
        transport = httpx.ASGITransport(app=app, client=LOOPBACK_PEER)
        done, blocked = False, 0

        async def machine_events():
            nonlocal blocked
            while not done:
                try:
                    with session_scope(app.state.session_factory) as db:
                        db.connection().exec_driver_sql("PRAGMA busy_timeout=300")
                        lock_account(db, 1)
                except OperationalError:
                    blocked += 1
                await asyncio.sleep(0)

        events = asyncio.create_task(machine_events())
        browser = httpx.AsyncClient(transport=transport, base_url=str(client.base_url), cookies=client.cookies,
                                    headers={"X-Kvist-Client": "1"})
        async with browser as http:
            codes = {(await http.request(method, path, json=body)).status_code for _ in range(10)}
        done = True
        await events
        return blocked, codes

    return client.portal.call(scenario)


@pytest.mark.parametrize("method, path, body, code", [
    ("POST", "/api/tasks/{id}/resume", {}, 409),                                               # raises, on the loop
    ("POST", "/api/tasks/{id}/messages", {"text": "x", "files": ["Incoming/none.pdf"]}, 400),
    ("POST", "/api/tasks/{id}/cancel", {}, 200),                                               # returns, nothing to do
    ("PATCH", "/api/tasks/{id}", {"title": "t" * 200}, 400),                                   # raises, in a thread
    ("PUT", "/api/connections/999", {"target": ""}, 404),
    ("POST", "/api/sdk-keys", {"name": "x"}, 403),
], ids=["resume", "message", "cancel", "rename", "connection", "sdk key"])
def test_a_refused_request_does_not_keep_the_lock(client_factory, engine, method, path, body, code):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "g"}).json()["id"]
    settle(client)
    with session_scope(make_session_factory(engine)) as db:
        db.get(Task, task_id).status = TaskStatus.DONE
    assert _blocked(client, method, path.format(id=task_id), body) == (0, {code})


def test_every_plain_endpoint_that_locks_lets_go_in_its_own_thread(client_factory):
    """``def`` endpoints end in a worker thread; between that and get_db's end the loop may do anything."""
    client_factory()
    routers = [module.router for name, module in list(sys.modules.items())
               if name.startswith("kvist_cloud.") and hasattr(module, "router")]
    locking = {f"{sorted(route.methods)} {route.path}": route.endpoint
               for router in routers for route in router.routes
               if isinstance(route, APIRoute) and not inspect.iscoroutinefunction(route.endpoint)
               and any(call in inspect.getsource(inspect.unwrap(route.endpoint)) for call in TAKES_LOCK)}
    assert "['PATCH'] /api/tasks/{task_id}" in locking and len(locking) > 10
    assert [name for name, endpoint in locking.items() if not hasattr(endpoint, "__wrapped__")] == []


def test_the_request_session_ends_on_the_loop():
    assert inspect.isasyncgenfunction(get_db)


def test_postgres_gives_up_on_a_lock_instead_of_waiting_for_ever(monkeypatch):
    asked = {}

    def create_engine(url, **options):
        asked.update(options)
        return real("sqlite://")

    real = dbmod.create_engine
    monkeypatch.setattr(dbmod, "create_engine", create_engine)
    dbmod.make_engine("postgresql+psycopg://somebody@localhost/none")
    assert asked["connect_args"] == {"options": "-c lock_timeout=10s"}
