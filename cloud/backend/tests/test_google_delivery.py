# -*- coding: utf-8 -*-
"""Google login, limited preview, consent and delivery without real providers."""

from __future__ import annotations

import base64
import json
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import accept_terms, make_machine, make_subscription, make_task, settle
from platega_fake import PLATEGA
from sqlalchemy import select
from test_auth import GITHUB, fake_github

from kvist_cloud import gateway, google, ledger, mail, tasks
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.models import Machine, MachineStatus, Task, TaskStatus, User


@pytest.fixture
def cloud(client_factory):
    sent = []
    revoked = []

    def handler(request):
        if request.url.path == "/revoke":
            revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        if request.url.path == "/token":
            scope = f"{google.SEND} {google.READ}"
            tokens = {"access_token": "access", "refresh_token": "secret-refresh", "scope": scope}
            return httpx.Response(200, json=tokens)
        if request.url.path == "/v1/userinfo":
            return httpx.Response(200, json={"email": "owner@example.org", "email_verified": True, "sub": "123"})
        if request.url.path == "/gmail/v1/users/me/messages":
            return httpx.Response(200, json={"messages": [{"id": "a1"}]})
        if request.url.path == "/gmail/v1/users/me/messages/a1":
            headers = [{"name": "Subject", "value": "Lunch"}]
            return httpx.Response(200, json={"threadId": "f1", "snippet": "Hi", "payload": {"headers": headers}})
        if request.url.path == "/gmail/v1/users/me/threads/f1":
            html = base64.urlsafe_b64encode(b"<style>x</style><p>At noon</p>").decode().rstrip("=")
            payload = {"headers": [], "parts": [{"mimeType": "text/html", "body": {"data": html}},
                                                {"mimeType": "application/pdf", "filename": "menu.pdf"}]}
            return httpx.Response(200, json={"messages": [{"payload": payload}]})
        if request.url.path.endswith(("/send", "/sendMessage")):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return fake_github([])(request)

    client = client_factory(
        handler,
        **GITHUB,
        **PLATEGA,
        GOOGLE_CLIENT_ID="google",
        GOOGLE_CLIENT_SECRET="secret",
        TELEGRAM_BOT_NAME="kvist",
        TELEGRAM_BOT_TOKEN="bot-token",
        TELEGRAM_WEBHOOK_SECRET="hook",
    )
    consent(client)
    accept_terms(client)
    settle(client)
    client.revoked = revoked
    return client, sent


def consent(client, gmail=False):
    start = client.get("/auth/google/login", params={"gmail": gmail, "next": "//other.org"}, follow_redirects=False)
    params = parse_qs(urlparse(start.headers["location"]).query)
    assert (google.SEND in params["scope"][0]) is gmail
    assert client.get("/auth/google/callback?code=x&state=bad").status_code == 400
    end = client.get("/auth/google/callback?code=x&state=" + params["state"][0], follow_redirects=False)
    # A first sign-in goes through the consent boxes, then on to where it was going; a later one goes straight there.
    assert end.headers["location"] in ("/start?next=%2Fworkspace%2F", "/workspace/")


def test_preview_without_payments(cloud):
    client, _ = cloud
    from dataclasses import replace

    client.app.state.settings = replace(client.app.state.settings, billing_enabled=False)
    # The preview started when the boxes were ticked (the fixture did that): 75 wallet minutes.
    assert client.post("/api/billing/checkout", json={"plan": "trial"}).status_code == 403
    assert client.get("/api/billing/subscription").json()["balance_seconds"] == 4500
    assert client.post("/api/billing/checkout", json={"plan": "pro"}).status_code == 503


def test_preview_and_upgrade(cloud):
    client, _ = cloud
    assert not client.get("/api/connections").json()["gmail"]
    checkout = "/api/billing/checkout"
    sub = client.get("/api/billing/subscription").json()
    assert sub["plan_seconds"] == sub["balance_seconds"] == 4500
    assert (
        (utcnow() + timedelta(days=3, seconds=-10)).isoformat()
        < sub["period_end"]
        <= (utcnow() + timedelta(days=3)).isoformat()
    )
    consent(client)
    assert client.post(checkout, json={"plan": "trial"}).status_code == 403
    with session_scope(client.app.state.session_factory) as db:
        ledger.adjust(db, 1, -60, "one minute spent")
    start = client.get("/auth/github/login?link=1", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    end = client.get("/auth/github/callback?code=good-code&state=" + state, follow_redirects=False)
    assert end.status_code == 302, end.text
    upgraded = client.get("/api/billing/subscription").json()
    assert upgraded["balance_seconds"] == 18000 - 60
    assert upgraded["period_start"] == sub["period_start"]
    assert upgraded["period_end"] > sub["period_end"]


def finish(client, dest):
    with session_scope(client.app.state.session_factory) as db:
        machine = db.scalar(select(Machine)) or make_machine(db, db.get(User, 1))
        task = make_task(db, db.get(User, 1), machine)
    path = f"/api/connections/{task.id}"
    assert client.put(path, json={"target": "a@b.com\nCc: x@y.org"}).status_code == 422
    assert client.put(path, json={"target": dest}).status_code == 200
    event = {"type": "event", "task_id": task.id, "event": {"type": "final", "message": "Hello"}}
    for _ in range(2):
        client.portal.call(gateway.handle, client.app, machine.id, event)
    settle(client)
    assert client.get("/api/connections").json()["tasks"][0]["status"] == "sent"


def test_gmail_declined(cloud):
    client, sent = cloud
    assert client.get("/api/me").json()["gmail"] == ""
    start = client.get("/auth/google/login?gmail=1", follow_redirects=False)
    params = parse_qs(urlparse(start.headers["location"]).query)
    assert set(params["scope"][0].split()) == {"openid", "email", google.SEND, google.READ}
    assert params["access_type"] == ["offline"]
    end = client.get("/auth/google/callback?error=access_denied&state=" + params["state"][0], follow_redirects=False)
    assert end.headers["location"] == "/settings?gmail=declined#gmail"
    assert client.get("/api/me").json()["gmail"] == ""
    assert not sent


def test_gmail(cloud):
    client, sent = cloud
    consent(client, True)
    assert client.get("/api/me").json()["gmail"] == "owner@example.org"
    consent(client)
    assert client.get("/api/me").json()["gmail"] == "owner@example.org"
    with session_scope(client.app.state.session_factory) as db:
        assert "secret-refresh" not in db.get(User, 1).gmail_token_enc
    finish(client, "friend@example.org")
    assert len(sent) == 1
    raw = base64.urlsafe_b64decode(sent[0]["raw"])
    assert b"To: friend@example.org" in raw and b"Hello" in raw
    finish(client, "second@example.org")
    assert len(sent) == 2
    assert client.delete("/api/connections/gmail").status_code == 200
    assert client.revoked == ["secret-refresh"]
    assert client.get("/api/me").json()["gmail"] == ""
    with session_scope(client.app.state.session_factory) as db:
        assert not db.get(Task, 1).delivery
        assert not db.get(User, 1).gmail_token_enc


@pytest.mark.parametrize("shared", [False, True])
def test_account_deletion_revokes_gmail_unless_shared(cloud, shared):
    client, _ = cloud
    consent(client, True)
    if shared:
        with session_scope(client.app.state.session_factory) as db:
            db.add(User(github_login="other", gmail_address="owner@example.org", gmail_token_enc="x"))
    assert client.post("/api/me/delete", json={"confirm": True}).status_code == 200
    assert client.revoked == ([] if shared else ["secret-refresh"])


def test_google_offer_on_home_page(client_factory, tmp_path):
    (tmp_path / "pricing.en.html").write_text("<!doctype html><!--google--><!--gmail-->")
    client = client_factory(FRONTEND_DIST=str(tmp_path), GOOGLE_CLIENT_ID="google", GOOGLE_CLIENT_SECRET="secret")
    for path in ("/", "/auth/choose"):
        page = client.get(path, headers={"Accept-Language": "en"}).text
        assert "Continue with Google" in page
    assert "searches and reads mail" in client.get("/", headers={"Accept-Language": "en"}).text


def mail_task(client):
    with session_scope(client.app.state.session_factory) as db:
        machine = make_machine(db, db.get(User, 1))
        return make_task(db, db.get(User, 1), machine).id


def mail_call(client, task_id, path, body, token=None):
    token = token or mail.mail_token(client.app.state.settings, task_id)
    return client.post("/gateway/mail/" + path, json=body, headers={"Authorization": "Bearer " + token})


def environment(client, task_id):
    with session_scope(client.app.state.session_factory) as db:
        return mail.task_environment(client.app.state.settings, db.get(User, 1), db.get(Task, task_id))


def test_mail_reading(cloud):
    client, _ = cloud
    consent(client, True)
    task_id = mail_task(client)
    assert environment(client, task_id)["KVIST_CLOUD_MAIL_URL"].endswith("/gateway/mail")
    found = mail_call(client, task_id, "search", {"query": "lunch"}).json()
    assert found["messages"] == [{"thread_id": "f1", "snippet": "Hi", "subject": "Lunch"}]
    read = mail_call(client, task_id, "thread", {"thread_id": "f1"}).json()
    assert read["messages"] == [{"body": "At noon", "attachments": ["menu.pdf"]}]
    refused = client.put(f"/api/connections/{task_id}", json={"target": "a@b.com"})
    assert refused.json()["error"]["code"] == "mail_read"
    assert mail_call(client, task_id, "search", {"query": "x"}, token=f"{task_id}.forged").status_code == 403
    assert mail_call(client, task_id, "thread", {"thread_id": "../x"}).status_code == 422
    assert client.delete("/api/connections/gmail").status_code == 200
    assert mail_call(client, task_id, "search", {"query": "x"}).status_code == 403
    assert environment(client, task_id) == {}


def set_status(client, task_id, status):
    with session_scope(client.app.state.session_factory) as db:
        db.get(Task, task_id).status = status


def test_mail_is_read_only_while_the_task_works(cloud):
    client, _ = cloud
    consent(client, True)
    task_id = mail_task(client)

    def answer():
        return mail_call(client, task_id, "search", {"query": "x"}).status_code

    for status in (TaskStatus.STARTING, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER):
        set_status(client, task_id, status)
        assert answer() == 200, status
    for status in (TaskStatus.QUEUED, TaskStatus.PAUSED, TaskStatus.DONE, TaskStatus.CANCELLED, TaskStatus.FAILED):
        set_status(client, task_id, status)
        assert answer() == 403, status
    # A finished chat that goes on: Kvist woken by its own background work, or started again by a new message.
    set_status(client, task_id, TaskStatus.DONE)
    with session_scope(client.app.state.session_factory) as db:
        tasks.apply_event(db.get(Task, task_id), {"type": "wake"})
    assert answer() == 200
    set_status(client, task_id, TaskStatus.DONE)
    with session_scope(client.app.state.session_factory) as db:
        make_subscription(db, db.get(User, 1))
        tasks.restart_with(db, db.get(Task, task_id), "one more thing")
    assert answer() == 200


def test_mail_token_dies_with_the_machine(cloud):
    client, _ = cloud
    consent(client, True)
    task_id = mail_task(client)
    with session_scope(client.app.state.session_factory) as db:
        db.get(Machine, db.get(Task, task_id).machine_id).status = MachineStatus.DELETED
    assert mail_call(client, task_id, "search", {"query": "x"}).status_code == 403


def test_sending_chat_cannot_read_mail(cloud):
    client, _ = cloud
    consent(client, True)
    task_id = mail_task(client)
    assert client.put(f"/api/connections/{task_id}", json={"target": "a@b.com"}).status_code == 200
    assert environment(client, task_id) == {}
    response = mail_call(client, task_id, "search", {"query": "x"})
    assert response.json()["error"]["code"] == "mail_delivery"


def test_telegram(cloud):
    client, sent = cloud
    path = "/hooks/telegram"
    headers = {"X-Telegram-Bot-Api-Secret-Token": "hook"}
    assert client.post(path, json={}).status_code == 403
    connection = {"id": "business", "user_chat_id": 7, "rights": {"can_reply": True}, "is_enabled": True}
    assert client.post(path, headers=headers, json={"business_connection": connection}).status_code == 200
    code = sent.pop()["text"].splitlines()[-1]
    assert client.post("/api/connections/telegram", json={"code": code}).status_code == 200
    message = {
        "business_connection_id": "business",
        "chat": {"id": 8, "type": "private"},
        "from": {"id": 8},
        "date": int(time.time()),
    }
    assert client.post(path, headers=headers, json={"business_message": message}).status_code == 200
    assert client.post("/api/connections/telegram", json={"code": code}).status_code == 400
    finish(client, "8")
    assert sent == [{"business_connection_id": "business", "chat_id": 8, "text": "Hello"}]


def test_mail_is_read_during_a_queued_turn_and_only_then(cloud):
    client, _ = cloud
    consent(client, True)
    task_id = mail_task(client)
    with session_scope(client.app.state.session_factory) as db:
        machine_id = db.get(Task, task_id).machine_id

    def relay(message):
        client.portal.call(gateway.handle, client.app, machine_id, {"task_id": task_id, **message})

    def event(**body):
        relay({"type": "event", "event": body})

    def answer():
        return mail_call(client, task_id, "search", {"query": "x"}).status_code

    def task_status():
        with session_scope(client.app.state.session_factory) as db:
            return db.get(Task, task_id).status

    # A message sent while Kvist works is its next turn: no hello and no wake, after the turn_end that settled the task.
    event(type="hello")
    event(type="message", markdown="first", source="reply")
    event(type="turn_end")
    assert answer() == 403
    event(type="task_state", state="running")
    assert answer() == 200
    # Only mail follows the queued turn: the status, and with it billing and parallel slots, stays.
    assert task_status() == TaskStatus.DONE
    event(type="turn_end")
    assert answer() == 403
    # The process ends in the middle of a turn, or the runner comes back without it.
    event(type="task_state", state="running")
    relay({"type": "task_exit", "reason": "crashed"})
    assert answer() == 403
    event(type="task_state", state="running")
    client.portal.call(gateway.handle, client.app, machine_id, {"type": "hello", "tasks": []})
    assert answer() == 403
    # A late event does not open the mailbox of a task that is over.
    for status in (TaskStatus.CANCELLED, TaskStatus.FAILED):
        set_status(client, task_id, status)
        event(type="task_state", state="running")
        assert (answer(), task_status()) == (403, status)
    set_status(client, task_id, TaskStatus.DONE)
    event(type="task_state", state="running")
    set_status(client, task_id, TaskStatus.CANCELLED)
    assert answer() == 403
    set_status(client, task_id, TaskStatus.DONE)
    assert answer() == 200
    # An administrator stopped the machine: its unfinished tasks are paused, this one already counts as finished.
    for stopped, expected in ((True, 403), (False, 200)):
        with session_scope(client.app.state.session_factory) as db:
            db.get(Machine, machine_id).suspended = stopped
        assert answer() == expected
    with session_scope(client.app.state.session_factory) as db:
        db.get(Machine, machine_id).status = MachineStatus.DELETED
    assert answer() == 403
