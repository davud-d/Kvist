# -*- coding: utf-8 -*-
"""Headless, LLM-free snapshot of the saved run configuration for frontends.

Frontends must never read ``~/.kvist/config.json`` directly. This module is the
supported core boundary that answers "what would the next run actually use?"
without a model call or network round-trip: the saved default provider and role,
and, for every known provider, its resolved default models, the user's saved
model overrides, whether the required API credentials are present, and the
selectable model options. The GUI renders this so the Run configuration dialog
stops hiding everything behind opaque "saved" placeholders.
"""
from __future__ import annotations

from typing import Any

from kernel.config.brand_icons import model_icon, provider_icon
from kernel.llm.catalog import CATALOG
from kernel.llm.llm_clients import (
    CUSTOM_PROVIDER_PREFIX,
    MANUAL_OPENAI_PROVIDERS,
    MODEL_ROLES,
    get_model_options,
    normalize_provider,
    provider_label,
    required_secret_keys_for_provider,
    resolve_models_for_provider,
)
from kernel.llm.model_names import model_names
from kernel.llm.reasoning_effort import normalize_effort
from kernel.config.user_config import (
    get_custom_providers,
    get_saved_models,
    get_saved_provider,
    get_saved_reasoning_effort,
    get_saved_role,
    load_available_credentials,
    secret_label_for_key,
)

# The providers the GUI offers as first-class choices, in catalog order, then the
# rest of the manual tier. Custom providers are appended separately because their
# credentials and models live in their own config block rather than in the shared
# secret/model keys.
_BUILTIN_PROVIDERS: tuple[str, ...] = tuple(CATALOG["listed_first"]) + tuple(
    provider for provider in MANUAL_OPENAI_PROVIDERS if provider not in CATALOG["listed_first"]
)


def _with_icons(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The selectable models, each naming the brand of its maker (a frontend draws the logo)."""
    return [{**option, "icon": model_icon(str(option.get("value", "")))} for option in options]


def _model_icons(*groups: Any) -> dict[str, str]:
    """Brand slug for every model id a provider mentions: its defaults, saved overrides and options."""
    icons: dict[str, str] = {}
    for group in groups:
        values = group.values() if isinstance(group, dict) else [item.get("value") for item in group]
        for value in values:
            model = str(value or "").strip()
            if model and model_icon(model):
                icons[model] = model_icon(model)
    return icons


def _model_names(provider: str, *groups: Any) -> dict[str, str]:
    """Readable name of every model id a provider mentions, as ``_model_icons`` lists them."""
    names: dict[str, str] = {}
    for group in groups:
        values = group.values() if isinstance(group, dict) else [item.get("value") for item in group]
        names.update(model_names((str(value or "").strip() for value in values), provider))
    return names


def _empty_roles() -> dict[str, str]:
    return {role: "" for role in MODEL_ROLES}


def _builtin_summary(provider: str) -> dict[str, Any]:
    normalized = normalize_provider(provider)
    saved_models = get_saved_models(normalized)
    resolved, _warnings = resolve_models_for_provider(normalized, saved_models)
    # Providers with no built-in defaults (OmniRoute/OpenRouter) leave roles
    # unresolved until the user types a model; the dialog must ask for one.
    manual = any(not resolved.get(role) for role in MODEL_ROLES)
    required = required_secret_keys_for_provider(normalized, tuple(resolved.values()))
    present = load_available_credentials(required)
    missing = [secret_label_for_key(key) for key in required if key not in present]
    if normalized == "chatgpt":
        from kernel.providers.chatgpt_auth import has_credentials
        missing = [] if has_credentials() else ["Continue with ChatGPT / Войти через ChatGPT"]
    if normalized == "claude-agent":
        from kernel.providers.claude_agent import has_credentials
        missing = [] if has_credentials() else ["Continue with Claude / Войти через Claude"]
    defaults = {role: resolved.get(role, "") for role in MODEL_ROLES}
    saved = {role: saved_models.get(role, "") for role in MODEL_ROLES}
    options = _with_icons(get_model_options(normalized))
    return {
        "auth_type": {"chatgpt": "oauth", "claude-agent": "oauth", "ollama": "none"}.get(normalized, "api_key"),
        "id": normalized,
        "label": provider_label(normalized),
        "icon": provider_icon(normalized),
        "custom": False,
        "requires_manual_models": manual,
        "defaults": defaults,
        "saved_models": saved,
        "options": options,
        "model_icons": _model_icons(defaults, saved, options),
        "model_names": _model_names(normalized, defaults, saved, options),
        "has_credentials": not missing,
        "missing_keys": missing,
    }


def _custom_summary(name: str, info: dict[str, Any]) -> dict[str, Any]:
    provider_id = f"{CUSTOM_PROVIDER_PREFIX}{name}"
    models = info.get("models") if isinstance(info.get("models"), dict) else {}
    saved_models = {role: str(models.get(role, "")).strip() for role in MODEL_ROLES}
    # Custom providers store their key inside the provider block, so credential
    # presence is a direct field check rather than a shared-secret lookup.
    has_key = bool(str(info.get("api_key", "")).strip())
    return {
        "id": provider_id,
        "label": provider_label(provider_id),
        "icon": "",
        "custom": True,
        "requires_manual_models": True,
        "defaults": saved_models,
        "saved_models": saved_models,
        "options": [],
        "model_icons": _model_icons(saved_models),
        "model_names": _model_names(provider_id, saved_models),
        "base_url": str(info.get("base_url", "")).strip(),
        "has_credentials": has_key,
        "missing_keys": [] if has_key else ["API key"],
    }


def build_config_info() -> dict[str, Any]:
    """Return a JSON-serialisable snapshot of the saved run configuration."""
    providers = [_builtin_summary(name) for name in _BUILTIN_PROVIDERS]
    custom = [
        _custom_summary(name, info)
        for name, info in sorted(get_custom_providers().items())
    ]
    return {
        "ok": True,
        "saved_provider": get_saved_provider(),
        "saved_role": get_saved_role() or "auto",
        "saved_effort": normalize_effort(get_saved_reasoning_effort()),
        "providers": providers,
        "custom_providers": custom,
    }
