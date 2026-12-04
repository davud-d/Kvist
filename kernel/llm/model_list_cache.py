# -*- coding: utf-8 -*-
"""A provider's model list, kept so that nothing the person waits for waits for ``/models``.

A start or a switch of provider or model used to ask the provider first, which
cost a network round trip every time (and on every switch for ChatGPT). Now the
last answer is used at once and asked again in the background: stale for one
call at worst, which only matters in the rare minute a provider retires a model.
The first time a key is seen there is nothing to use, and the caller waits.

Lists are kept in memory and in ``model-lists.json`` beside the user config,
under a hash of the endpoint and key, so another key never reads this one's list.
Nothing is written for a provider lent by another computer (``kernel/ssh``).
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kernel.llm import model_facts

# How long a list fetched by this process is taken as current.
TTL_SECONDS = 300.0
_FILENAME = "model-lists.json"
# One entry per endpoint and key ever used; old keys fall off the end.
_KEPT_ENTRIES = 32

_log = logging.getLogger(__name__)


@dataclass(slots=True)
class _Entry:
    models: tuple[str, ...]
    # Monotonic time of the fetch; None for a list read from disk, which another process made.
    fetched_at: float | None = None


@dataclass(slots=True)
class _State:
    entries: dict[str, _Entry] = field(default_factory=dict)
    refreshing: dict[str, threading.Thread] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_STATE = _State()

# Asks the provider: the sorted model ids, or a RuntimeError saying why there are none.
Fetch = Callable[[], "list[str]"]
# Told the old and the new list after a background refresh changed it.
OnChange = Callable[["list[str]", "list[str]"], None]


def get(provider: str, key: str, fetch: Fetch, *, force_refresh: bool = False, on_change: OnChange | None = None) -> list[str]:
    """The model list for ``key``: the kept one at once, or ``fetch`` when there is none."""
    if force_refresh:
        return _fetch_and_keep(provider, key, fetch)
    with _STATE.lock:
        entry = _STATE.entries.get(key)
    if entry is None:
        entry = _read(provider, key)
    if entry is None:
        return _fetch_and_keep(provider, key, fetch)
    if entry.fetched_at is None or time.monotonic() - entry.fetched_at >= TTL_SECONDS:
        _refresh_in_background(provider, key, fetch, entry.models, on_change)
    return list(entry.models)


def wait_for_refreshes(timeout: float = 10.0) -> None:
    """Block until the background refreshes under way are done (tests)."""
    with _STATE.lock:
        running = list(_STATE.refreshing.values())
    for thread in running:
        thread.join(timeout)


def forget_memory() -> None:
    """Drop what this process holds; the file stays."""
    wait_for_refreshes()
    with _STATE.lock:
        _STATE.entries.clear()


def _fetch_and_keep(provider: str, key: str, fetch: Fetch) -> list[str]:
    models = fetch()
    with _STATE.lock:
        _STATE.entries[key] = _Entry(tuple(models), time.monotonic())
    _write(provider, key, models)
    return list(models)


def _refresh_in_background(provider: str, key: str, fetch: Fetch, old: tuple[str, ...], on_change: OnChange | None) -> None:
    def refresh() -> None:
        try:
            new = _fetch_and_keep(provider, key, fetch)
            if on_change is not None and set(new) != set(old):
                on_change(list(old), new)
        except (RuntimeError, OSError) as error:
            # The kept list stays in use; a provider that is really gone fails the request itself.
            _log.debug("model list refresh failed for %s: %s", provider, error)
        finally:
            with _STATE.lock:
                _STATE.refreshing.pop(key, None)

    with _STATE.lock:
        if key in _STATE.refreshing:
            return
        thread = threading.Thread(target=refresh, name="kvist-model-list", daemon=True)
        _STATE.refreshing[key] = thread
    thread.start()


def _location() -> tuple[Path, Path] | None:
    from kernel.config import user_config

    if user_config.provider_is_held_in_memory():
        return None
    return user_config.beside_user_config(_FILENAME)


def _read(provider: str, key: str) -> _Entry | None:
    from kernel.session.durable_json import JsonStorageError, read_json_object

    try:
        location = _location()
        if location is None:
            return None
        stored = read_json_object(location[0], boundary=location[1], empty_as_missing=True).get(key)
    except (JsonStorageError, RuntimeError, OSError) as error:
        _log.debug("model list cache is unreadable: %s", error)
        return None
    if not isinstance(stored, dict) or not isinstance(stored.get("models"), list):
        return None
    entry = _Entry(tuple(item for item in stored["models"] if isinstance(item, str)))
    model_facts.restore(provider, stored.get("facts"))
    with _STATE.lock:
        _STATE.entries[key] = entry
    return entry


def _write(provider: str, key: str, models: list[str]) -> None:
    from kernel.session.durable_json import JsonStorageError, update_json_object

    record = {"models": list(models), "facts": model_facts.snapshot(provider, models), "saved_at": time.time()}

    def keep(stored: dict[str, Any]) -> dict[str, Any]:
        stored[key] = record
        newest = sorted(stored.items(), key=lambda item: item[1].get("saved_at", 0), reverse=True)
        return dict(newest[:_KEPT_ENTRIES])

    try:
        location = _location()
        if location is None:
            return
        update_json_object(location[0], keep, boundary=location[1], empty_as_missing=True, backup_existing=False)
    except (JsonStorageError, RuntimeError, OSError) as error:
        # A cache that cannot be written costs only a request next time.
        _log.debug("model list cache was not saved: %s", error)
