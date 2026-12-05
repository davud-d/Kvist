# -*- coding: utf-8 -*-
"""The prompt's git facts, read ahead of the request so that it rarely waits for the disk."""
from __future__ import annotations

import threading
from typing import Callable

from kernel.sandbox.terminal_types import TerminalError

# A request sent before the read ahead is done waits this long for it, and no longer.
GIT_FACTS_WAIT_SECONDS = 1.5


class GitFacts:
    """Reading them runs git inside the sandbox, whose secret mask walks the whole workspace first:
    seconds on a large tree, minutes when a hard disk or a flash drive has not cached it. So they are
    read while the person reads and types: at start and after each turn."""

    def __init__(self, read: Callable[[], tuple[str, str] | None]) -> None:
        self._read = read
        self._lock = threading.Lock()
        # The read no request has taken yet, or the unfinished one.
        self._pending: threading.Event | None = None
        self._latest: tuple[str, str] = ("", "")

    def prefetch(self) -> None:
        """Start a read for the next request."""
        with self._lock:
            # One read at a time: a second walk of a slow disk would only slow the first.
            if self._pending is None or self._pending.is_set():
                self._start()

    def current(self, wait: float = GIT_FACTS_WAIT_SECONDS) -> tuple[str, str]:
        """(header, details): the read ahead, or one made now when it finishes within ``wait``;
        facts that are not from this moment say so."""
        with self._lock:
            ahead = self._pending
            # Asked before a read is started here: a quick one may be done by the next line.
            read_before = ahead is not None and ahead.is_set()
            done = ahead or self._start()
        finished = done.wait(wait)
        with self._lock:
            if finished and self._pending is done:
                self._pending = None
        header, details = self._latest
        if header and not finished:
            header += "; as read at an earlier request"
        elif header and read_before:
            header += "; as read before this request"
        return header, details

    def _start(self) -> threading.Event:
        done = self._pending = threading.Event()
        # A daemon, so that leaving Kvist never waits for the walk.
        threading.Thread(target=self._refresh, args=(done,), name="kvist-git-facts", daemon=True).start()
        return done

    def _refresh(self, done: threading.Event) -> None:
        try:
            self._latest = self._read() or ("", "")
        except (TerminalError, OSError, ValueError):
            # Optional facts: the model can still run git itself, and sees the error there.
            self._latest = ("", "")
        finally:
            done.set()
