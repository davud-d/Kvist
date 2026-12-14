# -*- coding: utf-8 -*-
"""The Responses channel: chosen by the probe, remembered per endpoint, left again after a refusal."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from kernel.agent import agent_model
from kernel.llm import native_tools_cache, responses_wire
from kernel.llm.anthropic_wire import THINKING_KEY
from kernel.tests.test_native_tools import _call, _response


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    monkeypatch.setattr(agent_model, "_NATIVE_TOOL_SUPPORT", {})
    monkeypatch.setattr(agent_model, "_PROTOCOLS", {})
    monkeypatch.delenv("AGENT_NATIVE_TOOLS", raising=False)


class _Item(NS):
    def model_dump(self, **_kwargs):
        return dict(vars(self))


def _reply(*items):
    return NS(status="completed", output=list(items), usage=None)


def _function_call(name: str, arguments: str):
    return _Item(type="function_call", call_id="c1", name=name, arguments=arguments, namespace=None)


def _thought():
    return _Item(type="reasoning", id="rs_1", summary=[], encrypted_content="sealed")


class _Refusal(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"Error code: {status_code} - refused")
        self.status_code = status_code


class _Gateway:
    """Both APIs; ``broken`` names the one that refuses a result sent back."""

    base_url = "https://gateway.test/v1"

    def __init__(self, broken: str | None = None):
        self.broken = broken
        self.sent: list[tuple[str, dict]] = []
        self.responses = NS(create=self._responses)
        self.chat = NS(completions=NS(create=self._chat))

    def _responses(self, **kwargs):
        self.sent.append(("responses", kwargs))
        if not any(item.get("type") == "function_call_output" for item in kwargs["input"]):
            return _reply(_thought(), _function_call("ping", '{"ok": true}'))
        if self.broken == "responses":
            raise _Refusal(404)
        return _reply()

    def _chat(self, **kwargs):
        self.sent.append(("chat", kwargs))
        if kwargs["messages"][-1]["role"] != "tool":
            return _response(calls=[_call("probe", "ping", ok=True)])
        if self.broken == "chat":
            raise _Refusal(400)
        return _response("ok")


def _agent(agent_factory, client):
    agent = agent_factory(max_steps=1, stream=False)
    agent.client = client
    return agent


def test_a_provider_that_takes_responses_is_talked_to_over_it(agent_factory):
    agent = _agent(agent_factory, _Gateway())

    assert agent_model.native_tools_verdict(agent, "m") == (True, "probe_ok")

    assert agent_model.wire_protocol(agent, "m") == "responses"
    assert [channel for channel, _ in agent.client.sent] == ["responses", "responses"]
    # The result goes back together with the reasoning that asked for it.
    assert [item.get("type") for item in agent.client.sent[1][1]["input"][1:]] == [
        "reasoning", "function_call", "function_call_output"]


def test_a_refused_result_over_responses_falls_back_to_chat(agent_factory):
    agent = _agent(agent_factory, _Gateway(broken="responses"))

    assert agent_model.native_tools_verdict(agent, "m") == (True, "probe_ok")

    assert agent_model.wire_protocol(agent, "m") == "chat"


def test_the_channel_is_remembered_per_endpoint(agent_factory, monkeypatch):
    agent_model.native_tools_verdict(_agent(agent_factory, _Gateway()), "m")
    monkeypatch.setattr(agent_model, "_PROTOCOLS", {})
    later = _agent(agent_factory, _Gateway())

    assert agent_model.wire_protocol(later, "m") == "responses"
    assert later.client.sent == []
    assert native_tools_cache.recall(later.config.provider, "m", "https://elsewhere.test/v1") is None


def test_after_a_refusal_both_apis_are_asked_again(agent_factory):
    agent = _agent(agent_factory, _Gateway())
    agent_model.native_tools_verdict(agent, "m")
    agent.client.broken = "responses"

    assert agent_model.reprobe_wire(agent, "m") is True

    assert agent_model.wire_protocol(agent, "m") == "chat"
    assert native_tools_cache.recall(agent.config.provider, "m", _Gateway.base_url).protocol == "chat"


def test_only_a_refused_request_is_a_reason_to_change_the_api():
    assert agent_model.refuses_wire(_Refusal(400))
    assert not agent_model.refuses_wire(_Refusal(429))
    assert not agent_model.refuses_wire(_Refusal(500))
    assert not agent_model.refuses_wire(TimeoutError())


def test_stored_reasoning_stays_out_of_a_chat_shaped_history():
    message = {"role": "assistant", "content": "hi",
               THINKING_KEY: {"blocks": [{"type": "thinking", "thinking": "x"}]}}

    assert responses_wire.input_items([message], system_role="system", namespace=None) == [
        {"role": "assistant", "content": "hi"}]


def test_a_stream_becomes_chunks_with_its_reasoning_and_cut_off():
    events = [
        NS(type="response.reasoning_summary_text.delta", delta="why"),
        NS(type="response.output_item.done", output_index=0, item=_thought()),
        NS(type="response.output_text.delta", delta="hel"),
        NS(type="response.incomplete", response=NS(usage=None)),
    ]
    client = NS(responses=NS(create=lambda **_kwargs: iter(events)))

    whole = responses_wire.collect(responses_wire.create(client, {"model": "m", "messages": [], "stream": True}))

    message = whole.choices[0].message
    assert (message.content, message.reasoning, whole.choices[0].finish_reason) == ("hel", "why", "length")
    assert message.thinking_blocks[0]["encrypted_content"] == "sealed"


@pytest.mark.parametrize(
    ("sealed", "summary", "kept"),
    [("sealed", [], 1), (None, [{"type": "summary_text", "text": "t"}], 1), (None, [], 0)],
)
def test_only_reasoning_that_carries_the_thought_is_replayed(sealed, summary, kept):
    item = _Item(type="reasoning", id="rs_1", summary=summary, encrypted_content=sealed)
    events = [NS(type="response.output_item.done", output_index=0, item=item),
              NS(type="response.completed", response=NS(usage=None))]
    client = NS(responses=NS(create=lambda **_kwargs: iter(events)))

    whole = responses_wire.collect(responses_wire.create(client, {"model": "m", "messages": [], "stream": True}))

    assert len(whole.choices[0].message.thinking_blocks) == kept


def test_a_stream_that_stops_early_is_an_error():
    client = NS(responses=NS(create=lambda **_kwargs: iter([])))

    with pytest.raises(RuntimeError, match="before completion"):
        list(responses_wire.create(client, {"model": "m", "messages": [], "stream": True}))
