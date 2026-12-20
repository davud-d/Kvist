# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
import dataclasses
import json

import pytest

from kvist_cloud.llm_catalog import catalog
from kvist_cloud.llm_wire import UsageReader, WireError, prepare

CAT = catalog()
ALLOWED = frozenset({"claude-sonnet-5-5", "deepseek-flash", "claude-haiku-5-5"})


def anthropic(**extra) -> dict:
    return {"model": "claude-sonnet-5-5", "max_tokens": 1000,
            "messages": [{"role": "user", "content": "hi"}], **extra}


def openai(**extra) -> dict:
    return {"model": "deepseek-flash", "messages": [{"role": "user", "content": "hi"}], **extra}


def run_a(body: dict, **kw):
    return prepare("anthropic", body, kw.get("allowed", ALLOWED), kw.get("cat", CAT), "u42")


def run_o(body: dict, **kw):
    return prepare("openai", body, kw.get("allowed", ALLOWED), kw.get("cat", CAT), "u42")


def refused(call, status: int, code: str) -> None:
    with pytest.raises(WireError) as caught:
        call()
    assert (caught.value.status, caught.value.code) == (status, code)


# ── attacks: Anthropic ──


def test_anthropic_spoofed_metadata_replaced():
    body = run_a(anthropic(metadata={"user_id": "someone-else", "x": 1})).body
    assert body["metadata"] == {"user_id": "u42"}


@pytest.mark.parametrize("field", ["speed", "fast_mode", "inference_geo", "service_tier", "container",
                                   "mcp_servers", "betas", "context_management", "anything_new"])
def test_anthropic_unknown_and_costly_fields_dropped(field):
    assert field not in run_a(anthropic(**{field: "fast"})).body


def test_anthropic_server_tools_refused():
    for tool in ({"type": "web_search_20250305", "name": "web_search"},
                 {"type": "code_execution_20250522", "name": "code_execution"},
                 {"type": "web_fetch_20250910", "name": "web_fetch"},
                 {"type": "bash_20250124", "name": "bash"},
                 {"type": "computer_20250124", "name": "computer"}):
        refused(lambda tool=tool: run_a(anthropic(tools=[tool])), 400, "tool_not_allowed")


def test_anthropic_client_tool_kept_and_stripped_of_extras():
    tool = {"name": "read", "description": "d", "input_schema": {"type": "object"}, "allowed_callers": ["x"]}
    assert run_a(anthropic(tools=[{**tool, "type": "custom"}])).body["tools"] == [
        {"name": "read", "description": "d", "input_schema": {"type": "object"}}]


def test_one_hour_cache_ttl_becomes_default_everywhere():
    hour = {"type": "ephemeral", "ttl": "1h"}
    body = run_a(anthropic(
        system=[{"type": "text", "text": "s", "cache_control": hour}],
        tools=[{"name": "t", "input_schema": {}, "cache_control": hour}],
        messages=[{"role": "user", "content": [
            {"type": "text", "text": "x", "cache_control": hour},
            {"type": "tool_result", "tool_use_id": "1", "content": [
                {"type": "text", "text": "y", "cache_control": hour}]}]}])).body
    dumped = json.dumps(body)
    assert "1h" not in dumped and dumped.count('"cache_control": {"type": "ephemeral"}') == 4


def test_max_tokens_capped_and_defaulted():
    spec = CAT.model("claude-sonnet-5-5")
    assert run_a(anthropic(max_tokens=10**9)).max_tokens == spec.max_output
    assert run_a(anthropic(max_tokens=10**9)).body["max_tokens"] == spec.max_output
    body = anthropic()
    del body["max_tokens"]
    assert run_a(body).max_tokens == spec.max_output
    assert run_a(anthropic(max_tokens=77)).max_tokens == 77


@pytest.mark.parametrize("value", [0, -5, "9", 1.5, True])
def test_bad_max_tokens(value):
    refused(lambda: run_a(anthropic(max_tokens=value)), 400, "invalid_request")


def test_unknown_block_type_refused():
    refused(lambda: run_a(anthropic(messages=[{"role": "user", "content": [
        {"type": "mcp_tool_use", "id": "1"}]}])), 400, "invalid_request")


def test_wrong_stream_type_refused():
    refused(lambda: run_a(anthropic(stream="yes")), 400, "invalid_request")


# ── attacks: OpenAI ──


@pytest.mark.parametrize("n", [2, 5, 0])
def test_n_must_be_one(n):
    refused(lambda: run_o(openai(n=n)), 400, "invalid_request")


def test_n_one_allowed():
    assert "n" not in run_o(openai(n=1)).body


@pytest.mark.parametrize("field", ["user", "metadata", "store", "service_tier", "web_search_options", "audio",
                                   "modalities", "prediction", "logprobs", "top_logprobs", "logit_bias"])
def test_openai_costly_fields_dropped(field):
    assert field not in run_o(openai(**{field: {"x": 1}})).body


def test_user_only_for_vendor_openai():
    assert "user" not in run_o(openai(user="spoof")).body
    cat = copy.copy(CAT)
    vendors = dict(CAT.vendors)
    vendors["deepseek"] = dataclasses.replace(vendors["deepseek"], id="openai")
    spec = dataclasses.replace(CAT.models["deepseek-flash"], vendor="openai")
    models = {**CAT.models, "deepseek-flash": spec}
    cat = dataclasses.replace(CAT, vendors={**vendors, "openai": vendors["deepseek"]}, models=models)
    assert run_o(openai(user="spoof"), cat=cat).body["user"] == "u42"


def test_openai_non_function_tool_refused():
    refused(lambda: run_o(openai(tools=[{"type": "web_search"}])), 400, "tool_not_allowed")


def test_openai_stream_forces_usage():
    body = run_o(openai(stream=True, stream_options={"include_usage": False, "x": 1})).body
    assert body["stream_options"] == {"include_usage": True}
    assert "stream_options" not in run_o(openai(stream_options={"include_usage": True})).body


def test_openai_token_limits_capped():
    spec = CAT.model("deepseek-flash")
    assert run_o(openai(max_tokens=10**9)).body["max_tokens"] == spec.max_output
    prepared = run_o(openai(max_completion_tokens=10**9))
    assert prepared.body["max_tokens"] == spec.max_output and "max_completion_tokens" not in prepared.body
    assert prepared.max_tokens == spec.max_output
    assert run_o(openai()).max_tokens == spec.max_output


def test_openai_unsupported_content_part_refused():
    refused(lambda: run_o(openai(messages=[{"role": "user", "content": [
        {"type": "input_audio", "input_audio": {"data": "x"}}]}])), 400, "invalid_request")


# ── model ──


def test_model_checks():
    refused(lambda: run_a(anthropic(model="claude-opus-5-5")), 403, "model_not_allowed")  # not in allowed
    refused(lambda: run_a(anthropic(model="nope")), 403, "model_not_allowed")
    refused(lambda: run_a(anthropic(model="deepseek-flash")), 403, "model_not_allowed")  # other wire
    refused(lambda: run_o(openai(model="claude-sonnet-5-5")), 403, "model_not_allowed")
    refused(lambda: run_a(anthropic(model=["claude-sonnet-5-5"])), 400, "invalid_request")
    body = anthropic()
    del body["model"]
    refused(lambda: run_a(body), 400, "invalid_request")


def test_disabled_model_refused():
    spec = dataclasses.replace(CAT.models["claude-sonnet-5-5"], enabled=False)
    cat = dataclasses.replace(CAT, models={**CAT.models, spec.id: spec})
    refused(lambda: run_a(anthropic(), cat=cat), 403, "model_not_allowed")


def test_model_replaced_by_upstream():
    spec = dataclasses.replace(CAT.models["claude-sonnet-5-5"], upstream="vendor-real-name")
    cat = dataclasses.replace(CAT, models={**CAT.models, spec.id: spec})
    prepared = run_a(anthropic(), cat=cat)
    assert prepared.body["model"] == "vendor-real-name" and prepared.model_id == "claude-sonnet-5-5"


# ── size ──


@pytest.mark.parametrize("body", [[], "x", None, 3])
def test_non_object_body(body):
    refused(lambda: run_a(body), 400, "invalid_request")


@pytest.mark.parametrize("messages", [None, [], "hi", ["hi"]])
def test_bad_messages(messages):
    refused(lambda: run_a(anthropic(messages=messages)), 400, "invalid_request")
    refused(lambda: run_o(openai(messages=messages)), 400, "invalid_request")


def test_context_too_long_and_just_under():
    cap = CAT.model("claude-haiku-5-5").context_cap  # 100000 tokens
    def big(chars: int) -> dict:
        return anthropic(model="claude-haiku-5-5", messages=[{"role": "user", "content": "a" * chars}])

    refused(lambda: run_a(big(int(cap * 4.5) + 100)), 400, "context_too_long")
    prepared = run_a(big(int(cap * 4.5) - 1000))
    assert prepared.input_estimate > cap  # the reservation is an upper bound, the check a lower one


def test_images_counted_as_fixed_tokens_not_base64():
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 4_000_000}}
    prepared = run_a(anthropic(messages=[{"role": "user", "content": [image, image, {"type": "text", "text": "x"}]}]))
    assert 4000 <= prepared.input_estimate < 4400
    url = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 4_000_000}}
    assert 2000 <= run_o(openai(messages=[{"role": "user", "content": [url]}])).input_estimate < 2300


def test_estimate_uses_utf8_bytes():
    ascii_est = run_a(anthropic(messages=[{"role": "user", "content": "a" * 1000}])).input_estimate
    cyr_est = run_a(anthropic(messages=[{"role": "user", "content": "я" * 1000}])).input_estimate
    assert cyr_est > ascii_est + 300


# ── prefix hash ──


def test_prefix_hash_stable_across_turns_and_distinct():
    first = anthropic(system="sys", tools=[{"name": "t", "input_schema": {}}])
    later = copy.deepcopy(first)
    later["messages"] += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "more"}]
    other = anthropic(system="sys", tools=[{"name": "t", "input_schema": {}}],
                      messages=[{"role": "user", "content": "different"}])
    a, b, c = run_a(first).prefix_hash, run_a(later).prefix_hash, run_a(other).prefix_hash
    assert a == b != c and len(a) == 16
    assert run_a(anthropic(system="other")).prefix_hash != run_a(anthropic(system="sys")).prefix_hash


def test_prefix_hash_openai():
    one = openai(messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "q"}])
    two = openai(messages=[*one["messages"], {"role": "assistant", "content": "a"}, {"role": "user", "content": "q2"}])
    assert run_o(one).prefix_hash == run_o(two).prefix_hash
    assert run_o(openai()).prefix_hash != run_o(one).prefix_hash


# ── realistic bodies from the core ──


def test_core_anthropic_body_survives():
    body = {
        "model": "claude-sonnet-5-5", "max_tokens": 32000, "stream": True, "temperature": 0.2,
        "system": [{"type": "text", "text": "shared", "cache_control": {"type": "ephemeral"}},
                   {"type": "text", "text": "tail", "cache_control": {"type": "ephemeral"}}],
        "messages": [
            {"role": "user", "content": "do it"},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "hm", "signature": "sig"},
                {"type": "tool_use", "id": "t1", "name": "read", "input": {"p": 1}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok",
                                          "cache_control": {"type": "ephemeral"}}]}],
        "tools": [{"name": "read", "description": "d", "input_schema": {"type": "object", "properties": {}},
                   "cache_control": {"type": "ephemeral"}}],
        "tool_choice": {"type": "auto"}, "stop_sequences": ["END"],
        "thinking": {"type": "adaptive"}, "output_config": {"effort": "high"},
    }
    prepared = run_a(copy.deepcopy(body))
    expected = {**body, "metadata": {"user_id": "u42"}}
    assert prepared.body == expected
    assert prepared.stream and prepared.max_tokens == 32000


def test_core_anthropic_legacy_thinking_and_forced_tool():
    body = anthropic(thinking={"type": "enabled", "budget_tokens": 8000}, top_p=0.9, top_k=5,
                     tool_choice={"type": "tool", "name": "read"},
                     tools=[{"name": "read", "input_schema": {}}])
    prepared = run_a(body).body
    for key in ("thinking", "top_p", "top_k", "tool_choice"):
        assert prepared[key] == body[key]


def test_core_deepseek_body_survives():
    body = {
        "model": "deepseek-flash", "stream": True, "temperature": 0.3,
        "stream_options": {"include_usage": True}, "response_format": {"type": "json_object"},
        "reasoning_effort": "high", "thinking": {"type": "enabled"},
        "messages": [
            {"role": "system", "content": "sys"}, {"role": "user", "content": "go"},
            {"role": "assistant", "content": None, "reasoning_content": "why",
             "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "done"}],
        "tools": [{"type": "function",
                   "function": {"name": "f", "description": "d", "parameters": {"type": "object"}}}],
        "tool_choice": "auto", "stop": ["x"],
    }
    prepared = run_o(copy.deepcopy(body))
    assert prepared.body == {**body, "max_tokens": CAT.model("deepseek-flash").max_output}
    assert prepared.stream


def test_input_not_mutated():
    body = anthropic(system=[{"type": "text", "text": "s", "cache_control": {"type": "ephemeral", "ttl": "1h"}}])
    before = copy.deepcopy(body)
    run_a(body)
    assert body == before


# ── usage ──


def sse(reader: UsageReader, *events) -> UsageReader:
    for event in events:
        reader.feed_event(event if isinstance(event, bytes) else json.dumps(event).encode())
    return reader


START = {"type": "message_start", "message": {"usage": {
    "input_tokens": 10, "cache_read_input_tokens": 200, "cache_creation_input_tokens": 30, "output_tokens": 1}}}


def test_anthropic_stream_usage():
    reader = sse(UsageReader("anthropic"), START,
                 {"type": "content_block_delta", "delta": {}},
                 {"type": "message_delta", "usage": {"output_tokens": 15}})
    assert reader.usage is None  # not final before message_stop
    sse(reader, {"type": "message_delta", "usage": {"output_tokens": 42}}, {"type": "message_stop"})
    usage = reader.usage
    assert (usage.input_tokens, usage.cache_read_tokens, usage.cache_write_tokens, usage.output_tokens) == (
        10, 200, 30, 42)


def test_anthropic_delta_may_restate_input():
    reader = sse(UsageReader("anthropic"), START,
                 {"type": "message_delta", "usage": {"input_tokens": 12, "output_tokens": 5}},
                 {"type": "message_stop"})
    assert reader.usage.input_tokens == 12 and reader.usage.output_tokens == 5


def test_anthropic_interrupted_stream_has_no_usage():
    assert sse(UsageReader("anthropic"), START).usage is None
    assert UsageReader("anthropic").usage is None


def test_anthropic_body_usage():
    reader = UsageReader("anthropic")
    reader.feed_body(json.dumps({"type": "message", "usage": {"input_tokens": 3, "output_tokens": 4}}).encode())
    assert (reader.usage.input_tokens, reader.usage.output_tokens, reader.usage.cache_read_tokens) == (3, 4, 0)
    empty = UsageReader("anthropic")
    empty.feed_body(b'{"error": {}}')
    assert empty.usage is None


def test_openai_stream_final_chunk_with_empty_choices():
    reader = sse(UsageReader("openai"),
                 {"choices": [{"delta": {"content": "a"}}], "usage": None},
                 {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                                           "prompt_tokens_details": {"cached_tokens": 60}}},
                 b"[DONE]")
    usage = reader.usage
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (40, 60, 20)


def test_deepseek_cache_fields():
    reader = sse(UsageReader("openai"), {"choices": [], "usage": {
        "prompt_tokens": 100, "completion_tokens": 7, "prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 20}})
    assert (reader.usage.input_tokens, reader.usage.cache_read_tokens) == (20, 80)


def test_openai_without_cache_info_and_body():
    reader = UsageReader("openai")
    reader.feed_body(json.dumps({"usage": {"prompt_tokens": 9, "completion_tokens": 2}}).encode())
    assert (reader.usage.input_tokens, reader.usage.cache_read_tokens, reader.usage.output_tokens) == (9, 0, 2)


def test_openai_interrupted_stream():
    reader = sse(UsageReader("openai"), {"choices": [{"delta": {"content": "a"}}]}, b"[DONE]")
    assert reader.usage is None


@pytest.mark.parametrize("wire", ["anthropic", "openai"])
def test_malformed_events_do_not_raise(wire):
    reader = UsageReader(wire)
    for junk in (b"", b"{not json", b"\xff\xfe", b"[1,2]", b"null", b'"s"', b'{"usage": 5}',
                 b'{"type":"message_start","message":5}', b'{"usage":{"prompt_tokens":"x","completion_tokens":-1}}',
                 b'{"type":"message_delta","usage":{"output_tokens":true}}'):
        reader.feed_event(junk)
        reader.feed_body(junk)
    assert reader.usage is None or reader.usage.output_tokens == 0


# ── fix round: estimate cannot be shrunk, TTL everywhere, one token limit, known_usage ──

BIG = "word " * 180_000


def est(body: dict) -> int:
    return run_a(body).input_estimate


def user(*blocks) -> dict:
    return anthropic(max_tokens=1, messages=[{"role": "user", "content": list(blocks)}])


@pytest.mark.parametrize("blocks", [
    [{"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": BIG}}],
    [{"type": "text", "text": "hi", "citations": [{"type": "image", "cited_text": BIG}]}],
    [{"type": "tool_use", "id": "t", "name": "f", "input": {"type": "document", "x": BIG}}],
    [{"type": "tool_use", "id": "t", "name": "f",
      "input": {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": BIG}}}],
    [{"type": "text", "text": "x", "source": {"type": "base64", "data": BIG}}],
])
def test_estimate_is_not_shrunk_by_media_lookalikes(blocks):
    assert est(user(*blocks)) >= len(BIG) / 2.5


def test_openai_lookalike_is_not_shrunk():
    body = openai(messages=[{"role": "user", "content": "go"},
                            {"role": "assistant", "content": None, "tool_calls": [
                                {"id": "c", "type": "function", "function": {"name": "f", "arguments": BIG},
                                 "extra": {"type": "image_url", "x": BIG[:100_000]}}]}])
    assert run_o(body).input_estimate >= 100_000 / 2.5


def test_real_base64_media_is_fixed_cost_everywhere():
    png = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 3_000_000}}
    pdf = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "A" * 3_000_000}}
    nested = {"type": "tool_result", "tool_use_id": "1", "content": [png]}
    in_doc = {"type": "document", "source": {"type": "content", "content": [png]}}
    for blocks in ([png], [pdf], [nested], [in_doc]):
        assert est(user(*blocks)) < 2600


def test_context_cap_not_shrunk_by_lookalike():
    cap = CAT.model("claude-haiku-5-5").context_cap
    fake = {"type": "tool_use", "id": "t", "name": "f", "input": {"type": "document", "x": "a" * int(cap * 5)}}
    refused(lambda: run_a(user(fake) | {"model": "claude-haiku-5-5"}), 400, "context_too_long")


def test_cache_ttl_reset_inside_document_source_content():
    hour = {"type": "ephemeral", "ttl": "1h"}
    body = run_a(user({"type": "document", "source": {"type": "content", "content": [
        {"type": "text", "text": "long", "cache_control": hour}]}},
        {"type": "text", "text": "q", "cache_control": hour})).body
    assert "1h" not in json.dumps(body)


def test_max_completion_tokens_alone_becomes_max_tokens():
    body = run_o(openai(max_completion_tokens=5)).body
    assert body["max_tokens"] == 5 and "max_completion_tokens" not in body


def test_both_limits_never_sent_together():
    prepared = run_o(openai(max_tokens=1, max_completion_tokens=128000))
    assert prepared.body["max_tokens"] == 1 and "max_completion_tokens" not in prepared.body
    assert prepared.max_tokens == 1


def test_realistic_core_request_estimate_is_sane():
    system = [{"type": "text", "text": "You are Kvist. " * 400, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    messages = [{"role": "user", "content": "read the file"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "read",
                                                   "input": {"path": "a.py"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "x = 1\n" * 2000}]}]
    body = anthropic(system=system, messages=messages, tools=[{"name": "read", "input_schema": {"type": "object"}}])
    raw = len(json.dumps(body).encode()) / 4
    assert raw <= run_a(body).input_estimate <= 2 * raw
    assert run_a(body).body["messages"] == messages


def test_known_usage_final_wins():
    reader = sse(UsageReader("anthropic"), START, {"type": "message_delta", "usage": {"output_tokens": 50}},
                 {"type": "message_stop"})
    assert reader.known_usage(999, 10**6) == reader.usage


def test_known_usage_anthropic_cut_keeps_message_start_input():
    reader = sse(UsageReader("anthropic"), START)
    usage = reader.known_usage(999, 1000)
    assert (usage.input_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (10, 200, 30)
    assert usage.output_tokens == 400  # ceil(1000 / 2.5)


def test_known_usage_prefers_larger_reported_output():
    reader = sse(UsageReader("anthropic"), START, {"type": "message_delta", "usage": {"output_tokens": 900}})
    assert reader.known_usage(999, 100).output_tokens == 900


def test_known_usage_without_events_uses_estimate_as_uncached_input():
    for wire in ("anthropic", "openai"):
        usage = UsageReader(wire).known_usage(1234, 5)
        assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (1234, 0, 2)


def test_known_usage_openai_cut_stream():
    reader = sse(UsageReader("openai"), {"choices": [{"delta": {"content": "x"}}]})
    assert reader.known_usage(77, 0).input_tokens == 77
