# -*- coding: utf-8 -*-
"""Every session keeps its own provider, models and effort; the config is what a new one starts with."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from kernel.protocol.event_stdio import _build_in_session
from kernel.sandbox.executor import SafeExecutor
from kernel.session import agent_logging, model_choice
from kernel.session.session_store import SessionStore


def config(**changes):
    return SimpleNamespace(**{"provider": "openai", "fast_model": "f", "smart_model": "s", "reasoning_effort": "high", **changes})


@pytest.fixture
def store(tmp_path):
    made = SessionStore(tmp_path)
    agent_logging.create_session(made, "mine")
    made.current_session = "mine"
    return made


def test_a_choice_is_kept_in_the_session_and_read_back(store):
    model_choice.remember(store, config())
    kept = model_choice.read(agent_logging.read_session_document(store, "mine"))
    assert kept == model_choice.ModelChoice("openai", "f", "s", "high")
    assert kept.models == {"fast": "f", "smart": "s"}


def test_nothing_is_written_for_a_session_without_a_document(tmp_path):
    store = SessionStore(tmp_path)
    store.current_session = "unsaved"
    model_choice.remember(store, config())
    assert not agent_logging.get_state_path(store, "unsaved").exists()


@pytest.mark.parametrize("stored", [None, "x", {}, {"provider": "openai", "fast": "f", "smart": "", "effort": "low"}])
def test_an_old_or_damaged_choice_is_none(stored):
    assert model_choice.read({"model_choice": stored}) is None


def test_a_save_of_the_session_carries_the_choice(store):
    store.config = config(reasoning_effort="low")
    assert agent_logging._session_document(store)["model_choice"]["effort"] == "low"
    store.config = None
    assert "model_choice" not in agent_logging._session_document(store)


def test_a_session_is_opened_with_its_own_choice_over_the_launchers(store):
    model_choice.remember(store, config())
    asked = []

    def build(executor, **options):
        asked.append(options)
        return "built"

    built, note = _build_in_session(build, SafeExecutor(store.session_workspace), "mine", provider_override="groq", models_override={"fast": "x", "smart": "y"})
    assert (built, note) == ("built", "")
    assert asked == [{"session": "mine", "provider_override": "openai", "models_override": {"fast": "f", "smart": "s"}, "effort": "high"}]


def test_a_provider_that_is_gone_leaves_the_session_on_the_usual_model(store):
    model_choice.remember(store, config())

    def build(executor, **options):
        if options["provider_override"] == "openai":
            raise RuntimeError("no key")
        return options["provider_override"]

    built, note = _build_in_session(build, SafeExecutor(store.session_workspace), "mine", provider_override="groq", models_override=None)
    assert built == "groq" and "no key" in note


def test_an_unknown_session_is_refused(store):
    with pytest.raises(ValueError, match="nothere"):
        _build_in_session(lambda *_a, **_k: "built", SafeExecutor(store.session_workspace), "nothere")
