# -*- coding: utf-8 -*-
"""``/restart``: start Kvist again in the same session, on whatever version is installed by now.

The command itself only answers with ``effects.restart`` (docs/UI_API.md section 8g): the interface
ends without its goodbye and leaves the request in the launcher's switch file, and the launcher,
which is the one process that outlives the interface, replaces itself with the installed program.
An update swaps the program's file, so this is what makes a running Kvist become the new version.

Kept free of the core's imports: the launcher uses it before ``kernel.main`` is loaded.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

# First word of the switch file's third line; the session to open follows after a tab.
RESTART_WORD = "@restart"
# Set by a launcher for the interface it starts, and inherited by that interface's core.
SWITCH_FILE_ENV = "KVIST_SWITCH_FILE"
# Flags of the first launch that must not act again: they open a dialog or a screen of their own,
# and --local would win over a machine chosen since.
_ONCE_FLAGS = ("--setup", "--installer", "--machines", "--local")

# True in the classic terminal, which is its own launcher and restarts without a switch file.
in_process = False


def available() -> bool:
    """Whether ``/restart`` can work here: something that started this interface is there to start it again."""
    return in_process or bool(os.environ.get(SWITCH_FILE_ENV))


def restart_effects(session: str) -> dict:
    # One line of the launcher's switch file, tab-separated: the name may hold neither.
    name = session.replace("\t", " ").replace("\n", " ")
    return {"restart": {"switch": f"{RESTART_WORD}\t{name}"}}


def restart_outcome(session: str, russian: bool) -> tuple[bool, str, dict]:
    """The answer to the ``restart`` command: ``(ok, message, effects)``."""
    if not available():
        return False, (
            "Этот интерфейс запущен не через kvist: закрой его и открой снова, новая версия запустится сама."
            if russian
            else "This interface was not started by kvist: close it and open it again, the new version starts by itself."
        ), {}
    return True, "Перезапуск…" if russian else "Restarting…", restart_effects(session)


def restart_hint(russian: bool) -> str:
    """How to get onto the version just installed, for the notice that says it is there."""
    if available():
        return (
            "Введи /restart, чтобы перейти на неё: сессия продолжится."
            if russian
            else "Type /restart to run it: this session continues."
        )
    return "Перезапусти Kvist, чтобы перейти на неё." if russian else "Restart Kvist to run it."


def session_of(line: str) -> str | None:
    """The session named by a switch-file line, or None when the line is not a restart request."""
    word, _, session = line.rstrip("\r\n").partition("\t")
    return session if word == RESTART_WORD else None


def _without_once_flags(argv: list[str], dropped: tuple[str, ...]) -> list[str]:
    kept: list[str] = []
    rest = list(argv)
    while rest:
        word = rest.pop(0)
        if word in dropped or word.startswith("--resume="):
            continue
        if word == "--resume":
            # Its value is optional: a session id follows, or the next flag does.
            if rest and not rest[0].startswith("-"):
                rest.pop(0)
            continue
        kept.append(word)
    return kept


def _location_args(args: argparse.Namespace) -> list[str]:
    if not args.remote:
        # A main machine saved meanwhile must not move a session that is on this computer.
        return ["--local"]
    if args.machine:
        return ["--machine", args.machine, "--remote-workspace", args.remote_workspace or ""]
    where = ["--remote", args.remote, "--remote-workspace", args.remote_workspace or ""]
    return where + (["--remote-key", args.remote_key] if args.remote_key else [])


def restart_argv(argv: list[str], args: argparse.Namespace, frontend: str, session: str) -> list[str]:
    """The command line of the launch that continues this one: ``argv`` with what changed since appended.

    argparse keeps the last occurrence of an option, so the interface, the folder and the machine as they
    are now go at the end; only what cannot be overridden that way is taken out.
    """
    dropped = _ONCE_FLAGS if frontend == "glass" else (*_ONCE_FLAGS, "--force-glass")
    command = _without_once_flags(argv, dropped)
    if frontend:
        command += ["--frontend", frontend]
    if args.workspace:
        command += ["--workspace", str(args.workspace)]
    command += _location_args(args)
    if session:
        command += ["--open-session", session]
    return command


def installed_command() -> list[str]:
    """What runs the Kvist that is installed now, which after an update is not the file this process came from."""
    if not getattr(sys, "frozen", False):
        return [sys.executable, str(Path(__file__).resolve().parent / "__main__.py")]
    executable = Path(sys.executable)
    if (executable.parent / "_internal").is_dir():
        # An unpacked build lives in <lib>/unpacked-<random>/; <lib>/unpacked points at the newest one.
        current = executable.parent.parent / "unpacked" / executable.name
        if current.is_file():
            return [str(current)]
    return [str(executable)]


def start_again(argv: list[str]) -> NoReturn:
    """Replace this process with the installed Kvist run with ``argv``."""
    command = [*installed_command(), *argv]
    # A one-file build started from inside itself would reuse this process's unpacked files, the old version's.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "nt":
        # Windows has no exec: a "replaced" process returns the shell prompt while the new one still draws.
        raise SystemExit(subprocess.call(command, env=env))
    os.execve(command[0], command, env)
