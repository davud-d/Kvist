# -*- coding: utf-8 -*-
"""Reservations and settlement of built-in model calls against the person's hours."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from .errors import ApiError
from .llm_auth import Caller
from .llm_catalog import ModelSpec, Usage, cost_micros
from .llm_wire import Prepared
from .models import LlmReservation, ModelCall


@dataclass(frozen=True, slots=True)
class CallMeta:
    prefix_hash: str
    client_ip: str
    duration_ms: int


def reserve(db: Session, caller: Caller, spec: ModelSpec, prepared: Prepared, now: datetime) -> int | ApiError:
    """Hold the worst-case cost; returns the reservation id (placeholder: a row without any check)."""
    # Target: lock the account (db.lock_account); refuse 402 hours_exhausted if balance - active reservations <
    # reservation (x sdk_penalty for SDK); apply the new-payer velocity cap.
    row = LlmReservation(user_id=caller.user_id, task_id=caller.task_id, api_key_id=caller.api_key_id, seconds=0,
                         created_at=now)
    db.add(row)
    db.flush()
    return row.id


def settle(db: Session, reservation_id: int, caller: Caller, spec: ModelSpec, usage: Usage | None, status: str,
           meta: CallMeta) -> None:
    """Close a reservation and record the call (placeholder: writes the model_calls row only)."""
    # Target: delete the reservation; task call -> tasks.llm_cost_micros += cost; SDK call -> ledger row kind SDK
    # (-seconds x3); usage None -> charge the whole reservation.
    reservation = db.get(LlmReservation, reservation_id)
    if reservation is not None:
        db.delete(reservation)
    used = usage or Usage()
    db.add(ModelCall(
        user_id=caller.user_id, task_id=caller.task_id, api_key_id=caller.api_key_id, model_id=spec.id,
        vendor=spec.vendor, input_tokens=used.input_tokens, cache_read_tokens=used.cache_read_tokens,
        cache_write_tokens=used.cache_write_tokens, output_tokens=used.output_tokens,
        cost_micros=cost_micros(spec, used), status=status, prefix_hash=meta.prefix_hash,
        client_ip=meta.client_ip if caller.is_sdk else "", duration_ms=meta.duration_ms,
    ))
    db.flush()


def reserved_seconds(db: Session, user_id: int, now: datetime) -> int:
    """Base seconds held by this person's live reservations (placeholder: 0)."""
    # Target: sum of seconds over rows younger than 15 minutes; older rows are dead and cleaned.
    return 0
