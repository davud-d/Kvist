# -*- coding: utf-8 -*-
"""Hours ledger. Append-only; the rules are in docs/ARCHITECTURE.md, "Hours ledger rules".

Billing of time happens in exactly one place, ``record_heartbeat``. A task on a built-in model is charged the
interval x its coefficient k on its own; tasks on the person's own key share one charge of the interval per machine
(and none at all when the machine also ran a built-in task: its time is already inside k). Model cost above a task's
allowance is charged separately (``llm_billing``, kinds MODEL_OVERAGE and SDK).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import plans
from .auth import current_user
from .db import get_db, utcnow
from .errors import not_found
from .models import (
    Dispute,
    LedgerEntry,
    LedgerKind,
    Machine,
    Subscription,
    SubscriptionStatus,
    Task,
    TaskStatus,
    User,
)
from .validation import InputModel

router = APIRouter()


class LedgerError(ValueError):
    pass


@dataclass(slots=True)
class BeatResult:
    billed_seconds: int = 0
    per_task: dict[int, int] = field(default_factory=dict)
    balance_seconds: int = 0
    exhausted: bool = False


def minutes(seconds: int) -> int:
    """Per-second accounting, shown in whole minutes rounded down."""
    return abs(seconds) // 60


def _at(second: int) -> datetime:
    return datetime.fromtimestamp(second, UTC)


def current_subscription(db: Session, user_id: int) -> Subscription | None:
    return db.scalars(
        select(Subscription)
        .where(Subscription.user_id == user_id, Subscription.status.in_(SubscriptionStatus.USABLE),
               Subscription.current_period_start <= utcnow(), Subscription.current_period_end > utcnow())
        .order_by(Subscription.id.desc())
    ).first()


def balance_seconds(db: Session, user_id: int, period_start: datetime | None = None) -> int:
    if period_start is None:
        subscription = current_subscription(db, user_id)
        if subscription is None:
            return 0
        period_start = subscription.current_period_start
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.seconds), 0)).where(
            LedgerEntry.user_id == user_id, LedgerEntry.period_start == period_start
        )
    )
    return int(total or 0)


def has_hours(db: Session, user_id: int) -> bool:
    """May the agent work now? A plan on the customer's own machine is not counted in hours."""
    subscription = current_subscription(db, user_id)
    if subscription is None:
        return False
    if not plans.get_plan(subscription.plan).metered:
        return True
    return balance_seconds(db, user_id, subscription.current_period_start) > 0


def first_paid_at(db: Session, user_id: int) -> datetime | None:
    """When the account first got the hours of a paid plan: the earliest such grant. A trial is not a payment, a
    renewal comes after the first grant, and a trial converted in place gets its paid grant at conversion."""
    return db.scalar(
        select(func.min(LedgerEntry.created_at)).where(
            LedgerEntry.user_id == user_id,
            LedgerEntry.kind == LedgerKind.GRANT,
            LedgerEntry.reason.in_([f"{plan.id} plan hours" for plan in plans.PAID_PLANS]),
        )
    )


def purchased_seconds(db: Session, user_id: int, period_start: datetime) -> int:
    """Hour packs bought in the period; they sit in the balance next to the plan's own hours."""
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.seconds), 0)).where(
            LedgerEntry.user_id == user_id,
            LedgerEntry.period_start == period_start,
            LedgerEntry.kind == LedgerKind.PURCHASE,
        )
    )
    return int(total or 0)


def grant_period(db: Session, subscription: Subscription, seconds: int, reason: str) -> LedgerEntry | None:
    """The plan's hours for the subscription's current period, once per period."""
    exists = db.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.user_id == subscription.user_id,
            LedgerEntry.period_start == subscription.current_period_start,
            LedgerEntry.kind == LedgerKind.GRANT,
        )
    )
    if exists is not None:
        return None
    entry = LedgerEntry(
        user_id=subscription.user_id,
        period_start=subscription.current_period_start,
        kind=LedgerKind.GRANT,
        seconds=seconds,
        reason=reason,
    )
    db.add(entry)
    db.flush()
    return entry


def purchase(db: Session, user_id: int, seconds: int, reason: str) -> LedgerEntry:
    subscription = current_subscription(db, user_id)
    if subscription is None:
        raise LedgerError("no active subscription to add hours to")
    if seconds <= 0:
        raise LedgerError("a purchase adds time")
    entry = LedgerEntry(
        user_id=user_id,
        period_start=subscription.current_period_start,
        kind=LedgerKind.PURCHASE,
        seconds=seconds,
        reason=reason,
    )
    db.add(entry)
    db.flush()
    return entry


def refund(
    db: Session,
    user_id: int,
    seconds: int,
    reason: str,
    refers_to: int | None = None,
    task_id: int | None = None,
) -> LedgerEntry:
    """A correction is a new row with a reason, never an edit of the old one."""
    if seconds <= 0:
        raise LedgerError("a refund gives time back")
    if not reason.strip():
        raise LedgerError("a refund needs a reason")
    subscription = current_subscription(db, user_id)
    if subscription is None:
        raise LedgerError("no active subscription to refund into")
    entry = LedgerEntry(
        user_id=user_id,
        period_start=subscription.current_period_start,
        kind=LedgerKind.REFUND,
        seconds=seconds,
        reason=reason.strip(),
        refers_to=refers_to,
        task_id=task_id,
    )
    db.add(entry)
    db.flush()
    return entry


def adjust(db: Session, user_id: int, seconds: int, reason: str) -> LedgerEntry:
    """An operator's signed correction of this period's hours; it cannot take more than the balance holds."""
    if seconds == 0:
        raise LedgerError("an adjustment changes the balance")
    if not reason.strip():
        raise LedgerError("an adjustment needs a reason")
    subscription = current_subscription(db, user_id)
    if subscription is None:
        raise LedgerError("no active subscription to adjust")
    if not plans.get_plan(subscription.plan).metered:
        raise LedgerError("this plan is not counted in hours")
    if seconds < 0 and -seconds > balance_seconds(db, user_id, subscription.current_period_start):
        raise LedgerError("the balance holds less than that")
    entry = LedgerEntry(user_id=user_id, period_start=subscription.current_period_start, kind=LedgerKind.ADJUSTMENT,
                        seconds=seconds, reason=reason.strip())
    db.add(entry)
    db.flush()
    return entry


def split_seconds(seconds: int, task_ids: list[int]) -> dict[int, int]:
    """Shares for display; they add up to exactly ``seconds``."""
    ordered = sorted(set(task_ids))
    if not ordered:
        return {}
    base, remainder = divmod(seconds, len(ordered))
    return {task_id: base + (1 if index < remainder else 0) for index, task_id in enumerate(ordered)}


def _running_on_server(db: Session, machine_id: int, task_ids: list[int]) -> list[int]:
    if not task_ids:
        return []
    return sorted(
        db.scalars(
            select(Task.id).where(
                Task.machine_id == machine_id,
                Task.id.in_(task_ids),
                Task.status == TaskStatus.RUNNING,
            )
        )
    )


def record_heartbeat(
    db: Session,
    machine: Machine,
    running_task_ids: list[int],
    now: float,
    max_gap_seconds: float,
) -> BeatResult:
    """Bill the interval since the previous heartbeat and remember this one.

    ``now`` is the server's clock. The tasks billed for an interval are the ones the previous
    heartbeat named that were also ``running`` on the server at that moment.
    """
    second = math.floor(now)
    result = BeatResult()
    previous = machine.last_beat_second
    billable = list(machine.last_beat_running or [])
    subscription = current_subscription(db, machine.user_id)
    unmetered = subscription is not None and not plans.get_plan(subscription.plan).metered
    if unmetered:
        result = BeatResult()  # their own machine: nothing is billed and nothing runs out
    elif previous is not None and billable and 0 < second - previous <= max_gap_seconds:
        result = _bill(db, machine, subscription, billable, previous, second)
    elif subscription is not None:
        result.balance_seconds = balance_seconds(db, machine.user_id, subscription.current_period_start)
        result.exhausted = result.balance_seconds <= 0
    else:
        result.exhausted = True
    machine.last_beat_second = second
    machine.last_beat_running = _running_on_server(db, machine.id, running_task_ids)
    db.flush()
    return result


def _bill(
    db: Session,
    machine: Machine,
    subscription: Subscription | None,
    task_ids: list[int],
    start: int,
    end: int,
) -> BeatResult:
    if subscription is None:
        return BeatResult(exhausted=True)
    remaining = balance_seconds(db, machine.user_id, subscription.current_period_start)
    interval = end - start
    tasks = {task.id: task for task in db.scalars(select(Task).where(Task.id.in_(task_ids)))}
    built_in = sorted(task_id for task_id in task_ids if tasks.get(task_id) and tasks[task_id].model_id)
    own = [task_id for task_id in task_ids if task_id not in built_in]
    # Each charge takes from what is left: never charge past the balance, the grace minutes after it are free.
    wanted = {task_id: interval * max(1, tasks[task_id].model_coef) for task_id in built_in}
    # The machine's time is already inside k: own-key tasks on a machine that also ran a built-in one ride free.
    if not built_in:
        wanted |= split_seconds(interval, own)
    shares: dict[int, int] = {}
    for task_id in sorted(wanted):
        share = min(wanted[task_id], remaining)
        if share <= 0:
            continue
        remaining -= share
        shares[task_id] = share
    for task_id, share in shares.items():
        db.add(
            LedgerEntry(
                user_id=machine.user_id,
                period_start=subscription.current_period_start,
                kind=LedgerKind.USAGE,
                seconds=-share,
                machine_id=machine.id,
                task_id=task_id,
                interval_start=_at(start),
                interval_end=_at(end),
            )
        )
    if _give_back_overage(db, [tasks[task_id] for task_id in built_in]):
        # Time just charged may have caught up with an early burst; what came back is spendable at once.
        remaining = balance_seconds(db, machine.user_id, subscription.current_period_start)
    return BeatResult(billed_seconds=sum(shares.values()), per_task=shares, balance_seconds=remaining,
                      exhausted=remaining <= 0)


def _give_back_overage(db: Session, tasks: list[Task]) -> bool:
    """Re-run the overage rule for tasks that owe some: more time charged means a bigger allowance."""
    from .llm_billing import apply_overage  # llm_billing imports this module

    now = utcnow()
    changed = False
    for task in tasks:
        if task.llm_overage_seconds > 0:
            before = task.llm_overage_seconds
            apply_overage(db, task, now)
            changed = changed or task.llm_overage_seconds != before
    return changed


def stop_meter(machine: Machine) -> None:
    """Heartbeats are gone (the runner disconnected): billing stopped at the last one."""
    machine.last_beat_second = None
    machine.last_beat_running = []


def task_used_seconds(db: Session, task_id: int) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.seconds), 0)).where(
            LedgerEntry.task_id == task_id, LedgerEntry.kind == LedgerKind.USAGE
        )
    )
    return -int(total or 0)


_FEED_FOLDED = (LedgerKind.USAGE, LedgerKind.MODEL_OVERAGE, LedgerKind.SDK)


def _folded_rows(db: Session, user_id: int, period_start: datetime, goals: dict[int, str]) -> list[dict[str, object]]:
    """Model overage folds into one row per task and API calls into one row: a call is one row in the ledger."""
    rows = db.execute(
        select(LedgerEntry.kind, LedgerEntry.task_id, func.sum(LedgerEntry.seconds), func.count(LedgerEntry.id),
               func.max(LedgerEntry.created_at))
        .where(LedgerEntry.user_id == user_id, LedgerEntry.period_start == period_start,
               LedgerEntry.kind.in_((LedgerKind.MODEL_OVERAGE, LedgerKind.SDK)))
        .group_by(LedgerEntry.kind, LedgerEntry.task_id)
    ).all()
    wanted = [task_id for _, task_id, *_ in rows if task_id is not None and task_id not in goals]
    goals = {**goals, **dict(db.execute(select(Task.id, Task.goal).where(Task.id.in_(wanted))).all())}
    return [
        {
            "kind": kind,
            "task_id": task_id,
            "goal": goals.get(task_id or 0, ""),
            "seconds": int(total),
            "minutes": minutes(int(total)),
            "count": int(count),
            "at": last_at.isoformat(),
        }
        for kind, task_id, total, count, last_at in rows
    ]


def period_feed(db: Session, user_id: int, period_start: datetime) -> list[dict[str, object]]:
    """Charges of the period grouped by task, newest first, plus every non-usage row."""
    rows = db.execute(
        select(
            LedgerEntry.task_id,
            func.sum(LedgerEntry.seconds),
            func.max(LedgerEntry.created_at),
        )
        .where(
            LedgerEntry.user_id == user_id,
            LedgerEntry.period_start == period_start,
            LedgerEntry.kind == LedgerKind.USAGE,
        )
        .group_by(LedgerEntry.task_id)
    ).all()
    goals = dict(db.execute(select(Task.id, Task.goal).where(Task.id.in_([row[0] for row in rows]))).all())
    feed: list[dict[str, object]] = [
        {
            "kind": LedgerKind.USAGE,
            "task_id": task_id,
            "goal": goals.get(task_id, ""),
            "seconds": int(total),
            "minutes": minutes(int(total)),
            "at": last_at.isoformat(),
        }
        for task_id, total, last_at in rows
    ]
    others = db.scalars(
        select(LedgerEntry).where(
            LedgerEntry.user_id == user_id,
            LedgerEntry.period_start == period_start,
            LedgerEntry.kind.notin_(_FEED_FOLDED),
        )
    )
    feed.extend(
        {
            "kind": entry.kind,
            "task_id": entry.task_id,
            "goal": goals.get(entry.task_id or 0, ""),
            "seconds": entry.seconds,
            "minutes": minutes(entry.seconds),
            "reason": entry.reason,
            "at": entry.created_at.isoformat(),
        }
        for entry in others
    )
    feed.extend(_folded_rows(db, user_id, period_start, goals))
    feed.sort(key=lambda item: str(item["at"]), reverse=True)
    return feed


# -- API: the person's own feed, and disputing a charge ------------------------------------


class DisputeIn(InputModel):
    task_id: int | None = None
    message: str = Field(min_length=3, max_length=4000)


@router.get("/api/ledger")
def get_ledger(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    from .billing import subscription_view

    subscription = current_subscription(db, user.id)
    feed = period_feed(db, user.id, subscription.current_period_start) if subscription is not None else []
    disputed = set(db.scalars(select(Dispute.task_id).where(Dispute.user_id == user.id)))
    for item in feed:
        item["disputed"] = item.get("task_id") in disputed
    return {"subscription": subscription_view(db, user), "feed": feed}


@router.post("/api/disputes", status_code=201)
def open_dispute(payload: DisputeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """A request for a person to look at a charge. A refund, if any, is a new ledger row."""
    if payload.task_id is not None:
        task = db.get(Task, payload.task_id)
        if task is None or task.user_id != user.id:
            raise not_found("task")
    dispute = Dispute(user_id=user.id, task_id=payload.task_id, message=payload.message.strip())
    db.add(dispute)
    db.commit()
    return {"id": dispute.id, "status": dispute.status}
