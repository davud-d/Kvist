# -*- coding: utf-8 -*-
"""A kept model list answers at once; the provider is asked again behind the caller's back."""
from __future__ import annotations

import threading

import pytest

from kernel.llm import llm_clients, model_facts, model_list_cache


def asked(answers: list):
    """A fetch that records its calls and answers with the next item (an exception is raised)."""
    calls: list[int] = []

    def fetch() -> list[str]:
        calls.append(1)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return fetch, calls


def test_the_first_list_is_waited_for_and_then_kept():
    fetch, calls = asked([["a"], ["b"]])
    assert model_list_cache.get("deepseek", "k", fetch) == ["a"]
    assert model_list_cache.get("deepseek", "k", fetch) == ["a"]
    assert len(calls) == 1


def test_another_key_does_not_read_this_ones_list():
    fetch, calls = asked([["a"], ["b"]])
    model_list_cache.get("deepseek", "k1", fetch)
    assert model_list_cache.get("deepseek", "k2", fetch) == ["b"]
    assert len(calls) == 2


def test_the_next_process_uses_the_list_at_once_and_refreshes_it():
    model_list_cache.get("deepseek", "k", lambda: ["old"])
    model_list_cache.forget_memory()
    release = threading.Event()
    changes: list = []

    def slow() -> list[str]:
        release.wait(5)
        return ["new"]

    assert model_list_cache.get("deepseek", "k", slow, on_change=lambda old, new: changes.append((old, new))) == ["old"]
    release.set()
    model_list_cache.wait_for_refreshes()
    assert changes == [(["old"], ["new"])]
    assert model_list_cache.get("deepseek", "k", slow) == ["new"]


def test_a_failed_refresh_keeps_the_list():
    model_list_cache.get("deepseek", "k", lambda: ["old"])
    model_list_cache.forget_memory()
    fetch, calls = asked([RuntimeError("down")])
    assert model_list_cache.get("deepseek", "k", fetch) == ["old"]
    model_list_cache.wait_for_refreshes()
    assert model_list_cache.get("deepseek", "k", fetch) == ["old"]
    assert calls


def test_a_forced_refresh_asks_now():
    model_list_cache.get("deepseek", "k", lambda: ["old"])
    assert model_list_cache.get("deepseek", "k", lambda: ["new"], force_refresh=True) == ["new"]


def test_nothing_kept_and_no_answer_reaches_the_caller():
    fetch, _calls = asked([RuntimeError("down")])
    with pytest.raises(RuntimeError, match="down"):
        model_list_cache.get("deepseek", "k", fetch)


def test_the_facts_come_back_with_the_list():
    def fetch() -> list[str]:
        model_facts.remember("deepseek", [{"id": "m", "context_window": 128000, "input_modalities": ["text", "image"]}])
        return ["m"]

    model_list_cache.get("deepseek", "k", fetch)
    llm_clients.clear_model_discovery_cache()
    model_list_cache.get("deepseek", "k", lambda: ["m"])
    assert model_facts.facts_for("deepseek", "m") == model_facts.ModelFacts(
        context_window=128000, sees_images=True, hears_audio=False, sees_video=False)


def test_a_provider_lent_by_another_computer_leaves_nothing_on_disk(monkeypatch):
    from kernel.config import user_config

    monkeypatch.setattr(user_config, "provider_is_held_in_memory", lambda: True)
    model_list_cache.get("deepseek", "k", lambda: ["a"])
    assert not user_config.beside_user_config("model-lists.json")[0].exists()


def test_a_broken_cache_file_is_only_a_miss():
    from kernel.config import user_config

    path = user_config.beside_user_config("model-lists.json")[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert model_list_cache.get("deepseek", "k", lambda: ["a"]) == ["a"]
