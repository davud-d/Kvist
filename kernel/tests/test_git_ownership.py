# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import json
import subprocess

import pytest

from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.tests.conftest import AllowAllApprovals, adopt_kvist, make_command


def git(root, *args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=root, check=True,
                          capture_output=True, stdin=subprocess.DEVNULL).stdout


class Gate(AllowAllApprovals):
    def __init__(self):
        self.warnings = []
        self.once = False
        self.on_command = None

    def confirm_command(self, command, reason, timeout=None, folder=""):
        if self.on_command:
            self.on_command()
        return True

    def confirm_by_person(self, title, body, question):
        self.warnings.append(body)
        return self.once


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "user.email", "test@example.org")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / ".gitignore").write_bytes(b".kvist/\n")
    for path in ("mine", "theirs"):
        (tmp_path / path).write_bytes(b"initial\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    adopt_kvist(tmp_path)
    return tmp_path


def agent(repo, name="alpha", run="a"):
    executor = SafeExecutor(repo, approvals=Gate())
    executor.set_active_session(name)
    executor.begin_action_transaction(run, "write")
    return executor


def shell(executor, *args, **kwargs):
    command = ["git", *args]
    return executor.execute(make_command("run_shell", {"command": command, **kwargs}))


def test_solo_add_and_commit(repo):
    owner = agent(repo)
    owner._write_file("mine", "own\n")
    owner._write_file("new file", "new\n")
    assert shell(owner, "add", ".").ok
    result = shell(owner, "commit", "-m", "my message")
    assert result.ok, result.data
    assert git(repo, "show", "HEAD:mine") == b"own\n"
    assert git(repo, "show", "HEAD:new file") == b"new\n"
    assert not owner.approvals.warnings


@pytest.mark.parametrize("args", [
    ["add", "."], ["add", "-A"], ["add", "-u"], ["commit", "-am", "title"],
    ["commit", "--all", "--message=title"], ["commit", "-nam", "title"],
    ["add", ".", "&&", "git", "commit", "-m", "message"],
])
def test_broad_selection_stops_without_mutation(repo, args):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    mine = agent(repo)
    mine._write_file("mine", "alpha\n")
    with pytest.raises(ExecutorError, match="theirs"):
        shell(mine, *args)
    assert not mine.approvals.warnings
    assert not git(repo, "diff", "--cached", "--name-only")
    assert git(repo, "show", "HEAD:theirs") == b"initial\n"


def test_staged_other_survives_scoped_commit(repo):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    git(repo, "add", "theirs")
    mine = agent(repo)
    mine._write_file("mine", "alpha\n")
    assert shell(mine, "add", "--", "mine").ok
    with pytest.raises(ExecutorError, match="theirs"):
        shell(mine, "commit", "-n", "-m", "message")
    result = shell(mine, "commit", "--only", "-m", "message", "--", "mine")
    assert result.ok, result.data
    assert git(repo, "diff", "--cached", "--name-only") == b"theirs\n"
    assert git(repo, "show", "HEAD:mine") == b"alpha\n"


def test_named_file_requires_person_even_when_allowed(repo, monkeypatch):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    mine = agent(repo)
    monkeypatch.setattr(mine._terminal, "_policy_decision", lambda cmd: "allow")
    assert not mine.runs_alongside_others(make_command("run_shell", {"command": ["git", "add", "theirs"]}))
    assert shell(mine, "add", "--", "theirs").data["denied"]
    assert "beta" in mine.approvals.warnings[0]
    assert not git(repo, "diff", "--cached", "--name-only")
    mine.approvals.once = True
    assert shell(mine, "add", "--", "theirs").ok
    assert git(repo, "diff", "--cached", "--name-only") == b"theirs\n"
    assert len(mine.approvals.warnings) == 2


def test_commit_in_the_next_message_needs_no_question(repo):
    agent(repo, run="old")._write_file("mine", "old\n")
    mine = agent(repo)
    mine._write_file("theirs", "new\n")
    assert shell(mine, "add", "-A").ok
    assert shell(mine, "commit", "-m", "both messages").ok
    assert git(repo, "show", "HEAD:mine") == b"old\n"
    assert not mine.approvals.warnings


def test_helper_edits_belong_to_the_session_that_started_it(repo):
    sessions = repo / ".kvist" / "sessions"
    sessions.mkdir(mode=0o700, exist_ok=True)
    for name, parent in (("helper-1", "alpha"), ("helper-2", "beta")):
        path = sessions / f"{name}.json"
        path.write_text(json.dumps({"service": {"kind": "helper", "parent_session": parent}}))
        path.chmod(0o600)
    agent(repo, "helper-1", "h")._write_file("mine", "helped\n")
    mine = agent(repo)
    assert shell(mine, "add", ".").ok
    agent(repo, "helper-2", "h")._write_file("theirs", "helped\n")
    with pytest.raises(ExecutorError, match="theirs"):
        shell(mine, "add", ".")


def test_unrecorded_edits_pass_once_named(repo):
    mine = agent(repo)
    (repo / "mine").write_bytes(b"by hand\n")
    (repo / "generated").mkdir()
    (repo / "generated/one").write_bytes(b"x")
    with pytest.raises(ExecutorError, match="Not verified"):
        shell(mine, "add", "-A")
    assert shell(mine, "add", "--", "mine", "generated").ok
    # The index holds only what was named, so the commit does not ask about it again.
    assert shell(mine, "commit", "-m", "named").ok
    assert git(repo, "show", "HEAD:generated/one") == b"x"
    assert not mine.approvals.warnings


def test_index_prepared_by_hand_is_committed_as_it_is_after_one_question(repo):
    mine = agent(repo)
    (repo / "mine").write_bytes(b"staged part\n")
    git(repo, "add", "mine")
    (repo / "mine").write_bytes(b"staged part\nnot staged\n")
    assert shell(mine, "commit", "-m", "x").data["denied"]
    mine.approvals.once = True
    assert shell(mine, "commit", "-m", "x").ok
    assert git(repo, "show", "HEAD:mine") == b"staged part\n"


def test_confirmed_file_is_not_asked_about_again_until_it_is_committed(repo):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    mine = agent(repo)
    mine.approvals.once = True
    assert shell(mine, "add", "theirs").ok
    assert shell(mine, "commit", "-m", "theirs").ok
    assert len(mine.approvals.warnings) == 1
    agent(repo, "beta", "b")._write_file("theirs", "again\n")
    git(repo, "add", "theirs")
    with pytest.raises(ExecutorError, match="theirs"):
        shell(mine, "commit", "-m", "again")


@pytest.mark.parametrize("command", [
    ["git", "stash"], ["git", "stash", "push", "-u"], ["git", "reset", "--hard"], ["git", "checkout", "--", "."],
    ["git", "checkout", "-f", "HEAD"], ["git", "restore", "."], ["git", "restore", "theirs"], ["git", "switch", "-c", "x"],
])
def test_discarding_another_sessions_work_needs_the_person(repo, command, monkeypatch):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    mine = agent(repo)
    monkeypatch.setattr(mine._terminal, "_policy_decision", lambda cmd: "allow")
    assert shell(mine, *command[1:]).data["denied"]
    assert "beta" in mine.approvals.warnings[0]
    assert (repo / "theirs").read_bytes() == b"beta\n"


def test_discarding_own_or_unrelated_files_is_not_asked_about(repo):
    agent(repo, "beta", "b")._write_file("theirs", "beta\n")
    mine = agent(repo)
    mine._write_file("mine", "alpha\n")
    assert shell(mine, "restore", "mine").ok
    assert shell(mine, "stash", "list").ok
    assert not mine.approvals.warnings
    assert (repo / "mine").read_bytes() == b"initial\n"


def test_everyday_commit_forms(repo):
    mine = agent(repo)
    mine._write_file("mine", "one\n")
    assert shell(mine, "status", "&&", "git", "add", "mine", "&&", "git", "commit", "-m", "one", "&&", "git", "log", "-1").ok
    mine._write_file("mine", "two\n")
    assert shell(mine, "add", "mine").ok
    assert shell(mine, "commit", "--amend", "--no-edit").ok
    assert git(repo, "show", "HEAD:mine") == b"two\n"
    assert shell(mine, "commit", "--amend", "--only", "-m", "new title").ok
    assert shell(mine, "mv", "mine", "moved").ok
    assert shell(mine, "rm", "theirs").ok
    assert shell(mine, "commit", "-m", "moved").ok
    (repo / "run.log").write_bytes(b"log")
    (repo / ".gitignore").write_bytes(b".kvist/\n*.log\n")
    assert shell(mine, "add", "-f", "run.log", ".gitignore").ok
    assert shell(mine, "commit", "-m", "log").ok
    assert git(repo, "show", "HEAD:run.log") == b"log"
    assert not mine.approvals.warnings


def test_merge_commit_takes_what_the_merge_brought(repo):
    branch = git(repo, "branch", "--show-current").strip().decode()
    git(repo, "checkout", "-qb", "side")
    (repo / "theirs").write_bytes(b"side\n")
    git(repo, "commit", "-qam", "side")
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "--no-ff", "--no-commit", "side")
    mine = agent(repo)
    assert shell(mine, "commit", "-m", "merge").ok
    assert len(git(repo, "log", "-1", "--format=%P").split()) == 2
    assert not mine.approvals.warnings


def test_slow_hook_does_not_hold_other_sessions_writes(repo):
    hook = repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    mine = agent(repo)
    mine._write_file("mine", "alpha\n")
    assert mine._review_git_write(["git", "add", "mine"], repo).holds_lock
    assert not mine._review_git_write(["git", "commit", "-am", "x"], repo).holds_lock


def test_folder_without_repository_is_left_to_git(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    adopt_kvist(tmp_path)
    assert agent(tmp_path)._review_git_write(["git", "add", "."], tmp_path) is None


def test_plain_commit_only_uses_index(repo):
    mine = agent(repo)
    mine._write_file("mine", "first\n")
    git(repo, "add", "mine")
    agent(repo, "beta", "b")._write_file("mine", "second\n")
    result = shell(mine, "commit", "-m", "first")
    assert result.ok, result.data
    assert git(repo, "show", "HEAD:mine") == b"first\n"
    assert (repo / "mine").read_bytes() == b"second\n"


def test_approval_does_not_lock_and_file_is_checked_again(repo):
    mine = agent(repo)
    mine._write_file("mine", "first\n")
    other = agent(repo, "beta", "b")
    mine.approvals.on_command = lambda: other._write_file("mine", "second\n")
    with pytest.raises(ExecutorError, match="changed|earlier|mine"):
        shell(mine, "add", "--", "mine")
    assert not git(repo, "diff", "--cached", "--name-only")


def test_index_rechecked_after_approval(repo):
    mine = agent(repo)
    mine._write_file("mine", "first\n")
    git(repo, "add", "mine")
    (repo / "theirs").write_bytes(b"external\n")
    mine.approvals.on_command = lambda: git(repo, "add", "--", "theirs")
    with pytest.raises(ExecutorError, match="theirs|changed"):
        shell(mine, "commit", "-m", "title")
    assert git(repo, "show", "HEAD:mine") == b"initial\n"
    assert git(repo, "diff", "--cached", "--name-only") == b"mine\ntheirs\n"


def test_initial_commit_and_combined_commands(repo, tmp_path):
    new = tmp_path / "initial"
    new.mkdir()
    git(new, "init", "-q")
    git(new, "config", "user.name", "test")
    git(new, "config", "user.email", "test@example.org")
    git(new, "config", "commit.gpgsign", "false")
    adopt_kvist(new)
    mine = agent(new)
    mine._write_file("first", "new")
    result = shell(mine, "add", "--", "first", "&&", "git", "commit", "-m", "first")
    assert result.ok, result.data
    assert git(new, "show", "HEAD:first") == b"new"


def test_staged_gitlink_is_not_hidden_by_sandbox_status(repo):
    oid = git(repo, "rev-parse", "HEAD").strip().decode()
    git(repo, "update-index", "--add", "--cacheinfo", "160000", oid, "sub")
    mine = agent(repo)
    assert shell(mine, "commit", "-m", "title").data["denied"]
    assert "sub" in mine.approvals.warnings[0]
    assert git(repo, "rev-parse", "HEAD").strip().decode() == oid


def test_index_query_allows_no_extra_options(repo):
    from kernel.sandbox.command_policy import GIT_INDEX_QUERY
    from kernel.sandbox.terminal_types import HardDenyError

    terminal = agent(repo)._terminal
    terminal._validate(["git", *GIT_INDEX_QUERY])
    with pytest.raises(HardDenyError):
        terminal._validate(["git", *GIT_INDEX_QUERY, "extra"])
    with pytest.raises(HardDenyError):
        terminal._validate(["git", "diff-index", "HEAD"])


def test_subdirectory_pathspec_and_repository_wide_commit(repo):
    mine = agent(repo)
    child = repo / "child"
    child.mkdir()
    mine._write_file("child/example", "alpha")
    agent(repo, "beta", "b")._write_file("theirs", "other")
    git(repo, "add", "theirs")
    assert shell(mine, "add", ".", cwd="child").ok
    with pytest.raises(ExecutorError, match="theirs"):
        shell(mine, "commit", "-m", "message", cwd="child")
    assert shell(mine, "commit", "--only", "-m", "message", "--", "example", cwd="child").ok
    assert git(repo, "diff", "--cached", "--name-only") == b"theirs\n"


@pytest.mark.parametrize("args", [
    ["add", "--pathspec-from-file=mine"], ["add", "-f", "--", "."], ["add", "--patch"],
    ["commit", "--include", "-m", "title", "mine"],
    ["stash", "&&", "git", "add", "mine"], ["add", "mine", ";", "git", "commit", "-m", "x"],
])
def test_unknown_or_dynamic_scope_has_no_implicit_approval(repo, args):
    mine = agent(repo)
    mine._write_file("mine", "own")
    with pytest.raises(ExecutorError):
        shell(mine, *args)
    assert not git(repo, "diff", "--cached", "--name-only")


def test_clipped_status_cannot_authorize_git(repo, monkeypatch):
    from kernel.sandbox.terminal_types import TerminalResult

    mine = agent(repo)
    mine._write_file("mine", "own")
    monkeypatch.setattr(mine, "_git_reader", type("Clipped", (), {
        "run": lambda self, command, **kw: TerminalResult(command, 0, "# branch.oid abc\0[TRUNCATED]", ""),
        "one_secret_walk": lambda self: contextlib.nullcontext(),
    })())
    with pytest.raises(ExecutorError, match="Cannot verify"):
        shell(mine, "add", "--", "mine")
    assert not git(repo, "diff", "--cached", "--name-only")


def test_dry_run_and_background(repo):
    mine = agent(repo)
    (repo / "theirs").write_bytes(b"user\n")
    assert shell(mine, "add", "-n", ".").ok
    assert shell(mine, "clean", "-n").ok
    assert shell(mine, "commit", "--dry-run", "-am", "title").ok
    with pytest.raises(ExecutorError, match="foreground"):
        shell(mine, "add", "theirs", background=True)
    assert not git(repo, "diff", "--cached", "--name-only")
