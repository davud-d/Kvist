# -*- coding: utf-8 -*-
"""Fix round for the first-path interface (backend): H1, L6 and the findings below, one test group each."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from sqlalchemy import select
from test_trial import google_client, steps  # noqa: F401

from kvist_cloud import billing
from kvist_cloud.db import session_scope
from kvist_cloud.models import User


def _google_callback(client, next_path):
    start = client.get("/auth/google/login?next=" + next_path, follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return client.get("/auth/google/callback?code=x&state=" + state, follow_redirects=False)


def test_h1_a_new_google_account_lands_on_the_consent_screen_whatever_next_says(client_factory):
    client = google_client(client_factory)
    client.cookies.clear()
    response = _google_callback(client, "/workspace/")
    assert response.headers["location"] == "/start?next=%2Fworkspace%2F"


def test_h1_after_the_terms_the_next_is_kept_directly(client_factory):
    client = google_client(client_factory)
    assert client.post("/api/me/terms", json={"terms": True, "privacy": True}).status_code == 200
    client.cookies.clear()
    assert _google_callback(client, "/workspace/").headers["location"] == "/workspace/"


def test_l6_an_old_account_without_a_fingerprint_gets_one_at_sign_in(client_factory):
    client = google_client(client_factory)
    with session_scope(client.app.state.session_factory) as db:
        user = db.scalar(select(User).where(User.google_sub == "g-1"))
        user.preview_hash = None
    client.cookies.clear()
    _google_callback(client, "/start")
    with session_scope(client.app.state.session_factory) as db:
        user = db.scalar(select(User).where(User.google_sub == "g-1"))
        assert user.preview_hash == billing.preview_fingerprint("google", "g-1")


def test_auth_config_promises_the_trial_in_work_minutes(client_factory):
    from kvist_cloud.keys import DEFAULT_BUILTIN_MODEL
    from kvist_cloud.llm_catalog import catalog

    answer = client_factory().get("/api/auth/config").json()
    assert answer["trial_work_minutes"] == billing.PREVIEW_SECONDS // catalog().model(DEFAULT_BUILTIN_MODEL).coef // 60
    assert isinstance(answer["trial_work_minutes"], int) and answer["trial_work_minutes"] > 0
