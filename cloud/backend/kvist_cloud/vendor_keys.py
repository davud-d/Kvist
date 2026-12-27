# -*- coding: utf-8 -*-
"""The vendors' API keys behind the built-in models, as the operator pasted them in the admin panel.

Sealed with the Vault like the customers' own model keys. The panel's key wins over the server's env setting, so the
operator can rotate a key without touching the server. A key never leaves this module except into the vendor request
(``key_for``) and as a four-character tail (``tail``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import llm_catalog
from .config import Settings
from .models import VendorKey
from .secrets import SecretError, Vault, last4

log = logging.getLogger("kvist_cloud.vendor_keys")

# Not a vendor: one key there serves every model of the catalog, behind the vendors' own keys (llm_routes.py).
OPENROUTER = "openrouter"

NAMES = {
    OPENROUTER: "OpenRouter",
    "anthropic": "Anthropic", "deepseek": "DeepSeek", "openai": "OpenAI", "google": "Google", "moonshot": "Moonshot",
    "zai": "Z.ai", "qwen": "Qwen", "minimax": "MiniMax", "xai": "xAI", "mistral": "Mistral", "xiaomi": "Xiaomi",
    "bytedance": "ByteDance",
}


@dataclass(frozen=True, slots=True)
class Endpoint:
    wire: str  # "anthropic" | "openai"
    base_url: str


# Vendors the catalog does not carry yet, so the operator can paste keys ahead of time. TO BE VERIFIED against each
# vendor's docs before the first model of that vendor is enabled: the addresses are from memory, and the check below
# only reports what they answer.
EXTRA_ENDPOINTS: dict[str, Endpoint] = {
    OPENROUTER: Endpoint("openai", "https://openrouter.ai/api/v1"),
    "openai": Endpoint("openai", "https://api.openai.com/v1"),
    "google": Endpoint("openai", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "moonshot": Endpoint("openai", "https://api.moonshot.ai/v1"),
    "zai": Endpoint("openai", "https://api.z.ai/api/paas/v4"),
    "qwen": Endpoint("openai", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    "minimax": Endpoint("openai", "https://api.minimax.io/v1"),
    "xai": Endpoint("openai", "https://api.x.ai/v1"),
    "mistral": Endpoint("openai", "https://api.mistral.ai/v1"),
    "xiaomi": Endpoint("openai", "https://api.xiaomimimo.com/v1"),
    "bytedance": Endpoint("openai", "https://ark.ap-southeast.bytepluses.com/api/v3"),
}


def vendor_ids() -> list[str]:
    """OpenRouter first, then the catalog's vendors, then the known ones that have no models yet."""
    ids = [OPENROUTER, *llm_catalog.own_catalog().vendors]
    return ids + [vendor for vendor in EXTRA_ENDPOINTS if vendor not in ids]


def vendor_name(vendor: str) -> str:
    return NAMES.get(vendor, vendor)


def endpoint(vendor: str) -> Endpoint | None:
    known = llm_catalog.own_catalog().vendors.get(vendor)
    if known is not None:
        return Endpoint(known.wire, known.base_url)
    return EXTRA_ENDPOINTS.get(vendor)


def env_key(settings: Settings, vendor: str) -> str:
    return {"anthropic": settings.anthropic_api_key, "deepseek": settings.deepseek_api_key}.get(vendor, "")


def saved_key(db: Session, vault: Vault, vendor: str) -> str:
    """The panel's key for ``vendor``; "" when none, or when it cannot be decrypted (an error is logged)."""
    row = db.scalar(select(VendorKey).where(VendorKey.vendor == vendor))
    if row is None:
        return ""
    try:
        return vault.decrypt(row.key_enc)
    except SecretError:
        log.error("the saved key of vendor %s cannot be decrypted with the current master key", vendor)
        return ""


def key_for(db: Session, vault, settings: Settings, vendor: str) -> str:
    """The key to call ``vendor`` with: the panel's, else the env setting; "" = none."""
    return saved_key(db, vault, vendor) or env_key(settings, vendor)


def has_key(db: Session, settings: Settings, vendor: str) -> bool:
    """Whether a key for ``vendor`` is set at all, without decrypting it."""
    if env_key(settings, vendor):
        return True
    return db.scalar(select(VendorKey.id).where(VendorKey.vendor == vendor)) is not None


def tail(key: str) -> str:
    """At most four characters, and none of a key too short to hide them."""
    return last4(key) if len(key) >= 12 else ""
