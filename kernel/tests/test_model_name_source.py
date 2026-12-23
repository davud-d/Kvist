# -*- coding: utf-8 -*-
"""The model names of models.dev: fetched in the background, kept on disk, and off for whoever wants that."""
from __future__ import annotations

import os
import threading
import time

import pytest

from kernel.config import user_config
from kernel.llm import model_name_source, model_names
from kernel.llm.catalog import CATALOG
from kernel.llm.model_names import model_name

_SOURCE = {
    "deepseek": {"models": {
        "deepseek-flash": {"name": "DeepSeek V5 Flash 0115"},
        "deepseek-v4-pro": {"name": "DeepSeek V4 Pro (New)"},
        "raw-id": {"name": "raw-id"},
        "escape": {"name": "Bad\x1b[2J"},
        "nameless": {},
    }},
    "opencode": {"models": {"deepseek-flash": {"name": "DeepSeek Flash at Zen"}}},
    "a-provider-kvist-does-not-know": {"models": {"deepseek-flash": {"name": "Somebody else's"}}},
}


@pytest.fixture(autouse=True)
def _small_answer(monkeypatch):
    monkeypatch.setattr(model_name_source, "_MIN_NAMES", 1)


def _kept_path():
    return user_config.beside_user_config(model_names.KEPT_FILENAME)[0]


def _answer(monkeypatch, source=_SOURCE, etag='W/"one"') -> list[str]:
    asked: list[str] = []

    def download(known: str):
        asked.append(known)
        return (None, known) if known == etag else (source, etag)

    monkeypatch.setattr(model_name_source, "_download", download)
    return asked


def _make_old() -> None:
    old = time.time() - model_name_source.MAX_AGE_SECONDS - 60
    os.utime(_kept_path(), (old, old))


def _run_start(monkeypatch) -> None:
    monkeypatch.setattr(model_name_source, "_started", False)
    model_name_source.start()
    for thread in threading.enumerate():
        if thread.name == "kvist-model-names":
            thread.join(5)


def test_a_refresh_names_the_release_that_answers_now(monkeypatch, tmp_path):
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V4.1 Flash 1214"
    _answer(monkeypatch)

    assert model_name_source.refresh() is True

    assert tmp_path in _kept_path().parents
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V5 Flash 0115"
    assert model_name("deepseek-v4-pro", "deepseek") == "DeepSeek V4 Pro"


def test_a_name_belongs_to_its_provider(monkeypatch):
    _answer(monkeypatch)
    model_name_source.refresh()

    assert model_name("deepseek-flash", "opencode-zen") == "DeepSeek Flash at Zen"
    assert "0115" not in model_name("deepseek-flash", "custom:mine")
    assert "0115" not in model_name("deepseek-flash")


def test_a_name_that_is_the_id_or_would_reach_the_terminal_as_a_command_is_left_to_the_rules(monkeypatch):
    _answer(monkeypatch)
    model_name_source.refresh()

    assert model_name("raw-id", "deepseek") == "Raw Id"
    assert model_name("escape", "deepseek") == "Escape"


def test_names_kept_today_are_not_asked_for_again(monkeypatch):
    asked = _answer(monkeypatch)
    assert model_name_source.refresh() is True
    assert model_name_source.refresh() is False
    assert asked == [""]


def test_an_unchanged_catalog_is_not_downloaded_again(monkeypatch):
    asked = _answer(monkeypatch)
    model_name_source.refresh()
    _make_old()

    assert model_name_source.refresh() is False

    assert asked == ["", 'W/"one"']
    assert time.time() - _kept_path().stat().st_mtime < 60
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V5 Flash 0115"


def test_a_cut_answer_does_not_replace_the_names(monkeypatch):
    _answer(monkeypatch)
    model_name_source.refresh()
    _make_old()
    monkeypatch.setattr(model_name_source, "_MIN_NAMES", 50)
    _answer(monkeypatch, {"deepseek": {"models": {}}}, 'W/"two"')

    assert model_name_source.refresh() is False
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V5 Flash 0115"


def test_without_a_network_or_with_a_broken_file_the_builds_names_answer():
    # conftest makes every download fail the way a missing network does.
    assert model_name_source.refresh() is False
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V4.1 Flash 1214"

    _kept_path().parent.mkdir(parents=True, exist_ok=True)
    _kept_path().write_text("{", encoding="utf-8")
    model_names.forget_kept()
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V4.1 Flash 1214"


def test_start_fetches_in_the_background(monkeypatch):
    asked = _answer(monkeypatch)
    monkeypatch.delenv("KVIST_AUTO_UPDATE", raising=False)
    _run_start(monkeypatch)
    assert asked == [""] and _kept_path().exists()


@pytest.mark.parametrize("config", [{"api_settings": {"online_model_names": False}}, {"auto_update": False}])
def test_whoever_turned_it_off_sends_nothing_and_keeps_nothing(monkeypatch, config):
    monkeypatch.delenv("KVIST_AUTO_UPDATE", raising=False)
    _answer(monkeypatch)
    model_name_source.refresh()
    _make_old()
    asked = _answer(monkeypatch)
    user_config.save_user_config(config)

    _run_start(monkeypatch)

    assert asked == []
    assert not _kept_path().exists()
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V4.1 Flash 1214"


def test_the_environment_switch_turns_it_off_too(monkeypatch):
    asked = _answer(monkeypatch)
    monkeypatch.setenv("KVIST_AUTO_UPDATE", "0")
    _run_start(monkeypatch)
    assert asked == []


def test_every_mapped_provider_is_one_kvist_has():
    known = CATALOG["core_providers"].keys() | CATALOG["manual_providers"].keys()
    assert CATALOG["model_names"]["models_dev"].keys() <= known
    assert CATALOG["model_names"]["served"].keys() <= known
