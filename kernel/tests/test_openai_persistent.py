# -*- coding: utf-8 -*-
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from kernel.llm.reasoning_effort import merge_reasoning_kwargs, reasoning_request_kwargs
from kernel.providers import chatgpt_client, openai_persistent as persistent


def event(kind, sequence, **fields):
    return NS(type=kind, sequence_number=sequence, **fields)


def created():
    return event("response.created", 0, response=NS(id="resp_1"))


def completed(sequence):
    usage = NS(input_tokens=10, output_tokens=5, total_tokens=15, input_tokens_details=None)
    return event("response.completed", sequence, response=NS(id="resp_1", usage=usage))


class Client:
    """The part of the OpenAI SDK the transport uses; each stream is a list of events."""

    def __init__(self, *streams):
        self.streams = list(streams)
        self.requests, self.resumed_after, self.cancelled = [], [], []
        self.responses = self

    def with_options(self, **options):
        return self

    def create(self, **request):
        self.requests.append(request)
        return self.streams.pop(0)

    def retrieve(self, response_id, *, stream, starting_after):
        self.resumed_after.append(starting_after)
        return self.streams.pop(0)

    def cancel(self, response_id):
        self.cancelled.append(response_id)


REQUEST = {"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "go"}],
           "reasoning_effort": "persistent", "stream": True}


@pytest.mark.parametrize("provider,model,long_run,sent", [
    ("openai", "gpt-6.3-astra", True, "persistent"),
    ("openai", "gpt-6.3-astra", False, "max"),
    ("openai", "gpt-6.3-astra-mini", True, "xhigh"),
    ("openai", "gpt-6-astra", True, "max"),
    ("openai", "gpt-5.6-sol", True, "xhigh"),
    ("chatgpt", "gpt-6.3-astra", True, "persistent"),
    ("chatgpt", "gpt-6.3-astra", False, "max"),
    ("chatgpt", "gpt-6.2-astra", True, "max"),
    ("openrouter", "openai/gpt-6.3-astra", True, None),
])
def test_persistent_is_asked_only_by_the_work_loop_of_a_supporting_model(provider, model, long_run, sent):
    kwargs = reasoning_request_kwargs(provider, "persistent", model, long_run=long_run)

    if sent is None:
        assert kwargs == {"extra_body": {"reasoning": {"effort": "max"}}}
    else:
        assert kwargs == {"reasoning_effort": sent}


def test_astra_takes_low_where_other_openai_models_take_minimal():
    request = {"model": "gpt-6.3-astra"}

    merge_reasoning_kwargs(request, "openai", "false")

    assert request["reasoning_effort"] == "low"


def test_the_chatgpt_plan_gets_the_wire_value_codex_sends():
    request = chatgpt_client._request(REQUEST)

    assert request["reasoning"]["effort"] == "disabled"
    assert "background" not in request and "tools" not in request


def test_request_is_a_background_one_with_a_deadline_a_clock_and_no_effort():
    client = Client([created(), completed(1)])

    list(persistent.create_persistent(client, REQUEST))

    sent = client.requests[0]
    assert sent["background"] is True and sent["store"] is False and sent["stream"] is True
    assert sent["reasoning"] == {"summary": "auto", "experimental": {"persistent": {"deadline": "24h"}}}
    assert {"type": "clock"} in sent["tools"]


def test_a_dropped_stream_resumes_after_the_last_event(monkeypatch):
    monkeypatch.setattr(persistent, "_RESUME_PAUSE_SECONDS", 0)
    first = [created(), event("response.output_text.delta", 1, delta="a")]
    client = Client(first, [event("response.output_text.delta", 2, delta="b"), completed(3)])

    chunks = list(persistent.create_persistent(client, REQUEST))

    assert "".join(chunk.choices[0].delta.content for chunk in chunks) == "ab"
    assert client.resumed_after == [1]
    assert client.cancelled == []


def test_closing_an_unfinished_stream_cancels_the_response_once():
    client = Client([created(), event("response.output_text.delta", 1, delta="a")])
    stream = persistent.create_persistent(client, REQUEST)

    stream.close()
    stream.close()

    assert client.cancelled == ["resp_1"]


def test_closing_a_finished_stream_cancels_nothing():
    client = Client([created(), completed(1)])
    stream = persistent.create_persistent(client, REQUEST)
    list(stream)

    stream.close()

    assert client.cancelled == []


def test_an_expired_deadline_keeps_the_output_as_cut_off():
    expired = event("response.incomplete", 2, response=NS(id="resp_1", usage=None))
    client = Client([created(), event("response.output_text.delta", 1, delta="half"), expired])

    chunks = list(persistent.create_persistent(client, REQUEST))

    assert chunks[-1].choices[0].finish_reason == "length"
