# -*- coding: utf-8 -*-
"""The native-tools verdict outlives the process: the next launch answers without a probe."""
from __future__ import annotations

import json
import time

import pytest

from kernel.agent import agent_model
from kernel.llm import native_tools_cache
from kernel.tests.test_native_probe_retry import _agent, _Provider


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    monkeypatch.setattr(agent_model, "_NATIVE_TOOL_SUPPORT", {})
    monkeypatch.delenv("AGENT_NATIVE_TOOLS", raising=False)


def _new_launch(monkeypatch) -> None:
    monkeypatch.setattr(agent_model, "_NATIVE_TOOL_SUPPORT", {})


def test_a_new_launch_reuses_the_verdict_without_probing(agent_factory, monkeypatch):
    first = _agent(agent_factory, _Provider([True]), [])
    assert agent_model.native_tools_supported(first, "m") is True

    _new_launch(monkeypatch)
    provider = _Provider([])
    second = _agent(agent_factory, provider, [])

    assert agent_model.native_tools_supported(second, "m") is True
    assert provider.probe_count == 0


def test_a_rejection_is_remembered_for_the_next_launch(agent_factory, monkeypatch):
    agent = _agent(agent_factory, _Provider([True]), [])
    agent_model.native_tools_supported(agent, "m")
    agent_model.forget_native_tools(agent, "m")

    _new_launch(monkeypatch)
    provider = _Provider([])
    again = _agent(agent_factory, provider, [])

    assert agent_model.native_tools_verdict(again, "m") == (False, "provider_rejected")
    assert provider.probe_count == 0


def test_a_lost_probe_is_not_remembered(agent_factory, monkeypatch):
    agent = _agent(agent_factory, _Provider([TimeoutError("network")]), [])
    monkeypatch.setattr(agent_model, "_is_transient_error", lambda error: True)

    assert agent_model.native_tools_supported(agent, "m") is None
    assert native_tools_cache.recall(agent.config.provider, "m") is None


def test_a_stale_verdict_answers_at_once_and_is_asked_again_in_the_background(agent_factory, monkeypatch):
    agent = _agent(agent_factory, _Provider([True]), [])
    agent_model.native_tools_supported(agent, "m")
    path, _boundary = native_tools_cache._location()
    stored = json.loads(path.read_text(encoding="utf-8"))
    for entry in stored.values():
        entry["checked_at"] = time.time() - native_tools_cache.STALE_AFTER - 1
    path.write_text(json.dumps(stored), encoding="utf-8")

    _new_launch(monkeypatch)
    started: list = []
    monkeypatch.setattr(
        agent_model, "_refresh_native_tools_in_background", lambda self, model: started.append(model)
    )
    provider = _Provider([])
    later = _agent(agent_factory, provider, [])

    assert agent_model.native_tools_supported(later, "m") is True
    assert provider.probe_count == 0
    assert started == ["m"]
