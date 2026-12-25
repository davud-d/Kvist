# -*- coding: utf-8 -*-
"""The driver of ``pages/webview.py``: a browser the person sees once, for the sign-in, and never again.

It offers what the drivers of ``browser_mcp`` do, as far as a shop needs it. Linux only: the view is the system's WebKit.
"""
from __future__ import annotations

import json
import queue
import shutil
import subprocess
import sys
import threading
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kernel.browser_mcp.drivers import DriverError
from kernel.food.signin import Tab
from kernel.plugins.paths import make_private_data_dir, private_data_dir
from kernel.sandbox.host_programs import host_environment

SYSTEM_PYTHON = Path("/usr/bin/python3")
START_SECONDS = 15.0
PAGE = "page"


class HiddenView:
    def __init__(self, folder: Path, mode: str) -> None:
        self._lock = threading.Lock()
        self._number = 0
        self._answers: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._process = subprocess.Popen(
            [str(SYSTEM_PYTHON), "-I", str(Path(__file__).with_name("pages") / "webview.py"), mode, str(folder)], env=host_environment(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=True)
        threading.Thread(target=self._read, name="kvist-shop-view", daemon=True).start()
        started = self._next(START_SECONDS)
        if not started.get("ready"):
            self.close()
            if started.get("error") == "busy":
                raise DriverError("another Kvist is using this shop now; it is free again when that task ends")
            raise DriverError(f"the hidden browser did not start: {started.get('error', 'no answer')}")

    def _read(self) -> None:
        for line in self._process.stdout:
            self._answers.put(json.loads(line))
        self._answers.put(None)

    def _next(self, timeout: float) -> dict[str, Any]:
        try:
            answer = self._answers.get(timeout=timeout)
        except queue.Empty:
            raise DriverError(f"the hidden browser did not answer in {timeout:.0f} s") from None
        if answer is None:
            self._answers.put(None)  # every later call must see the end too
            raise DriverError("the hidden browser is closed")
        return answer

    def _call(self, timeout: float, **given: Any) -> str:
        with self._lock:
            self._number += 1
            try:
                self._process.stdin.write(json.dumps({"id": self._number, **given}) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError):
                raise DriverError("the hidden browser is closed") from None
            while (answer := self._next(timeout)).get("id") != self._number:
                pass  # the late answer of a call that was given up
        if "error" in answer:
            raise DriverError(f"page script failed: {answer['error'][:500]}")
        return answer["result"]

    def tabs(self) -> list[Any]:
        return [SimpleNamespace(id=PAGE)] if self._process.poll() is None else []

    def navigate(self, _tab: str, url: str) -> None:
        self._call(15.0, url=url)

    def evaluate(self, _tab: str, expression: str, timeout: float = 15.0) -> str:
        return self._call(timeout, expression=expression)

    def close_tab(self, _tab: str) -> None:
        self.close()

    def close(self) -> None:
        if self._process.stdin.closed:
            return
        try:
            self._process.stdin.close()
            self._process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self._process.kill()
            self._process.wait()


@lru_cache(maxsize=None)
def available() -> bool:
    """Whether this computer has the view: GTK 3, WebKitGTK 4.1 and Python's bindings to them."""
    if not sys.platform.startswith("linux") or not SYSTEM_PYTHON.is_file():
        return False
    probe = "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1'); from gi.repository import WebKit2"
    try:
        return subprocess.run([str(SYSTEM_PYTHON), "-I", "-c", probe], env=host_environment(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def open_view(code: str, url: str, mode: str = "hidden") -> Tab:
    """``mode`` "window" puts it on the screen; one profile serves one view at a time."""
    view = HiddenView(make_private_data_dir("marketplace", code), mode)
    view.navigate(PAGE, url)
    return Tab(view, PAGE, own_window=False)


def forget(code: str) -> None:
    """Delete the profile with the sign-in; its view must be closed."""
    shutil.rmtree(private_data_dir("marketplace", code), ignore_errors=True)
