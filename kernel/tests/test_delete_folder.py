# -*- coding: utf-8 -*-
"""delete_file on a folder: text files through the journal, the rest only on the person's words and yes."""
from __future__ import annotations

import os

import pytest

from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.session import change_journal
from kernel.session.change_journal import revert_workspace

requires_posix = pytest.mark.skipif(os.name != "posix", reason="symlinks and dir fds")


class PersonGate:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[str] = []

    def confirm(self, title, body, question, timeout=None):
        self.asked.append(body)
        return self.answer

    def confirm_command(self, command, reason, timeout=None):
        raise AssertionError("no command expected")


def _executor(tmp_path, gate, request: str = "clean up the build output") -> SafeExecutor:
    executor = SafeExecutor(tmp_path, approvals=gate)
    executor.write_approval_enabled = False
    executor.person_request = request
    return executor


def _build_tree(root):
    (root / "build" / "lib" / "pkg").mkdir(parents=True)
    (root / "build" / "lib" / "pkg" / "__init__.py").write_text("VERSION = 1\n")
    (root / "build" / "notes.txt").write_text("a\nb\n")
    (root / "keep.py").write_text("print('kept')\n")


# Without directory handles is how it runs on Windows.
@pytest.mark.parametrize("dir_fds", [True, False])
def test_a_text_only_folder_goes_and_revert_brings_it_back(tmp_path, monkeypatch, dir_fds):
    if not dir_fds:
        monkeypatch.setattr(change_journal, "_HAS_DIR_FD", False)
    _build_tree(tmp_path)
    executor = _executor(tmp_path, PersonGate(False))

    result = executor._delete_file("build")

    assert result.ok and result.data["folder"] and result.data["files"] == 2
    assert result.data["not_restorable"] == []
    assert not (tmp_path / "build").exists() and (tmp_path / "keep.py").exists()
    restored = {item.path.replace("\\", "/") for item in revert_workspace(tmp_path) if item.action == "restored"}
    assert restored == {"build/lib/pkg/__init__.py", "build/notes.txt"}
    assert (tmp_path / "build" / "lib" / "pkg" / "__init__.py").read_text() == "VERSION = 1\n"


def test_a_binary_file_inside_needs_the_request_and_the_persons_yes(tmp_path):
    _build_tree(tmp_path)
    (tmp_path / "build" / "app.whl").write_bytes(b"PK\x03\x04\xff\xfe")
    gate = PersonGate(True)

    result = _executor(tmp_path, gate, "please remove the build folder")._delete_file("build")

    assert result.ok and result.data["not_restorable"] == [os.path.join("build", "app.whl")]
    assert not (tmp_path / "build").exists()
    assert gate.asked and os.path.join("build", "app.whl") in gate.asked[0]


def test_without_a_request_nothing_inside_is_deleted(tmp_path):
    _build_tree(tmp_path)
    (tmp_path / "build" / "app.whl").write_bytes(b"PK\x03\x04\xff\xfe")
    gate = PersonGate(True)

    with pytest.raises(ExecutorError, match="Nothing was deleted"):
        _executor(tmp_path, gate, "fix the failing test")._delete_file("build")

    assert gate.asked == []
    assert (tmp_path / "build" / "notes.txt").exists() and (tmp_path / "build" / "app.whl").exists()


def test_a_persons_no_keeps_the_whole_folder(tmp_path):
    _build_tree(tmp_path)
    (tmp_path / "build" / "app.whl").write_bytes(b"PK\x03\x04\xff\xfe")

    with pytest.raises(ExecutorError, match="needs the person's own yes"):
        _executor(tmp_path, PersonGate(False), "delete build")._delete_file("build")

    assert (tmp_path / "build" / "notes.txt").exists()


@pytest.mark.parametrize("path", [".", ".git", ".git/hooks", ".kvist"])
def test_never_the_workspace_git_or_kvist(tmp_path, path):
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / ".kvist").mkdir()
    with pytest.raises(ExecutorError):
        _executor(tmp_path, PersonGate(True), "delete everything")._delete_file(path)
    assert (tmp_path / ".git" / "hooks").exists() and (tmp_path / ".kvist").exists()


def test_a_folder_holding_a_repository_is_refused(tmp_path):
    (tmp_path / "vendor" / "lib" / ".git").mkdir(parents=True)
    (tmp_path / "vendor" / "lib" / "a.py").write_text("x = 1\n")
    with pytest.raises(ExecutorError, match="repository"):
        _executor(tmp_path, PersonGate(True), "delete vendor")._delete_file("vendor")
    assert (tmp_path / "vendor" / "lib" / "a.py").exists()


def test_an_env_file_inside_stops_the_deletion_before_anything_goes(tmp_path):
    _build_tree(tmp_path)
    (tmp_path / "build" / ".env").write_text("TOKEN=1\n")
    with pytest.raises(ExecutorError, match="env"):
        _executor(tmp_path, PersonGate(True), "delete build")._delete_file("build")
    assert (tmp_path / "build" / "notes.txt").exists()


@requires_posix
def test_a_link_inside_is_removed_never_what_it_points_at(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep me\n")
    _build_tree(tmp_path)
    (tmp_path / "build" / "to_outside").symlink_to(outside)
    (tmp_path / "build" / "file_link").symlink_to(outside / "precious.txt")

    result = _executor(tmp_path, PersonGate(True), "delete build")._delete_file("build")

    assert result.ok and sorted(result.data["not_restorable"]) == ["build/file_link", "build/to_outside"]
    assert not (tmp_path / "build").exists()
    assert (outside / "precious.txt").read_text() == "keep me\n"


def test_revert_does_not_remake_a_folder_for_a_file_that_stays_deleted(tmp_path):
    (tmp_path / "gen").mkdir()
    executor = _executor(tmp_path, PersonGate(False))
    executor._write_file("gen/new.txt", "made by the agent\n")
    executor._delete_file("gen")

    revert_workspace(tmp_path)

    assert not (tmp_path / "gen").exists()
