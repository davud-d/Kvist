# -*- coding: utf-8 -*-
"""The prompt's git facts, read in the background so a request does not wait for the disk."""
from __future__ import annotations

import threading
from typing import Callable

from kernel.sandbox.terminal_types import TerminalError

# Enough for a project the disk cache already holds; past it the request goes without waiting.
GIT_FACTS_WAIT_SECONDS = 0.25


class GitFacts:
    """Reading them runs git inside the sandbox, whose secret mask walks the whole workspace first:
    seconds on a large tree, minutes when a hard disk or a flash drive has not cached it."""

    def __init__(self, read: Callable[[], tuple[str, str] | None]) -> None:
        self._read = read
        self._lock = threading.Lock()
        self._done: threading.Event | None = None
        self._latest: tuple[str, str] = ("", "")

    def current(self, wait: float = GIT_FACTS_WAIT_SECONDS) -> tuple[str, str]:
        """(header, details): fresh when read within ``wait``, else the last ones, marked as old."""
        with self._lock:
            # One read at a time: a second walk of a slow disk would only slow the first.
            if self._done is None or self._done.is_set():
                self._done = threading.Event()
                # A daemon, so that leaving Kvist never waits for the walk.
                threading.Thread(
                    target=self._refresh, args=(self._done,), name="kvist-git-facts", daemon=True
                ).start()
            done = self._done
        if done.wait(wait):
            return self._latest
        header, details = self._latest
        return (f"{header}; as read at an earlier request" if header else ""), details

    def _refresh(self, done: threading.Event) -> None:
        try:
            self._latest = self._read() or ("", "")
        except (TerminalError, OSError, ValueError):
            # Optional facts: the model can still run git itself, and sees the error there.
            self._latest = ("", "")
        finally:
            done.set()
