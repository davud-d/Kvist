# -*- coding: utf-8 -*-
"""Live Blender session shared by a terminal and the cores it starts."""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO

from kernel.launcher import local_core_command
from kernel.plugins.mcp import ServerConfig
from kernel.plugins.paths import config_dir
from kernel.sandbox.redaction import sanitize_display_text

SESSION = "KVIST_BLENDER_SESSION"
KEY = "KVIST_BLENDER_SECRET"
# Where each system's packages put the Python that a distribution Blender is built against.
SYSTEM_BIN = {"linux": "/usr/bin", "freebsd": "/usr/local/bin", "openbsd": "/usr/local/bin", "netbsd": "/usr/pkg/bin"}


def launch(filename: str) -> None:
    window = None if filename else find_window()
    # Only the explicit CLI launch needs to pass its session to child cores.
    os.environ.update(session_of(window[0]) if window else start_window(filename))


def find_window() -> tuple[Path, str] | None:
    """The open Blender window to work in and its file; one with a saved file wins, then the newest."""
    live = []
    for folder in windows_root().glob("*"):
        if is_live(folder):
            opened = (folder / "file").read_text(encoding="utf-8")
            live.append((bool(opened), (folder / "ready").stat().st_mtime, folder, opened))
        elif (folder / "ready").is_file():
            shutil.rmtree(folder)
    if not live:
        return None
    best = max(live)
    return best[2], best[3]


def session_of(folder: Path) -> dict[str, str]:
    return {SESSION: str(folder), KEY: (folder / "key").read_text(encoding="ascii")}


def windows_root() -> Path:
    return config_dir() / "blender"


def is_live(folder: Path) -> bool:
    if not (folder / "ready").is_file():
        return False
    try:
        handle = (folder / "lock").open("r+b")
    except FileNotFoundError:
        return False
    with handle:
        return _held_elsewhere(handle)


def _held_elsewhere(handle: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def find_blender() -> str | None:
    found = os.environ.get("KVIST_BLENDER") or shutil.which("blender")
    if found:
        return found
    if sys.platform == "darwin":
        return "/Applications/Blender.app/Contents/MacOS/Blender"
    if sys.platform == "win32":
        return _installed_on_windows()
    return None


def _installed_on_windows() -> str | None:
    # The Windows installer leaves Blender off PATH, one folder per release.
    root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Blender Foundation"
    releases = []
    for binary in root.glob("Blender */blender.exe"):
        version = binary.parent.name.removeprefix("Blender ").split(".")
        if all(part.isdigit() for part in version):
            releases.append((tuple(map(int, version)), str(binary)))
    return max(releases)[1] if releases else None


def start_window(filename: str = "") -> dict[str, str]:
    binary = find_blender()
    if not binary:
        raise ValueError("Set KVIST_BLENDER to the Blender executable. / Укажи путь к Blender в KVIST_BLENDER.")
    command = [binary, "--disable-autoexec"]
    if filename:
        source = Path(filename).expanduser().resolve()
        if not source.is_file() or source.suffix.lower() != ".blend":
            raise ValueError(f"Expected a .blend file / Нужен файл .blend — {source}")
        command.append(str(source))
    bridge = Path(__file__).with_name("bridge.py")
    if not bridge.is_file():
        raise FileNotFoundError(f"Missing Blender bridge / Нет скрипта моста Blender — {bridge}")
    command.extend(["--python-exit-code", "1", "--python", str(bridge)])
    root = windows_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=root))
    session = {SESSION: str(folder), KEY: secrets.token_hex(32)}
    env = {**os.environ, **session}
    system_bin = next((path for name, path in SYSTEM_BIN.items() if sys.platform.startswith(name)), None)
    if system_bin:
        # A distro Blender finds its Python's standard library through the first
        # python3.x on PATH; a uv or hand-built Python there crashes it.
        env["PATH"] = os.pathsep.join([system_bin, env.get("PATH", os.defpath)])
    if getattr(sys, "frozen", False):
        # Nested cores can inherit another PyInstaller build in the original path.
        original = env.pop("LD_LIBRARY_PATH_ORIG", "")
        paths = [path for path in original.split(os.pathsep)
                 if path and Path(path).name != "_internal" and not Path(path).name.startswith("_MEI")]
        if paths:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
        else:
            env.pop("LD_LIBRARY_PATH", None)
    try:
        process = _start_bridge(command, env)
    except (OSError, RuntimeError):
        shutil.rmtree(folder)
        raise
    # Reaps the window if it closes while this terminal is still running.
    threading.Thread(target=process.wait, name="kvist-blender", daemon=True).start()
    return session


def _detached() -> dict:
    # Ctrl-C in the terminal must not take the person's unsaved scene with it.
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _start_bridge(command: list[str], env: dict[str, str]) -> subprocess.Popen:
    # Keep stdout off the JSON protocol. A pipe could fill while Blender loads.
    # Outside the session folder: Windows cannot remove a folder with a file Blender still holds.
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, **_detached())
        deadline = time.monotonic() + 45
        ready = Path(env[SESSION]) / "ready"
        while not ready.is_file():
            code = process.poll()
            if code is not None or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        else:
            return process
        log.seek(max(0, log.seek(0, os.SEEK_END) - 4096))
        tail = log.read(4096).decode("utf-8", "replace").strip().replace(env[KEY], "[redacted]")
    status = f"exit {code}" if code is not None else "timeout 45s"
    raise RuntimeError("Blender bridge failed / Не удалось запустить мост Blender — "
                       f"{status} {sanitize_display_text(tail)[-900:]}")


def live_server(session: dict[str, str] | None = None) -> ServerConfig:
    return ServerConfig(
        name="blender_live", command=[*local_core_command(), "--blender-mcp"],
        env=session or {SESSION: os.environ[SESSION], KEY: os.environ[KEY]},
        sandbox="none", network=False, workspace="write",
        readonly_tools=frozenset({"scene", "object_info", "face_info", "viewport"}),
        review_changes=True,
        description="Live Blender window. Attach the blender skill too. Python runs with your user rights. "
                    "Окно Blender. Python работает с твоими правами.",
    )
