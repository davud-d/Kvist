# -*- coding: utf-8 -*-
"""A plain `kvist` opens Space without importing the core; everything else goes to kernel.main."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kernel import launcher
from kernel.config import self_update, user_config
from kernel.ssh import machines

ROOT = Path(__file__).parents[2]


class FakeSpace:
    """Stands in for ``subprocess.Popen``: records the launch and ends with ``code``."""

    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.launches: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, command, env):
        self.launches.append((command, env))
        return self

    def wait(self) -> int:
        return self.code


@pytest.fixture
def space(monkeypatch, tmp_path) -> FakeSpace:
    """A terminal, a built Space saved as the interface, and a configured provider."""
    program = tmp_path / "kvist-space"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("KVIST_SPACE", str(program))
    monkeypatch.delenv("AGENT_LLM_PROVIDER", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    user_config.save_frontend("space")
    user_config.set_provider_secret("llm_provider", "deepseek")
    user_config.save_tray_enabled(False)
    fake = FakeSpace()
    monkeypatch.setattr(subprocess, "Popen", fake)
    return fake


def run(*argv: str) -> int | None:
    """The exit status when Space was run directly, None when kernel.main has to go on."""
    try:
        launcher.open_space_directly(list(argv))
    except SystemExit as end:
        return end.code
    return None


def test_a_plain_launch_runs_space_with_this_core(space, tmp_path):
    assert run("--workspace", str(tmp_path)) == 0
    command, env = space.launches[0]
    assert command[1:] == ["--workspace", str(tmp_path.resolve())]
    command = json.loads(env["KVIST_CORE_CMD"])
    if command[1:3] == ["--gateway", "--core-cmd"]:
        assert command[0] == json.loads(env["KVIST_SESSION_CMD"])[0]
        command = json.loads(command[3])
    assert command == launcher.local_core_command()
    assert env["KVIST_TRAY_HOST"] == "1"
    assert not Path(env["KVIST_SWITCH_FILE"]).parent.exists(), "the scratch folder is removed afterwards"


def test_a_stdio_multi_interface_gets_its_core_behind_the_gateway_only_for_a_local_core(monkeypatch, tmp_path):
    import argparse

    program = tmp_path / "kvist-session"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("KVIST_SESSION_BIN", str(program))
    core = ["/x/kvist-core", "--flag"]
    local = launcher.gateway_core_command(argparse.Namespace(remote=None), core)
    assert local[:3] == [str(program), "--gateway", "--core-cmd"] and json.loads(local[3]) == core
    assert launcher.gateway_core_command(argparse.Namespace(remote="user@host"), core) == core
    monkeypatch.setenv("KVIST_SESSION_BIN", str(tmp_path / "none"))
    assert launcher.gateway_core_command(argparse.Namespace(remote=None), core) == core


def test_space_asked_for_on_the_command_line_runs_even_when_another_is_saved(space, tmp_path):
    user_config.save_frontend("tui")
    assert run("--workspace", str(tmp_path), "--frontend", "space") == 0
    assert space.launches


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--workspace", "{ws}", "--doctor"],
        ["--workspace", "{ws}", "--frontend", "stdio-multi"],
        ["--workspace", "{ws}", "--session-op", "list"],
        ["--workspace={ws}"],
        ["--workspace", "{ws}", "--setup"],
        ["--workspace", "{ws}/not-there-yet"],
        ["--help"],
    ],
)
def test_anything_but_a_plain_launch_is_left_to_the_core(space, tmp_path, argv):
    assert run(*[part.format(ws=tmp_path) for part in argv]) is None
    assert not space.launches


def test_without_a_terminal_the_core_goes_on(space, monkeypatch, tmp_path):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert run("--workspace", str(tmp_path)) is None
    assert not space.launches


def test_another_saved_interface_is_left_to_the_core(space, tmp_path):
    user_config.save_frontend("glass")
    assert run("--workspace", str(tmp_path)) is None
    assert not space.launches


def test_without_a_provider_the_first_run_is_left_to_the_core(space, tmp_path):
    user_config.clear_saved_provider()
    assert run("--workspace", str(tmp_path)) is None
    assert not space.launches


def test_a_main_machine_is_left_to_the_core_unless_local_is_asked(space, monkeypatch, tmp_path):
    monkeypatch.setattr(machines, "main_machine", lambda: object())
    assert run("--workspace", str(tmp_path)) is None
    assert run("--workspace", str(tmp_path), "--local") == 0


def test_an_unreadable_config_is_left_to_the_core_to_report(space, tmp_path):
    user_config.get_user_config_path().write_text("{broken", encoding="utf-8")
    user_config.get_user_config_path().with_suffix(".json.bak").unlink(missing_ok=True)
    assert run("--workspace", str(tmp_path)) is None
    assert not space.launches


def test_choosing_another_interface_hands_the_switch_file_to_the_core(space, monkeypatch, tmp_path):
    space.code = launcher.SWITCH_CODE
    assert run("--workspace", str(tmp_path)) is None
    switch = launcher.take_pending_switch()
    assert switch is not None and switch.parent.is_dir()
    assert space.launches[0][1]["KVIST_SWITCH_FILE"] == str(switch)
    assert launcher.take_pending_switch() is None, "taken once"


def test_the_switch_file_the_native_launcher_left_is_taken_from_the_environment(monkeypatch, tmp_path):
    folder = tmp_path / "kvist-switch-abc123"
    folder.mkdir()
    monkeypatch.setenv(launcher.PENDING_SWITCH_ENV, str(folder / "frontend"))
    assert launcher.take_pending_switch() == folder / "frontend"
    assert launcher.PENDING_SWITCH_ENV not in os.environ, "nothing this core starts applies it again"
    assert launcher.take_pending_switch() is None, "taken once"


def test_a_switch_file_outside_a_switch_folder_is_not_applied(monkeypatch, tmp_path):
    """The core removes the file's folder afterwards, so a stray value must never name just any folder."""
    for named in (tmp_path / "frontend", tmp_path / "kvist-switch-x" / "other"):
        monkeypatch.setenv(launcher.PENDING_SWITCH_ENV, str(named))
        assert launcher.take_pending_switch() is None


def test_space_is_not_run_again_after_the_native_launcher_ran_it(space, monkeypatch, tmp_path):
    monkeypatch.setenv(launcher.PENDING_SWITCH_ENV, str(tmp_path / "kvist-switch-x" / "frontend"))
    assert run("--workspace", str(tmp_path)) is None
    assert not space.launches


def test_an_unpacked_build_names_the_single_file_beside_it(monkeypatch, tmp_path):
    """What is written into configs or copied elsewhere must outlive the unpacked folder, which upgrades replace."""
    unpacked = tmp_path / "app-1"
    (unpacked / "_internal").mkdir(parents=True)
    program, single = unpacked / "kvist-core", tmp_path / "kvist-core"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(program))

    assert launcher.installed_executable() == str(program), "nothing else to name without the single file"
    single.write_text("")
    assert launcher.installed_executable() == str(single)
    assert launcher.local_core_command() == [str(program)], "this run's core stays the fast one"
    assert self_update.installed_core() is None, "an unpacked source build does not follow the releases"


def test_the_direct_path_does_not_import_the_core(tmp_path):
    # The point of it: the screen must not wait for kernel.main and what it imports.
    # A lazy_import puts an empty 'openai' in sys.modules, so a submodule says whether it was really loaded.
    script = (
        "import argparse, sys; from kernel import launcher\n"
        "launcher._opens_space({'--workspace': '.'}); launcher.find_space()\n"
        "launcher.frontend_environment(argparse.Namespace(remote=None), launcher.local_core_command())\n"
        "heavy = [m for m in ('kernel.main', 'openai._client', 'anthropic', 'prompt_toolkit', 'rich') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    environment = {**os.environ, "KVIST_CONFIG_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, env=environment, timeout=60)
    assert done.returncode == 0, done.stderr
