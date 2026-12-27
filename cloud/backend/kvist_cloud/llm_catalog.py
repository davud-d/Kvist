# -*- coding: utf-8 -*-
"""The built-in models as data (llm_models.json): vendors, prices, caps; and the money arithmetic.

`coefficient` counts a coefficient from the prices, for our own list and for every other model OpenRouter serves
(llm_openrouter.py), by the method of docs/CLOUD_MODELS_COEF.md (private). The file carries it too, for the landing
page's build; a number there that is not the counted one stops the start.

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
class Method:
    """An hour of Kvist's work, measured on 136 real runs, in millions of tokens; and what is added to its cost."""

    new_tokens: float
    cache_read: float
    # The same hour when the model's context is capped at `short_context`.
    short_cache_read: float
    short_context: int
    output: float
    reserve: float
    # Endpoints sold for their speed make more calls an hour.
    fast_names: tuple[str, ...]
    fast_pace: float


@dataclass(frozen=True, slots=True)
class Usage:
    # Uncached input only (Anthropic `input_tokens`; OpenAI-style prompt_tokens minus cached).
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    # What OpenRouter says the call cost it to make, in micro-USD; 0 from the vendors, who say nothing.
    reported_micros: int = 0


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
    # Kvist's own provider for it: "anthropic", "deepseek" or "openrouter".
    core: str = ""
    # In the short list everybody sees; the rest are found by search.
    featured: bool = True
    vision: bool = False
    # Whose list of countries applies (regions.json); "" = open weights, anybody may run them.
    region: str = ""


@dataclass(frozen=True, slots=True)
class Catalog:
    anchor_usd_per_base_hour: float
    overage_plain_ratio: float
    sdk_penalty: int
    method: Method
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


def _model(raw: object, vendors: dict[str, Vendor], method: Method, anchor: float) -> ModelSpec:
    if not isinstance(raw, dict):
        raise CatalogError("a model must be an object")
    model_id = _string(raw, "id", "model")
    where = f"model {model_id}"
    vendor = _string(raw, "vendor", where)
    if vendor not in vendors:
        raise CatalogError(f"{where}: unknown vendor {vendor!r}")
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
    prices, context_cap = _prices(raw.get("prices"), where), _positive_int(raw, "context_cap", where)
    coef = _coefficient(prices, context_cap, model_id, method, anchor)
    if raw.get("coef") != coef:
        raise CatalogError(f"{where}: coef must be {coef}, as its prices make it")
    return ModelSpec(
        id=model_id, vendor=vendor, label=_string(raw, "label", where), upstream=_string(raw, "upstream", where),
        coef=coef, fast_model=_string(raw, "fast_model", where),
        context_cap=context_cap, max_output=_positive_int(raw, "max_output", where),
        prices=prices, long_above=long_above, long_prices=long_prices,
        sdk=bool(raw.get("sdk", False)), enabled=bool(raw.get("enabled", True)),
        openrouter=openrouter, core=vendor, vision=bool(raw.get("vision", False)), region=vendor,
    )


def _positive_number(raw: dict, key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise CatalogError(f"{key} must be a positive number")
    return float(value)


def _method(raw: object) -> Method:
    if not isinstance(raw, dict):
        raise CatalogError("method must be an object")
    names = raw.get("fast_names")
    if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
        raise CatalogError("method: fast_names must be a list of strings")
    reserve = _positive_number(raw, "reserve")
    if reserve < 1:
        raise CatalogError("method: reserve below 1 sells at a loss")
    return Method(
        new_tokens=_positive_number(raw, "new_tokens"), cache_read=_positive_number(raw, "cache_read"),
        short_cache_read=_positive_number(raw, "short_cache_read"),
        short_context=_positive_int(raw, "short_context", "method"), output=_positive_number(raw, "output"),
        reserve=reserve, fast_names=tuple(names), fast_pace=_positive_number(raw, "fast_pace"))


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
    method, anchor = _method(raw.get("method")), _positive_number(raw, "anchor_usd_per_base_hour")
    models: dict[str, ModelSpec] = {}
    for body in raw["models"]:
        spec = _model(body, vendors, method, anchor)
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
        anchor_usd_per_base_hour=anchor,
        overage_plain_ratio=_positive_number(raw, "overage_plain_ratio"),
        sdk_penalty=sdk_penalty, method=method, vendors=vendors, models=models,
    )


@cache
def own_catalog() -> Catalog:
    """The models we checked by hand."""
    return load_catalog()


_installed: Catalog | None = None


def catalog() -> Catalog:
    """Everything on sale now: our own list and, once it was read, OpenRouter's."""
    return _installed or own_catalog()


def complete() -> bool:
    """Whether OpenRouter's list was read: only then a model that is not here is really gone."""
    return _installed is not None


def install(everything: Catalog | None) -> None:
    global _installed
    _installed = everything


def _decimal(value: float) -> Decimal:
    # str(): the shortest decimal that round-trips, so 0.1 stays 0.1 and not 0.1000000000000000055...
    return Decimal(str(value))


def hour_cost(prices: Prices, context_cap: int, name: str, method: Method) -> Decimal:
    """USD for an hour of Kvist's work on this model."""
    short = context_cap <= method.short_context
    cost = (_decimal(method.new_tokens) * _decimal(max(prices.cache_write, prices.input))
            + _decimal(method.short_cache_read if short else method.cache_read) * _decimal(prices.cache_read)
            + _decimal(method.output) * _decimal(prices.output))
    fast = any(word in name.lower() for word in method.fast_names)
    return cost * _decimal(method.fast_pace) if fast else cost


# Below 5 the steps are 2, 3 and 5; 1 is the person's own key, which costs us nothing.
SMALL_STEPS = (2, 3, 5)
STEP = 5


def rounded_up(exact: Decimal) -> int:
    """To a round number, never down: 37 is 40, 26 is 30, 8 is 10, 35 stays 35."""
    for step in SMALL_STEPS:
        if exact <= step:
            return step
    return int((exact / STEP).to_integral_value(rounding=ROUND_CEILING)) * STEP


def _coefficient(prices: Prices, context_cap: int, name: str, method: Method, anchor: float) -> int:
    if min(prices.input, prices.cache_read, prices.cache_write, prices.output) <= 0:
        raise CatalogError(f"model {name}: a price of zero has no coefficient")
    return rounded_up(hour_cost(prices, context_cap, name, method) / _decimal(anchor) * _decimal(method.reserve))


def coefficient(prices: Prices, context_cap: int, name: str, cat: Catalog) -> int:
    """How many minutes of the plan a minute on this model takes."""
    return _coefficient(prices, context_cap, name, cat.method, cat.anchor_usd_per_base_hour)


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
