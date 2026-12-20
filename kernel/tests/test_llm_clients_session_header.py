# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from kernel.llm import llm_clients
from kernel.llm.llm_clients import request_session_headers


@pytest.fixture
def go_key(monkeypatch):
    keys = {"opencode_go_api_key": "key-one"}
    monkeypatch.setattr(
        "kernel.config.user_config.load_available_credentials",
        lambda names: {name: keys[name] for name in names if name in keys},
    )
    llm_clients._cache_route.cache_clear()
    yield keys
    llm_clients._cache_route.cache_clear()


def test_opencode_go_routes_every_conversation_of_an_account_alike(go_key):
    # The gateway keeps its prompt cache per header value: one value per account lets a new session reuse it.
    first = request_session_headers("opencode-go", "session-a")["x-opencode-session"]
    assert request_session_headers("opencode-go", "session-b") == {"x-opencode-session": first}
    assert "key-one" not in first


def test_opencode_go_accounts_get_different_routes(go_key):
    first = request_session_headers("opencode-go", "s")["x-opencode-session"]
    go_key["opencode_go_api_key"] = "key-two"
    llm_clients._cache_route.cache_clear()
    assert request_session_headers("opencode-go", "s")["x-opencode-session"] != first


def test_opencode_go_without_a_saved_key_uses_the_conversation(go_key):
    go_key.clear()
    llm_clients._cache_route.cache_clear()
    assert request_session_headers("opencode-go", "abc") == {"x-opencode-session": "abc"}


def test_other_providers_get_no_header():
    assert request_session_headers("deepseek", "abc") == {}
    assert request_session_headers("opencode-zen", "abc") == {}
