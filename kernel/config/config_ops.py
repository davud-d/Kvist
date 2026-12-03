# -*- coding: utf-8 -*-
"""``--config-op`` set-effort / set-role / set-models: the saved choices a frontend changes outside a run.

A running core changes them with ``/effort``, ``/role`` and ``/models``; these serve a
frontend that has no core open (a settings page, the first-run screen). The native
program in ``kernel/session-rs`` answers the same operations the same way.
"""
from __future__ import annotations

from typing import Any

from kernel.config.config_info import build_config_info
from kernel.config.user_config import (
    save_models_for_provider,
    save_reasoning_effort,
    save_role_selection,
)
from kernel.llm.catalog import CATALOG
from kernel.llm.custom_provider import CustomProviderError
from kernel.llm.llm_clients import MODEL_ROLES, is_custom_provider, normalize_provider


def _text(raw: object, key: str) -> str:
    return str(raw.get(key, "")).strip() if isinstance(raw, dict) else ""


def set_effort(raw: object) -> dict[str, Any]:
    level = _text(raw, "level").casefold()
    levels = CATALOG["effort"]["levels"]
    if level not in levels:
        raise ValueError("Effort must be one of: " + ", ".join(levels))
    save_reasoning_effort(level)
    return {"ok": True, "effort": level}


def set_role(raw: object) -> dict[str, Any]:
    role = _text(raw, "role").casefold()
    roles = CATALOG["agent_roles"]
    if role not in roles:
        raise ValueError("Role must be one of: " + ", ".join(roles))
    save_role_selection(role)
    return {"ok": True, "role": role}


def set_models(raw: object) -> dict[str, Any]:
    """Save a provider's model per role; an empty role falls back to the provider's default."""
    provider = _text(raw, "provider")
    if not provider:
        raise CustomProviderError("A provider id is required.")
    normalized = normalize_provider(provider)
    if is_custom_provider(normalized):
        raise CustomProviderError("Use --config-op add-custom-provider for a custom provider.")
    given = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(given, dict):
        raise ValueError("Expected a JSON object with models by role.")
    models = {role: str(given.get(role) or "").strip() for role in MODEL_ROLES}
    save_models_for_provider(normalized, models)
    return {"ok": True, "provider": normalized, "models": models, "info": build_config_info()}
