# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.tests.conftest import adopt_kvist, make_command, requires_posix


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    nested = tmp_path / "cloud" / "backend"
    nested.mkdir(parents=True)
    adopt_kvist(nested)
    (nested / "api.py").write_text("original\n", encoding="utf-8")
    return SafeExecutor(tmp_path), SafeExecutor(nested)


@pytest.mark.parametrize("action", ["write_file", "replace_in_file", "append_file", "delete_file"])
@pytest.mark.parametrize("read", ["full", "range", "multiple"])
def test_changed_since_read_is_rejected_until_reread(pair, action, read):
    outer, inner = pair
    path = "cloud/backend/api.py"
    if read == "multiple":
        outer._read_multiple_files([path])
    elif read == "range":
        outer._read_file(path, 1, 1)
    else:
        outer._read_file(path)
    inner._write_file("api.py", "original\nnew lines\n")
    args = {
        "write_file": {"content": "changed"},
        "replace_in_file": {"old_text": "original", "new_text": "updated"},
        "append_file": {"content": "next"},
        "delete_file": {},
    }
    command = make_command(action, {"path": path, **args[action]})
    with pytest.raises(ExecutorError, match="Read it again"):
        outer.execute(command)
    assert (inner.workspace / "api.py").read_text() == "original\nnew lines\n"
    assert not (outer.workspace / ".kvist/change_journal.json").exists()
    outer._read_file(path)
    assert outer.execute(command).ok


def test_external_replacement_same_size_and_timestamp(pair):
    import os

    outer, inner = pair
    target = inner.workspace / "api.py"
    inner._read_file("api.py")
    info = target.stat()
    other = outer.workspace / "incoming"
    other.write_bytes(b"replaced\n")
    os.utime(other, ns=(info.st_atime_ns, info.st_mtime_ns))
    other.replace(target)
    with pytest.raises(ExecutorError, match="Read it again"):
        inner._write_file("api.py", "old")
    assert target.read_bytes() == b"replaced\n"


def test_missing_then_created_or_deleted_then_recreated(pair):
    outer, inner = pair
    path = "cloud/backend/new"
    with pytest.raises(ExecutorError, match="File not found"):
        outer._read_file(path)
    inner._write_file("new", "other")
    with pytest.raises(ExecutorError, match="Read it again"):
        outer._write_file(path, "stale")
    outer._read_file(path)
    inner._delete_file("new")
    with pytest.raises(ExecutorError, match="Read it again"):
        outer._write_file(path, "resurrect")
    assert not (inner.workspace / "new").exists()


@pytest.mark.parametrize("action", ["write_file", "append_file", "replace_in_file", "delete_file"])
def test_waiting_for_approval_never_blocks_another_writer(pair, action, monkeypatch):
    outer, inner = pair
    path = "cloud/backend/api.py"
    outer.write_approval_enabled = True
    waiting = threading.Event()
    resume = threading.Event()

    def hold(*args):
        waiting.set()
        assert resume.wait(10)

    monkeypatch.setattr(outer, "_confirm_delete" if action == "delete_file" else "_confirm_overwrite", hold)
    edit = {
        "write_file": (outer._write_file, path, "edited"),
        "append_file": (outer._append_file, path, "appended"),
        "replace_in_file": (outer._replace_in_file, path, "original", "edited"),
        "delete_file": (outer._delete_file, path),
    }
    same = SafeExecutor(outer.workspace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(*edit[action])
        try:
            assert waiting.wait(5)
            assert pool.submit(same._write_file, "unrelated", "ok").result(timeout=5).ok
            assert pool.submit(inner._write_file, "api.py", "neighbor").result(timeout=5).ok
        finally:
            resume.set()
        with pytest.raises(ExecutorError, match="changed"):
            pending.result(timeout=5)
    assert (inner.workspace / "api.py").read_text() == "neighbor"


def test_checkpoint_preview_does_not_authorize_a_different_file(pair):
    outer, inner = pair
    command = make_command("write_file", {"path": "cloud/backend/api.py", "content": "mine"})
    preview = outer.preview_write(command)
    outer.begin_action_transaction("run", "action", preview=preview)
    inner._write_file("api.py", "other")
    with pytest.raises(ExecutorError, match="Read it again"):
        outer.execute(command)
    outer.end_action_transaction()
    assert (inner.workspace / "api.py").read_text() == "other"


def test_nested_appenders_serialize_across_distinct_workspaces(pair):
    outer, inner = pair
    barrier = threading.Barrier(2)

    def append(executor, path, prefix):
        barrier.wait(timeout=5)
        for i in range(12):
            executor._append_file(path, f"{prefix}-{i}\n")

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(append, outer, "cloud/backend/api.py", "a")
        b = pool.submit(append, inner, "api.py", "b")
        for future in (a, b):
            future.result(timeout=20)
    lines = (inner.workspace / "api.py").read_text().splitlines()
    assert len(lines) == 25
    assert set(lines[1:]) == {f"{prefix}-{i}" for prefix in "ab" for i in range(12)}


@pytest.mark.parametrize("change", ["edit", "add", "remove"])
def test_stale_folder_approval_does_not_even_remove_the_first_file(pair, monkeypatch, change):
    _, inner = pair
    folder = inner.workspace / "pkg"
    folder.mkdir()
    (folder / "first").write_text("first")
    (folder / "last").write_text("last")

    def modify(*args):
        if change == "edit":
            (folder / "last").write_text("revised")
        elif change == "add":
            (folder / "third").write_text("added")
        else:
            (folder / "last").unlink()

    monkeypatch.setattr(inner, "_confirm_delete", modify)
    with pytest.raises(ExecutorError, match="Read it again"):
        inner._delete_file("pkg")
    assert (folder / "first").read_text() == "first"


@requires_posix
def test_link_retarget_after_read(pair):
    _, inner = pair
    alias = inner.workspace / "alias"
    alias.symlink_to("api.py")
    inner._read_file("alias")
    (inner.workspace / "other").write_text("other")
    alias.unlink()
    alias.symlink_to("other")
    with pytest.raises(ExecutorError, match="Read it again"):
        inner._write_file("alias", "mine")
    assert (inner.workspace / "other").read_text() == "other"


def test_resumed_task_keeps_versions_outside_the_model_prompt(agent_factory, monkeypatch):
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    writer = agent_factory(persist_logs=True)
    file = writer.executor.workspace / "note"
    file.write_text("before")
    writer.executor.file_versions = writer._state.file_versions
    writer.executor._read_file("note")
    writer._save_checkpoint("inspect", 1)
    file.write_text("edited while paused")
    resumed = agent_factory(persist_logs=True)
    resumed._load_checkpoint()
    refusals = []

    def answer(messages):
        assert "file_versions" not in str(messages)
        with pytest.raises(ExecutorError, match="Read it again") as error:
            resumed.executor._write_file("note", "stale")
        refusals.append(error)
        return "Done"

    resumed._call_action_model = answer
    resumed._run_loop("inspect", start_step=1)
    assert len(refusals) == 1
    assert file.read_text() == "edited while paused"


def test_blind_write_over_live_neighbor_requires_read(agent_factory, monkeypatch):
    from kernel.agent import neighbors
    from kernel.agent.agent_runtime import _execute_action

    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    first = agent_factory()
    second = agent_factory()
    target = first.executor.workspace / "shared"
    first._run_id = "first"
    second._run_id = "second"
    first.executor.file_versions = first._state.file_versions
    second.executor.file_versions = second._state.file_versions
    with neighbors.registered(first), neighbors.registered(second):
        first.executor._write_file("shared", "peer")
        first._mark_file_write_applied("shared")
        command = make_command("write_file", {"path": "shared", "content": "new"})
        assert not _execute_action(second, "edit", 1, command).proceed
        assert "Another active Kvist session" in second._state.step_logs[-1]["feedback"]["error"]
        assert target.read_text() == "peer"
        second.executor._read_file("shared")
        assert _execute_action(second, "edit", 2, command).proceed
        assert target.read_text() == "new"


def test_own_writes_advance_the_observed_version(pair):
    _, inner = pair
    inner._read_file("api.py")
    inner._write_file("api.py", "one")
    inner._append_file("api.py", " two")
    inner._replace_in_file("api.py", "one", "ONE")
    assert (inner.workspace / "api.py").read_text() == "ONE two"
    inner._delete_file("api.py")
    inner._write_file("api.py", "back")


def test_conflicting_creations_do_not_replace_each_other(pair, monkeypatch):
    outer, inner = pair
    barrier = threading.Barrier(2)
    for executor in pair:
        monkeypatch.setattr(executor, "_confirm_new_file_after_decline", lambda *args: barrier.wait(timeout=5))
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(outer._write_file, "cloud/backend/new", "a")
        b = pool.submit(inner._write_file, "new", "b")
        errors = [future.exception(timeout=10) for future in (a, b)]
    assert errors.count(None) == 1
    assert isinstance(errors[0] or errors[1], ExecutorError)
    assert (inner.workspace / "new").read_text() == ("a" if errors[0] is None else "b")
