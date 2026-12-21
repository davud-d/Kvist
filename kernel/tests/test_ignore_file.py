# -*- coding: utf-8 -*-
"""KVIST-IGNORE.md: the person's list of files Kvist cannot read, change, delete, list or run commands on."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from kernel.protocol.mentions import folder_choices
from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored, load_ignore_list
from kernel.sandbox.secret_paths import UnsafeSecretPathError, enumerate_secret_targets, secret_mask_digest
from kernel.tests.conftest import requires_posix

LIST = """# Closed to Kvist

Notes for me, not for the agent.

- `private/notes.txt`
* ./plans/q3.md
<!-- a comment -->
vault
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    root = tmp_path.resolve()
    (root / "KVIST-IGNORE.md").write_text(LIST, encoding="utf-8")
    (root / "private").mkdir()
    (root / "private" / "notes.txt").write_text("secret notes\n", encoding="utf-8")
    (root / "private" / "open.txt").write_text("fine\n", encoding="utf-8")
    (root / "plans").mkdir()
    (root / "plans" / "q3.md").write_text("roadmap\n", encoding="utf-8")
    (root / "vault").mkdir()
    (root / "vault" / "deep.txt").write_text("deep\n", encoding="utf-8")
    (root / "main.py").write_text("print('hi')\n", encoding="utf-8")
    return root


def test_the_list_reads_markdown_lines_as_paths(workspace):
    listed = load_ignore_list(workspace).paths

    # A prose line is read as a path too; it names nothing that exists, so it closes nothing.
    assert listed == (
        "KVIST-IGNORE.md", "Notes for me, not for the agent.", "private/notes.txt", "plans/q3.md", "vault",
    )


def test_a_path_outside_the_workspace_or_absolute_closes_nothing(tmp_path):
    (tmp_path / "KVIST-IGNORE.md").write_text("../outside.txt\n/etc/passwd\nC:/Windows\n..\n", encoding="utf-8")

    assert load_ignore_list(tmp_path.resolve()).paths == ("KVIST-IGNORE.md",)


@pytest.mark.parametrize(
    "path",
    [
        "private/notes.txt",
        "./private/notes.txt",
        "private/../private/notes.txt",
        "PRIVATE/Notes.TXT",
        "plans/q3.md",
        "vault",
        "vault/deep.txt",
        "KVIST-IGNORE.md",
        "kvist-ignore.md",
    ],
)
def test_closed_paths_are_recognised_under_any_spelling(workspace, path):
    assert is_ignored(workspace, path)
    assert is_ignored(workspace, workspace / path)


@pytest.mark.parametrize("path", ["main.py", "private/open.txt", "private", "plans", "vaults/x.txt"])
def test_other_paths_stay_open(workspace, path):
    assert not is_ignored(workspace, path)


def test_the_list_file_is_closed_even_when_it_does_not_exist(tmp_path):
    assert is_ignored(tmp_path.resolve(), "KVIST-IGNORE.md")


def test_an_edit_of_the_list_applies_without_a_restart(workspace):
    assert not is_ignored(workspace, "main.py")

    (workspace / "KVIST-IGNORE.md").write_text("main.py\nand more text so the size differs\n", encoding="utf-8")

    assert is_ignored(workspace, "main.py")
    assert not is_ignored(workspace, "vault")


@requires_posix
def test_a_hardlink_of_a_listed_file_is_closed_under_its_other_name(workspace):
    alias = workspace / "innocent.txt"
    os.link(workspace / "private" / "notes.txt", alias)

    assert is_ignored(workspace, alias)


@requires_posix
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_list_fails_closed(workspace):
    listing = workspace / "KVIST-IGNORE.md"
    listing.chmod(0)
    try:
        with pytest.raises(IgnoreFileError):
            is_ignored(workspace, "main.py")
        executor = SafeExecutor(workspace)
        with pytest.raises(ExecutorError, match="KVIST-IGNORE.md"):
            executor._read_file("main.py")
    finally:
        listing.chmod(0o644)


@pytest.mark.parametrize("path", ["private/notes.txt", "plans/q3.md", "vault/deep.txt", "KVIST-IGNORE.md"])
def test_file_tools_refuse_to_read_a_closed_path(workspace, path):
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="closed this path"):
        executor._read_file(path)
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._read_file(path, 1, 1)


def test_file_tools_refuse_to_change_a_closed_path(workspace):
    executor = SafeExecutor(workspace)

    for path in ("private/notes.txt", "vault/new.txt"):
        with pytest.raises(ExecutorError, match="closed this path"):
            executor._write_file(path, "x")
        with pytest.raises(ExecutorError, match="closed this path"):
            executor._append_file(path, "x")
    with pytest.raises(ExecutorError, match="never overwritten"):
        executor._write_file("KVIST-IGNORE.md", "x")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._replace_in_file("KVIST-IGNORE.md", "vault", "")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._delete_file("KVIST-IGNORE.md")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._read_file("KVIST-IGNORE.md")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._replace_in_file("private/notes.txt", "secret", "public")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._delete_file("private/notes.txt")
    assert (workspace / "private" / "notes.txt").read_text(encoding="utf-8") == "secret notes\n"
    assert (workspace / "KVIST-IGNORE.md").read_text(encoding="utf-8") == LIST
    assert not (workspace / "vault" / "new.txt").exists()


def test_the_list_is_created_when_there_is_none_and_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    executor = SafeExecutor(tmp_path)

    executor._write_file("KVIST-IGNORE.md", "main.py\n")

    assert (tmp_path / "KVIST-IGNORE.md").read_text(encoding="utf-8") == "main.py\n"
    assert is_ignored(tmp_path.resolve(), "main.py")
    with pytest.raises(ExecutorError, match="never overwritten"):
        executor._write_file("KVIST-IGNORE.md", "")


def test_appending_closes_one_more_path_and_opens_nothing(workspace):
    executor = SafeExecutor(workspace)

    executor._append_file("KVIST-IGNORE.md", "main.py\n")

    assert (workspace / "KVIST-IGNORE.md").read_text(encoding="utf-8") == LIST + "main.py\n"
    assert is_ignored(workspace, "main.py") and is_ignored(workspace, "vault")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._read_file("main.py")


def test_an_append_does_not_show_the_model_the_list(workspace):
    executor = SafeExecutor(workspace)

    result = executor._append_file("KVIST-IGNORE.md", "main.py\n")

    assert result.patch is None
    assert "private/notes.txt" not in str(result.data)


def test_an_append_never_glues_onto_the_last_line(workspace):
    (workspace / "KVIST-IGNORE.md").write_text("private/notes.txt", encoding="utf-8")
    executor = SafeExecutor(workspace)

    executor._append_file("KVIST-IGNORE.md", "main.py\n")

    assert is_ignored(workspace, "private/notes.txt") and is_ignored(workspace, "main.py")


def test_appending_creates_a_missing_list(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    executor = SafeExecutor(tmp_path)

    executor._append_file("KVIST-IGNORE.md", "main.py\n")

    assert is_ignored(tmp_path.resolve(), "main.py")


@requires_posix
def test_a_symlinked_or_case_varied_list_is_not_appended_to(workspace, tmp_path_factory):
    other = workspace / "other.txt"
    other.write_text("plain\n", encoding="utf-8")
    (workspace / "KVIST-IGNORE.md").unlink()
    (workspace / "KVIST-IGNORE.md").symlink_to(other)
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="closed this path"):
        executor._append_file("KVIST-IGNORE.md", "x\n")
    with pytest.raises(ExecutorError, match="closed this path"):
        executor._append_file("kvist-ignore.md", "x\n")
    assert other.read_text(encoding="utf-8") == "plain\n"


def test_deleting_a_folder_that_holds_a_closed_file_is_refused(workspace):
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="closed this path"):
        executor._delete_file("private")
    assert (workspace / "private" / "notes.txt").exists()
    assert (workspace / "private" / "open.txt").exists()


@requires_posix
def test_a_symlink_to_a_closed_file_is_refused(workspace):
    (workspace / "link.txt").symlink_to(workspace / "private" / "notes.txt")
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="closed this path"):
        executor._read_file("link.txt")


def test_an_open_neighbour_is_still_read_and_written(workspace):
    executor = SafeExecutor(workspace)

    assert executor._read_file("private/open.txt").data["content"] == "fine\n"
    executor._write_file("private/other.txt", "ok")
    assert (workspace / "private" / "other.txt").read_text(encoding="utf-8") == "ok"


def test_listings_and_searches_leave_closed_paths_out(workspace):
    executor = SafeExecutor(workspace)

    top = {item["name"] for item in executor._list_dir("").data["items"]}
    inside = {item["name"] for item in executor._list_dir("private").data["items"]}
    found = executor._find_files("*.txt").data["matches"]
    hits = executor._search_code("secret").data
    tree = "\n".join(executor._list_tree("").data["tree"]) if "tree" in executor._list_tree("").data else ""

    assert {"main.py", "private", "plans"} <= top
    assert not {"KVIST-IGNORE.md", "vault"} & top
    assert inside == {"open.txt"}
    assert found == ["private/open.txt"]
    assert not hits["results"] and hits["skipped_unreadable_files"] == 0
    assert "notes.txt" not in tree and "vault" not in tree


def test_a_closed_folder_cannot_be_listed(workspace):
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="closed this path"):
        executor._list_dir("vault")


def test_the_mention_menu_does_not_offer_closed_names(workspace):
    names = " ".join(str(item) for item in folder_choices(workspace, ""))

    assert "main.py" in names
    assert "vault" not in names and "KVIST-IGNORE" not in names


def test_a_command_naming_a_closed_path_is_hard_denied(workspace):
    executor = SafeExecutor(workspace)

    for command in (
        ["cat", "private/notes.txt"], ["cat", "./vault/deep.txt"], ["cat", "KVIST-IGNORE.md"],
        ["grep", "-r", "roadmap", "plans/q3.md"], ["cat", "--input=private/notes.txt"],
    ):
        with pytest.raises(ExecutorError, match="closed to Kvist"):
            executor._run_shell(command)


def test_the_mask_covers_the_listed_files_folders_and_the_list(workspace):
    files, dirs = enumerate_secret_targets(workspace)

    assert workspace / "private" / "notes.txt" in files
    assert workspace / "plans" / "q3.md" in files
    assert workspace / "KVIST-IGNORE.md" in files
    assert workspace / "vault" in dirs
    assert workspace / "private" / "open.txt" not in files


@requires_posix
def test_the_mask_follows_a_hardlink_of_a_listed_file(workspace):
    os.link(workspace / "private" / "notes.txt", workspace / "innocent.txt")

    files, _ = enumerate_secret_targets(workspace)

    assert workspace / "innocent.txt" in files


def test_the_mask_reaches_a_listed_file_inside_a_dependency_folder(workspace):
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "pinned.txt").write_text("x", encoding="utf-8")
    (workspace / "KVIST-IGNORE.md").write_text("node_modules/pinned.txt\n", encoding="utf-8")

    files, _ = enumerate_secret_targets(workspace)

    assert workspace / "node_modules" / "pinned.txt" in files


def test_the_mask_digest_changes_with_the_list(workspace):
    before = secret_mask_digest(workspace)

    (workspace / "KVIST-IGNORE.md").write_text(LIST + "main.py\n", encoding="utf-8")

    assert secret_mask_digest(workspace) != before


@requires_posix
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any file")
def test_the_mask_fails_closed_on_an_unreadable_list(workspace):
    listing = workspace / "KVIST-IGNORE.md"
    listing.chmod(0)
    try:
        with pytest.raises(UnsafeSecretPathError):
            enumerate_secret_targets(workspace)
    finally:
        listing.chmod(0o644)


def test_a_workspace_without_the_list_is_untouched(tmp_path):
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")

    assert enumerate_secret_targets(tmp_path.resolve()) == ([], [])
    assert not is_ignored(tmp_path.resolve(), "a.txt")
