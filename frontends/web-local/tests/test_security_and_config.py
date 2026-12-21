from __future__ import annotations

import json
import logging

import pytest

from kvist_web import config_sync, security
from kvist_web.logging_setup import JsonFormatter
from kvist_web.protocol import ServerSpec
from kvist_web.security import BrowserAuth, SecretStore, redact


def test_browser_csrf_and_secret_redaction():
    auth = BrowserAuth()
    session = auth.create()
    assert auth.resolve(session.cookie) is session
    assert auth.verify_csrf(session, session.csrf) is True
    assert auth.verify_csrf(session, "wrong") is False
    assert "super-secret" not in redact("password=super-secret")


def test_a_browser_session_older_than_a_week_does_not_resolve(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    auth = BrowserAuth()
    session = auth.create()
    now[0] += 7 * 24 * 60 * 60 - 1
    assert auth.resolve(session.cookie) is session
    now[0] += 2
    assert auth.resolve(session.cookie) is None


def test_ssh_password_is_not_serialized_in_server_config():
    spec = ServerSpec.from_dict(
        {
            "id": "gpu-box",
            "name": "GPU box",
            "host": "example",
            "auth_method": "password",
            "password": "never-store-this",
        }
    )
    assert "password" not in spec.to_dict()


def test_config_sync_requires_explicit_secret_selection(monkeypatch):
    source = {
        "llm_provider": "openai",
        "openai_api_key": "secret-key",
        "reasoning_effort": "high",
        "web_local": {"servers": ["private-host"]},
    }
    monkeypatch.setattr(config_sync, "load_user_config", lambda: source)

    without = config_sync.build_sync_payload([])
    with_secret = config_sync.build_sync_payload(["openai_api_key"])

    assert without["secrets"] == {}
    assert without["general"]["reasoning_effort"] == "high"
    assert "web_local" not in without["general"]
    assert with_secret["secrets"]["openai_api_key"] == "secret-key"


def test_structured_logs_redact_secrets_and_keep_process_context():
    record = logging.LogRecord(
        "kvist.web.ssh",
        logging.ERROR,
        __file__,
        1,
        "Authorization: Bearer secret-token and sk-proj-abcdefghijklmnop",
        (),
        None,
    )
    record.component = "ssh"
    record.server = "gpu-box"
    record.process_id = 4121
    payload = json.loads(JsonFormatter().format(record))

    assert payload["component"] == "ssh"
    assert payload["server"] == "gpu-box"
    assert payload["process"] == "4121"
    assert "secret-token" not in payload["message"]
    assert "sk-proj-abcdefghijklmnop" not in payload["message"]


class _FakeKeyring:
    """A keyring whose every call fails with the error given, or succeeds with a dict."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.data: dict[tuple[str, str], str] = {}

    def set_password(self, service, key, value):
        if self.error:
            raise self.error
        self.data[(service, key)] = value

    def get_password(self, service, key):
        if self.error:
            raise self.error
        return self.data.get((service, key))

    def delete_password(self, service, key):
        if self.error:
            raise self.error
        del self.data[(service, key)]


def _store_with(fake: _FakeKeyring) -> SecretStore:
    store = SecretStore()
    store._keyring = fake
    return store


def test_deleting_a_secret_missing_from_the_keyring_is_fine():
    from keyring.errors import PasswordDeleteError

    store = _store_with(_FakeKeyring(PasswordDeleteError("no such password")))
    store.set("k", "v", persist=False)
    store.delete("k")
    assert store.get("k") is None


def test_a_keyring_that_fails_to_delete_is_reported_not_swallowed():
    from keyring.errors import KeyringLocked
    from kvist_web.security import SecretDeleteError

    store = _store_with(_FakeKeyring(KeyringLocked("locked")))
    store.set("k", "v", persist=False)
    with pytest.raises(SecretDeleteError) as caught:
        store.delete("k")
    assert " / " in str(caught.value) and "locked" in str(caught.value)
    assert store._memory == {}


def test_a_broken_keyring_on_read_is_logged_and_gives_nothing(caplog):
    from keyring.errors import KeyringLocked

    store = _store_with(_FakeKeyring(KeyringLocked("locked")))
    with caplog.at_level("WARNING"):
        assert store.get("k") is None
    assert "locked" in caplog.text


def test_a_broken_keyring_on_save_keeps_memory_and_says_not_persisted(caplog):
    from keyring.errors import PasswordSetError

    store = _store_with(_FakeKeyring(PasswordSetError("denied")))
    with caplog.at_level("WARNING"):
        assert store.set("k", "v") is False
    assert store.get("k") == "v"
    assert "denied" in caplog.text


def test_unexpected_keyring_bugs_are_not_swallowed():
    store = _store_with(_FakeKeyring(TypeError("bug")))
    with pytest.raises(TypeError):
        store.get("k")
    with pytest.raises(TypeError):
        store.delete("k")
