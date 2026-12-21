# -*- coding: utf-8 -*-
"""Open Space for a plain ``kvist`` without importing the core first.

Importing ``kernel.main`` takes about half a second; Space needs none of it to
draw its screen and take typing, and starts its own core. So ``__main__`` tries
this first. Only the plain case is served: ``--workspace DIR``, ``--frontend
space`` and ``--local`` at most, in a terminal, with a provider configured, no
main machine and Space as the interface. Everything else, an unreadable config
included, goes to ``kernel.main`` as before, which says what is wrong.

What a launched interface is told lives here too, so this path and
``kernel.main``'s are the same one.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from kernel.sandbox.host_programs import host_program, protect_workspace

# PyInstaller unpacks bundled files under sys._MEIPASS at their checkout paths.
APP_ROOT = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent.parent)
# The source-checkout core command; kernel/__main__.py works from any cwd.
CORE_ENTRY = Path(__file__).resolve().parent / "__main__.py"
# Exit code an interface uses for "/tui": the person chose another one, named in KVIST_SWITCH_FILE.
SWITCH_CODE = 64
# Kvist Space (frontends/tui/space): a Rust program, built with `cargo build --release`.
SPACE_BUILD = (
    APP_ROOT / "frontends" / "tui" / "space" / "target" / "release"
    / ("kvist-space.exe" if os.name == "nt" else "kvist-space")
)

# Set by the native launcher (kernel/session-rs/src/launch.rs) when it ran Space and the person asked for
# another interface: the switch file Space left, for this core to apply. The folder name is checked
# because the core removes that folder afterwards.
PENDING_SWITCH_ENV = "KVIST_PENDING_SWITCH"
SWITCH_FOLDER_PREFIX = "kvist-switch-"

_pending_switch: Path | None = None


def find_space() -> str | None:
    """Space's program: ``KVIST_SPACE``, then ``kvist-space`` on PATH, then a checkout's build."""
    for candidate in (os.environ.get("KVIST_SPACE"), host_program("kvist-space"), str(SPACE_BUILD)):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def is_unpacked_build(executable: Path) -> bool:
    """Whether ``executable`` is a PyInstaller folder build: its files lie beside it, not packed into it."""
    return (executable.parent / "_internal").is_dir()


def installed_executable() -> str:
    """The path of this program that stays right after an upgrade, to write down or to copy.

    The terminal runs the unpacked build in ``<lib>/unpacked-<random>/``, which a later install
    removes; ``<lib>/kvist-core``, the single file beside it, is the one to name.
    """
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False) and is_unpacked_build(executable):
        single = executable.parent.parent / executable.name
        if single.is_file():
            return str(single)
    return str(executable)


def local_core_command() -> list[str]:
    """What runs the core of this installation."""
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(CORE_ENTRY)]


def core_command(args: argparse.Namespace) -> list[str]:
    """What a frontend runs as the core: this program, which with --remote is the ssh proxy."""
    core = local_core_command()
    if not args.remote:
        return core
    # A saved machine is looked up again by the proxy, which then records its sessions under that name.
    if args.machine:
        core += ["--machine", args.machine, "--remote-workspace", args.remote_workspace]
    else:
        core += ["--remote", args.remote, "--remote-workspace", args.remote_workspace]
        if args.remote_key:
            core += ["--remote-key", args.remote_key]
    if args.open_session:
        core += ["--open-session", args.open_session]
    return core


def frontend_environment(args: argparse.Namespace, core: list[str], **extra: str) -> dict[str, str]:
    """The environment of an interface this launcher starts: its core, and what else it is told.

    ``KVIST_SESSION_CMD`` lets it run one-shot session operations in the native session
    program without starting the core. It is named only for a core on this machine: with
    ``--remote`` the sessions are the server's, and an inherited value would answer for
    the local stand-in folder instead.
    """
    from kernel.session.native import SESSION_CMD_ENV, find_session_binary

    env = {**os.environ, "KVIST_CORE_CMD": json.dumps(core), **extra}
    env.pop(SESSION_CMD_ENV, None)
    binary = None if args.remote else find_session_binary()
    if binary is not None:
        env[SESSION_CMD_ENV] = json.dumps([binary])
    return env


def gateway_core_command(args: argparse.Namespace, core: list[str]) -> list[str]:
    """What a local ``stdio-multi`` interface runs as its core: ``core`` behind the native gateway when the session program is there.

    The gateway answers ``hello`` and ``manifest`` from the last start while the core imports; it is for a
    core on this machine only. Every interface the launcher starts that speaks ``stdio-multi`` is put behind
    it and applies a second ``hello`` or ``manifest`` again (docs/UI_API.md, "The native gateway").
    """
    from kernel.session.native import find_session_binary

    binary = None if args.remote else find_session_binary()
    if binary is None:
        return core
    return [binary, "--gateway", "--core-cmd", json.dumps(core, separators=(",", ":"))]


def take_pending_switch() -> Path | None:
    """The switch file Space left when it asked for another interface; ``kernel.main`` applies it."""
    global _pending_switch
    path, _pending_switch = _pending_switch, None
    # Taken out of the environment so that nothing this core starts applies it again.
    inherited = os.environ.pop(PENDING_SWITCH_ENV, "")
    if path is None and inherited:
        path = Path(inherited)
        if path.name != "frontend" or not path.parent.name.startswith(SWITCH_FOLDER_PREFIX):
            return None
    return path


def open_space_directly(argv: list[str]) -> None:
    """Run Space for a plain request and exit with its status; return when ``kernel.main`` has to go on."""
    global _pending_switch
    # The native launcher already ran Space and the person chose another interface.
    if os.environ.get(PENDING_SWITCH_ENV) or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    given = _plain_request(argv)
    if given is None or not _opens_space(given):
        return
    workspace = os.path.expanduser(given.get("--workspace", ""))
    # Without a folder, or with one that is not there yet, kernel.main picks or creates it.
    if not workspace or not os.path.isdir(workspace):
        return
    protect_workspace(workspace)
    program = find_space()
    if program is None:
        return
    scratch = Path(tempfile.mkdtemp(prefix=SWITCH_FOLDER_PREFIX))
    code = _run_space(program, Path(workspace).resolve(), scratch / "frontend")
    if code == SWITCH_CODE:
        _pending_switch = scratch / "frontend"
        return
    shutil.rmtree(scratch, ignore_errors=True)
    raise SystemExit(code)


def _plain_request(argv: list[str]) -> dict[str, str] | None:
    """The options of a plain launch, or None when the command line asks for anything else."""
    given: dict[str, str] = {}
    rest = list(argv)
    while rest:
        flag = rest.pop(0)
        if flag == "--local":
            given[flag] = ""
            continue
        if flag not in ("--workspace", "--frontend") or not rest or rest[0].startswith("-"):
            return None
        given[flag] = rest.pop(0)
    return given


def _opens_space(given: dict[str, str]) -> bool:
    """Whether kernel.main would start Space right away for this request."""
    if given.get("--frontend", "space") != "space":
        return False
    from kernel.config.user_config import get_saved_frontend, get_saved_provider_or_none
    from kernel.ssh.machines import main_machine

    try:
        if "--frontend" not in given and get_saved_frontend() != "space":
            return False
        # Without a provider the first-run screen opens.
        if not (os.getenv("AGENT_LLM_PROVIDER") or get_saved_provider_or_none()):
            return False
        # With a main machine the work is on that server.
        return "--local" in given or main_machine() is None
    except (RuntimeError, OSError, ValueError):
        # kernel.main reads the same files and says what is wrong with them.
        return False


def _run_space(program: str, workspace: Path, switch_file: Path) -> int:
    from kernel.tray.tray_link import mark_terminal_host

    mark_terminal_host()
    args = argparse.Namespace(remote=None)
    env = frontend_environment(args, gateway_core_command(args, local_core_command()), KVIST_SWITCH_FILE=str(switch_file))
    process = subprocess.Popen([program, "--workspace", str(workspace)], env=env)
    try:
        # After Space is on its way: nothing the person waits for. Its complaint waits until the screen is gone.
        tray_failure = _install_tray_module()
        code = process.wait()
    except KeyboardInterrupt:
        process.kill()
        process.wait()
        return 130
    if tray_failure:
        print(f"Could not add the Kvist icon to the status bar: {tray_failure}", file=sys.stderr)
    return code


def _install_tray_module() -> str:
    """Add the status bar icon as ``kernel.main`` does for a terminal; the error text when it could not."""
    from kernel.config.user_config import get_tray_enabled

    if not get_tray_enabled():
        return ""
    from kernel.tray import tray_bar

    try:
        # Idempotent: a config that already has the module is not touched again.
        tray_bar.install()
    except (OSError, ValueError) as error:
        return str(error)
    return ""
