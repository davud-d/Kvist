# -*- coding: utf-8 -*-
"""Shows a growing stream at a steady rate, not once per fragment.

A fast provider sends a thousand fragments a second and each one used to be redacted, diffed and written to
the frontend whole. Nobody reads at that rate: a screen takes a few dozen updates a second. A change is shown
at once when the last show is old enough, and otherwise held and shown when it is due, by the next fragment or
by the stream's idle tick, so a pause in the stream never leaves the end of a sentence unseen.
"""
from __future__ import annotations

import time
from collections.abc import Callable

# Eight milliseconds is 125 updates a second: past what any frontend draws, short of what a person could notice.
INTERVAL_SECONDS = 0.008


class Paced:
    __slots__ = ("_show", "_interval", "_last", "_held")

    def __init__(self, show: Callable[[], None], interval: float = INTERVAL_SECONDS) -> None:
        self._show = show
        self._interval = interval
        self._last = float("-inf")
        self._held = False

    def changed(self) -> None:
        """The stream grew: show it now, or when it is due."""
        if time.monotonic() - self._last >= self._interval:
            self._fire()
        else:
            self._held = True

    def tick(self) -> None:
        """Show a held change that has come due."""
        if self._held and time.monotonic() - self._last >= self._interval:
            self._fire()

    def settle(self) -> None:
        """Whatever was held has been shown some other way."""
        self._held = False

    def due_in(self) -> float | None:
        """Seconds until the held change is due; None when nothing is held."""
        if not self._held:
            return None
        return max(0.0, self._last + self._interval - time.monotonic())

    def _fire(self) -> None:
        self._held = False
        self._last = time.monotonic()
        self._show()


def soonest(*pacers: Paced) -> Callable[[], float | None]:
    """The ``due_in`` of several pacers: the shortest wait among those holding something."""

    def due_in() -> float | None:
        waits = [wait for wait in (pacer.due_in() for pacer in pacers) if wait is not None]
        return min(waits) if waits else None

    return due_in
