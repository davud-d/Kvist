# -*- coding: utf-8 -*-
"""KVIST-IGNORE.md: the person's list of files Kvist cannot read, change, delete, list or run commands on."""
from __future__ import annotations

import os
import subprocess
import unicodedata
from pathlib import Path

import pytest

from kernel.protocol.mentions import folder_choices
from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored, load_ignore_list
from kernel.sandbox.scratchpad import Scratchpad
from kernel.sandbox.secret_paths import UnsafeSecretPathError, enumerate_secret_targets, secret_mask_digest
from kernel.sandbox.terminal_types import HardDenyError
from kernel.session.change_journal import build_diff_report
from kernel.tests.conftest import AllowAllApprovals, requires_posix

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
    (root / "private" / "open.txt").write_text("fine\n", encoding="utf-8", newline="")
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


@pytest.mark.parametrize("command", [
    ["push", "origin", "main:vault"], ["push", "origin", ":vault"], ["push", "origin", "+main:private/notes.txt"],
    ["fetch", "origin", "main:vault"], ["pull", "origin", "main:vault"],
])
def test_a_branch_named_like_a_closed_path_is_not_that_path(workspace, command):
    SafeExecutor(workspace)._terminal._validate_common_tokens(command, "git", work_dir=workspace)


@pytest.mark.parametrize("command", [
    ["show", "HEAD:vault/deep.txt"], ["show", ":vault/deep.txt"], ["diff", "HEAD:main.py", "HEAD:vault/deep.txt"],
    # A tag can point at a file: the source of a refspec is a revision as anywhere else.
    ["push", ".", "HEAD:vault/deep.txt:refs/tags/x"], ["fetch", ".", "HEAD:vault/deep.txt:refs/tags/x"],
    ["push", "origin", "main:main", "vault/deep.txt"], ["log", "-L", "1,5:vault/deep.txt"],
])
def test_a_closed_file_named_by_its_revision_stays_closed(workspace, command):
    with pytest.raises(HardDenyError, match="closed to Kvist"):
        SafeExecutor(workspace)._terminal._validate_common_tokens(command, "git", work_dir=workspace)


def test_a_long_list_is_not_folded_again_for_every_name(workspace, monkeypatch):
    (workspace / "KVIST-IGNORE.md").write_text("".join(f"closed/{i}.txt\n" for i in range(1000)), encoding="utf-8")
    assert is_ignored(workspace, "closed/7.txt")
    folded = []
    monkeypatch.setattr("kernel.sandbox.ignore_file.fold_path", lambda path: folded.append(path) or path.casefold())

    assert is_ignored(workspace, "closed/8.txt") and not is_ignored(workspace, "main.py")

    assert folded == ["closed/8.txt", "main.py"]


def test_a_listed_path_in_a_dependency_folder_is_masked_once(workspace):
    (workspace / "node_modules" / "own" / "deep").mkdir(parents=True)
    (workspace / "node_modules" / "own" / "deep" / "a.txt").write_text("x\n", encoding="utf-8")
    (workspace / "node_modules" / "b.txt").write_text("x\n", encoding="utf-8")
    (workspace / "KVIST-IGNORE.md").write_text(
        "node_modules/own\nnode_modules/own/deep\nnode_modules/own/deep/a.txt\nnode_modules/b.txt\n", encoding="utf-8")

    files, dirs = enumerate_secret_targets(workspace)

    assert dirs == [workspace / "node_modules" / "own"]
    assert files == [workspace / "KVIST-IGNORE.md", workspace / "node_modules" / "b.txt"]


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


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True,
    )


@pytest.fixture
def repository(workspace):
    """A repository whose history holds the closed files, secrets, a deleted one and a non-ASCII name."""
    (workspace / "certs").mkdir()
    for name in (".env", "certs/server.key", "private/ключ.pem", "certs/gone.key"):
        (workspace / name).write_text(f"PLACEHOLDER-{Path(name).name}\n", encoding="utf-8")
    _git(workspace, "init", "-q")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-qm", "first commit")
    _git(workspace, "rm", "-q", "certs/gone.key")
    (workspace / "main.py").write_text("print('changed')\n", encoding="utf-8")
    (workspace / "private" / "notes.txt").write_text("PLACEHOLDER-new notes\n", encoding="utf-8")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-qm", "second commit")
    (workspace / "main.py").write_text("print('again')\n", encoding="utf-8")
    (workspace / "private" / "notes.txt").write_text("PLACEHOLDER-staged\n", encoding="utf-8")
    _git(workspace, "add", "private/notes.txt")
    # As the sandbox mask does: Git sees other content where the secret is.
    (workspace / "certs" / "server.key").write_text("PLACEHOLDER-mask\n", encoding="utf-8")
    (workspace / "private" / "notes.txt").write_text("PLACEHOLDER-unstaged\n", encoding="utf-8")
    return workspace


_HIDDEN_TEXTS = ("PLACEHOLDER", "secret notes", "roadmap", "deep\n")


@requires_posix
@pytest.mark.parametrize("args", [{}, {"path": "."}, {"staged": True}, {"ref": "HEAD~1"}])
def test_git_diff_hides_the_text_of_closed_and_secret_files(repository, args):
    result = SafeExecutor(repository)._git_diff(**args)

    assert result.ok, result.data
    out = result.data["stdout"]
    assert "diff --git" in out and "hidden by Kvist" in out
    assert not [text for text in _HIDDEN_TEXTS if text in out], out


@requires_posix
@pytest.mark.parametrize("command", [
    ["git", "log", "-p"],
    ["git", "log", "-p", "--oneline", "--no-prefix"],
    ["git", "log", "-p", "--graph", "--color=always"],
    ["git", "log", "-p", "--word-diff"],
    ["git", "show", "HEAD~1"],
    ["git", "show", "HEAD", "--src-prefix=before/", "--dst-prefix=after/"],
])
def test_git_history_in_the_shell_hides_those_files_too(repository, command):
    data = SafeExecutor(repository, approvals=AllowAllApprovals())._run_shell(command).data

    out = data["stdout"]
    assert "hidden by Kvist" in out, data
    assert not [text for text in _HIDDEN_TEXTS if text in out], out
    if command[:3] == ["git", "log", "-p"]:
        assert "first commit" in out and "second commit" in out and "print(" in out


@requires_posix
def test_a_background_git_command_hides_them_as_well(repository):
    executor = SafeExecutor(repository, approvals=AllowAllApprovals())

    started = executor._run_shell(["git", "log", "-p"], background=True)
    job = executor.jobs.get(started.data["job_id"])
    assert job.done.wait(30)
    out, _ = executor.jobs.read(job)

    assert "hidden by Kvist" in out and "first commit" in out
    assert not [text for text in _HIDDEN_TEXTS if text in out], out


def test_a_combined_diff_and_a_rename_from_a_closed_file_are_hidden(workspace):
    from kernel.sandbox.git_output import patch_hiding

    def redact(text: str) -> str:
        patches = patch_hiding(["git", "show"], workspace, workspace, ([], [])).patch_filter()
        return (patches.feed(text.encode()) + patches.flush()).decode()

    text = (
        "commit 1234567\n\n    merge\n\n"
        "diff --cc private/notes.txt\nindex 1..2\n--- a/private/notes.txt\n+++ b/private/notes.txt\n"
        "@@@ -1 -1 +1 @@@\n- one\n -two\n++PLACEHOLDER\n\n"
        "diff --git a/plans/q3.md b/public.md\nsimilarity index 90%\nrename from plans/q3.md\n"
        "rename to public.md\n@@ -1 +1 @@\n-PLACEHOLDER\n+PLACEHOLDER\n"
        "diff --git a/main.py b/main.py\n@@ -1 +1 @@\n-old\n+new\n"
    )

    out = redact(text)

    assert "PLACEHOLDER" not in out
    assert "diff --cc private/notes.txt\n" in out and "    merge\n" in out
    assert out.endswith("diff --git a/main.py b/main.py\n@@ -1 +1 @@\n-old\n+new\n")
    assert patch_hiding(["cat", "a.patch"], workspace, workspace, ([], [])) is None


def test_the_journal_diff_leaves_out_closed_files(workspace):
    executor = SafeExecutor(workspace, approvals=AllowAllApprovals())
    (workspace / "KVIST-IGNORE.md").write_text("", encoding="utf-8")
    executor._write_file("plans/q3.md", "PLACEHOLDER\n")
    executor._write_file("main.py", "visible\n")
    (workspace / "KVIST-IGNORE.md").write_text("plans\n", encoding="utf-8")

    report = build_diff_report(workspace)

    assert "+visible" in report and "PLACEHOLDER" not in report


@requires_posix
def test_a_read_root_does_not_open_kvists_own_folders(tmp_path, monkeypatch):
    workspace, shared = tmp_path / "proj", tmp_path / "shared"
    workspace.mkdir()
    for name in ("cfg/config.json", "other/.Kvist/sessions/a.json", "plain.txt"):
        (shared / name).parent.mkdir(parents=True, exist_ok=True)
        (shared / name).write_text('{"needle": "PLACEHOLDER"}\n', encoding="utf-8")
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(shared / "cfg"))
    executor = SafeExecutor(workspace, approvals=AllowAllApprovals(), read_roots=(shared,))

    for path in ("cfg/config.json", "other/.Kvist/sessions/a.json"):
        with pytest.raises(ExecutorError, match="protected"):
            executor._read_file(str(shared / path))
    for path in ("cfg", "other/.Kvist"):
        with pytest.raises(ExecutorError, match="protected"):
            executor._list_dir(str(shared / path))
    found = str(executor._search_code("needle", path=str(shared)).data)
    assert "plain.txt" in found and "cfg" not in found and ".Kvist" not in found
    listed = str(executor._list_tree(str(shared)).data) + str(executor._find_files("*.json", path=str(shared)).data)
    assert "config.json" not in listed and "a.json" not in listed
    assert executor._read_file(str(shared / "plain.txt")).ok


def test_the_scratchpad_stays_readable_below_a_kvist_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    scratchpad = Scratchpad()
    scratchpad.path = tmp_path / ".kvist" / "scratch"
    scratchpad.path.parent.mkdir()
    workspace = tmp_path / "proj"
    workspace.mkdir()
    executor = SafeExecutor(workspace, approvals=AllowAllApprovals(), scratchpad=scratchpad)

    assert executor._write_file(str(scratchpad.path / "a.py"), "x = 1\n").ok
    assert executor._read_file(str(scratchpad.path / "a.py")).ok


@requires_posix
def test_a_nested_projects_kvist_folder_is_closed_and_masked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    workspace = tmp_path.resolve()
    for name in (".kvist/top.md", "sub/.kvist/x.md", "deep/er/.KVIST/y.md"):
        (workspace / name).parent.mkdir(parents=True)
        (workspace / name).write_text("PLACEHOLDER\n", encoding="utf-8")
    executor = SafeExecutor(workspace, approvals=AllowAllApprovals())

    for path in ("sub/.kvist/x.md", "deep/er/.KVIST/y.md"):
        for action in (lambda: executor._read_file(path), lambda: executor._write_file(path, "x")):
            with pytest.raises(ExecutorError, match="internal agent directory"):
                action()
        with pytest.raises(ExecutorError, match="internal agent directory"):
            executor._list_dir(path.rsplit("/", 1)[0])
    assert executor._list_dir("sub").data["items"] == []
    assert "KVIST" not in executor._list_tree("deep").data["tree"]

    _files, dirs = enumerate_secret_targets(workspace)

    assert {workspace / "sub" / ".kvist", workspace / "deep" / "er" / ".KVIST"} <= set(dirs)
    assert workspace / ".kvist" not in dirs  # the sandbox covers the top one itself


@requires_posix
@pytest.mark.parametrize("original", [".env", "prod.env", "vault/deep.txt", "private/notes.txt"])
def test_a_second_name_of_a_closed_file_is_closed(workspace, original):
    (workspace / ".env").write_text("PLACEHOLDER\n", encoding="utf-8")
    (workspace / "prod.env").write_text("PLACEHOLDER\n", encoding="utf-8")
    load_ignore_list(workspace)
    if original == "private/notes.txt":
        # Saved again after the list was read: another inode than the list remembers.
        (workspace / original).unlink()
        (workspace / original).write_text("PLACEHOLDER\n", encoding="utf-8")
    os.link(workspace / original, workspace / "innocent.txt")
    executor = SafeExecutor(workspace, approvals=AllowAllApprovals())

    with pytest.raises(ExecutorError, match="closed|hard link"):
        executor._read_file("innocent.txt")
    assert "innocent" not in str(executor._search_code("PLACEHOLDER|deep|secret").data["results"])


@requires_posix
def test_hard_linked_open_files_stay_readable(workspace):
    (workspace / "node_modules").mkdir()
    (workspace / "bundle.pem").write_text("public certificate\n", encoding="utf-8")
    os.link(workspace / "main.py", workspace / "node_modules" / "main.py")

    assert SafeExecutor(workspace)._read_file("main.py").ok


@requires_posix
def test_a_dangling_list_link_closes_everything(workspace):
    (workspace / "KVIST-IGNORE.md").unlink()
    (workspace / "KVIST-IGNORE.md").symlink_to(workspace / "missing.md")

    with pytest.raises(IgnoreFileError):
        load_ignore_list(workspace)
    with pytest.raises(ExecutorError, match="stays closed"):
        SafeExecutor(workspace)._read_file("main.py")
    with pytest.raises(UnsafeSecretPathError):
        enumerate_secret_targets(workspace)


@pytest.mark.parametrize(("listed_form", "stored_form"), [("NFC", "NFD"), ("NFD", "NFC")])
def test_a_name_is_closed_in_either_unicode_form(tmp_path, monkeypatch, listed_form, stored_form):
    workspace = tmp_path.resolve()
    name = "Отчёт-май/зарплата.txt"
    folder = unicodedata.normalize(listed_form, "Отчёт-май")
    (workspace / "KVIST-IGNORE.md").write_text(f"{folder}\n", encoding="utf-8")
    stored = workspace / unicodedata.normalize(stored_form, name)
    stored.parent.mkdir()
    stored.write_text("PLACEHOLDER\n", encoding="utf-8")

    assert is_ignored(workspace, stored)
    _files, dirs = enumerate_secret_targets(workspace)
    assert stored.parent in dirs
