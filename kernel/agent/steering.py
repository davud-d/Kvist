# -*- coding: utf-8 -*-
"""What the person writes while the agent works: it joins the run before its next model request."""
from __future__ import annotations

import re
import threading
from collections import deque

# A line that runs something of its own (``!ls``, ``/council …``, a plugin) or brings pictures is a request for a
# turn, not words for the one that goes on.
_OWN_TURN = re.compile(r"!|/[\w-]+(?:\s|$)|\{\s*\"type\"")


class Steering:
    """Messages between the transport's thread, which brings them, and the run's, which takes them.

    Every message has one end: the run takes it, or the transport gets it back. So a frontend that waits for
    the word on each never sends one twice.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: deque[tuple[str, str]] = deque()

    def offer(self, message_id: str, text: str) -> bool:
        """Keep the message for the run; False when it needs a turn of its own."""
        text = text.strip()
        if not text or _OWN_TURN.match(text):
            return False
        with self._lock:
            self._waiting.append((message_id, text))
        return True

    def withdraw(self, message_id: str) -> bool:
        """The person took the message back; False when the run has it already."""
        with self._lock:
            kept = [entry for entry in self._waiting if entry[0] != message_id]
            found = len(kept) != len(self._waiting)
            self._waiting = deque(kept)
        return found

    def take(self) -> list[tuple[str, str]]:
        """Everything that waits, as (id, text), oldest first."""
        with self._lock:
            taken = list(self._waiting)
            self._waiting.clear()
        return taken
