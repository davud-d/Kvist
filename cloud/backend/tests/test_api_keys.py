# -*- coding: utf-8 -*-
"""The person's own API keys: shown once, hashed, limited, private to their owner."""
from __future__ import annotations

from conftest import dev_login, make_subscription, make_user

from kvist_cloud import llm_auth
from kvist_cloud.db import session_scope
from kvist_cloud.models import ApiKey, User


def _signed_in(client_factory, plan: str | None = "start"):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    if plan:
        with session_scope(client.app.state.session_factory) as db:
            user = db.query(User).one()
            make_subscription(db, user, plan)
    return client


def test_the_key_is_shown_once_and_only_its_hash_is_kept(client_factory):
    client = _signed_in(client_factory)
    created = client.post("/api/sdk-keys", json={"name": "laptop"})
    assert created.status_code == 200
    key = created.json()["key"]
    assert key.startswith("kvk_") and len(key) > 40 and created.json()["prefix"] == key[:12]
    with session_scope(client.app.state.session_factory) as db:
        row = db.query(ApiKey).one()
        assert row.key_hash == llm_auth.key_hash(key) and key not in (row.key_hash, row.prefix, row.name)
    listed = client.get("/api/sdk-keys")
    assert key not in listed.text
    assert listed.json()["keys"][0]["prefix"] == key[:12]


def test_listing_gives_the_base_urls_and_the_plan_flag(client_factory):
    client = _signed_in(client_factory)
    body = client.get("/api/sdk-keys").json()
    base = client.app.state.settings.public_url
    assert body["base_urls"] == {"anthropic": f"{base}/gateway/llm/anthropic", "openai": f"{base}/gateway/llm/openai"}
    assert body["plan_allows_sdk"] is True and body["keys"] == []


def test_trial_remote_and_no_plan_cannot_create_a_key(client_factory):
    for plan in ("trial", "remote", None):
        client = _signed_in(client_factory, plan)
        assert client.get("/api/sdk-keys").json()["plan_allows_sdk"] is False
        answer = client.post("/api/sdk-keys", json={"name": "x"})
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "sdk_not_on_plan"
        assert "paid plans" in answer.json()["error"]["message"]


def test_at_most_five_active_keys_and_a_revoked_one_frees_a_slot(client_factory):
    client = _signed_in(client_factory)
    ids = [client.post("/api/sdk-keys", json={"name": f"k{i}"}).json()["id"] for i in range(5)]
    sixth = client.post("/api/sdk-keys", json={"name": "k6"})
    assert sixth.status_code == 409
    assert client.delete(f"/api/sdk-keys/{ids[0]}").status_code == 200
    assert client.post("/api/sdk-keys", json={"name": "k6"}).status_code == 200


def test_revoking_marks_the_key_and_stops_it(client_factory):
    client = _signed_in(client_factory)
    created = client.post("/api/sdk-keys", json={"name": "a"}).json()
    assert client.delete(f"/api/sdk-keys/{created['id']}").json()["revoked"] is True
    with session_scope(client.app.state.session_factory) as db:
        assert llm_auth.resolve(db, client.app.state.settings, created["key"], "127.0.0.1") is None


def test_someone_elses_key_is_not_found_and_stays_alive(client_factory):
    client = _signed_in(client_factory)
    with session_scope(client.app.state.session_factory) as db:
        other = make_user(db, login="other", github_id=77)
        db.add(ApiKey(user_id=other.id, name="theirs", prefix="kvk_abcdefgh", key_hash="f" * 64))
        db.flush()
        foreign = db.query(ApiKey).one().id
    assert client.delete(f"/api/sdk-keys/{foreign}").status_code == 404
    assert client.delete("/api/sdk-keys/999999").status_code == 404
    assert client.get("/api/sdk-keys").json()["keys"] == []
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(ApiKey, foreign).revoked_at is None


def test_bad_names_and_extra_fields_are_refused(client_factory):
    client = _signed_in(client_factory)
    for body in ({}, {"name": ""}, {"name": "x" * 61}, {"name": "a", "user_id": 5}):
        assert client.post("/api/sdk-keys", json=body).status_code == 422


def test_cross_site_writes_are_refused_like_every_other_api_route(client_factory):
    client = _signed_in(client_factory)
    created = client.post("/api/sdk-keys", json={"name": "a"}).json()
    client.headers.pop("X-Kvist-Client")
    for header in ({}, {"X-Kvist-Client": ""}, {"X-Kvist-Client": "0"}):
        post = client.post("/api/sdk-keys", json={"name": "b"}, headers=header)
        delete = client.delete(f"/api/sdk-keys/{created['id']}", headers=header)
        for response in (post, delete):
            assert response.status_code == 403 and response.json()["error"]["code"] == "csrf"
    with session_scope(client.app.state.session_factory) as db:
        assert db.query(ApiKey).count() == 1 and db.query(ApiKey).one().revoked_at is None


def test_signed_out_gets_nothing(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    assert client.get("/api/sdk-keys").status_code == 401
    assert client.post("/api/sdk-keys", json={"name": "a"}).status_code == 401
