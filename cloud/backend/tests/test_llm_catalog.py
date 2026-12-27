# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from kvist_cloud.llm_catalog import (
    CatalogError,
    Prices,
    Usage,
    catalog,
    cost_micros,
    hour_cost,
    load_catalog,
    micros_for_seconds,
    own_catalog,
    reservation_micros,
    rounded_up,
    seconds_for_micros,
)

ANCHOR = 0.175


def _write(tmp_path, mutate):
    raw = json.loads(json.dumps(catalog_raw()))
    mutate(raw)
    path = tmp_path / "models.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def catalog_raw() -> dict:
    from kvist_cloud.llm_catalog import DEFAULT_PATH

    return json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))


def test_default_catalog_loads():
    cat = catalog()
    assert cat.anchor_usd_per_base_hour == ANCHOR
    assert cat.sdk_penalty == 3 and cat.overage_plain_ratio == 1.5
    assert cat.vendors["deepseek"].wire == "openai"
    assert cat.models["claude-haiku-5-5"].long_above == 100000
    assert cat.models["claude-opus-5-5"].long_prices is None


def test_model_returns_enabled_only(tmp_path):
    path = _write(tmp_path, lambda raw: raw["models"][0].update(enabled=False))
    cat = load_catalog(path)
    assert cat.model("claude-fable-5-2") is None
    assert cat.model("deepseek-flash").id == "deepseek-flash"
    assert cat.model("nope") is None


def test_task_models_are_model_and_fast_model():
    cat = catalog()
    assert cat.task_models("claude-opus-5-5") == {"claude-opus-5-5", "claude-haiku-5-5"}
    assert cat.task_models("deepseek-flash") == {"deepseek-flash"}
    assert cat.task_models("") == frozenset()


@pytest.mark.parametrize("mutate", [
    lambda raw: raw["models"][0].update(vendor="ghost"),
    lambda raw: raw["models"][0].update(fast_model="ghost"),
    lambda raw: raw["models"][0]["prices"].update(cache_read=0),
    lambda raw: raw["method"].update(reserve=0.5),
    lambda raw: raw["models"][0].update(coef=0),
    lambda raw: raw["models"][0]["prices"].update(output=400),
    lambda raw: raw["models"][0].update(context_cap=0),
    lambda raw: raw["models"][0].update(max_output=-1),
    lambda raw: raw["models"][0]["prices"].update(output=-1),
    lambda raw: raw["models"].append(copy.deepcopy(raw["models"][0])),
    lambda raw: raw["vendors"]["anthropic"].update(wire="grpc"),
    lambda raw: raw.update(sdk_penalty=0),
])
def test_bad_data_raises(tmp_path, mutate):
    with pytest.raises(CatalogError):
        load_catalog(_write(tmp_path, mutate))


def test_unreadable_file_raises(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(CatalogError):
        load_catalog(bad)
    with pytest.raises(CatalogError):
        load_catalog(tmp_path / "missing.json")


def test_cost_is_exact_micro_usd_rounded_up():
    spec = catalog().models["claude-opus-5-5"]  # 4 / 0.2 / 5 / 20
    assert cost_micros(spec, Usage(1_000_000, 0, 0, 0)) == 4_000_000
    assert cost_micros(spec, Usage(1000, 2000, 3000, 500)) == 4000 + 400 + 15000 + 10000
    # 1 cache-read token at 0.2 micro-USD is rounded up to a whole micro-USD
    assert cost_micros(spec, Usage(0, 1, 0, 0)) == 1
    assert cost_micros(spec, Usage()) == 0


def test_float_prices_do_not_drift():
    spec = catalog().models["claude-haiku-5-5"]  # input 0.1
    assert cost_micros(spec, Usage(input_tokens=70_000, output_tokens=3)) == 7000 + 2  # 1.5 rounds up


def test_haiku_55_long_context_switch():
    spec = catalog().models["claude-haiku-5-5"]
    at_limit = Usage(input_tokens=100_000, output_tokens=1000)
    assert cost_micros(spec, at_limit) == 10_000 + 500  # not above: normal prices
    over = Usage(input_tokens=1, cache_read_tokens=60_000, cache_write_tokens=40_000, output_tokens=1000)
    # exact expected: ceil(0.5 + 3000 + 25000 + 2500) = 30501
    assert cost_micros(spec, over) == 30501


def test_seconds_and_micros_at_the_anchor():
    # 0.175 USD per 3600 s = 48.611... micro-USD per second
    assert micros_for_seconds(1, ANCHOR) == 48
    assert micros_for_seconds(3600, ANCHOR) == 175_000
    assert micros_for_seconds(0, ANCHOR) == 0
    assert seconds_for_micros(1, ANCHOR) == 1
    assert seconds_for_micros(48, ANCHOR) == 1
    assert seconds_for_micros(49, ANCHOR) == 2
    assert seconds_for_micros(175_000, ANCHOR) == 3600
    assert seconds_for_micros(175_001, ANCHOR) == 3601
    assert seconds_for_micros(0, ANCHOR) == 0


def test_reservation_is_uncached_input_plus_max_output():
    spec = catalog().models["claude-sonnet-5-5"]  # input 2, output 10
    assert reservation_micros(spec, 1000, 500) == 2000 + 5000
    haiku = catalog().models["claude-haiku-5-5"]
    # long prices: ceil(100001 * 0.5) + 1000 * 2.5
    assert reservation_micros(haiku, 100_001, 1000) == 50001 + 2500


def test_every_model_may_be_opened_to_personal_keys():
    """Whether it is open is decided by the vendor's key in the admin panel (llm_auth.sdk_models), not here."""
    from kvist_cloud.llm_catalog import catalog

    assert all(spec.sdk for spec in catalog().models.values())


# --- the coefficient by our method ----------------------------------------------------------------------------------

@pytest.mark.parametrize(("exact", "round_number"), [
    ("0.01", 2), ("2", 2), ("2.1", 3), ("3.6", 5), ("8", 10), ("26", 30), ("35", 35), ("35.01", 40), ("37", 40),
    ("131", 135),
])
def test_a_coefficient_is_a_round_number_never_below_the_exact_one(exact, round_number):
    assert rounded_up(Decimal(exact)) == round_number


@pytest.mark.parametrize(("prices", "context", "name", "usd"), [
    ((4, 0.2, 5, 20), 256_000, "Claude Opus 5.5", 11.34),
    ((2, 0.2, 2.5, 10), 256_000, "Claude Sonnet 5", 7.41),
    ((0.1, 0.01, 0.125, 0.5), 100_000, "Claude Haiku 5.5", 0.30),
    ((2.5, 0.25, 2.5, 15), 256_000, "GPT-5.4", 9.10),
    ((4, 0.2, 4, 20), 256_000, "Kimi K3.1 Pro Highspeed", 15.61),
])
def test_an_hours_cost_is_the_one_in_the_documents_table(prices, context, name, usd):
    assert float(hour_cost(Prices(*prices), context, name, own_catalog().method)) == pytest.approx(usd, rel=0.01)


def test_the_models_we_sell_ourselves():
    assert {spec.id: spec.coef for spec in own_catalog().models.values()} == {
        "claude-fable-5-2": 125, "claude-fable-5-1": 155, "claude-opus-5-5": 75, "claude-opus-5": 120,
        "claude-sonnet-5-5": 40, "claude-sonnet-5": 50, "claude-sonnet-4-6": 70, "claude-haiku-5-5": 2,
        "claude-haiku-4-5": 25, "deepseek-flash": 5, "deepseek-v4-pro": 20}
