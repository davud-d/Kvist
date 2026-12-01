# -*- coding: utf-8 -*-
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from kernel.llm import pricing

_ROOT = Path(__file__).resolve().parents[2]

_PRICES = {
    "claude-sonnet-5": {"provider": "anthropic", "input": 2.0, "output": 10.0, "cache_read": 0.2, "cache_write": 2.5,
                        "max_output_tokens": 128000},
    "gpt-5": {"provider": "openai", "input": 1.25, "output": 10.0, "cache_read": 0.125, "cache_write": None},
    "deepseek-flash": {"provider": "deepseek", "input": 0.3, "output": 1.2, "cache_read": 0.006, "cache_write": 0.0},
    "groq/openai/gpt-oss-120b": {"provider": "groq", "input": 0.15, "output": 0.6, "cache_read": None, "cache_write": None},
    # Same bare name under another vendor: must never answer for the wrong provider.
    "shared-name": {"provider": "bedrock", "input": 9.0, "output": 9.0, "cache_read": None, "cache_write": None},
}


@pytest.fixture(autouse=True)
def _fixture_table(monkeypatch):
    monkeypatch.setattr(pricing, "_table", lambda: _PRICES)


def test_direct_provider_returns_the_four_prices():
    assert pricing.lookup_price("anthropic", "claude-sonnet-5") == {
        "input": 2.0, "output": 10.0, "cache_read": 0.2, "cache_write": 2.5,
    }


def test_unstated_cache_price_stays_none_inside_the_answer():
    assert pricing.lookup_price("openai", "gpt-5")["cache_write"] is None


def test_prefixed_table_keys_are_found_by_the_bare_model_id():
    assert pricing.lookup_price("groq", "openai/gpt-oss-120b")["input"] == 0.15


def test_kvist_provider_name_maps_to_the_table_provider():
    assert pricing.lookup_price("deepseek", "deepseek-flash")["output"] == 1.2


def test_the_same_model_name_under_another_vendor_is_not_returned():
    assert pricing.lookup_price("anthropic", "shared-name") is None


def test_openrouter_resolves_vendor_models_to_the_vendor_list_price():
    assert pricing.lookup_price("openrouter", "anthropic/claude-sonnet-5")["input"] == 2.0


@pytest.mark.parametrize("model", ["meta-llama/llama-4", "claude-sonnet-5", "anthropic/", ""])
def test_openrouter_models_it_cannot_price_are_none(model):
    assert pricing.lookup_price("openrouter", model) is None


@pytest.mark.parametrize("provider", ["chatgpt", "anymodel", "omniroute", "freeflow"])
def test_subscription_and_gateway_providers_are_never_priced(provider):
    assert pricing.lookup_price(provider, "claude-sonnet-5") is None
    assert pricing.lookup_price(provider, "cc/claude-sonnet-5") is None


def test_unknown_model_and_unknown_provider_are_none():
    assert pricing.lookup_price("anthropic", "claude-nope") is None
    assert pricing.lookup_price("nowhere", "claude-sonnet-5") is None


def test_max_output_tokens_follows_the_same_routing_as_prices():
    assert pricing.lookup_max_output_tokens("anthropic", "claude-sonnet-5") == 128000
    assert pricing.lookup_max_output_tokens("openrouter", "anthropic/claude-sonnet-5") == 128000
    assert pricing.lookup_max_output_tokens("anymodel", "claude-sonnet-5") is None


def test_max_output_tokens_is_none_when_unstated_or_the_model_is_unknown():
    assert pricing.lookup_max_output_tokens("openai", "gpt-5") is None
    assert pricing.lookup_max_output_tokens("anthropic", "claude-nope") is None


def test_bundled_table_covers_the_models_kvist_offers(monkeypatch):
    monkeypatch.undo()  # drop the fixture table, read the committed file
    for provider, model in [("anthropic", "claude-sonnet-5"), ("deepseek", "deepseek-flash"), ("openai", "gpt-5")]:
        price = pricing.lookup_price(provider, model)
        assert price is not None and price["input"] > 0 and price["output"] > 0


def test_pyproject_ships_the_price_table():
    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "model_prices.json" in pyproject["tool"]["setuptools"]["package-data"]["kernel.llm"]


def test_call_cost_bills_cached_parts_at_their_own_rates():
    # 300 uncached * 2 + 600 read * 0.2 + 100 written * 2.5 + 50 out * 10 = 1470 micro-dollars
    cost, approximate = pricing.call_cost("anthropic", "claude-sonnet-5", 1000, 50, 600, 100, False)

    assert cost == pytest.approx(0.00147)
    assert approximate is False


def test_call_cost_without_cache_data_treats_it_as_zero():
    cost, approximate = pricing.call_cost("anthropic", "claude-sonnet-5", 1000, 50, None, None, False)

    assert cost == pytest.approx((1000 * 2.0 + 50 * 10.0) / 1e6)
    assert approximate is False


def test_call_cost_uses_the_input_price_when_the_cache_price_is_missing():
    # gpt-5 states no cache_write price: 100 written tokens are billed as input, an upper bound.
    cost, approximate = pricing.call_cost("openai", "gpt-5", 1000, 10, 400, 100, False)

    assert cost == pytest.approx((500 * 1.25 + 400 * 0.125 + 100 * 1.25 + 10 * 10.0) / 1e6)
    assert approximate is True


def test_call_cost_stays_exact_when_a_missing_cache_price_is_not_needed():
    _, approximate = pricing.call_cost("openai", "gpt-5", 1000, 10, 400, None, False)

    assert approximate is False


def test_call_cost_keeps_a_stated_zero_cache_write_price():
    cost, approximate = pricing.call_cost("deepseek", "deepseek-flash", 1000, 0, 0, 1000, False)

    assert cost == 0.0
    assert approximate is False


def test_call_cost_of_estimated_counts_is_approximate():
    _, approximate = pricing.call_cost("anthropic", "claude-sonnet-5", 1000, 50, None, None, True)

    assert approximate is True


def test_call_cost_is_none_for_a_model_outside_the_table_and_for_a_subscription():
    assert pricing.call_cost("anthropic", "claude-nope", 1000, 50, None, None, False) == (None, False)
    assert pricing.call_cost("chatgpt", "claude-sonnet-5", 1000, 50, None, None, False) == (None, False)



def test_a_chatgpt_plan_call_has_no_bill_but_an_api_equivalent():
    assert pricing.plan_of("chatgpt") == "chatgpt"
    assert pricing.plan_of("openai") is None
    assert pricing.call_cost("chatgpt", "gpt-5", 1000, 10, 400, None, False) == (None, False)
    plan = pricing.api_equivalent_cost("chatgpt", "gpt-5", 1000, 10, 400, None, False)
    assert plan == pricing.call_cost("openai", "gpt-5", 1000, 10, 400, None, False)
    assert plan[0] is not None and plan[0] > 0


def test_no_api_equivalent_outside_a_plan_or_for_a_model_the_api_does_not_price():
    assert pricing.api_equivalent_cost("openai", "gpt-5", 1000, 10, None, None, False) == (None, False)
    assert pricing.api_equivalent_cost("chatgpt", "gpt-nonexistent", 1000, 10, None, None, False) == (None, False)
