# -*- coding: utf-8 -*-
"""The same stdio-multi transport as the voice screen. No model client here."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path


def core_command():
    root = Path(__file__).resolve().parents[2]
    python = root / ".venv/bin/python"
    command = [
        os.getenv("KVIST_DIVE_PYTHON")
        or (str(python) if python.exists() else sys.executable),
        str(root / "kernel/__main__.py"),
    ]
    if os.getenv("KVIST_CORE_CMD"):
        try:
            command = json.loads(os.environ["KVIST_CORE_CMD"])
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid KVIST_CORE_CMD / Ошибка KVIST_CORE_CMD") from exc
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(x, str) and x for x in command)
        ):
            raise ValueError("Invalid KVIST_CORE_CMD / Ошибка KVIST_CORE_CMD")
    return [
        *command,
        "--workspace",
        str(Path.cwd()),
        "--frontend",
        "stdio-multi",
        "--role",
        "universal",
    ]


class Core:
    def __init__(self, events, writer):
        self.events = events
        self.process = subprocess.Popen(
            core_command(),
            env={**os.environ, "KVIST_DIVE_MODE": "1"},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.writer = os.dup(writer)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for line in self.process.stdout:
                if not line.strip():
                    continue
                event = json.loads(line)
                if not isinstance(event, dict):
                    break
                self.events.put((self, event))
                self.notify()
        except (OSError, ValueError):
            self.events.put(
                (
                    self,
                    {
                        "type": "error",
                        "message": "Invalid Kvist stream / Ошибка потока Kvist",
                    },
                )
            )
        finally:
            self.events.put((self, {"type": "disconnected"}))
            self.notify()
            os.close(self.writer)

    def notify(self):
        try:
            os.write(self.writer, b"x")
        except (BlockingIOError, BrokenPipeError):
            return

    def send(self, **event):
        self.process.stdin.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def close(self):
        try:
            self.send(type="cancel")
        except BrokenPipeError:
            # The peer already exited. Still reap it.
            self.process.poll()
        finally:
            threading.Thread(target=self.reap, daemon=True).start()

    def reap(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            self.process.poll()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait()
        self.process.stdout.close()
