# -*- coding: utf-8 -*-
"""Built-in models as a provider: the default, the environment the core gets, the snapshot and the endpoints."""
from __future__ import annotations

import dataclasses
import json

import pytest

from kvist_cloud import gateway, keys, llm_auth, regions
from kvist_cloud.db import utcnow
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


def test_a_locked_region_switches_to_the_default_and_the_task_starts(app, db, seeded, monkeypatch):
    user, task = seeded
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    user.builtin_default = False
    message = _start(app, db, task)
    assert message is not None and message["env"]["AGENT_SMART_MODEL"] == "deepseek-flash"
    assert (user.model_name, user.builtin_default) == ("deepseek-flash", False)
    notice = keys.key_summary(user)["switched_from"]
    assert notice == {"model_id": "claude-fable-5-2", "label": "Claude Fable 5.2", "reason": "region"}


def test_a_locked_default_model_still_blocks_the_start(app, db, seeded, monkeypatch, caplog):
    user, task = seeded
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: True)
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    assert _start(app, db, task) is None
    assert "not served" in caplog.text


def test_a_disabled_model_blocks_the_start(app, db, seeded):
    user, task = seeded
    user.model_provider, user.model_name = "kvist", "gone"
    assert _start(app, db, task) is None


def _signed_in(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    return client


def _listed(client):
    return {m["id"]: m for m in client.get("/api/models").json()}


def test_listing_has_every_field_for_the_enabled_models(client_factory, engine):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope

    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        make_subscription(db, user, hours=30)
    by_id = _listed(client)
    fable, flash = catalog().model("claude-fable-5-2"), catalog().model("deepseek-flash")
    assert set(by_id["claude-fable-5-2"]) == {"id", "label", "vendor", "vendor_label", "coef", "default", "vision",
                                              "featured",
                                              "locked", "lock", "work_seconds_left", "sdk_open", "available"}
    assert by_id["claude-fable-5-2"]["work_seconds_left"] == 30 * 3600 // fable.coef
    assert by_id["deepseek-flash"]["work_seconds_left"] == 30 * 3600 // flash.coef
    assert by_id["claude-fable-5-2"]["vendor_label"] == "Anthropic" and by_id["claude-fable-5-2"]["vision"] is True
    assert by_id["claude-fable-5-2"]["locked"] is False and by_id["claude-fable-5-2"]["lock"] is None
    assert [m for m, v in by_id.items() if v["default"]] == ["deepseek-flash"]
    assert client.get("/api/builtin-models").status_code == 404


def test_listing_skips_disabled_models_and_never_goes_negative(client_factory, monkeypatch):
    client = _signed_in(client_factory)
    spec = catalog().model("deepseek-v4-pro")
    monkeypatch.setitem(catalog().models, spec.id, dataclasses.replace(spec, enabled=False))
    by_id = _listed(client)
    assert "deepseek-v4-pro" not in by_id and "deepseek-flash" in by_id
    assert all(m["work_seconds_left"] >= 0 for m in by_id.values())


def test_listing_says_which_models_are_open_to_sdk_keys(client_factory, monkeypatch):
    client = _signed_in(client_factory)
    assert not any(m["sdk_open"] for m in _listed(client).values())
    monkeypatch.setattr(llm_auth, "sdk_models", lambda db, settings: frozenset({"deepseek-flash"}))
    assert {i for i, m in _listed(client).items() if m["sdk_open"]} == {"deepseek-flash"}


def test_a_locked_vendor_is_marked_with_its_lock(client_factory, engine, monkeypatch):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope
    from kvist_cloud.models import RegionSignal

    with session_scope(make_session_factory(engine)) as db:
        db.add(RegionSignal(user_id=db.query(User).one().id, kind="ip", country="RU", created_at=utcnow()))
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    by_id = _listed(client)
    assert by_id["claude-fable-5-2"]["locked"] is True
    assert by_id["claude-fable-5-2"]["lock"] == {
        "reason": "region", "vendor_label": "Anthropic", "country": "RU", "country_name": "Russia"}
    assert by_id["deepseek-flash"]["locked"] is False and by_id["deepseek-flash"]["lock"] is None


def test_selecting_locked_unknown_disabled_and_valid_models(client_factory, monkeypatch):
    client = _signed_in(client_factory)
    spec = catalog().model("deepseek-v4-pro")
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    locked = client.put("/api/model", json={"builtin": "claude-fable-5-2"})
    assert (locked.status_code, locked.json()["error"]["code"]) == (403, "region_locked")
    assert client.put("/api/model", json={"builtin": "nope"}).status_code == 404
    monkeypatch.setitem(catalog().models, spec.id, dataclasses.replace(spec, enabled=False))
    assert client.put("/api/model", json={"builtin": spec.id}).status_code == 404
    assert client.get("/api/model-key").json()["builtin_default"] is True
    ok = client.put("/api/model", json={"builtin": "deepseek-flash"})
    assert ok.status_code == 200 and ok.json()["ok"] is True
    assert ok.json()["key"]["provider"] == "kvist" and ok.json()["key"]["model"] == "deepseek-flash"
    assert client.post("/api/builtin-model", json={"model_id": "deepseek-flash"}).status_code in (404, 405)


def test_the_summary_describes_the_built_in_model(client_factory, engine):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope

    with session_scope(make_session_factory(engine)) as db:
        make_subscription(db, db.query(User).one(), hours=30)
    first = client.get("/api/model-key").json()
    assert (first["provider"], first["builtin"], first["model_id"], first["set"]) == (
        "kvist", True, "deepseek-flash", True)
    assert first["label"] == catalog().model("deepseek-flash").label and first["builtin_default"] is True
    picked = client.put("/api/model", json={"builtin": "claude-fable-5-2"}).json()["key"]
    assert (picked["model_id"], picked["builtin"], picked["builtin_default"]) == ("claude-fable-5-2", True, False)
    assert picked["label"] == "Claude Fable 5.2"


def test_picking_even_the_default_model_ends_builtin_default(client_factory):
    client = _signed_in(client_factory)
    key = client.put("/api/model", json={"builtin": "deepseek-flash"}).json()["key"]
    assert key["builtin_default"] is False


def test_an_own_key_is_not_a_default_and_has_no_builtin_fields(client_factory, engine):
    client = _signed_in(client_factory)
    from kvist_cloud.db import make_session_factory, session_scope

    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        user.model_provider, user.model_key_enc = "deepseek", client.app.state.vault.encrypt(OWN_KEY)
    key = client.get("/api/model-key").json()
    assert (key["builtin"], key["model_id"], key["builtin_default"], key["provider"]) == (False, "", False, "deepseek")


def test_connecting_an_own_key_flips_builtin_default(client_factory, monkeypatch):
    client = _signed_in(client_factory)
    assert client.get("/api/model-key").json()["builtin_default"] is True

    async def fine(*args, **kwargs):
        return keys.KeyCheck(True, "") if hasattr(keys, "KeyCheck") else type("R", (), {"ok": True, "code": ""})()

    monkeypatch.setattr(keys, "check_key", fine)
    saved = client.post("/api/model-key", json={"provider": "deepseek", "key": OWN_KEY}).json()
    assert saved["ok"] is True and saved["key"]["builtin_default"] is False
    # Back to a built-in model through the same endpoint, then the saved key through PUT /api/model.
    assert client.put("/api/model", json={"builtin": "deepseek-flash"}).json()["key"]["provider"] == "kvist"

    async def served(*args, **kwargs):
        return {"m1"}

    monkeypatch.setattr(keys, "_list_models", served)
    back = client.put("/api/model", json={"provider": "deepseek", "model": "m1"}).json()
    assert back["ok"] is True and back["key"]["builtin"] is False and back["key"]["builtin_default"] is False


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
    assert client.put("/api/model", json={"builtin": "deepseek-flash"}).json()["key"]["provider"] == "kvist"
    saved = client.get("/api/model-key").json()["saved"]
    assert [row["provider"] for row in saved] == ["deepseek"]


def test_the_own_key_path_of_put_model_still_works(client_factory):
    client = _signed_in(client_factory)
    # Without a saved key the old path answers as before, and an empty body is not a built-in switch.
    assert client.put("/api/model", json={"model": "m1"}).json() == {"ok": False, "code": "model_fixed"}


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


def test_the_lock_names_the_country_that_locked_it_not_the_latest_signal(client_factory, engine):
    from datetime import timedelta

    from kvist_cloud.db import make_session_factory, session_scope
    from kvist_cloud.models import RegionSignal

    client = _signed_in(client_factory)
    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        user.locale = "ru"
        db.add(RegionSignal(user_id=user.id, kind="payment", country="RU", created_at=utcnow() - timedelta(days=2)))
        db.add(RegionSignal(user_id=user.id, kind="ip", country="KG", created_at=utcnow()))
    lock = _listed(client)["claude-fable-5-2"]["lock"]
    assert (lock["country"], lock["country_name"]) == ("RU", "Россия")


def test_the_switch_notice_clears_when_the_person_picks_or_has_seen_it(client_factory, engine, monkeypatch):
    from kvist_cloud.db import make_session_factory, session_scope

    client = _signed_in(client_factory)
    assert client.put("/api/model", json={"builtin": "claude-fable-5-2"}).status_code == 200
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    summary = client.get("/api/model-key").json()
    assert summary["model_id"] == "deepseek-flash" and summary["switched_from"]["model_id"] == "claude-fable-5-2"
    assert client.get("/api/notifications").json()["items"] == []
    assert "switched_from" not in client.post("/api/model/switch-seen").json()
    assert "switched_from" not in client.get("/api/model-key").json()
    with session_scope(make_session_factory(engine)) as db:
        user = db.query(User).one()
        user.model_name = "claude-fable-5-2"
    client.get("/api/model-key")
    assert "switched_from" in client.get("/api/model-key").json()
    assert client.put("/api/model", json={"builtin": "deepseek-flash"}).status_code == 200
    assert "switched_from" not in client.get("/api/model-key").json()


def test_two_requests_at_once_say_a_switch_once(db, engine, monkeypatch):
    """The page asks for the models and the key together: both read the locked model before either has switched."""
    from kvist_cloud.db import make_session_factory
    from kvist_cloud.models import Notification

    user = make_user(db)
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    db.commit()
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    with make_session_factory(engine)() as other:
        late = other.get(User, user.id)
        assert late.model_name == "claude-fable-5-2"
        other.commit()  # keeps what it has read (expire_on_commit is off), lets go of the connection
        assert keys.settle_region(db, user) is True
        db.commit()
        assert keys.settle_region(other, late) is False
        other.commit()
        assert late.model_name == "deepseek-flash"
    assert db.query(Notification).count() == 1


def test_the_second_of_two_requests_waits_for_the_first_to_say_it(db, engine, monkeypatch):
    """The first has switched but not committed yet: only the account's lock keeps the second from saying it too."""
    import threading

    from kvist_cloud.db import make_session_factory
    from kvist_cloud.models import Notification

    user = make_user(db)
    user.model_provider, user.model_name = "kvist", "claude-fable-5-2"
    db.commit()
    monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: vendor == "anthropic")
    make, switched, answers = make_session_factory(engine), threading.Event(), []

    def first() -> None:
        with make() as mine:
            answers.append(keys.settle_region(mine, mine.get(User, user.id)))
            switched.set()
            threading.Event().wait(0.3)  # the rest of the request
            mine.commit()

    def second() -> None:
        with make() as mine:
            late = mine.get(User, user.id)
            switched.wait(5)
            answers.append(keys.settle_region(mine, late))
            mine.commit()

    threads = [threading.Thread(target=run) for run in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == [True, False] and db.query(Notification).count() == 1
