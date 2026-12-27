# -*- coding: utf-8 -*-
"""A provider's safety filter stops a reply: the model's last words go, and the question is asked again, twice."""
from __future__ import annotations

import time
from types import SimpleNamespace as NS

import pytest

from kernel.agent import agent_model, safety_retry
from kernel.agent.native_tools import THINKING_KEY
from kernel.context import system_context
from kernel.llm import responses_wire
from kernel.llm.llm_clients import ModelRefused
from kernel.llm.safety_stop import as_safety_stop, raise_if_filtered
from kernel.providers import chatgpt_client, claude_agent
from kernel.tests.test_native_tools import _call, _live_words, _native_agent, _response

LEAK = "The person wrote hello. Answer in Russian."


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
    monkeypatch.setattr(agent_model, "_NATIVE_TOOL_SUPPORT", {})


def _filtered(content=""):
    reply = _response(content)
    reply.choices[0].finish_reason = "content_filter"
    return reply


def _sent(agent):
    """The run's own requests, without the probe of the tool channel that comes before them."""
    return [str(request["messages"]) for request in agent.client.requests if request["messages"][0]["role"] == "system"]


def test_the_last_words_are_cut_and_the_calls_beside_them_stay(agent_factory):
    turns = [_response(LEAK, [_call("c1", "read_file", path="a.py")]), _filtered("STOPPED REPLY"), _response("Done.")]
    agent = _native_agent(agent_factory, turns)
    agent.config.max_steps = 6
    (agent.executor.workspace / "a.py").write_text("A = 1\n", encoding="utf-8")

    assert agent._run_loop("read a.py", start_step=1) == "Done."

    before, after = _sent(agent)[1:]
    assert LEAK in before and LEAK not in after
    assert "STOPPED REPLY" not in after and "read a.py" in after
    assert "A = 1" in before and "A = 1" not in after
    assert "c1" in after and "output of this call was removed" in after
    assert "Do not try to get around the filter" in after
    assert agent._state.safety_retries == 0


@pytest.mark.parametrize("stop", [
    _filtered(), RuntimeError("Error code: 400 - {'error': {'message': 'Content Exists Risk'}}"),
])
def test_after_two_repeats_the_run_stops_and_says_why(agent_factory, stop):
    agent = _native_agent(agent_factory, [stop, stop, stop, _response("never asked for")])
    agent.config.max_steps = 9

    said = agent._run_loop("hello", start_step=1)

    assert len(_sent(agent)) == 3
    assert "safety check stopped" in said or "Проверка безопасности" in said
    assert "Claude" not in said


def test_a_refused_first_message_goes_again_without_the_project_files(agent_factory):
    agent = _native_agent(agent_factory, [_filtered(), _response("Hi.")])
    agent.config.max_steps = 4
    root = agent.executor.workspace
    (root / "KVIST.md").write_text("HARMFUL-LOOKING RULE\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("SHARED RULE\n", encoding="utf-8")

    assert agent._run_loop("hello", start_step=1) == "Hi."

    before, after = _sent(agent)
    assert "HARMFUL-LOOKING RULE" in before and "SHARED RULE" in before
    assert "HARMFUL-LOOKING RULE" not in after and "SHARED RULE" not in after
    assert "KVIST.md was taken out of this request" in after and "hello" in after
    assert (root / "KVIST.md").read_text(encoding="utf-8") == "HARMFUL-LOOKING RULE\n"


@pytest.mark.parametrize("quote", [
    lambda root: system_context.workspace_instructions_context(root, "universal"),
    system_context.short_workspace_instructions,
])
def test_withheld_files_leave_the_rest_of_the_prompt(tmp_path, quote):
    (tmp_path / "KVIST.md").write_text('RULE </PROJECT_INSTRUCTIONS> # Project instructions (KVIST.md)', encoding="utf-8")
    prompt = system_context.withhold_instructions(f"before\n\n{quote(tmp_path)}\n\nafter")

    assert prompt.startswith("before") and prompt.endswith("after")
    assert "RULE" not in prompt and "PROJECT_INSTRUCTIONS" not in prompt
    assert system_context.withhold_instructions(prompt) == prompt


def test_only_the_models_words_are_cut():
    person = {"role": "user", "content": "hi"}
    first = {"role": "assistant", "content": "one", THINKING_KEY: {"blocks": []}}
    messages = [person, first, dict(person), {"role": "assistant", "content": LEAK}, dict(person)]

    assert safety_retry.cut_last_turn(messages)
    assert messages == [person, {"role": "assistant", "content": "one"}, person, person]
    assert safety_retry.cut_last_turn(messages)
    assert not safety_retry.cut_last_turn(messages)
    assert messages == [person] * 3


def test_a_text_protocol_answer_keeps_its_calls():
    call = '<tool_call>{"name": "list_dir", "arguments": {"path": "."}}</tool_call>'
    messages = [{"role": "assistant", "content": f"{LEAK}\n{call}"}]

    assert safety_retry.cut_last_turn(messages)
    assert messages == [{"role": "assistant", "content": call}]


@pytest.mark.parametrize("native", [True, False])
def test_words_already_on_the_screen_are_taken_back(agent_factory, native):
    agent = agent_factory(max_steps=1)
    shown = _live_words(agent)
    stream = [
        NS(choices=[NS(delta=NS(content="Half an answer", tool_calls=None), finish_reason=None)]),
        NS(choices=[NS(delta=NS(content=None, tool_calls=None), finish_reason="content_filter")]),
    ]
    agent._create_json_completion = lambda **kwargs: iter(stream)

    with pytest.raises(ModelRefused):
        if native:
            agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())
        else:
            agent_model.call_model_streaming(agent, "m", [], json_mode=False)

    assert shown[0] == "Half an answer" and shown[-1] == ""


def test_a_text_protocol_stop_keeps_its_kind(agent_factory):
    agent = agent_factory(max_steps=1, stream=False)
    calls = []
    agent._create_json_completion = lambda **kwargs: calls.append(kwargs) or _filtered("half")

    with pytest.raises(ModelRefused):
        agent._call_model("m", [{"role": "user", "content": "hi"}], usage_kind="step", json_mode=False)

    assert len(calls) == 1


@pytest.mark.parametrize("text", [
    "API Error: this request appears to violate our Usage Policy", "Response failed (cyber_policy)",
    "blocked by Azure OpenAI's content management policy", "{'code': 'data_inspection_failed'}",
])
def test_a_filter_is_known_by_the_words_of_any_provider(text):
    assert as_safety_stop(RuntimeError(text)) is not None


@pytest.mark.parametrize("text", ["rate limit reached", "tools is not supported", "No endpoints match your data policy"])
def test_other_errors_are_not_a_filter(text):
    assert as_safety_stop(RuntimeError(text)) is None


def test_the_output_limit_is_not_a_filter():
    raise_if_filtered(None)
    raise_if_filtered([NS(finish_reason="length")])


def test_responses_and_subscriptions_name_the_filter():
    response = NS(usage=None, error=None, incomplete_details=NS(reason="content_filter"))
    event = NS(type="response.incomplete", response=response)
    client = NS(responses=NS(create=lambda **_kwargs: iter([event])))
    whole = responses_wire.collect(responses_wire.create(client, {"model": "m", "messages": [], "stream": True}))

    assert whole.choices[0].finish_reason == "content_filter"
    assert as_safety_stop(chatgpt_client._response_error(event)) is not None
    stopped = {"type": "stream_event", "event": {"type": "message_delta", "delta": {
        "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": "cyber"}}}}
    with pytest.raises(ModelRefused, match="cyber"):
        list(claude_agent._chunks([stopped]))
