# -*- coding: utf-8 -*-
"""The built-in models as data (llm_models.json): vendors, prices, coefficients, caps; and the money arithmetic.

Money is integer micro-USD. A price is USD per 1M tokens, so tokens x price is exactly micro-USD; decimals keep
that exact where binary floats would not.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from functools import cache
from pathlib import Path

DEFAULT_PATH = Path(__file__).with_name("llm_models.json")
SECONDS_PER_HOUR = 3600
MICROS_PER_USD = 1_000_000
WIRES = frozenset({"anthropic", "openai"})


class CatalogError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Prices:
    """USD per 1M tokens."""

    input: float
    cache_read: float
    cache_write: float
    output: float


@dataclass(frozen=True, slots=True)
class Usage:
    # Uncached input only (Anthropic `input_tokens`; OpenAI-style prompt_tokens minus cached).
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Vendor:
    id: str
    wire: str
    base_url: str


@dataclass(frozen=True, slots=True)
class ModelSpec:
    id: str
    vendor: str
    label: str
    upstream: str
    coef: int
    fast_model: str
    context_cap: int
    max_output: int
    prices: Prices
    long_above: int | None
    long_prices: Prices | None
    sdk: bool
    enabled: bool
    # The model's id at OpenRouter; "" = only the vendor itself serves it.
    openrouter: str = ""


@dataclass(frozen=True, slots=True)
class Catalog:
    anchor_usd_per_base_hour: float
    overage_plain_ratio: float
    sdk_penalty: int
    vendors: dict[str, Vendor]
    models: dict[str, ModelSpec]

    def model(self, model_id: str) -> ModelSpec | None:
        """An enabled model; a disabled or unknown id is None."""
        spec = self.models.get(model_id)
        return spec if spec is not None and spec.enabled else None

    def task_models(self, model_id: str) -> frozenset[str]:
        """What a task started on this model may call: the model and its fast model."""
        spec = self.models.get(model_id)
        if spec is None:
            return frozenset()
        return frozenset({spec.id, spec.fast_model})


def _prices(raw: object, where: str) -> Prices:
    if not isinstance(raw, dict):
        raise CatalogError(f"{where}: prices must be an object")
    values = []
    for key in ("input", "cache_read", "cache_write", "output"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            raise CatalogError(f"{where}: price {key} must be a non-negative number")
        values.append(float(value))
    return Prices(*values)


def _positive_int(raw: dict, key: str, where: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CatalogError(f"{where}: {key} must be a positive integer")
    return value


def _string(raw: dict, key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise CatalogError(f"{where}: {key} must be a non-empty string")
    return value


def _vendor(vendor_id: str, raw: object) -> Vendor:
    where = f"vendor {vendor_id}"
    if not isinstance(raw, dict):
        raise CatalogError(f"{where} must be an object")
    wire = _string(raw, "wire", where)
    if wire not in WIRES:
        raise CatalogError(f"{where}: wire must be one of {sorted(WIRES)}")
    return Vendor(id=vendor_id, wire=wire, base_url=_string(raw, "base_url", where).rstrip("/"))


def _model(raw: object, vendors: dict[str, Vendor]) -> ModelSpec:
    if not isinstance(raw, dict):
        raise CatalogError("a model must be an object")
    model_id = _string(raw, "id", "model")
    where = f"model {model_id}"
    vendor = _string(raw, "vendor", where)
    if vendor not in vendors:
        raise CatalogError(f"{where}: unknown vendor {vendor!r}")
    coef = _positive_int(raw, "coef", where)
    openrouter = raw.get("openrouter", "")
    if not isinstance(openrouter, str):
        raise CatalogError(f"{where}: openrouter must be a string")
    long_raw = raw.get("long_context")
    long_above = long_prices = None
    if long_raw is not None:
        if not isinstance(long_raw, dict):
            raise CatalogError(f"{where}: long_context must be an object or null")
        long_above = _positive_int(long_raw, "above", where)
        long_prices = _prices(long_raw.get("prices"), f"{where} long_context")
    return ModelSpec(
        id=model_id, vendor=vendor, label=_string(raw, "label", where), upstream=_string(raw, "upstream", where),
        coef=coef, fast_model=_string(raw, "fast_model", where),
        context_cap=_positive_int(raw, "context_cap", where), max_output=_positive_int(raw, "max_output", where),
        prices=_prices(raw.get("prices"), where), long_above=long_above, long_prices=long_prices,
        sdk=bool(raw.get("sdk", False)), enabled=bool(raw.get("enabled", True)),
        openrouter=openrouter,
    )


def _positive_number(raw: dict, key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise CatalogError(f"{key} must be a positive number")
    return float(value)


def load_catalog(path: Path | None = None) -> Catalog:
    """Read and validate the model tables; any inconsistency raises CatalogError."""
    source = path or DEFAULT_PATH
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CatalogError(f"cannot read {source.name}: {error}") from error
    if not isinstance(raw, dict) or not isinstance(raw.get("vendors"), dict) or not isinstance(raw.get("models"), list):
        raise CatalogError("the catalog needs vendors (an object) and models (a list)")
    vendors = {vendor_id: _vendor(vendor_id, body) for vendor_id, body in raw["vendors"].items()}
    models: dict[str, ModelSpec] = {}
    for body in raw["models"]:
        spec = _model(body, vendors)
        if spec.id in models:
            raise CatalogError(f"model {spec.id} is listed twice")
        models[spec.id] = spec
    for spec in models.values():
        if spec.fast_model not in models:
            raise CatalogError(f"model {spec.id}: unknown fast_model {spec.fast_model!r}")
    sdk_penalty = raw.get("sdk_penalty")
    if isinstance(sdk_penalty, bool) or not isinstance(sdk_penalty, int) or sdk_penalty < 1:
        raise CatalogError("sdk_penalty must be an integer of at least 1")
    return Catalog(
        anchor_usd_per_base_hour=_positive_number(raw, "anchor_usd_per_base_hour"),
        overage_plain_ratio=_positive_number(raw, "overage_plain_ratio"),
        sdk_penalty=sdk_penalty, vendors=vendors, models=models,
    )


@cache
def catalog() -> Catalog:
    return load_catalog()


def _decimal(value: float) -> Decimal:
    # str(): the shortest decimal that round-trips, so 0.1 stays 0.1 and not 0.1000000000000000055...
    return Decimal(str(value))


def cost_micros(spec: ModelSpec, usage: Usage) -> int:
    """What a call cost the vendor, rounded up to a whole micro-USD."""
    total_prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    long = spec.long_above is not None and spec.long_prices is not None and total_prompt > spec.long_above
    prices = spec.long_prices if long else spec.prices
    micros = (
        usage.input_tokens * _decimal(prices.input)
        + usage.cache_read_tokens * _decimal(prices.cache_read)
        + usage.cache_write_tokens * _decimal(prices.cache_write)
        + usage.output_tokens * _decimal(prices.output)
    )
    return int(micros.to_integral_value(rounding=ROUND_CEILING))


def _micros_per_second(anchor_usd_per_base_hour: float) -> Decimal:
    return _decimal(anchor_usd_per_base_hour) * MICROS_PER_USD / SECONDS_PER_HOUR


def seconds_for_micros(micros: int, anchor_usd_per_base_hour: float) -> int:
    """Base seconds that pay for this cost, rounded up."""
    seconds = Decimal(micros) * SECONDS_PER_HOUR / (_decimal(anchor_usd_per_base_hour) * MICROS_PER_USD)
    return int(seconds.to_integral_value(rounding=ROUND_CEILING))


def micros_for_seconds(seconds: int, anchor_usd_per_base_hour: float) -> int:
    """The vendor cost that these base seconds allow, rounded down."""
    return int((seconds * _micros_per_second(anchor_usd_per_base_hour)).to_integral_value(rounding=ROUND_FLOOR))


def reservation_micros(spec: ModelSpec, input_tokens_estimate: int, max_tokens: int) -> int:
    """The worst case of a call: all the input uncached, all of max_tokens produced."""
    return cost_micros(spec, Usage(input_tokens=input_tokens_estimate, output_tokens=max_tokens))
