# -*- coding: utf-8 -*-
"""env, timeout, nice and nohup on approved host runs, and the desktop session those runs see."""
from __future__ import annotations

import pytest

from kernel.sandbox.command_policy import RiskLevel, assess_command, unwrap_command
from kernel.sandbox.terminal import TerminalExecutor
from kernel.sandbox.terminal_types import HardDenyError


@pytest.mark.parametrize(("command", "inner"), [
    (["env", "A=1", "playerctl", "-l"], ["playerctl", "-l"]),
    (["env", "-i", "-u", "X", "--", "ls"], ["ls"]),
    (["env"], []),
    (["timeout", "-k", "1", "--signal=TERM", "5", "ls", "-a"], ["ls", "-a"]),
    (["nice", "-n", "10", "make"], ["make"]),
    (["nohup", "ls"], ["ls"]),
    (["env", "-S", "rm -rf x"], None),
    (["ls"], None),
])
def test_unwrap(command, inner):
    assert unwrap_command(command) == inner


def test_wrapped_command_keeps_its_risk():
    assert assess_command(["env", "A=1", "git", "reset", "--hard"]).risk is RiskLevel.DANGEROUS


def test_wrappers_stay_forbidden_in_the_sandbox(tmp_path):
    with pytest.raises(HardDenyError, match='sandbox="host"'):
        TerminalExecutor(tmp_path)._validate(["env", "ls"])


@pytest.mark.parametrize("command", [
    ["env", "rm", "-rf", "x"],
    ["timeout", "5", "env", "A=1", "sudo", "ls"],
    ["env", "-S", "rm -rf x"],
    ["xargs", "rm"],
])
def test_host_wrapper_does_not_hide_a_forbidden_command(tmp_path, command):
    executor = TerminalExecutor(tmp_path)
    executor._run_sandbox = "host"
    with pytest.raises(HardDenyError):
        executor._hard_validate(command, tmp_path)


def test_host_run_accepts_a_wrapper(tmp_path):
    executor = TerminalExecutor(tmp_path)
    executor._run_sandbox = "host"
    executor._hard_validate(
        ["env", "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus", "playerctl", "-l"], tmp_path
    )


def test_desktop_session_reaches_host_runs_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    executor = TerminalExecutor(tmp_path)
    assert "DBUS_SESSION_BUS_ADDRESS" not in executor._build_env(None)
    executor._run_sandbox = "host"
    assert executor._build_env(None)["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
