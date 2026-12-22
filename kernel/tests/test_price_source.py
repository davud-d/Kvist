# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import threading
import time

import pytest

from kernel.config import user_config
from kernel.llm import price_source, pricing

_SOURCE = {
    "sample_spec": {"input_cost_per_token": 0.0, "output_cost_per_token": 0.0},
    "claude-brand-new": {
        "litellm_provider": "anthropic",
        "input_cost_per_token": 2e-06, "output_cost_per_token": 1e-05,
        "cache_read_input_token_cost": 1e-07, "cache_creation_input_token_cost": 2.5e-06,
        "max_output_tokens": 128000,
    },
}


@pytest.fixture(autouse=True)
def _fresh_tables(monkeypatch):
    monkeypatch.setattr(price_source, "_MIN_MODELS", 1)
    pricing.forget_table()
    yield
    pricing.forget_table()


def _kept_path():
    return user_config.beside_user_config("model-prices.json")[0]


def test_a_refresh_prices_a_model_the_build_does_not_know(monkeypatch, tmp_path):
    assert pricing.lookup_price("anthropic", "claude-brand-new") is None
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)

    assert price_source.refresh() is True

    assert tmp_path in _kept_path().parents
    assert pricing.lookup_price("anthropic", "claude-brand-new") == {
        "input": 2.0, "output": 10.0, "cache_read": 0.1, "cache_write": 2.5,
    }
    assert pricing.lookup_max_output_tokens("anthropic", "claude-brand-new") == 128000


def test_without_a_network_the_build_table_answers():
    # conftest makes every download fail the way a missing network does.
    assert price_source.refresh() is False

    assert not _kept_path().exists()
    assert pricing.lookup_price("anthropic", "claude-sonnet-5-6")["input"] > 0


def test_a_table_kept_today_is_not_fetched_again(monkeypatch):
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)
    assert price_source.refresh() is True

    def unexpected() -> dict:
        raise AssertionError("fetched again within a day")

    monkeypatch.setattr(price_source, "_download", unexpected)
    assert price_source.refresh() is False


def test_a_table_older_than_a_day_is_fetched_again(monkeypatch):
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)
    assert price_source.refresh() is True
    old = time.time() - price_source.MAX_AGE_SECONDS - 60
    os.utime(_kept_path(), (old, old))

    assert price_source.refresh() is True


def test_a_cut_answer_does_not_replace_the_table(monkeypatch):
    monkeypatch.setattr(price_source, "_MIN_MODELS", 5)
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)

    assert price_source.refresh() is False
    assert not _kept_path().exists()


def test_a_build_newer_than_the_kept_table_wins(monkeypatch):
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)
    assert price_source.refresh() is True
    kept = json.loads(_kept_path().read_text(encoding="utf-8"))
    kept["saved_at"] = 1.0
    _kept_path().write_text(json.dumps(kept), encoding="utf-8")
    pricing.forget_table()

    assert pricing.lookup_price("anthropic", "claude-brand-new") is None
    assert pricing.lookup_price("anthropic", "claude-sonnet-5-6") is not None


def test_a_kept_table_with_a_broken_row_is_not_used(monkeypatch):
    monkeypatch.setattr(price_source, "_download", lambda: _SOURCE)
    assert price_source.refresh() is True
    kept = json.loads(_kept_path().read_text(encoding="utf-8"))
    kept["models"]["claude-brand-new"]["input"] = "free"
    _kept_path().write_text(json.dumps(kept), encoding="utf-8")
    pricing.forget_table()

    assert pricing.lookup_price("anthropic", "claude-brand-new") is None
    assert pricing.lookup_price("anthropic", "claude-sonnet-5-6") is not None


def _started_refreshes(monkeypatch) -> list[int]:
    calls: list[int] = []
    monkeypatch.setattr(price_source, "_started", False)
    monkeypatch.setattr(price_source, "refresh", lambda: calls.append(1))
    price_source.start()
    price_source.start()
    for thread in threading.enumerate():
        if thread.name == "kvist-prices":
            thread.join(5)
    return calls


def test_start_refreshes_once_per_process(monkeypatch):
    assert _started_refreshes(monkeypatch) == [1]


def test_with_the_background_update_turned_off_nothing_is_fetched(monkeypatch):
    monkeypatch.setenv("KVIST_AUTO_UPDATE", "0")

    assert _started_refreshes(monkeypatch) == []
