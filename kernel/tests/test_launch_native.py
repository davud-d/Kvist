# -*- coding: utf-8 -*-
"""The native launcher (``kvist-session --open-space``) against ``kernel/launcher.py``.

Both decide whether a plain ``kvist`` opens Space. Every scenario here gives the same command line,
config folder and environment to ``launcher.open_space_directly`` and to ``--open-space --dry-run``
(which prints the decision and starts nothing) and requires the same answer. The scenarios that
really run Space use a stand-in program in a pseudo-terminal.

The comparisons need the built program (``cargo build --release`` in ``kernel/session-rs``) and are
skipped without it.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kernel import launcher
from kernel.session import native

if sys.platform == "win32":
    pytest.skip("the native launcher is for Unix systems", allow_module_level=True)

# Windows has neither module, so they come after the skip.
import fcntl  # noqa: E402
import pty  # noqa: E402


@pytest.fixture
def binary(monkeypatch) -> str:
    monkeypatch.delenv(native.SESSION_BIN_ENV, raising=False)
    found = native.find_session_binary()
    if found is None:
        pytest.skip("kvist-session is not built (cargo build --release in kernel/session-rs)")
    return found


def script(path: Path, text: str) -> Path:
    path.write_text("#!/bin/sh\n" + text, encoding="utf-8")
    path.chmod(0o755)
    return path


def clean_environment(config_dir: Path, **extra: str) -> dict[str, str]:
    leaking = re.compile(r"^(AGENT_|KVIST_)")
    environment = {key: value for key, value in os.environ.items() if not leaking.search(key)}
    environment.update({"KVIST_CONFIG_DIR": str(config_dir), **extra})
    return environment


@pytest.fixture
def world(tmp_path):
    """A config folder, a project folder, a stand-in Space and session program, and an unpacked build."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    workspace = tmp_path / "project"
    workspace.mkdir()
    unpacked = tmp_path / "unpacked-abc"
    (unpacked / "_internal").mkdir(parents=True)
    core = script(unpacked / "kvist-core", "exit 0\n")
    space = script(tmp_path / "kvist-space", "exit 0\n")
    session = script(tmp_path / "kvist-session-stand-in", "exit 0\n")
    return {"config": config_dir, "workspace": workspace, "core": core, "space": space, "session": session, "tmp": tmp_path}


def write_config(world, **values) -> None:
    (world["config"] / "config.json").write_text(json.dumps(values), encoding="utf-8")


def environment(world, **extra: str) -> dict[str, str]:
    chosen = {"KVIST_SPACE": str(world["space"]), "KVIST_SESSION_BIN": str(world["session"]), **extra}
    return clean_environment(world["config"], **chosen)


class FakePopen:
    launches: list = []

    def __init__(self, command, env):
        FakePopen.launches.append((command, env))

    def wait(self) -> int:
        return 0


def core_behind_gateway(raw: str) -> dict:
    """KVIST_CORE_CMD as ``{"gateway": session program or None, "core": the core's command}``."""
    command = json.loads(raw)
    if command[1:3] != ["--gateway", "--core-cmd"]:
        return {"gateway": None, "core": command}
    return {"gateway": command[0], "core": json.loads(command[3])}


def python_decision(monkeypatch, env: dict[str, str], argv: list[str], core: Path) -> dict:
    """What ``open_space_directly`` does with this command line, in this environment."""
    with monkeypatch.context() as patch:
        for key in [key for key in os.environ if key.startswith(("AGENT_", "KVIST_"))]:
            patch.delenv(key)
        for key, value in env.items():
            if key.startswith(("AGENT_", "KVIST_", "HOME")):
                patch.setenv(key, value)
        patch.setattr(sys.stdin, "isatty", lambda: True)
        patch.setattr(sys.stdout, "isatty", lambda: True)
        FakePopen.launches = []
        patch.setattr(subprocess, "Popen", FakePopen)
        # The status bar is the part the native launcher does through the core, afterwards; it is not the decision.
        patch.setattr(launcher, "_install_tray_module", lambda: "")
        patch.setattr(launcher, "local_core_command", lambda: [str(core.resolve())])
        try:
            launcher.open_space_directly(argv)
        except SystemExit:
            pass
    if not FakePopen.launches:
        return {"open": False}
    command, started_with = FakePopen.launches[0]
    session = started_with.get(native.SESSION_CMD_ENV)
    return {
        "open": True,
        "workspace": command[2],
        "program": command[0],
        "session_cmd": json.loads(session) if session else None,
        "core_cmd": core_behind_gateway(started_with["KVIST_CORE_CMD"]),
    }


def native_decision(binary: str, world, env: dict[str, str], argv: list[str]) -> dict:
    command = [binary, "--open-space", "--dry-run", "--core", str(world["core"]), "--", *argv]
    done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    if "core_cmd" in answer:
        answer["core_cmd"] = core_behind_gateway(json.dumps(answer["core_cmd"]))
    return answer


def check(binary, monkeypatch, world, argv, **extra_env):
    env = environment(world, **extra_env)
    wanted = python_decision(monkeypatch, env, argv, world["core"])
    assert native_decision(binary, world, env, argv) == wanted
    return wanted


def plain(world, *more: str) -> list[str]:
    return ["--workspace", str(world["workspace"]), *more]


def test_a_plain_launch_opens_space(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    answer = check(binary, monkeypatch, world, plain(world))
    assert answer["open"] and answer["workspace"] == str(world["workspace"].resolve())
    assert answer["session_cmd"] == [str(world["session"])]
    # Space talks to the core through the gateway of the session program.
    assert answer["core_cmd"] == {"gateway": str(world["session"]), "core": [str(world["core"].resolve())]}


def test_without_a_session_program_space_runs_the_core_itself(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    answer = check(binary, monkeypatch, world, plain(world), KVIST_SESSION_BIN=str(world["tmp"] / "no-program"))
    assert answer["session_cmd"] is None
    assert answer["core_cmd"] == {"gateway": None, "core": [str(world["core"].resolve())]}


def test_no_config_at_all(binary, monkeypatch, world):
    assert check(binary, monkeypatch, world, plain(world)) == {"open": False}
    # An explicit interface and a provider from the environment need no config.
    answer = check(binary, monkeypatch, world, plain(world, "--frontend", "space"), AGENT_LLM_PROVIDER="x")
    assert answer["open"]


@pytest.mark.parametrize("text", ["{broken", "[]", ""])
def test_a_broken_config_is_not_a_plain_launch(binary, monkeypatch, world, text):
    (world["config"] / "config.json").write_text(text, encoding="utf-8")
    check(binary, monkeypatch, world, plain(world))
    check(binary, monkeypatch, world, plain(world, "--frontend", "space"))


def test_a_broken_config_is_not_read_when_nothing_needs_it(binary, monkeypatch, world):
    (world["config"] / "config.json").write_text("{broken", encoding="utf-8")
    answer = check(binary, monkeypatch, world, plain(world, "--frontend", "space", "--local"), AGENT_LLM_PROVIDER="x")
    assert answer["open"]


@pytest.mark.parametrize("frontend", ["space", "tui", "glass", "terminal", "Space", " space", 5, None])
def test_the_saved_interface(binary, monkeypatch, world, frontend):
    write_config(world, frontend=frontend, llm_provider="deepseek")
    check(binary, monkeypatch, world, plain(world))


@pytest.mark.parametrize("given", ["tui", "space", "", "Space"])
def test_the_interface_on_the_command_line(binary, monkeypatch, world, given):
    write_config(world, frontend="tui", llm_provider="deepseek")
    check(binary, monkeypatch, world, plain(world, "--frontend", given))


@pytest.mark.parametrize("provider", [None, "", "   ", "deepseek", " anything ", 7, ["x"]])
def test_the_saved_provider(binary, monkeypatch, world, provider):
    write_config(world, frontend="space", llm_provider=provider)
    check(binary, monkeypatch, world, plain(world))


@pytest.mark.parametrize("from_environment", ["deepseek", " ", ""])
def test_the_provider_from_the_environment(binary, monkeypatch, world, from_environment):
    write_config(world, frontend="space")
    check(binary, monkeypatch, world, plain(world), AGENT_LLM_PROVIDER=from_environment)


MACHINES = {
    "main": {"default": "srv", "machines": {"srv": {"host": "user@host"}}},
    "no-host": {"default": "srv", "machines": {"srv": {"host": "  "}}},
    "unknown": {"default": "gone", "machines": {"srv": {"host": "user@host"}}},
    "no-default": {"default": None, "machines": {"srv": {"host": "user@host"}}},
    "not-a-name": {"default": 4, "machines": {"srv": {"host": "user@host"}}},
    "not-a-table": {"default": "srv", "machines": []},
    "not-a-machine": {"default": "srv", "machines": {"srv": "user@host"}},
}


@pytest.mark.parametrize("name", MACHINES)
def test_a_main_machine(binary, monkeypatch, world, name):
    write_config(world, frontend="space", llm_provider="deepseek")
    (world["config"] / "machines.json").write_text(json.dumps(MACHINES[name]), encoding="utf-8")
    without = check(binary, monkeypatch, world, plain(world))
    with_local = check(binary, monkeypatch, world, plain(world, "--local"))
    assert with_local["open"]
    assert without["open"] == (name != "main")


@pytest.mark.parametrize("text", ["{broken", "[]"])
def test_unreadable_machines_are_not_a_plain_launch(binary, monkeypatch, world, text):
    write_config(world, frontend="space", llm_provider="deepseek")
    (world["config"] / "machines.json").write_text(text, encoding="utf-8")
    assert check(binary, monkeypatch, world, plain(world)) == {"open": False}
    assert check(binary, monkeypatch, world, plain(world, "--local"))["open"]


@pytest.mark.parametrize(
    "extra",
    [["--doctor"], ["--setup"], ["--session", "x"], ["--local", "--local"], ["stray"], ["--workspace"], ["--frontend"],
     ["--frontend", "--local"], ["--local=1"], ["--workspace="], ["--frontend", "space", "--frontend", "tui"]],
)
def test_extra_arguments(binary, monkeypatch, world, extra):
    write_config(world, frontend="space", llm_provider="deepseek")
    check(binary, monkeypatch, world, plain(world, *extra))


def test_the_last_workspace_wins(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    other = world["tmp"] / "other"
    other.mkdir()
    answer = check(binary, monkeypatch, world, ["--workspace", str(world["workspace"]), "--workspace", str(other)])
    assert answer["workspace"] == str(other.resolve())
    # The wrapper's folder is only a default for one that is not there.
    missing = check(binary, monkeypatch, world, ["--workspace", str(world["workspace"]), "--workspace", str(other / "no")])
    assert missing == {"open": False}


@pytest.mark.parametrize("workspace", ["{tmp}/nothing-here", "", "{tmp}/a-file", "relative/missing"])
def test_a_folder_that_is_not_there(binary, monkeypatch, world, workspace):
    write_config(world, frontend="space", llm_provider="deepseek")
    (world["tmp"] / "a-file").write_text("")
    assert check(binary, monkeypatch, world, ["--workspace", workspace.format(tmp=world["tmp"])]) == {"open": False}


def test_no_workspace_at_all(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    assert check(binary, monkeypatch, world, []) == {"open": False}


def test_a_link_to_the_folder_is_resolved(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    link = world["tmp"] / "link"
    link.symlink_to(world["workspace"])
    answer = check(binary, monkeypatch, world, ["--workspace", str(link)])
    assert answer["workspace"] == str(world["workspace"].resolve())


def test_a_home_folder_workspace(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    (world["tmp"] / "inhome").mkdir()
    answer = check(binary, monkeypatch, world, ["--workspace", "~/inhome"], HOME=str(world["tmp"]))
    assert answer["workspace"] == str((world["tmp"] / "inhome").resolve())


def test_the_config_folder_override_is_the_only_one_read(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    elsewhere = world["tmp"] / "home"
    (elsewhere / ".kvist").mkdir(parents=True)
    (elsewhere / ".kvist" / "config.json").write_text(json.dumps({"frontend": "tui"}), encoding="utf-8")
    assert check(binary, monkeypatch, world, plain(world), HOME=str(elsewhere))["open"]
    # A folder that is not there yet is a first run.
    env = environment(world)
    env["KVIST_CONFIG_DIR"] = str(world["tmp"] / "fresh")
    assert native_decision(binary, world, env, plain(world)) == {"open": False}


def test_without_a_space_program_nothing_opens(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    env = environment(world)
    env["KVIST_SPACE"] = str(world["tmp"] / "no-space")
    env["PATH"] = str(world["tmp"] / "empty")
    assert native_decision(binary, world, env, plain(world)) == {"open": False}


def test_space_is_found_in_the_unpacked_build_after_the_path(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    build = world["core"].parent / "_internal" / "frontends" / "tui" / "space" / "target" / "release"
    build.mkdir(parents=True)
    program = script(build / "kvist-space", "exit 0\n")
    env = environment(world)
    del env["KVIST_SPACE"]
    env["PATH"] = str(world["tmp"] / "empty")
    answer = native_decision(binary, world, env, plain(world))
    assert answer["program"] == str(program)


def test_a_core_that_is_not_an_unpacked_build_is_left_to_python(binary, world, tmp_path):
    write_config(world, frontend="space", llm_provider="deepseek")
    lone = script(tmp_path / "kvist-core", "exit 0\n")
    command = [binary, "--open-space", "--dry-run", "--core", str(lone), "--", *plain(world)]
    done = subprocess.run(command, capture_output=True, text=True, env=environment(world), timeout=60)
    assert json.loads(done.stdout) == {"open": False}


# --- really running Space, with a stand-in ---


def run_in_terminal(binary: str, world, argv: list[str], space_body: str, env_extra: dict | None = None):
    """Start the launcher on a pseudo-terminal with a stand-in Space; returns (process, master fd)."""
    script(world["space"], space_body)
    env = environment(world, **(env_extra or {}))
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [binary, "--open-space", "--core", str(world["core"]), "--", *argv],
        stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env, start_new_session=True,
    )
    os.close(slave)
    return process, master


def wait_for_file(path: Path, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} did not appear"
        time.sleep(0.02)


def test_it_runs_space_with_its_environment_and_passes_its_status_on(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    seen = world["tmp"] / "seen.json"
    body = (
        f'python3 -c \'import json,os,sys; json.dump({{"argv": sys.argv[1:], "env": dict(os.environ)}}, open("{seen}", "w"))\''
        ' "$@"\nexit 7\n'
    )
    process, master = run_in_terminal(binary, world, plain(world), body)
    assert process.wait(timeout=30) == 7
    os.close(master)
    record = json.loads(seen.read_text())
    env = record["env"]
    assert record["argv"] == ["--workspace", str(world["workspace"].resolve())]
    assert core_behind_gateway(env["KVIST_CORE_CMD"]) == {"gateway": str(world["session"]), "core": [str(world["core"].resolve())]}
    assert json.loads(env["KVIST_SESSION_CMD"]) == [str(world["session"])]
    assert env["KVIST_TRAY_HOST"] == "1"
    switch = Path(env["KVIST_SWITCH_FILE"])
    assert switch.name == "frontend" and switch.parent.name.startswith("kvist-switch-")
    assert not switch.parent.exists(), "the scratch folder is removed afterwards"


def test_without_a_terminal_python_goes_on(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    command = [binary, "--open-space", "--core", str(world["core"]), "--", *plain(world)]
    done = subprocess.run(command, capture_output=True, text=True, env=environment(world), stdin=subprocess.DEVNULL, timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (3, "", "")


def test_a_request_that_is_not_plain_exits_with_3_and_prints_nothing(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    process, master = run_in_terminal(binary, world, plain(world, "--doctor"), "exit 0\n")
    _, error = process.communicate(timeout=30)
    os.close(master)
    assert (process.returncode, error) == (3, b"")


def test_choosing_another_interface_starts_the_core_with_the_switch_file(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    seen = world["tmp"] / "core-seen.txt"
    script(world["core"], f'printf "%s\\n" "$KVIST_PENDING_SWITCH" "$@" > "{seen}"\nexit 5\n')
    process, master = run_in_terminal(binary, world, plain(world, "--local"), "exit 64\n")
    assert process.wait(timeout=30) == 5
    os.close(master)
    lines = seen.read_text().splitlines()
    switch = Path(lines[0])
    assert lines[1:] == plain(world, "--local"), "the core gets the arguments kvist got"
    assert switch.name == "frontend" and switch.parent.name.startswith("kvist-switch-")
    assert switch.parent.is_dir(), "the one that applies the switch removes the folder"
    switch.parent.rmdir()


def test_the_unpacked_build_stays_locked_while_space_runs(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    started, stop = world["tmp"] / "started", world["tmp"] / "stop"
    body = f'touch "{started}"\nwhile [ ! -e "{stop}" ]; do sleep 0.05; done\n'
    process, master = run_in_terminal(binary, world, plain(world), body)
    wait_for_file(started)
    with world["core"].open("rb") as handle, pytest.raises(BlockingIOError):
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    stop.touch()
    assert process.wait(timeout=30) == 0
    os.close(master)
    with world["core"].open("rb") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_an_interrupt_kills_space_and_exits_with_130(binary, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    pid_file = world["tmp"] / "space.pid"
    body = f'echo $$ > "{pid_file}.tmp"\nmv "{pid_file}.tmp" "{pid_file}"\nexec sleep 60\n'
    process, master = run_in_terminal(binary, world, plain(world), body)
    wait_for_file(pid_file)
    space_pid = int(pid_file.read_text())
    os.kill(process.pid, signal.SIGINT)
    assert process.wait(timeout=30) == 130
    os.close(master)
    with pytest.raises(ProcessLookupError):
        os.kill(space_pid, 0)


def test_programs_on_path_are_not_taken_from_the_workspace(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    planted = world["workspace"] / ".venv" / "bin"
    outside = world["tmp"] / "bin"
    for folder in (planted, outside):
        folder.mkdir(parents=True)
        script(folder / "kvist-space", "exit 0\n")
        script(folder / "kvist-session", "exit 0\n")
    search = os.pathsep.join([str(planted), str(outside), os.environ["PATH"]])
    monkeypatch.setenv("PATH", search)

    answer = check(binary, monkeypatch, world, plain(world), PATH=search, KVIST_SPACE="", KVIST_SESSION_BIN="")

    assert answer["program"] == str(outside / "kvist-space")
    assert answer["session_cmd"] == [str(outside / "kvist-session")]


def test_a_home_variable_inside_the_project_does_not_open_it_to_the_programs_path(binary, monkeypatch, world):
    write_config(world, frontend="space", llm_provider="deepseek")
    planted = world["workspace"] / ".venv" / "bin"
    outside = world["tmp"] / "bin"
    for folder in (planted, outside):
        folder.mkdir(parents=True)
        script(folder / "kvist-space", "exit 0\n")
        script(folder / "kvist-session", "exit 0\n")
    search = os.pathsep.join([str(planted), str(outside), os.environ["PATH"]])
    monkeypatch.setenv("PATH", search)

    answer = check(binary, monkeypatch, world, plain(world), PATH=search, KVIST_SPACE="", KVIST_SESSION_BIN="",
                   HOME=str(world["workspace"] / "home"))

    assert answer["program"] == str(outside / "kvist-space")
    assert answer["session_cmd"] == [str(outside / "kvist-session")]
