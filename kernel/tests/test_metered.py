# -*- coding: utf-8 -*-
"""Side calls (classifier, title, the line said aside) are counted in the session's spend."""
from __future__ import annotations

from types import SimpleNamespace

from kernel.agent import agent_model
from kernel.agent.agent_tools import auto_classifier
from kernel.agent.metered import USAGE_KIND_KEY, forward_spend
from kernel.session.session_titler import generate_session_title


def _usage(prompt=1000, completion=40, read=800, write=100):
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, cache_write_tokens=write,
                           prompt_tokens_details=SimpleNamespace(cached_tokens=read))


def _answer(content="ok", usage=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=usage)


def _delta(content=None, usage=None):
    choices = [] if content is None else [SimpleNamespace(delta=SimpleNamespace(content=content))]
    return SimpleNamespace(choices=choices, usage=usage)


def _agent(agent_factory, create, **config):
    agent = agent_factory(cache_enabled=False, **config)
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    spent: list[dict] = []
    agent._ui.print_usage = spent.append
    return agent, spent


def _side_request(**extra):
    return {"model": "fast", "messages": [{"role": "user", "content": "curl"}], USAGE_KIND_KEY: "classifier", **extra}


def test_the_classifier_is_counted_as_spend_that_is_not_the_conversation_s_model(agent_factory):
    sent: list[dict] = []
    agent, spent = _agent(agent_factory, lambda **kwargs: sent.append(kwargs) or _answer(usage=_usage()))

    auto_classifier(agent)._ask([{"role": "user", "content": "curl"}])

    [event] = spent
    assert USAGE_KIND_KEY not in sent[0]
    assert (event["kind"], event["side"], event["model"], event["usage_source"]) == ("classifier", True, "", "provider")
    assert (event["input_tokens"], event["output_tokens"], event["cache_read_tokens"]) == (1000, 40, 800)
    assert agent._usage_totals.calls == 1 and agent._usage_totals.input_tokens == 1000


def test_a_step_s_request_is_left_to_the_step_loop(agent_factory):
    agent, spent = _agent(agent_factory, lambda **kwargs: _answer(usage=_usage()))

    agent_model._send_completion(agent, {"model": "m", "messages": []})

    assert spent == []


def test_a_streamed_side_call_is_counted_from_its_last_chunk(agent_factory):
    sent: list[dict] = []
    chunks = [_delta("Reading "), _delta("the file"), _delta(usage=_usage())]
    agent, spent = _agent(agent_factory, lambda **kwargs: sent.append(kwargs) or iter(chunks))

    stream = agent_model._send_completion(agent, _side_request(stream=True))
    assert spent == []
    assert list(stream) == chunks
    stream.close()

    assert sent[0]["stream_options"] == {"include_usage": True}
    [event] = spent
    assert (event["input_tokens"], event["output_tokens"], event["usage_source"]) == (1000, 40, "provider")


def test_a_stream_left_early_is_counted_once_from_an_estimate(agent_factory):
    agent, spent = _agent(agent_factory, lambda **kwargs: iter([_delta("Reading "), _delta("the file")]))

    stream = agent_model._send_completion(agent, _side_request(stream=True))
    next(iter(stream))
    stream.close()
    stream.close()

    [event] = spent
    assert event["usage_source"] == "estimated" and event["input_tokens"] > 0 and event["output_tokens"] > 0


def test_a_gateway_that_refuses_stream_options_still_answers(agent_factory):
    def create(**kwargs):
        if "stream_options" in kwargs:
            raise RuntimeError("unknown parameter: stream_options")
        return iter([_delta("line")])

    agent, spent = _agent(agent_factory, create)

    list(agent_model._send_completion(agent, _side_request(stream=True)))

    assert [event["kind"] for event in spent] == ["classifier"]


def test_the_session_title_is_billed_to_the_session(agent_factory):
    agent, spent = _agent(agent_factory, lambda **kwargs: _answer("Fix the build", _usage()))

    title = generate_session_title(agent.client, agent.config, "fix it", "done", usage_owner=agent)

    assert title == "Fix the build"
    assert [(event["kind"], event["side"]) for event in spent] == [("title", True)]


def test_a_member_s_call_is_shown_in_the_main_conversation_without_entering_its_totals(agent_factory):
    agent, spent = _agent(agent_factory, lambda **kwargs: _answer())

    forward_spend(agent, {"input_tokens": 10, "output_tokens": 1, "model": "m", "cost_usd": 0.5}, "council-1", "council")

    [event] = spent
    assert (event["agent_id"], event["kind"], event["side"], event["model"], event["cost_usd"]) == (
        "council-1", "council", True, "", 0.5)
    assert agent._usage_totals.calls == 0
