# -*- coding: utf-8 -*-
"""Reservations and settlement of built-in model calls against the person's hours.

A task on a built-in model pays by the clock (time x k, ledger.py) and, when its real vendor cost outruns what that
time allows, an overage. A personal-key (SDK) call pays its real cost x the SDK penalty. Before any upstream call the
worst case is reserved, so the wallet can never go below zero however many calls run at once.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import ledger
from .db import lock_account, utcnow
from .errors import ApiError
from .llm_auth import Caller
from .llm_catalog import (
    ModelSpec,
    Usage,
    catalog,
    cost_micros,
    micros_for_seconds,
    reservation_micros,
    seconds_for_micros,
)
from .llm_wire import Prepared
from .models import LedgerEntry, LedgerKind, LlmReservation, ModelCall, Subscription, Task

RESERVATION_TTL = timedelta(minutes=15)
# The first minutes of a task (its big first prompt) are absorbed by this much time at k before overage begins.
HEADROOM_SECONDS = 300
NEW_PAYER_WINDOW = timedelta(days=3)
# A new payer may spend at most this share of the period's wallet on built-in models per 24 hours.
NEW_PAYER_DAILY_SHARE = 3


@dataclass(frozen=True, slots=True)
class CallMeta:
    prefix_hash: str
    client_ip: str
    duration_ms: int


def _live(now: datetime):
    return LlmReservation.created_at > now - RESERVATION_TTL


def reserved_seconds(db: Session, user_id: int, now: datetime) -> int:
    """Base seconds held by this person's live reservations."""
    total = db.scalar(select(func.coalesce(func.sum(LlmReservation.seconds), 0)).where(
        LlmReservation.user_id == user_id, _live(now)))
    return int(total or 0)


def _sdk_penalty(caller: Caller) -> int:
    return catalog().sdk_penalty if caller.is_sdk else 1


def _wallet_seconds(db: Session, user_id: int, period_start: datetime) -> int:
    """Plan seconds and purchases of the period: what the new-payer cap is a share of."""
    total = db.scalar(select(func.coalesce(func.sum(LedgerEntry.seconds), 0)).where(
        LedgerEntry.user_id == user_id, LedgerEntry.period_start == period_start,
        LedgerEntry.kind.in_((LedgerKind.GRANT, LedgerKind.PURCHASE))))
    return int(total or 0)


def _first_paid_start(db: Session, user_id: int) -> datetime | None:
    # A trial is not a payment: only a subscription of a plan other than the trial counts.
    return db.scalar(select(func.min(Subscription.created_at)).where(
        Subscription.user_id == user_id, Subscription.plan != "trial"))


def _model_spend_last_day(db: Session, user_id: int, now: datetime) -> int:
    """Base seconds of built-in model spending in the last 24 hours: task time x k, overage and SDK calls."""
    since = now - timedelta(days=1)
    clock = db.scalar(
        select(func.coalesce(func.sum(-LedgerEntry.seconds), 0))
        .join(Task, Task.id == LedgerEntry.task_id)
        .where(LedgerEntry.user_id == user_id, LedgerEntry.kind == LedgerKind.USAGE,
               LedgerEntry.created_at > since, Task.model_id != ""))
    extra = db.scalar(select(func.coalesce(func.sum(-LedgerEntry.seconds), 0)).where(
        LedgerEntry.user_id == user_id, LedgerEntry.created_at > since,
        LedgerEntry.kind.in_((LedgerKind.MODEL_OVERAGE, LedgerKind.SDK))))
    return int(clock or 0) + int(extra or 0)


def _velocity_refusal(db: Session, user_id: int, period_start: datetime, seconds: int,
                      now: datetime) -> ApiError | None:
    started = _first_paid_start(db, user_id)
    if started is None or now >= started + NEW_PAYER_WINDOW:
        return None
    cap = _wallet_seconds(db, user_id, period_start) // NEW_PAYER_DAILY_SHARE
    if _model_spend_last_day(db, user_id, now) + seconds <= cap:
        return None
    return ApiError(402, "new_account_daily_limit",
                    "For the first days of a new subscription the built-in models are limited to a third of your "
                    "hours per day. Try again later, or keep working: the limit lifts by itself.")


def reserve(db: Session, caller: Caller, spec: ModelSpec, prepared: Prepared, now: datetime) -> int | ApiError:
    """Hold the worst-case cost; returns the reservation id, or the refusal."""
    lock_account(db, caller.user_id)
    db.execute(delete(LlmReservation).where(LlmReservation.user_id == caller.user_id,
                                            LlmReservation.created_at <= now - RESERVATION_TTL))
    cat = catalog()
    micros = reservation_micros(spec, prepared.input_estimate, prepared.max_tokens)
    seconds = seconds_for_micros(micros, cat.anchor_usd_per_base_hour) * _sdk_penalty(caller)
    subscription = ledger.current_subscription(db, caller.user_id)
    if subscription is None:
        return ApiError(402, "hours_exhausted", "No active plan with hours left.")
    period_start = subscription.current_period_start
    free = ledger.balance_seconds(db, caller.user_id, period_start) - reserved_seconds(db, caller.user_id, now)
    if free < seconds:
        return ApiError(402, "hours_exhausted", "Not enough hours left for this request.")
    refusal = _velocity_refusal(db, caller.user_id, period_start, seconds, now)
    if refusal is not None:
        return refusal
    row = LlmReservation(user_id=caller.user_id, task_id=caller.task_id, api_key_id=caller.api_key_id,
                         seconds=seconds, created_at=now)
    db.add(row)
    db.flush()
    return row.id


def apply_overage(db: Session, task: Task, now: datetime) -> None:
    """Charge what the task's real vendor cost exceeds its allowance by; never refunds."""
    cat = catalog()
    anchor = cat.anchor_usd_per_base_hour
    charged = ledger.task_used_seconds(db, task.id)
    allowance = micros_for_seconds(charged + task.model_coef * HEADROOM_SECONDS, anchor)
    excess = max(0, task.llm_cost_micros - allowance)
    plain = min(excess, int((cat.overage_plain_ratio - 1) * allowance))
    penal = excess - plain
    target = seconds_for_micros(plain, anchor) + cat.sdk_penalty * seconds_for_micros(penal, anchor)
    delta = target - task.llm_overage_seconds
    if delta <= 0:
        return
    subscription = ledger.current_subscription(db, task.user_id)
    if subscription is None:
        return
    db.add(LedgerEntry(user_id=task.user_id, period_start=subscription.current_period_start,
                       kind=LedgerKind.MODEL_OVERAGE, seconds=-delta, task_id=task.id,
                       reason="Model cost above the task's allowance", created_at=now))
    task.llm_overage_seconds += delta


def settle(db: Session, reservation_id: int, caller: Caller, spec: ModelSpec, usage: Usage | None, status: str,
           meta: CallMeta) -> None:
    """Close a reservation and record the call; a second settle of the same id does nothing."""
    reservation = db.get(LlmReservation, reservation_id)
    if reservation is None:
        return
    lock_account(db, caller.user_id)
    anchor = catalog().anchor_usd_per_base_hour
    penalty = _sdk_penalty(caller)
    held = reservation.seconds
    db.delete(reservation)
    # No final usage (the stream was cut): the whole reservation is the price.
    cost = cost_micros(spec, usage) if usage is not None else micros_for_seconds(held // penalty, anchor)
    used = usage or Usage()
    now = utcnow()
    charged = 0
    task = db.get(Task, caller.task_id) if caller.task_id is not None else None
    if task is not None:
        task.llm_cost_micros += cost
        apply_overage(db, task, now)
    elif caller.is_sdk:
        charged = _charge_sdk(db, caller, cost, held if usage is None else None, now)
    db.add(ModelCall(
        user_id=caller.user_id, task_id=caller.task_id, api_key_id=caller.api_key_id, model_id=spec.id,
        vendor=spec.vendor, input_tokens=used.input_tokens, cache_read_tokens=used.cache_read_tokens,
        cache_write_tokens=used.cache_write_tokens, output_tokens=used.output_tokens, cost_micros=cost,
        charged_seconds=charged, status=status, prefix_hash=meta.prefix_hash,
        client_ip=meta.client_ip if caller.is_sdk else "", duration_ms=meta.duration_ms, created_at=now))
    db.flush()


def _charge_sdk(db: Session, caller: Caller, cost: int, whole_reservation: int | None, now: datetime) -> int:
    """A personal-key call: its cost in base seconds x the penalty, capped at what is left (never below zero)."""
    cat = catalog()
    seconds = whole_reservation
    if seconds is None:
        seconds = seconds_for_micros(cost, cat.anchor_usd_per_base_hour) * cat.sdk_penalty
    subscription = ledger.current_subscription(db, caller.user_id)
    if subscription is None:
        return 0
    seconds = max(0, min(seconds, ledger.balance_seconds(db, caller.user_id, subscription.current_period_start)))
    if seconds == 0:
        return 0
    db.add(LedgerEntry(user_id=caller.user_id, period_start=subscription.current_period_start, kind=LedgerKind.SDK,
                       seconds=-seconds, reason="API call", created_at=now))
    return seconds
