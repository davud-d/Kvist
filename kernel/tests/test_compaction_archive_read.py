# -*- coding: utf-8 -*-
"""The agent may read what a compaction archived, and nothing else inside .kvist/."""
from __future__ import annotations

import os

import pytest

from kernel.sandbox.executor import UNTRUSTED_CONTENT_NOTICE, ExecutorError, SafeExecutor
from kernel.tests.conftest import adopt_kvist, requires_posix

ARCHIVE = ".kvist/compact/s1/c1/3.txt"


@pytest.fixture
def workspace(tmp_path, tmp_path_factory, monkeypatch):
    # The tests' home is the workspace, which would make ~/.kvist the config folder; keep it elsewhere.
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
    folder = tmp_path / ".kvist" / "compact" / "s1" / "c1"
    folder.mkdir(parents=True)
    (folder / "3.txt").write_text("#3 output · pytest\n\nline one\nline two\nline three\n", encoding="utf-8", newline="\n")
    (folder / "index.txt").write_text("#3 output · pytest · trimmed · n\n", encoding="utf-8", newline="\n")
    (tmp_path / ".kvist" / "sessions").mkdir()
    (tmp_path / ".kvist" / "sessions" / "s.json").write_text("{}", encoding="utf-8")
    adopt_kvist(tmp_path)
    return tmp_path


@pytest.fixture
def executor(workspace):
    return SafeExecutor(workspace)


def test_an_archive_can_be_read_whole_and_by_lines_and_stays_untrusted(executor):
    whole = executor._read_file(ARCHIVE)
    assert whole.data["content"].endswith("line three\n") and whole.data["untrusted"] is True
    assert whole.data["notice"] == UNTRUSTED_CONTENT_NOTICE
    ranged = executor._read_file(ARCHIVE, 3, 4)
    assert ranged.data["content"] == "line one\nline two\n" and ranged.data["untrusted"] is True
    assert executor._read_file(".kvist/compact/s1/c1/index.txt").data["content"].startswith("#3 output")


def test_windows_separators_and_a_dot_prefix_are_the_same_file(executor):
    assert "line one" in executor._read_file(".kvist\\compact\\s1\\c1\\3.txt").data["content"]
    assert "line one" in executor._read_file("./.kvist/compact/s1/c1/3.txt").data["content"]


def test_an_absolute_path_inside_the_workspace_works(executor, workspace):
    assert "line one" in executor._read_file(str(workspace / ARCHIVE)).data["content"]


def test_a_missing_archive_file_is_not_found_not_forbidden(executor):
    with pytest.raises(ExecutorError, match="File not found"):
        executor._read_file(".kvist/compact/s1/c1/99.txt")


@pytest.mark.parametrize(
    "path",
    [
        ".kvist/sessions/s.json",
        ".kvist/compact",
        ".kvist/compact/s1",
        ".kvist/compact/s1/c1/../../../sessions/s.json",
        ".kvist/compact/../sessions/s.json",
        ".kvist/compact/s1/c1/../3.txt",
        ".KVIST/compact/s1/c1/3.txt",
        ".kvist/COMPACT/s1/c1/3.txt",
        ".kvist/compactx/s1/c1/3.txt",
        ".kvist",
    ],
)
def test_everything_else_in_kvist_stays_closed(executor, path):
    with pytest.raises(ExecutorError):
        executor._read_file(path)


@requires_posix
def test_a_symlink_anywhere_below_the_workspace_is_refused(executor, workspace):
    folder = workspace / ".kvist" / "compact" / "s1" / "c1"
    (folder / "link.txt").symlink_to(folder / "3.txt")
    (workspace / ".kvist" / "compact" / "alias").symlink_to(workspace / ".kvist" / "compact" / "s1", target_is_directory=True)
    (workspace / "elsewhere.txt").write_text("secret-ish\n", encoding="utf-8")
    (folder / "out.txt").symlink_to(workspace / "elsewhere.txt")
    for path in (
        ".kvist/compact/s1/c1/link.txt",
        ".kvist/compact/alias/c1/3.txt",
        ".kvist/compact/alias/c1/../c1/3.txt",
        ".kvist/compact/s1/c1/out.txt",
    ):
        with pytest.raises(ExecutorError):
            executor._read_file(path)


@requires_posix
def test_a_symlink_to_the_sessions_is_refused(executor, workspace):
    (workspace / ".kvist" / "compact" / "s1" / "peek").symlink_to(workspace / ".kvist" / "sessions", target_is_directory=True)
    with pytest.raises(ExecutorError):
        executor._read_file(".kvist/compact/s1/peek/s.json")


@requires_posix
def test_a_hardlinked_archive_file_is_refused(executor, workspace, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "same.txt"
    outside.write_text("shared\n", encoding="utf-8")
    try:
        os.link(outside, workspace / ".kvist" / "compact" / "s1" / "c1" / "hard.txt")
    except OSError:
        pytest.skip("hard links are not available here")
    with pytest.raises(ExecutorError, match="hard links"):
        executor._read_file(".kvist/compact/s1/c1/hard.txt")


def test_the_kvist_config_directory_rule_still_wins(workspace, monkeypatch):
    # a workspace that is the home folder has ~/.kvist as its config folder: archives there stay closed
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(workspace / ".kvist" / "compact" / "s1"))
    with pytest.raises(ExecutorError):
        SafeExecutor(workspace)._read_file(ARCHIVE)


@pytest.mark.parametrize(
    "call",
    [
        lambda e: e._read_multiple_files([ARCHIVE]),
        lambda e: e._list_dir(".kvist/compact"),
        lambda e: e._list_dir(".kvist/compact/s1/c1"),
        lambda e: e._search_code("line", ".kvist/compact"),
        lambda e: e._write_file(".kvist/compact/s1/c1/3.txt", "x"),
        lambda e: e._write_file(".kvist/compact/s1/c1/new.txt", "x"),
        lambda e: e._append_file(ARCHIVE, "x"),
        lambda e: e._replace_in_file(ARCHIVE, "line one", "x"),
        lambda e: e._delete_file(ARCHIVE),
    ],
)
def test_no_other_action_opens_the_archives(workspace, monkeypatch, call):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    executor = SafeExecutor(workspace)
    try:
        result = call(executor)
    except ExecutorError:
        result = None
    if result is not None:
        # a search or a listing may succeed only by not seeing the folder at all
        assert "line one" not in str(result.data) and "3.txt" not in str(result.data)
    assert (workspace / ARCHIVE).read_text(encoding="utf-8").endswith("line three\n")


def test_the_shared_helpers_stay_closed_for_everyone_else(executor, workspace):
    target = workspace / ARCHIVE
    with pytest.raises(ExecutorError):
        executor._canonical_workspace_read_target(target)
    with pytest.raises(ExecutorError):
        executor._safe_read_text(target)
    with pytest.raises(ExecutorError):
        executor._safe_read_line_range(target, ARCHIVE, 1, 2)
