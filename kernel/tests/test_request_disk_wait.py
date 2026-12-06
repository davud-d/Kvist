# -*- coding: utf-8 -*-
"""A request must not wait for the disk: git facts in the background, fewer flushes."""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace

from kernel.context.git_facts import GitFacts
from kernel.session.agent_logging import get_active_session_path, save_active_session
from kernel.session.durable_json import _exclusive_path_lock, read_json_object, write_json_object


def test_facts_read_in_time_are_returned_as_they_are():
    assert GitFacts(lambda: ("main (clean)", "log")).current(wait=5) == ("main (clean)", "log")


def test_a_slow_read_holds_the_request_only_so_long_and_its_result_is_marked_old():
    release, reads = threading.Event(), []

    def read():
        reads.append(1)
        if len(reads) > 1:
            release.wait(5)
        return "main (clean)", ""

    facts = GitFacts(read)
    facts.current(wait=5)

    assert facts.current(wait=0.01) == ("main (clean); as read at an earlier request", "")
    facts.current(wait=0.01)
    assert len(reads) == 2  # the unfinished read is waited on, not started again
    release.set()


def test_a_request_takes_the_read_made_ahead_of_it_once():
    reads, finished = [], threading.Event()

    def read():
        reads.append(1)
        finished.set()
        return f"main ({len(reads)})", ""

    facts = GitFacts(read)
    facts.prefetch()
    assert finished.wait(5)
    facts._pending.wait(5)

    assert facts.current(wait=5) == ("main (1); as read before this request", "")
    assert facts.current(wait=5) == ("main (2)", "")


def test_only_the_primary_of_a_durable_write_is_flushed(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    # On Windows the first lock of a path writes and flushes its lock file once; that is not the write's own flush.
    with _exclusive_path_lock(path, tmp_path):
        pass
    flushed = []
    monkeypatch.setattr(os, "fsync", flushed.append)

    write_json_object(path, {"step": 1}, boundary=tmp_path)
    durable = len(flushed)
    write_json_object(path, {"step": 2}, boundary=tmp_path, durable=False)

    assert durable == (1 if os.name == "nt" else 2)  # the file, and its directory on POSIX
    assert len(flushed) == durable
    assert read_json_object(path, boundary=tmp_path) == {"step": 2}
    # The copy keeps the generation that is known to be on disk.
    assert read_json_object(tmp_path / "state.json.bak", boundary=tmp_path) == {"step": 1}


def test_the_active_marker_is_rewritten_only_for_another_session(tmp_path):
    (tmp_path / ".kvist").mkdir()
    agent = SimpleNamespace(session_workspace=tmp_path, executor=SimpleNamespace(workspace=tmp_path))

    save_active_session(agent, "one")
    marker = get_active_session_path(agent)
    first = marker.read_bytes()
    save_active_session(agent, "one")
    assert marker.read_bytes() == first

    save_active_session(agent, "two")
    assert read_json_object(marker, boundary=tmp_path)["session"] == "two"
