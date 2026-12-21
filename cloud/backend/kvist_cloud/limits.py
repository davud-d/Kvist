# -*- coding: utf-8 -*-
"""Plan limits on the server side: parallel tasks (a queue) and running out of hours (a pause).

Command time and the background window are enforced by the runner, from the limits sent with
every task (gateway.start_message).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import ledger, plans
from .db import lock_account, session_scope, utcnow
from .errors import ApiError
from .funnel import record_step
from .models import Task, TaskStatus, User

log = logging.getLogger("kvist_cloud.limits")

# A stolen card should not run a hundred agents on its first day: a new payer gets this many slots for NEW_PAYER_DAYS.
NEW_PAYER_SLOTS = 10
NEW_PAYER_DAYS = 3


def user_plan(db: Session, user_id: int) -> plans.Plan:
    subscription = ledger.current_subscription(db, user_id)
    return plans.get_plan(subscription.plan) if subscription is not None else plans.TRIAL


# A session waiting for the person's answer does no work and spends no hours: it does not hold a slot, or one
# question left unanswered would keep every new session of a one-slot plan queued until the person found it.
SLOT_HOLDERS = frozenset({TaskStatus.STARTING, TaskStatus.RUNNING})


def parallel_limit(db: Session, user_id: int) -> int:
    """Tasks the account may run at once: the admin's override if set, else the plan's, capped while it is new."""
    override = db.scalar(select(User.max_parallel_override).where(User.id == user_id))
    if override is not None:
        return override
    limit = user_plan(db, user_id).max_parallel_tasks
    started = ledger.first_paid_at(db, user_id)
    if started is not None and utcnow() < started + timedelta(days=NEW_PAYER_DAYS):
        return min(limit, NEW_PAYER_SLOTS)
    return limit


def active_count(db: Session, user_id: int, exclude: int | None = None) -> int:
    """Tasks holding one of the plan's parallel slots."""
    query = select(func.count()).select_from(Task).where(Task.user_id == user_id, Task.status.in_(SLOT_HOLDERS))
    if exclude is not None:
        query = query.where(Task.id != exclude)
    return int(db.scalar(query) or 0)


def admit(db: Session, task: Task) -> None:
    """Start now if the plan has a free slot, otherwise wait in the queue."""
    lock_account(db, task.user_id)
    if not ledger.has_hours(db, task.user_id):
        task.status = TaskStatus.PAUSED
        task.status_reason = "hours_exhausted"
        task.paused_at = utcnow()
        return
    if active_count(db, task.user_id, exclude=task.id) >= parallel_limit(db, task.user_id):
        task.status = TaskStatus.QUEUED
        return
    task.status = TaskStatus.STARTING


def promote(db: Session, user_id: int) -> list[int]:
    """Move queued tasks to starting, oldest first, while slots are free. Returns their machines."""
    lock_account(db, user_id)
    free = parallel_limit(db, user_id) - active_count(db, user_id)
    if free <= 0:
        return []
    queued = list(
        db.scalars(
            select(Task).where(Task.user_id == user_id, Task.status == TaskStatus.QUEUED).order_by(Task.id).limit(free)
        )
    )
    if queued and not ledger.has_hours(db, user_id):
        # Nothing to run them on: they wait, paused, for the person to add hours.
        for task in queued:
            task.status = TaskStatus.PAUSED
            task.status_reason = "hours_exhausted"
            task.paused_at = utcnow()
        return []
    for task in queued:
        task.status = TaskStatus.STARTING
        task.started_at = None
    return sorted({task.machine_id for task in queued})


async def admit_queued(app: FastAPI, machine_id: int) -> None:
    """A slot may have freed up on this machine's account; start what is waiting."""
    from .gateway import dispatch
    from .models import Machine

    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        if machine is None:
            return
        machine_ids = set(promote(db, machine.user_id)) | {machine_id}
    for target in sorted(machine_ids):
        await dispatch(app, target)


async def start_queued(app: FastAPI, user_id: int) -> None:
    """The limit went up (an admin's override): start what now fits, on whichever machines it lands."""
    from .gateway import dispatch

    with session_scope(app.state.session_factory) as db:
        machine_ids = promote(db, user_id)
    for target in sorted(set(machine_ids)):
        await dispatch(app, target)


# A task that stopped for hours a day ago or less is the work the person just asked for and we interrupted: after a
# payment it goes on by itself. An older one waits for the person's own "continue".
RESUME_WINDOW = timedelta(hours=24)


def resume_paused_for_hours(db: Session, user_id: int) -> list[int]:
    """Continue the account's tasks paused for hours within RESUME_WINDOW; the machines to start them on.

    The same steps the person's own "continue" takes (tasks.resume_task): can_run's refusals end it, admit decides
    whether the task starts or waits for a slot. Under the account's lock.
    """
    from .tasks import can_run

    lock_account(db, user_id)
    user = db.get(User, user_id)
    waiting = list(db.scalars(select(Task).where(
        Task.user_id == user_id, Task.status == TaskStatus.PAUSED, Task.status_reason == "hours_exhausted",
        Task.paused_at >= utcnow() - RESUME_WINDOW).order_by(Task.id)))
    if ledger.has_hours(db, user_id):
        # A pause that was on its way when the payment landed is no longer owed: its mark would also stop the next one.
        for task in db.scalars(select(Task).where(
                Task.user_id == user_id, Task.status.in_(TaskStatus.ACTIVE), Task.status_reason == "hours_exhausted")):
            task.status_reason = ""
    machines: set[int] = set()
    for task in waiting:
        try:
            can_run(db, user)
        except ApiError:
            break  # the same answer for every task: no hours yet, no model, a stopped machine
        task.status_reason = ""
        task.resume_requested = True
        task.started_at = None
        admit(db, task)
        if task.status == TaskStatus.PAUSED:
            break  # the hours ran out again inside this very loop
        record_step(db, "resumed_after_pay", user_id=user_id)
        machines.add(task.machine_id)
    return sorted(machines)


async def resume_after_payment(app: FastAPI, user_id: int) -> None:
    """A payment is credited and committed: what stopped for lack of hours goes on."""
    from .gateway import dispatch

    with session_scope(app.state.session_factory) as db:
        machines = resume_paused_for_hours(db, user_id)
    for machine_id in machines:
        await dispatch(app, machine_id)


async def on_hours_exhausted(app: FastAPI, machine_id: int) -> None:
    """Hours are over: every running task gets a pause with the grace for its current command."""
    with session_scope(app.state.session_factory) as db:
        running = list(
            db.scalars(
                select(Task).where(
                    Task.machine_id == machine_id,
                    Task.status.in_(TaskStatus.ACTIVE),
                    Task.status_reason != "hours_exhausted",
                )
            )
        )
        for task in running:
            task.status_reason = "hours_exhausted"
        task_ids = [task.id for task in running]
    for task_id in task_ids:
        log.info("task %s: hours are over, pausing", task_id)
        await app.state.gateway.send(machine_id, {"type": "control", "task_id": task_id, "action": "hours_exhausted"})
