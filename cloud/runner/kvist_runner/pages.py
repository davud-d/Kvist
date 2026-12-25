# -*- coding: utf-8 -*-
"""The order page Kvist serves on this machine, as data for its owner only.

Kvist puts an order together on a small page on a loopback address behind a secret token, and announces it in an
``order_page`` event. The address stays here: the server gets the event without it, shows its own copy of the page and
asks for the data through this machine (``page_call``). Only JSON crosses, never the machine's HTML or script.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
from urllib.parse import urlsplit

from .screens import is_loopback

log = logging.getLogger("kvist_runner.pages")

ACTIONS = frozenset({"pay", "wrong", "close", "address", "quantity", "offer", "suggest", "gone"})
# A change waits for the shop.
TIMEOUT_SECONDS = 30.0
MAX_REPLY_BYTES = 512 * 1024
# A page that is slow to answer must not take every thread the runner has: screen input needs them too.
MAX_CALLS = 4


class PageRelay:
    """Order pages of one task."""

    def __init__(self, task_id: int) -> None:
        self.task_id = task_id
        # page_id -> the page's address, for as long as it is open.
        self._urls: dict[str, str] = {}
        self._slots = asyncio.Semaphore(MAX_CALLS)

    def sanitize(self, event: dict) -> dict:
        """The event as the server may see it: no address, no token, nothing else of the machine's."""
        page_id = str(event.get("page_id") or "")
        url = str(event.get("url") or "")
        state = "closed"
        if event.get("state") != "open":
            self._urls.pop(page_id, None)
        elif page_id and is_loopback(url):
            self._urls[page_id] = url
            state = "open"
        else:
            # Nothing could ever answer for it, so it is not offered.
            log.warning("task %s: order page %s has no loopback address, not relayed", self.task_id, page_id)
            self._urls.pop(page_id, None)
        return {"type": "order_page", "page_id": page_id, "state": state, "url": ""}

    def open_events(self) -> list[dict]:
        """What a server that restarted has forgotten: it keeps the open pages in memory only."""
        return [{"type": "order_page", "page_id": page_id, "state": "open", "url": ""} for page_id in self._urls]

    def stop(self) -> None:
        self._urls.clear()

    async def call(self, page_id: str, name: str, body: object) -> tuple[int, dict | None]:
        """``state``, or one of the page's actions. The page's status and its answer; status 0 when it gave none."""
        url = self._urls.get(page_id)
        if url is None or (name != "state" and name not in ACTIONS):
            return 404, None
        if name != "state" and not isinstance(body, dict):
            return 400, None
        async with self._slots:
            return await asyncio.to_thread(_ask, url, name, None if name == "state" else body)


def _ask(url: str, name: str, body: dict | None) -> tuple[int, dict | None]:
    """One request to the page's own server. ``http.client`` follows no proxy and no redirect."""
    parts = urlsplit(url)
    try:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        # The page's server takes a change only from its own page.
        headers = {} if data is None else {"Content-Type": "application/json", "Origin": f"http://{parts.netloc}"}
        connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=TIMEOUT_SECONDS)
        try:
            connection.request("GET" if data is None else "POST", parts.path + name, data, headers)
            response = connection.getresponse()
            status, reply = response.status, response.read(MAX_REPLY_BYTES + 1)
        finally:
            connection.close()
        if status != 200:
            return status, None
        answer = json.loads(reply) if len(reply) <= MAX_REPLY_BYTES else None
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        log.info("the order page did not answer: %s", type(error).__name__)
        return 0, None
    return (status, answer) if isinstance(answer, dict) else (0, None)
