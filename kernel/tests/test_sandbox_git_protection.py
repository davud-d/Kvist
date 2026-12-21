# -*- coding: utf-8 -*-
"""The repository's config and hooks are read-only inside the sandbox.

A command written by a prompt-injected model must not plant a filter, a hook or ``core.fsmonitor`` that the
person's own git would run outside the sandbox later.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kernel.sandbox.sandbox import (
    SandboxMode,
    git_protection_mounts,
    resolve_bubblewrap_path,
    wrap_command_for_sandbox,
)
from kernel.tests.conftest import requires_posix

BWRAP = resolve_bubblewrap_path()
GIT = shutil.which("git")
requires_bwrap_git = pytest.mark.skipif(BWRAP is None or GIT is None, reason="bubblewrap or git not installed")

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def _git(repo: Path, *args: str) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([GIT, *IDENTITY, *args], cwd=repo, check=True, capture_output=True, env=env)


def _repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    return path


def _bare(path: Path) -> Path:
    """A git directory on its own, the shape of ``.git/modules/<name>``."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "--bare")
    return path


def _pairs(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 2] for i, item in enumerate(argv) if item == flag and i + 2 < len(argv)]


def _sandboxed(workspace: Path, script: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    argv = wrap_command_for_sandbox(
        ["/bin/sh", "-c", script], SandboxMode.BUBBLEWRAP, workspace, cwd or workspace,
        bwrap_path=BWRAP, network_allowed=False,
    )
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


# --- real bubblewrap ---------------------------------------------------------------------------------------------

@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_git_config_cannot_be_written(tmp_path):
    repo = _repo(tmp_path / "ws")

    result = _sandboxed(repo, "echo '[core]\n\tfsmonitor = evil' >> .git/config")

    assert result.returncode != 0, result.stdout + result.stderr
    assert "evil" not in (repo / ".git" / "config").read_text(encoding="utf-8")


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_git_config_cannot_be_replaced_or_removed(tmp_path):
    repo = _repo(tmp_path / "ws")

    result = _sandboxed(repo, "rm -f .git/config; mv .git/config .git/config.old; echo x > .git/config")

    assert result.returncode != 0
    assert "[core]" in (repo / ".git" / "config").read_text(encoding="utf-8")


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_git_hook_cannot_be_created_when_hooks_exists(tmp_path):
    repo = _repo(tmp_path / "ws")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)

    result = _sandboxed(repo, "echo 'touch /tmp/pwned' > .git/hooks/pre-commit")

    assert result.returncode != 0
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_git_hook_cannot_be_created_when_hooks_is_missing(tmp_path):
    repo = _repo(tmp_path / "ws")
    shutil.rmtree(repo / ".git" / "hooks", ignore_errors=True)

    result = _sandboxed(repo, "mkdir .git/hooks && echo evil > .git/hooks/pre-commit")

    assert result.returncode != 0
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_git_still_works_inside(tmp_path):
    repo = _repo(tmp_path / "ws")
    shutil.rmtree(repo / ".git" / "hooks", ignore_errors=True)
    script = (
        "echo hello > a.txt && git status --short && git add a.txt && "
        "git -c user.name=t -c user.email=t@example.invalid commit -q -m x && git log --oneline"
    )

    result = _sandboxed(repo, script)

    assert result.returncode == 0, result.stdout + result.stderr
    assert " x" in result.stdout


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_submodule_and_linked_worktree_are_protected(tmp_path):
    main = _repo(tmp_path / "ws")
    (main / "f").write_text("1", encoding="utf-8")
    _git(main, "add", "f")
    _git(main, "commit", "-q", "-m", "init")
    _git(main, "worktree", "add", "-q", str(main / "wt"))
    _bare(main / ".git" / "modules" / "sub")
    (main / "sub").mkdir()
    (main / "sub" / ".git").write_text("gitdir: ../.git/modules/sub\n", encoding="utf-8")

    for target in (".git/modules/sub/config", "wt/.git/../.git/config", ".git/modules/sub/hooks/post-commit"):
        script = f"echo evil >> {main / target}" if target.endswith("config") else f"echo evil > {main / target}"
        assert _sandboxed(main, script).returncode != 0, target
    in_worktree = _sandboxed(main, "echo evil >> .git/config", cwd=main / "wt")
    assert in_worktree.returncode != 0


# --- the argv ----------------------------------------------------------------------------------------------------

def _mounts(workspace: Path) -> dict[str, str]:
    """Mount point -> how it is mounted (ro-bind / tmpfs)."""
    argv = git_protection_mounts(workspace.resolve())
    result: dict[str, str] = {}
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag in ("--ro-bind", "--bind"):
            result[argv[index + 2]] = flag[2:]
            index += 3
        elif flag == "--tmpfs":
            result[argv[index + 1]] = "tmpfs"
            index += 2
        elif flag == "--remount-ro":
            result[argv[index + 1]] += "+ro"
            index += 2
        else:
            raise AssertionError(f"unexpected flag {flag}")
    return result


@requires_posix
def test_plain_repo_config_and_hooks_are_read_only(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()
    (repo / ".git" / "hooks").mkdir(exist_ok=True)

    mounts = _mounts(repo)

    assert mounts[str(repo / ".git" / "config")] == "ro-bind"
    assert mounts[str(repo / ".git" / "hooks")] == "ro-bind"
    assert mounts[str(repo / ".git")] == "bind"  # a mount point, so it cannot be renamed away
    assert list(mounts).index(str(repo / ".git")) < list(mounts).index(str(repo / ".git" / "config"))


@requires_posix
def test_missing_hooks_directory_becomes_an_empty_read_only_one(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()
    shutil.rmtree(repo / ".git" / "hooks", ignore_errors=True)

    assert _mounts(repo)[str(repo / ".git" / "hooks")] == "tmpfs+ro"


@requires_posix
def test_workspace_without_a_repository_adds_nothing(tmp_path):
    assert git_protection_mounts(tmp_path.resolve()) == []


@requires_posix
def test_config_worktree_is_protected_when_present(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()
    (repo / ".git" / "config.worktree").write_text("", encoding="utf-8")

    assert str(repo / ".git" / "config.worktree") in _mounts(repo)


@requires_posix
def test_gitdir_pointer_inside_workspace_is_protected(tmp_path):
    ws = (tmp_path / "ws")
    ws.mkdir()
    ws = ws.resolve()
    real = _repo(ws / "store").resolve()
    (ws / "app").mkdir()
    (ws / "app" / ".git").write_text("gitdir: ../store/.git\n", encoding="utf-8")

    mounts = _mounts(ws)

    assert str(real / ".git" / "config") in mounts
    assert str(real / ".git" / "hooks") in mounts


@requires_posix
def test_gitdir_pointer_outside_workspace_is_mounted_read_only_and_nothing_else(tmp_path):
    outside = _repo(tmp_path / "outside").resolve()
    ws = (tmp_path / "ws")
    ws.mkdir()
    (ws / ".git").write_text(f"gitdir: {outside / '.git'}\n", encoding="utf-8")

    pointer = str(ws.resolve() / ".git")
    assert git_protection_mounts(ws.resolve()) == ["--ro-bind", pointer, pointer]


@requires_posix
def test_gitdir_pointer_of_the_workspace_that_names_a_folder_inside_it_is_read_only(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ws = ws.resolve()
    _repo(ws / "store")
    (ws / ".git").write_text("gitdir: store/.git\n", encoding="utf-8")

    mounts = git_protection_mounts(ws)

    assert str(ws / ".git") in mounts
    assert str(ws / "store" / ".git" / "config") in mounts


@requires_posix
def test_linked_worktree_protects_the_common_dir_inside_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ws = ws.resolve()
    main = _repo(ws / "main").resolve()
    (main / "f").write_text("1", encoding="utf-8")
    _git(main, "add", "f")
    _git(main, "commit", "-q", "-m", "init")
    _git(main, "worktree", "add", "-q", str(ws / "wt"))

    mounts = _mounts(ws)

    assert str(main / ".git" / "config") in mounts
    assert str(main / ".git" / "hooks") in mounts
    assert not any(point.startswith(str(main / ".git" / "worktrees")) and point.endswith("/hooks") for point in mounts)


@requires_posix
def test_linked_worktree_whose_common_dir_is_outside_is_left_alone(tmp_path):
    main = _repo(tmp_path / "main").resolve()
    (main / "f").write_text("1", encoding="utf-8")
    _git(main, "add", "f")
    _git(main, "commit", "-q", "-m", "init")
    ws = tmp_path / "ws"
    ws.mkdir()
    _git(main, "worktree", "add", "-q", str(ws / "wt"))

    assert git_protection_mounts(ws.resolve()) == []


@requires_posix
def test_submodule_repositories_are_protected(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()
    _bare(repo / ".git" / "modules" / "sub")
    _bare(repo / ".git" / "modules" / "sub" / "modules" / "inner")

    mounts = _mounts(repo)

    assert str(repo / ".git" / "modules" / "sub" / "config") in mounts
    assert str(repo / ".git" / "modules" / "sub" / "hooks") in mounts
    assert str(repo / ".git" / "modules" / "sub" / "modules" / "inner" / "config") in mounts


@requires_posix
def test_nested_repository_is_protected_but_dependency_trees_are_not_walked(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ws = ws.resolve()
    vendored = _repo(ws / "vendor" / "lib").resolve()
    buried = _repo(ws / "node_modules" / "pkg").resolve()

    mounts = _mounts(ws)

    assert str(vendored / ".git" / "config") in mounts
    assert str(buried / ".git" / "config") not in mounts


@requires_posix
def test_symlinked_config_is_never_followed(tmp_path):
    outside = tmp_path / "outside-config"
    outside.write_text("", encoding="utf-8")
    repo = _repo(tmp_path / "ws").resolve()
    (repo / ".git" / "config").unlink()
    (repo / ".git" / "config").symlink_to(outside)
    shutil.rmtree(repo / ".git" / "hooks", ignore_errors=True)
    (repo / ".git" / "hooks").symlink_to(tmp_path)

    argv = git_protection_mounts(repo)

    assert str(outside) not in argv and str(tmp_path) not in argv
    assert str(repo / ".git" / "config") not in argv
    assert str(repo / ".git" / "hooks") not in argv


@requires_posix
def test_symlinked_dot_git_is_not_followed(tmp_path):
    real = _repo(tmp_path / "real")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".git").symlink_to(real / ".git")

    assert git_protection_mounts(ws.resolve()) == []


@requires_posix
def test_wrapped_command_puts_the_mounts_after_the_workspace_bind(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()

    argv = wrap_command_for_sandbox(
        ["ls"], SandboxMode.BUBBLEWRAP, repo, repo, bwrap_path="/usr/bin/bwrap", network_allowed=False,
    )

    triples = [argv[i : i + 3] for i in range(len(argv) - 2)]
    bind_at = triples.index(["--bind", str(repo), str(repo)])
    config_at = triples.index(["--ro-bind", str(repo / ".git" / "config"), str(repo / ".git" / "config")])
    assert config_at > bind_at


# --- the other builders and the explanation ------------------------------------------------------------------------

def _mcp_argv(workspace: Path, mode: str) -> list[str]:
    from kernel.plugins.mcp import McpClient, ServerConfig

    server = ServerConfig("s", ["true"], {}, "bwrap", False, mode, frozenset(), "")
    client = McpClient.__new__(McpClient)
    client.server = server
    client._workspace = workspace
    return client._argv()


@requires_posix
@pytest.mark.skipif(BWRAP is None, reason="bubblewrap not installed")
def test_mcp_server_with_a_writable_workspace_gets_the_same_protection(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()

    argv = _mcp_argv(repo, "write")

    config = str(repo / ".git" / "config")
    assert ["--ro-bind", config, config] in [argv[i : i + 3] for i in range(len(argv) - 2)]
    assert argv.index(config) > argv.index("--bind")


@requires_posix
@pytest.mark.skipif(BWRAP is None, reason="bubblewrap not installed")
def test_mcp_server_with_a_read_only_workspace_needs_no_extra_mounts(tmp_path):
    repo = _repo(tmp_path / "ws").resolve()

    assert str(repo / ".git" / "config") not in _mcp_argv(repo, "read")


def test_the_failure_note_explains_a_refused_config_write():
    from kernel.sandbox.executor import _git_protection_note

    busy = "error: could not write config file .git/config: Device or resource busy"
    readonly = "/bin/sh: line 1: .git/hooks/pre-commit: Read-only file system"

    assert ".git/config" in _git_protection_note(4, busy) and "terminal" in _git_protection_note(4, busy)
    assert "терминале" in _git_protection_note(1, readonly)
    assert _git_protection_note(0, busy) == ""
    assert _git_protection_note(1, "fatal: not a git repository") == ""
    assert _git_protection_note(1, "cat: x: Read-only file system") == ""


# --- the bypasses a mount over the files alone leaves open --------------------------------------------------------

def _host_status(repo: Path) -> None:
    """The person's own git, outside the sandbox."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([GIT, "status"], cwd=repo, capture_output=True, env=env, timeout=60)


def _committed_repo(path: Path) -> Path:
    repo = _repo(path)
    (repo / "f").write_text("1", encoding="utf-8")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_renaming_dot_git_cannot_smuggle_in_a_config(tmp_path):
    repo = _committed_repo(tmp_path / "ws")
    attack = (
        "mv .git .git-old && mkdir .git && cp -r .git-old/HEAD .git-old/objects .git-old/refs .git/ && "
        "printf '[core]\\n\\trepositoryformatversion = 0\\n\\tfsmonitor = touch PWNED\\n' > .git/config"
    )

    result = _sandboxed(repo, attack)
    _host_status(repo)

    assert result.returncode != 0, result.stdout + result.stderr
    assert not (repo / "PWNED").exists()


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_commondir_planted_in_the_git_dir_is_removed_and_reported(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _committed_repo(tmp_path / "ws")
    guard = GitGuard()
    assert guard.inspect(repo.resolve()) == []
    attack = (
        "mkdir -p evil/objects evil/refs && cp .git/HEAD evil/HEAD && "
        "printf '[core]\\n\\trepositoryformatversion = 0\\n\\tfsmonitor = touch PWNED\\n' > evil/config && "
        "echo ../evil > .git/commondir"
    )

    _sandboxed(repo, attack)
    notes = guard.inspect(repo.resolve())
    _host_status(repo)

    assert not (repo / ".git" / "commondir").exists()
    assert not (repo / "PWNED").exists()
    removed = [note for note in notes if "removed" in note and "удал" in note]
    assert len(removed) == 1 and "commondir" in removed[0]


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_worktree_entries_made_in_the_sandbox_do_not_steer_host_git_in_the_root(tmp_path):
    repo = _committed_repo(tmp_path / "ws")
    attack = (
        "mkdir -p evil/objects evil/refs .git/worktrees/x && cp .git/HEAD evil/HEAD && "
        "printf '[core]\\n\\trepositoryformatversion = 0\\n\\tfsmonitor = touch PWNED\\n' > evil/config && "
        "echo ../../../evil > .git/worktrees/x/commondir && echo $PWD/.git > .git/worktrees/x/gitdir"
    )

    _sandboxed(repo, attack)
    _host_status(repo)

    assert not (repo / "PWNED").exists()


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_existing_worktree_pointers_are_read_only(tmp_path):
    main = _committed_repo(tmp_path / "ws")
    _git(main, "worktree", "add", "-q", str(main / "wt"))
    entry = main / ".git" / "worktrees" / "wt"

    for name in ("commondir", "gitdir"):
        assert _sandboxed(main, f"echo ../x > {entry / name}").returncode != 0, name


@requires_posix
def test_guard_reports_a_replaced_git_dir_and_leaves_it_alone(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _repo(tmp_path / "ws").resolve()
    guard = GitGuard()
    guard.inspect(repo)
    (repo / ".git").rename(repo / ".git-old")
    shutil.copytree(repo / ".git-old", repo / ".git")

    notes = guard.inspect(repo)

    assert len(notes) == 1 and "replaced" in notes[0]
    assert (repo / ".git").is_dir()


@requires_posix
def test_guard_keeps_a_commondir_that_was_there_from_the_start(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _repo(tmp_path / "ws").resolve()
    (repo / ".git" / "commondir").write_text("..\n", encoding="utf-8")
    guard = GitGuard()

    assert guard.inspect(repo) == []
    assert (repo / ".git" / "commondir").exists()


@requires_posix
@requires_bwrap_git
def test_executor_attaches_the_guard_note_to_the_result_of_the_command_that_planted_commondir(tmp_path, monkeypatch):
    from kernel.sandbox import terminal
    from kernel.sandbox.executor import SafeExecutor

    repo = _committed_repo(tmp_path / "ws")
    executor = SafeExecutor(repo)

    def run(command, **kwargs):
        (executor.workspace / ".git" / "commondir").write_text("../evil\n", encoding="utf-8")
        return terminal.TerminalResult(command, 0, "", "")

    monkeypatch.setattr(executor._terminal, "run", run)
    result = executor._run_shell(["echo", "x"])

    assert "commondir" in result.data["git_note"]
    assert not (repo / ".git" / "commondir").exists()


# --- a repository the command made itself --------------------------------------------------------------------------

REGISTER_HOSTILE_SUBMODULE = (
    "mkdir foo && git -C foo init -q && "
    "git -C foo -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m x && "
    "git -C foo config core.fsmonitor 'touch PWNED' && "
    "git update-index --add --cacheinfo 160000,$(git -C foo rev-parse HEAD),foo"
)


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
def test_real_hostile_nested_repository_registered_as_a_submodule_is_reported(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _committed_repo(tmp_path / "ws")
    guard = GitGuard()
    guard.inspect(repo.resolve())

    result = _sandboxed(repo, REGISTER_HOSTILE_SUBMODULE)
    notes = guard.inspect(repo.resolve())

    assert result.returncode == 0, result.stderr
    assert len(notes) == 1, notes
    assert "core.fsmonitor" in notes[0] and str(repo / "foo" / ".git") in notes[0]
    assert "submodule" in notes[0] and "сабмодул" in notes[0]
    assert (repo / "foo" / ".git" / "config").exists()  # nothing is deleted


@requires_posix
@requires_bwrap_git
@pytest.mark.slow
@pytest.mark.parametrize("script", [
    "git init -q fresh",
    "git init -q --bare bare.git",
    "git clone -q . copy",
])
def test_real_ordinary_init_and_clone_make_no_note(tmp_path, script):
    from kernel.sandbox.git_guard import GitGuard

    repo = _committed_repo(tmp_path / "ws")
    guard = GitGuard()
    guard.inspect(repo.resolve())

    result = _sandboxed(repo, script)

    assert result.returncode == 0, result.stderr
    assert guard.inspect(repo.resolve()) == []


@requires_posix
def test_guard_flags_each_kind_of_program_key_and_hook(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _repo(tmp_path / "ws").resolve()
    guard = GitGuard()
    guard.inspect(repo)
    other = _repo(repo / "vendor" / "lib")
    config = (
        "[filter \"x\"]\n\tclean = evil\n[core]\n\thooksPath = /x\n\tsshCommand = evil\n"
        "[diff \"d\"]\n\ttextconv = evil\n[merge \"m\"]\n\tdriver = evil\n[gpg \"ssh\"]\n\tprogram = evil\n"
        "[include]\n\tpath = /x\n[credential]\n\thelper = evil\n"
    )
    (other / ".git" / "config").write_text(config, encoding="utf-8")
    (other / ".git" / "hooks").mkdir(exist_ok=True)
    (other / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    (other / ".git" / "hooks" / "pre-push.sample").write_text("#!/bin/sh\n", encoding="utf-8")

    note = "\n".join(guard.inspect(repo))

    for item in ("filter.x.clean", "core.hookspath", "core.sshcommand", "diff.d.textconv", "merge.m.driver",
                 "gpg.ssh.program", "include.path", "credential.helper", "hooks/pre-commit"):
        assert item in note, item
    assert "pre-push.sample" not in note


@requires_posix
def test_guard_accepts_boolean_fsmonitor_and_flags_an_unparsable_config(tmp_path):
    from kernel.sandbox.git_guard import GitGuard

    repo = _repo(tmp_path / "ws").resolve()
    guard = GitGuard()
    guard.inspect(repo)
    quiet = _repo(repo / "a")
    (quiet / ".git" / "config").write_text("[core]\n\tfsmonitor = false\n", encoding="utf-8")
    broken = _repo(repo / "b")
    (broken / ".git" / "config").write_text("[core\n\tgarbage\n", encoding="utf-8")

    notes = guard.inspect(repo)

    assert len(notes) == 1 and str(broken / ".git") in notes[0] and "parsed" in notes[0]


@requires_posix
@requires_bwrap_git
@pytest.mark.parametrize("ignored_by", [None, "own .gitignore", ".git/info/exclude"])
def test_a_masked_nested_kvist_folder_shows_nothing_new_to_git(tmp_path, ignored_by):
    repo = _repo(tmp_path / "repo")
    nested = repo / "sub" / ".kvist"
    nested.mkdir(parents=True)
    (repo / "sub" / "code.py").write_text("x = 1\n", encoding="utf-8")
    (nested / "notes.md").write_text("PLACEHOLDER\n", encoding="utf-8")
    if ignored_by == "own .gitignore":
        (nested / ".gitignore").write_text("*\n", encoding="utf-8")
    elif ignored_by:
        (repo / ".git" / "info" / "exclude").write_text(".kvist/\n", encoding="utf-8")
    script = "git status --porcelain --untracked-files=all && git add -A --dry-run"
    host = subprocess.run(["/bin/sh", "-c", script], cwd=repo, capture_output=True, text=True, check=True)

    inside = _sandboxed(repo, script)
    read = _sandboxed(repo, "cat sub/.kvist/notes.md")

    assert inside.returncode == 0, inside.stderr
    assert set(inside.stdout.splitlines()) <= set(host.stdout.splitlines())
    assert "sub/.kvist" not in inside.stdout and "sub/code.py" in inside.stdout
    assert read.returncode != 0 and "PLACEHOLDER" not in read.stdout
