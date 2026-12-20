# -*- coding: utf-8 -*-
"""The history of a session lives in an immutable sidecar the document names in ``history_file``."""
from __future__ import annotations

import json

import pytest

from kernel.session import agent_logging
from kernel.session.agent_logging import get_sessions_dir, get_state_path
from kernel.session.durable_json import JsonStorageCorruptError
from kernel.session.session_store import SessionStore


def sidecars(agent, session: str = "default") -> list[str]:
    return sorted(path.name for path in get_sessions_dir(agent).glob(f"{session}.history.*.json"))


def raw_document(agent, session: str = "default") -> dict:
    return json.loads(get_state_path(agent, session).read_text(encoding="utf-8"))


def fill(agent, text: str = "first") -> None:
    agent._session_history = [{"goal": text, "role": "coder", "result": "done"}]
    agent._chat_history = [{"role": "system", "content": "prompt"}, {"role": "user", "content": text}]


def test_the_document_names_its_history_and_holds_no_lists(agent_factory):
    agent = agent_factory()
    fill(agent)

    agent._save_checkpoint("goal", 1)

    document = raw_document(agent)
    assert "session_history" not in document and "chat_history" not in document
    assert document["history_file"] in sidecars(agent)
    restored = agent_factory()
    assert restored._load_checkpoint() == ("goal", 1)
    assert restored._session_history == agent._session_history
    assert restored._chat_history == agent._chat_history


def test_a_checkpoint_after_an_unchanged_history_writes_and_redacts_no_history(agent_factory, monkeypatch):
    agent = agent_factory()
    fill(agent)
    agent._save_checkpoint("goal", 1)
    first = sidecars(agent)
    redacted: list[object] = []
    real = agent_logging.redact_value
    monkeypatch.setattr(agent_logging, "redact_value", lambda value, *a, **k: (redacted.append(value), real(value, *a, **k))[1])

    agent._save_checkpoint("goal", 2)
    agent._save_checkpoint("goal", 3, pending_action={"type": "write_file"})

    assert sidecars(agent) == first
    assert not any(isinstance(value, dict) and "session_history" in value for value in redacted)
    assert raw_document(agent)["history_file"] == first[0]


def test_a_changed_history_gets_a_new_sidecar_and_the_old_one_goes_when_nothing_names_it(agent_factory):
    agent = agent_factory()
    fill(agent, "first")
    agent._save_checkpoint("goal", 1)
    old = sidecars(agent)

    fill(agent, "second")
    # Not durable: the backup still holds the generation that names the old sidecar.
    agent._begin_run("goal", "run-1")
    assert len(sidecars(agent)) == 2 and old[0] in sidecars(agent)

    agent._save_checkpoint("goal", 2)
    assert sidecars(agent) == [raw_document(agent)["history_file"]]
    assert sidecars(agent) != old


def test_a_crash_between_the_sidecar_and_the_document_leaves_the_old_state_readable(agent_factory, monkeypatch):
    agent = agent_factory()
    fill(agent, "first")
    agent._save_checkpoint("goal", 1)
    old = sidecars(agent)
    fill(agent, "second")

    def crash(*args, **kwargs):
        raise OSError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(agent_logging, "_write_json_object", crash)
        with pytest.raises(OSError):
            agent._save_checkpoint("goal", 2)
    assert len(sidecars(agent)) == 2
    restored = agent_factory()
    assert restored._load_checkpoint() == ("goal", 1)
    assert restored._session_history[0]["goal"] == "first"

    agent._save_checkpoint("goal", 2)
    assert len(sidecars(agent)) == 1 and sidecars(agent) != old


def test_a_session_written_before_the_sidecar_is_read_and_moved_out_on_its_next_write(agent_factory):
    agent = agent_factory()
    state_path = get_state_path(agent)
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "session": "default",
                "session_history": [{"goal": "old"}],
                "chat_history": [{"role": "user", "content": "hi"}],
                "checkpoint": {"goal": "g", "step": 4},
            }
        ),
        encoding="utf-8",
    )

    assert agent._load_checkpoint() == ("g", 4)
    assert agent._session_history == [{"goal": "old"}]
    assert sidecars(agent) == []

    agent._save_checkpoint("g", 5)

    document = raw_document(agent)
    assert "session_history" not in document and document["history_file"] in sidecars(agent)
    assert agent_factory()._load_checkpoint() == ("g", 5)


def test_a_missing_sidecar_is_a_damaged_session(agent_factory):
    agent = agent_factory()
    fill(agent)
    agent._save_checkpoint("goal", 1)
    (get_sessions_dir(agent) / sidecars(agent)[0]).unlink()

    with pytest.raises(JsonStorageCorruptError):
        agent._read_session_document()
    with pytest.raises(JsonStorageCorruptError):
        agent._load_checkpoint()
    store = SessionStore(agent.executor.workspace)
    assert store.listing()["session_items"] == []
    assert any("damaged" in warning for warning in store.listing()["warnings"])


def test_a_reference_that_leaves_the_session_is_refused(agent_factory):
    agent = agent_factory()
    fill(agent)
    agent._save_checkpoint("goal", 1)
    state_path = get_state_path(agent)
    document = raw_document(agent)
    document["history_file"] = "../../outside.json"
    state_path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(JsonStorageCorruptError):
        agent._read_session_document()


def test_deleting_and_resetting_a_session_remove_its_sidecars(agent_factory):
    agent = agent_factory()
    agent.current_session = "other"
    fill(agent)
    agent._save_checkpoint("goal", 1)
    agent.current_session = "default"
    fill(agent, "mine")
    agent._save_checkpoint("goal", 1)
    assert sidecars(agent, "other") and sidecars(agent, "default")

    assert agent._delete_session("other") is True
    assert sidecars(agent, "other") == []
    assert not list(get_sessions_dir(agent).glob(".other.history.*.json.lock"))
    assert sidecars(agent, "default")

    agent_logging.reset_session(agent)
    assert sidecars(agent, "default") == []
    assert agent._read_session_document()["session_history"] == []


def test_a_secret_in_the_history_never_reaches_the_sidecar(agent_factory):
    agent = agent_factory()
    secret = "sk-proj-" + "a" * 24
    agent._session_history = [{"goal": f"use {secret}", "role": "coder", "result": "ok"}]

    agent._save_checkpoint("goal", 1)

    assert secret not in (get_sessions_dir(agent) / sidecars(agent)[0]).read_text(encoding="utf-8")


def test_titling_reads_the_history_through_the_sidecar(agent_factory):
    agent = agent_factory()
    fill(agent)
    agent._save_checkpoint("goal", 1)
    before = raw_document(agent)["history_file"]

    assert agent._read_session_document()["session_history"] == agent._session_history
    agent.rename_session("A title")

    document = raw_document(agent)
    assert document["title"] == "A title" and document["history_file"] == before
