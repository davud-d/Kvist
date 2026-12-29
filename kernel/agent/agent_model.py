# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from kernel.lazy import lazy_import

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionMessageParam

openai = lazy_import("openai")

from kernel.agent.agent_context import (
    SECTION_PRIORITIES,
    split_prompt_into_sections,
)
from kernel.context.context_meter import begin_call, context_usage, end_call, mute_generation, note_generated
from kernel.agent.call_stream import CallStream, decode_json_prefix
from kernel.agent.narrator import narrating
from kernel.context.context_budget import (
    derived_prompt_budget,
    env_prompt_budget,
    learned_budget_for,
    note_input_overflow,
)
from kernel.agent.system_prompt import (
    build_role_system_prompt,
)
from kernel.llm.provider_headers import SESSION_PLACEHOLDER, demanded_session_header, set_header
from kernel.llm.llm_clients import (
    request_session_headers,
    side_session_id,
    takes_request_headers,
    AnthropicCompatibleClient,
    ModelRefused,
    fallback_candidates_for_model,
    FREEFLOW_PROVIDER,
    is_custom_provider,
    extract_custom_provider_name,
    provider_supports_json_mode,
    OPENAI_PROVIDER,
    ANTHROPIC_PROVIDER,
    ANYMODEL_PROVIDER,
    DEEPSEEK_PROVIDER,
    CHATGPT_PROVIDER,
    CLAUDE_AGENT_PROVIDER,
    OPENROUTER_PROVIDER,
    RELAY_PROVIDER,
    MANUAL_MODEL_PROVIDERS,
)
from kernel.llm.safety_stop import as_safety_stop, raise_if_filtered, raise_if_safety_stop
from kernel.plan import end_session
from kernel.agent import aside, image_generation, trajectory, unsend
from kernel.plan import plan_mode
from kernel.agent.agent_state import RunCancelled
from kernel.agent.cancellable_call import IDLE, call_cancellable, iterate_cancellable
from kernel.agent.metered import OWN_USAGE_KINDS, USAGE_KIND_KEY, MeteredStream, report_usage
from kernel.agent.stream_pace import Paced, soonest
from kernel.protocol.frontend_protocol import UsageSource
from kernel.protocol.parser import parse_model_response, speakable_prefix
from kernel.agent.feminine import feminine, feminine_so_far
from kernel.agent.native_tools import (
    ADDED_TOOLS,
    NativeToolsRejected,
    late_tool_wire,
    NativeTurn,
    ToolCall,
    ToolCallRequest,
    assistant_message,
    compact_history,
    drop_thinking_blocks,
    text_protocol_messages,
    tool_message,
    decode_arguments,
    native_role_prompt,
    request_messages,
)
from kernel.llm.model_names import model_name
from kernel.llm.pricing import api_equivalent_cost, call_cost, plan_of
from kernel.providers.chatgpt_client import UsageLimitReached
from kernel.llm.reasoning_effort import (
    PERSISTENT,
    THINKING_STYLE_KEY,
    is_reasoning_error,
    is_thinking_history_error,
    merge_reasoning_kwargs,
    normalize_effort,
    other_thinking_style,
    strip_reasoning_kwargs,
    uses_anthropic_protocol,
)
from kernel.context.system_context import workspace_instructions_context
from kernel.config.user_config import get_user_config_path
from kernel.llm import native_tools_cache, responses_wire, streaming_check
from kernel.llm.responses_wire import CHAT, RESPONSES, WIRE_KEY
from kernel.session.agent_logging import session_root
from kernel.sandbox.redaction import redact_text, redact_value
from kernel.session.durable_json import JsonStorageError, append_private_bytes
from kernel.protocol.render_throttle import ThrottledRenderer

try:
    import tiktoken
except ImportError:
    tiktoken = None  # type: ignore[assignment]

_TOKEN_ENCODING_UNINITIALIZED = object()
# A text this short is cheaper to count again than to look up.
_MEMO_MIN_CHARS = 256
# Characters of text the counts are remembered for; the oldest go first.
_MEMO_MAX_CHARS = 8_000_000


class _TokenMemo:
    """Token counts by text: a native step counts the whole conversation again, and most of it is unchanged."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._chars = 0
        self._lock = threading.Lock()

    def get(self, text: str) -> int | None:
        return self._counts.get(text)

    def put(self, text: str, tokens: int) -> None:
        with self._lock:
            if text in self._counts:
                return
            self._counts[text] = tokens
            self._chars += len(text)
            while self._chars > _MEMO_MAX_CHARS and self._counts:
                oldest = next(iter(self._counts))
                self._chars -= len(oldest)
                del self._counts[oldest]
# Direct official-API providers (OpenAI, ChatGPT, Anthropic, DeepSeek),
# AnyModel and Codex Relay are never paced by default. Other relay and
# aggregator providers (OpenRouter, FreeFlow, OmniRoute, custom endpoints) are
# paced by the table below only after one of them has answered "too many requests".
_FAST_DIRECT_PROVIDERS: frozenset[str] = frozenset(
    {OPENAI_PROVIDER, CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER, ANTHROPIC_PROVIDER, DEEPSEEK_PROVIDER,
     ANYMODEL_PROVIDER, RELAY_PROVIDER}
)

# Per-provider API request interval overrides (seconds) on top of the config
# default (AgentConfig.api_request_interval, 5.0 s). _FAST_DIRECT_PROVIDERS
# are always zeroed (no spacing) unless the user picked an interval in
# /settings-api. Override everything with the AGENT_API_INTERVAL env var.
_API_PROVIDER_INTERVALS: dict[str, float] = {
    OPENROUTER_PROVIDER: 2.5,
}


def _get_api_interval(self) -> float:
    """Return the API request interval for the current provider."""
    from os import environ as _environ

    env_override = _environ.get("AGENT_API_INTERVAL")
    if env_override is not None:
        try:
            return float(env_override)
        except ValueError:
            pass
    # An explicit interval of 0 (config or env var) disables all artificial
    # spacing; the fast-direct zeroing below never overrides that "off".
    if self.config.api_request_interval <= 0:
        return 0.0
    # An interval the user chose in /settings-api is an instruction, not a
    # default: it applies to every provider, including the direct ones this
    # table would otherwise zero.
    if getattr(self.config, "api_interval_user_set", False):
        return self.config.api_request_interval
    provider = getattr(self.config, "provider", "")
    if provider in _FAST_DIRECT_PROVIDERS:
        return 0.0
    # A provider that never complained is not paced: a model that answers in a
    # second would otherwise wait four more between every two steps for a limit
    # nobody has met. The first 429 turns the default pacing on for the process.
    if not getattr(self, "_rate_limited", False):
        return 0.0
    return _API_PROVIDER_INTERVALS.get(provider, self.config.api_request_interval)


_RATE_LIMIT_MARKERS = ("rate limit", "too many requests", "429")


def _note_rate_limit(self, error: Exception) -> None:
    """Remember that the provider said "too often", so the default pacing applies from now on."""
    if isinstance(error, openai.RateLimitError) or any(m in str(error).casefold() for m in _RATE_LIMIT_MARKERS):
        self._rate_limited = True


def _throttle_request_rate(self) -> None:
    """Keep consecutive API request *starts* at least one interval apart.

    Rate-limit protection only needs a minimum gap between when requests start.
    The model call itself already spends several seconds streaming its response,
    so measuring the gap from the previous request start collapses the wait to
    whatever the call did not already cover — usually nothing. The old code
    instead slept the full interval *after* every call, stacking a fixed
    2.5–5 s pause on top of each step; that dead time is the tedious wait
    between steps. Fast calls (or the first call) still get spaced apart.
    """
    interval = _get_api_interval(self)
    now = time.monotonic()
    last_start = getattr(self, "_last_request_start_ts", None)
    if interval > 0 and last_start is not None:
        remaining = interval - (now - last_start)
        if remaining > 0:
            time.sleep(remaining)
            now = time.monotonic()
    self._last_request_start_ts = now


def _format_llm_error(error: Exception, provider: str | None = None) -> str:
    """Format LLM API errors into user-friendly messages."""
    raw_error_msg = str(error)
    error_msg = redact_text(raw_error_msg)
    error_lower = raw_error_msg.casefold()

    # Helper: build a custom provider label from the provider string
    def _custom_label(p: str) -> str:
        if is_custom_provider(p):
            name = extract_custom_provider_name(p)
            return f"Custom provider '{name}'"
        return None

    # Connection errors
    if isinstance(error, openai.APIConnectionError):
        if provider == "omniroute":
            return (
                "OmniRoute endpoint is unavailable. Check that OmniRoute is running "
                "and base URL is http://localhost:20128/v1."
            )
        if provider == "openrouter":
            return (
                "Cannot reach OpenRouter API. Check your network and "
                "https://openrouter.ai/status."
            )
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: cannot reach the endpoint. Check base URL and network."
        return f"Connection error: {error_msg}"

    # Timeout errors
    if isinstance(error, openai.APITimeoutError):
        if provider == "omniroute":
            return "OmniRoute request timed out. Check if OmniRoute is responsive."
        if provider == "openrouter":
            return "OpenRouter request timed out. Check if the service is responsive."
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: request timed out. Check if the endpoint is responsive."
        return f"Request timed out: {error_msg}"

    # Authentication errors (401)
    if isinstance(error, openai.AuthenticationError):
        if provider == "omniroute":
            return "OmniRoute authentication failed. Check API key from Dashboard -> Endpoints."
        if provider == "openrouter":
            return "OpenRouter authentication failed. Check your API key at https://openrouter.ai/keys."
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: authentication failed. Check your API key."
        return f"Authentication failed: {error_msg}"

    # Permission errors (403)
    if isinstance(error, openai.PermissionDeniedError):
        if provider == "omniroute":
            return "OmniRoute permission denied. Check API key permissions."
        if provider == "openrouter":
            return "OpenRouter permission denied. Check API key permissions at https://openrouter.ai/keys."
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: permission denied. Check API key permissions."
        return f"Permission denied: {error_msg}"

    # Not found errors (404)
    if isinstance(error, openai.NotFoundError):
        if provider == "omniroute":
            return (
                "OmniRoute model or endpoint was not found. Check exact model id, "
                "for example kr/claude-sonnet-4.5."
            )
        if provider == "openrouter":
            return (
                "OpenRouter model not found. Check exact model id in provider/model "
                "format (e.g. openai/gpt-5.4-mini). See https://openrouter.ai/models."
            )
        if is_custom_provider(provider):
            return (
                f"{_custom_label(provider)}: model or endpoint not found. "
                "Check the base URL and model ID."
            )
        return f"Resource not found: {error_msg}"

    # Rate limit errors (429)
    if isinstance(error, openai.RateLimitError):
        if provider == "omniroute":
            return "OmniRoute or upstream provider hit rate limit/quota."
        if provider == "openrouter":
            return (
                "OpenRouter rate limit exceeded. Check your plan and credits at "
                "https://openrouter.ai/settings."
            )
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: rate limit exceeded."
        return f"Rate limit exceeded: {error_msg}"

    # Bad request errors (400)
    if isinstance(error, openai.BadRequestError):
        # Check for OmniRoute-specific bad request patterns
        if provider == "omniroute" and any(
            marker in error_lower
            for marker in ("improperly formed", "bad_request", "invalid_request_error")
        ):
            return (
                "OmniRoute returned 400 bad_request. This usually means bad model id, "
                "unsupported request shape, broken provider transform, or upstream provider "
                "rejected the request. Try another exact OmniRoute model id or check OmniRoute logs."
            )
        if provider == "openrouter":
            return (
                "OpenRouter returned 400 bad request. This usually means invalid model id, "
                "unsupported parameters, or the upstream provider rejected the request. "
                "Verify the model id format (provider/model) and check OpenRouter docs."
            )
        if is_custom_provider(provider):
            return (
                f"{_custom_label(provider)}: bad request. This usually means an invalid "
                "model ID, unsupported parameters, or the upstream provider rejected "
                "the request."
            )
        return f"Bad request: {error_msg}"

    # Server errors (500+)
    if isinstance(error, openai.InternalServerError):
        if provider == "omniroute":
            return "OmniRoute or upstream provider failed. Check OmniRoute logs."
        if provider == "openrouter":
            return "OpenRouter or upstream provider failed. Check https://openrouter.ai/status."
        if is_custom_provider(provider):
            return f"{_custom_label(provider)}: endpoint returned a server error."
        return f"Server error: {error_msg}"

    # Generic APIStatusError
    if isinstance(error, openai.APIStatusError):
        status_code = getattr(error, "status_code", None)
        if status_code and status_code >= 500:
            if provider == "omniroute":
                return f"OmniRoute or upstream provider failed (HTTP {status_code}). Check OmniRoute logs."
            if provider == "openrouter":
                return f"OpenRouter or upstream provider failed (HTTP {status_code}). Check https://openrouter.ai/status."
            if is_custom_provider(provider):
                return f"{_custom_label(provider)}: endpoint failed (HTTP {status_code})."
            return f"Server error (HTTP {status_code}): {error_msg}"

    # Fallback
    return error_msg


def resolve_action_model(self) -> str:
    # The model is pinned once per run, so the escalation conditions inside
    # _prefer_smart_model (errors, parse failures, stagnation) could never fire
    # after the first step. Escalate once, never downgrade.
    if (
        self._state.selected_action_role != "smart"
        and self.config.smart_model
        and self._prefer_smart_model()
    ):
        self._state.selected_action_role = "smart"
        self._state.selected_action_model = self.config.smart_model

    preferred_model = str(getattr(self._state, "selected_action_model", "")).strip()
    return preferred_model or self._select_action_model_for_run()


def call_action_model(self, messages: list[dict[str, Any]]) -> str:
    """One text-protocol step: the whole stored conversation in, the response text out."""
    preferred_model = resolve_action_model(self)
    self._retries_exhausted = False
    started = time.monotonic()
    try:
        content = self._call_model(preferred_model, messages, usage_kind="step", json_mode=False)
    except RunCancelled:
        # Not a model error: don't mark retries exhausted, just propagate.
        raise
    except Exception:
        self._retries_exhausted = True
        raise
    self._last_model_duration = time.monotonic() - started
    return content


# (provider, model) -> (whether it answered the probe with a real tool call, why).
# Per process: a launch asks once, at its first task on that model.
_NATIVE_TOOL_SUPPORT: dict[tuple[str, str], tuple[bool, str]] = {}

_PROBE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "ping",
        "description": "Confirm that the tool channel works.",
        "parameters": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
    },
}


def settle_streaming(self, model: str) -> None:
    """Turn streaming on when the provider answers one simple question over a stream; asked once, then remembered."""
    provider = self.config.provider
    if not self.config.stream_unsettled:
        return
    works = streaming_check.verdict(provider)
    if works is None:
        try:
            works = _learn_streaming(self, model)
        except Exception as error:
            # Neither way was answered: this step goes without a stream, the next one asks again.
            self._ui.debug_print(f"[streaming] no answer to the check: {redact_text(str(error))}")
            return
    elif streaming_check.recheck_due(provider):
        _recheck_streaming_in_background(self, model)
    self.config.stream = works
    self.config.stream_unsettled = False


def _learn_streaming(self, model: str) -> bool:
    def ask(stream: bool, protocol: str):
        request = {"model": model, "messages": streaming_check.QUESTION, "timeout": self.config.api_timeout,
                   WIRE_KEY: protocol, USAGE_KIND_KEY: "probe"}
        if stream:
            request["stream"] = True
        return _create_completion_with_reasoning_fallback(self, request)

    provider, protocol = self.config.provider, wire_protocol(self, model)
    try:
        return streaming_check.learn(provider, lambda stream: ask(stream, protocol))
    except Exception as error:
        if getattr(self.client, "responses", None) is None or not refuses_wire(error):
            raise
    other = CHAT if protocol == RESPONSES else RESPONSES
    return streaming_check.learn(provider, lambda stream: ask(stream, other))


def _recheck_streaming_in_background(self, model: str) -> None:
    """A provider that did not stream is asked again without holding the turn; the answer serves the next launch."""
    def recheck() -> None:
        try:
            _learn_streaming(self, model)
        except Exception as error:
            self._ui.debug_print(f"[streaming] no answer to the check: {redact_text(str(error))}")

    threading.Thread(target=recheck, name="kvist-streaming-recheck", daemon=True).start()


def native_tools_supported(self, model: str) -> bool | None:
    """Whether this provider and model call tools natively; see ``native_tools_verdict``."""
    return native_tools_verdict(self, model)[0]


def native_tools_verdict(self, model: str) -> tuple[bool | None, str]:
    """(supported, reason) for this provider and model, probed once per process.

    ``supported`` is None when the probe got no answer from the provider (a
    timeout, the network, a rate limit, an outage): the caller uses the text
    protocol for now and asks again. ``reason`` is one of ``forced_by_env``,
    ``probe_ok``, ``probe_no_tool_call``, ``probe_failed``, ``provider_rejected``.

    ``AGENT_NATIVE_TOOLS=0`` keeps every run on the text protocol (<tool_call> blocks).
    """
    if os.environ.get("AGENT_NATIVE_TOOLS", "").strip() == "0":
        return False, "forced_by_env"
    key = (self.config.provider, model)
    if key in _NATIVE_TOOL_SUPPORT:
        return _NATIVE_TOOL_SUPPORT[key]
    remembered = _recall_native_tools(self, model)
    if remembered is not None:
        _keep_verdict(self, model, remembered.supported, remembered.reason, remembered.protocol)
        if remembered.stale:
            _refresh_native_tools_in_background(self, model)
        return remembered.supported, remembered.reason
    verdict, reason, protocol = _probe_native_tools(self, model)
    # Only the provider's own answer is remembered. A probe lost to a timeout
    # or the network says nothing about tool calling: this run uses the text
    # protocol and the next run asks again.
    if verdict is not None:
        _keep_verdict(self, model, verdict, reason, protocol)
        _remember_native_tools(self, model, verdict, reason, protocol)
    outcome = {True: f"supported over {protocol}", False: "not supported", None: "probe failed, asking again next run"}[verdict]
    self._ui.debug_print(f"[native tools] {self.config.provider}/{model}: {outcome}")
    return verdict, reason


def _keep_verdict(self, model: str, supported: bool, reason: str, protocol: str) -> None:
    _NATIVE_TOOL_SUPPORT[(self.config.provider, model)] = (supported, reason)
    _PROTOCOLS[(self.config.provider, endpoint(self), model)] = protocol


def endpoint(self) -> str:
    """The address the provider's client talks to; "" for one that names none."""
    return str(getattr(self.client, "base_url", "") or "")


def served_nearby(self) -> bool:
    """Whether the models run on this machine or in its network: such a server often answers one request at a time."""
    host = urlsplit(endpoint(self)).hostname or ""
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def wire_protocol(self, model: str) -> str:
    """The API this provider and model were found to take; chat until a probe said otherwise."""
    # Only an OpenAI-style client has the other one.
    if getattr(self.client, "responses", None) is None:
        return CHAT
    key = (self.config.provider, endpoint(self), model)
    if key not in _PROTOCOLS:
        remembered = _recall_native_tools(self, model)
        if remembered is None:
            return CHAT
        _PROTOCOLS[key] = remembered.protocol
    return _PROTOCOLS[key]


def forget_native_tools(self, model: str) -> None:
    protocol = wire_protocol(self, model)
    _keep_verdict(self, model, False, "provider_rejected", protocol)
    _remember_native_tools(self, model, False, "provider_rejected", protocol)


# What the provider refuses because of the request's shape; a limit, an outage or a wrong key is not fixed by another API.
_WIRE_REFUSAL_STATUSES = (400, 404, 422)


def refuses_wire(error: Exception) -> bool:
    return getattr(error, "status_code", None) in _WIRE_REFUSAL_STATUSES and not is_context_overflow_error(error)


def reprobe_wire(self, model: str) -> bool:
    """Ask both APIs again after a refusal; True when the answer changed and the step is worth repeating."""
    before = (wire_protocol(self, model), _NATIVE_TOOL_SUPPORT.get((self.config.provider, model), (None, ""))[0])
    verdict, reason, protocol = _probe_native_tools(self, model)
    if verdict is None:
        return False
    _keep_verdict(self, model, verdict, reason, protocol)
    _remember_native_tools(self, model, verdict, reason, protocol)
    return (protocol, verdict) != before


def _recall_native_tools(self, model: str) -> native_tools_cache.RememberedVerdict | None:
    try:
        return native_tools_cache.recall(self.config.provider, model, endpoint(self))
    except (JsonStorageError, OSError) as error:
        self._ui.debug_print(f"[native tools] remembered verdict unreadable, probing: {redact_text(str(error))}")
        return None


def _remember_native_tools(self, model: str, supported: bool, reason: str, protocol: str) -> None:
    try:
        native_tools_cache.remember(self.config.provider, model, supported, reason, protocol, endpoint(self))
    except (JsonStorageError, OSError) as error:
        self._ui.debug_print(f"[native tools] verdict not saved: {redact_text(str(error))}")


def _refresh_native_tools_in_background(self, model: str) -> None:
    """Ask the provider again without holding the turn; the new answer serves the next launch.

    This process keeps the verdict it started with, so a run never switches
    between native and text tool calls halfway through.
    """
    def probe() -> None:
        verdict, reason, protocol = _probe_native_tools(self, model)
        if verdict is not None:
            _remember_native_tools(self, model, verdict, reason, protocol)

    threading.Thread(target=probe, name="kvist-native-tools-refresh", daemon=True).start()


def _probe_native_tools(self, model: str) -> tuple[bool | None, str, str]:
    """(verdict, reason, protocol): the Responses API where a full round trip passes, else Chat Completions."""
    if getattr(self.client, "responses", None) is not None:
        verdict, reason = _probe_channel(self, model, RESPONSES)
        if verdict:
            return verdict, reason, RESPONSES
    return (*_probe_channel(self, model, CHAT), CHAT)


def _probe_channel(self, model: str, protocol: str) -> tuple[bool | None, str]:
    """A tiny round trip: a well-formed call of ``ping``, then its result sent back.

    The second half is needed because a gateway can pass the call and still
    refuse every request that carries a result (OpenCode Go does for some
    models), which would break a run at its second step.

    None when the request never got the provider's answer (a timeout, the
    network, a rate limit or an outage): no verdict, nothing to remember.

    ``tool_choice`` names ``ping`` explicitly so the probe measures whether the
    provider can emit a call at all, not whether a bare one-line prompt with no
    system context happens to make the model choose to. Left on the default
    ``auto``, a model that answers correctly with prose (a fair choice given how
    little the probe tells it) failed the probe and was wrongly written off as
    "no native tools" for the rest of the process, falling back to the more
    fragile text protocol for the whole run. A provider
    that refuses the forced choice (but still takes ``tools``) gets one retry
    without it, whatever its error says: gateways answer with a bare "the
    request is invalid" that never names the parameter. A wrapper client that
    drops ``tools`` entirely still fails the same way.

    The request carries no reasoning controls: the probe asks whether the
    channel works, and the answer must not depend on the run's effort (Anthropic
    turns a forced ``tool_choice`` into ``auto`` while thinking is on, and a
    model that then answers in prose would be written off as "no native tools").
    """
    request: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "Call the ping tool with ok set to true."}],
        "tools": [_PROBE_TOOL],
        "tool_choice": {"type": "function", "function": {"name": "ping"}},
        "timeout": self.config.api_timeout,
        WIRE_KEY: protocol,
        USAGE_KIND_KEY: "probe",
    }
    # Over Responses the probe streams as a run would: a gateway can answer whole and break the stream.
    if protocol == RESPONSES and self.config.stream:
        request["stream"] = True
    try:
        response = _probe_request(self, request)
    except Exception as error:
        if _is_transient_error(error):
            return _failed_probe_verdict(self, error)
        self._ui.debug_print(f"[native tools] forced probe refused, asking without tool_choice: {redact_text(str(error))}")
        request.pop("tool_choice")
        try:
            response = _probe_request(self, request)
        except Exception as retry_error:
            return _failed_probe_verdict(self, retry_error)
    choices = getattr(response, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    calls = getattr(message, "tool_calls", None) or []
    no_call = (False, "probe_no_tool_call")
    if not calls:
        return no_call
    function = getattr(calls[0], "function", None)
    if getattr(function, "name", "") != "ping":
        return no_call
    try:
        arguments = decode_arguments(getattr(function, "arguments", ""))
    except json.JSONDecodeError:
        return no_call
    if not isinstance(arguments, dict):
        return no_call
    return _probe_tool_result(self, request, message, calls[0])


def _probe_request(self, request: dict[str, Any]):
    response = _create_completion_with_reasoning_fallback(self, request)
    return responses_wire.collect(response) if request.get("stream") else response


def _probe_tool_result(self, request: dict[str, Any], message: Any, call: Any) -> tuple[bool | None, str]:
    """Send the probe's call back with its result, as a run's next step would."""
    reasoning = getattr(message, "reasoning_content", None)
    turn = NativeTurn(
        content=getattr(message, "content", None) or "",
        tool_calls=[ToolCallRequest(call.id, call.function.name, call.function.arguments)],
        reasoning=reasoning if isinstance(reasoning, str) else "",
        echo_reasoning=isinstance(reasoning, str) and bool(reasoning),
        # The reasoning items a run would send back with the result.
        thinking_blocks=_signed_blocks_of(message) if request[WIRE_KEY] == RESPONSES else [],
        thinking_origin=(self.config.provider, request["model"]),
    )
    request = {key: value for key, value in request.items() if key != "tool_choice"}
    request["messages"] = [*request["messages"], assistant_message(turn), tool_message(call.id, "ok")]
    try:
        _probe_request(self, request)
    except Exception as error:
        return _failed_probe_verdict(self, error)
    return True, "probe_ok"


def _failed_probe_verdict(self, error: Exception) -> tuple[bool | None, str]:
    self._ui.debug_print(f"[native tools] probe request failed: {redact_text(str(error))}")
    unanswered = _is_transient_error(error) or isinstance(error, ModelRefused)
    return (None, "probe_failed") if unanswered else (False, "provider_rejected")


def _transient_error_types() -> tuple[type[BaseException], ...]:
    # A function, not a constant: building the tuple at import would load the SDK.
    return (
        openai.APITimeoutError,
        openai.APIConnectionError,
        openai.RateLimitError,
        openai.InternalServerError,
        TimeoutError,
        ConnectionError,
    )


# Wrapper clients (Anthropic, FreeFlow) raise their own types; their text is
# all that tells a lost request from a provider's answer.
_TRANSIENT_ERROR_MARKERS = (
    "timed out", "timeout", "connection", "network", "temporarily unavailable",
    "rate limit", "too many requests", "429", "502", "503", "504",
)


def _is_transient_error(error: Exception) -> bool:
    """The request never got the provider's answer: nothing it says is a verdict."""
    if isinstance(error, _transient_error_types()):
        return True
    text = str(error).casefold()
    return any(marker in text for marker in _TRANSIENT_ERROR_MARKERS)


def is_tools_rejection(error: Exception) -> bool:
    """A provider error that refuses tool calling itself, not one request."""
    text = str(error).casefold()
    names_tools = "tool" in text or "function call" in text or "function_call" in text
    refuses = any(
        marker in text
        for marker in ("not support", "unsupported", "not allowed", "unrecognized", "unknown parameter", "not enabled")
    )
    return names_tools and refuses


def native_input_tokens(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
    tokens = sum(self._count_tokens(json.dumps(message, ensure_ascii=False)) for message in messages)
    return tokens + self._count_tokens(json.dumps(tools, ensure_ascii=False))


def call_native_action_model(
    self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> NativeTurn:
    """One step of a native-tools run: the whole conversation in, one turn out."""
    model = resolve_action_model(self)
    self._retries_exhausted = False
    started = time.monotonic()
    self._last_reasoning_seconds = 0.0
    for attempt in range(1, self.config.max_retries + 1):
        # The limit is in the provider's tokens, the counts below are local.
        scale = self._context_ledger.scale
        compact_history(messages, self._count_tokens, int(context_token_limit(self) / scale))
        input_tokens = native_input_tokens(self, messages, tools)
        begin_call(self, input_tokens)
        _throttle_request_rate(self)
        try:
            with narrating(self, model):
                turn = _request_native_turn(self, model, messages, tools)
        except RunCancelled:
            raise
        except Exception as error:
            # Before every other reading of a 400: the wire and the tools are not what was refused.
            raise_if_safety_stop(error)
            _note_rate_limit(self, error)
            if wait_out_usage_limit(self, error):
                continue
            if is_thinking_history_error(error) and drop_thinking_blocks(messages):
                # Something before a signed thought changed. The thoughts go once, the work and thinking itself go on.
                self._ui.debug_print(f"[thinking] earlier thoughts refused, asking without them: {redact_text(str(error))}")
                continue
            if self._state.carried_to_model and refuses_wire(error):
                # Most likely the history of the model before this one; the run opens a new conversation first.
                raise
            # Once per run: two APIs that both half work must not be swapped back and forth.
            if refuses_wire(error) and not self._state.wire_reprobed and attempt < self.config.max_retries:
                self._state.wire_reprobed = True
                if reprobe_wire(self, model):
                    if not _NATIVE_TOOL_SUPPORT[(self.config.provider, model)][0]:
                        raise NativeToolsRejected(redact_text(str(error))) from error
                    continue
            if is_tools_rejection(error):
                raise NativeToolsRejected(redact_text(str(error))) from error
            if is_context_overflow_error(error):
                budget = note_input_overflow(model, self._context_ledger.scaled(input_tokens))
                self._ui.print_error(
                    f"{model}: провайдер не принял разговор на ~{self._context_ledger.scaled(input_tokens)} токенов. "
                    f"Старые выводы инструментов сокращаются до {budget}."
                    if self._state.response_language == "ru"
                    else f"{model}: the provider refused a conversation of ~{self._context_ledger.scaled(input_tokens)} tokens. "
                    f"Older tool output is being shortened to fit {budget}."
                )
                continue
            if not _should_retry_model_error(error) or attempt == self.config.max_retries:
                self._retries_exhausted = True
                raise
            time.sleep(self.config.retry_base_delay * (2 ** (attempt - 1)))
            continue
        self._last_model_duration = time.monotonic() - started
        output_text = turn.reasoning + turn.content + "".join(call.arguments for call in turn.tool_calls)
        _emit_usage(
            self,
            model=model,
            input_tokens=turn.input_tokens if turn.input_tokens is not None else input_tokens,
            output_tokens=turn.output_tokens if turn.output_tokens is not None else self._count_tokens(output_text),
            kind="step",
            duration_seconds=self._last_model_duration,
            cache_read_tokens=turn.cache_read_tokens,
            cache_write_tokens=turn.cache_write_tokens,
            usage_source=turn.usage_source,
        )
        return turn
    self._retries_exhausted = True
    raise RuntimeError("Failed to get model response: the conversation does not fit the model")


def _request_native_turn(
    self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> NativeTurn:
    origin = (self.config.provider, model)
    anthropic = isinstance(self.client, AnthropicCompatibleClient)
    replies = wire_protocol(self, model) == RESPONSES
    # The tool forms a provider takes mid-conversation are written in the other two APIs' shapes.
    wire = None if replies or origin in _LATE_TOOLS_REFUSED else late_tool_wire(origin[0], anthropic=anthropic)
    send_blocks = anthropic or replies
    safe = request_messages(messages, origin=origin, send_blocks=send_blocks, late_tools=wire)
    started = time.monotonic()
    try:
        turn = _send_native_turn(self, model, safe, tools)
    except RunCancelled:
        raise
    except Exception as error:
        carried = wire is not None and any(ADDED_TOOLS in message for message in messages)
        if not carried or getattr(error, "status_code", None) not in (400, 422) or is_context_overflow_error(error):
            raise
        safe = request_messages(messages, origin=origin, send_blocks=send_blocks)
        turn = _send_native_turn(self, model, safe, tools)
        # Learned only once the same turn passes without them: the refusal was about the added tools.
        _LATE_TOOLS_REFUSED.add(origin)
        self._ui.debug_print(f"[late tools] refused, using skill_tool from now on: {redact_text(str(error))}")
    if turn.thinking_blocks:
        turn.thinking_origin = origin
    trajectory.note_call(
        self,
        kind="step",
        protocol="native",
        model=model,
        messages=safe,
        tools=tools,
        response={
            "content": turn.content,
            "reasoning": turn.reasoning,
            "tool_calls": [
                {"id": call.call_id, "name": call.name, "arguments": call.arguments} for call in turn.tool_calls
            ],
            "thinking_blocks": turn.thinking_blocks,
            "last_call_open": turn.last_call_open,
            "text_after_calls": turn.text_after_calls,
            "cut_off": turn.cut_off,
        },
        usage={
            "input_tokens": turn.input_tokens,
            "output_tokens": turn.output_tokens,
            "cache_read_tokens": turn.cache_read_tokens,
            "cache_write_tokens": turn.cache_write_tokens,
            "source": turn.usage_source,
        },
        seconds=time.monotonic() - started,
    )
    return turn


def _send_native_turn(
    self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> NativeTurn:
    request: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "timeout": self.config.api_timeout,
    }
    # Persistent turns run for hours: only a streamed one can be stopped on the provider's side.
    merge_reasoning_kwargs(
        request, self.config.provider, self.config.reasoning_effort, long_run=self.config.stream
    )
    key = (self.config.provider, model)
    if not self.config.stream or key in _STREAM_LOSES_ARGUMENTS:
        return _request_whole_turn(self, request)
    streamed = {**request, "stream": True, "stream_options": {"include_usage": True}}
    # The thinking clock starts with the request: a provider may hold the
    # connection silently for the whole time the model thinks.
    started = time.monotonic()
    _note_thinking(self, "")
    response = call_cancellable(
        self._cancel_event, lambda: _create_completion_with_reasoning_fallback(self, streamed)
    )
    try:
        return _native_turn_from_stream(self, response, started, request=request)
    except StreamedArgumentsLost:
        # Learned once per process: the same gateway route would lose them again.
        _STREAM_LOSES_ARGUMENTS.add(key)
        self._ui.debug_print("The stream carried no arguments for a tool call; asking again without streaming")
        return _request_whole_turn(self, request)


def _request_whole_turn(self, request: dict[str, Any]) -> NativeTurn:
    started = time.monotonic()
    _note_thinking(self, "")
    response = call_cancellable(
        self._cancel_event, lambda: _create_completion_with_reasoning_fallback(self, request)
    )
    raise_if_filtered(response.choices)
    choice = response.choices[0]
    turn = _native_turn_from_message(choice.message, getattr(response, "usage", None))
    turn.cut_off = getattr(choice, "finish_reason", None) == "length"
    turn.last_call_open = getattr(choice, "last_call_open", False) is True
    self._last_reasoning_seconds = _thinking_seconds(time.monotonic() - started, bool(turn.reasoning))
    return turn


def _usage_token_count(usage: Any, key: str) -> int | None:
    value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
    return value if type(value) is int and value >= 0 else None


def _cache_token_counts(usage: Any, input_tokens: int | None) -> tuple[int | None, int | None]:
    """(cache_read, cache_write) from a provider usage block; None when unreported.

    ``prompt_tokens`` already includes the cached parts, so it is left alone.
    OpenAI-style gateways nest the counts in ``prompt_tokens_details``; DeepSeek
    sends ``prompt_cache_hit_tokens``; the Anthropic adapter sets
    ``cache_write_tokens``. Counts that exceed the prompt they are a part of
    cannot be right, so they are dropped rather than passed on.
    """
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else getattr(usage, "prompt_tokens_details", None)
    read = _usage_token_count(details, "cached_tokens")
    if read is None:
        read = _usage_token_count(usage, "prompt_cache_hit_tokens")
    write = _usage_token_count(details, "cache_write_tokens")
    if write is None:
        write = _usage_token_count(usage, "cache_write_tokens")
    if input_tokens is not None and (read or 0) + (write or 0) > input_tokens:
        return None, None
    return read, write


def _prompt_usage(usage: Any) -> tuple[int | None, int | None, int | None]:
    """(whole prompt, cache_read, cache_write) from a provider usage block.

    Some gateways report ``prompt_tokens`` without the cached parts (Anthropic
    style: 91 fresh + 84 736 cached). Cached counts larger than the prompt
    they are supposedly part of prove that, so they are added back: the context
    meter must see the whole window, not just the uncached tail.
    """
    prompt = _usage_token_count(usage, "prompt_tokens")
    read, write = _cache_token_counts(usage, None)
    if prompt is not None and (read or 0) + (write or 0) > prompt:
        prompt += (read or 0) + (write or 0)
    return prompt, read, write


def _usage_source_of(*counts: int | None) -> UsageSource:
    """"provider" only when every count came from the provider's usage block."""
    return "estimated" if any(count is None for count in counts) else "provider"


def _native_turn_from_message(message: Any, usage: Any = None) -> NativeTurn:
    reasoning = getattr(message, "reasoning_content", None)
    calls = [
        ToolCall(call_id=call.id, name=call.function.name, arguments=call.function.arguments or "{}")
        for call in (getattr(message, "tool_calls", None) or [])
    ]
    input_tokens, cache_read, cache_write = _prompt_usage(usage)
    output_tokens = _usage_token_count(usage, "completion_tokens")
    return NativeTurn(
        content=getattr(message, "content", None) or "",
        reasoning=reasoning or safe_extract_reasoning_delta(message),
        echo_reasoning=isinstance(reasoning, str) and bool(reasoning),
        thinking_blocks=_signed_blocks_of(message),
        tool_calls=calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        usage_source=_usage_source_of(input_tokens, output_tokens),
    )


def _signed_blocks_of(carrier: Any) -> list[dict[str, str]]:
    """The signed thinking blocks an Anthropic adapter attached to a message or the stream's last chunk."""
    blocks = getattr(carrier, "thinking_blocks", None)
    return blocks if isinstance(blocks, list) else []


_STREAM_LOSES_ARGUMENTS: set[tuple[str, str]] = set()


class StreamedArgumentsLost(Exception):
    """A streamed call ended with no argument text at all.

    Some gateways' GPT routes stream parallel calls as bare headers (name, empty
    arguments) and drop the rest; the same request without streaming is whole.
    A real call always sends at least ``{}``.
    """


def _native_turn_from_stream(self, stream: Any, started: float, *, request: dict | None = None) -> NativeTurn:
    """Collect a streamed turn; tool-call fragments arrive keyed by index.

    Thinking ends at the first output — text or a call — not at the end of the
    stream: the minutes spent writing a whole-file edit are not thinking.
    """
    content: list[str] = []
    after_calls: list[str] = []
    reasoning: list[str] = []
    echo_reasoning = False
    thinking_blocks: list[dict[str, str]] = []
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    calls: dict[int, dict[str, str]] = {}
    cut_off = False
    last_call_open = False
    first_output: float | None = None
    last_call_push = 0.0
    last_lines_push = 0.0
    lines = CallStream()
    flushed_calls = 0
    announced: set[str] = set()
    spoken = _SpokenStream(self)
    # A fast provider sends far more fragments than a screen can show: the thinking and the words
    # go out at a steady rate, and the idle tick shows what a pause in the stream would hold back.
    thinking_pace = Paced(lambda: _note_thinking(self, "".join(reasoning)))
    words_pace = Paced(lambda: spoken.feed("".join(content)))
    words_flushed = False
    complete = False
    try:
        for chunk in iterate_cancellable(self._cancel_event, stream, soonest(thinking_pace, words_pace)):
            if chunk is IDLE:
                thinking_pace.tick()
                words_pace.tick()
                continue
            if self._cancel_event.is_set():
                raise RunCancelled
            # The final usage-only chunk has no choices/delta. Capture totals
            # before skipping it, and never add reasoning on top of that total.
            usage = getattr(chunk, "usage", None)
            prompt_count, chunk_read, chunk_write = _prompt_usage(usage)
            completion_count = _usage_token_count(usage, "completion_tokens")
            if prompt_count is not None:
                input_tokens = prompt_count
                cache_read, cache_write = chunk_read, chunk_write
            if completion_count is not None:
                output_tokens = completion_count
            thinking_blocks = _signed_blocks_of(chunk) or thinking_blocks
            choices = getattr(chunk, "choices", None)
            raise_if_filtered(choices)
            if choices and getattr(choices[0], "finish_reason", None) == "length":
                cut_off = True
                last_call_open = getattr(choices[0], "last_call_open", False) is True
            delta = safe_extract_stream_delta(chunk)
            if delta is None:
                continue
            fragment = safe_extract_reasoning_delta(delta)
            if fragment:
                echo_reasoning = echo_reasoning or bool(getattr(delta, "reasoning_content", None))
                append_reasoning_delta(reasoning, fragment)
                if first_output is None:
                    thinking_pace.changed()
            pieces = getattr(delta, "tool_calls", None) or []
            if first_output is None and (getattr(delta, "content", None) or pieces):
                first_output = time.monotonic()
                thinking_pace.settle()
                _seal_thinking(self, reasoning)
            if getattr(delta, "content", None):
                (after_calls if calls else content).append(delta.content)
                if not calls:
                    words_pace.changed()
            for piece in pieces:
                _merge_tool_call_delta(calls, piece)
            if calls and not words_flushed:
                words_flushed = True
                words_pace.settle()
                spoken.flush("".join(content))
            if calls and _writes_a_call(calls) and time.monotonic() - last_call_push > 0.5:
                _note_tool_call_progress(self, calls[max(calls)])
                last_call_push = time.monotonic()
            _announce_finished_calls(self, calls, announced)
            if len(calls) - 1 > flushed_calls:
                # A call is complete once the next has begun: its last words go out now, not when the response ends.
                _stream_call_lines(self, lines, [calls[i] for i in sorted(calls)[flushed_calls:-1]], final=True)
                flushed_calls = len(calls) - 1
            if calls and time.monotonic() - last_lines_push > _CALL_LINES_INTERVAL:
                _stream_call_lines(self, lines, [calls[max(calls)]])
                last_lines_push = time.monotonic()
            note_generated(
                self,
                lambda: "".join(reasoning)
                + "".join(content)
                + "".join(call["arguments"] for call in calls.values()),
            )
        if any(not entry["arguments"] for entry in calls.values()):
            raise StreamedArgumentsLost
        complete = True
    finally:
        if not complete and self._cancel_event.is_set():
            self._cut_words = speakable_prefix("".join(content))
        if not complete and request is not None:
            partial = {"interrupted": True, "content": "".join(content), "reasoning": "".join(reasoning),
                       "thinking_blocks": thinking_blocks, "text_after_calls": "".join(after_calls),
                       "tool_calls": [calls[i] for i in sorted(calls)]}
            trajectory.note_call(self, kind="step", protocol="native", model=request["model"],
                                 messages=request["messages"], tools=request["tools"], response=partial,
                                 usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
                                 seconds=time.monotonic() - started)
        taken_back = as_safety_stop(sys.exception()) or _calls_end_session(entry["name"] for entry in calls.values())
        spoken.close("" if taken_back else speakable_prefix("".join(content)))
        close = getattr(stream, "close", None)
        if close is not None:
            try:
                close()
            except Exception as error:
                self._ui.debug_print(f"Native stream close failed: {redact_text(str(error))}")
    _stream_call_lines(self, lines, list(calls.values()), final=True)
    if first_output is None:
        _seal_thinking(self, reasoning)
    self._last_reasoning_seconds = _thinking_seconds(
        (first_output or time.monotonic()) - started, bool(reasoning)
    )
    if after_calls:
        self._ui.debug_print(
            f"Dropped {len(''.join(after_calls))} characters the model wrote after its tool call began"
        )
    return NativeTurn(
        content="".join(content),
        text_after_calls="".join(after_calls),
        reasoning="".join(reasoning),
        echo_reasoning=echo_reasoning,
        thinking_blocks=thinking_blocks,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        usage_source=_usage_source_of(input_tokens, output_tokens),
        tool_calls=[
            ToolCall(call_id=entry["id"], name=entry["name"], arguments=entry["arguments"] or "{}")
            for _index, entry in sorted(calls.items())
        ],
        cut_off=cut_off,
        last_call_open=last_call_open,
    )


# Below this, a wait with no visible reasoning is ordinary latency, and
# reporting it would put a "thought for 1 s" card on every quick step.
_SILENT_THINKING_FLOOR = 3.0


def _thinking_seconds(elapsed: float, reasoning_shown: bool) -> float:
    """How long the model thought before its first output.

    With visible reasoning, all of it: some providers send the reasoning in one
    piece at the end. Without, only a wait long enough to be thinking at all.
    """
    if reasoning_shown or elapsed >= _SILENT_THINKING_FLOOR:
        return elapsed
    return 0.0


def _seal_thinking(self, reasoning: list[str]) -> None:
    if not reasoning:
        return
    _note_thinking(self, "".join(reasoning))
    _note_thinking_end(self)


_PATH_IN_ARGUMENTS_RE = re.compile(r'"path"\s*:\s*"([^"]*)"')
_DESCRIPTION_IN_ARGUMENTS_RE = re.compile(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"')
# A call that carries the person's words, not work: a "Writing ..." status
# would only describe the refusal it is about to show.
_ANSWER_TOOLS = frozenset({"refuse"})


def _writes_a_call(calls: dict[int, dict[str, str]]) -> bool:
    return calls[max(calls)]["name"] not in _ANSWER_TOOLS


def _note_tool_call_progress(self, entry: dict[str, str]) -> None:
    """Show a call the model is still writing.

    Arguments stream like any other text, and a whole-file edit takes minutes
    of it with nothing else moving on screen — a run stopped as frozen while it
    was writing its first change.
    """
    target = _PATH_IN_ARGUMENTS_RE.search(entry["arguments"])
    subject = f"{entry['name']} → {target.group(1)}" if target else entry["name"]
    size = len(entry["arguments"])
    if self._state.response_language == "ru":
        message = f"Пишет {subject} · {size} символов"
    else:
        message = f"Writing {subject} · {size} characters"
    self._ui.update_live(
        user_message=message,
        status="writing a tool call",
        step=getattr(self, "_current_step", 0),
        progress=self._state.progress,
        plan_step="tool call",
    )


# Short enough that words appear as they are written, long enough that a fast
# provider does not re-decode a large file once per fragment.
_CALL_LINES_INTERVAL = 0.05


def _stream_call_lines(self, lines: CallStream, entries: list[dict[str, str]], *, final: bool = False) -> None:
    """Hand the frontend the new words of the calls being written."""
    emit = getattr(self._ui, "print_call_stream", None)
    if emit is None:
        return
    for entry in entries:
        target = _PATH_IN_ARGUMENTS_RE.search(entry["arguments"])
        path = target.group(1) if target else ""
        for piece in lines.pieces(entry["id"], entry["name"], entry["arguments"], final=final):
            emit(entry["id"], entry["name"], path, piece.field, piece.first_line, piece.text, piece.done)


def _announce_finished_calls(self, calls: dict[int, dict[str, str]], announced: set[str]) -> None:
    """Tell the frontend about each call the model has moved past.

    Fragments arrive by index, so a call is complete once a later one has begun;
    the newest is left alone, its card follows within moments.
    """
    emit = getattr(self._ui, "print_call_begin", None)
    if emit is None or len(calls) < 2:
        return
    for index in sorted(calls)[:-1]:
        entry = calls[index]
        if entry["id"] in announced or not entry["name"] or entry["name"] in _ANSWER_TOOLS:
            continue
        announced.add(entry["id"])
        target = _PATH_IN_ARGUMENTS_RE.search(entry["arguments"])
        words = _DESCRIPTION_IN_ARGUMENTS_RE.search(entry["arguments"])
        emit(entry["id"], entry["name"], target.group(1) if target else "", decode_json_prefix(words.group(1)) if words else "",
             view=_skill_call_view(self, entry))


def _skill_call_view(self, entry: dict[str, str]) -> dict[str, Any]:
    """A skill tool's names for the person while its step is still to come (docs/TOOL_VIEW.md)."""
    resolved = self.skills.resolve(entry["name"]) if getattr(self, "skills", None) is not None else None
    if resolved is None:
        return {}
    try:
        arguments = json.loads(entry["arguments"])
    except ValueError:
        arguments = {}
    return resolved.view(arguments if isinstance(arguments, dict) else {})


def _merge_tool_call_delta(calls: dict[int, dict[str, str]], piece: Any) -> None:
    index = getattr(piece, "index", None)
    call_id = getattr(piece, "id", None)
    function = getattr(piece, "function", None)
    if index is None:
        # Some gateways omit the index. Never guess between calls for an anonymous fragment.
        if call_id:
            index = next((i for i, call in calls.items() if call["id"] == call_id), None)
        elif len(calls) == 1 and not getattr(function, "name", None):
            index = next(iter(calls))
        if index is None:
            index = max(calls, default=-1) + 1
    entry = calls.setdefault(index, {"id": f"call_{index}", "name": "", "arguments": ""})
    if call_id:
        entry["id"] = call_id
    if function is None:
        return
    # Some providers repeat the name on every fragment; only arguments stream.
    if getattr(function, "name", None) and not entry["name"]:
        entry["name"] = function.name
    if getattr(function, "arguments", None):
        entry["arguments"] += function.arguments


def select_action_model_for_run(self) -> str:
    selected_role = str(getattr(self._state, "selected_action_role", "")).strip().lower()
    if selected_role == "smart":
        selected_model = self.config.smart_model
    elif selected_role == "fast":
        selected_model = self.config.fast_model
    else:
        selected_role = "smart" if self._prefer_smart_model() else "fast"
        selected_model = self.config.smart_model if selected_role == "smart" else self.config.fast_model

    self._state.selected_action_role = selected_role
    self._state.selected_action_model = selected_model
    return selected_model


# Call kinds whose prompt *is* the run's conversation context. A report
# or router call sends its own one-off prompt, so it must never be mistaken for
# how full the conversation has grown.
_CONTEXT_USAGE_KINDS = frozenset({"step", "chat"})


def context_token_limit(self) -> int:
    """Tokens one call may occupy — the budget ``_trim_prompt_to_token_limit`` enforces.

    Derived from the *active* model's window (stated by its provider, else
    documented), so escalating fast → smart mid-run re-resolves it. The person
    pins it with ``AGENT_MAX_CONTEXT_TOKENS``; ``config.max_context_tokens`` is
    for embedders and tests, with no setting behind it.
    """
    active_model = self._state.selected_action_model or self.config.fast_model
    budget = (
        env_prompt_budget()
        or self.config.max_context_tokens
        or derived_prompt_budget(self.config.provider, active_model)
    )
    # A rejection the provider actually returned outranks every guess, an
    # explicit override included — otherwise the override would make the retry
    # resend exactly the prompt that was just refused.
    learned = learned_budget_for(active_model)
    if learned is None:
        return budget
    return min(budget, learned)


def _emit_usage(
    self,
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    kind: str,
    duration_seconds: float = 0.0,
    cache_read_tokens: int | None = None,
    cache_write_tokens: int | None = None,
    usage_source: UsageSource = "estimated",
) -> float | None:
    """Report one model call's token usage to UIs exposing ``print_usage``.

    Optional capability (like the streaming reasoning channel): probed with
    ``getattr`` so UIs without a usage channel keep working. Native calls prefer
    provider usage totals, including reasoning; when unavailable, local token
    counts estimate the payload. Other call paths supply local counts.

    Two different quantities travel here and must not be confused. ``input_tokens``
    /``output_tokens`` are *spend*: every step resends the whole conversation, so
    a UI summing them across a run reaches hundreds of thousands of tokens while
    the conversation itself is a fraction of that. ``context_tokens`` is that
    conversation — the size of this one prompt. Both ``context_*`` values come
    from ``context_meter.context_usage`` and are always current, so a UI
    assigns them as they are.

    ``usage_source`` says whether the counts are the provider's or at least one
    was counted locally. It defaults to "estimated": a call site that forgets to
    say understates its accuracy instead of claiming a provider count it lacks.
    ``cache_*_tokens`` are parts of ``input_tokens`` (None: not reported).
    ``cost_usd`` is priced per call here, where the model and provider are known;
    it is left out when the model has no price (see ``pricing.call_cost``), and is
    returned, so a caller adding up a job's calls can tell a priced job from an unpriced one.
    """
    normalized_input = max(0, int(input_tokens))
    if kind in _CONTEXT_USAGE_KINDS:
        end_call(self, normalized_input, max(0, int(output_tokens)), from_provider=usage_source == "provider")
    cache = {
        key: max(0, int(value))
        for key, value in (("cache_read_tokens", cache_read_tokens), ("cache_write_tokens", cache_write_tokens))
        if value is not None
    }
    provider = str(getattr(getattr(self, "config", None), "provider", ""))
    priced = (
        str(model), normalized_input, max(0, int(output_tokens)), cache.get("cache_read_tokens"),
        cache.get("cache_write_tokens"), usage_source == "estimated",
    )
    cost, cost_approx = call_cost(provider, *priced)
    # A call spent from a subscription (ChatGPT) has no bill; what it would cost at the API is shown instead.
    plan = plan_of(provider)
    api_cost, api_approx = api_equivalent_cost(provider, *priced)
    # The session's running totals count every call, with or without a UI that listens.
    totals = getattr(self, "_usage_totals", None)
    if totals is not None:
        totals.add_call(
            input_tokens=normalized_input, output_tokens=max(0, int(output_tokens)),
            cache_read_tokens=cache.get("cache_read_tokens"), cache_write_tokens=cache.get("cache_write_tokens"),
            cost_usd=cost, cost_approx=cost_approx,
        )
    callback = getattr(getattr(self, "_ui", None), "print_usage", None)
    if callback is None:
        return cost
    context = context_usage(self)
    side = kind not in OWN_USAGE_KINDS
    callback(
        {
            **cache,
            **({"side": True} if side else {}),
            **({} if cost is None else {"cost_usd": cost, "cost_approx": cost_approx}),
            **({} if plan is None else {"plan": plan}),
            **({} if api_cost is None else {"api_equivalent_usd": api_cost, "api_equivalent_approx": api_approx}),
            "usage_source": usage_source,
            "input_tokens": normalized_input,
            "output_tokens": max(0, int(output_tokens)),
            "context_tokens": context.used,
            "context_limit": context.limit,
            "model": "" if side else str(model),
            **({} if side else {"model_name": model_name(str(model), self.config.provider)}),
            "kind": str(kind),
            "step": int(getattr(self, "_current_step", 0) or 0),
            "duration_seconds": max(0.0, float(duration_seconds)),
        }
    )
    return cost


def fit_conversation(self, conversation: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The conversation as one text request carries it, shortened only when it outgrows the model."""
    compact_history(conversation, self._count_tokens, int(context_token_limit(self) / self._context_ledger.scale))
    # Nothing to elide yet: the opening prompt is all there is to shorten.
    if len(conversation) == 2:
        opening = self._trim_prompt_to_token_limit(conversation[0]["content"], conversation[1]["content"])
        conversation[1] = {**conversation[1], "content": opening}
    return text_protocol_messages(conversation)


def call_model(
    self,
    model: str,
    conversation: list[dict[str, Any]],
    *,
    usage_kind: str = "model",
    json_mode: bool = True,
) -> str:
    """One model call. ``json_mode`` asks a provider that supports it for a
    JSON object; the action loop turns it off, since a v2 response is text
    with <tool_call> blocks, which JSON mode would make impossible."""
    messages = fit_conversation(self, conversation)

    # Reset so a non-thinking step never inherits the previous step's timing.
    self._last_reasoning_seconds = 0.0
    self._last_reasoning_text = ""

    def measure() -> tuple[int, int]:
        return (
            sum(len(message["content"]) for message in messages),
            sum(self._count_tokens(message["content"]) for message in messages),
        )

    _prompt_chars, _input_tokens = measure()
    _estimated_tokens = _prompt_chars // 4
    _history_size_kb = _prompt_chars / 1024.0
    self._ui.debug_print(
        f"[tokens] step={getattr(self, '_current_step', 0)} kind={usage_kind} "
        f"input={_input_tokens}, messages={len(messages)}, chars={_prompt_chars}"
    )

    models_to_try = list(
        fallback_candidates_for_model(
            self.config.provider,
            model,
            allow_runtime_fallbacks=self.config.runtime_model_fallbacks_enabled,
        )
    )

    last_error: Exception | None = None
    for current_model in models_to_try:
        cache_key = sha256(
            json.dumps(
                {
                    "model": current_model,
                    "messages": messages,
                    "effort": normalize_effort(self.config.reasoning_effort),
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        if self.config.cache_enabled and cache_key in self._cache:
            content = self._cache[cache_key]
            trajectory.note_call(self, kind=usage_kind, protocol="text", model=current_model,
                                 messages=list(messages), tools=None, response={"content": content},
                                 usage={"source": "local_cache"}, seconds=0)
            return content

        for attempt in range(1, self.config.max_retries + 1):
            if usage_kind in _CONTEXT_USAGE_KINDS:
                begin_call(self, _input_tokens)
            else:
                mute_generation(self)
            _throttle_request_rate(self)
            request_start = time.monotonic()
            try:
                with narrating(self, current_model) if usage_kind == "step" else contextlib.nullcontext():
                    if self.config.stream:
                        content = self._call_model_streaming(current_model, messages, json_mode)
                    else:
                        response = call_cancellable(
                            self._cancel_event,
                            lambda: self._create_json_completion(
                                model=current_model,
                                messages=messages,
                                json_mode=json_mode,
                            ),
                        )
                        raise_if_filtered(getattr(response, "choices", None))
                        content = safe_extract_completion_content(
                            response, self.config.provider, current_model
                        )
                        self._last_reasoning_text = _completion_reasoning(response)
                total_duration = time.monotonic() - request_start
                if not content:
                    raise RuntimeError("Model returned an empty response")
                trajectory.note_call(
                    self,
                    kind=usage_kind,
                    protocol="text",
                    model=current_model,
                    messages=list(messages),
                    tools=None,
                    response={"content": content, "reasoning": self._last_reasoning_text},
                    usage={"input_tokens": _input_tokens, "output_tokens": self._count_tokens(content), "source": "estimated"},
                    seconds=total_duration,
                )
                if self.config.cache_enabled:
                    self._cache[cache_key] = content
                # Real usage for this API call; cache hits emit nothing (they
                # consume no tokens).
                _emit_usage(
                    self,
                    model=current_model,
                    input_tokens=_input_tokens,
                    output_tokens=self._count_tokens(content),
                    kind=usage_kind,
                    duration_seconds=total_duration,
                    usage_source="estimated",
                )
                # ── log successful API request ───────────────────
                self._perf_logger.log_api_request(
                    step=getattr(self, "_current_step", 0),
                    model=current_model,
                    request_start=request_start,
                    ttft=getattr(self, "_last_ttft", None),
                    stream_end=getattr(self, "_last_stream_end", None),
                    total_duration=total_duration,
                    messages_count=len(messages),
                    input_tokens=_input_tokens,
                    estimated_tokens=_estimated_tokens,
                    prompt_chars=_prompt_chars,
                    history_size_kb=_history_size_kb,
                    chunk_count=getattr(self, "_last_chunk_count", None),
                    avg_chunk_size=getattr(self, "_last_avg_chunk_size", None),
                    chunks_per_second=getattr(self, "_last_chunks_per_second", None),
                    ok=True,
                )

                return content
            except RunCancelled:
                # A cancellation is not a provider failure: never retried,
                # never logged as an API error — it propagates straight to the
                # loop's safe-stop path.
                raise
            except Exception as error:
                _note_rate_limit(self, error)
                total_duration = time.monotonic() - request_start
                # ── log failed API request ───────────────────────
                self._perf_logger.log_api_request(
                    step=getattr(self, "_current_step", 0),
                    model=current_model,
                    request_start=request_start,
                    total_duration=total_duration,
                    messages_count=len(messages),
                    input_tokens=_input_tokens,
                    estimated_tokens=_estimated_tokens,
                    prompt_chars=_prompt_chars,
                    history_size_kb=_history_size_kb,
                    ok=False,
                    error=str(error),
                )
                last_error = error
                raise_if_safety_stop(error)
                if wait_out_usage_limit(self, error):
                    continue
                if is_context_overflow_error(error):
                    budget = note_input_overflow(current_model, _input_tokens)
                    self._ui.print_error(
                        f"{current_model}: the provider refused a prompt of ~{_input_tokens} tokens. "
                        f"Retrying within {budget}; set AGENT_MAX_CONTEXT_TOKENS to pin a budget."
                    )
                    refused_chars = _prompt_chars
                    messages = fit_conversation(self, conversation)
                    _prompt_chars, _input_tokens = measure()
                    # An overflow is deterministic, so a retry is worth paying
                    # for only on a prompt that actually got smaller.
                    if _prompt_chars >= refused_chars:
                        break
                    continue
                if not _should_retry_model_error(error):
                    break
                if attempt < self.config.max_retries:
                    delay = self.config.retry_base_delay * (2 ** (attempt - 1))
                    error_msg_lowered = str(error).casefold()
                    if any(m in error_msg_lowered for m in ("rate limit", "too many requests", "429", "quota", "high demand", "exhausted", "503", "timeout")):
                        delay = 5.0
                    self._ui.debug_print(
                        f"API error | provider={self.config.provider} model={current_model} "
                        f"error={type(error).__name__}: {sanitize_error_message(str(error))} "
                        f"attempt={attempt}/{self.config.max_retries} "
                        f"retry_in={delay:.1f}s"
                    )
                    sleep_start = time.monotonic()
                    time.sleep(delay)
                    actual_sleep = (time.monotonic() - sleep_start) * 1000
                    expected_sleep = delay * 1000
                    lag = actual_sleep - expected_sleep
                    self._perf_logger.log_event_loop_lag(
                        lag_ms=lag,
                        step=getattr(self, "_current_step", 0),
                        context="retry_sleep",
                    )

    safe_error = sanitize_error_message(
        str(last_error).strip() if last_error else "unknown provider error"
    )
    raise RuntimeError(f"Failed to get model response: {safe_error}")


def words_are_streamed(agent: Any) -> bool:
    """Whether a response's words reach the person while the response arrives."""
    return bool(getattr(agent._ui, "streams_words", False))


def _calls_end_session(names: Any) -> bool:
    return any(name == end_session.ACTION for name in names)


class _SpokenStream:
    """Shows the words of a streaming response to a UI that takes them live.

    Only the words are shown: ``speakable_prefix`` drops tool-call tags and a
    JSON-protocol object. The end_session call comes after the words, so it
    cannot be known while they stream: a response that ends in it closes with
    no words, which takes back what was shown (the tool speaks for itself).
    """

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._ui = agent._ui
        self._enabled = words_are_streamed(agent)
        self._stack = contextlib.ExitStack()
        self._update: Any = None
        self._shown = ""

    def feed(self, content: str) -> None:
        if not self._enabled:
            return
        words = feminine_so_far(speakable_prefix(content))
        if words and words != self._shown:
            self._push(words)

    def flush(self, content: str) -> None:
        """Shows the words now, past the throttle: nothing more of them will come.

        A call that begins ends the words, and the call's arguments may take minutes to arrive;
        the last words held back by the throttle would wait for all of that.
        """
        words = feminine(speakable_prefix(content))
        if self._enabled and words and words != self._shown:
            self._push(words)

    def _push(self, words: str) -> None:
        if self._update is None:
            unsend.begun(self._agent)
            aside.note_words(self._agent)
            self._update = self._stack.enter_context(self._ui.live_markdown())
        self._shown = words
        self._update(words)

    def close(self, words: str) -> None:
        words = feminine(words)
        if self._update is not None and words != self._shown:
            self._update(words)
        self._stack.close()


def _note_thinking(self, text: str) -> None:
    """Forward streamed reasoning to a UI that shows a live thinking panel.

    Optional capability: UIs without ``set_thinking`` (headless, tests) are
    skipped, exactly like the ``print_usage`` usage channel.
    """
    self._state.live_thinking = text
    narrator = getattr(self, "_narrator", None)
    if narrator is not None:
        narrator.note_reasoning(text)
    notify = getattr(self._ui, "set_thinking", None)
    if notify is not None:
        notify(text)


def _note_thinking_end(self) -> None:
    """Tell a UI that the model has stopped thinking and started answering."""
    notify = getattr(self._ui, "end_thinking", None)
    if notify is not None:
        notify()


def call_model_streaming(
    self,
    model: str,
    messages: list[ChatCompletionMessageParam],
    json_mode: bool = True,
) -> str:
    # A new call owns the thinking column: drop the previous step's reasoning
    # so a provider that streams none does not leave stale text on screen. The
    # clock starts with the request, since a provider may think silently.
    _note_thinking(self, "")
    stream_start = time.monotonic()
    stream = call_cancellable(
        self._cancel_event,
        lambda: self._create_json_completion(
            model=model,
            messages=messages,
            stream=True,
            json_mode=json_mode,
            long_run=True,
        ),
    )
    chunks: list[str] = []
    reasoning_chunks: list[str] = []
    preview_shown = False
    first_token_time: float | None = None
    reasoning_start_time: float | None = None
    reasoning_end_time: float | None = None
    chunk_count = 0
    total_chunk_bytes = 0
    renderer = ThrottledRenderer(max_fps=10)
    spoken = _SpokenStream(self)
    # Shown at a steady rate, not once per fragment (see stream_pace).
    thinking_pace = Paced(lambda: _note_thinking(self, "".join(reasoning_chunks)))
    words_pace = Paced(lambda: spoken.feed("".join(chunks)))
    complete = False
    try:
        for chunk in iterate_cancellable(self._cancel_event, stream, soonest(thinking_pace, words_pace)):
            if chunk is IDLE:
                thinking_pace.tick()
                words_pace.tick()
                continue
            # Checked each chunk so a cancellation stops generation without
            # waiting for the model to finish. The finally closes the HTTP
            # stream; the loop then unwinds through call_model to run_loop's
            # RunCancelled handler.
            if self._cancel_event.is_set():
                raise RunCancelled
            raise_if_filtered(getattr(chunk, "choices", None))
            delta = safe_extract_stream_delta(chunk)
            reasoning_text = safe_extract_reasoning_delta(delta)
            if reasoning_text:
                if reasoning_start_time is None:
                    reasoning_start_time = time.monotonic()
                append_reasoning_delta(reasoning_chunks, reasoning_text)
                thinking_pace.changed()
            if delta and delta.content:
                # The first answer token ends the thinking phase.
                if reasoning_start_time is not None and reasoning_end_time is None:
                    reasoning_end_time = time.monotonic()
                    # Seal thinking with everything buffered: a fast stream can
                    # otherwise end inside the throttle window and drop the tail.
                    thinking_pace.settle()
                    _note_thinking(self, "".join(reasoning_chunks))
                    _note_thinking_end(self)
                if first_token_time is None:
                    first_token_time = time.monotonic()
                chunk_count += 1
                total_chunk_bytes += len(delta.content)
                chunks.append(delta.content)
                words_pace.changed()
                renderer.feed(delta.content)
                note_generated(self, lambda: "".join(reasoning_chunks) + "".join(chunks))
                if self.config.verbose and not preview_shown:
                    rendered = renderer.maybe_render()
                    if rendered and len(rendered) > 80:
                        preview_shown = True
                        print(f"  [streaming] {rendered[:120]}...", flush=True)
        complete = True
    finally:
        text = "".join(chunks)
        if not complete and self._cancel_event.is_set():
            self._cut_words = speakable_prefix(text)
        if not complete:
            trajectory.note_call(self, kind="stream", protocol="text", model=model, messages=list(messages),
                                 tools=None, response={"interrupted": True, "content": text,
                                                       "reasoning": "".join(reasoning_chunks)},
                                 usage={}, seconds=time.monotonic() - stream_start)
        taken_back = as_safety_stop(sys.exception()) or _calls_end_session(
            call.name for call in parse_model_response(text).calls
        )
        spoken.close("" if taken_back else speakable_prefix(text))
        # An abandoned HTTP stream would otherwise hold its connection open;
        # applies to cancellation, provider failure, and normal completion.
        close = getattr(stream, "close", None)
        if close is not None:
            try:
                close()
            except Exception as error:
                self._ui.debug_print(
                    f"Action stream close failed: {redact_text(str(error))}"
                )
    # flush any remaining buffered output
    if self.config.verbose and not preview_shown:
        leftover = renderer.flush()
        if leftover and len(leftover) > 80:
            print(f"  [streaming] {leftover[:120]}...", flush=True)
    stream_end = time.monotonic()
    stream_duration = stream_end - stream_start

    # Reasoning that never yielded a content token was never sealed in the loop.
    if reasoning_chunks and reasoning_end_time is None:
        _note_thinking(self, "".join(reasoning_chunks))
        _note_thinking_end(self)

    # Thinking runs from the request to the first answer token; reasoning that
    # never yielded content still counts up to stream end.
    thinking_end = reasoning_end_time or first_token_time or stream_end
    self._last_reasoning_seconds = _thinking_seconds(
        thinking_end - stream_start, reasoning_start_time is not None
    )

    # store streaming metrics for the parent call_model to pick up
    self._last_reasoning_text = "".join(reasoning_chunks)
    self._last_ttft = (first_token_time - stream_start) if first_token_time is not None else None
    self._last_stream_end = stream_duration
    self._last_chunk_count = chunk_count
    self._last_avg_chunk_size = (total_chunk_bytes / chunk_count) if chunk_count > 0 else None
    self._last_chunks_per_second = (chunk_count / stream_duration) if stream_duration > 0 else None

    return "".join(chunks)


REASONING_REJECTION_LOG = Path(".kvist") / "logs" / "debug" / "reasoning-rejections.jsonl"


def _record_reasoning_rejection(self, error: Exception, key: tuple[str, str]) -> None:
    """Keep the provider's own words for a refused reasoning control, always.

    The person sees one line; what the provider said is the only evidence of
    which field it refused, so it goes to a file whether or not debug output is
    on. The text passes through ``redact_text`` first: a provider can echo part
    of a request back into its error.
    """
    text = redact_text(str(error))
    self._ui.debug_print(f"[reasoning] rejected: {text}")
    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "provider": key[0],
        "model": key[1],
        "error": text,
    }
    workspace = self.executor.workspace
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        append_private_bytes(workspace / REASONING_REJECTION_LOG, line, boundary=workspace)
    except (JsonStorageError, OSError) as failure:
        self._ui.debug_print(f"[reasoning] could not write the rejection log: {redact_text(str(failure))}")


def _warn_reasoning_unsupported(self, key: tuple[str, str]) -> None:
    """Tell the person once per (provider, model) per run that reasoning effort was dropped.

    The rejection itself is cached at process scope (``_REASONING_UNSUPPORTED``)
    so the request is not repeated, but a fresh run is a fresh chance to notice
    the warning — de-duplication instead lives on ``RunState``, which a new run
    replaces.
    """
    warned = getattr(getattr(self, "_state", None), "warned_reasoning_unsupported", None)
    if warned is not None:
        if key in warned:
            return
        warned.add(key)
    # Manual-tier endpoints are arbitrary OpenAI-compatible gateways.  They
    # often reject the optional reasoning parameter even when the underlying
    # model can reason; dropping it is capability negotiation, not a run error,
    # so it is one quiet line, and none at all for those endpoints.
    notify = getattr(self._ui, "print_notice", None)
    if (
        self.config.provider in MANUAL_MODEL_PROVIDERS
        or is_custom_provider(self.config.provider)
        or not callable(notify)
    ):
        return
    notify(
        "The model did not accept this reasoning level; the request went without it. / "
        "Модель не приняла этот уровень размышлений, запрос ушёл без него."
    )


# (provider, model) -> the provider has already rejected a reasoning-control
# kwarg once this process. This only stops resending the same rejected kwarg
# on every remaining step of a run; the warning's own de-dup is separate (see
# `_warn_reasoning_unsupported`) and resets every run.
_REASONING_UNSUPPORTED: set[tuple[str, str]] = set()


# (provider, model) -> the form of thinking Anthropic accepted after it rejected
# the one guessed from the model name. Remembered like the native-tools probe, so
# a model the name list does not know costs one extra request per process.
_ANTHROPIC_THINKING_STYLE: dict[tuple[str, str], str] = {}


def _send_completion(self, request: dict[str, Any]):
    request = dict(request)
    protocol = request.pop(WIRE_KEY, None) or wire_protocol(self, str(request.get("model", "")))
    model = str(request.get("model", ""))
    # A side call names its kind and is counted here; the others report their own calls.
    kind = request.pop(USAGE_KIND_KEY, None) or getattr(self, "usage_kind", None)
    asked_for_usage = bool(kind) and bool(request.get("stream")) and "stream_options" not in request
    if asked_for_usage:
        request["stream_options"] = {"include_usage": True}
    request_id = trajectory.note_request(self, request)
    if self.config.provider == CLAUDE_AGENT_PROVIDER:
        # Helpers and the parent share a client, even when their prompts happen to match.
        request["kvist_session_id"] = _request_session_id(self, {USAGE_KIND_KEY: kind})
    started = time.monotonic()
    try:
        response = _submit(self, request, protocol)
    except Exception as error:
        trajectory.note_request_error(self, model, error)
        if not asked_for_usage or "stream_options" not in str(error):
            raise
        # A gateway without the option still answers; the count is then a local estimate.
        del request["stream_options"]
        response = _submit(self, request, protocol)

    def note(usage: Any) -> None:
        counts = _answer_usage(usage)
        if counts is not None:
            trajectory.note_usage(self, request_id, model, counts, time.monotonic() - started)

    def report(usage: Any, text: str) -> None:
        note(usage)
        report_usage(self, kind, model, request["messages"], usage=usage, text=text,
                     seconds=time.monotonic() - started)

    if request.get("stream"):
        return MeteredStream(response, report) if kind else response
    usage = getattr(response, "usage", None)
    if kind:
        report(usage, _answer_text(response))
    else:
        note(usage)
    return response


def _submit(self, request: dict[str, Any], protocol: str):
    # The ChatGPT client translates the level itself; an API key needs the background transport.
    if request.get("reasoning_effort") == PERSISTENT and self.config.provider != "chatgpt":
        from kernel.providers.openai_persistent import create_persistent
        return create_persistent(self.client, request)
    if protocol == RESPONSES:
        return responses_wire.create(self.client, request)
    return self.client.chat.completions.create(**request)


def _answer_text(response: Any) -> str:
    """What a whole answer wrote, for the count of a provider that sent none."""
    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    parts = (getattr(message, "reasoning_content", None), getattr(message, "content", None))
    return "".join(part for part in parts if isinstance(part, str))


def _answer_usage(usage: Any) -> dict[str, Any] | None:
    """A provider's usage block as a trajectory keeps it; None when it counted nothing."""
    input_tokens, cache_read, cache_write = _prompt_usage(usage)
    output_tokens = _usage_token_count(usage, "completion_tokens")
    if input_tokens is None and output_tokens is None:
        return None
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write, "source": "provider"}


def _retry_other_thinking_style(self, request_kwargs: dict[str, Any], key: tuple[str, str]):
    """Resend with the other form of thinking; ``None`` when that is rejected too.

    A rejection that is not about reasoning propagates: it is not this step's
    business, and the caller's own error handling must see it.
    """
    style = other_thinking_style(key[1])
    self._ui.debug_print(f"[reasoning] retrying with {style} thinking")
    try:
        response = _send_completion(self, {**request_kwargs, THINKING_STYLE_KEY: style})
    except Exception as error:
        if not is_reasoning_error(error):
            raise
        _record_reasoning_rejection(self, error, key)
        return None
    _ANTHROPIC_THINKING_STYLE[key] = style
    return response


def _retry_with_xhigh(self, request_kwargs: dict[str, Any], key: tuple[str, str]):
    """Resend a refused ``max`` as ``xhigh``; ``None`` when ``xhigh`` is refused too.

    A rejection that is not about reasoning propagates: it is not this step's
    business, and the caller's own error handling must see it.
    """
    self._ui.debug_print("[reasoning] retrying with 'xhigh' instead of 'max'")
    try:
        return _send_completion(self, {**request_kwargs, "reasoning_effort": "xhigh"})
    except Exception as error:
        if not is_reasoning_error(error):
            raise
        _record_reasoning_rejection(self, error, key)
        return None


def _request_session_id(self, request_kwargs: dict[str, Any]) -> str:
    """The conversation a request belongs to: the agent's own, or that of its kind of side call."""
    kind = request_kwargs.get(USAGE_KIND_KEY)
    if kind is None or kind in OWN_USAGE_KINDS:
        return self.llm_session_id
    return side_session_id(self.llm_session_id, kind)


def _asking_part(self, request_kwargs: dict[str, Any]) -> str:
    """Which part of Kvist makes the request, as its headers name it."""
    kind = request_kwargs.get(USAGE_KIND_KEY) or getattr(self, "usage_kind", None)
    if kind is not None and kind not in OWN_USAGE_KINDS:
        return kind
    return "helper" if getattr(self, "is_helper", False) is True else "main"


def _retry_with_demanded_header(self, request_kwargs: dict[str, Any], error: Exception):
    """Resend once with the conversation-id header a gateway says is missing, and remember it for this provider.

    ``None`` when the refusal names no such header, or the header was already sent and refused anyway. A
    second refusal propagates and nothing is remembered: the header was not what the gateway wanted.
    """
    name = demanded_session_header(error)
    if name is None or not takes_request_headers(self.config.provider):
        return None
    sent = request_kwargs.get("extra_headers") or {}
    if any(known.lower() == name for known in sent):
        return None
    self._ui.debug_print(f"[headers] the gateway asked for {name}; retrying with it")
    response = _send_completion(
        self, {**request_kwargs, "extra_headers": {**sent, name: _request_session_id(self, request_kwargs)}}
    )
    notify = getattr(self._ui, "print_notice", None)
    try:
        set_header(self.config.provider, name, SESSION_PLACEHOLDER)
    except RuntimeError as save_error:
        if callable(notify):
            notify(f"The gateway needs {name} and the request went through, but it could not be saved: {save_error} / "
                   f"Шлюзу нужен {name}, запрос прошёл, но сохранить не удалось: {save_error}")
        return response
    if callable(notify):
        notify(f"The gateway asked for {name}: sent it and saved it for {self.config.provider} (see /headers). / "
               f"Шлюз потребовал {name}: отправила и сохранила для {self.config.provider} (см. /headers).")
    return response


def _create_completion_with_reasoning_fallback(self, request_kwargs: dict[str, Any]):
    """Create a completion; on a reasoning-control rejection, warn and retry
    once without any reasoning kwargs. Other errors propagate unchanged.

    A request asking for "max" is retried with "xhigh" when the model rejects
    it, before the effort is dropped, because not every model accepts "max".
    Anthropic instead gets one more step with the other form of thinking
    (adaptive instead of a token budget or the reverse), because the form is
    guessed from the model name and a new model is a guess that can be wrong.
    Effort is only dropped when the fallbacks are refused too.
    """
    headers = request_session_headers(
        self.config.provider, _request_session_id(self, request_kwargs), _asking_part(self, request_kwargs)
    )
    if headers and "extra_headers" not in request_kwargs:
        request_kwargs = {**request_kwargs, "extra_headers": headers}
    stripped = strip_reasoning_kwargs(request_kwargs)
    key = (self.config.provider, str(request_kwargs.get("model", "")))
    if stripped != request_kwargs and key in _REASONING_UNSUPPORTED:
        _warn_reasoning_unsupported(self, key)
        return _send_completion(self, stripped)
    anthropic = "reasoning_effort" in request_kwargs and uses_anthropic_protocol(self.config.provider)
    if anthropic and key in _ANTHROPIC_THINKING_STYLE:
        request_kwargs = {**request_kwargs, THINKING_STYLE_KEY: _ANTHROPIC_THINKING_STYLE[key]}
    try:
        return _send_completion(self, request_kwargs)
    except Exception as error:
        repaired = _retry_with_demanded_header(self, request_kwargs, error)
        if repaired is not None:
            return repaired
        if not is_reasoning_error(error):
            raise
        _record_reasoning_rejection(self, error, key)
        if anthropic and THINKING_STYLE_KEY not in request_kwargs:
            response = _retry_other_thinking_style(self, request_kwargs, key)
            if response is not None:
                return response
        elif not anthropic and request_kwargs.get("reasoning_effort") == "max":
            response = _retry_with_xhigh(self, request_kwargs, key)
            if response is not None:
                return response
        _REASONING_UNSUPPORTED.add(key)
        _warn_reasoning_unsupported(self, key)
        return _send_completion(self, stripped)


def _warn_json_mode_dropped(self, error: Exception | None, key: tuple[str, str]) -> None:
    """Surface that native JSON mode was dropped, once per (provider, model) per run.

    Same contract as `_warn_reasoning_unsupported` and for the same reason: a
    run that quietly lost its format guarantee spends its early steps paying
    for answers the parser throws away — but once the run has noticed, saying
    it again on every remaining step is noise, not information.
    """
    warned = getattr(getattr(self, "_state", None), "warned_json_mode_unsupported", None)
    if warned is not None:
        if key in warned:
            if error is not None:
                self._ui.debug_print(f"[json_mode] dropped after: {redact_text(str(error))}")
            return
        warned.add(key)
    message = (
        f"Provider rejected JSON mode for '{self.config.provider}' — retrying "
        "without it. Responses are no longer format-constrained this run."
    )
    printer = getattr(self._ui, "print_error", None)
    if callable(printer):
        printer(message)
    if error is not None:
        self._ui.debug_print(f"[json_mode] dropped after: {redact_text(str(error))}")


# (provider, model) -> the provider has already rejected response_format
# once this process. This only stops resending the same rejected kwarg on
# every remaining step of a run; the warning's own de-dup is separate (see
# `_warn_json_mode_dropped`) and resets every run.
_JSON_MODE_UNSUPPORTED: set[tuple[str, str]] = set()

# (provider, endpoint, model) -> the API its requests go to.
_PROTOCOLS: dict[tuple[str, str, str], str] = {}
# (provider, model) pairs that refused a tool added mid-conversation.
_LATE_TOOLS_REFUSED: set[tuple[str, str]] = set()


def _create_json_completion(
    self,
    model: str,
    messages: list[ChatCompletionMessageParam],
    stream: bool = False,
    json_mode: bool = True,
    long_run: bool = False,
):
    safe_messages = redact_value(messages)
    assert isinstance(safe_messages, list)
    request_kwargs: dict[str, Any] = {
        "model": model,
        "messages": safe_messages,
        "timeout": self.config.api_timeout,
    }
    json_mode_key = (self.config.provider, model)
    wants_json_mode = json_mode and provider_supports_json_mode(self.config.provider)
    known_unsupported = wants_json_mode and json_mode_key in _JSON_MODE_UNSUPPORTED
    if wants_json_mode and not known_unsupported:
        request_kwargs["response_format"] = {"type": "json_object"}
    if stream:
        request_kwargs["stream"] = True
        request_kwargs["stream_options"] = {"include_usage": True}
    merge_reasoning_kwargs(
        request_kwargs, self.config.provider, self.config.reasoning_effort, long_run=long_run
    )

    first_error: Exception | None = None
    if not known_unsupported:
        try:
            return _create_completion_with_reasoning_fallback(self, request_kwargs)
        except Exception as error:
            if not _supports_plain_json_fallback(error):
                raise
            first_error = error

    # Losing JSON mode is what lets a reasoning model answer with prose the
    # parser then rejects, so the user pays for the same content twice. Drop
    # only the parameter that was refused before giving up the rest. A known
    # rejection from an earlier step skips straight here without repeating it
    # — but still falls through to the fallback tier below on a further
    # failure, same as a fresh rejection.
    if known_unsupported or "response_format" in request_kwargs:
        _JSON_MODE_UNSUPPORTED.add(json_mode_key)
        narrowed = {k: v for k, v in request_kwargs.items() if k != "response_format"}
        _warn_json_mode_dropped(self, first_error, json_mode_key)
        try:
            return _create_completion_with_reasoning_fallback(self, narrowed)
        except Exception as error:
            if not _supports_plain_json_fallback(error):
                raise

    fallback_kwargs: dict[str, Any] = {
        "model": model,
        "messages": safe_messages,
    }
    if stream:
        fallback_kwargs["stream"] = True
    return _send_completion(self, fallback_kwargs)


def _keep_tiktoken_cache_in_config() -> None:
    # tiktoken downloads its rank table on first use and caches it in the
    # system temp folder, which a reboot clears: the first request after
    # every boot waited seconds on the network. The config folder keeps it.
    os.environ.setdefault(
        "TIKTOKEN_CACHE_DIR", str(get_user_config_path().parent / "cache" / "tiktoken")
    )


def init_tiktoken_encoding():
    if tiktoken is None:
        return None
    _keep_tiktoken_cache_in_config()
    try:
        return tiktoken.encoding_for_model("gpt-4o")
    except Exception:
        try:
            return tiktoken.get_encoding("cl100k_base")
        except Exception:
            return None


def warm_token_encoding(self) -> None:
    """Start loading the tokenizer in the background, once per agent.

    Loading reads tens of MiB (or downloads them), which used to sit between
    the person's message and the model request. Counting estimates until the
    load lands instead of waiting for it.
    """
    if self._encoding_loader is not None:
        return

    def load() -> None:
        self._encoding = self._init_tiktoken_encoding()

    # Set here, on the caller's thread: changing the environment while
    # another thread spawns a process is not safe.
    _keep_tiktoken_cache_in_config()
    self._encoding_loader = threading.Thread(target=load, name="kvist-token-encoding", daemon=True)
    self._encoding_loader.start()


def count_tokens(self, text: str) -> int:
    encoding = self._encoding
    if encoding is _TOKEN_ENCODING_UNINITIALIZED:
        self._warm_token_encoding()
        encoding = None
    if encoding is None:
        return len(text) // 4
    if len(text) < _MEMO_MIN_CHARS:
        return len(encoding.encode(text, disallowed_special=()))
    memo = getattr(self, "_token_memo", None)
    if memo is None:
        memo = self._token_memo = _TokenMemo()
    tokens = memo.get(text)
    if tokens is None:
        tokens = len(encoding.encode(text, disallowed_special=()))
        memo.put(text, tokens)
    return tokens


def trim_prompt_to_token_limit(self, system_prompt: str, user_prompt: str) -> str:
    """Trim *user_prompt* to fit within the provider token budget.

    Instead of blindly chopping the middle of the prompt (which can discard
    critical context like verification evidence or completion blockers), this
    implementation parses the prompt into logical sections, assigns each a
    priority tier, and trims or drops sections from the lowest tier upward.

    Priority tiers (see ``agent_context.SECTION_PRIORITIES``):
      0 – critical (never touched)
      1 – high     (truncated to ~50% when space is tight)
      2 – medium   (truncated to ~30% when space is tight)
      3 – low      (dropped first, truncated to ~20% if kept)
    """
    max_tokens = context_token_limit(self)
    system_tokens = self._count_tokens(system_prompt)
    prompt_tokens = self._count_tokens(user_prompt)

    if system_tokens + prompt_tokens <= max_tokens:
        return user_prompt

    available = max_tokens - system_tokens
    if available < 600:
        available = 600

    # ── Parse into sections ──────────────────────────────────────────
    sections = split_prompt_into_sections(user_prompt)
    if not sections or (len(sections) == 1 and not sections[0][0]):
        # Fallback: single blob with no recognisable headers.
        # Use simple proportional truncation from the end (still beats middle-chop).
        ratio = available / max(prompt_tokens, 1)
        target_chars = max(400, int(len(user_prompt) * ratio * 0.90))
        if target_chars < len(user_prompt):
            trimmed = user_prompt[:target_chars] + "\n[... truncated]"
        else:
            trimmed = user_prompt
        self._ui.debug_print(
            f"Prompt trimmed (fallback): sys={system_tokens}, user={prompt_tokens} "
            f"-> available {available} (limit {max_tokens})"
        )
        return trimmed + "\n\n[CONTEXT TRIMMED BY PRIORITY]"

    # ── Token-count each section ──────────────────────────────────────
    section_tokens: list[int] = []
    for _header, text, _priority in sections:
        section_tokens.append(self._count_tokens(text))

    total_user_tokens = sum(section_tokens)

    # ── Helper: rebuild final prompt from current section list ────────
    def rebuild(secs: list[tuple[str, str, int]], stoks: list[int]) -> str:
        parts: list[str] = []
        for (_h, text, _p), tok in zip(secs, stoks):
            if text is not None and tok > 0:
                parts.append(text)
        return "\n".join(parts)

    # ── Tier 3: drop low-priority sections entirely ───────────────────
    if total_user_tokens > available:
        for i, (_header, text, priority) in enumerate(sections):
            if priority != 3:
                continue
            if text is None:
                continue
            total_user_tokens -= section_tokens[i]
            section_tokens[i] = 0
            sections[i] = (_header, None, priority)
            if total_user_tokens <= available:
                break

    # ── Tier 2: truncate medium-priority sections ─────────────────────
    if total_user_tokens > available:
        for i, (header, text, priority) in enumerate(sections):
            if priority != 2:
                continue
            if text is None:
                continue
            # Keep ~30% of the original token budget for this section
            target_tok = max(60, int(section_tokens[i] * 0.30))
            truncated = _truncate_section_text(text, target_tok, self._count_tokens)
            sections[i] = (header, truncated, priority)
            new_tok = self._count_tokens(truncated)
            total_user_tokens = total_user_tokens - section_tokens[i] + new_tok
            section_tokens[i] = new_tok
            if total_user_tokens <= available:
                break

    # ── Tier 1: truncate high-priority sections (keep ~50%) ───────────
    if total_user_tokens > available:
        for i, (header, text, priority) in enumerate(sections):
            if priority != 1:
                continue
            if text is None:
                continue
            target_tok = max(100, int(section_tokens[i] * 0.50))
            truncated = _truncate_section_text(text, target_tok, self._count_tokens)
            sections[i] = (header, truncated, priority)
            new_tok = self._count_tokens(truncated)
            total_user_tokens = total_user_tokens - section_tokens[i] + new_tok
            section_tokens[i] = new_tok
            if total_user_tokens <= available:
                break

    # ── Tier 2 aggressive: if still over, squeeze medium sections harder ──
    if total_user_tokens > available:
        for i, (header, text, priority) in enumerate(sections):
            if priority != 2:
                continue
            if text is None:
                continue
            target_tok = max(40, int(section_tokens[i] * 0.15))
            truncated = _truncate_section_text(text, target_tok, self._count_tokens)
            sections[i] = (header, truncated, priority)
            new_tok = self._count_tokens(truncated)
            total_user_tokens = total_user_tokens - section_tokens[i] + new_tok
            section_tokens[i] = new_tok
            if total_user_tokens <= available:
                break

    # ── Last resort: proportional cut across ALL remaining sections ───
    if total_user_tokens > available:
        ratio = available / max(total_user_tokens, 1)
        for i, (header, text, priority) in enumerate(sections):
            if text is None or section_tokens[i] <= 0:
                continue
            target_tok = max(50, int(section_tokens[i] * ratio * 0.90))
            truncated = _truncate_section_text(text, target_tok, self._count_tokens)
            sections[i] = (header, truncated, priority)
            section_tokens[i] = self._count_tokens(truncated)

    trimmed = rebuild(sections, section_tokens)
    if not trimmed:
        trimmed = user_prompt[:max(400, available * 4)]

    trimmed += "\n\n[CONTEXT TRIMMED BY PRIORITY]"

    # Priority-0 sections are never trimmed and section targets are per-section,
    # so the tiers alone cannot promise the total fits. A request over the real
    # limit is refused outright, so a degraded prompt beats a hard 400.
    if self._count_tokens(trimmed) > available:
        trimmed = _truncate_section_text(trimmed, available, self._count_tokens)

    kept_count = sum(1 for t in section_tokens if t > 0)
    self._ui.debug_print(
        f"Prompt trimmed: sys={system_tokens}, user={prompt_tokens} "
        f"-> {sum(section_tokens)} tokens in {kept_count}/{len(sections)} sections "
        f"(limit {max_tokens}, available {available})"
    )
    return trimmed


def trim_chat_messages_to_token_limit(
    self,
    messages: list[ChatCompletionMessageParam],
) -> list[ChatCompletionMessageParam]:
    """Keep a chat request inside the active model's prompt budget.

    This used to run for FreeFlow only, so on every other provider the chat
    history was bounded by message *count* alone — five turns, however large.
    The budget is now the same per-model one the action loop uses, so a long
    conversation is cut when it actually gets long.

    Every retained/truncated message is rebuilt with ``{**message, ...}``, so
    sibling keys such as ``reasoning_content`` survive — a reasoning provider
    that ever reaches this path must still get that field back verbatim.
    """
    max_tokens = context_token_limit(self)
    normalized = [
        message for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), str)
    ]
    total_tokens = sum(self._count_tokens(message["content"]) for message in normalized)
    if total_tokens <= max_tokens:
        return normalized

    def truncate_content(text: str, token_budget: int) -> str:
        marker = "\n[... context trimmed ...]\n"
        if token_budget <= self._count_tokens(marker):
            return ""

        low = 0
        high = len(text)
        while low < high:
            kept_chars = (low + high + 1) // 2
            head_chars = kept_chars // 2
            candidate = text[:head_chars] + marker + text[-(kept_chars - head_chars):]
            if self._count_tokens(candidate) <= token_budget:
                low = kept_chars
            else:
                high = kept_chars - 1

        head_chars = low // 2
        return text[:head_chars] + marker + text[-(low - head_chars):]

    system = normalized[:1] if normalized and normalized[0].get("role") == "system" else []
    tail = normalized[1:] if system else normalized
    if system:
        system_budget = max_tokens - 600
        if self._count_tokens(system[0]["content"]) > system_budget:
            system = [{**system[0], "content": truncate_content(system[0]["content"], system_budget)}]
    system_tokens = sum(self._count_tokens(message["content"]) for message in system)
    available = max_tokens - system_tokens

    kept_reversed: list[ChatCompletionMessageParam] = []
    used = 0
    for message in reversed(tail):
        tokens = self._count_tokens(message["content"])
        if used + tokens <= available:
            kept_reversed.append(message)
            used += tokens
            continue
        remaining = available - used
        if remaining > 0:
            content = truncate_content(message["content"], remaining)
            if content:
                kept_reversed.append({**message, "content": content})
        break

    trimmed = system + list(reversed(kept_reversed))
    self._ui.debug_print(
        f"Chat history trimmed: {total_tokens} -> "
        f"{sum(self._count_tokens(message['content']) for message in trimmed)} tokens "
        f"(limit {max_tokens})"
    )
    return trimmed


_TRUNCATION_MARKER = "\n[... truncated]"


def _truncate_section_text(text: str, target_tokens: int, count_tokens) -> str:
    """Truncate *text* from the end so it really fits within *target_tokens*.

    Measured with the caller's tokenizer rather than a chars-per-token guess.
    The old fixed ratio of 4 assumed prose; source code runs closer to two
    characters per token, so a code-heavy section was left several times over
    its target — and source code is most of what Kvist puts in a prompt.

    Keeping a prefix keeps the section header, which is always the first line.
    """
    if not text or target_tokens <= 0:
        return ""
    if count_tokens(text) <= target_tokens:
        return text

    budget = target_tokens - count_tokens(_TRUNCATION_MARKER)
    if budget <= 0:
        return ""

    low, high = 0, len(text)
    while low < high:
        kept = (low + high + 1) // 2
        if count_tokens(text[:kept]) <= budget:
            low = kept
        else:
            high = kept - 1

    # Prefer a line boundary, but never at the cost of the header line.
    boundary = text.rfind("\n", 0, low)
    if boundary > text.find("\n"):
        low = boundary

    return text[:low] + _TRUNCATION_MARKER


# Failures in a row before a run moves to the smart model. The move is paid for twice: the smart model
# costs more per token, and its prompt cache is its own, so the whole conversation is written again at
# its price. One failed command is ordinary work, not a sign that the fast model cannot do the task.
_ESCALATE_AFTER = 3


def prefer_smart_model(self) -> bool:
    # An action nobody approved failed for a reason a stronger model would not change.
    refused = self._state.refusals_in_a_row
    return (
        self._state.consecutive_errors - refused >= _ESCALATE_AFTER
        or self._state.stagnation_count - refused >= _ESCALATE_AFTER
        or self._state.parse_errors >= _ESCALATE_AFTER
    )


def _supports_plain_json_fallback(error: Exception) -> bool:
    message = str(error).casefold()
    markers = (
        "response_format",
        "json_object",
        "unsupported",
        "not supported",
        "unknown parameter",
        "extra inputs are not permitted",
    )
    return any(marker in message for marker in markers)


# A prompt the provider refused as too large. Kvist sizes models from a static
# table plus name rules (context_budget.py) while the catalog itself is
# discovered live, so this is the signal that sizes a model Kvist guessed wrong.
_CONTEXT_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "input tokens exceed",
    "prompt is too long",
    "reduce the length of the messages",
    "exceeds the context window",
    "context window exceeded",
)

# A rate limit is also "about tokens" and is phrased alarmingly close to an
# overflow, but it is transient and the cure is the opposite one: wait, do not
# shrink. Mistaking it for an overflow both cripples the model's budget for the
# rest of the session and skips the backoff sleep, hammering the provider.
_RATE_LIMIT_MARKERS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "tokens per min",
    "quota",
    "retry after",
    "try again in",
)


def is_context_overflow_error(error: Exception) -> bool:
    """Whether the provider rejected the request for prompt size alone."""
    message = str(error).casefold()
    if any(marker in message for marker in _RATE_LIMIT_MARKERS):
        return False
    return any(marker in message for marker in _CONTEXT_OVERFLOW_MARKERS)


# Anything further off than a day is reported, not slept through: the person decides what to do with that.
_USAGE_WAIT_CAP_SECONDS = 24 * 3600
# The server's clock and ours differ a little: asking at the exact second gets refused again.
_USAGE_WAIT_MARGIN_SECONDS = 30


def _duration_text(seconds: float, ru: bool) -> str:
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    h, m = ("ч", "мин") if ru else ("h", "min")
    return f"{hours} {h} {minutes} {m}" if hours and minutes else f"{hours} {h}" if hours else f"{minutes} {m}"


def _usage_wait_agreed(self, error: UsageLimitReached, seconds: float, ru: bool) -> bool:
    """A spent weekly allowance is a long stop, so it is the person's call; the five-hour one is not."""
    if not error.is_weekly:
        return True
    ask = getattr(self._ui, "ask_choice", None)
    if ask is None:
        return False
    wait = _duration_text(seconds, ru)
    if ru:
        title = f"Недельный лимит подписки ChatGPT потрачен целиком. Он сбросится через {wait}. Подождать и продолжить автоматически?"
        options = [("wait", f"подождать {wait}"), ("stop", "остановиться, продолжу с другим провайдером")]
    else:
        title = f"The weekly ChatGPT plan limit is fully spent. It resets in {wait}. Wait and carry on automatically?"
        options = [("wait", f"wait {wait}"), ("stop", "stop, I will carry on with another provider")]
    return ask(title, options) == "wait"


def wait_out_usage_limit(self, error: Exception) -> bool:
    """Sleep until a spent plan allowance returns; False when the error is not a wait worth taking."""
    if not isinstance(error, UsageLimitReached) or error.resets_in is None:
        return False
    if error.resets_in > _USAGE_WAIT_CAP_SECONDS:
        return False
    seconds = error.resets_in + _USAGE_WAIT_MARGIN_SECONDS
    ru = self._state.response_language == "ru"
    if not _usage_wait_agreed(self, error, seconds, ru):
        return False
    resume_at = time.strftime("%H:%M", time.localtime(time.time() + seconds))
    wait = _duration_text(seconds, ru)
    message = (
        f"Закончились лимиты подписки ChatGPT. Автопродление в {resume_at} (через {wait}), когда лимит сбросится. "
        "Чтобы продолжить с другим провайдером, нажмите Escape и введите команду /provider."
        if ru
        else f"The ChatGPT plan limit is spent. Automatic resume at {resume_at} (in {wait}), when it resets. "
        "To carry on with another provider instead, press Escape and enter the /provider command."
    )
    # print_notice is a toast and only some screens have it; this one has to stay up for hours.
    self._ui.print_result(message)
    if self._cancel_event.wait(seconds):
        raise RunCancelled
    return True


def _should_retry_model_error(error: Exception) -> bool:
    if as_safety_stop(error) is not None:
        return False
    message = str(error).casefold()

    # Never retry these errors
    no_retry_markers = (
        # Non-transient configuration/model errors — retrying never helps.
        "no healthy backend available",
        "unsupported value",
        "does not support",
        "invalid api key",
        "authentication",
        "unauthorized",
        "does not exist",
        "not found",
        # A sign-in that was refused or is missing stays that way between retries
        # (ChatGPTAuthError: with max_retries=10 the person waited minutes for it).
        "sign in again",
        "continue with chatgpt first",
        "continue with claude first",
        # A spent subscription allowance returns only when its window resets.
        "plan usage",
        # An empty account stays empty between retries.
        "insufficient balance",
        "insufficient credit",
        "payment required",
        "error code: 402",
        # OmniRoute-specific non-retryable errors
        "bad_request",
        "invalid_request_error",
        "improperly formed",
        # Malformed API response — retrying won't fix empty choices or missing message
        "no choices",
        "malformed response",
        "missing message",
    )

    if any(marker in message for marker in no_retry_markers):
        return False

    # Check specific exception types
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError, openai.BadRequestError)):
        return False

    # Retry transient errors
    return True


def sanitize_error_message(message: str) -> str:
    """Mask secrets (API keys, tokens, auth headers) from error messages."""
    return redact_text(message)


# ── safe response extraction ────────────────────────────────────────────────────

def safe_extract_completion_content(
    response: Any,
    provider: str | None = None,
    model: str | None = None,
) -> str:
    """Safely extract message content from a non-streaming chat completion response.

    Handles malformed API responses: empty choices list, missing message attribute,
    or empty content. Raises a descriptive RuntimeError instead of IndexError
    so the error message includes provider/model context.

    Returns:
        str: Message content string (may be empty string if the model returned
             empty content — callers should check with ``if not content``).

    Raises:
        RuntimeError: If choices is empty or the message is missing.
    """
    ctx_parts: list[str] = []
    if provider:
        ctx_parts.append(f"provider={provider}")
    if model:
        ctx_parts.append(f"model={model}")
    ctx = f" ({', '.join(ctx_parts)})" if ctx_parts else ""

    choices = getattr(response, "choices", None)
    if not choices:
        raise RuntimeError(
            f"Model returned an empty response — no choices in completion{ctx}"
        )

    choice = choices[0]
    message = getattr(choice, "message", None)
    if message is None:
        raise RuntimeError(
            f"Model returned a malformed response — choice is missing message{ctx}"
        )

    content = getattr(message, "content", None)
    if content is None:
        return ""
    return content


def _completion_reasoning(response: Any) -> str:
    """The reasoning a non-streaming completion carried beside its content, or ""."""
    choices = getattr(response, "choices", None) or []
    return safe_extract_reasoning_delta(getattr(choices[0], "message", None)) if choices else ""


def safe_extract_stream_delta(chunk: Any) -> Any | None:
    """Safely extract delta from a streaming chunk.

    Returns the delta object if present, or None if the chunk has no choices
    (e.g. a final usage-only chunk).
    """
    choices = getattr(chunk, "choices", None)
    if not choices:
        return None
    return getattr(choices[0], "delta", None)


def safe_extract_reasoning_delta(delta: Any) -> str:
    """Extract a reasoning-token fragment from a stream delta, or "".

    Providers expose thinking on different fields: ``reasoning`` (OpenRouter)
    or ``reasoning_content`` (Moonshot/Kimi, DeepSeek). Both object and dict
    delta shapes are handled; a model that does not think yields "".
    """
    if delta is None:
        return ""
    for field in ("reasoning", "reasoning_content"):
        if isinstance(delta, dict):
            value = delta.get(field)
        else:
            value = getattr(delta, field, None)
        if isinstance(value, str) and value:
            return value
    return ""


def append_reasoning_delta(chunks: list[str], text: str) -> None:
    """Add a reasoning fragment, keeping reasoning-summary parts apart.

    GPT reasoning summaries arrive one ``**Heading**`` part per delta with no
    separator, so a plain join fuses them into ``**A****B**``, which no
    markdown renderer can read. Adjacent bold markers never occur inside one
    part, so that boundary is where a part ends.
    """
    if chunks and chunks[-1].endswith("**") and text.startswith("**"):
        chunks.append("\n\n")
    chunks.append(text)
