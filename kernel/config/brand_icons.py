# -*- coding: utf-8 -*-
"""Which brand a provider or a model belongs to, as a short stable slug.

A frontend draws a logo next to each provider and model in its lists. The core
knows the providers and the model ids, so it names the brand (``anthropic``,
``openai``, ...) and each frontend maps that slug to its own artwork; one with
no artwork for a slug draws a monogram instead. An empty string means "no
known brand" (a custom provider, a model nobody recognises).
"""
from __future__ import annotations

import re

from kernel.llm.catalog import CATALOG

# Provider id -> brand slug (catalog.json). A gateway (OpenRouter, OmniRoute,
# ...) is its own brand: the models behind it get theirs from ``model_icon``.
_PROVIDER_BRANDS: dict[str, str] = CATALOG["provider_brands"]

# First match wins, so the specific patterns come before the general ones. The
# patterns use no lookaround: the native program reads them with Rust's regex.
_MODEL_BRANDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), brand) for pattern, brand in CATALOG["model_brands"]
)


def provider_icon(provider_id: str) -> str:
    """Brand slug of a provider; empty for a custom or unknown one."""
    return _PROVIDER_BRANDS.get(str(provider_id or "").strip().lower(), "")


def model_icon(model_id: str) -> str:
    """Brand slug of the model's maker, read from its id ("cc/claude-opus-5" is Anthropic's)."""
    text = str(model_id or "").strip().lower()
    for pattern, brand in _MODEL_BRANDS:
        if pattern.search(text):
            return brand
    return ""
