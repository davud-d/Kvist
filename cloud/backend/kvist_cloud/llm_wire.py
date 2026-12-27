# -*- coding: utf-8 -*-
"""What goes to a vendor and what comes back: request whitelisting and usage reading, per wire format.

The person controls the VM and can send any bytes to the gateway, so a request is never forwarded as it came:
`prepare` builds a new body from the fields below and nothing else.

Anthropic wire (the core's `_AnthropicCompletionsNamespace` in kernel/llm/llm_clients.py builds these):
  model          forced to the catalog's upstream id
  messages       the history; blocks keep their shape, `cache_control` is rewritten to the 5-minute default
  system         string or text blocks (the core sends two cached blocks)
  max_tokens     capped at the model's max_output
  stream         bool
  stop_sequences the core maps `stop` to it
  temperature, top_p, top_k   harmless sampling
  tools          client tools only (name/description/input_schema/cache_control); server tools are refused
  tool_choice    auto/any/tool/none, the core sends it
  thinking       enabled(+budget_tokens)/adaptive/disabled, the core sends it
  output_config  only `effort`, the core sends it for adaptive thinking
  metadata       rebuilt as {"user_id": end_user}, never taken from the client
OpenAI-compatible wire (DeepSeek now; the core's `_create_json_completion` + `reasoning_request_kwargs`):
  model, messages, max_tokens / max_completion_tokens, stream, temperature, top_p, stop, seed, penalties
  tools (function only), tool_choice, parallel_tool_calls
  response_format   json_object is what the core uses
  reasoning_effort  the core sends it for DeepSeek
  reasoning         {"effort"} only, for the models Kvist calls as OpenRouter's
  thinking          DeepSeek's toggle {"type": enabled|disabled}, sent by the core through extra_body (flattened)
  stream_options    forced to {"include_usage": True} when streaming
  user              only for vendor "openai": DeepSeek's docs list no such field, so it is not sent there
Everything else (fast mode, speed, inference_geo, service_tier, container, mcp_servers, store, n > 1,
web_search_options, audio, prediction, logprobs, ...) is dropped or refused.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

from .llm_catalog import Catalog, ModelSpec, Usage

ANTHROPIC = "anthropic"
OPENAI = "openai"

# Upper bound for the reservation: a token is at least 2.5 UTF-8 bytes. Lower bound for the context check: at most
# 4.5 characters per token, so a request just under the cap is never refused for our own estimate.
_BYTES_PER_TOKEN_MIN = 2.5
_CHARS_PER_TOKEN_MAX = 4.5
_IMAGE_TOKENS = 2000
_MAX_REPORTED_USD = 10_000

_ANTHROPIC_BLOCKS = frozenset({
    "text", "image", "document", "tool_use", "tool_result", "thinking", "redacted_thinking",
})
_MEDIA_BLOCKS = frozenset({"image", "document"})
_NESTED_BLOCK_HOLDERS = frozenset({"tool_result", "document"})
_CLIENT_TOOL_KEYS = ("name", "description", "input_schema", "cache_control", "strict")
_OPENAI_MESSAGE_KEYS = ("role", "content", "name", "tool_calls", "tool_call_id", "reasoning_content")
_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_OPENAI_PLAIN_FIELDS = (
    "temperature", "top_p", "seed", "presence_penalty", "frequency_penalty", "parallel_tool_calls",
)


class WireError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class Prepared:
    body: dict
    model_id: str
    stream: bool
    max_tokens: int
    input_estimate: int
    prefix_hash: str


def _bad(message: str) -> WireError:
    return WireError(400, "invalid_request", message)


def _number(body: dict, key: str) -> float | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad(f"`{key}` must be a number")
    return value


def _positive_int(body: dict, key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _bad(f"`{key}` must be a positive integer")
    return value


def _string_list(value: Any, key: str) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise _bad(f"`{key}` must be a string or a list of strings")


def _model_spec(body: dict, wire: str, allowed: frozenset[str], cat: Catalog) -> ModelSpec:
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise _bad("`model` is required")
    spec = cat.model(model) if model in allowed else None
    vendor = cat.vendors.get(spec.vendor) if spec else None
    if spec is None or vendor is None or vendor.wire != wire:
        raise WireError(403, "model_not_allowed", "This model is not available to this account")
    return spec


def _stream_flag(body: dict) -> bool:
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise _bad("`stream` must be a boolean")
    return stream


def _capped_tokens(given: int | None, spec: ModelSpec) -> int:
    return spec.max_output if given is None else min(given, spec.max_output)


def _messages(body: dict) -> list:
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise _bad("`messages` must be a non-empty list")
    if not all(isinstance(item, dict) for item in messages):
        raise _bad("each message must be an object")
    return messages


# ── Anthropic ──────────────────────────────────────────────────────────────────────────────────────────────────


def _default_cache(block: dict) -> None:
    # A 1-hour write costs twice a 5-minute one; dropping `ttl` is the default 5 minutes.
    if "cache_control" in block:
        block["cache_control"] = {"type": "ephemeral"}


def _clean_blocks(blocks: list) -> list:
    """Copy content blocks, refusing types that are not plain content and resetting cache_control."""
    cleaned = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") not in _ANTHROPIC_BLOCKS:
            raise _bad("unsupported content block")
        copy = dict(block)
        _default_cache(copy)
        if isinstance(copy.get("content"), list):
            copy["content"] = _clean_blocks(copy["content"])
        source = copy.get("source")
        if isinstance(source, dict) and isinstance(source.get("content"), list):
            copy["source"] = {**source, "content": _clean_blocks(source["content"])}
        cleaned.append(copy)
    return cleaned


def _anthropic_messages(body: dict) -> list[dict]:
    result = []
    for message in _messages(body):
        entry = {"role": message.get("role"), "content": message.get("content")}
        if isinstance(entry["content"], list):
            entry["content"] = _clean_blocks(entry["content"])
        elif not isinstance(entry["content"], str):
            raise _bad("message content must be a string or a list of blocks")
        result.append(entry)
    return result


def _anthropic_system(body: dict) -> str | list | None:
    system = body.get("system")
    if system is None or isinstance(system, str):
        return system
    if isinstance(system, list):
        blocks = _clean_blocks(system)
        if all(block["type"] == "text" for block in blocks):
            return blocks
    raise _bad("`system` must be a string or a list of text blocks")


def _anthropic_tools(body: dict) -> list[dict] | None:
    tools = body.get("tools")
    if tools is None:
        return None
    if not isinstance(tools, list):
        raise _bad("`tools` must be a list")
    cleaned = []
    for tool in tools:
        if not isinstance(tool, dict):
            raise _bad("each tool must be an object")
        if tool.get("type", "custom") != "custom":
            raise WireError(400, "tool_not_allowed", "Only your own tools can be used here")
        entry = {key: tool[key] for key in _CLIENT_TOOL_KEYS if key in tool}
        _default_cache(entry)
        cleaned.append(entry)
    return cleaned


def _anthropic_tool_choice(body: dict) -> dict | None:
    choice = body.get("tool_choice")
    if choice is None:
        return None
    if not isinstance(choice, dict) or choice.get("type") not in ("auto", "any", "tool", "none"):
        raise _bad("invalid `tool_choice`")
    return {key: choice[key] for key in ("type", "name", "disable_parallel_tool_use") if key in choice}


def _anthropic_thinking(body: dict) -> dict | None:
    thinking = body.get("thinking")
    if thinking is None:
        return None
    if not isinstance(thinking, dict) or thinking.get("type") not in ("enabled", "adaptive", "disabled"):
        raise _bad("invalid `thinking`")
    cleaned = {"type": thinking["type"]}
    budget = thinking.get("budget_tokens")
    if budget is not None:
        if isinstance(budget, bool) or not isinstance(budget, int):
            raise _bad("`thinking.budget_tokens` must be an integer")
        cleaned["budget_tokens"] = budget
    return cleaned


def _anthropic_output_config(body: dict) -> dict | None:
    config = body.get("output_config")
    if not isinstance(config, dict) or not isinstance(config.get("effort"), str):
        return None
    return {"effort": config["effort"]}


def _anthropic_body(body: dict, spec: ModelSpec, end_user: str) -> dict:
    stream = _stream_flag(body)
    messages = _anthropic_messages(body)
    rebuilt: dict[str, Any] = {
        "model": spec.upstream,
        "messages": messages,
        "max_tokens": _capped_tokens(_positive_int(body, "max_tokens"), spec),
        "stream": stream,
        "metadata": {"user_id": end_user},
    }
    system = _anthropic_system(body)
    if system:
        rebuilt["system"] = system
    for key in ("temperature", "top_p", "top_k"):
        value = _number(body, key)
        if value is not None:
            rebuilt[key] = value
    if body.get("stop_sequences") is not None:
        rebuilt["stop_sequences"] = _string_list(body["stop_sequences"], "stop_sequences")
    optional = {
        "tools": _anthropic_tools(body),
        "tool_choice": _anthropic_tool_choice(body),
        "thinking": _anthropic_thinking(body),
        "output_config": _anthropic_output_config(body),
    }
    rebuilt.update({key: value for key, value in optional.items() if value})
    return rebuilt


# ── OpenAI-compatible ──────────────────────────────────────────────────────────────────────────────────────────


def _openai_part(part: Any) -> dict:
    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
        return {"type": "text", "text": part["text"]}
    if isinstance(part, dict) and part.get("type") == "image_url" and isinstance(part.get("image_url"), dict):
        return {"type": "image_url", "image_url": part["image_url"]}
    raise _bad("unsupported content part")


def _openai_messages(body: dict) -> list[dict]:
    result = []
    for message in _messages(body):
        entry = {key: message[key] for key in _OPENAI_MESSAGE_KEYS if key in message}
        if isinstance(entry.get("content"), list):
            entry["content"] = [_openai_part(part) for part in entry["content"]]
        result.append(entry)
    return result


def _openai_tools(body: dict) -> list[dict] | None:
    tools = body.get("tools")
    if tools is None:
        return None
    if not isinstance(tools, list):
        raise _bad("`tools` must be a list")
    cleaned = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") != "function" or not isinstance(tool.get("function"), dict):
            raise WireError(400, "tool_not_allowed", "Only your own function tools can be used here")
        cleaned.append({"type": "function", "function": tool["function"]})
    return cleaned


def _openai_tool_choice(body: dict) -> str | dict | None:
    choice = body.get("tool_choice")
    if choice is None or choice in ("auto", "none", "required"):
        return choice
    function = choice.get("function") if isinstance(choice, dict) else None
    if isinstance(function, dict) and isinstance(function.get("name"), str):
        return {"type": "function", "function": {"name": function["name"]}}
    raise _bad("invalid `tool_choice`")


def _openai_response_format(body: dict) -> dict | None:
    value = body.get("response_format")
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("type") not in ("text", "json_object", "json_schema"):
        raise _bad("invalid `response_format`")
    return value


def _openai_thinking(body: dict) -> dict | None:
    value = body.get("thinking")
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("type") not in ("enabled", "disabled"):
        raise _bad("invalid `thinking`")
    return {"type": value["type"]}


def _openai_reasoning(body: dict) -> dict | None:
    """OpenRouter's own switch, sent by the core for its models: how hard to think and nothing else."""
    value = body.get("reasoning")
    effort = value.get("effort") if isinstance(value, dict) else None
    return {"effort": effort} if effort in _REASONING_EFFORTS else None


def _openai_token_limits(body: dict, spec: ModelSpec) -> dict[str, int]:
    # DeepSeek reads only `max_tokens`, so either spelling is sent as that, once; the smaller one wins.
    given = [value for key in ("max_tokens", "max_completion_tokens") if (value := _positive_int(body, key))]
    return {"max_tokens": min([*given, spec.max_output])}


def _openai_body(body: dict, spec: ModelSpec, vendor_id: str, end_user: str) -> dict:
    if body.get("n") not in (None, 1):
        raise _bad("`n` must be 1")
    stream = _stream_flag(body)
    rebuilt: dict[str, Any] = {"model": spec.upstream, "messages": _openai_messages(body), "stream": stream}
    rebuilt.update(_openai_token_limits(body, spec))
    for key in _OPENAI_PLAIN_FIELDS:
        value = body.get(key)
        if value is None:
            continue
        if not isinstance(value, (bool, int, float)):
            raise _bad(f"`{key}` has the wrong type")
        rebuilt[key] = value
    if body.get("stop") is not None:
        rebuilt["stop"] = _string_list(body["stop"], "stop")
    if isinstance(body.get("reasoning_effort"), str):
        rebuilt["reasoning_effort"] = body["reasoning_effort"]
    optional = {
        "tools": _openai_tools(body),
        "tool_choice": _openai_tool_choice(body),
        "response_format": _openai_response_format(body),
        "thinking": _openai_thinking(body),
    }
    rebuilt.update({key: value for key, value in optional.items() if value})
    if spec.core == "openrouter" and (reasoning := _openai_reasoning(body)):
        rebuilt["reasoning"] = reasoning
    if stream:
        rebuilt["stream_options"] = {"include_usage": True}
    if vendor_id == "openai":
        rebuilt["user"] = end_user
    return rebuilt


# ── Size and identity of the request ───────────────────────────────────────────────────────────────────────────


def _stub_block(block: Any) -> tuple[Any, int]:
    """One content block with a real base64 payload (or data: URL) replaced by nothing, and how many were."""
    if not isinstance(block, dict):
        return block, 0
    kind = block.get("type")
    source = block.get("source")
    if kind in _MEDIA_BLOCKS and isinstance(source, dict) and source.get("type") == "base64" \
            and isinstance(source.get("data"), str):
        return {**block, "source": {**source, "data": ""}}, 1
    image = block.get("image_url")
    if kind == "image_url" and isinstance(image, dict) and str(image.get("url", "")).startswith("data:"):
        return {**block, "image_url": {**image, "url": ""}}, 1
    holder = source if kind == "document" and isinstance(source, dict) else block
    nested = holder.get("content") if kind in _NESTED_BLOCK_HOLDERS else None
    if not isinstance(nested, list):
        return block, 0
    stubbed = [_stub_block(item) for item in nested]
    rebuilt = {**holder, "content": [item for item, _ in stubbed]}
    return ({**block, "source": rebuilt} if holder is source else rebuilt), sum(count for _, count in stubbed)


def _without_media(body: dict) -> tuple[dict, int]:
    """The request with base64 media payloads removed, and how many there were.

    Only blocks at their real positions in `messages` count: a dict that merely says "image" inside a tool_use
    input, a citation or a text source is ordinary text and stays in the byte count.
    """
    total = 0
    messages = []
    for message in body["messages"]:
        content = message.get("content")
        if isinstance(content, list):
            stubbed = [_stub_block(block) for block in content]
            total += sum(count for _, count in stubbed)
            message = {**message, "content": [block for block, _ in stubbed]}
        messages.append(message)
    return {**body, "messages": messages}, total


def _size(body: dict) -> tuple[int, int]:
    """(upper token estimate for the reservation, lower token estimate for the context check)."""
    text, images = _without_media(body)
    dumped = json.dumps(text, ensure_ascii=False)
    upper = int(len(dumped.encode("utf-8")) / _BYTES_PER_TOKEN_MIN) + 1 + images * _IMAGE_TOKENS
    lower = int(len(dumped) / _CHARS_PER_TOKEN_MAX) + images * _IMAGE_TOKENS
    return upper, lower


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(part["text"] for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))


def _prefix_hash(wire: str, body: dict) -> str:
    """Stable across the turns of one conversation: its system, its tool names and its first user text."""
    messages = body["messages"]
    if wire == ANTHROPIC:
        system = _text_of(body.get("system"))
        tools = [tool["name"] for tool in body.get("tools", []) if isinstance(tool.get("name"), str)]
    else:
        system = "\n".join(_text_of(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
        tools = [t["function"]["name"] for t in body.get("tools", []) if isinstance(t["function"].get("name"), str)]
    first_user = next((_text_of(m.get("content")) for m in messages if m.get("role") == "user"), "")
    material = "\x00".join([system, ",".join(tools), first_user])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def prepare(wire: str, body: dict, allowed: frozenset[str], cat: Catalog, end_user: str) -> Prepared:
    """Rebuild the request from a whitelist and bound it."""
    if not isinstance(body, dict):
        raise _bad("The request body must be a JSON object")
    if wire not in (ANTHROPIC, OPENAI):
        raise _bad("unknown wire")
    spec = _model_spec(body, wire, allowed, cat)
    if wire == ANTHROPIC:
        rebuilt = _anthropic_body(body, spec, end_user)
    else:
        rebuilt = _openai_body(body, spec, spec.vendor, end_user)
    max_tokens = rebuilt["max_tokens"]
    upper, lower = _size(rebuilt)
    if lower > spec.context_cap:
        raise WireError(400, "context_too_long", "The conversation is longer than this model accepts")
    return Prepared(body=rebuilt, model_id=spec.id, stream=rebuilt["stream"], max_tokens=max_tokens,
                    input_estimate=upper, prefix_hash=_prefix_hash(wire, rebuilt))


# ── Usage ──────────────────────────────────────────────────────────────────────────────────────────────────────


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _reported(usage: dict) -> int:
    """The call's cost as OpenRouter names it (`cost`, USD), in micro-USD; 0 when there is none or it is no number."""
    cost = usage.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, int | float) or not 0 < cost < _MAX_REPORTED_USD:
        return 0  # a NaN fails the comparison too
    return math.ceil(cost * 1_000_000)


class UsageReader:
    """Collects the final usage of one call from its SSE events or its JSON answer."""

    def __init__(self, wire: str) -> None:
        self.wire = wire
        self._fields: dict[str, int] = {}
        self._done = False
        self._input_seen = False

    def feed_event(self, data: bytes) -> None:
        """One SSE `data:` payload."""
        event = self._load(data)
        if event is None:
            return
        if self.wire == ANTHROPIC:
            self._anthropic_event(event)
        else:
            self._openai_usage(event.get("usage"))

    def feed_body(self, body: bytes) -> None:
        """A non-streaming JSON answer."""
        answer = self._load(body)
        if answer is None:
            return
        if self.wire == ANTHROPIC:
            self._anthropic_usage(answer.get("usage"))
            self._done = bool(self._fields)
        else:
            self._openai_usage(answer.get("usage"))

    @property
    def usage(self) -> Usage | None:
        """None until the vendor reported its final usage."""
        if not self._done:
            return None
        fields = self._fields
        return Usage(input_tokens=fields.get("input", 0), cache_read_tokens=fields.get("read", 0),
                     cache_write_tokens=fields.get("write", 0), output_tokens=fields.get("output", 0),
                     reported_micros=fields.get("reported", 0))

    def known_usage(self, input_estimate: int, streamed_bytes: int) -> Usage:
        """The vendor's final usage if it came; else what is known: input from message_start or the estimate,
        output as the larger of the bytes streamed (at 2.5 bytes a token) and what the vendor last reported."""
        final = self.usage
        if final is not None:
            return final
        fields = self._fields
        output = max(math.ceil(max(streamed_bytes, 0) / _BYTES_PER_TOKEN_MIN), fields.get("output", 0))
        if self._input_seen:
            return Usage(input_tokens=fields.get("input", 0), cache_read_tokens=fields.get("read", 0),
                         cache_write_tokens=fields.get("write", 0), output_tokens=output)
        return Usage(input_tokens=max(input_estimate, 0), output_tokens=output)

    @staticmethod
    def _load(data: bytes) -> dict | None:
        try:
            value = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    def _anthropic_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "message_start":
            message = event.get("message")
            self._anthropic_usage(message.get("usage") if isinstance(message, dict) else None)
        elif kind == "message_delta":
            # Cumulative: each event restates the totals so far, so values are assigned, never added.
            self._anthropic_usage(event.get("usage"))
        elif kind == "message_stop":
            self._done = True

    def _anthropic_usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        names = {"input_tokens": "input", "cache_read_input_tokens": "read",
                 "cache_creation_input_tokens": "write", "output_tokens": "output"}
        for name, key in names.items():
            count = _count(usage.get(name))
            if count is not None:
                self._fields[key] = count
                self._input_seen = self._input_seen or key == "input"
        self._fields["reported"] = max(self._fields.get("reported", 0), _reported(usage))

    def _openai_usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        prompt = _count(usage.get("prompt_tokens"))
        output = _count(usage.get("completion_tokens"))
        if prompt is None or output is None:
            return
        details = usage.get("prompt_tokens_details")
        cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
        if cached is None:
            cached = _count(usage.get("prompt_cache_hit_tokens"))
        cached = min(cached or 0, prompt)
        self._fields = {"input": prompt - cached, "read": cached, "output": output, "reported": _reported(usage)}
        self._done = True
