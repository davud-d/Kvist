# -*- coding: utf-8 -*-
"""What the session did and who allowed it, as the auto-mode classifier reads it.

Without it the classifier knows only the agent's own account of its steps, and once denied a
command because "it has already been done" when nothing of the kind had run.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

# The parts of a record that can be any size; a record too large for the budget is sent without them.
_BULKY = ("arguments", "result")


class PermissionJournal:
    """Records of one session, oldest first, numbered so a reader can tell which are new."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # decisions arrive from the threads of side-by-side commands
        self._session = ""
        self._records: list[tuple[int, dict[str, Any]]] = []
        self._count = 0

    def add(self, session: str, record: dict[str, Any]) -> None:
        with self._lock:
            self._enter(session)
            self._count += 1
            self._records.append((self._count, record))

    def newest(self, session: str, count_tokens: Callable[[str], int], budget: int) -> tuple[tuple[int, str], ...]:
        """The newest records that fit ``budget``, as (number, JSON), oldest first.

        Nothing is cut in the middle: a record either goes whole or says that its arguments and
        result were left out, so which commands ran and who allowed them reaches far back.
        """
        with self._lock:
            self._enter(session)
            records = list(self._records)
        chosen: list[tuple[int, str]] = []
        used = 0
        for number, record in reversed(records):
            text = json.dumps(record, ensure_ascii=False, default=str)
            cost = count_tokens(text)
            if used + cost > budget:
                brief = {key: value for key, value in record.items() if key not in _BULKY}
                text = json.dumps({**brief, "left_out": "too large to repeat here"}, ensure_ascii=False, default=str)
                cost = count_tokens(text)
                if used + cost > budget:
                    break
            used += cost
            chosen.append((number, text))
        return tuple(reversed(chosen))

    def _enter(self, session: str) -> None:
        if session != self._session:
            self._session = session
            self._records = []
