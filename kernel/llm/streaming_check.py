# -*- coding: utf-8 -*-
"""Whether a provider streams, learned from one simple answer and remembered.

There is no list of providers that stream: any of them is asked the same short
question over a stream, and one that answers streams from then on. A failed
stream counts against the provider only when the same question without a stream
is answered; otherwise the network, the key or the model is to blame.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kernel.config.user_config import get_custom_provider_by_name, get_user_config_path
from kernel.llm.llm_clients import (
    OMNIROUTE_PROVIDER,
    OMNIROUTE_STREAM_ENV,
    extract_custom_provider_name,
    is_custom_provider,
    normalize_provider,
)
from kernel.session.durable_json import JsonStorageError, read_json_object, update_json_object

# A provider that did not stream may have learned to; one that did is not asked again.
RECHECK_AFTER = 24 * 60 * 60

QUESTION = [{"role": "user", "content": "Reply with the single word: ok"}]

_log = logging.getLogger(__name__)


def _location() -> tuple[Path, Path]:
    config_dir = get_user_config_path().parent
    return config_dir / "cache" / "streaming.json", config_dir


def _custom_config(provider: str) -> dict[str, Any]:
    if not is_custom_provider(provider):
        return {}
    return get_custom_provider_by_name(extract_custom_provider_name(provider)) or {}


def _key(provider: str) -> str:
    # An endpoint moved to another address answers for itself.
    address = _custom_config(provider).get("base_url")
    return f"{provider}@{address}" if address else provider


def _entry(provider: str) -> dict[str, Any]:
    path, boundary = _location()
    try:
        entry = read_json_object(path, boundary=boundary).get(_key(provider))
    except (JsonStorageError, OSError) as error:
        _log.debug("streaming verdicts unreadable: %s", type(error).__name__)
        return {}
    return entry if isinstance(entry, dict) and isinstance(entry.get("works"), bool) else {}


def verdict(provider: str) -> bool | None:
    """Whether to stream; None when nobody has asked this provider yet. The person's own choice comes first."""
    provider = normalize_provider(provider)
    host_choice = os.environ.get(OMNIROUTE_STREAM_ENV, "").strip().casefold()
    if provider == OMNIROUTE_PROVIDER and host_choice:
        return host_choice in ("1", "true", "yes")
    entry = _entry(provider)
    if entry.get("chosen"):
        return entry["works"]
    # Only "true" is a choice there: "false" was also what nobody's answer was saved as.
    if _custom_config(provider).get("streaming"):
        return True
    return entry.get("works")


def recheck_due(provider: str) -> bool:
    entry = _entry(normalize_provider(provider))
    if not entry or entry["works"] or entry.get("chosen"):
        return False
    checked_at = entry.get("checked_at")
    return not isinstance(checked_at, (int, float)) or time.time() - checked_at >= RECHECK_AFTER


def remember(provider: str, works: bool, *, chosen: bool = False) -> None:
    """Keep the verdict; ``chosen`` marks the person's own word, which no check overrides."""
    path, boundary = _location()
    key = _key(normalize_provider(provider))
    boundary.mkdir(mode=0o700, parents=True, exist_ok=True)

    def put(current: dict) -> dict:
        current[key] = {"works": works, "chosen": chosen, "checked_at": time.time()}
        return current

    update_json_object(path, put, boundary=boundary)


def check(ask: Callable[[bool], Any]) -> bool:
    """``ask(stream)`` sends ``QUESTION``. Raises what the plain request raised when neither got an answer."""
    if _streams(ask):
        return True
    ask(False)
    return False


def learn(provider: str, ask: Callable[[bool], Any]) -> bool:
    works = check(ask)
    try:
        remember(provider, works)
    except (JsonStorageError, OSError) as error:
        _log.debug("streaming verdict not saved: %s", type(error).__name__)
    return works


def _streams(ask: Callable[[bool], Any]) -> bool:
    try:
        response = ask(True)
        if getattr(response, "choices", None) is not None:
            return False  # a whole answer in reply to a request for a stream
        try:
            # Read to the end: a stream that breaks halfway does not work.
            return any([_has_words(chunk) for chunk in response])
        finally:
            close = getattr(response, "close", None)
            if close is not None:
                close()
    except Exception as error:  # every client raises its own types; the plain request tells what it meant
        _log.debug("streamed question failed: %s", type(error).__name__)
        return False


def _has_words(chunk: Any) -> bool:
    choices = getattr(chunk, "choices", None)
    delta = getattr(choices[0], "delta", None) if choices else None
    return any(getattr(delta, name, None) for name in ("content", "reasoning_content", "reasoning"))
