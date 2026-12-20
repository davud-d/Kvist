# -*- coding: utf-8 -*-
"""Built-in models as a provider: the default, the environment the core gets, the snapshot and the endpoints."""
from __future__ import annotations

import dataclasses
import json

import pytest

from kvist_cloud import gateway, llm_auth, regions
from kvist_cloud.keys import ensure_default, has_model_access
from kvist_cloud.llm_catalog import catalog
from kvist_cloud.models import User
from tests.conftest import dev_login, make_machine, make_subscription, make_task, make_user

OWN_KEY = "sk-own-0123456789abcdef"


def _start(app, db, task, **kwargs):
    return gateway.start_message(app, db, task, **kwargs)


@pytest.fixture
def app(app_factory):
    return app_factory()


@pytest.fixture
def seeded(db):
    user = make_user(db)
    make_subscription(db, user, hours=10)
    task = make_task(db, user, make_machine(db, user))
    db.commit()
    return user, task


def test_a_fresh_account_defaults_to_the_built_in_model(db):
    user = make_user(db)
    make_subscription(db, user)
    assert not has_model_access(user)
    ensure_default(user)
    assert (user.model_provider, user.model_name) == ("kvist", "deepseek-flash")
    assert has_model_access(user)


@pytest.mark.parametrize("plan", [None, "remote"])
def test_no_metered_plan_never_gets_the_built_in_default(db, plan):
    user = make_user(db)
    if plan:
        make_subscription(db, user, plan)
    ensure_default(user)
    assert user.model_provider == ""
    assert not has_model_access(user)


def test_own_key_and_chatgpt_are_left_alone(db):
    keyed = make_user(db, "a", 1)
    keyed.model_provider, keyed.model_key_enc = "deepseek", "enc"
    ensure_default(keyed)
    assert keyed.model_provider == "deepseek"
    signed = make_user(db, "b", 2)
    signed.chatgpt_state = "connected"
    ensure_default(signed)
    assert signed.model_provider == ""


def test_a_disabled_or_unknown_model_gives_no_access(db):
    user = make_user(db)
    user.model_provider, user.model_name = "kvist", "no-such-model"
    assert not has_model_access(user)


def test_the_environment_for_an_anthropic_model(app, db, seeded):
    user, task = seeded
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    user.effort, user.timezone = "high", "Asia/Bishkek"
    spec = catalog().model("claude-fable-5-2")
    message = _start(app, db, task)
    token = llm_auth.task_token(app.state.settings, task.id, task.machine_id)
    assert message["env"] == {
        "AGENT_LLM_PROVIDER": "anthropic",
        "ANTHROPIC_BASE_URL": f"{app.state.settings.public_url}/gateway/llm/anthropic",
        "ANTHROPIC_API_KEY": token,
        "AGENT_SMART_MODEL": "claude-fable-5-2",
        "AGENT_FAST_MODEL": spec.fast_model,
        "AGENT_MAX_CONTEXT_TOKENS": str(spec.context_cap),
        "KVIST_REASONING_EFFORT": "high",
        "KVIST_USER_TZ": "Asia/Bishkek",
    }


def test_the_environment_for_deepseek_and_no_vendor_key_anywhere(app, db, seeded):
    user, task = seeded
    user.model_provider, user.model_name = "kvist", "deepseek-flash"
    app.state.settings = dataclasses.replace(
        app.state.settings, anthropic_api_key="vendor-secret-anthropic", deepseek_api_key="vendor-secret-deepseek")
    message = _start(app, db, task)
    token = llm_auth.task_token(app.state.settings, task.id, task.machine_id)
    assert message["env"] == {
        "AGENT_LLM_PROVIDER": "deepseek",
        "DEEPSEEK_BASE_URL": f"{app.state.settings.public_url}/gateway/llm/openai/v1",
        "DEEPSEEK_API_KEY": token,
        "AGENT_SMART_MODEL": "deepseek-flash",
        "AGENT_FAST_MODEL": catalog().model("deepseek-flash").fast_model,
        "AGENT_MAX_CONTEXT_TOKENS": str(catalog().model("deepseek-flash").context_cap),
    }
    dumped = json.dumps(message)
    assert "vendor-secret" not in dumped and "api.deepseek.com" not in dumped


def test_a_fresh_account_starts_with_the_default_and_a_snapshot(app, db, seeded):
    user, task = seeded
    message = _start(app, db, task)
    assert message["env"]["AGENT_SMART_MODEL"] == "deepseek-flash"
    spec = catalog().model("deepseek-flash")
    assert (task.model_id, task.model_coef) == (spec.id, spec.coef)


def test_an_own_key_task_snapshots_nothing(app, db, seeded):
    user, task = seeded
    user.model_provider, user.model_name = "deepseek", ""
    user.model_key_enc = app.state.vault.encrypt(OWN_KEY)
    task.model_id, task.model_coef = "stale", 7
    message = _start(app, db, task)
    assert message["env"]["DEEPSEEK_API_KEY"] == OWN_KEY
    assert (task.model_id, task.model_coef) == ("", 1)


def test_a_locked_region_blocks_the_start(app, db, seeded, monkeypatch, caplog):
    user, task = seeded
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    assert _start(app, db, task) is None
    assert "not served" in caplog.text
    user.model_name = "deepseek-flash"
    assert _start(app, db, task) is not None


def test_a_disabled_model_blocks_the_start(app, db, seeded):
    user, task = seeded
    user.model_provider, user.model_name = "kvist", "gone"
    assert _start(app, db, task) is None


def _signed_in(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    return client


def test_listing_shows_hours_left_and_the_selection(client_factory, engine):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope

    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        make_subscription(db, user, hours=30)
    body = client.get("/api/builtin-models").json()
    # A fresh account is on the default.
    assert body["selected"] == "deepseek-flash"
    by_id = {m["id"]: m for m in body["models"]}
    spec = catalog().model("claude-fable-5-2")
    assert by_id["claude-fable-5-2"]["hours_left"] == round(30 / spec.coef, 1)
    assert by_id["claude-fable-5-2"]["coef"] == spec.coef and by_id["claude-fable-5-2"]["locked"] is False
    assert set(by_id["claude-fable-5-2"]) == {"id", "label", "vendor", "coef", "context_cap", "locked", "hours_left"}


def test_selecting_locked_unknown_and_valid_models(client_factory, monkeypatch):
    client = _signed_in(client_factory)
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    locked = client.post("/api/builtin-model", json={"model_id": "claude-fable-5-2"})
    assert (locked.status_code, locked.json()["error"]["code"]) == (403, "region_locked")
    unknown = client.post("/api/builtin-model", json={"model_id": "nope"})
    assert unknown.status_code == 404
    listed = {m["id"]: m for m in client.get("/api/builtin-models").json()["models"]}
    assert listed["claude-fable-5-2"]["locked"] is True
    ok = client.post("/api/builtin-model", json={"model_id": "deepseek-flash"})
    assert ok.status_code == 200 and ok.json()["provider"] == "kvist" and ok.json()["model"] == "deepseek-flash"


def test_switching_to_a_built_in_model_keeps_the_saved_key(client_factory, engine):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope
    from kvist_cloud.models import ModelKey

    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        user.saved_keys.append(ModelKey(provider="deepseek", key_enc=client.app.state.vault.encrypt(OWN_KEY),
                                        last4="cdef"))
        user.model_provider, user.model_key_enc = "deepseek", user.saved_keys[0].key_enc
    assert client.get("/api/model-key").json()["provider"] == "deepseek"
    assert client.post("/api/builtin-model", json={"model_id": "deepseek-flash"}).json()["provider"] == "kvist"
    saved = client.get("/api/model-key").json()["saved"]
    assert [row["provider"] for row in saved] == ["deepseek"]


@pytest.mark.parametrize(("public", "extra", "warns"), [
    ("https://cloud.example.org", {"KVIST_CLOUD_DEEPSEEK_KEY": "k"}, True),
    ("https://cloud.example.org", {"KVIST_CLOUD_DEEPSEEK_KEY": "k", "KVIST_CLOUD_LLM_TASK_NETWORKS": "203.0.113.7/32"},
     False),
    ("https://cloud.example.org", {}, False),
    ("http://127.0.0.1:8740", {"KVIST_CLOUD_DEEPSEEK_KEY": "k"}, False),
])
def test_a_public_server_with_the_private_task_networks_warns(env, caplog, public, extra, warns):
    import logging

    from kvist_cloud.config import load_settings

    with caplog.at_level(logging.WARNING, logger="kvist_cloud.config"):
        load_settings({**env, "PUBLIC_URL": public, **extra})
    assert ("KVIST_CLOUD_LLM_TASK_NETWORKS" in caplog.text) is warns
