# -*- coding: utf-8 -*-
"""Every paid model OpenRouter serves, priced by our own method: its public list read once an hour.

The list is somebody else's data, and money is counted from it, so nothing in it is trusted:

- only a few fields are read, each through a strict pattern: a price is digits and a point, an id is a short slug, a
  name is letters and digits. The descriptions are never read, nothing is evaluated, no text of theirs reaches a model;
- a row that breaks a rule is left out, it never stops the others; an answer that lost half of its models is not taken;
- a price that jumped, or a new model far cheaper than its relatives, waits: it must stand unchanged for three days;
- the models we checked by hand (llm_models.json) never become cheaper than they are in our file;
- a request tells OpenRouter our price as the highest it may cost (llm_routes.py), so a price that is wrong in the list
  ends in a refused call and not in our loss; what a call really cost is counted too (llm_billing.settle).

The coefficient comes from llm_catalog.coefficient, never from the list, and cannot be below 2.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import statistics
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi import FastAPI

from . import llm_catalog, vendor_keys
from .auth import app_http_client
from .db import session_scope, utcnow
from .llm_catalog import Catalog, ModelSpec, Prices, Vendor
from .vendor_keys import OPENROUTER

log = logging.getLogger("kvist_cloud.llm_openrouter")

# The list as this key may use it: the account's privacy settings already took out what they forbid.
LIST_URL = "https://openrouter.ai/api/v1/models/user"
REFRESH_SECONDS = 3600.0
RETRY_SECONDS = 300.0
TICK_SECONDS = 5.0
MAX_BODY = 16 * 1024 * 1024
MAX_ROWS = 3000
SNAPSHOT = "openrouter_models.json"

ID = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*(:[a-z]+)?")
PRICE = re.compile(r"[0-9]{1,3}(\.[0-9]{1,24})?")
NAME_JUNK = re.compile(r"[^A-Za-z0-9 .()+-]+")
# The database keeps a model's id in 60 characters.
MAX_ID = 60
MAX_NAME = 60
# USD per 1M tokens: above any real price; a row beyond it is a mistake.
MAX_PRICE = Decimal(2000)
MILLION = Decimal(1_000_000)
# Kvist's first request alone is 35-45 thousand tokens.
MIN_CONTEXT = 64_000
CONTEXT_CAP = 256_000
MAX_OUTPUT = 128_000
# A long-prompt price that begins earlier than this is simply the price: Kvist's requests are nearly always longer.
MIN_LONG_ABOVE = 100_000
# A cache price below this share of the input's is raised to it: 0 would count 17 million tokens an hour as free.
MIN_CACHE_SHARE = Decimal("0.01")
# Batch answers come hours later; the free ones are not sold.
SKIPPED_VARIANTS = (":batch", ":free")

# How far an hour's cost may move at once, either way, and how far below its relatives a new model may stand.
MAX_JUMP = 3
MIN_OF_RELATIVES = 5
STANDS_FOR = timedelta(days=3)
MIN_SHARE_OF_LIST = 0.5

VENDORS = {"x-ai": "xai", "mistralai": "mistral", "moonshotai": "moonshot", "z-ai": "zai", "meta-llama": "meta",
           "bytedance-seed": "bytedance"}

_asked = threading.Event()


@dataclass(frozen=True, slots=True)
class Row:
    """One model of the list after the checks; prices are USD per 1M tokens, as decimal text."""

    id: str
    label: str
    prices: tuple[str, str, str, str]
    context: int
    max_output: int
    long_above: int | None = None
    long_prices: tuple[str, str, str, str] | None = None
    vision: bool = False
    open_weights: bool = False


class BadRow(ValueError):
    pass


# ── reading the list ───────────────────────────────────────────────────────────────────────────────────────────


def _price(raw: dict, key: str) -> Decimal | None:
    """USD per 1M tokens, or None when the list names no such price."""
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not PRICE.fullmatch(value):
        raise BadRow(f"price {key}")
    price = Decimal(value) * MILLION
    if price > MAX_PRICE:
        raise BadRow(f"price {key} above the limit")
    return price


def _four_prices(raw: dict) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Input, cache read, cache write, output. What is missing or odd costs as much as the plain input."""
    prompt, output = _price(raw, "prompt"), _price(raw, "completion")
    if not prompt or not output:
        raise BadRow("no price")
    thinking = _price(raw, "internal_reasoning") or Decimal(0)
    read = _price(raw, "input_cache_read") or prompt
    write = _price(raw, "input_cache_write") or prompt
    return prompt, min(max(read, prompt * MIN_CACHE_SHARE), prompt), max(write, prompt), max(output, thinking)


def _dearest(offers: list[tuple[Decimal, ...]]) -> tuple[Decimal, ...]:
    return tuple(max(column) for column in zip(*offers, strict=True))


def _text(prices: tuple[Decimal, ...]) -> tuple[str, ...]:
    return tuple(format(price.normalize(), "f") for price in prices)


def _whole(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 100_000_000:
        raise BadRow(what)
    return value


def _all_prices(raw: object) -> tuple[tuple, int | None, tuple | None]:
    """(the prices at their dearest hour, where the long-prompt price begins, that price)."""
    if not isinstance(raw, dict):
        raise BadRow("pricing")
    overrides = raw.get("overrides") or []
    if not isinstance(overrides, list) or not all(isinstance(item, dict) for item in overrides):
        raise BadRow("overrides")
    base, long, starts = [_four_prices(raw)], [], []
    for item in overrides:
        # What an override leaves out stays as in the base price.
        prices = _four_prices({**raw, **item})
        above = item.get("min_prompt_tokens")
        if above is not None and _whole(above, "min_prompt_tokens") >= MIN_LONG_ABOVE:
            long.append(prices)
            starts.append(above)
        else:
            base.append(prices)
    if not long:
        return _dearest(base), None, None
    return _dearest(base), min(starts), _dearest([*base, *long])


def _label(name: object, model_id: str) -> str:
    slug = model_id.split("/", 1)[1]
    if not isinstance(name, str):
        return slug[:MAX_NAME]
    # "OpenAI: GPT-6 Sol" is shown under its maker anyway.
    clean = " ".join(NAME_JUNK.sub(" ", name.rsplit(": ", 1)[-1][:200]).split())
    return clean[:MAX_NAME].strip() or slug[:MAX_NAME]


def parse_row(raw: object) -> Row | None:
    """A model we can sell; None = not one of ours (free, a batch, a router, pictures, too small); BadRow = broken."""
    if not isinstance(raw, dict):
        raise BadRow("not an object")
    model_id = raw.get("id")
    if not isinstance(model_id, str):
        raise BadRow("id")
    # "~vendor/name-latest" and openrouter/* point at other models and change under the person's hands.
    if model_id.startswith(("~", f"{OPENROUTER}/")) or model_id.endswith(SKIPPED_VARIANTS):
        return None
    if len(model_id) > MAX_ID or not ID.fullmatch(model_id):
        raise BadRow("id")
    pricing = raw.get("pricing")
    if isinstance(pricing, dict) and any(pricing.get(key) in ("0", "-1") for key in ("prompt", "completion")):
        return None  # free, or a router whose price is known only afterwards
    architecture = raw.get("architecture")
    if not isinstance(architecture, dict) or architecture.get("output_modalities") != ["text"]:
        return None  # a picture's tokens cost many times the text's, and the list prices them apart
    context = _whole(raw.get("context_length"), "context_length")
    if context < MIN_CONTEXT:
        return None
    top = raw.get("top_provider")
    longest = top.get("max_completion_tokens") if isinstance(top, dict) else None
    longest = MAX_OUTPUT if longest is None else _whole(longest, "max_completion_tokens")
    base, long_above, long = _all_prices(pricing)
    inputs = architecture.get("input_modalities")
    return Row(
        id=model_id, label=_label(raw.get("name"), model_id), prices=_text(base), context=context,
        # Room for the question must stay beside the longest answer.
        max_output=min(longest, MAX_OUTPUT, context // 4), long_above=long_above,
        long_prices=_text(long) if long else None, vision=isinstance(inputs, list) and "image" in inputs,
        open_weights=raw.get("is_open_weight") is True)


def parse_list(raw: object) -> dict[str, Row]:
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, list) or len(data) > MAX_ROWS:
        raise BadRow("the list")
    rows: dict[str, Row] = {}
    for item in data:
        try:
            row = parse_row(item)
        except BadRow as error:
            log.warning("a model of OpenRouter's list is left out: %s", error)
            continue
        if row is not None:
            rows[row.id] = row
    return rows


# ── our models from it ─────────────────────────────────────────────────────────────────────────────────────────


def _prices(row: tuple[str, str, str, str]) -> Prices:
    return Prices(*(float(value) for value in row))


def _cap(row: Row) -> int:
    return min(CONTEXT_CAP, row.context - row.max_output, row.long_above or CONTEXT_CAP)


def hour_cost(row: Row, base: Catalog) -> float:
    return float(llm_catalog.hour_cost(_prices(row.prices), _cap(row), row.id, base.method))


def spec_of(row: Row, base: Catalog) -> ModelSpec:
    maker, slug = row.id.split("/", 1)
    vendor = VENDORS.get(maker, maker)
    prices = _prices(row.prices)
    # Claude speaks Anthropic's own wire, under Anthropic's own names: Kvist knows its habits by them.
    claude = vendor == "anthropic" and ":" not in slug
    model_id = slug.replace(".", "-") if claude else row.id
    return ModelSpec(
        id=model_id, vendor=vendor, label=row.label, upstream=model_id if claude else "", openrouter=row.id,
        coef=llm_catalog.coefficient(prices, _cap(row), row.id, base),
        fast_model=base.models[model_id].fast_model if model_id in base.models else model_id,
        context_cap=_cap(row), max_output=row.max_output, prices=prices, long_above=row.long_above,
        long_prices=_prices(row.long_prices) if row.long_prices else None, sdk=False, enabled=True,
        core="anthropic" if claude else OPENROUTER, featured=False, vision=row.vision,
        region="" if row.open_weights else vendor)


def _at_least(ours: ModelSpec, row: Row, base: Catalog) -> ModelSpec:
    """A model checked by hand, at OpenRouter's price where that is higher, never at a lower one."""
    theirs = _prices(row.prices)
    mine = ours.prices
    prices = Prices(max(mine.input, theirs.input), max(mine.cache_read, theirs.cache_read),
                    max(mine.cache_write, theirs.cache_write), max(mine.output, theirs.output))
    if prices == mine:
        return ours
    return replace(ours, prices=prices, coef=llm_catalog.coefficient(prices, ours.context_cap, ours.id, base))


def merged(base: Catalog, rows: dict[str, Row]) -> Catalog:
    """Our own models first, then everybody else's."""
    by_name = {spec.openrouter: spec for spec in base.models.values() if spec.openrouter}
    models = {spec.id: _at_least(spec, rows[spec.openrouter], base) if spec.openrouter in rows else spec
              for spec in base.models.values()}
    vendors = dict(base.vendors)
    for row in rows.values():
        if row.id in by_name:
            continue
        spec = spec_of(row, base)
        if spec.id in models:
            continue
        models[spec.id] = spec
        vendors.setdefault(spec.vendor, Vendor(spec.vendor, "openai", ""))
    return replace(base, models=models, vendors=vendors)


# ── what may change at once ────────────────────────────────────────────────────────────────────────────────────


def _family(model_id: str) -> str:
    """anthropic/claude-opus-5.6 and anthropic/claude-opus-4.8 are relatives: the name without its numbers."""
    return "-".join(part for part in model_id.split("-") if not any(char.isdigit() for char in part))


@dataclass(slots=True)
class State:
    models: dict[str, Row]
    # Prices that wait: the row, and since when it has stood unchanged.
    waiting: dict[str, tuple[Row, datetime]]


def _odd(row: Row, known: Row | None, relatives: list[float], base: Catalog) -> bool:
    cost = hour_cost(row, base)
    if known is not None:
        before = hour_cost(known, base)
        return cost * MAX_JUMP < before or cost > before * MAX_JUMP
    return bool(relatives) and cost * MIN_OF_RELATIVES < statistics.median(relatives)


def accept(state: State, fresh: dict[str, Row], base: Catalog, now: datetime) -> State:
    """The next state after a new list: what looks odd keeps its old price, or stays out, until it has stood."""
    if not fresh or len(fresh) < len(state.models) * MIN_SHARE_OF_LIST:
        raise BadRow(f"the list fell from {len(state.models)} models to {len(fresh)}")
    checked = {spec.openrouter: spec for spec in base.models.values() if spec.openrouter}
    families: dict[str, list[tuple[str, float]]] = {}
    for row in fresh.values():
        spec = checked.get(row.id)
        # A price of ours stands for a hand-checked model: the list cannot pull its relatives down with it.
        cost = hour_cost(row, base) if spec is None else float(
            llm_catalog.hour_cost(spec.prices, spec.context_cap, spec.id, base.method))
        families.setdefault(_family(row.id), []).append((row.id, cost))
    models, waiting = {}, {}
    for row in fresh.values():
        known = state.models.get(row.id)
        relatives = [cost for name, cost in families[_family(row.id)] if name != row.id]
        # For the hand-checked ones the file itself is the past price.
        if row.id in checked or not _odd(row, known, relatives, base):
            models[row.id] = row
            continue
        seen, since = state.waiting.get(row.id, (None, now))
        if seen is None or (seen.prices, seen.long_prices) != (row.prices, row.long_prices):
            since = now
            log.warning("the price of %s looks odd (an hour costs %.4f USD) and waits", row.id, hour_cost(row, base))
        if now - since >= STANDS_FOR:
            models[row.id] = row
            continue
        waiting[row.id] = (row, since)
        if known is not None:
            models[row.id] = known
    return State(models, waiting)


# ── keeping and refreshing ─────────────────────────────────────────────────────────────────────────────────────


def _row_from(raw: dict) -> Row:
    fields = {**raw, "prices": tuple(raw["prices"])}
    if raw.get("long_prices"):
        fields["long_prices"] = tuple(raw["long_prices"])
    return Row(**fields)


def load(path: Path) -> State:
    """The last good list of this server; an empty state when there is none or it cannot be read."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return State({key: _row_from(row) for key, row in raw["models"].items()},
                     {key: (_row_from(row), datetime.fromisoformat(since))
                      for key, (row, since) in raw["waiting"].items()})
    except FileNotFoundError:
        return State({}, {})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        log.error("the saved list of OpenRouter's models cannot be read: %s", type(error).__name__)
        return State({}, {})


def save(path: Path, state: State) -> None:
    body = {"models": {key: asdict(row) for key, row in state.models.items()},
            "waiting": {key: [asdict(row), since.isoformat()] for key, (row, since) in state.waiting.items()}}
    draft = path.with_suffix(".tmp")
    with draft.open("w", encoding="utf-8") as file:
        json.dump(body, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    draft.replace(path)


def start(app: FastAPI) -> None:
    """Before the first request is served: the models people chose yesterday exist today."""
    state = load(app.state.settings.data_dir / SNAPSHOT)
    app.state.openrouter = state
    llm_catalog.install(merged(llm_catalog.own_catalog(), state.models) if state.models else None)


def ask() -> None:
    """The key was just saved: do not wait for the hour."""
    _asked.set()


async def _read(app: FastAPI, key: str) -> object:
    async with app_http_client(app) as client, client.stream(
            "GET", LIST_URL, headers={"authorization": f"Bearer {key}"}, timeout=30.0) as answer:
        if answer.status_code != 200:
            raise BadRow(f"HTTP {answer.status_code}")
        body = bytearray()
        async for chunk in answer.aiter_bytes():
            body += chunk
            if len(body) > MAX_BODY:
                raise BadRow("the list is too long")
    return json.loads(bytes(body))


async def refresh(app: FastAPI) -> bool:
    """Read the list and put its models on sale; False = the old ones stay (no key, no answer, a broken list)."""
    with session_scope(app.state.session_factory) as db:
        key = vendor_keys.key_for(db, app.state.vault, app.state.settings, OPENROUTER)
    if not key:
        return False
    base = llm_catalog.own_catalog()
    try:
        state = accept(app.state.openrouter, parse_list(await _read(app, key)), base, utcnow())
    except (BadRow, ValueError, RecursionError, httpx.HTTPError) as error:
        # BadRow's words are ours; another error's may carry the request, and the request carries the key.
        reason = str(error) if isinstance(error, BadRow) else type(error).__name__
        log.warning("OpenRouter's list is not taken, the last one stays: %s", reason)
        return False
    app.state.openrouter = state
    llm_catalog.install(merged(base, state.models))
    save(app.state.settings.data_dir / SNAPSHOT, state)
    log.info("OpenRouter's list: %d models, %d wait", len(state.models), len(state.waiting))
    return True


async def refresh_forever(app: FastAPI) -> None:
    due = 0.0
    while True:
        if _asked.is_set() or time.monotonic() >= due:
            _asked.clear()
            done = False
            try:
                done = await refresh(app)
            except Exception:  # noqa: BLE001 - the loop must survive one bad pass; the error is logged
                log.exception("reading OpenRouter's list failed")
            due = time.monotonic() + (REFRESH_SECONDS if done else RETRY_SECONDS)
        await asyncio.sleep(TICK_SECONDS)
