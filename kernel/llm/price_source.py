# -*- coding: utf-8 -*-
"""Where the model price table comes from: LiteLLM's public price file.

A build carries the table as it was when the build was made (``model_prices.json``), and a model
released after that has no price in it. So a running Kvist asks LiteLLM's repository for the file
once a day, in the background, and keeps the converted table in ``model-prices.json`` beside the
user config. ``pricing`` reads whichever of the two tables is newer: with no network, or before
the first answer, that is the build's. ``auto_update: false`` or ``KVIST_AUTO_UPDATE=0`` turns
the request off together with the update check.

The request is a plain GET of a public file and carries nothing of the person's.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from kernel.lazy import lazy_import

httpx = lazy_import("httpx")

SOURCE_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
# Prices change with model releases, a few times a month: once a day is plenty.
MAX_AGE_SECONDS = 24 * 3600
_FILENAME = "model-prices.json"
# The source lists thousands of models. An answer with far fewer is a cut or reshaped file,
# and must not replace a table that works.
_MIN_MODELS = 1000

# LiteLLM field -> our field. Source prices are USD per single token.
_FIELDS = {
    "input": "input_cost_per_token",
    "output": "output_cost_per_token",
    "cache_read": "cache_read_input_token_cost",
    "cache_write": "cache_creation_input_token_cost",
}
_PER_MILLION = 1_000_000

_log = logging.getLogger(__name__)
# One refresh per process; a rebuilt agent (new provider) must not start another.
_started = False


def _per_million(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    return round(value * _PER_MILLION, 9)


def convert(source: dict) -> dict:
    """LiteLLM's file as Kvist's table: USD per 1M tokens, null for a price the source does not state."""
    models: dict[str, dict] = {}
    for key, entry in sorted(source.items()):
        if not isinstance(entry, dict) or key == "sample_spec":
            continue
        prices = {name: _per_million(entry.get(field)) for name, field in _FIELDS.items()}
        # Models without a token price (image, audio-per-second, rerank, ...) cannot be costed per token.
        if prices["input"] is None or prices["output"] is None:
            continue
        cap = entry.get("max_output_tokens")
        models[key] = {
            "provider": entry.get("litellm_provider"),
            **prices,
            # A token count, not a price: null when the source does not state a usable one.
            "max_output_tokens": cap if type(cap) is int and cap > 0 else None,
        }
    return {"source": "litellm", "unit": "usd_per_1m_tokens", "models": models}


def stamped(source: dict) -> dict:
    """The converted table with the time it was made, which is how two tables are told apart by age."""
    return {**convert(source), "saved_at": time.time()}


def kept_table() -> dict[str, Any] | None:
    """The table the last refresh kept, or None when there is none that can be read."""
    from kernel.config import user_config
    from kernel.session.durable_json import JsonStorageError, read_json_object

    try:
        path, boundary = user_config.beside_user_config(_FILENAME)
        table = read_json_object(path, boundary=boundary, empty_as_missing=True)
    except (JsonStorageError, RuntimeError, OSError) as error:
        _log.debug("kept price table is unreadable: %s", error)
        return None
    return table if isinstance(table.get("models"), dict) else None


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def _download() -> dict:
    response = httpx.get(SOURCE_URL, timeout=30, follow_redirects=True)
    response.raise_for_status()
    source = response.json()
    if not isinstance(source, dict):
        raise ValueError("the price file is not a JSON object")
    return source


def refresh() -> bool:
    """Fetch the price file and keep its table when the kept one is older than a day. True when kept."""
    from kernel.config import user_config
    from kernel.llm import pricing
    from kernel.session.durable_json import JsonStorageError, write_json_object

    try:
        path, boundary = user_config.beside_user_config(_FILENAME)
        if _age(path) < MAX_AGE_SECONDS:
            return False
        table = stamped(_download())
        if len(table["models"]) < _MIN_MODELS:
            raise ValueError(f"only {len(table['models'])} priced models in the answer")
        write_json_object(path, table, boundary=boundary, backup_existing=False)
    except (httpx.HTTPError, ValueError, JsonStorageError, RuntimeError, OSError) as error:
        # No network is the ordinary case here: the build's table, or the one kept earlier, stays in use.
        _log.debug("price table was not refreshed: %s", error)
        return False
    pricing.forget_table()
    return True


def _refresh_if_allowed() -> None:
    from kernel.config.self_update import auto_update_enabled

    # Whoever turned the background update off asked Kvist not to go to the network by itself.
    if auto_update_enabled():
        refresh()


def start() -> None:
    """Refresh in a daemon thread, once per process: nothing the person waits for waits for it."""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_refresh_if_allowed, name="kvist-prices", daemon=True).start()
