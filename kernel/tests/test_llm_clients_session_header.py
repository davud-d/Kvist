# -*- coding: utf-8 -*-
from __future__ import annotations

from types import SimpleNamespace

import pytest

from kernel.agent.agent_model import _create_completion_with_reasoning_fallback
from kernel.agent.metered import USAGE_KIND_KEY
from kernel.llm.llm_clients import request_session_headers, side_session_id


def test_opencode_go_gets_the_conversation_header():
    assert request_session_headers("opencode-go", "abc") == {"x-opencode-session": "abc"}


def test_other_providers_get_no_header():
    assert request_session_headers("deepseek", "abc") == {}
    assert request_session_headers("opencode-zen", "abc") == {}


def _sent_session(kind: str | None, monkeypatch) -> str:
    """The session header a request of ``kind`` reaches the gateway with."""
    sent: list[dict] = []
    monkeypatch.setattr("kernel.agent.agent_model._send_completion", lambda _agent, request: sent.append(request))
    agent = SimpleNamespace(config=SimpleNamespace(provider="opencode-go"), llm_session_id="main")
    request = {"model": "m", "messages": []}
    if kind:
        request[USAGE_KIND_KEY] = kind
    _create_completion_with_reasoning_fallback(agent, request)
    return sent[0]["extra_headers"]["x-opencode-session"]


@pytest.mark.parametrize("kind", [None, "step", "chat", "report"])
def test_the_conversation_itself_keeps_the_main_session(kind, monkeypatch):
    assert _sent_session(kind, monkeypatch) == "main"


def test_every_kind_of_side_call_has_its_own_stable_session(monkeypatch):
    kinds = ["aside", "narration", "memory", "probe", "skill:browser", "skill:video"]
    sessions = [_sent_session(kind, monkeypatch) for kind in kinds]
    assert len({"main", *sessions}) == len(kinds) + 1
    assert sessions == [_sent_session(kind, monkeypatch) for kind in kinds]
    assert side_session_id("other", "aside") not in sessions
