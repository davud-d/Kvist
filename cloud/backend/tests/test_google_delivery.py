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
from conftest import accept_terms, make_machine, make_task, settle
from platega_fake import PLATEGA
from sqlalchemy import select
from test_auth import GITHUB, fake_github

from kvist_cloud import gateway, google, ledger
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.models import Machine, Task, User


@pytest.fixture
def cloud(client_factory):
    sent = []
    revoked = []

    def handler(request):
        if request.url.path == "/revoke":
            revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        if request.url.path == "/token":
            return httpx.Response(
                200, json={"access_token": "access", "refresh_token": "secret-refresh", "scope": google.SEND}
            )
        if request.url.path == "/v1/userinfo":
            return httpx.Response(200, json={"email": "owner@example.org", "email_verified": True, "sub": "123"})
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
    assert end.headers["location"] == "/start"


def test_preview_without_payments(cloud):
    client, _ = cloud
    from dataclasses import replace

    client.app.state.settings = replace(client.app.state.settings, billing_enabled=False)
    assert client.post("/api/billing/checkout", json={"plan": "trial"}).status_code == 200
    assert client.get("/api/billing/subscription").json()["balance_seconds"] == 1200
    assert client.post("/api/billing/checkout", json={"plan": "pro"}).status_code == 503


def test_preview_and_upgrade(cloud):
    client, _ = cloud
    assert not client.get("/api/connections").json()["gmail"]
    checkout = "/api/billing/checkout"
    assert client.post(checkout, json={"plan": "trial"}).status_code == 200
    sub = client.get("/api/billing/subscription").json()
    assert sub["plan_seconds"] == sub["balance_seconds"] == 1200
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
    assert set(params["scope"][0].split()) == {"openid", "email", google.SEND}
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
    (tmp_path / "pricing.en.html").write_text("<!doctype html><!--google-->")
    client = client_factory(FRONTEND_DIST=str(tmp_path), GOOGLE_CLIENT_ID="google", GOOGLE_CLIENT_SECRET="secret")
    for path in ("/", "/auth/choose"):
        page = client.get(path, headers={"Accept-Language": "en"}).text
        assert "Continue with Google" in page
    assert "cannot read your mail" in client.get("/", headers={"Accept-Language": "en"}).text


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
