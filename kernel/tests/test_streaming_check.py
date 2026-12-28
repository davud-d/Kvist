# -*- coding: utf-8 -*-
"""A provider streams once one simple streamed question was answered; nothing else decides it."""
from __future__ import annotations

import time
from types import SimpleNamespace as NS

import pytest

from kernel.agent import agent_model
from kernel.config import user_config
from kernel.llm import llm_clients, streaming_check


def _chunk(text: str = "", reasoning: str = ""):
    return NS(choices=[NS(delta=NS(content=text, reasoning_content=reasoning), finish_reason=None)], usage=None)


_WHOLE = NS(choices=[NS(message=NS(content="ok", tool_calls=None), finish_reason="stop")], usage=None)


class _Provider:
    """Answers a streamed and a plain question as told; an exception is raised."""

    def __init__(self, streamed, plain=_WHOLE):
        self.chat = NS(completions=self)
        self.streamed, self.plain = streamed, plain
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        answer = self.streamed if kwargs.get("stream") else self.plain
        if isinstance(answer, Exception):
            raise answer
        return iter(answer) if isinstance(answer, list) else answer


def _agent(agent_factory, provider, name="qwen"):
    agent = agent_factory(provider=name, stream=False, stream_unsettled=True)
    agent.client = provider
    return agent


def _broken_stream():
    yield _chunk("o")
    raise ConnectionError("cut")


@pytest.mark.parametrize("answer", [[_chunk("ok")], [_chunk(reasoning="hm"), _chunk("ok")], [_chunk(reasoning="hm")]])
def test_one_streamed_answer_turns_streaming_on_for_good(agent_factory, answer):
    provider = _Provider(answer)
    agent = _agent(agent_factory, provider)
    assert streaming_check.verdict("qwen") is None

    agent_model.settle_streaming(agent, "m")

    assert agent.config.stream is True and agent.config.stream_unsettled is False
    assert len(provider.requests) == 1
    later = _agent(agent_factory, _Provider([]))
    agent_model.settle_streaming(later, "m")
    assert later.config.stream is True and later.client.requests == []


@pytest.mark.parametrize("streamed", [
    RuntimeError("stream is not supported"), TimeoutError("timed out"), [], [_chunk("")], _WHOLE, _broken_stream(), ["plain", "text"],
])
def test_a_provider_that_answers_only_whole_stays_without_streaming(agent_factory, streamed):
    provider = _Provider(streamed)
    agent = _agent(agent_factory, provider)
    agent_model.settle_streaming(agent, "m")
    assert agent.config.stream is False and agent.config.stream_unsettled is False
    assert [bool(request.get("stream")) for request in provider.requests] == [True, False]
    assert streaming_check.verdict("qwen") is False


def test_no_answer_at_all_is_no_verdict_and_is_asked_again(agent_factory):
    agent = _agent(agent_factory, _Provider(ConnectionError("down"), ConnectionError("down")))
    agent_model.settle_streaming(agent, "m")
    assert agent.config.stream is False and agent.config.stream_unsettled is True
    assert streaming_check.verdict("qwen") is None

    agent.client = _Provider([_chunk("ok")])
    agent_model.settle_streaming(agent, "m")
    assert agent.config.stream is True


def test_a_failed_check_is_repeated_after_a_day_and_a_passed_one_never(monkeypatch):
    streaming_check.remember("qwen", False)
    streaming_check.remember("openai", True)
    assert not streaming_check.recheck_due("qwen")
    now = time.time()
    monkeypatch.setattr(streaming_check.time, "time", lambda: now + streaming_check.RECHECK_AFTER + 1)
    assert streaming_check.recheck_due("qwen")
    assert not streaming_check.recheck_due("openai")


def _save_custom(**extra):
    user_config.save_custom_provider("gw", {
        "label": "gw", "base_url": "https://gw.test/v1", "api_key": "", "models": {"fast": "m", "smart": "m"}, **extra,
    })


def test_a_custom_provider_saved_with_streaming_off_by_default_is_still_checked():
    _save_custom(streaming=False)
    assert streaming_check.verdict("custom:gw") is None
    _save_custom(streaming=True)
    assert streaming_check.verdict("custom:gw") is True


def test_the_persons_choice_outranks_the_check():
    _save_custom(streaming=False)
    streaming_check.remember("custom:gw", False, chosen=True)
    assert streaming_check.verdict("custom:gw") is False
    assert not streaming_check.recheck_due("custom:gw")


def test_a_custom_provider_moved_to_another_address_is_asked_again():
    _save_custom()
    streaming_check.remember("custom:gw", True)
    assert llm_clients.provider_supports_streaming("custom:gw") is True
    _save_custom(base_url="https://other.test/v1")
    assert streaming_check.verdict("custom:gw") is None
