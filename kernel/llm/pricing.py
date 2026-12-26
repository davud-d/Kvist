# -*- coding: utf-8 -*-
"""Per-token prices from the LiteLLM-derived table: the bundled one (kernel/llm/model_prices.json)
or a fresher one fetched in the background (kernel/llm/price_source.py).

``lookup_price`` answers "what does this provider charge for this model", in USD per 1M
tokens, or None when that cannot be said for certain. None is a real answer: callers show
"no cost" instead of a guess.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

_TABLE_PATH = Path(__file__).with_name("model_prices.json")

# Providers whose bill is not per token (a subscription) or is set by a gateway whose
# multiplier we cannot turn into dollars: any number here would be invented.
_UNPRICED = frozenset({"claude-agent", "chatgpt", "kimi", "anymodel", "omniroute", "freeflow"})

# kvist provider -> the ``provider`` value of that vendor's rows in the table.
_TABLE_PROVIDER = {
    "openai": "openai", "anthropic": "anthropic", "deepseek": "deepseek", "gemini": "gemini",
    "opencode-go": "opencode_go",
    "xai": "xai", "mistral": "mistral", "groq": "groq", "moonshot": "moonshot", "zai": "zai",
    "together": "together_ai", "fireworks": "fireworks_ai", "cerebras": "cerebras",
    "cohere": "cohere", "perplexity": "perplexity", "deepinfra": "deepinfra", "nebius": "nebius",
    "sambanova": "sambanova", "minimax": "minimax", "qwen": "dashscope", "doubao": "volcengine",
}

# Subscriptions whose models the vendor also sells by the token: the plan's name, and the API that
# prices the same model. A call spent from such a plan has no bill, but what it would have cost at
# that API's list price is a fact a person may want to see ("what the plan saved").
_PLAN_API = {"chatgpt": "openai", "claude-agent": "anthropic"}

# OpenRouter ids look like "vendor/model". For these vendors it bills the vendor's own list
# price; for open-weight models it routes to hosts with different prices, so those stay None.
_OPENROUTER_VENDORS = {"anthropic": "anthropic", "openai": "openai", "deepseek": "deepseek"}


def _checked_models(table: dict) -> dict[str, dict]:
    """The table's rows, or a ValueError/KeyError/TypeError when any of them cannot be priced from."""
    models = table["models"]
    if not isinstance(models, dict):
        raise ValueError("models must be an object")
    for row in models.values():
        if not isinstance(row, dict) or not isinstance(row.get("provider"), str):
            raise ValueError("invalid model row")
        for key in ("input", "output", "cache_read", "cache_write"):
            value = row[key]
            if value is not None and (type(value) not in (int, float) or value < 0):
                raise ValueError("invalid price")
        if row["input"] is None or row["output"] is None:
            raise ValueError("missing price")
    return models


def _saved_at(table: dict) -> float:
    value = table.get("saved_at")
    return float(value) if type(value) in (int, float) else 0.0


def _bundled_table() -> dict:
    try:
        table = json.loads(_TABLE_PATH.read_text(encoding="utf-8"))
        _checked_models(table)
        return table
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        logging.getLogger(__name__).debug("Model price table unavailable: %s", exc)
        return {"models": {}}


@lru_cache(maxsize=1)
def _table() -> dict[str, dict]:
    """The newer of the build's table and the one the background refresh kept (``price_source``).

    The kept one is usually newer; after an upgrade on a machine that has been offline the
    build's is, and then it wins.
    """
    from kernel.llm import price_source

    bundled = _bundled_table()
    kept = price_source.kept_table()
    if kept is None or _saved_at(kept) <= _saved_at(bundled):
        return bundled["models"]
    try:
        return _checked_models(kept)
    except (ValueError, KeyError, TypeError) as exc:
        logging.getLogger(__name__).debug("Kept price table is invalid: %s", exc)
        return bundled["models"]


def forget_table() -> None:
    """Read the tables again at the next lookup: a fresher one was just kept."""
    _table.cache_clear()


def _raw_row(table_provider: str, model: str) -> dict | None:
    """The table row for ``model`` under ``table_provider``; rows are keyed bare or "<provider>/<model>"."""
    for key in (model, f"{table_provider}/{model}"):
        row = _table().get(key)
        if row is not None and row["provider"] == table_provider:
            return row
    return None


def _find_row(provider: str, model: str) -> dict | None:
    if provider in _UNPRICED:
        return None
    if provider == "openrouter":
        vendor, _, name = model.partition("/")
        return _raw_row(_OPENROUTER_VENDORS[vendor], name) if vendor in _OPENROUTER_VENDORS and name else None
    table_provider = _TABLE_PROVIDER.get(provider)
    return _raw_row(table_provider, model) if table_provider else None


def lookup_price(provider: str, model: str) -> dict[str, float | None] | None:
    """{"input", "output", "cache_read", "cache_write"} in USD per 1M tokens, or None.

    A None *value* inside the dict means the table does not state that price.
    """
    row = _find_row(provider, model)
    if row is None:
        return None
    return {name: row[name] for name in ("input", "output", "cache_read", "cache_write")}


def lookup_max_output_tokens(provider: str, model: str) -> int | None:
    """The most tokens the model can write in one reply, or None when the table does not say."""
    if not _table():
        return 8192
    row = _find_row(provider, model)
    value = None if row is None else row.get("max_output_tokens")
    return value if type(value) is int and value > 0 else None


def call_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int | None,
    cache_write_tokens: int | None,
    estimated: bool,
) -> tuple[float | None, bool]:
    """(cost in USD, approximate) of one model call; (None, False) when the model has no price.

    ``input_tokens`` includes the cached parts, so they are billed at their own rate and
    only the rest at the input rate. An unreported cache count counts as 0. A cache price
    the table lacks is replaced by the input price, an upper bound, and the result is
    flagged approximate; so is any call whose token counts were estimated locally.
    """
    price = lookup_price(provider, model)
    if price is None:
        return None, False
    read, write = cache_read_tokens or 0, cache_write_tokens or 0
    approximate = estimated
    rates = {}
    for name, tokens in (("cache_read", read), ("cache_write", write)):
        rate = price[name]
        if rate is None:
            rate = price["input"]
            approximate = approximate or tokens > 0
        rates[name] = rate
    uncached = max(0, input_tokens - read - write)
    dollars = (
        uncached * price["input"] + read * rates["cache_read"]
        + write * rates["cache_write"] + output_tokens * price["output"]
    )
    return dollars / 1_000_000, approximate


def plan_of(provider: str) -> str | None:
    """The subscription plan a call to ``provider`` is spent from, or None for one billed per token."""
    return provider if provider in _PLAN_API else None


def api_equivalent_cost(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int | None,
    cache_write_tokens: int | None,
    estimated: bool,
) -> tuple[float | None, bool]:
    """(USD, approximate) the call would have cost at the plan's API list price; (None, False) for a
    provider that is not such a plan, or a model that API does not price."""
    api = _PLAN_API.get(provider)
    if api is None:
        return None, False
    return call_cost(api, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, estimated)
