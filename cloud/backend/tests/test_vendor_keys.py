# -*- coding: utf-8 -*-
"""The vendors' keys in the admin panel: sealed at rest, panel over env, all-or-nothing bulk save, a faked check."""
from __future__ import annotations

import logging

import httpx
import pytest
from conftest import dev_login, make_user
from sqlalchemy import func, select, text

from kvist_cloud import auth, vendor_keys
from kvist_cloud.db import session_scope
from kvist_cloud.models import AdminAction, User, VendorKey
from kvist_cloud.secrets import Vault

KEY_A = "sk-ant-api03-AAAAAAAAAAAAAAAAWXYZ"
KEY_B = "sk-deepseek-BBBBBBBBBBBBBBBB1234"
KEY_C = "sk-openai-CCCCCCCCCCCCCCCCCC9876"


def make_admin_client(client_factory, handler=None, **env):
    client = (client_factory(handler, AUTH_DEV_LOGIN="true", ADMIN_GITHUB_LOGINS="dev", **env) if handler
              else client_factory(AUTH_DEV_LOGIN="true", ADMIN_GITHUB_LOGINS="dev", **env))
    dev_login(client)
    return client


@pytest.fixture
def admin(client_factory):
    return make_admin_client(client_factory)


def rows(client):
    return {v["vendor"]: v for v in client.get("/api/admin/vendors").json()["vendors"]}


def stored(client, vendor):
    with session_scope(client.app.state.session_factory) as db:
        row = db.scalar(select(VendorKey).where(VendorKey.vendor == vendor))
        return None if row is None else row.key_enc


def test_lists_catalog_and_known_vendors(admin):
    listed = rows(admin)
    for vendor in ("openrouter", "anthropic", "deepseek", "openai", "google", "moonshot", "zai", "qwen", "minimax",
                   "xai", "mistral", "xiaomi", "bytedance"):
        assert vendor in listed
        assert listed[vendor]["name"]
        assert listed[vendor]["source"] == "none" and listed[vendor]["has_key"] is False


def test_key_is_sealed_at_rest_and_masked_in_answers(admin):
    answer = admin.put("/api/admin/vendors", json={"vendor": "anthropic", "key": f"  {KEY_A}\n"})
    assert answer.status_code == 200
    assert KEY_A not in answer.text
    sealed = stored(admin, "anthropic")
    assert sealed and KEY_A not in sealed and "WXYZ" not in sealed
    with session_scope(admin.app.state.session_factory) as db:
        raw = db.execute(text("select * from vendor_keys")).all()
    assert KEY_A not in repr(raw)
    entry = rows(admin)["anthropic"]
    assert (entry["source"], entry["has_key"], entry["tail"]) == ("panel", True, "WXYZ")
    assert KEY_A not in admin.get("/api/admin/vendors").text
    assert admin.app.state.vault.decrypt(sealed) == KEY_A


def test_short_key_shows_no_tail(admin):
    admin.put("/api/admin/vendors", json={"vendor": "xai", "key": "abcdefgh"})
    assert rows(admin)["xai"]["tail"] == ""


@pytest.mark.parametrize("bad", ["short", "has space inside-key", "tab\tinside-the-key", "x" * 501, "ключ-ключ-ключ"])
def test_odd_keys_are_refused(admin, bad):
    assert admin.put("/api/admin/vendors", json={"vendor": "xai", "key": bad}).status_code in (400, 422)
    assert stored(admin, "xai") is None


def test_unknown_vendor_refused(admin):
    assert admin.put("/api/admin/vendors", json={"vendor": "nope", "key": KEY_A}).status_code == 400
    assert admin.delete("/api/admin/vendors/nope").status_code == 400
    assert admin.post("/api/admin/vendors/check", json={"vendor": "nope"}).status_code == 400


def test_key_for_precedence(client_factory):
    client = make_admin_client(client_factory, KVIST_CLOUD_ANTHROPIC_KEY="env-anthropic-key-0000")
    app = client.app
    settings, vault = app.state.settings, app.state.vault

    def key(vendor):
        with session_scope(app.state.session_factory) as db:
            return vendor_keys.key_for(db, vault, settings, vendor)

    assert key("anthropic") == "env-anthropic-key-0000"
    assert rows(client)["anthropic"]["source"] == "env"
    assert key("openai") == ""
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    assert key("anthropic") == KEY_A
    assert rows(client)["anthropic"]["source"] == "panel"
    client.delete("/api/admin/vendors/anthropic")
    assert key("anthropic") == "env-anthropic-key-0000"


def test_undecryptable_key_is_empty_and_logged_without_the_key(admin, caplog):
    admin.put("/api/admin/vendors", json={"vendor": "openai", "key": KEY_C})
    other = Vault("A" * 43 + "=")
    with caplog.at_level(logging.ERROR), session_scope(admin.app.state.session_factory) as db:
        assert vendor_keys.key_for(db, other, admin.app.state.settings, "openai") == ""
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    assert KEY_C not in caplog.text


def test_bulk_empty_unchanged_null_deletes(admin):
    admin.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    admin.put("/api/admin/vendors", json={"vendor": "openai", "key": KEY_C})
    before = stored(admin, "anthropic")
    answer = admin.put("/api/admin/vendors/all", json={"keys": {"anthropic": "", "openai": None, "deepseek": KEY_B}})
    assert answer.status_code == 200
    assert stored(admin, "anthropic") == before
    assert stored(admin, "openai") is None
    assert stored(admin, "deepseek") is not None
    assert KEY_B not in answer.text


def test_bulk_is_all_or_nothing(admin):
    admin.put("/api/admin/vendors", json={"vendor": "openai", "key": KEY_C})
    answer = admin.put("/api/admin/vendors/all", json={"keys": {"openai": None, "deepseek": KEY_B, "mistral": "short"}})
    assert answer.status_code == 400
    assert stored(admin, "openai") is not None and stored(admin, "deepseek") is None
    answer = admin.put("/api/admin/vendors/all", json={"keys": {"deepseek": KEY_B, "nope": KEY_A}})
    assert answer.status_code == 400 and stored(admin, "deepseek") is None


def test_bulk_failure_during_write_rolls_everything_back(admin, monkeypatch):
    from kvist_cloud import admin_vendors

    real = admin_vendors._store
    calls = []

    def flaky(db, request, user, vendor, key):
        calls.append(vendor)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        real(db, request, user, vendor, key)

    monkeypatch.setattr(admin_vendors, "_store", flaky)
    with pytest.raises(RuntimeError):
        admin.put("/api/admin/vendors/all", json={"keys": {"anthropic": KEY_A, "deepseek": KEY_B}})
    assert stored(admin, "anthropic") is None and stored(admin, "deepseek") is None


def test_changes_are_recorded_without_keys(admin):
    admin.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    admin.delete("/api/admin/vendors/anthropic")
    with session_scope(admin.app.state.session_factory) as db:
        actions = list(db.scalars(
            select(AdminAction).where(AdminAction.action == "vendor_key").order_by(AdminAction.id)))
    assert [a.detail for a in actions] == [
        {"vendor": "anthropic", "op": "set"}, {"vendor": "anthropic", "op": "delete"}]


def test_non_admin_is_forbidden_everywhere(client_factory, admin):
    with session_scope(admin.app.state.session_factory) as db:
        make_user(db, "bob", github_id=2000 + db.scalar(select(func.count()).select_from(User)))
        version = db.scalar(select(User).where(User.github_login == "bob")).session_version
        bob_id = db.scalar(select(User.id).where(User.github_login == "bob"))
    other = client_factory(AUTH_DEV_LOGIN="true", ADMIN_GITHUB_LOGINS="dev")
    other.cookies.set(auth.SESSION_COOKIE, auth._serializer(admin.app.state.settings, "session").dumps(
        {"u": bob_id, "v": version}))
    calls = [other.get("/api/admin/vendors"),
             other.put("/api/admin/vendors", json={"vendor": "xai", "key": KEY_A}),
             other.put("/api/admin/vendors/all", json={"keys": {"xai": KEY_A}}),
             other.delete("/api/admin/vendors/xai"),
             other.post("/api/admin/vendors/check", json={"vendor": "xai"})]
    assert [c.status_code for c in calls] == [403] * 5
    anonymous = client_factory()
    assert anonymous.get("/api/admin/vendors").status_code in (401, 403)
    assert stored(admin, "xai") is None


def vendor_fake(status=200, seen=None, error=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if error is not None:
            raise error
        return httpx.Response(status, json={"data": []})
    return handler


def test_check_anthropic_ok(client_factory):
    seen = []
    client = make_admin_client(client_factory, vendor_fake(200, seen))
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    answer = client.post("/api/admin/vendors/check", json={"vendor": "anthropic"})
    assert answer.json()["ok"] is True and KEY_A not in answer.text
    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/models"
    assert request.headers["x-api-key"] == KEY_A and request.headers["anthropic-version"]
    entry = rows(client)["anthropic"]
    assert entry["check_ok"] is True and entry["checked_at"]


def test_check_openai_wire_uses_bearer(client_factory):
    seen = []
    client = make_admin_client(client_factory, vendor_fake(200, seen))
    client.put("/api/admin/vendors", json={"vendor": "deepseek", "key": KEY_B})
    client.put("/api/admin/vendors", json={"vendor": "openai", "key": KEY_C})
    assert client.post("/api/admin/vendors/check", json={"vendor": "deepseek"}).json()["ok"] is True
    assert client.post("/api/admin/vendors/check", json={"vendor": "openai"}).json()["ok"] is True
    assert [str(r.url) for r in seen] == ["https://api.deepseek.com/models", "https://api.openai.com/v1/models"]
    assert seen[0].headers["authorization"] == f"Bearer {KEY_B}"


def test_openrouter_is_first_and_its_check_asks_about_the_key_itself(client_factory):
    seen = []
    client = make_admin_client(client_factory, vendor_fake(200, seen))
    listed = client.put("/api/admin/vendors", json={"vendor": "openrouter", "key": KEY_C}).json()["vendors"]
    assert (listed[0]["vendor"], listed[0]["name"], listed[0]["has_key"]) == ("openrouter", "OpenRouter", True)
    assert client.post("/api/admin/vendors/check", json={"vendor": "openrouter"}).json()["ok"] is True
    # Its list of models is public: it would call any key good.
    assert str(seen[0].url) == "https://openrouter.ai/api/v1/key"
    assert seen[0].headers["authorization"] == f"Bearer {KEY_C}"


def test_check_rejected_key(client_factory):
    client = make_admin_client(client_factory, vendor_fake(401))
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    answer = client.post("/api/admin/vendors/check", json={"vendor": "anthropic"}).json()
    assert answer["ok"] is False and "401" in answer["message"]
    entry = rows(client)["anthropic"]
    assert entry["check_ok"] is False and "401" in entry["check_message"]


def test_check_network_error_and_no_key_in_logs(client_factory, caplog):
    error = httpx.ConnectError(f"cannot connect with {KEY_A}")
    client = make_admin_client(client_factory, vendor_fake(error=error))
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    with caplog.at_level(logging.DEBUG):
        answer = client.post("/api/admin/vendors/check", json={"vendor": "anthropic"})
        client.put("/api/admin/vendors/all", json={"keys": {"deepseek": KEY_B}})
        client.get("/api/admin/vendors")
    assert answer.json()["ok"] is False
    for secret in (KEY_A, KEY_B):
        assert secret not in caplog.text and secret not in answer.text


def test_check_without_a_key_is_refused_and_env_key_is_checked(client_factory):
    seen = []
    client = make_admin_client(client_factory, vendor_fake(200, seen), KVIST_CLOUD_DEEPSEEK_KEY="env-deepseek-key-1111")
    assert client.post("/api/admin/vendors/check", json={"vendor": "openai"}).status_code == 400
    assert client.post("/api/admin/vendors/check", json={"vendor": "deepseek"}).json()["ok"] is True
    assert seen[0].headers["authorization"] == "Bearer env-deepseek-key-1111"


def test_replacing_a_key_clears_its_old_check(client_factory):
    client = make_admin_client(client_factory, vendor_fake(200))
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_A})
    client.post("/api/admin/vendors/check", json={"vendor": "anthropic"})
    client.put("/api/admin/vendors", json={"vendor": "anthropic", "key": KEY_B})
    assert rows(client)["anthropic"]["check_ok"] is None
