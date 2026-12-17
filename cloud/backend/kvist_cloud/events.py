# -*- coding: utf-8 -*-
"""Task events to the browser: history from task_events, then the live stream, over a WebSocket.

Fan-out is an in-process pub/sub; one server process is the MVP's deployment (ARCHITECTURE.md,
decision 13).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict

from .models import TaskStatus

log = logging.getLogger("kvist_cloud.events")
QUEUE_LIMIT = 2000
# The pieces of a text being written are live only (tasks.PERSISTED keeps its end), so the text so far is held here
# for a browser that joins or comes back in the middle of it.
PIECES = {"stream_chunk": "stream_commit", "reasoning_chunk": "reasoning_commit"}
ENDS = {end: piece for piece, end in PIECES.items()}


class EventHub:
    def __init__(self) -> None:
        self._subscribers: dict[int, set[asyncio.Queue]] = defaultdict(set)
        self._unfinished: dict[int, dict[tuple[str, str], list[str]]] = {}

    def subscribe(self, task_id: int) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_LIMIT)
        self._subscribers[task_id].add(queue)
        return queue

    def unsubscribe(self, task_id: int, queue: asyncio.Queue) -> None:
        subscribers = self._subscribers.get(task_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(task_id, None)

    def unfinished(self, task_id: int) -> list[dict]:
        """The texts being written now, each as one event carrying all of it (no ``append``: it replaces)."""
        return [{"type": piece, "stream_id": stream_id, "text": "".join(parts)}
                for (piece, stream_id), parts in self._unfinished.get(task_id, {}).items()]

    def _follow(self, task_id: int, message: dict) -> None:
        if message["type"] == "task":
            if message["task"]["status"] in (*TaskStatus.FINISHED, TaskStatus.PAUSED):
                self._unfinished.pop(task_id, None)
            return
        if message["type"] != "event":
            return
        event = message["event"]
        kind, stream_id = event.get("type"), str(event.get("stream_id") or "")
        if kind in PIECES:
            parts = self._unfinished.setdefault(task_id, {}).setdefault((kind, stream_id), [])
            if event.get("append") is not True:
                parts.clear()
            parts.append(str(event.get("text") or ""))
        elif kind in ENDS:
            self._unfinished.get(task_id, {}).pop((ENDS[kind], stream_id), None)
        elif kind in ("turn_end", "hello"):
            self._unfinished.pop(task_id, None)

    def publish(self, task_id: int, message: dict) -> None:
        self._follow(task_id, message)
        for queue in list(self._subscribers.get(task_id, ())):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # A browser that stopped reading: drop it; it reloads history on reconnect.
                with contextlib.suppress(asyncio.QueueEmpty):
                    while True:
                        queue.get_nowait()
                queue.put_nowait({"type": "resync"})
