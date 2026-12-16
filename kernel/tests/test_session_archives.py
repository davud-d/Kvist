# -*- coding: utf-8 -*-
"""The originals a compaction cut out of a conversation live and die with their session."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kernel.agent.compaction import _next_compaction_id
from kernel.session import agent_logging, durable_json
from kernel.session.durable_json import JsonStorageError, JsonStorageSecurityError
from kernel.tests.conftest import requires_posix


def _archive(agent, session: str, *, nested: bool = True) -> Path:
    """An archive in the layout compaction writes: ``<workspace>/.kvist/compact/<session>/c1/<number>.txt``."""
    folder = agent.executor.workspace / ".kvist" / "compact" / session / "c1"
    folder.mkdir(parents=True)
    (folder / "1.txt").write_text("#1 output\n\ncut text", encoding="utf-8")
    (folder / "index.txt").write_text("1: cut", encoding="utf-8")
    if nested:
        (folder / "deeper").mkdir()
        (folder / "deeper" / "2.txt").write_text("deeper", encoding="utf-8")
    return folder.parent


def _stored(agent, session: str) -> None:
    agent.new_session(session)
    agent._session_history = [{"goal": "work"}]
    agent.save_session()


def test_the_folder_deleted_is_the_one_compaction_writes(agent_factory):
    agent = agent_factory()
    root = agent.executor.workspace
    folder = _archive(agent, "old")

    assert _next_compaction_id(root, "old") == "c2"
    shutil.rmtree(folder)
    assert _next_compaction_id(root, "old") == "c1"


def test_deleting_a_session_deletes_its_archive_and_only_its_own(agent_factory):
    agent = agent_factory()
    _stored(agent, "old")
    _stored(agent, "old-two")
    old, other = _archive(agent, "old"), _archive(agent, "old-two")
    agent.new_session("keeper")

    assert agent._delete_session("old") is True

    assert not old.exists()
    assert (other / "c1" / "deeper" / "2.txt").is_file()


def test_the_archive_of_a_session_without_a_document_goes_too(agent_factory):
    agent = agent_factory()
    folder = _archive(agent, "ghost")

    assert agent._delete_session("ghost") is False

    assert not folder.exists()


def test_a_session_that_never_compacted_leaves_no_folders_behind(agent_factory):
    agent = agent_factory()
    _stored(agent, "plain")
    agent.new_session("keeper")

    assert agent._delete_session("plain") is True

    assert not (agent.executor.workspace / ".kvist" / "compact").exists()


def test_reset_removes_the_archive_and_keeps_the_session(agent_factory):
    agent = agent_factory()
    _stored(agent, "busy")
    folder = _archive(agent, "busy")

    agent_logging.reset_session(agent)

    assert not folder.exists()
    assert agent.current_session == "busy"
    assert "busy" in agent._list_sessions()


def test_a_new_session_under_an_old_name_does_not_inherit_its_archive(agent_factory):
    agent = agent_factory()
    folder = _archive(agent, "again")

    agent.new_session("again")

    assert not folder.exists()


@requires_posix
def test_links_inside_an_archive_are_removed_as_links(agent_factory, tmp_path):
    agent = agent_factory()
    _stored(agent, "old")
    folder = _archive(agent, "old")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine", encoding="utf-8")
    (folder / "c1" / "to-folder").symlink_to(outside, target_is_directory=True)
    (folder / "c1" / "to-file").symlink_to(outside / "keep.txt")
    agent.new_session("keeper")

    agent._delete_session("old")

    assert not folder.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "mine"


@requires_posix
def test_a_session_folder_that_is_a_link_is_refused_and_the_session_stays(agent_factory, tmp_path):
    agent = agent_factory()
    _stored(agent, "old")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine", encoding="utf-8")
    compact = agent.executor.workspace / ".kvist" / "compact"
    compact.mkdir(parents=True)
    (compact / "old").symlink_to(outside, target_is_directory=True)
    agent.new_session("keeper")

    with pytest.raises(JsonStorageSecurityError):
        agent._delete_session("old")

    assert (outside / "keep.txt").is_file()
    assert "old" in agent._list_sessions()


def test_an_archive_that_cannot_be_removed_is_an_error_and_the_session_stays(agent_factory, monkeypatch):
    agent = agent_factory()
    _stored(agent, "old")
    folder = _archive(agent, "old")
    agent.new_session("keeper")

    def refuse(path, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(durable_json.shutil, "rmtree", refuse)
    with pytest.raises(JsonStorageError, match="Cannot remove storage folder"):
        agent._delete_session("old")
    monkeypatch.undo()

    assert folder.is_dir()
    assert "old" in agent._list_sessions()
    # Trying again, once the disk allows it, finishes the job.
    assert agent._delete_session("old") is True
    assert not folder.exists()


def test_a_session_name_cannot_reach_outside_the_compact_folder(agent_factory):
    agent = agent_factory()
    victim = agent.executor.workspace / ".kvist" / "sessions"
    victim.mkdir(parents=True)

    with pytest.raises(ValueError, match="Invalid session name"):
        agent._delete_session("../sessions")

    assert victim.is_dir()
