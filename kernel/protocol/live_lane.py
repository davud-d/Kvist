# -*- coding: utf-8 -*-
"""The side thread that serves commands while a turn runs.

One at a time and in the order they came: quick presses of an effort key must end on the last one, and two
dialogs of two commands must not mix.
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Callable


class LiveLane:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: deque[Callable[[], None]] = deque()
        self._running = False

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._running

    def submit(self, job: Callable[[], None]) -> None:
        """Run ``job`` after the ones before it; the job reports its own failures."""
        with self._lock:
            self._jobs.append(job)
            if self._running:
                return
            self._running = True
        # A daemon: a provider that does not answer must not hold the process at its exit.
        threading.Thread(target=self._work, daemon=True, name="kvist-live-commands").start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._jobs:
                    self._running = False
                    return
                job = self._jobs.popleft()
            job()
