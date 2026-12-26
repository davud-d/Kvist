# -*- coding: utf-8 -*-
from __future__ import annotations

"""Cross-provider reasoning-effort control.

Kvist exposes one global knob (``/effort``) on a fixed seven-level scale.  Every
provider names and slices "how hard should the model think" differently, so this
module owns the translation from the Kvist scale to whatever the active provider
actually accepts, plus the human-readable advisory shown when a level does not
map cleanly.

The Kvist scale, coarsest first:

    false  — do not reason at all (or the provider's lowest possible setting)
    low
    medium
    high
    xhigh
    max    — reason as much as the provider allows
    persistent — long unattended work on GPT-6.3 Astra. Only the work loop asks
             for it; everywhere else it means "max". An API key gets OpenAI's
             persistent reasoning (up to 24h per request); a ChatGPT plan gets
             what Codex sends for its level of the same name.

Only OpenAI-SDK-backed providers receive kwargs from here directly
(``reasoning_effort`` / ``extra_body``).  The Anthropic and FreeFlow wrapper
clients translate the neutral ``reasoning_effort`` marker themselves, because
they need to touch other request fields (``max_tokens``) while
doing it.
"""

import re
from collections.abc import Iterable
from typing import Any

from kernel.llm.catalog import CATALOG
from kernel.llm.llm_clients import (
    ANTHROPIC_PROVIDER,
    DEEPSEEK_PROVIDER,
    FREEFLOW_PROVIDER,
    KIMI_PROVIDER,
    OMNIROUTE_PROVIDER,
    OPENAI_PROVIDER,
    OPENCODE_GO_PROVIDER,
    OPENROUTER_PROVIDER,
    is_custom_provider,
    normalize_provider,
)

# The scale, its default and the one-line descriptions are catalog.json data.
EFFORT_LEVELS: tuple[str, ...] = tuple(CATALOG["effort"]["levels"])

DEFAULT_EFFORT: str = CATALOG["effort"]["default"]

EFFORT_DESCRIPTIONS: dict[str, str] = CATALOG["effort"]["descriptions"]


def normalize_effort(value: str | None) -> str:
    """Coerce ``value`` to a valid level, falling back to the default."""
    candidate = str(value or "").strip().casefold()
    if candidate in EFFORT_LEVELS:
        return candidate
    return DEFAULT_EFFORT


PERSISTENT = "persistent"

# Exactly the models OpenAI documents it for; -mini/-nano siblings are not them.
_PERSISTENT_MODEL_RE = re.compile(r"gpt-6\.3-astra(?!-(?:mini|nano))", re.IGNORECASE)
# Astra rejects "minimal" and "none", so "false" maps to "low".
_ASTRA_RE = re.compile(r"gpt-6(?:\.\d+)?-astra(?!-(?:mini|nano))", re.IGNORECASE)


def supports_persistent(provider: str, model: str) -> bool:
    """The level needs OpenAI itself (an API key or a ChatGPT plan) and an Astra that has it."""
    return normalize_provider(provider) in (OPENAI_PROVIDER, "chatgpt") and bool(_PERSISTENT_MODEL_RE.match(model))


# ── Kvist level → provider-native value ──────────────────────────────────────

# OpenAI Chat Completions: none|minimal|low|medium|high|xhigh|max, subset per
# model. "none" is rejected by several models, so "false" maps to the always-safe
# "minimal". "max" is sent as-is; a model that rejects it is retried with "xhigh"
# by the caller.
_OPENAI_SCALE: dict[str, str] = {
    "false": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

# OpenRouter's unified `reasoning.effort`: near 1:1 with the Kvist scale.
_OPENROUTER_SCALE: dict[str, str] = {
    "false": "none",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

# DeepSeek V4 accepts low/high/max.  Kvist's intermediate levels are folded to
# the nearest supported value; "false" is represented by disabling thinking.
_DEEPSEEK_SCALE: dict[str, str] = {
    "low": "low",
    "medium": "high",
    "high": "high",
    "xhigh": "high",
    "max": "max",
}

# Kimi Code accepts low/high/max. Its K3.1 Pro models reject thinking-off,
# so Kvist's "false" means the cheapest supported thinking, not a model change.
_KIMI_SCALE: dict[str, str] = {
    "false": "low",
    "low": "low",
    "medium": "high",
    "high": "high",
    "xhigh": "max",
    "max": "max",
}

# Groq (FreeFlow backend), gpt-oss models only. Qwen models reject everything but
# none/default and are caught by the runtime fallback.
_GROQ_SCALE: dict[str, str] = {
    "false": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "high",
}

# Anthropic extended-thinking token budgets.
_ANTHROPIC_BUDGET: dict[str, int] = {
    "low": 1024,
    "medium": 4096,
    "high": 8192,
    "xhigh": 16000,
    "max": 24000,
}

# Only the older Claude models still take the legacy ``thinking: {type:
# "enabled", budget_tokens}`` block: Claude 3.x and 4.0-4.5 (haiku 4.5 included),
# plus the opus/sonnet lines before 4.6. Every other Claude model, a name Kvist
# has never seen included, wants adaptive thinking plus ``output_config.effort``
# and rejects the legacy block. The list of what is old is closed and the list of
# what is new keeps growing, so the old one is the one spelled out here.
_CLAUDE_NAME_RE = re.compile(r"claude|fable|mythos", re.IGNORECASE)
_CLAUDE_3_FIRST_RE = re.compile(r"claude[-.]3(?!\d)", re.IGNORECASE)
# "<family>-<major>[-<minor>]"; a dated id ("sonnet-4-20250514") has no minor, the
# date is more than two digits.
_FAMILY_VERSION_RE = re.compile(
    r"(?:haiku|sonnet|opus)[-.](\d+)(?:[-.](\d{1,2})(?!\d))?", re.IGNORECASE
)
_LAST_LEGACY_MINOR = 5
# The one Claude line whose thinking may be turned off: it is picked for speed on simple work.
_HAIKU_RE = re.compile(r"haiku", re.IGNORECASE)


def is_claude(model: str) -> bool:
    return _CLAUDE_NAME_RE.search(str(model or "").rsplit("/", 1)[-1]) is not None


def _keeps_thinking(model: str) -> bool:
    return is_claude(model) and _HAIKU_RE.search(model) is None


def anthropic_uses_adaptive_thinking(model: str) -> bool:
    """Return whether an Anthropic model requires adaptive thinking syntax.

    Gateway prefixes (``cc/``, ``anthropic/``) and cloud prefixes
    (``us.anthropic.``) do not matter: the search is over the whole model id.
    A model that is not a Claude at all, reached through an Anthropic-compatible
    gateway, keeps the legacy block it was always sent.
    """
    model_id = str(model or "").strip().rsplit("/", 1)[-1]
    if not _CLAUDE_NAME_RE.search(model_id):
        return False
    if _CLAUDE_3_FIRST_RE.search(model_id):
        return False
    version = _FAMILY_VERSION_RE.search(model_id)
    if version is None:
        return True
    major = int(version.group(1))
    minor = int(version.group(2) or 0)
    return (major, minor) > (4, _LAST_LEGACY_MINOR)


THINKING_STYLE_KEY = "thinking_style"
THINKING_ADAPTIVE = "adaptive"
THINKING_LEGACY = "legacy"


def anthropic_request_config(
    model: str, level: str, style: str | None = None
) -> dict[str, Any]:
    """Build Anthropic thinking/effort fields for a model and Kvist level.

    New Claude models expose effort through ``output_config`` and only accept
    adaptive thinking. Older models continue to use a bounded enabled block.
    ``style`` overrides the guess made from the model name: the name list cannot
    know a model that did not exist yet, so a rejection of the guess is answered
    by trying the other form (see ``other_thinking_style``).
    """
    normalized = normalize_effort(level)
    if normalized == PERSISTENT:
        normalized = "max"
    off = normalized == "false" and _HAIKU_RE.search(model) is not None
    # Every other Claude keeps thinking: without it these models write a tool call into the
    # visible text instead of emitting it. The turn succeeds, nothing runs, and no error is raised.
    effort = "low" if normalized == "false" else normalized
    adaptive = (
        anthropic_uses_adaptive_thinking(model)
        if style is None
        else style == THINKING_ADAPTIVE
    )
    if adaptive:
        # By default new models send their thinking back empty, and with it the notes they leave between calls.
        thinking = {"type": "disabled"} if off else {"type": "adaptive", "display": "summarized"}
        return {"thinking": thinking, "output_config": {"effort": effort}}
    if off:
        return {}
    return {"thinking": {"type": "enabled", "budget_tokens": _ANTHROPIC_BUDGET[effort]}}


def other_thinking_style(model: str, tried: str | None = None) -> str:
    """The form of thinking that ``tried`` (or the name-based guess) is not."""
    if tried is None:
        tried = (
            THINKING_ADAPTIVE
            if anthropic_uses_adaptive_thinking(model)
            else THINKING_LEGACY
        )
    return THINKING_LEGACY if tried == THINKING_ADAPTIVE else THINKING_ADAPTIVE


def _custom_provider_info(provider: str) -> dict[str, Any]:
    if not is_custom_provider(provider):
        return {}
    from kernel.llm.llm_clients import extract_custom_provider_name
    from kernel.config.user_config import get_custom_provider_by_name

    return get_custom_provider_by_name(extract_custom_provider_name(provider)) or {}


def _custom_protocol(provider: str) -> str:
    if not is_custom_provider(provider):
        return ""
    info = _custom_provider_info(provider)
    return str(info.get("protocol", "openai")).strip().casefold()


# Ollama's OpenAI endpoint keeps thinking on for "minimal" (it has no such
# level) and turns it off only for "none". Its default port or name in the URL
# is how a custom provider is recognized as Ollama.
_OLLAMA_URL_RE = re.compile(r"ollama|:11434(?!\d)", re.IGNORECASE)


def is_ollama_provider(provider: str) -> bool:
    """Whether a custom provider points at an Ollama server."""
    base_url = str(_custom_provider_info(provider).get("base_url", ""))
    return bool(_OLLAMA_URL_RE.search(base_url))


def uses_anthropic_protocol(provider: str) -> bool:
    """Whether the provider's client is the Anthropic-compatible wrapper."""
    normalized = normalize_provider(provider)
    if normalized == ANTHROPIC_PROVIDER:
        return True
    return _custom_protocol(normalized) == "anthropic"


def reasoning_request_kwargs(
    provider: str, level: str, model: str = "", *, long_run: bool = False
) -> dict[str, Any]:
    """OpenAI-style ``create()`` kwargs that request reasoning effort ``level``.

    Returns ``{}`` when nothing needs to be added.  The Anthropic and FreeFlow
    wrapper clients read the neutral ``reasoning_effort`` marker and translate it
    on their own, so for those providers this returns the Kvist level unchanged
    (FreeFlow) or the pre-mapped Groq value.
    """
    normalized_level = normalize_effort(level)
    normalized_provider = normalize_provider(provider)

    if normalized_level == PERSISTENT:
        if long_run and supports_persistent(normalized_provider, model):
            return {"reasoning_effort": PERSISTENT}
        normalized_level = "max"

    if normalized_provider in ("chatgpt", "claude-agent"):
        return {"reasoning_effort": "low" if normalized_level == "false" else normalized_level}

    if normalized_provider == KIMI_PROVIDER:
        return {"reasoning_effort": _KIMI_SCALE[normalized_level]}

    if uses_anthropic_protocol(normalized_provider):
        # Consumed by _AnthropicCompletionsNamespace; kept out of the OpenAI
        # namespace so it can never collide with a real Anthropic field.
        return {"reasoning_effort": normalized_level}

    if normalized_provider == FREEFLOW_PROVIDER:
        return {"reasoning_effort": _GROQ_SCALE[normalized_level]}

    if normalized_provider == OPENROUTER_PROVIDER:
        if normalized_level == "false" and _keeps_thinking(model):
            normalized_level = "low"
        return {
            "extra_body": {
                "reasoning": {"effort": _OPENROUTER_SCALE[normalized_level]}
            }
        }

    if normalized_provider == DEEPSEEK_PROVIDER:
        if normalized_level == "false":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        # DeepSeek's OpenAI-compatible Chat Completions endpoint expects the
        # thinking toggle alongside the effort control.  V4 defaults to
        # thinking today, but making it explicit keeps the request valid across
        # gateways and prevents ``reasoning_effort`` from being treated as an
        # unsupported standalone parameter.
        return {
            "reasoning_effort": _DEEPSEEK_SCALE[normalized_level],
            "extra_body": {"thinking": {"type": "enabled"}},
        }

    if normalized_level == "false" and is_ollama_provider(normalized_provider):
        return {"reasoning_effort": "none"}

    # OpenCode Go serves many vendors' models. Its DeepSeek ones keep thinking on "minimal" and stop on
    # "none" (seen live on deepseek-v4.1-flash, both APIs); the others are not known to accept "none".
    if (
        normalized_level == "false"
        and normalized_provider == OPENCODE_GO_PROVIDER
        and model.casefold().startswith("deepseek")
    ):
        return {"reasoning_effort": "none"}

    # openai, omniroute, and custom OpenAI-protocol providers.
    if _ASTRA_RE.match(model.rsplit("/", 1)[-1]) and normalized_level == "false":
        return {"reasoning_effort": "low"}
    if normalized_provider in (OPENAI_PROVIDER, OMNIROUTE_PROVIDER) or is_custom_provider(
        normalized_provider
    ):
        return {"reasoning_effort": _OPENAI_SCALE[normalized_level]}

    # Unknown provider: best effort, OpenAI-style.
    return {"reasoning_effort": _OPENAI_SCALE[normalized_level]}


def merge_reasoning_kwargs(
    request_kwargs: dict[str, Any], provider: str, level: str, *, long_run: bool = False
) -> None:
    """Merge reasoning kwargs into ``request_kwargs`` in place.

    ``extra_body`` is merged key-wise so an existing entry is not dropped.
    """
    model = str(request_kwargs.get("model", ""))
    extra = reasoning_request_kwargs(provider, level, model, long_run=long_run)
    for key, value in extra.items():
        if key == "extra_body" and isinstance(value, dict):
            body = request_kwargs.setdefault("extra_body", {})
            if isinstance(body, dict):
                body.update(value)
            else:
                request_kwargs["extra_body"] = dict(value)
        else:
            request_kwargs[key] = value


_REASONING_KWARG_KEYS: tuple[str, ...] = ("reasoning_effort", "thinking", THINKING_STYLE_KEY)


def strip_reasoning_kwargs(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``request_kwargs`` with every reasoning control removed."""
    cleaned = {
        key: value
        for key, value in request_kwargs.items()
        if key not in _REASONING_KWARG_KEYS
    }
    extra_body = cleaned.get("extra_body")
    if isinstance(extra_body, dict):
        pruned = {
            key: value
            for key, value in extra_body.items()
            if key not in ("reasoning", "thinking")
        }
        if pruned:
            cleaned["extra_body"] = pruned
        else:
            cleaned.pop("extra_body", None)
    # Anthropic's modern effort control lives under output_config.  Remove
    # only its effort member on a fallback so unrelated output settings remain
    # intact for a provider that rejected just the reasoning control.
    output_config = cleaned.get("output_config")
    if isinstance(output_config, dict) and "effort" in output_config:
        output_config = dict(output_config)
        output_config.pop("effort", None)
        if output_config:
            cleaned["output_config"] = output_config
        else:
            cleaned.pop("output_config", None)
    return cleaned


_REASONING_ERROR_MARKERS: tuple[str, ...] = (
    "reasoning_effort",
    "reasoning effort",
    "reasoning.effort",
    "reasoning_tokens",
    "output_config.effort",
    "thinking",
    "budget_tokens",
    "extended thinking",
)


# Errors that name thinking but are about the thinking blocks of the replayed
# history (a bad signature, an edited block, a missing leading block), not about
# the reasoning control. Dropping the control does not repair the history; the
# request would silently run without thinking and the broken history would stay.
_THINKING_HISTORY_MARKERS: tuple[str, ...] = (
    "signature",
    "cannot be modified",
    "redacted_thinking",
    "prefix mismatch",
    "block_binding",
    "must start with a thinking block",
)


def is_thinking_history_error(error: Exception) -> bool:
    """Whether the provider refused the thinking blocks of the history; without them the request passes."""
    text = str(error).casefold()
    return "thinking" in text and any(marker in text for marker in _THINKING_HISTORY_MARKERS)


def is_reasoning_error(error: Exception) -> bool:
    """Whether ``error`` looks like the provider rejecting a reasoning control."""
    text = str(error).casefold()
    # DeepSeek answers a forced tool_choice in thinking mode with "Thinking mode
    # does not support this tool_choice": it names thinking but rejects the tool
    # parameter, and dropping the effort would not fix it.
    if "tool_choice" in text:
        return False
    if any(marker in text for marker in _THINKING_HISTORY_MARKERS):
        return False
    if not any(marker in text for marker in _REASONING_ERROR_MARKERS):
        return False
    # A bare mention inside a long unrelated message is unlikely; require it to
    # co-occur with a rejection verb so a stray token does not trigger a retry.
    return any(
        verb in text
        for verb in (
            "unsupported",
            "not supported",
            "does not support",
            "invalid",
            "unknown",
            "unexpected",
            "not permitted",
            "cannot be used",
            "must be",
            "no longer",
            "unrecognized",
            "400",
        )
    )


# ── advisories ──────────────────────────────────────────────────────────────


def _turns_thinking_off(provider: str, level: str, model: str) -> bool:
    """Whether a request at ``level`` really runs without thinking, not just with little of it."""
    if normalize_effort(level) != "false":
        return False
    if uses_anthropic_protocol(provider):
        return _HAIKU_RE.search(model) is not None
    controls = reasoning_request_kwargs(provider, level, model)
    body = controls.get("extra_body", {})
    return (
        controls.get("reasoning_effort") == "none"
        or body.get("reasoning", {}).get("effort") == "none"
        or body.get("thinking", {}).get("type") == "disabled"
    )


def effort_advisories(provider: str, level: str, models: Iterable[str]) -> str | None:
    """What ``level`` means on ``provider`` for each of the session's models; None when nothing needs saying."""
    notes: dict[str, None] = {}
    for model in dict.fromkeys(models):
        note = effort_advisory(provider, level, model)
        if note:
            notes[note] = None
        if _turns_thinking_off(provider, level, model):
            notes[
                f"Warning: {model} now works without thinking. It will mix up its tools more often, be less careful "
                "and make worse decisions. For real work choose 'low' or higher. / "
                f"Внимание: {model} теперь работает без размышлений. Она будет чаще путаться в инструментах, станет "
                "менее осторожной и будет хуже соображать. Для настоящей работы выбери 'low' или выше."
            ] = None
    return " ".join(notes) or None


def effort_advisory(provider: str, level: str, model: str = "") -> str | None:
    """A one-line warning about how ``level`` behaves on ``provider``.

    ``None`` when the level maps cleanly and needs no caveat.
    """
    normalized_level = normalize_effort(level)
    normalized_provider = normalize_provider(provider)

    if normalized_level == PERSISTENT:
        if normalized_provider == OPENAI_PROVIDER:
            return (
                "OpenAI: 'persistent' applies to gpt-6.3-astra (other models get their highest level). "
                "One request may run up to 24h in background mode and cost a lot; "
                "it needs streaming on."
            )
        if normalized_provider == "chatgpt":
            return (
                "ChatGPT: 'persistent' applies to gpt-6.3-astra (other models get their highest level). "
                "A long run can use up the plan limit; it needs streaming on."
            )
        return "'persistent' needs OpenAI (API key or ChatGPT) and gpt-6.3-astra; the highest level is used instead."

    if normalized_provider == "claude-agent" and normalized_level == "false":
        return "Claude Agent: false uses low reasoning / Claude Agent: false использует low."
    if normalized_provider == "chatgpt":
        return ("ChatGPT: false uses low reasoning / ChatGPT: false использует low."
                if normalized_level == "false" else None)

    if normalized_provider == KIMI_PROVIDER:
        mapped = _KIMI_SCALE[normalized_level]
        if mapped != normalized_level:
            return f"Kimi Code: '{normalized_level}' is sent as '{mapped}'."
        return None

    if normalized_level == "false" and is_ollama_provider(normalized_provider):
        return "Ollama: 'false' is sent as 'none' and turns thinking off."

    if normalized_level == "false" and _keeps_thinking(model) and (
        uses_anthropic_protocol(normalized_provider) or normalized_provider == OPENROUTER_PROVIDER
    ):
        return (
            f"{model}: thinking cannot be turned off, 'false' is sent as 'low'. Only Claude Haiku works without it. / "
            f"{model}: размышления не отключаются, 'false' уходит как 'low'. Без них работает только Claude Haiku."
        )

    if is_custom_provider(normalized_provider):
        return (
            "Custom provider: reasoning-effort support is not guaranteed. "
            "If the endpoint rejects it, Kvist retries the request without it "
            "and warns each time."
        )

    if normalized_provider == FREEFLOW_PROVIDER:
        return (
            "FreeFlow: Gemini models ignore reasoning effort entirely. For Groq "
            "models it applies only to gpt-oss; Qwen rejects it (Kvist then "
            "retries without it)."
        )

    if uses_anthropic_protocol(normalized_provider):
        if normalized_level == "false":
            return None
        return (
            f"Anthropic: '{normalized_level}' sets the model's reasoning effort. "
            "Modern Claude uses adaptive thinking; older models use a thinking token budget."
        )

    if normalized_provider == DEEPSEEK_PROVIDER:
        if normalized_level == "false":
            return "DeepSeek: 'false' turns thinking mode off."
        if _DEEPSEEK_SCALE[normalized_level] == normalized_level:
            return None
        return (
            f"DeepSeek: '{normalized_level}' is sent as "
            f"'{_DEEPSEEK_SCALE[normalized_level]}' — the API supports 'low', 'high' and 'max'."
        )

    if normalized_provider == OPENROUTER_PROVIDER:
        return None

    # OpenAI / OmniRoute.
    if normalized_level == "max":
        return "OpenAI: 'max' is sent as-is; if the model rejects it, Kvist retries with 'xhigh'."
    if normalized_level == "false":
        return (
            "OpenAI: 'false' maps to 'minimal' (a few models reject a true "
            "'none'; Kvist retries without the parameter if so)."
        )
    return None
