# -*- coding: utf-8 -*-
"""Live Blender session shared by a terminal and the cores it starts."""
from __future__ import annotations

import atexit
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from kernel.launcher import local_core_command
from kernel.plugins.mcp import ServerConfig
from kernel.plugins.paths import config_dir

SESSION = "KVIST_BLENDER_SESSION"
KEY = "KVIST_BLENDER_SECRET"


def launch(filename: str) -> None:
    # Only the explicit CLI launch needs to pass its session to child cores.
    os.environ.update(start_window(filename))


def start_window(filename: str = "") -> dict[str, str]:
    binary = os.environ.get("KVIST_BLENDER") or shutil.which("blender")
    if not binary and sys.platform == "darwin":
        binary = "/Applications/Blender.app/Contents/MacOS/Blender"
    if not binary:
        raise ValueError("Set KVIST_BLENDER to the Blender executable. / Укажи путь к Blender в KVIST_BLENDER.")
    command = [binary, "--disable-autoexec"]
    if filename:
        source = Path(filename).expanduser().resolve()
        if not source.is_file() or source.suffix.lower() != ".blend":
            raise ValueError(f"Expected a .blend file / Нужен файл .blend — {source}")
        command.append(str(source))
    command.extend(["--python-exit-code", "1", "--python", str(Path(__file__).with_name("bridge.py"))])
    root = config_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="blender-", dir=root))
    atexit.register(shutil.rmtree, folder)
    session = {SESSION: str(folder), KEY: secrets.token_hex(32)}
    env = {**os.environ, **session}
    if getattr(sys, "frozen", False):
        env["LD_LIBRARY_PATH"] = env.get("LD_LIBRARY_PATH_ORIG", "")
    # The person's unsaved scene should survive Ctrl-C and the end of a task.
    process = subprocess.Popen(command, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 45
    while not (folder / "ready").exists():
        if process.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("Blender did not start the bridge. / Blender не запустил мост Kvist.")
        time.sleep(0.1)

    def watch_window():
        process.wait()
        (folder / "ready").unlink(missing_ok=True)

    threading.Thread(target=watch_window, name="kvist-blender", daemon=True).start()
    return session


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
