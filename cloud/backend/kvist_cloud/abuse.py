# -*- coding: utf-8 -*-
"""Guards against misuse of the model gateway: shared keys, resale, floods, the global spend cap."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import ledger
from .config import Settings
from .errors import ApiError
from .llm_auth import Caller
from .llm_catalog import ModelSpec
from .models import ApiKey, ModelCall, Task

log = logging.getLogger("kvist_cloud")

# Why 60 minutes: the doc's kill switch is "everyone's spend in an hour above the threshold".
SPEND_WINDOW = timedelta(minutes=60)
# Why 10 minutes: while the switch is on every call hits it; one alarm per call would bury the log.
KILL_LOG_INTERVAL = timedelta(minutes=10)
# Why 70 and 90: early warnings that leave the operator time to raise the vendor's own limit.
VENDOR_WARN_PERCENTS = (70, 90)
# Why 8: Kvist's own task has few conversation starts (main loop, helpers, compaction, router); a task that
# starts many unrelated conversations in an hour is a token being resold as a general API.
TASK_MAX_PREFIXES = 8
TASK_PREFIX_WINDOW = timedelta(minutes=60)
# Why 10 addresses in a day: one person has a few (home, phone, office); dozens means a shared key.
KEY_MAX_IPS = 10
KEY_IP_WINDOW = timedelta(hours=24)
KEY_FREEZE = timedelta(hours=24)
# Why 60 s: a call rate is judged over the last minute, as the limits are stated per minute.
RATE_WINDOW = timedelta(seconds=60)
# Why 240 on max: the biggest plan runs more parallel agents; start/pro get a quarter of it.
SDK_RATE_PER_MINUTE = 60
SDK_RATE_PER_MINUTE_MAX = 240
# Why 300 per task: Kvist's helpers run in parallel and each makes calls often.
TASK_RATE_PER_MINUTE = 300
# Why these: in-flight calls hold memory and upstream connections; max pays for more parallelism.
SDK_CONCURRENT = 4
SDK_CONCURRENT_MAX = 16
TASK_CONCURRENT = 8
MAX_PLAN_ID = "max"

_lock = threading.Lock()
_in_flight: dict[tuple[str, int], int] = {}
_kill_logged_at: datetime | None = None
_vendor_warned: set[tuple[str, str, int]] = set()


def admit(db: Session, settings: Settings, caller: Caller, spec: ModelSpec, prefix_hash: str, client_ip: str,
          now: datetime) -> ApiError | None:
    """An error to refuse the call with, or None. Order: kill switch, vendor cap, frozen, resale, rate."""
    checks = (
        lambda: _kill_switch(db, settings, now),
        lambda: _vendor_cap(db, settings, spec, now),
        lambda: _frozen(db, caller, now),
        lambda: _resale(db, caller, prefix_hash, client_ip, now),
        lambda: _rate(db, caller, now),
    )
    for check in checks:
        error = check()
        if error is not None:
            return error
    return None


def _spend_micros(db: Session, since: datetime, vendor: str | None = None) -> int:
    query = select(func.coalesce(func.sum(ModelCall.cost_micros), 0)).where(ModelCall.created_at > since)
    if vendor is not None:
        query = query.where(ModelCall.vendor == vendor)
    return int(db.scalar(query) or 0)


def _kill_switch(db: Session, settings: Settings, now: datetime) -> ApiError | None:
    if _spend_micros(db, now - SPEND_WINDOW) < settings.llm_hourly_spend_cap_usd * 1_000_000:
        return None
    _log_kill_switch(settings, now)
    return ApiError(503, "llm_paused", "The models are paused for a while. Try again later.")


def _log_kill_switch(settings: Settings, now: datetime) -> None:
    global _kill_logged_at
    with _lock:
        if _kill_logged_at is not None and now - _kill_logged_at < KILL_LOG_INTERVAL:
            return
        _kill_logged_at = now
    log.error("model gateway paused: the last hour's spend reached the cap of %s USD",
              settings.llm_hourly_spend_cap_usd)


def _month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month_start(now: datetime) -> datetime:
    start = _month_start(now)
    return start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)


def _vendor_cap(db: Session, settings: Settings, spec: ModelSpec, now: datetime) -> ApiError | None:
    cap_usd = settings.llm_vendor_monthly_caps_usd.get(spec.vendor)
    if not cap_usd:
        return None
    cap = cap_usd * 1_000_000
    start = _month_start(now)
    # >= start: a call at exactly 00:00 on the 1st belongs to the new month.
    spent = _spend_micros(db, start - timedelta(microseconds=1), spec.vendor)
    _warn_vendor(spec.vendor, start, spent, cap, cap_usd)
    if spent < cap:
        return None
    resumes = _next_month_start(now).date().isoformat()
    return ApiError(503, "vendor_paused", f"{spec.vendor} models are paused until {resumes}.",
                    resumes_on=resumes, vendor=spec.vendor)


def _warn_vendor(vendor: str, month_start: datetime, spent: float, cap: float, cap_usd: float) -> None:
    for percent in VENDOR_WARN_PERCENTS:
        if spent * 100 < cap * percent:
            continue
        key = (vendor, month_start.strftime("%Y-%m"), percent)
        with _lock:
            if key in _vendor_warned:
                continue
            _vendor_warned.add(key)
        log.warning("vendor %s reached %d%% of its monthly cap of %s USD", vendor, percent, cap_usd)


def _frozen(db: Session, caller: Caller, now: datetime) -> ApiError | None:
    if caller.api_key_id is not None:
        key = db.get(ApiKey, caller.api_key_id)
        if key is not None and key.frozen_until is not None and key.frozen_until > now:
            return _key_frozen()
    if caller.task_id is not None:
        task = db.get(Task, caller.task_id)
        if task is not None and task.llm_frozen:
            return _task_frozen()
    return None


def _key_frozen() -> ApiError:
    return ApiError(403, "key_frozen", "This key is frozen. Contact support.")


def _task_frozen() -> ApiError:
    return ApiError(403, "task_frozen", "Model access for this task is frozen. Contact support.")


def _resale(db: Session, caller: Caller, prefix_hash: str, client_ip: str, now: datetime) -> ApiError | None:
    if caller.task_id is not None:
        return _task_resale(db, caller, prefix_hash, now)
    if caller.api_key_id is not None:
        return _key_resale(db, caller, client_ip, now)
    return None


def _task_resale(db: Session, caller: Caller, prefix_hash: str, now: datetime) -> ApiError | None:
    seen = set(db.scalars(
        select(ModelCall.prefix_hash).distinct().where(
            ModelCall.task_id == caller.task_id, ModelCall.created_at > now - TASK_PREFIX_WINDOW,
            ModelCall.prefix_hash != "")))
    if prefix_hash:
        seen.add(prefix_hash)
    if len(seen) <= TASK_MAX_PREFIXES:
        return None
    task = db.get(Task, caller.task_id)
    if task is not None:
        task.llm_frozen = True
        db.commit()
    log.warning("task %s frozen: %d unrelated conversations in an hour", caller.task_id, len(seen))
    return _task_frozen()


def _key_resale(db: Session, caller: Caller, client_ip: str, now: datetime) -> ApiError | None:
    seen = set(db.scalars(
        select(ModelCall.client_ip).distinct().where(
            ModelCall.api_key_id == caller.api_key_id, ModelCall.created_at > now - KEY_IP_WINDOW,
            ModelCall.client_ip != "")))
    if client_ip:
        seen.add(client_ip)
    if len(seen) <= KEY_MAX_IPS:
        return None
    key = db.get(ApiKey, caller.api_key_id)
    if key is not None:
        key.frozen_until = now + KEY_FREEZE
        key.frozen_reason = f"{len(seen)} addresses in 24 hours"
        db.commit()
    log.warning("api key %s frozen: %d addresses in 24 hours", caller.api_key_id, len(seen))
    return _key_frozen()


def _plan_id(db: Session, caller: Caller) -> str:
    subscription = ledger.current_subscription(db, caller.user_id)
    return subscription.plan if subscription is not None else ""


def _rate(db: Session, caller: Caller, now: datetime) -> ApiError | None:
    recent = select(func.count(ModelCall.id)).where(ModelCall.created_at > now - RATE_WINDOW)
    if caller.task_id is not None:
        limit = TASK_RATE_PER_MINUTE
        recent = recent.where(ModelCall.task_id == caller.task_id)
    else:
        limit = SDK_RATE_PER_MINUTE_MAX if _plan_id(db, caller) == MAX_PLAN_ID else SDK_RATE_PER_MINUTE
        recent = recent.where(ModelCall.user_id == caller.user_id, ModelCall.task_id.is_(None))
    # The call being admitted counts too: `limit` earlier calls leave no room.
    if int(db.scalar(recent) or 0) < limit:
        return None
    return ApiError(429, "rate_limited", "Too many requests. Slow down and retry in a minute.")


def _slot(caller: Caller) -> tuple[str, int]:
    if caller.task_id is not None:
        return ("task", caller.task_id)
    return ("user", caller.user_id)


def _concurrency_limit(caller: Caller, plan_id: str) -> int:
    if caller.task_id is not None:
        return TASK_CONCURRENT
    return SDK_CONCURRENT_MAX if plan_id == MAX_PLAN_ID else SDK_CONCURRENT


def enter(caller: Caller, plan_id: str) -> bool:
    """Take an in-flight slot; False = refuse with 429. The gateway calls `leave` exactly once per True."""
    slot = _slot(caller)
    limit = _concurrency_limit(caller, plan_id)
    with _lock:
        count = _in_flight.get(slot, 0)
        if count >= limit:
            return False
        _in_flight[slot] = count + 1
        return True


def leave(caller: Caller) -> None:
    """Give the slot back. An unmatched call cannot push the counter below zero."""
    slot = _slot(caller)
    with _lock:
        count = _in_flight.get(slot, 0) - 1
        if count > 0:
            _in_flight[slot] = count
        else:
            _in_flight.pop(slot, None)
