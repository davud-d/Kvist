# -*- coding: utf-8 -*-
"""Guards against misuse of the model gateway: shared keys, resale, floods, the global spend cap."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .llm_auth import Caller
from .llm_catalog import ModelSpec


def admit(db: Session, settings: Settings, caller: Caller, spec: ModelSpec, prefix_hash: str, client_ip: str,
          now: datetime) -> ApiError | None:
    """An error to refuse the call with, or None (placeholder: admits everything)."""
    # Target: global hourly spend cap, per-key address spread, repeated-prefix (resale) detection, key freezing.
    return None


def enter(caller: Caller, plan_id: str) -> bool:
    """Take an in-flight slot (placeholder: always granted)."""
    # Target: False = refuse with 429 when the caller already has the plan's number of calls in flight.
    return True


def leave(caller: Caller) -> None:
    """Give the in-flight slot back (placeholder: nothing)."""
