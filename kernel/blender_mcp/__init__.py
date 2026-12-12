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
from kernel.sandbox.redaction import sanitize_display_text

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
    bridge = Path(__file__).with_name("bridge.py")
    if not bridge.is_file():
        raise FileNotFoundError(f"Missing Blender bridge / Нет скрипта моста Blender — {bridge}")
    command.extend(["--python-exit-code", "1", "--python", str(bridge)])
    root = config_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="blender-", dir=root))
    atexit.register(shutil.rmtree, folder)
    session = {SESSION: str(folder), KEY: secrets.token_hex(32)}
    env = {**os.environ, **session}
    if sys.platform.startswith("linux"):
        # A distro Blender finds its Python's standard library through the first
        # python3.x on PATH; a uv or /usr/local build there crashes it.
        env["PATH"] = os.pathsep.join(["/usr/bin", env.get("PATH", os.defpath)])
    if getattr(sys, "frozen", False):
        # Nested cores can inherit another PyInstaller build in the original path.
        original = env.pop("LD_LIBRARY_PATH_ORIG", "")
        paths = [path for path in original.split(os.pathsep)
                 if path and Path(path).name != "_internal" and not Path(path).name.startswith("_MEI")]
        if paths:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
        else:
            env.pop("LD_LIBRARY_PATH", None)
    process = _start_bridge(command, env, folder)

    def watch_window():
        process.wait()
        (folder / "ready").unlink(missing_ok=True)

    threading.Thread(target=watch_window, name="kvist-blender", daemon=True).start()
    return session


def _start_bridge(command: list[str], env: dict[str, str], folder: Path) -> subprocess.Popen:
    # Keep stdout off the JSON protocol. A pipe could fill while Blender loads.
    with tempfile.TemporaryFile(dir=folder) as log:
        process = subprocess.Popen(command, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 45
        while not (folder / "ready").is_file():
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
