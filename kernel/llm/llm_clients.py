# -*- coding: utf-8 -*-
"""
This module configures LLM clients and model lists for Kvist.

Model availability is discovered from each provider's ``/v1/models`` endpoint
(see :func:`fetch_available_models`); the last answer is used at once and asked
again in the background (``model_list_cache``). The static lists below are only
offline fallbacks used when discovery is unavailable.
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from importlib import metadata as importlib_metadata
from typing import Any
from urllib.parse import urlparse

from kernel.context.language_utils import choose_localized_text
from kernel.llm import model_facts, model_list_cache
from kernel.llm.catalog import CATALOG
from kernel.llm.model_names import model_names
from kernel.llm.prompt_prefix import split_style_tail
from kernel.llm.provider_registry import ANYMODEL_PROVIDER, KIMI_PROVIDER, MANUAL_OPENAI_PROVIDERS
from kernel.sandbox.host_programs import keep_platform_from_starting_programs
from kernel.sandbox.redaction import redact_text

# The SDKs built here ask platform for the request headers.
keep_platform_from_starting_programs()

# The SDKs are imported off the main thread (preload, first request, the approval and memory models) and
# several of those can start at once. Two threads importing one package together can trip the interpreter's
# import deadlock check, which hands one of them a half-built module: "cannot import name 'OpenAI'".
_SDK_IMPORT_LOCK = threading.Lock()
# Each SDK with the resource modules its client imports on first use, so no client import races the preload.
_SDK_MODULES: dict[str, tuple[str, ...]] = {
    "openai": ("openai", "openai.resources.chat", "openai.resources.files", "openai.resources.models", "openai.resources.responses"),
    "anthropic": ("anthropic", "anthropic.resources.messages", "anthropic.resources.models"),
}


def import_sdk(name: str) -> Any:
    """A provider SDK and the parts its clients load lazily, imported by one thread at a time."""
    with _SDK_IMPORT_LOCK:
        for module in _SDK_MODULES[name]:
            importlib.import_module(module)
        return importlib.import_module(name)


def OpenAI(*args: Any, **kwargs: Any) -> Any:  # noqa: N802 - keeps the SDK class name, tests patch it
    """The SDK takes ~0.5 s to import; it is loaded when the first client is built."""
    return import_sdk("openai").OpenAI(*args, **kwargs)


# Provider names.
OPENAI_PROVIDER = "openai"
CHATGPT_PROVIDER = "chatgpt"
CLAUDE_AGENT_PROVIDER = "claude-agent"
FREEFLOW_PROVIDER = "freeflow"
OMNIROUTE_PROVIDER = "omniroute"
OPENROUTER_PROVIDER = "openrouter"
ANTHROPIC_PROVIDER = "anthropic"
DEEPSEEK_PROVIDER = "deepseek"
OPENCODE_GO_PROVIDER = "opencode-go"
OPENCODE_ZEN_PROVIDER = "opencode-zen"
RELAY_PROVIDER = "codex-relay"

# Config keys and default endpoints (catalog.json "core_providers").
_CORE: dict[str, dict[str, str]] = CATALOG["core_providers"]
OPENAI_API_KEY_KEY: str = _CORE["openai"]["api_key_key"]
GEMINI_API_KEY_KEY: str = CATALOG["freeflow"]["gemini_api_key_key"]
GROQ_API_KEY_KEY: str = CATALOG["freeflow"]["groq_api_key_key"]
OMNIROUTE_API_KEY_KEY: str = _CORE["omniroute"]["api_key_key"]
OMNIROUTE_BASE_URL_KEY: str = _CORE["omniroute"]["base_url_key"]
# Extra HTTP headers for the gateway, as a JSON object (the form a plain environment variable can carry).
OMNIROUTE_HEADERS_KEY = "omniroute_headers"
# A host that runs Kvist for someone else sets this to stream the gateway's answers (live file writes need it).
OMNIROUTE_STREAM_ENV = "OMNIROUTE_STREAM"
OMNIROUTE_DEFAULT_BASE_URL: str = _CORE["omniroute"]["default_base_url"]
OPENROUTER_API_KEY_KEY: str = _CORE["openrouter"]["api_key_key"]
OPENROUTER_BASE_URL_KEY: str = _CORE["openrouter"]["base_url_key"]
OPENROUTER_DEFAULT_BASE_URL: str = _CORE["openrouter"]["default_base_url"]
ANTHROPIC_API_KEY_KEY: str = _CORE["anthropic"]["api_key_key"]
ANTHROPIC_BASE_URL_KEY: str = _CORE["anthropic"]["base_url_key"]
ANTHROPIC_DEFAULT_BASE_URL: str = _CORE["anthropic"]["default_base_url"]
DEEPSEEK_API_KEY_KEY: str = _CORE["deepseek"]["api_key_key"]
DEEPSEEK_BASE_URL_KEY: str = _CORE["deepseek"]["base_url_key"]
DEEPSEEK_DEFAULT_BASE_URL: str = _CORE["deepseek"]["default_base_url"]


OLLAMA_PROVIDER = "ollama"
# The OpenAI SDK requires a nonempty value; local Ollama ignores it.
_LOCAL_SDK_PLACEHOLDER = "ollama"

MANUAL_MODEL_PROVIDERS: frozenset[str] = frozenset(MANUAL_OPENAI_PROVIDERS)
# Manual-tier providers with curated static model options; the rest are typed or live-only.
_CURATED_MANUAL_PROVIDERS: frozenset[str] = frozenset({KIMI_PROVIDER, "moonshot", "gemini"})

SUPPORTED_LLM_PROVIDERS = (
    OPENAI_PROVIDER, ANTHROPIC_PROVIDER, DEEPSEEK_PROVIDER, RELAY_PROVIDER,
    OPENCODE_GO_PROVIDER, OPENCODE_ZEN_PROVIDER,
    FREEFLOW_PROVIDER, OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER, CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER,
) + tuple(
    provider
    for provider in MANUAL_OPENAI_PROVIDERS
    if provider not in (RELAY_PROVIDER, OPENCODE_GO_PROVIDER, OPENCODE_ZEN_PROVIDER)
)

# Manual-tier providers with more than one known regional/mirror endpoint. A
# key issued for one region gets a plain 401 on another region's endpoint —
# indistinguishable from a wrong key (a real case: Xiaomi Token Plan cn vs.
# sgp vs. ams, Sep 2026). Everything else in MANUAL_OPENAI_PROVIDERS has a
# single documented endpoint and is deliberately left out of this dict —
# racing candidates only makes sense where more than one legitimately exists.
REGIONAL_BASE_URL_CANDIDATES: dict[str, tuple[str, ...]] = {
    provider: tuple(urls) for provider, urls in CATALOG["regional_base_urls"].items()
}


def race_base_urls(
    candidates: tuple[str, ...],
    api_key: str,
    timeout: float = 8.0,
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Probe every candidate base URL concurrently, authenticated with
    ``api_key``, and return whichever accepted it fastest.

    Plain reachability is not enough here: a fast-but-wrong-region endpoint
    is usually still up and will happily answer *something*, so racing on
    raw latency alone can silently pick a region that has no idea about this
    key — the exact failure mode this function exists to avoid. Each
    candidate is queried at ``<base_url>/models`` with the key attached
    (the same request ``fetch_available_models`` makes). A 401/403 marks
    that region as having explicitly rejected this key and takes it out of
    the running no matter how fast it answered; every other outcome (2xx, or
    a non-auth error such as 404 for a vendor with no ``/models`` endpoint)
    is treated as viable and ranked by latency.

    Each result dict has ``status`` (``"ok"`` | ``"unauthorized"`` |
    ``"other"`` | ``"unreachable"``) and ``elapsed`` (seconds, or ``None``
    when unreachable). Returns ``(None, results)`` when nothing is viable —
    callers should check whether every entry is ``"unauthorized"`` (the key
    itself is wrong, not the region) versus ``"unreachable"`` (no internet,
    or every regional cluster is down) to give the right explanation.
    """
    import httpx
    from concurrent.futures import ThreadPoolExecutor, wait

    results: dict[str, dict[str, Any]] = {
        url: {"status": "unreachable", "elapsed": None} for url in candidates
    }

    def probe(url: str) -> tuple[str, dict[str, Any]]:
        start = time.monotonic()
        endpoint = url.rstrip("/") + "/models"
        try:
            response = httpx.get(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=timeout,
            )
            elapsed = time.monotonic() - start
            if response.status_code in (401, 403):
                return url, {"status": "unauthorized", "elapsed": elapsed}
            if response.status_code < 500:
                return url, {"status": "ok", "elapsed": elapsed}
            return url, {"status": "other", "elapsed": elapsed}
        except Exception:
            return url, {"status": "unreachable", "elapsed": None}

    with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
        futures = {pool.submit(probe, url) for url in candidates}
        done, _not_done = wait(futures, timeout=timeout + 1)
        for future in done:
            url, outcome = future.result()
            results[url] = outcome

    viable = [
        (url, outcome["elapsed"])
        for url, outcome in results.items()
        if outcome["status"] in ("ok", "other") and outcome["elapsed"] is not None
    ]
    if not viable:
        return None, results
    winner = min(viable, key=lambda item: item[1])[0]
    return winner, results

CUSTOM_PROVIDER_PREFIX = "custom:"
CUSTOM_PROVIDER_PLACEHOLDER = "custom"
MODEL_ROLES: tuple[str, ...] = tuple(CATALOG["model_roles"])

# Default models per provider, the role -> env override, and the model options
# presented to the user when selecting models (catalog.json).
_MODEL_DEFAULTS: dict[str, dict[str, str]] = {
    provider: models for provider, models in CATALOG["model_defaults"].items() if not provider.startswith("_")
}
_MODEL_ENV_KEYS: dict[str, str] = dict(CATALOG["role_env"])
_MODEL_OPTIONS: dict[str, list[dict[str, str]]] = CATALOG["model_options"]

# Fallback chains for each role within OpenAI. Try latest models first; fall back to legacy ones.
_OPENAI_ROLE_FALLBACKS: dict[str, tuple[str, ...]] = {
    "fast": ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.4-mini", "gpt-5-mini"),
    "smart": ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.4-mini", "gpt-5-mini"),
}

# Generic OpenAI fallback chain (used when role-specific fallbacks are unavailable).
_OPENAI_GENERIC_FALLBACKS: tuple[str, ...] = (
    "gpt-5.6-luna",
    "gpt-5.6-terra",
    "gpt-5.4-mini",
    "gpt-5-mini",
)

# Generic FreeFlow fallback chain. Order matters: try Gemini first, then Groq.
_FREEFLOW_GENERIC_FALLBACKS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "openai/gpt-oss-120b",
    "qwen/qwen3.6-27b",
)

# FreeFlow's retired models, the aliases that map misspellings and legacy names
# to current ids, and the prefixes that route a model to the Groq backend
# (catalog.json; the tuple form allows startswith() checks).
_DEPRECATED_FREEFLOW_MODELS: set[str] = set(CATALOG["freeflow"]["deprecated"])
_FREEFLOW_MODEL_ALIASES: dict[str, str] = CATALOG["freeflow"]["aliases"]
_FREEFLOW_GROQ_PREFIXES: tuple[str, ...] = tuple(CATALOG["freeflow"]["groq_prefixes"])


class UnsupportedProviderFeatureError(RuntimeError):
    """Raised when a requested provider feature is unsupported by the backend."""

    pass


def normalize_provider(provider: str | None) -> str:
    """Return a normalized provider name or default to OpenAI."""
    candidate = str(provider or "").strip().lower()
    if candidate in SUPPORTED_LLM_PROVIDERS:
        return candidate
    if candidate in CATALOG["provider_aliases"]:
        return CATALOG["provider_aliases"][candidate]
    # Custom provider: "custom" alone is a placeholder that triggers the wizard;
    # "custom:<name>" is a concrete provider and passes through as-is.
    if candidate.startswith(CUSTOM_PROVIDER_PREFIX) or candidate == CUSTOM_PROVIDER_PLACEHOLDER:
        return candidate
    return OPENAI_PROVIDER


def provider_label(provider: str) -> str:
    """Return a human‑friendly label for a provider."""
    normalized = normalize_provider(provider)
    if is_custom_provider(normalized):
        return f"Custom: {extract_custom_provider_name(normalized)}"
    entry = CATALOG["core_providers"].get(normalized) or MANUAL_OPENAI_PROVIDERS.get(normalized)
    return entry["label"] if entry else "OpenAI"


def is_custom_provider(provider: str) -> bool:
    """Return True if the provider is a user-defined custom provider."""
    return str(provider).startswith(CUSTOM_PROVIDER_PREFIX)


def extract_custom_provider_name(provider: str) -> str:
    """Extract the name part from a custom provider id (e.g. 'custom:my-llama' -> 'my-llama')."""
    if not is_custom_provider(provider):
        return ""
    return str(provider)[len(CUSTOM_PROVIDER_PREFIX):]


def normalize_model_name(provider: str, model: str) -> str:
    """Normalize a model name by applying aliases for FreeFlow models."""
    candidate = str(model or "").strip()
    if not candidate:
        return candidate
    normalized_provider = normalize_provider(provider)
    if normalized_provider == OMNIROUTE_PROVIDER:
        # OmniRoute: only strip whitespace, preserve exact model id
        return candidate
    if normalized_provider == OPENROUTER_PROVIDER:
        # OpenRouter: only strip whitespace, preserve exact model id (provider/model format)
        return candidate
    if normalized_provider == ANTHROPIC_PROVIDER:
        # Anthropic: only strip whitespace, preserve exact model id
        return candidate
    if normalized_provider == DEEPSEEK_PROVIDER:
        # DeepSeek: only strip whitespace, preserve exact model id
        return candidate
    if is_custom_provider(normalized_provider):
        # Custom providers: only strip whitespace, preserve exact model id
        return candidate
    if normalized_provider in MANUAL_MODEL_PROVIDERS:
        # Manual-tier providers: only strip whitespace, preserve exact model id
        return candidate
    if normalized_provider != FREEFLOW_PROVIDER:
        return candidate
    return _FREEFLOW_MODEL_ALIASES.get(candidate.casefold(), candidate)


def infer_freeflow_backend(model: str) -> str | None:
    """Infer the backend (gemini or groq) for a given FreeFlow model."""
    candidate = normalize_model_name(FREEFLOW_PROVIDER, model).casefold()
    if candidate.startswith("gemini-"):
        return "gemini"
    if candidate.startswith(_FREEFLOW_GROQ_PREFIXES):
        return "groq"
    return None


def validate_omniroute_model_id(model: str) -> str | None:
    """Validate OmniRoute model id. Returns error message or None if valid."""
    candidate = str(model or "").strip()

    if not candidate:
        return "Model id cannot be empty"

    # 'auto' is explicitly allowed
    if candidate == "auto":
        return None

    # Check for forbidden characters
    if any(c in candidate for c in ("\n", "\r", "\t", '"', "'", "\\", "`")):
        return "Model id contains forbidden characters"

    # Check for URL patterns
    if candidate.startswith("http://") or candidate.startswith("https://"):
        return "Model id cannot be a URL"

    # Check slash-separated format validity. OmniRoute accepts multi-segment ids
    # like "groq/openai/gpt-oss-120b" (backend/vendor/model), not just provider/model.
    if "/" in candidate:
        parts = candidate.split("/")
        for part in parts:
            if not part:
                return "Model id cannot have empty path segments"
            if part.strip() != part:
                return "Model id segments cannot have leading/trailing whitespace"

    # Combo/router name without slash - just ensure no whitespace
    if " " in candidate:
        return "Model id cannot contain whitespace"

    return None


def is_valid_omniroute_model_id(model: str) -> bool:
    """Check if model id is valid for OmniRoute."""
    return validate_omniroute_model_id(model) is None


def is_model_supported_by_provider(provider: str, model: str) -> bool:
    """Check whether the provider supports the given model."""
    normalized_provider = normalize_provider(provider)
    if normalized_provider in (OPENAI_PROVIDER, CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER):
        return True
    if normalized_provider == ANTHROPIC_PROVIDER:
        return True
    if normalized_provider == DEEPSEEK_PROVIDER:
        return True
    if normalized_provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER) or normalized_provider in MANUAL_MODEL_PROVIDERS:
        return is_valid_omniroute_model_id(model)
    if is_custom_provider(normalized_provider):
        # Custom providers: accept any non-empty model id
        return bool(str(model).strip())
    return infer_freeflow_backend(model) is not None


def is_model_deprecated(provider: str, model: str) -> bool:
    """Return True if the given model is marked as deprecated for the provider."""
    normalized_provider = normalize_provider(provider)
    normalized_model = normalize_model_name(normalized_provider, model)
    if normalized_provider != FREEFLOW_PROVIDER:
        return False
    return normalized_model in _DEPRECATED_FREEFLOW_MODELS


def resolve_models_for_provider(
    provider: str,
    saved_models: dict[str, str] | None = None,
    language_hint: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Resolve configured models for each role, applying defaults and deprecation checks."""
    normalized_provider = normalize_provider(provider)

    # Most manual-tier providers have no defaults, only saved models and env
    # overrides. Kimi Code has a stable documented catalog and curated defaults.
    if (
        normalized_provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
        or (normalized_provider in MANUAL_MODEL_PROVIDERS and normalized_provider != KIMI_PROVIDER)
        or is_custom_provider(normalized_provider)
    ):
        resolved: dict[str, str] = {}
        warnings: list[str] = []
        persisted = saved_models or {}

        for role, env_key in _MODEL_ENV_KEYS.items():
            configured = os.getenv(env_key, "").strip() or str(persisted.get(role, "")).strip()
            if configured:
                normalized_model = normalize_model_name(normalized_provider, configured)
                if is_model_supported_by_provider(normalized_provider, normalized_model):
                    resolved[role] = normalized_model
                else:
                    validation_error = validate_omniroute_model_id(normalized_model)
                    warnings.append(
                        choose_localized_text(
                            f"Модель '{configured}' для роли {role} невалидна: {validation_error}",
                            f"Model '{configured}' for role {role} is invalid: {validation_error}",
                            language_hint,
                        )
                    )
            # Note: no default fallback for missing roles - this will be caught at startup

        return resolved, warnings

    defaults = _MODEL_DEFAULTS[normalized_provider]
    resolved: dict[str, str] = {}
    warnings: list[str] = []
    persisted = saved_models or {}

    for role, env_key in _MODEL_ENV_KEYS.items():
        configured = os.getenv(env_key, "").strip() or str(persisted.get(role, "")).strip()
        fallback = defaults[role]
        if not configured:
            resolved[role] = fallback
            continue

        normalized_model = normalize_model_name(normalized_provider, configured)
        if is_model_deprecated(normalized_provider, normalized_model):
            warnings.append(
                choose_localized_text(
                    f"Модель '{configured}' больше не поддерживается провайдером {provider_label(normalized_provider)}. Использую '{fallback}' для роли {role}.",
                    f"Model '{configured}' is no longer supported by {provider_label(normalized_provider)}. Using '{fallback}' for role {role}.",
                    language_hint,
                )
            )
            resolved[role] = fallback
            continue
        if is_model_supported_by_provider(normalized_provider, normalized_model):
            resolved[role] = normalized_model
            continue

        warnings.append(
            choose_localized_text(
                f"Модель '{configured}' не поддерживается провайдером {provider_label(normalized_provider)}. Использую '{fallback}' для роли {role}.",
                f"Model '{configured}' is not supported by {provider_label(normalized_provider)}. Using '{fallback}' for role {role}.",
                language_hint,
            )
        )
        resolved[role] = fallback

    return resolved, warnings


# ── Live model discovery (/v1/models) ════════════════════════════════════════

# Gemini exposes an OpenAI-compatible layer, so both FreeFlow backends can be
# discovered with the same OpenAI client against their /models endpoints.
_GEMINI_OPENAI_BASE_URL: str = CATALOG["freeflow"]["gemini_base_url"]
_GROQ_OPENAI_BASE_URL: str = CATALOG["freeflow"]["groq_base_url"]

def clear_model_discovery_cache() -> None:
    """Drop the discovery results this process holds (tests)."""
    model_list_cache.forget_memory()
    model_facts.forget_all()


def _extract_model_ids(data: Any) -> list[str]:
    """Collect non-empty ``id`` fields from a models.list() payload (entries, or bare id strings)."""
    ids: list[str] = []
    for item in data or []:
        raw = item if isinstance(item, str) else getattr(item, "id", None)
        if raw is None and isinstance(item, dict):
            raw = item.get("id")
        candidate = str(raw or "").strip()
        if candidate:
            ids.append(candidate)
    return ids


def preload_sdks_in_background() -> threading.Thread:
    """Import the SDKs the connected providers need before a switch has to wait for them (about 0.5 s each)."""
    thread = threading.Thread(target=_preload_sdks, name="kvist-sdk-preload", daemon=True)
    thread.start()
    return thread


def _preload_sdks() -> None:
    sdks = ["openai", "anthropic"] if _anthropic_connected() else ["openai"]
    for sdk in sdks:
        try:
            import_sdk(sdk)
        except ImportError as error:
            # The provider that needs it reports the missing package when it is picked.
            logging.getLogger(__name__).debug("could not preload %s: %s", sdk, error)


def _anthropic_connected() -> bool:
    from kernel.config.user_config import get_custom_providers, load_available_credentials

    try:
        if load_available_credentials((ANTHROPIC_API_KEY_KEY,)):
            return True
        return any(info.get("protocol") == "anthropic" for info in get_custom_providers().values())
    except (RuntimeError, OSError) as error:
        logging.getLogger(__name__).debug("could not read the connected providers: %s", error)
        return False


def _sdk_user_agent(label: str, package: str) -> str:
    """The SDK's own User-Agent: Cloudflare-fronted gateways refuse Python's default one (error 1010)."""
    try:
        return f"{label}/Python {importlib_metadata.version(package)}"
    except importlib_metadata.PackageNotFoundError:
        return f"{label}/Python"


def _get_models_page(url: str, headers: dict[str, str]) -> list[Any]:
    """GET one /models page with plain httpx: importing an SDK costs ~0.4 s of GIL that a start would wait on.

    Retried and worded as the SDK does (``kernel/session-rs/src/http.rs`` does the same): once more after
    no answer, a 429 or a server error; "Error code: N - <body>", "Request timed out.", "Connection error.".
    """
    import httpx

    timeout = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
    failure = ""
    for _attempt in range(2):
        try:
            response = httpx.get(url, headers={**headers, "Accept": "application/json"}, timeout=timeout, follow_redirects=True)
        except httpx.TimeoutException:
            failure = "Request timed out."
            continue
        except httpx.HTTPError:
            failure = "Connection error."
            continue
        if response.status_code < 300:
            try:
                payload = response.json()
            except ValueError as error:
                raise RuntimeError(f"{type(error).__name__}: {error}") from error
            data = payload.get("data") if isinstance(payload, dict) else payload
            return list(data) if isinstance(data, list) else []
        failure = f"Error code: {response.status_code} - {response.text}"
        if response.status_code != 429 and response.status_code < 500:
            break
    raise RuntimeError(failure)


def _list_models_via_openai(api_key: str, base_url: str | None) -> list[Any]:
    """The catalog entries as the endpoint returned them: ids plus whatever facts it states."""
    # The SDK's own fallback when no base URL is given.
    root = (base_url or os.environ.get("OPENAI_BASE_URL") or _CORE["openai"]["default_base_url"]).strip()
    return _get_models_page(
        root.rstrip("/") + "/models",
        {"Authorization": f"Bearer {api_key}", "User-Agent": _sdk_user_agent("OpenAI", "openai")},
    )


def _list_models_via_anthropic(api_key: str, base_url: str | None) -> list[Any]:
    root = (base_url or ANTHROPIC_DEFAULT_BASE_URL).strip()
    return _get_models_page(
        root.rstrip("/") + "/v1/models?limit=1000",
        {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "User-Agent": _sdk_user_agent("Anthropic", "anthropic"),
        },
    )


def _discovery_endpoints(normalized_provider: str, credentials: dict[str, str]) -> list[dict[str, str]]:
    """Return the /models-capable endpoints to query for a provider.

    Each entry has ``kind`` (openai|anthropic), ``base_url``, ``api_key`` and
    ``label``. Endpoints without a usable API key are skipped.
    """
    endpoints: list[dict[str, str]] = []

    def add(kind: str, base_url: str | None, api_key: object, label: str) -> None:
        key = str(api_key or "").strip()
        if not key:
            return
        endpoints.append(
            {
                "kind": kind,
                "base_url": str(base_url or "").strip(),
                "api_key": key,
                "label": label,
            }
        )

    if normalized_provider == OPENAI_PROVIDER:
        add("openai", None, credentials.get(OPENAI_API_KEY_KEY), "OpenAI")
    elif normalized_provider == OMNIROUTE_PROVIDER:
        add(
            "openai",
            credentials.get(OMNIROUTE_BASE_URL_KEY) or OMNIROUTE_DEFAULT_BASE_URL,
            credentials.get(OMNIROUTE_API_KEY_KEY),
            "OmniRoute",
        )
    elif normalized_provider == OPENROUTER_PROVIDER:
        add(
            "openai",
            credentials.get(OPENROUTER_BASE_URL_KEY) or OPENROUTER_DEFAULT_BASE_URL,
            credentials.get(OPENROUTER_API_KEY_KEY),
            "OpenRouter",
        )
    elif normalized_provider == ANTHROPIC_PROVIDER:
        add(
            "anthropic",
            credentials.get(ANTHROPIC_BASE_URL_KEY) or ANTHROPIC_DEFAULT_BASE_URL,
            credentials.get(ANTHROPIC_API_KEY_KEY),
            "Anthropic",
        )
    elif normalized_provider == DEEPSEEK_PROVIDER:
        add(
            "openai",
            credentials.get(DEEPSEEK_BASE_URL_KEY) or DEEPSEEK_DEFAULT_BASE_URL,
            credentials.get(DEEPSEEK_API_KEY_KEY),
            "DeepSeek",
        )
    elif normalized_provider in MANUAL_OPENAI_PROVIDERS:
        config = MANUAL_OPENAI_PROVIDERS[normalized_provider]
        base_url = str(credentials.get(config["base_url_key"]) or config["default_base_url"]).strip()
        # A provider with no working default (Databricks: every workspace has
        # its own URL) must never silently fall through to some other
        # vendor's endpoint just because base_url ended up empty.
        if base_url:
            key = _LOCAL_SDK_PLACEHOLDER if normalized_provider == OLLAMA_PROVIDER else credentials.get(config["api_key_key"])
            add("openai", base_url, key, config["label"])
    elif is_custom_provider(normalized_provider):
        from kernel.config.user_config import get_custom_provider_by_name
        info = get_custom_provider_by_name(extract_custom_provider_name(normalized_provider)) or {}
        protocol = str(info.get("protocol", "openai")).strip()
        add(
            protocol if protocol in ("openai", "anthropic") else "openai",
            info.get("base_url"),
            info.get("api_key"),
            provider_label(normalized_provider),
        )
    else:
        # FreeFlow: discover each configured backend separately and merge.
        add("openai", _GEMINI_OPENAI_BASE_URL, credentials.get(GEMINI_API_KEY_KEY), "Gemini")
        add("openai", _GROQ_OPENAI_BASE_URL, credentials.get(GROQ_API_KEY_KEY), "Groq")
    return endpoints


def fetch_available_models(
    provider: str,
    credentials: dict[str, str],
    force_refresh: bool = False,
    on_change: model_list_cache.OnChange | None = None,
) -> tuple[list[str], str | None]:
    """Which models the provider's /v1/models endpoint says it serves.

    A list seen before is returned at once and refreshed in the background
    (``model_list_cache``); ``on_change`` hears of a refresh that changed it, and
    ``force_refresh`` asks the provider now. Returns ``(sorted_model_ids,
    error_message)`` where ``error_message`` is ``None`` on success (including an
    empty but reachable catalog). When every endpoint fails and nothing is kept,
    returns an empty list plus a human-readable reason so the caller can degrade
    gracefully to configured/static models.
    """
    normalized_provider = normalize_provider(provider)
    if normalized_provider == CLAUDE_AGENT_PROVIDER:
        from kernel.providers.claude_agent import fetch_models
        try:
            return fetch_models(), None
        except RuntimeError as error:
            return [], str(error)
    if normalized_provider == CHATGPT_PROVIDER:
        from kernel.providers.chatgpt_auth import account_status
        from kernel.providers.chatgpt_client import fetch_models
        try:
            key = f"chatgpt:{account_status()['active']}"
            return model_list_cache.get(normalized_provider, key, fetch_models, force_refresh=force_refresh, on_change=on_change), None
        except RuntimeError as error:
            return [], str(error)
    endpoints = _discovery_endpoints(normalized_provider, credentials)
    if not endpoints:
        return [], None

    key = hashlib.sha256(
        "\n".join(
            f"{item['kind']}|{item['base_url']}|{item['api_key']}" for item in endpoints
        ).encode("utf-8")
    ).hexdigest()
    discover = functools.partial(_discover_models, normalized_provider, endpoints)
    try:
        return model_list_cache.get(normalized_provider, key, discover, force_refresh=force_refresh, on_change=on_change), None
    except RuntimeError as error:
        return [], str(error)


def _discover_models(provider: str, endpoints: list[dict[str, str]]) -> list[str]:
    """Ask every endpoint now; ``RuntimeError`` when none answers."""
    collected: set[str] = set()
    errors: list[str] = []
    succeeded = False
    for endpoint in endpoints:
        try:
            if endpoint["kind"] == "anthropic":
                entries = _list_models_via_anthropic(endpoint["api_key"], endpoint["base_url"])
            else:
                entries = _list_models_via_openai(endpoint["api_key"], endpoint["base_url"])
            model_facts.remember(provider, entries)
            collected.update(_extract_model_ids(entries))
            succeeded = True
        except Exception as error:
            errors.append(f"{endpoint['label']}: {redact_text(str(error))}")

    if succeeded:
        return sorted(collected)

    detail = "; ".join(errors) if errors else "unknown error"
    raise RuntimeError(
        f"Could not fetch the model catalog from {provider_label(provider)} "
        f"({detail}). Using configured models."
    )


_NAME_TOKEN_RE = re.compile(r"[-_./:\s]+")
_RUN_RE = re.compile(r"\d+|[a-z]+")
# A size ("8b", "1.5b" as "1"+"5b", "a22b", "128k") names a different model, not a newer one.
_SIZE_TOKEN_RE = re.compile(r"a?\d+[bmk]")


def _family_and_version(model: str) -> tuple[frozenset[str], tuple[int, ...]]:
    """Split a model id into its family words and its version numbers.

    ``deepseek-v4.1-pro`` -> ({deepseek, pro}, (4, 1)); ``qwen3-coder`` ->
    ({qwen, coder}, (3,)); ``llama-3.1-8b`` -> ({llama, 8b}, (3, 1)). Letters
    stay family even inside a mixed token, so ``gpt-4o`` is not a ``gpt-5``;
    a lone "v" before a number is only a version marker.
    """
    family: set[str] = set()
    version: list[int] = []
    for token in _NAME_TOKEN_RE.split(model.lower()):
        if _SIZE_TOKEN_RE.fullmatch(token):
            family.add(token)
            continue
        for run in _RUN_RE.findall(token):
            if run.isdigit():
                version.append(int(run))
            elif run != "v":
                family.add(run)
    return frozenset(family), tuple(version)


def successor_in_catalog(model: str, available: set[str]) -> str | None:
    """The model a retired *model* most plausibly became: same family, newest version.

    Family must match exactly, so a "pro" never becomes a "flash" and a text
    model never becomes its "-vision" sibling. With no newer version, an
    unversioned alias of the family counts (DeepSeek names V4.1 Flash just
    ``deepseek-flash``). None when the catalog holds nothing of the family.
    """
    family, version = _family_and_version(model)
    if not family:
        return None
    newer: list[tuple[tuple[int, ...], str]] = []
    aliases: list[str] = []
    for candidate in available:
        candidate_family, candidate_version = _family_and_version(candidate)
        if candidate_family != family:
            continue
        if not candidate_version:
            aliases.append(candidate)
        elif candidate_version > version:
            newer.append((candidate_version, candidate))
    if newer:
        return max(newer)[1]
    return min(aliases) if aliases else None


def resolve_accessible_models(
    provider: str,
    requested_models: dict[str, str],
    available_models: list[str] | set[str],
    language_hint: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Reconcile requested role models against the provider's live catalog.

    Models missing from the catalog fall back to the closest available entry
    of the provider fallback chain, then to the newest model of the same family
    the catalog holds (a retired model's successor). If nothing matches, the
    request is kept with a warning, since a gateway's catalog may be incomplete.
    An empty catalog (discovery unavailable) leaves everything untouched.
    """
    normalized_provider = normalize_provider(provider)
    available = {str(item).strip() for item in available_models if str(item).strip()}
    resolved: dict[str, str] = {}
    warnings: list[str] = []
    if not available:
        return dict(requested_models), warnings

    label = provider_label(normalized_provider)
    for role, requested in requested_models.items():
        requested_model = normalize_model_name(normalized_provider, str(requested).strip())
        if requested_model in available:
            resolved[role] = requested_model
            continue
        candidates = [
            normalize_model_name(normalized_provider, item)
            for item in fallback_candidates_for_model(normalized_provider, requested_model, True)
        ]
        selected_model = next((item for item in candidates if item in available), None)
        if selected_model is not None:
            warnings.append(
                choose_localized_text(
                    f"Модель '{requested_model}' недоступна у провайдера {label}. Использую '{selected_model}' для роли {role}.",
                    f"Model '{requested_model}' is unavailable on {label}. Using '{selected_model}' for role {role}.",
                    language_hint,
                )
            )
            resolved[role] = selected_model
            continue
        successor = successor_in_catalog(requested_model, available)
        if successor is not None:
            warnings.append(
                choose_localized_text(
                    f"Модели '{requested_model}' больше нет в каталоге {label}: похоже, её сняли. Для роли {role} "
                    f"беру '{successor}' — новейшую из того же семейства. Другую можно выбрать в /models.",
                    f"Model '{requested_model}' is gone from the {label} catalog, likely retired. Using '{successor}', "
                    f"the newest of the same family, for role {role}. Pick another with /models.",
                    language_hint,
                )
            )
            resolved[role] = successor
            continue
        warnings.append(
            choose_localized_text(
                f"Модель '{requested_model}' не найдена в каталоге {label}. Оставляю её для роли {role}; "
                "если запросы начнут падать, выбери другую в /models.",
                f"Model '{requested_model}' was not found in the {label} catalog. Keeping it for role {role}; "
                "if requests fail, pick another with /models.",
                language_hint,
            )
        )
        resolved[role] = requested_model

    return resolved, warnings


def resolve_openai_accessible_models(
    api_key: str,
    requested_models: dict[str, str],
    language_hint: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Filter requested models down to those actually accessible for the given OpenAI API key."""
    client = OpenAI(api_key=api_key)
    available_models = _extract_model_ids(client.models.list().data)
    return resolve_accessible_models(
        OPENAI_PROVIDER,
        requested_models,
        available_models,
        language_hint=language_hint,
    )


def fallback_models_for_provider(provider: str) -> tuple[str, ...]:
    """Return the generic fallback chain for a provider."""
    normalized_provider = normalize_provider(provider)
    if normalized_provider == OPENAI_PROVIDER:
        return _OPENAI_GENERIC_FALLBACKS
    if normalized_provider in (CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER):
        return ()
    if normalized_provider == ANTHROPIC_PROVIDER:
        return ()
    if normalized_provider == DEEPSEEK_PROVIDER:
        return ()
    if (
        normalized_provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
        or normalized_provider in MANUAL_MODEL_PROVIDERS
        or is_custom_provider(normalized_provider)
    ):
        # OmniRoute, OpenRouter, manual-tier and custom providers have no fallback chain - models are user-specified
        return ()
    return _FREEFLOW_GENERIC_FALLBACKS


def fallback_candidates_for_model(
    provider: str,
    model: str,
    allow_runtime_fallbacks: bool = False,
) -> tuple[str, ...]:
    """Return fallback candidates for a specific model, optionally including runtime fallbacks."""
    normalized_provider = normalize_provider(provider)
    normalized_model = normalize_model_name(normalized_provider, model)
    candidates: list[str] = []

    def add_candidate(value: str) -> None:
        candidate = normalize_model_name(normalized_provider, value)
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    add_candidate(normalized_model)

    if not allow_runtime_fallbacks:
        return tuple(candidates)

    # OmniRoute, OpenRouter, manual-tier and custom providers: no runtime fallbacks - only the selected model
    if (
        normalized_provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
        or normalized_provider in MANUAL_MODEL_PROVIDERS
        or is_custom_provider(normalized_provider)
    ):
        return tuple(candidates)

    provider_fallbacks = fallback_models_for_provider(normalized_provider)
    if normalized_provider == FREEFLOW_PROVIDER:
        required_backend = infer_freeflow_backend(normalized_model)
        for fallback in provider_fallbacks:
            fallback_backend = infer_freeflow_backend(fallback)
            if required_backend and fallback_backend != required_backend:
                continue
            add_candidate(fallback)
        return tuple(candidates)

    for fallback in provider_fallbacks:
        add_candidate(fallback)
    return tuple(candidates)


def provider_supports_streaming(provider: str) -> bool:
    """Return True if the provider supports streaming responses.

    Custom providers are unverified third-party endpoints — many implement plain
    chat completions correctly but break on ``stream=true``. Streaming is opt-in
    per provider via its saved ``streaming`` flag, defaulting to off.

    AnyModel's streaming was verified live. Kimi Code documents streaming Chat
    Completions on its membership endpoint. OpenCode Go streams reasoning and sends none without
    it (see the entry in the return below); the remaining manual tier stays
    unverified.
    """
    normalized = normalize_provider(provider)
    if is_custom_provider(normalized):
        from kernel.config.user_config import get_custom_provider_by_name
        info = get_custom_provider_by_name(extract_custom_provider_name(normalized))
        return bool(info.get("streaming", False)) if info else False
    if normalized == OMNIROUTE_PROVIDER:
        return os.environ.get(OMNIROUTE_STREAM_ENV, "").strip().casefold() in ("1", "true", "yes")
    return normalized in (
        CHATGPT_PROVIDER,
        CLAUDE_AGENT_PROVIDER,
        OPENAI_PROVIDER,
        OPENROUTER_PROVIDER,
        ANTHROPIC_PROVIDER,
        DEEPSEEK_PROVIDER,
        ANYMODEL_PROVIDER,
        KIMI_PROVIDER,
        # OpenCode Go hands reasoning out only in the stream: the deltas carry
        # ``reasoning_content`` and a non-streaming reply carries none, so with
        # streaming off its thinking column stays empty (the same endpoint
        # added as a custom provider with streaming on shows it). The stream is
        # a plain OpenAI SSE response, and the x-opencode-session header rides
        # on the request either way. Zen is left on the safe default until its
        # own stream is checked.
        # Ollama sends a plain OpenAI SSE stream, checked live.
        OLLAMA_PROVIDER,
        OPENCODE_GO_PROVIDER,
        # Codex Relay: enabled on the owner's say-so (speed and reliability
        # are fine in daily use); its stream was not checked against the
        # live endpoint from here.
        RELAY_PROVIDER,
    )


def provider_supports_json_mode(provider: str) -> bool:
    """Return True if the provider supports native JSON mode (response_format)."""
    normalized = normalize_provider(provider)
    return normalized in (OPENAI_PROVIDER, OPENROUTER_PROVIDER, DEEPSEEK_PROVIDER, CHATGPT_PROVIDER)


def configured_freeflow_backends(credentials: dict[str, str]) -> tuple[str, ...]:
    """Determine which FreeFlow backends have keys configured."""
    backends: list[str] = []
    if str(credentials.get(GEMINI_API_KEY_KEY, "")).strip():
        backends.append("gemini")
    if str(credentials.get(GROQ_API_KEY_KEY, "")).strip():
        backends.append("groq")
    return tuple(backends)


def required_backends_for_models(models: dict[str, str] | list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Return the set of backends required by the given models."""
    values: list[str]
    if isinstance(models, dict):
        values = [str(value).strip() for value in models.values()]
    else:
        values = [str(value).strip() for value in models]

    backends: list[str] = []
    for model in values:
        backend = infer_freeflow_backend(model)
        if backend and backend not in backends:
            backends.append(backend)
    return tuple(backends)


def validate_model_selection(
    provider: str,
    models: dict[str, str],
    credentials: dict[str, str],
    language_hint: str | None = None,
) -> list[str]:
    """Validate a set of selected models against the provider and configured backends."""
    normalized_provider = normalize_provider(provider)
    issues: list[str] = []

    for role in MODEL_ROLES:
        model = str(models.get(role, "")).strip()
        if not model:
            issues.append(
                choose_localized_text(
                    f"Для роли {role} не выбрана модель.",
                    f"No model is selected for role {role}.",
                    language_hint,
                )
            )
            continue
        if not is_model_supported_by_provider(normalized_provider, model):
            issues.append(
                choose_localized_text(
                    f"Модель '{model}' не поддерживается провайдером {provider_label(normalized_provider)} для роли {role}.",
                    f"Model '{model}' is not supported by {provider_label(normalized_provider)} for role {role}.",
                    language_hint,
                )
            )
            continue
        if is_model_deprecated(normalized_provider, model):
            issues.append(
                choose_localized_text(
                    f"Модель '{model}' больше не поддерживается провайдером {provider_label(normalized_provider)} для роли {role}.",
                    f"Model '{model}' is no longer supported by {provider_label(normalized_provider)} for role {role}.",
                    language_hint,
                )
            )

    if normalized_provider != FREEFLOW_PROVIDER:
        return issues

    configured_backends = set(configured_freeflow_backends(credentials))
    required_backends = required_backends_for_models(models)
    missing_backends = [backend for backend in required_backends if backend not in configured_backends]
    if missing_backends:
        missing_labels = ", ".join(item.capitalize() for item in missing_backends)
        issues.append(
            choose_localized_text(
                f"Для выбранных моделей не настроены backend: {missing_labels}. Добавьте нужные ключи или выберите модели другого backend.",
                f"Required backends are not configured for the selected models: {missing_labels}. Add the needed keys or choose models from another backend.",
                language_hint,
            )
        )

    return issues


def get_model_options(
    provider: str,
    available_models: list[str] | set[str] | None = None,
) -> list[dict[str, str]]:
    """Return selectable model options for the given provider.

    Pass ``available_models`` (from :func:`fetch_available_models`) to build
    the list from the provider's live /v1/models catalog; when it is empty or
    omitted, the static curated hints are used instead.
    """
    if available_models is not None:
        live_ids = sorted({str(item).strip() for item in available_models if str(item).strip()})
        if live_ids and normalize_provider(provider) == CLAUDE_AGENT_PROVIDER:
            curated = [dict(item) for item in _MODEL_OPTIONS[CLAUDE_AGENT_PROVIDER]]
            extra = sorted(set(live_ids) - {item["value"] for item in curated})
            return [{"value": key, "label": name, "description": key}
                    for key, name in model_names(extra, CLAUDE_AGENT_PROVIDER).items()] + curated
        if live_ids:
            # The id stays in sight: two ids can read alike (a dated release, one model behind two gateways).
            return [
                {"value": item, "label": name, "description": "" if name == item else item}
                for item, name in model_names(live_ids, normalize_provider(provider)).items()
            ]
    normalized_provider = normalize_provider(provider)
    if (
        normalized_provider == OMNIROUTE_PROVIDER
        or (normalized_provider in MANUAL_MODEL_PROVIDERS and normalized_provider not in _CURATED_MANUAL_PROVIDERS)
        or is_custom_provider(normalized_provider)
    ):
        # OmniRoute, most manual-tier and custom providers use manual input.
        return []
    return [dict(item) for item in _MODEL_OPTIONS.get(normalized_provider, [])]


def required_secret_keys_for_provider(provider: str, models: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Return which secret keys must be configured for the given provider and models."""
    normalized_provider = normalize_provider(provider)
    if normalized_provider in (CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER):
        return ()
    if normalized_provider == OPENAI_PROVIDER:
        return (OPENAI_API_KEY_KEY,)

    if normalized_provider == OMNIROUTE_PROVIDER:
        return (OMNIROUTE_API_KEY_KEY,)

    if normalized_provider == OPENROUTER_PROVIDER:
        return (OPENROUTER_API_KEY_KEY,)

    if normalized_provider == ANTHROPIC_PROVIDER:
        return (ANTHROPIC_API_KEY_KEY,)

    if normalized_provider == DEEPSEEK_PROVIDER:
        return (DEEPSEEK_API_KEY_KEY,)

    if normalized_provider in MANUAL_OPENAI_PROVIDERS:
        if normalized_provider == OLLAMA_PROVIDER:
            return ()
        return (MANUAL_OPENAI_PROVIDERS[normalized_provider]["api_key_key"],)

    if is_custom_provider(normalized_provider):
        # Custom providers store their API key in the provider config
        return ()

    backends = {
        backend
        for backend in (infer_freeflow_backend(model) for model in models)
        if backend is not None
    }
    if not backends:
        backends.add("gemini")

    required_keys: list[str] = []
    if "gemini" in backends:
        required_keys.append(GEMINI_API_KEY_KEY)
    if "groq" in backends:
        required_keys.append(GROQ_API_KEY_KEY)
    return tuple(required_keys)


SESSION_HEADER_PLACEHOLDER = "{session}"

# OpenCode Go routes by this header and rejects a request without it (HTTP 400 MissingSessionID; see
# opencode.ai/docs/go). Zen's docs do not ask for it, so Zen gets none.
# It rides on each request, not on the client: the main agent, every helper and every kind of side call
# (``side_session_id``) share one client but must each look like their own conversation to the gateway.
_REQUEST_SESSION_HEADERS = {OPENCODE_GO_PROVIDER: "x-opencode-session"}


def takes_request_headers(provider: str) -> bool:
    """Whether the provider's client accepts ``extra_headers`` on a request."""
    return normalize_provider(provider) not in (CHATGPT_PROVIDER, CLAUDE_AGENT_PROVIDER, FREEFLOW_PROVIDER)


def side_session_id(session_id: str, kind: str) -> str:
    """The conversation id of one kind of side call (router, aside, memory...) made for ``session_id``.

    Gateways route and cache by the id, and a side call has its own prompt: under its own id it stays out of
    the main conversation's cache. The id is stable, so repeated calls of one kind share theirs.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kvist:{session_id}:{kind}"))


def request_session_headers(provider: str, session_id: str, kind: str = "main") -> dict[str, str]:
    """Per-request headers for ``provider``: the one its gateway is known to require, then the person's ``/headers``.

    ``{session}`` in a configured value becomes ``session_id``. Empty for a provider whose client does not take
    per-request headers. An Anthropic request also says whose it is: ``kind`` names the part of Kvist that asks
    (main, helper, title, classifier...), and the random id its conversation. The API has no documented header for
    this, so these are Kvist's own; they carry nothing about the person or the project.
    """
    from kernel.llm.provider_headers import SESSION_PLACEHOLDER, configured_headers
    from kernel.llm.reasoning_effort import uses_anthropic_protocol

    key = normalize_provider(provider)
    if not takes_request_headers(key):
        return {}
    headers: dict[str, str] = {}
    if uses_anthropic_protocol(key):
        headers = {"x-kvist-agent": kind, "x-kvist-session-id": session_id}
    if key in _REQUEST_SESSION_HEADERS:
        headers[_REQUEST_SESSION_HEADERS[key]] = session_id
    for name, value in configured_headers(key).items():
        for known in [known for known in headers if known.lower() == name.lower()]:
            del headers[known]
        headers[name] = value.replace(SESSION_PLACEHOLDER, session_id)
    return headers


def _expand_session_headers(headers: dict[str, str]) -> dict[str, str]:
    """Fill ``{session}`` with one id per client: some gateways route and cache by it, so it must stay stable."""
    session = str(uuid.uuid4())
    return {name: value.replace(SESSION_HEADER_PLACEHOLDER, session) for name, value in headers.items()}


def headers_from_json(text: str | None) -> dict[str, str]:
    """A JSON object of header name/value strings; anything else (or broken JSON) is no headers."""
    if not text or not text.strip():
        return {}
    try:
        loaded = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {
        name.strip(): value.strip()
        for name, value in loaded.items()
        if isinstance(name, str) and isinstance(value, str) and name.strip() and value.strip()
    }


def _build_openai_client(
    api_key: str,
    base_url: str | None = None,
    api_timeout: float = 60.0,
    headers: dict[str, str] | None = None,
) -> Any:
    """Build an OpenAI-compatible client with explicit timeouts and HTTP-level retry."""
    import httpx
    from kernel.llm.request_log import request_log_path, wrap_transport

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(
            connect=10.0,
            read=api_timeout,
            write=30.0,
            pool=10.0,
        ),
    }
    if request_log_path():
        client_kwargs["transport"] = wrap_transport(httpx.HTTPTransport())
    http_client = httpx.Client(**client_kwargs)
    kwargs: dict[str, Any] = {"api_key": api_key, "max_retries": 1, "http_client": http_client}
    if base_url:
        kwargs["base_url"] = base_url
    if headers:
        kwargs["default_headers"] = _expand_session_headers(headers)
    return OpenAI(**kwargs)


class _DeferredSDKClient:
    """An SDK client built on first use.

    Importing a provider SDK takes 0.4-0.8 s, which a start or a switch must not
    wait for; ``preload_sdks_in_background`` imports it meanwhile. What can be
    wrong with the settings is still said at once by ``create_llm_client``.
    """

    def __init__(self, build: Callable[[], Any]) -> None:
        self._build = build
        self._built: Any = None

    def __getattr__(self, name: str) -> Any:
        # Two first uses at once would build two clients, which is harmless.
        if self._built is None:
            self._built = self._build()
        return getattr(self._built, name)


def _openai_client_on_first_use(*args: Any, **kwargs: Any) -> Any:
    return _DeferredSDKClient(functools.partial(_build_openai_client, *args, **kwargs))


def create_llm_client(provider: str, credentials: dict[str, str], verbose: bool = False, *, defer_sdk: bool = False) -> Any:
    """Instantiate an LLM client for the given provider using provided credentials.

    With ``defer_sdk`` the provider SDK is imported at the first request instead of now.
    """
    build_openai = _openai_client_on_first_use if defer_sdk else _build_openai_client
    normalized_provider = normalize_provider(provider)
    if normalized_provider == CLAUDE_AGENT_PROVIDER:
        from kernel.providers.claude_agent import ClaudeAgentClient
        return ClaudeAgentClient()
    if normalized_provider == CHATGPT_PROVIDER:
        from kernel.providers.chatgpt_client import ChatGPTClient
        return ChatGPTClient()
    if normalized_provider == OPENAI_PROVIDER:
        api_key = credentials.get(OPENAI_API_KEY_KEY, "").strip()
        if not api_key:
            raise RuntimeError("OpenAI API key is missing.")
        return build_openai(api_key)

    if normalized_provider == OMNIROUTE_PROVIDER:
        api_key = credentials.get(OMNIROUTE_API_KEY_KEY, "").strip()
        if not api_key:
            raise RuntimeError(
                "OmniRoute API key is missing. Copy it from OmniRoute Dashboard -> Endpoints."
            )
        base_url = credentials.get(OMNIROUTE_BASE_URL_KEY, "").strip()
        if not base_url:
            base_url = OMNIROUTE_DEFAULT_BASE_URL
        return build_openai(
            api_key, base_url=base_url, headers=headers_from_json(credentials.get(OMNIROUTE_HEADERS_KEY))
        )

    if normalized_provider == OPENROUTER_PROVIDER:
        api_key = credentials.get(OPENROUTER_API_KEY_KEY, "").strip()
        if not api_key:
            raise RuntimeError(
                "OpenRouter API key is missing. Get one at https://openrouter.ai/keys."
            )
        base_url = credentials.get(OPENROUTER_BASE_URL_KEY, "").strip()
        if not base_url:
            base_url = OPENROUTER_DEFAULT_BASE_URL
        return build_openai(api_key, base_url=base_url)

    if normalized_provider == ANTHROPIC_PROVIDER:
        api_key = credentials.get(ANTHROPIC_API_KEY_KEY, "").strip()
        if not api_key:
            raise RuntimeError(
                "Anthropic API key is missing. Get one at https://console.anthropic.com/."
            )
        base_url = credentials.get(ANTHROPIC_BASE_URL_KEY, "").strip()
        if not base_url:
            base_url = ANTHROPIC_DEFAULT_BASE_URL
        return AnthropicCompatibleClient(api_key=api_key, base_url=base_url, verbose=verbose, defer_sdk=defer_sdk)

    if normalized_provider == DEEPSEEK_PROVIDER:
        api_key = credentials.get(DEEPSEEK_API_KEY_KEY, "").strip()
        if not api_key:
            raise RuntimeError(
                "DeepSeek API key is missing. Get one at https://platform.deepseek.com/."
            )
        base_url = credentials.get(DEEPSEEK_BASE_URL_KEY, "").strip()
        if not base_url:
            base_url = DEEPSEEK_DEFAULT_BASE_URL
        return build_openai(api_key, base_url=base_url)

    if normalized_provider in MANUAL_OPENAI_PROVIDERS:
        config = MANUAL_OPENAI_PROVIDERS[normalized_provider]
        api_key = (_LOCAL_SDK_PLACEHOLDER if normalized_provider == OLLAMA_PROVIDER
                   else credentials.get(config["api_key_key"], "").strip())
        if not api_key:
            raise RuntimeError(f"{config['label']} API key is missing.")
        base_url = credentials.get(config["base_url_key"], "").strip() or config["default_base_url"]
        if not base_url:
            raise RuntimeError(
                f"{config['label']} has no base URL configured. Set "
                f"{config['base_url_key']} (e.g. your workspace's serving-endpoints URL)."
            )
        return build_openai(api_key, base_url=base_url)

    if is_custom_provider(normalized_provider):
        name = extract_custom_provider_name(normalized_provider)
        from kernel.config.user_config import get_custom_provider_by_name
        info = get_custom_provider_by_name(name)
        if not info:
            raise RuntimeError(
                f"Custom provider '{name}' is not configured. "
                f"Use /provider to create it."
            )
        api_key = info.get("api_key", "").strip()
        base_url = info.get("base_url", "").strip()
        if not base_url:
            raise RuntimeError(
                f"Custom provider '{name}' has no base URL configured."
            )
        # A custom endpoint may need no authentication (the creation dialog lets
        # the key be skipped). Both SDK clients still demand a non-empty api_key,
        # so pass a placeholder the local endpoint ignores.
        if not api_key:
            api_key = "not-needed"
        protocol = info.get("protocol", "openai").strip()
        if protocol == "anthropic":
            return AnthropicCompatibleClient(api_key=api_key, base_url=base_url, verbose=verbose, defer_sdk=defer_sdk)
        return build_openai(api_key, base_url=base_url, headers=info.get("headers"))

    _configure_freeflow_logging(verbose)
    return FreeFlowCompatibleClient(
        gemini_api_key=credentials.get(GEMINI_API_KEY_KEY),
        groq_api_key=credentials.get(GROQ_API_KEY_KEY),
        verbose=verbose,
    )


def _configure_freeflow_logging(verbose: bool) -> None:
    """Configure logging for the FreeFlow client."""
    freeflow_logger = logging.getLogger("freeflow_llm")
    freeflow_logger.setLevel(logging.INFO if verbose else logging.ERROR)
    freeflow_logger.propagate = False
    if verbose and not freeflow_logger.handlers:
        handler = logging.StreamHandler()
        handler.setLevel(logging.INFO)
        freeflow_logger.addHandler(handler)


class _ChatNamespace:
    def __init__(self, owner: "FreeFlowCompatibleClient") -> None:
        self.completions = _CompletionsNamespace(owner)


class _CompletionsNamespace:
    def __init__(self, owner: "FreeFlowCompatibleClient") -> None:
        self._owner = owner

    def create(self, **kwargs: Any):
        model = normalize_model_name(FREEFLOW_PROVIDER, str(kwargs.get("model", "")).strip())
        if not model:
            raise RuntimeError("FreeFlow LLM requires a model name.")

        if kwargs.get("response_format") is not None:
            raise UnsupportedProviderFeatureError(
                "response_format=json_object is not supported by FreeFlow LLM"
            )

        messages = kwargs.get("messages")
        if not isinstance(messages, list) or not messages:
            raise RuntimeError("FreeFlow LLM requires a non-empty messages list.")

        normalized_messages = [
            {
                "role": str(item.get("role", "user")),
                "content": str(item.get("content", "")),
            }
            for item in messages
            if isinstance(item, dict)
        ]
        if not normalized_messages:
            raise RuntimeError("FreeFlow LLM requires serializable chat messages.")

        stream = bool(kwargs.get("stream", False))
        request_kwargs = {
            "messages": normalized_messages,
            "max_tokens": kwargs.get("max_tokens"),
            "model": model,
        }
        # Reasoning effort reaches only Groq's request body (gpt-oss models);
        # the Gemini backend has no equivalent knob and drops extra kwargs.
        reasoning_effort = str(kwargs.get("reasoning_effort", "")).strip()
        if reasoning_effort and infer_freeflow_backend(model) == "groq":
            request_kwargs["reasoning_effort"] = reasoning_effort
        client = self._owner.build_client_for_model(model)
        try:
            if stream:
                return client.chat_stream(**request_kwargs)
            return client.chat(**request_kwargs)
        except Exception as error:
            self._owner.register_backend_failure(model, error)
            raise


class _AnthropicChatNamespace:
    """Minic the ``client.chat.completions`` attribute chain for Anthropic."""

    def __init__(self, owner: "AnthropicCompatibleClient") -> None:
        self.completions = _AnthropicCompletionsNamespace(owner)


_ANTHROPIC_DIRECT_HOST = "api.anthropic.com"
_CACHE_BREAKPOINT = {"type": "ephemeral"}


# Used when the price table does not know the model's output ceiling.
_FALLBACK_MAX_OUTPUT_TOKENS = 8192
# The SDK refuses a non-streaming request that could run past ten minutes
# (3600 s * max_tokens / 128000 > 600 s), so a larger ceiling needs a stream.
_NONSTREAMING_MAX_TOKENS = 21_333
# Legacy thinking must leave room for the answer after its budget.
_THINKING_ANSWER_ROOM = 4096


def _output_ceiling(model: str, *, stream: bool) -> int:
    """The max_tokens to ask for when the caller names none: the most the model can write.

    The agent states no limit of its own, and a low default cuts off the
    arguments of a large write_file mid-way.
    """
    from kernel.llm.pricing import lookup_max_output_tokens

    ceiling = lookup_max_output_tokens("anthropic", model) or _FALLBACK_MAX_OUTPUT_TOKENS
    return ceiling if stream else _nonstreaming_cap(model, ceiling)


def _nonstreaming_cap(model: str, tokens: int) -> int:
    from anthropic._constants import MODEL_NONSTREAMING_TOKENS

    return min(tokens, _NONSTREAMING_MAX_TOKENS, MODEL_NONSTREAMING_TOKENS.get(model, tokens))


def _fit_nonstreaming(request_kwargs: dict[str, Any]) -> None:
    """Bring max_tokens, and a legacy thinking budget under it, within what the SDK sends without a stream."""
    capped = _nonstreaming_cap(request_kwargs["model"], request_kwargs["max_tokens"])
    request_kwargs["max_tokens"] = capped
    thinking = request_kwargs.get("thinking")
    if thinking and thinking.get("type") == "enabled":
        thinking["budget_tokens"] = min(int(thinking["budget_tokens"]), capped - _THINKING_ANSWER_ROOM)


def _is_anthropic_direct(base_url: str) -> bool:
    """True for Anthropic's own endpoint, whatever the port, path or trailing slash.

    A bare ``api.anthropic.com`` has no scheme, so urlparse would file it under
    the path and report no host; the prefix makes it a netloc.
    """
    target = base_url if "//" in base_url else f"//{base_url}"
    return urlparse(target).hostname == _ANTHROPIC_DIRECT_HOST


def _cached_system_blocks(system: str) -> list[dict[str, Any]]:
    """The system prompt as text blocks, each ending in a breakpoint.

    A prompt with a style tail becomes two blocks, the part every style shares
    and the tail: runs that differ only in style then read the same cache entry
    for the shared part. A prompt without a tail, or one that is all tail
    (an empty text block is rejected), stays a single block.
    """
    shared, tail = split_style_tail(system)
    if not tail or not shared.strip():
        return [{"type": "text", "text": system, "cache_control": _CACHE_BREAKPOINT}]
    return [
        {"type": "text", "text": shared, "cache_control": _CACHE_BREAKPOINT},
        {"type": "text", "text": tail, "cache_control": _CACHE_BREAKPOINT},
    ]


def _with_prompt_cache(
    system: str | None, messages: list[dict[str, Any]]
) -> tuple[Any, list[dict[str, Any]]]:
    """Mark the stable prefix of a request for Anthropic prompt caching.

    The request carries at most four breakpoints: the last tool (set by the
    caller), the shared part of the system prompt, its end, and the last
    message. The system prompt is the same on every step of a run. The last
    message is marked only when the conversation has more than one: a lone,
    changing user message would pay the 1.25x cache write on every call and
    never be read back. Content blocks are copied, never mutated, because they
    may be the caller's own history objects.
    """
    cached_system: Any = system
    if system:
        cached_system = _cached_system_blocks(system)
    if len(messages) < 2:
        return cached_system, messages

    last = messages[-1]
    content = last["content"]
    if isinstance(content, str):
        blocks: list[dict[str, Any]] = [{"type": "text", "text": content}]
    else:
        blocks = [dict(block) for block in content]
    if not blocks or blocks[-1].get("text") == "":
        return cached_system, messages
    blocks[-1]["cache_control"] = _CACHE_BREAKPOINT
    return cached_system, [*messages[:-1], {**last, "content": blocks}]


class ModelRefused(RuntimeError):
    """A safety classifier stopped the reply: the API calls it a success, and nothing in it may be used.

    The classifier's own explanation is kept beside the message, not in it: the core tells errors apart by
    words in their text, and a free sentence could hold any of them. ``vendor`` is None when only the
    provider's filter is known to have acted, not whose it is.
    """

    def __init__(self, details: Any, *, vendor: str | None = "Claude") -> None:
        category = getattr(details, "category", None)
        reason = f" ({category})" if category else ""
        self.english = (
            f"{vendor or 'The provider'}'s safety check stopped this answer{reason}. Nothing from it was run. Word the request "
            "differently or choose another model with /model."
        )
        self.russian = (
            f"Проверка безопасности {vendor or 'провайдера'} остановила этот ответ{reason}. Ничего из него не выполнено. "
            "Сформулируй запрос иначе или выбери другую модель через /model."
        )
        super().__init__(f"{self.english} / {self.russian}")
        self.explanation = redact_text(str(getattr(details, "explanation", None) or ""))
        if self.explanation:
            self.english += f" Anthropic: {self.explanation}"
            self.russian += f" Anthropic: {self.explanation}"


# Models that answered a forced tool_choice with a 400. Learned from the
# refusal, not from a list of ids, and kept for the process.
_FORCED_CHOICE_REFUSED: set[str] = set()


def _forced_choice(request_kwargs: dict[str, Any]) -> bool:
    return (request_kwargs.get("tool_choice") or {}).get("type") in ("any", "tool")


def _refuses_forced_choice(error: Exception, request_kwargs: dict[str, Any]) -> bool:
    import anthropic

    return (
        _forced_choice(request_kwargs)
        and isinstance(error, anthropic.BadRequestError)
        and "tool_choice" in str(error).casefold()
    )


def _allow_model_to_choose(request_kwargs: dict[str, Any]) -> None:
    _FORCED_CHOICE_REFUSED.add(request_kwargs["model"])
    request_kwargs["tool_choice"] = {"type": "auto"}


class _AnthropicCompletionsNamespace:
    """Translate OpenAI-style ``chat.completions.create(**kwargs)`` to Anthropic Messages API."""

    def __init__(self, owner: "AnthropicCompatibleClient") -> None:
        self._owner = owner

    def create(self, **kwargs: Any):
        model = str(kwargs.get("model", "")).strip()
        if not model:
            raise RuntimeError("Anthropic provider requires a model name.")

        # Anthropic does not support response_format
        if kwargs.get("response_format") is not None:
            raise UnsupportedProviderFeatureError(
                "response_format=json_object is not supported by Anthropic"
            )

        messages = kwargs.get("messages")
        if not isinstance(messages, list) or not messages:
            raise RuntimeError("Anthropic provider requires a non-empty messages list.")

        # ── Extract system prompt ─────────────────────────────────
        from kernel.llm.anthropic_wire import history_to_anthropic

        system = None
        chat_items: list[dict[str, Any]] = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            if str(item.get("role", "")).casefold() == "system" and "added_tools" not in item:
                system = str(item.get("content", ""))
            else:
                chat_items.append(item)
        user_messages = history_to_anthropic(chat_items, model=model)

        if not user_messages:
            # If all messages were system, create a minimal user message
            user_messages = [{"role": "user", "content": "(empty)"}]

        # ── Build request kwargs ──────────────────────────────────
        stream = bool(kwargs.get("stream", False))
        request_kwargs: dict[str, Any] = {
            "model": model,
            "messages": user_messages,
            "max_tokens": kwargs.get("max_tokens")
            or kwargs.get("max_completion_tokens")
            or _output_ceiling(model, stream=stream),
        }
        # Gateways that speak the Anthropic protocol may reject cache_control,
        # so only Anthropic's own endpoint gets breakpoints.
        direct = _is_anthropic_direct(self._owner._base_url)
        if direct:
            system, request_kwargs["messages"] = _with_prompt_cache(system, user_messages)
        if system:
            request_kwargs["system"] = system

        tools = kwargs.get("tools")
        if tools:
            from kernel.llm.anthropic_wire import tools_to_anthropic

            request_kwargs["tools"] = tools_to_anthropic(tools)
            if direct:
                # The fourth breakpoint, with the shared system part, the end of
                # system and the last message. Tools render before the system
                # prompt, so this one covers the tool list alone and survives a
                # system change.
                request_kwargs["tools"][-1]["cache_control"] = _CACHE_BREAKPOINT

        effort = kwargs.get("reasoning_effort")
        if effort:
            from kernel.llm.reasoning_effort import THINKING_STYLE_KEY, anthropic_request_config

            controls = anthropic_request_config(
                model, str(effort), kwargs.get(THINKING_STYLE_KEY)
            )
            thinking = controls.get("thinking")
            if thinking is not None:
                request_kwargs["thinking"] = thinking
            output_config = controls.get("output_config")
            if output_config is not None:
                request_kwargs["output_config"] = output_config
            # Legacy extended thinking requires max_tokens to exceed the thinking budget.
            # Adaptive thinking uses output_config.effort and has no budget_tokens cap.
            if thinking and thinking.get("type") == "enabled":
                budget = int(thinking["budget_tokens"])
                if request_kwargs["max_tokens"] <= budget:
                    request_kwargs["max_tokens"] = budget + _THINKING_ANSWER_ROOM
        if tools:
            from kernel.llm.anthropic_wire import replays_tool_use_without_thinking, tool_choice_to_anthropic

            thinking_type = (request_kwargs.get("thinking") or {}).get("type")
            if thinking_type == "enabled" and replays_tool_use_without_thinking(request_kwargs["messages"]):
                # A model with a thinking budget wants the signed thinking block of
                # every replayed tool_use turn. A history that lost one (an old
                # session, blocks dropped after an edit of the prefix) runs this
                # step without thinking instead of failing with a 400.
                del request_kwargs["thinking"]
                thinking_type = None
            choice = tool_choice_to_anthropic(
                kwargs.get("tool_choice"), thinking=thinking_type in ("enabled", "adaptive")
            )
            if choice is not None:
                request_kwargs["tool_choice"] = choice
            if _forced_choice(request_kwargs) and model in _FORCED_CHOICE_REFUSED:
                request_kwargs["tool_choice"] = {"type": "auto"}
        if "stop" in kwargs and kwargs["stop"]:
            request_kwargs["stop_sequences"] = (
                [kwargs["stop"]] if isinstance(kwargs["stop"], str) else list(kwargs["stop"])
            )

        if not stream:
            _fit_nonstreaming(request_kwargs)

        headers = dict(kwargs.get("extra_headers") or {})
        if any(message["role"] == "system" for message in request_kwargs["messages"]):
            named = next((name for name in headers if name.lower() == "anthropic-beta"), None)
            own = headers.pop(named) if named else ""
            headers["anthropic-beta"] = ",".join(filter(None, (own, "inline-tools-2026-09-15")))
        if headers:
            request_kwargs["extra_headers"] = headers
        if kwargs.get("timeout") is not None:
            request_kwargs["timeout"] = kwargs["timeout"]

        client = self._owner._create_client()
        if stream:
            return self._stream_response(client, request_kwargs)
        try:
            try:
                response = client.messages.create(**request_kwargs)
            except Exception as error:
                if not _refuses_forced_choice(error, request_kwargs):
                    raise
                _allow_model_to_choose(request_kwargs)
                response = client.messages.create(**request_kwargs)
        except Exception as error:
            # Map Anthropic exceptions to OpenAI types for uniform error handling
            raise self._owner._map_error(error) from error
        if getattr(response, "stop_reason", None) == "refusal":
            raise ModelRefused(getattr(response, "stop_details", None))
        return self._owner._normalize_response(response)

    def _stream_response(self, client, request_kwargs: dict[str, Any]):
        """Stream Anthropic events, yielding OpenAI-compatible chunk objects.

        Usage is split across two events: message_start carries the input and
        cache counters, message_delta the output count, which is cumulative
        (each event restates the total so far), so it is assigned, never added.
        It goes out as a final choices-less chunk, the shape OpenAI streams use;
        the same chunk carries the signed thinking blocks, taken from the message
        the SDK assembled (it is the one that collects each block's signature).
        """
        from kernel.llm.anthropic_wire import signed_thinking

        start_usage: Any = None
        output_tokens: Any = None
        tool_args: dict[int, bool] = {}
        thinking: list[dict[str, Any]] = []
        started = False
        while True:
            try:
                with client.messages.stream(**request_kwargs) as stream:
                    for event in stream:
                        started = True
                        event_type = getattr(event, "type", None)
                        if event_type == "message_start":
                            start_usage = getattr(getattr(event, "message", None), "usage", None)
                            output_tokens = getattr(start_usage, "output_tokens", None)
                        elif event_type == "message_delta":
                            delta_output = getattr(getattr(event, "usage", None), "output_tokens", None)
                            if delta_output is not None:
                                output_tokens = delta_output
                            delta = getattr(event, "delta", None)
                            if getattr(delta, "stop_reason", None) == "refusal":
                                raise ModelRefused(getattr(delta, "stop_details", None))
                        chunk = self._owner._normalize_stream_chunk(event, tool_args)
                        if chunk is not None:
                            yield chunk
                    final_message = getattr(stream, "get_final_message", None)
                    if final_message is not None:
                        thinking = signed_thinking(final_message().content)
                break
            except ModelRefused:
                raise
            except Exception as error:
                # A refusal comes before the first event, so asking again repeats nothing.
                if not started and _refuses_forced_choice(error, request_kwargs):
                    _allow_model_to_choose(request_kwargs)
                    continue
                raise self._owner._map_error(error) from error
        if start_usage is None and not thinking:
            return
        from types import SimpleNamespace

        usage = None
        if start_usage is not None:
            usage = _anthropic_usage_counts(
                getattr(start_usage, "input_tokens", None),
                getattr(start_usage, "cache_read_input_tokens", None),
                getattr(start_usage, "cache_creation_input_tokens", None),
                output_tokens,
            )
        yield SimpleNamespace(choices=[], usage=usage, thinking_blocks=thinking)


def _finish_reason(stop_reason: Any) -> Any:
    """Anthropic's stop_reason in OpenAI's words, so the core reads every provider alike."""
    return {"tool_use": "tool_calls", "max_tokens": "length"}.get(stop_reason, stop_reason)


def _tool_call_chunk(index: int, *, id: str | None, name: str | None, arguments: str) -> Any:
    """One OpenAI-style streamed tool-call fragment; only the first carries id and name."""
    from types import SimpleNamespace

    piece = SimpleNamespace(
        index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments)
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[piece]))])


def _anthropic_usage_counts(input_tokens: Any, cache_read: Any, cache_write: Any, output_tokens: Any) -> Any:
    """OpenAI-shaped usage from Anthropic's counters.

    Anthropic reports ``input_tokens`` *without* the cached parts, OpenAI's
    ``prompt_tokens`` includes them: add both cache counters so the total is the
    whole prompt and ``prompt_tokens >= cached + written`` holds. A missing
    counter is 0 (the SDK sends None for cache fields on models without caching).
    """
    from types import SimpleNamespace

    def count(value: Any) -> int:
        return value if type(value) is int and value >= 0 else 0

    read, write = count(cache_read), count(cache_write)
    return SimpleNamespace(
        prompt_tokens=count(input_tokens) + read + write,
        completion_tokens=count(output_tokens),
        prompt_tokens_details=SimpleNamespace(cached_tokens=read),
        cache_write_tokens=write,
    )


class AnthropicCompatibleClient:
    """Adapts the Anthropic SDK to the OpenAI-compatible interface.

    Wraps ``anthropic.Anthropic().messages.create()`` so the agent's
    existing ``client.chat.completions.create(**kwargs)`` calls work
    unchanged.  Handles:

    * System prompt → top-level ``system`` parameter
    * Messages without the ``system`` role
    * Response → ``.choices[0].message.content``
    * Streaming → ``.choices[0].delta.content`` chunks
    * Error mapping (Anthropic → OpenAI exception types)
    * Custom ``base_url`` for Anthropic-compatible endpoints
    """

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        verbose: bool = False,
        *,
        defer_sdk: bool = False,
    ) -> None:
        if not api_key or not api_key.strip():
            raise RuntimeError("Anthropic API key is required.")

        self._api_key = api_key.strip()
        self._base_url = (base_url or "https://api.anthropic.com").strip()
        self._verbose = verbose
        self.chat = _AnthropicChatNamespace(self)
        self._client: Any = None
        if not defer_sdk:
            self._create_client()

    def _create_client(self):
        """The SDK client, built now when it was left for the first request."""
        if self._client is None:
            try:
                anthropic = import_sdk("anthropic")
            except ImportError as error:
                raise RuntimeError(
                    "Anthropic SDK is not installed. Install dependency 'anthropic'."
                ) from error
            self._client = anthropic.Anthropic(api_key=self._api_key, base_url=self._base_url)
        return self._client

    def _normalize_response(self, response) -> Any:
        """Convert Anthropic response to an object that looks like an OpenAI completion."""
        from types import SimpleNamespace

        from kernel.llm.anthropic_wire import signed_thinking

        text = ""
        tool_calls: list[Any] = []
        for block in getattr(response, "content", None) or []:
            if getattr(block, "type", None) == "tool_use":
                tool_calls.append(
                    SimpleNamespace(
                        id=block.id,
                        type="function",
                        function=SimpleNamespace(name=block.name, arguments=json.dumps(block.input)),
                    )
                )
            elif hasattr(block, "text"):
                text += block.text
        usage = getattr(response, "usage", None)
        stop_reason = getattr(response, "stop_reason", None)
        blocks = getattr(response, "content", None) or []
        # A reply cut by the limit while writing a call carries that call with
        # whatever input had arrived, and the response cannot tell that from a
        # whole one; Anthropic's advice is to treat a last tool_use block under
        # max_tokens as unfinished.
        last_call_open = (
            stop_reason == "max_tokens" and bool(blocks) and getattr(blocks[-1], "type", None) == "tool_use"
        )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=text, tool_calls=tool_calls or None, thinking_blocks=signed_thinking(blocks)
                    ),
                    finish_reason=_finish_reason(stop_reason),
                    last_call_open=last_call_open,
                )
            ],
            usage=None
            if usage is None
            else _anthropic_usage_counts(
                getattr(usage, "input_tokens", None),
                getattr(usage, "cache_read_input_tokens", None),
                getattr(usage, "cache_creation_input_tokens", None),
                getattr(usage, "output_tokens", None),
            ),
        )

    def _normalize_stream_chunk(self, event, tool_args: dict[int, bool]) -> Any | None:
        """Convert an Anthropic streaming event to an OpenAI-like chunk, or None.

        ``tool_args`` maps each open tool_use block to whether any argument
        text has arrived for it; it is the caller's, one per stream.
        """
        from types import SimpleNamespace
        event_type = getattr(event, "type", None)
        if event_type == "content_block_start":
            block = getattr(event, "content_block", None)
            if getattr(block, "type", None) == "tool_use":
                tool_args[event.index] = False
                return _tool_call_chunk(event.index, id=block.id, name=block.name, arguments="")
        elif event_type == "content_block_stop":
            # A tool with no parameters streams no JSON at all; its arguments
            # are the empty object, which the consumer cannot tell from a lost
            # stream unless it is said here.
            if tool_args.pop(getattr(event, "index", None), True) is False:
                return _tool_call_chunk(event.index, id=None, name=None, arguments="{}")
        elif event_type == "content_block_delta":
            delta = getattr(event, "delta", None)
            if getattr(delta, "type", None) == "input_json_delta":
                if not delta.partial_json:
                    return None
                tool_args[event.index] = True
                return _tool_call_chunk(event.index, id=None, name=None, arguments=delta.partial_json)
            if delta and getattr(delta, "text", None):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content=delta.text)
                        )
                    ]
                )
            if delta and getattr(delta, "thinking", None):
                # Surface extended-thinking tokens on the reasoning channel so
                # the live panel shows them; they are not part of the answer.
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=None,
                                reasoning_content=delta.thinking,
                            )
                        )
                    ]
                )
        elif event_type == "message_delta":
            # The final event with stop_reason — send an empty delta with finish_reason
            stop_reason = getattr(getattr(event, "delta", None), "stop_reason", None) or getattr(
                event, "stop_reason", None
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=None),
                        finish_reason=_finish_reason(stop_reason),
                        # A block that never reached its stop event was cut mid-call.
                        last_call_open=stop_reason == "max_tokens" and bool(tool_args),
                    )
                ]
            )
        return None

    def _map_error(self, error: Exception) -> Exception:
        """Wrap an Anthropic error with a clear message.

        We intentionally do NOT try to construct OpenAI exception types
        (APIStatusError / BadRequestError / etc.) because their constructors
        require httpx.Response and body keyword arguments that are not
        available from the Anthropic SDK. The status goes along: the core
        tells a refused request from an outage by it.
        """
        import anthropic

        kinds = (
            (anthropic.AuthenticationError, "authentication failed"),
            (anthropic.PermissionDeniedError, "permission denied"),
            (anthropic.NotFoundError, "model/endpoint not found"),
            (anthropic.RateLimitError, "rate limit exceeded"),
            (anthropic.BadRequestError, "bad request"),
            (anthropic.APIConnectionError, "connection error"),
            (anthropic.InternalServerError, "server error"),
        )
        said = next((words for kind, words in kinds if isinstance(error, kind)), "API error")
        mapped = RuntimeError(f"Anthropic {said}: {redact_text(str(error))}")
        mapped.status_code = getattr(error, "status_code", None)
        return mapped


class FreeFlowCompatibleClient:
    def __init__(
        self,
        gemini_api_key: str | None = None,
        groq_api_key: str | None = None,
        verbose: bool = False,
    ) -> None:
        try:
            from freeflow_llm import FreeFlowClient  # type: ignore
            from freeflow_llm.providers.gemini import GeminiProvider  # type: ignore
            from freeflow_llm.providers.groq import GroqProvider  # type: ignore
        except ImportError as error:
            raise RuntimeError(
                "FreeFlow LLM is not installed. Install dependency 'freeflow-llm'."
            ) from error

        self._freeflow_client_cls = FreeFlowClient
        self._verbose = verbose
        self._providers: list[tuple[str, Any]] = []
        self._disabled_backends: set[str] = set()

        if isinstance(gemini_api_key, str) and gemini_api_key.strip():
            self._providers.append(("gemini", GeminiProvider(api_key=gemini_api_key.strip())))
        if isinstance(groq_api_key, str) and groq_api_key.strip():
            self._providers.append(("groq", GroqProvider(api_key=groq_api_key.strip())))

        if not self._providers:
            raise RuntimeError(
                "FreeFlow LLM requires at least one configured key: Gemini or Groq."
            )

        self.chat = _ChatNamespace(self)

    def build_client_for_model(self, model: str):
        preferred_backend = infer_freeflow_backend(model)
        return self._freeflow_client_cls(
            providers=self._ordered_providers(preferred_backend, model),
            verbose=self._verbose,
        )

    def register_backend_failure(self, model: str, error: Exception) -> None:
        backend = infer_freeflow_backend(model)
        if not backend:
            return
        lowered = str(error).casefold()
        terminal_markers = (
            "invalid api key",
            "authentication",
            "unauthorized",
            "no healthy backend available",
            "unavailable or misconfigured",
        )
        if any(marker in lowered for marker in terminal_markers):
            self._disabled_backends.add(backend)

    def _ordered_providers(self, preferred_backend: str | None, model: str) -> list[Any]:
        if preferred_backend:
            compatible = [
                provider
                for backend_name, provider in self._providers
                if backend_name == preferred_backend and backend_name not in self._disabled_backends
            ]
            if compatible:
                return compatible
            # The preferred backend is configured but currently disabled (e.g. auth failure).
            is_configured = preferred_backend in {
                backend_name for backend_name, _provider in self._providers
            }
            fallback_providers = [
                provider
                for backend_name, provider in self._providers
                if backend_name != preferred_backend and backend_name not in self._disabled_backends
            ]
            if is_configured and not fallback_providers:
                raise RuntimeError(
                    f"No healthy backend available for model '{model}'. "
                    f"Backend '{preferred_backend}' is unavailable or misconfigured. "
                    f"Check your API key for {preferred_backend.capitalize()}."
                )
            if fallback_providers:
                return fallback_providers

        preferred: list[Any] = []
        fallback: list[Any] = []
        for backend_name, provider in self._providers:
            if backend_name in self._disabled_backends:
                continue
            if preferred_backend and backend_name == preferred_backend:
                preferred.append(provider)
            else:
                fallback.append(provider)

        ordered = preferred + fallback
        if not ordered:
            raise RuntimeError("FreeFlow LLM has no available providers for the selected model.")
        return ordered
