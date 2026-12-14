# -*- coding: utf-8 -*-
"""How to talk to a provider and model, remembered across launches.

Learning which API a provider takes and whether a model calls tools natively
costs a few model round trips that sat before the first answer of every launch. The
provider's answer rarely changes, so it is kept beside the config and used at
once; one older than ``STALE_AFTER`` is still used while it is asked again in
the background.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from kernel.config.user_config import get_user_config_path
from kernel.session.durable_json import read_json_object, update_json_object

STALE_AFTER = 24 * 60 * 60
# Raised when the probe starts asking more: an older "supported" was not checked for it.
PROBE_VERSION = 3


@dataclass(frozen=True, slots=True)
class RememberedVerdict:
    supported: bool
    reason: str
    stale: bool
    protocol: str = "chat"


def _location() -> tuple[Path, Path]:
    config_dir = get_user_config_path().parent
    return config_dir / "cache" / "native-tools.json", config_dir


def _key(provider: str, model: str, endpoint: str) -> str:
    # The endpoint is part of it: a gateway moved to another address answers for itself.
    return f"{provider}/{model}@{endpoint}" if endpoint else f"{provider}/{model}"


def recall(provider: str, model: str, endpoint: str = "") -> RememberedVerdict | None:
    path, boundary = _location()
    entry = read_json_object(path, boundary=boundary).get(_key(provider, model, endpoint))
    if not isinstance(entry, dict) or entry.get("probe") != PROBE_VERSION or not isinstance(entry.get("supported"), bool):
        return None
    checked_at = entry.get("checked_at")
    age = time.time() - checked_at if isinstance(checked_at, (int, float)) else STALE_AFTER
    return RememberedVerdict(entry["supported"], str(entry.get("reason", "")), age >= STALE_AFTER,
                             str(entry.get("protocol", "chat")))


def remember(
    provider: str, model: str, supported: bool, reason: str, protocol: str = "chat", endpoint: str = ""
) -> None:
    path, boundary = _location()
    entry = {"supported": supported, "reason": reason, "checked_at": time.time(), "probe": PROBE_VERSION,
             "protocol": protocol}

    def put(current: dict) -> dict:
        current[_key(provider, model, endpoint)] = entry
        return current

    update_json_object(path, put, boundary=boundary)
