# -*- coding: utf-8 -*-
"""The third-party provider registry: plain data from catalog.json, no SDK imports.

It lives apart from ``llm_clients`` (which imports the OpenAI SDK) so that anything that only needs to
know which providers exist, such as Kvist Cloud's provider picker, can read it without the SDK.
"""
from __future__ import annotations

from kernel.llm.catalog import CATALOG

# A plain manual-tier entry (see MANUAL_OPENAI_PROVIDERS) that still has to be named
# here: saved configs use it, and a few capability lookups (streaming, pacing,
# image generation) key on it.
ANYMODEL_PROVIDER = "anymodel"
KIMI_PROVIDER = "kimi"

# ── Third-party OpenAI-compatible providers ("manual" tier) ═════════════════
#
# Wired exactly like OmniRoute/OpenRouter already are: one API key, a fixed
# default base URL (region-overridable via the matching *_base_url key), and
# usually no built-in model catalog or defaults — these vendors' model ids change
# far too often for a static default to stay correct, so the user normally types
# them, same as OmniRoute. Kimi Code is the documented exception: the catalog
# gives it curated models and defaults. Adding an ordinary provider is exactly
# one entry under "manual_providers" in catalog.json: every lookup keys off
# MANUAL_OPENAI_PROVIDERS / MANUAL_MODEL_PROVIDERS instead of a dedicated
# per-provider branch. Notes on single entries (why Groq and Gemini have keys of
# their own, why Databricks has no default URL, OpenCode Go's session header)
# are kept beside them in catalog.json.
MANUAL_OPENAI_PROVIDERS: dict[str, dict[str, str]] = {
    provider: {key: value for key, value in entry.items() if not key.startswith("_")}
    for provider, entry in CATALOG["manual_providers"].items()
}
