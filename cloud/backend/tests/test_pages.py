# -*- coding: utf-8 -*-
"""The order page is private: its owner reads and drives it, only data crosses, and nothing is stored."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from conftest import eventually
from sqlalchemy import select
from test_screens import sign_in_as
from test_tasks_api import browser_headers, relay, runner, signed_in

from kvist_cloud import pages
from kvist_cloud.db import make_session_factory, session_scope
from kvist_cloud.gateway import Gateway
from kvist_cloud.models import TaskEvent

TOKEN = "PAGE-TOKEN-0123456789abcdef"


def order_event(state: str = "open", page_id: str = "food") -> dict:
    return {"type": "order_page", "page_id": page_id, "state": state, "url": f"http://127.0.0.1:41999/{TOKEN}/"}


def received(machine, kind: str) -> dict:
    return next(message for message in iter(machine.receive_json, None) if message["type"] == kind)


@pytest.fixture
def opened(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "order me a cola"}).json()["id"]
    with runner(client, fake_provider) as machine:
        machine.send_json({"type": "hello", "tasks": []})
        relay(machine, task_id, {"type": "hello", "protocol_version": 1})
        relay(machine, task_id, order_event())
        eventually(lambda: client.app.state.pages.knows(task_id, "food"))
        yield SimpleNamespace(client=client, machine=machine, task_id=task_id,
                              base=f"/api/tasks/{task_id}/pages/food/")


@contextlib.contextmanager
def asking(opened, method: str, name: str, **kwargs):
    """The owner's request, held open while the test plays the machine: yields the call and the waiting response."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(opened.client.request, method, opened.base + name, **kwargs)
        yield received(opened.machine, "page_call"), pending


def answer(opened, call: dict, data: object, status: int = 200, **changed) -> None:
    opened.machine.send_json({"type": "page_answer", "task_id": opened.task_id, "call_id": call["call_id"],
                              "status": status, "data": data, **changed})


def ask(opened, method: str, name: str, data: object, status: int = 200, **kwargs):
    with asking(opened, method, name, **kwargs) as (call, pending):
        answer(opened, call, data, status)
        return pending.result(10), call


def test_pages_learn_of_it_with_our_address_and_nothing_is_stored(opened, engine):
    view = {"type": "order_page", "page_id": "food", "state": "open", "address": opened.base}
    listed = opened.client.get(f"/api/tasks/{opened.task_id}/pages")
    assert listed.json() == [view] and listed.headers["cache-control"] == "private, no-store"
    # A page that joins late is told what is open.
    url = f"/api/tasks/{opened.task_id}/stream"
    with opened.client.websocket_connect(url, headers=browser_headers(opened.client)) as browser:
        while browser.receive_json()["type"] != "history_end":
            pass
        late = browser.receive_json()
        assert late["event"] == view and TOKEN not in json.dumps(late)
        relay(opened.machine, opened.task_id, order_event("closed"))
        closed = browser.receive_json()
        assert closed["event"] == {**view, "state": "closed", "address": ""}
    assert opened.client.get(f"/api/tasks/{opened.task_id}/pages").json() == []
    with session_scope(make_session_factory(engine)) as db:
        stored = json.dumps([row.payload for row in db.scalars(select(TaskEvent))])
    assert TOKEN not in stored and "order_page" not in stored


HOSTILE = {
    "phase": "<script>", "language": "xx", "round": 10**30, "url": f"http://127.0.0.1:1/{TOKEN}/", "html": "<p>",
    "restaurant": "<img src=x onerror=alert(1)>", "address": "a" * 5000, "currency": {"not": "text"},
    "minutes": 30, "total": "\ud800", "signed_in": "yes", "map": "javascript:alert(1)",
    "saved": ["home", 7, *["x"] * 100], "fees": [["delivery", "99"], ["only one"], "text", *[["a", "b"]] * 50],
    "lines": [
        {"id": "1", "name": "<b>plov</b>", "options": ["o"] * 1000, "quantity": "7", "price": "1",
         "picture": "https://evil.example/a.jpg", "onclick": "x"},
        "not a line",
        {"id": "2", "picture": "https://eda.yandex.kg/images/1.jpg", "quantity": 2},
        *[{"id": str(n)} for n in range(500)],
    ],
    "offers": [{"id": "dish::1", "on": 1}] * 100,
}


def test_the_state_is_rebuilt_from_a_whitelist(opened):
    response, call = ask(opened, "GET", "state", HOSTILE)
    assert (call["task_id"], call["page_id"], call["name"], call["body"]) == (opened.task_id, "food", "state", None)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    state = response.json()
    assert TOKEN not in response.text and "html" not in state and "url" not in state
    assert (state["phase"], state["language"], state["round"]) == ("changing", "ru", 0)
    # Markup stays text: the pages write it as text, and it is bounded.
    assert state["restaurant"] == "<img src=x onerror=alert(1)>" and len(state["address"]) == 300
    assert (state["currency"], state["minutes"], state["total"]) == ("", "", "?")
    assert state["signed_in"] is False and state["map"] == ""
    assert state["saved"][:3] == ["home", "", "x"] and len(state["saved"]) == 20
    assert state["fees"][0] == ["delivery", "99"] and len(state["fees"]) <= 10
    assert all(len(pair) == 2 for pair in state["fees"])
    first, second = state["lines"][:2]
    assert first == {"id": "1", "name": "<b>plov</b>", "options": ["o"] * 40, "quantity": 0, "price": "1",
                     "weight": "", "picture": "", "contents": ""}
    assert (second["picture"], second["quantity"]) == ("https://eda.yandex.kg/images/1.jpg", 2)
    assert len(state["lines"]) <= 100 and len(state["offers"]) == 40 and state["offers"][0]["on"] is False


def test_a_key_the_page_did_not_send_stays_away(opened):
    response, _ = ask(opened, "GET", "state", {"phase": "changing", "language": "ky", "round": 0})
    assert response.json() == {"phase": "changing", "language": "ky", "round": 0}


@pytest.mark.parametrize("picture", [
    "http://eda.yandex.ru/a.jpg", "https://eda.yandex.ru.evil.example/a", "https://evil.example@eda.yandex.ru/a",
    "https://eda.yandex.ru@evil.example/a", "https://eda.yandex.ru:8443/a", "https://evil.example\\@eda.yandex.ru/",
    "https://eda.yandex.ru\t.evil.example/a", "https://[eda.yandex.ru/a", "//eda.yandex.ru/a", "data:image/png,x",
    "https://eda.yandex.ru/a b", 'https://eda.yandex.ru/"onerror="x',
])
def test_a_picture_comes_only_from_the_shops_own_hosts(picture):
    assert pages.clean_state({"lines": [{"picture": picture}]})["lines"][0]["picture"] == ""


@pytest.mark.parametrize("url, kept", [
    ("https://yandex.com/maps/?pt=74.5,42.8&z=17", True),
    ("https://yandex.com/maps", False),
    ("https://yandex.com.evil.example/maps/", False),
    ("JAVASCRIPT:alert(1)", False),
])
def test_the_map_leads_only_to_the_map(url, kept):
    assert pages.clean_state({"map": url})["map"] == (url if kept else "")


def test_an_action_reaches_the_machine_as_sent_and_answers_only_what_the_page_needs(opened):
    body = {"round": 3, "words": "Киевская"}
    response, call = ask(opened, "POST", "suggest", {"found": ["a", 1, *["b"] * 30], "extra": "<p>"}, json=body)
    assert (call["name"], call["body"]) == ("suggest", body)
    assert response.json() == {"found": ["a", "", *["b"] * 8]}
    response, _ = ask(opened, "POST", "pay", {"refused": "late", "token": TOKEN}, json={"round": 1})
    assert response.json() == {"refused": "late"} and response.headers["cache-control"] == "private, no-store"
    response, _ = ask(opened, "POST", "pay", {"refused": "<script>"}, json={"round": 1})
    assert response.json() == {"refused": "failed"}
    response, _ = ask(opened, "POST", "gone", {}, json={})
    assert response.json() == {}


@pytest.mark.parametrize("who", ["stranger", "admin", "signed-out"])
def test_nobody_but_the_owner_reaches_the_page(opened, engine, who):
    client, task_id = opened.client, opened.task_id
    own = list(client.cookies.items())
    missing = client.get(f"/api/tasks/{task_id + 1000}/pages/food/state")
    if who == "signed-out":
        client.post("/auth/logout")
        client.cookies.clear()
        expected = 401
    else:
        sign_in_as(client, engine, who, 50 if who == "stranger" else 51)
        if who == "admin":
            settings = client.app.state.settings
            client.app.state.settings = dataclasses.replace(settings, admin_logins=frozenset({"admin"}))
        expected = 404
    answers = [client.get(f"/api/tasks/{task_id}/pages"), client.get(opened.base + "state"),
               client.post(opened.base + "pay", json={"round": 1}), client.post(opened.base + "nonsense", json={})]
    assert [response.status_code for response in answers] == [expected] * 4
    if who != "signed-out":
        assert answers[1].json() == missing.json()
    # The machine was asked nothing for them: the first call it gets is the owner's.
    client.cookies.clear()
    for name, value in own:
        client.cookies.set(name, value)
    if who != "signed-out":  # logging out ended that session
        _, call = ask(opened, "POST", "wrong", {"refused": ""}, json={"round": 9})
        assert call["body"] == {"round": 9}


def test_reading_needs_the_clients_own_header_too(opened):
    for url in (f"/api/tasks/{opened.task_id}/pages", opened.base + "state"):
        response = opened.client.get(url, headers={"X-Kvist-Client": ""})
        assert response.status_code == 403 and response.json()["error"]["code"] == "csrf"


def test_a_page_that_is_not_open_and_a_request_that_makes_no_sense(opened):
    client, base = opened.client, opened.base
    other = f"/api/tasks/{opened.task_id}/pages/other/"
    assert client.get(other + "state").status_code == 204
    assert client.post(other + "pay", json={"round": 1}).json()["error"]["code"] == "page_closed"
    assert client.get(f"/api/tasks/{opened.task_id}/pages/..%2F/state").status_code in {204, 404}
    assert client.post(base + "state", json={}).status_code == 404
    assert client.post(base + "eval", json={}).status_code == 404
    for content in (b"not json", b"[1]", b'"text"', b"[" * 8000, b'{"words": "\\ud800"}'):
        assert client.post(base + "suggest", content=content).status_code == 400, content[:20]
    assert client.post(base + "suggest", json={"words": "a" * pages.MAX_BODY_BYTES}).status_code == 413


@pytest.mark.parametrize("status, data, expected", [
    (404, None, (204, 409)), (0, None, (502, 502)), (500, None, (502, 502)), (200, ["list"], (502, 502)),
], ids=["gone", "silent", "error", "not an object"])
def test_what_the_machine_could_not_answer(opened, status, data, expected):
    read, _ = ask(opened, "GET", "state", data, status)
    acted, _ = ask(opened, "POST", "pay", data, status, json={"round": 1})
    assert (read.status_code, acted.status_code) == expected


def test_a_slow_page_and_a_machine_that_leaves_are_said_so(opened, monkeypatch):
    monkeypatch.setattr(pages, "ANSWER_SECONDS", 0.3)
    with asking(opened, "GET", "state") as (call, pending):
        # An answer under another task or call is not this one's.
        answer(opened, call, {"phase": "confirm"}, task_id=opened.task_id + 1)
        answer(opened, call, {"phase": "confirm"}, call_id="0" * 32)
        response = pending.result(10)
    assert response.status_code == 504 and response.json()["error"]["code"] == "page_slow"
    assert opened.client.app.state.gateway.page_waiters == {}

    monkeypatch.setattr(pages, "ANSWER_SECONDS", 30.0)
    with asking(opened, "GET", "state") as (_, pending):
        opened.machine.close()
        response = pending.result(10)
    assert response.status_code == 503 and response.json()["error"]["code"] == "machine_offline"
    eventually(lambda: not opened.client.app.state.gateway.connected(1))
    assert opened.client.post(opened.base + "pay", json={"round": 1}).status_code == 503


def test_only_the_machine_that_was_asked_may_answer():
    async def scenario() -> None:
        app = SimpleNamespace(state=SimpleNamespace(gateway=Gateway()))
        waiter = asyncio.get_running_loop().create_future()
        app.state.gateway.page_waiters["c"] = (1, 7, waiter)
        pages.on_page_answer(app, 2, {"call_id": "c", "task_id": 7, "status": 200, "data": {}})
        assert not waiter.done()
        pages.on_page_answer(app, 1, {"call_id": "c", "task_id": 7, "status": 200, "data": {}})
        assert waiter.done()

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["final", "exit", "runner restart"])
def test_the_page_is_forgotten_with_its_task(opened, ending):
    store = opened.client.app.state.pages
    if ending == "final":
        relay(opened.machine, opened.task_id, {"type": "final", "message": "done", "user_messages": [],
                                               "outcome": "done"})
    elif ending == "exit":
        opened.machine.send_json({"type": "task_exit", "task_id": opened.task_id, "exit_code": 1,
                                  "reason": "crashed"})
    else:
        opened.machine.send_json({"type": "hello", "tasks": []})
    eventually(lambda: store.views(opened.task_id) == [])
    assert opened.client.get(opened.base + "state").status_code == 204


def test_the_store_takes_only_well_named_pages_and_not_too_many():
    store = pages.PageStore()
    for bad in ("", "A", "a/b", "a" * 33, "food\n", "../x"):
        assert store.apply(1, order_event(page_id=bad)) is None
    assert store.apply(1, {"type": "order_page", "page_id": "food", "state": "paused"}) is None
    for number in range(pages.MAX_PAGES + 5):
        store.apply(1, order_event(page_id=f"p{number}"))
    assert len(store.views(1)) == pages.MAX_PAGES
    store.forget_task(1)
    assert store.views(1) == [] and store.task_ids() == set()
