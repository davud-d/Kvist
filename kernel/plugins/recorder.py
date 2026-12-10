# -*- coding: utf-8 -*-
"""Video of a skill's virtual screen, made by ``kvist-rec`` (``kernel/recorder-rs``).

The core runs the recorder, not the skill: the sandbox sees the project read-only, and the framebuffer the
recorder reads is already in a directory the core owns. The video grows in a hidden ``.part`` file beside the
target and takes its name only when it is complete.
"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

RECORDER_ENV = "KVIST_REC_BIN"
# PyInstaller unpacks the program at its checkout path (kvist.spec), so one path serves both.
_APP_ROOT = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent.parent.parent)
_BUILD = _APP_ROOT / "kernel" / "recorder-rs" / "target" / "release" / "kvist-rec"
START_TIMEOUT = 10.0
# Finishing writes the index of up to an hour of frames to what may be a slow disk.
STOP_TIMEOUT = 30.0


class RecorderError(RuntimeError):
    pass


def find_recorder() -> str | None:
    """The recorder that came with this core, never one found on PATH. ``KVIST_REC_BIN`` names another."""
    candidate = os.environ.get(RECORDER_ENV) or str(_BUILD)
    return candidate if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else None


class Recording:
    """One running recorder. ``stop`` may be called more than once and from the cleanup thread."""

    def __init__(self, binary: str, screen_dir: Path, target: Path, *, fps: int) -> None:
        self.target = target
        self.fps = fps
        self.started_at = time.time()
        self._part = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.part")
        self._lock = threading.Lock()
        self._result: dict[str, Any] | None = None
        # Its own session: Ctrl+C in the terminal must not kill it before it writes the index.
        self._process = subprocess.Popen(
            [binary, "--frames", str(screen_dir / "Xvfb_screen0"), "--cursor", str(screen_dir / "cursor.json"),
             "--out", str(self._part), "--fps", str(fps)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        assert self._process.stdout is not None
        ready, _, _ = select.select([self._process.stdout], [], [], START_TIMEOUT)
        first = _message(self._process.stdout.readline()) if ready else {}
        if not first.get("recording"):
            self._process.kill()
            self._process.communicate()
            self._part.unlink(missing_ok=True)
            raise RecorderError(f"the recorder did not start: {first.get('error') or 'no answer'}")
        self.width, self.height = first["width"], first["height"]

    def stop(self) -> dict[str, Any]:
        """Finish the file and give it its name; returns the recorder's summary."""
        with self._lock:
            if self._result is None:
                self._result = self._finish()
            return self._result

    def _finish(self) -> dict[str, Any]:
        try:
            output, _ = self._process.communicate(input=b"\n", timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.communicate()
            raise RecorderError(f"the recorder did not finish in {STOP_TIMEOUT:.0f} s; "
                                f"the unfinished data is in {self._part.name}") from None
        lines = output.splitlines()
        summary = _message(lines[-1]) if lines else {}
        if not summary.pop("done", False):
            self._part.unlink(missing_ok=True)
            raise RecorderError(f"the recording failed: {summary.get('error') or 'the recorder stopped early'}")
        if self.target.exists():
            raise RecorderError(f"{self.target.name} appeared while recording; the video is kept as {self._part.name}")
        self._part.rename(self.target)
        return summary


def _message(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
