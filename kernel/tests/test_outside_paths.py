# -*- coding: utf-8 -*-
"""Paths outside the workspace, the person's home and ssh: asked about, never refused outright."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.protocol.parser import CommandValidationError, validate_action_args
from kernel.sandbox import outside_paths, terminal
from kernel.sandbox.outside_paths import grant_problem, grant_target, home_credential_masks
from kernel.sandbox.sandbox import SandboxMode, wrap_command_for_sandbox
from kernel.sandbox.terminal import HardDenyError, TerminalExecutor

requires_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths and Bubblewrap")

OUTSIDE = "Access outside the workspace / Доступ вне рабочей папки"
HOME = "Home folder / Домашняя папка"


class Gate:
    def __init__(self, confirm=True, command=True):
        self.answer, self.command_answer = confirm, command
        self.asked: list[tuple[str, str]] = []
        self.commands: list[list[str]] = []

    def confirm(self, title, body, question, timeout=None):
        self.asked.append((title, body))
        return self.answer

    def confirm_command(self, command, reason, timeout=None):
        self.commands.append(command)
        return self.command_answer

    def commit_remembered_rule(self):
        pass

    def waiting_confirm_command(self):
        return None


@pytest.fixture
def bwrap_shell(tmp_path, monkeypatch):
    """A Bubblewrap executor whose spawn is recorded instead of run."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    gate = Gate()
    executor = TerminalExecutor(workspace, approvals=gate)
    executor.sandbox_mode = SandboxMode.BUBBLEWRAP
    executor._bwrap_path = sys.executable
    spawned: list[list[str]] = []
    monkeypatch.setattr(terminal, "run_supervised", lambda argv, **kw: spawned.append(argv) or SimpleNamespace(
        stdout=b"ok", stderr=b"", stdout_truncated=False, stderr_truncated=False,
        timed_out=False, cancelled=False, returncode=0,
    ))
    return executor, gate, spawned


def _binds(argv: list[str]) -> list[str]:
    return [argv[index + 1] for index, item in enumerate(argv) if item == "--bind"]


@requires_posix
def test_absolute_path_inside_the_workspace_needs_no_question(bwrap_shell):
    executor, gate, spawned = bwrap_shell
    (executor.workspace / "notes.txt").write_text("x\n", encoding="utf-8")

    executor._validate(["cat", str(executor.workspace / "notes.txt")])
    assert executor.run(["cat", str(executor.workspace / "notes.txt")]).returncode == 0
    assert gate.asked == [] and len(spawned) == 1


@requires_posix
def test_path_outside_the_workspace_is_asked_about_and_then_bound(bwrap_shell, tmp_path):
    executor, gate, spawned = bwrap_shell
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "data.txt").write_text("x\n", encoding="utf-8")

    result = executor.run(["cat", str(outside / "data.txt")])

    assert result.returncode == 0
    assert [title for title, _ in gate.asked] == [OUTSIDE]
    assert str(outside / "data.txt") in gate.asked[0][1]
    argv = spawned[0]
    # Bound before the workspace, so the workspace's own masks lie on top.
    assert _binds(argv).index(str(outside / "data.txt")) < _binds(argv).index(str(executor.workspace))
    assert executor._run_granted == frozenset()


@requires_posix
def test_refused_outside_path_runs_nothing(bwrap_shell, tmp_path):
    executor, gate, spawned = bwrap_shell
    gate.answer = False
    (tmp_path / "data.txt").write_text("x\n", encoding="utf-8")

    result = executor.run(["cat", "../data.txt"])

    assert result.denied and spawned == []
    assert "path outside the workspace" in result.stderr


@requires_posix
def test_dev_null_and_system_runtime_need_no_question(bwrap_shell):
    executor, gate, spawned = bwrap_shell
    (executor.workspace / "tool.py").write_text("print(1)\n", encoding="utf-8")

    executor._validate(["python3", "tool.py", "--config", "/dev/null"])
    executor._validate(["ls", "/usr/lib"])
    assert gate.asked == []


@requires_posix
def test_a_token_that_names_no_reachable_place_is_not_asked_about(bwrap_shell):
    executor, gate, _ = bwrap_shell
    executor._validate(["sed", "-n", "/start/,/end/p", "file.txt"])
    assert gate.asked == []


@requires_posix
def test_tilde_is_refused_with_the_way_out(bwrap_shell):
    executor, _, _ = bwrap_shell
    with pytest.raises(HardDenyError, match="write the full absolute path"):
        executor._validate(["cat", "~/notes.txt"])


@requires_posix
def test_grant_target_is_the_folder_a_new_file_goes_in(tmp_path):
    assert grant_target(tmp_path / "new.txt") == tmp_path
    assert grant_target(tmp_path / "missing" / "new.txt") is None


@requires_posix
def test_kvist_settings_the_root_and_the_whole_home_are_never_granted(tmp_path, monkeypatch):
    home = tmp_path / "home"
    config = home / ".kvist"
    config.mkdir(parents=True)
    monkeypatch.setattr(outside_paths, "user_home", lambda: home)

    assert "Kvist's own settings" in grant_problem(config, config)
    assert "Kvist's own settings" in grant_problem(home, config)
    assert "whole filesystem" in grant_problem(Path("/"), config)
    assert '"home": true' in grant_problem(tmp_path, Path("/nonexistent-kvist-config"))
    assert grant_problem(home / "Downloads", config) == ""


@requires_posix
def test_home_is_asked_about_and_given_with_its_keys_hidden(bwrap_shell, tmp_path, monkeypatch):
    executor, gate, spawned = bwrap_shell
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setattr(terminal, "user_home", lambda: home)
    monkeypatch.setattr(outside_paths, "user_home", lambda: home)

    result = executor.run(["ls", str(home)], home=True, justification="Read my settings")

    assert result.returncode == 0
    assert [title for title, _ in gate.asked] == [HOME]
    argv = spawned[0]
    assert ["--bind", str(home), str(home), "--setenv", "HOME", str(home)] == argv[
        argv.index("--bind"):argv.index("--bind") + 6
    ]
    assert ["--tmpfs", str(home / ".ssh")] == argv[argv.index(str(home / ".ssh")) - 1:argv.index(str(home / ".ssh")) + 1]
    assert executor._run_home is False


def test_home_needs_a_justification(tmp_path):
    with pytest.raises(HardDenyError, match="justification"):
        TerminalExecutor(tmp_path, approvals=Gate()).run(["ls"], home=True)
    with pytest.raises(CommandValidationError, match="justification"):
        validate_action_args("run_shell", {"command": ["ls"], "home": True})
    with pytest.raises(CommandValidationError, match="boolean"):
        validate_action_args("run_shell", {"command": ["ls"], "home": "yes", "justification": "x"})


@requires_posix
def test_home_masks_cover_keys_logins_and_kvist_settings(tmp_path):
    home = tmp_path / "home"
    for folder in (".ssh", ".aws", ".config/gh", ".kvist"):
        (home / folder).mkdir(parents=True)
    (home / ".netrc").write_text("machine x\n", encoding="utf-8")

    files, dirs = home_credential_masks(home, home / ".kvist")

    assert files == [home / ".netrc"]
    assert {home / ".ssh", home / ".aws", home / ".config/gh", home / ".kvist"} == set(dirs)


@requires_posix
def test_home_bind_lies_under_the_workspace_bind(tmp_path, monkeypatch):
    home = tmp_path / "home"
    workspace = home / ".kvist" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(outside_paths, "kvist_config_dir", lambda: home / ".kvist")

    argv = wrap_command_for_sandbox(
        ["ls"], SandboxMode.BUBBLEWRAP, workspace, workspace,
        bwrap_path="/usr/bin/bwrap", network_allowed=False, secret_targets=([], []), home=home,
    )

    # The settings folder is hidden first, then the workspace inside it is bound back on top.
    hidden = argv.index("--tmpfs", argv.index(str(home)))
    assert argv[hidden + 1] == str(home / ".kvist")
    assert hidden < argv.index(str(workspace))
    assert _binds(argv) == [str(home), str(workspace)]


@requires_posix
def test_ssh_is_asked_about_not_refused(bwrap_shell):
    executor, gate, spawned = bwrap_shell
    gate.command_answer = False

    result = executor.run(["ssh", "box", "id"], sandbox="host", network=True, justification="Set up my server")

    assert result.denied and spawned == []
    assert gate.commands == [["ssh", "box", "id"]]


@requires_posix
def test_permissions_explain_says_an_outside_path_is_asked_about(bwrap_shell, tmp_path):
    executor, _, _ = bwrap_shell
    (tmp_path / "data.txt").write_text("x\n", encoding="utf-8")

    explained = executor.explain_command(["cat", str(tmp_path / "data.txt")])

    assert explained["verdict"] == "ask" and str(tmp_path / "data.txt") in explained["reasons"][0]
    assert executor._run_outside is None
