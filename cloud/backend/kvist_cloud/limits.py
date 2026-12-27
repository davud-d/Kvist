# -*- coding: utf-8 -*-
"""Plan limits on the server side: parallel tasks (a queue) and running out of hours (a pause).

Command time and the background window are enforced by the runner, from the limits sent with
every task (gateway.start_message).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from . import ledger, plans
from .config import Settings
from .db import lock_account, session_scope, utcnow
from .errors import ApiError
from .funnel import record_step
from .llm_auth import Caller
from .llm_catalog import catalog
from .models import Machine, Task, TaskEvent, TaskStatus, User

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


def _has_run(db: Session, task: Task) -> bool:
    """Whether Kvist on the machine has a checkpoint to continue from, with everything the person wrote in it.

    A task that waited for a slot was paused before Kvist ever saw it: told to resume, it finds nothing and fails.
    """
    return not task.pending_text and was_up(db, task)


def was_up(db: Session, task: Task) -> bool:
    """Whether Kvist has ever said hello in this task, so that its conversation exists on the machine."""
    return db.scalar(select(TaskEvent.id).where(TaskEvent.task_id == task.id, TaskEvent.type == "hello")
                     .limit(1)) is not None


def resume_paused_for_hours(db: Session, user_id: int, settings: Settings) -> list[int]:
    """Continue the account's tasks paused for hours within RESUME_WINDOW; the machines to start them on.

    The same steps the person's own "continue" takes (tasks.resume_task): can_run's refusals end it, admit decides
    whether the task starts or waits for a slot. Under the account's lock.
    """
    from .errands import begin_again
    from .machines import machines_of, remote_builtin_refusal
    from .tasks import HOURS_MARKS, HOURS_OUT, HOURS_PAID, can_run

    lock_account(db, user_id)
    user = db.get(User, user_id)
    # Only on the machine the plan runs on: with Remote paid, a machine of ours left from before would work uncounted.
    usable = machines_of(db, user_id).with_only_columns(Machine.id)
    waiting = list(db.scalars(select(Task).where(
        Task.user_id == user_id, Task.machine_id.in_(usable),
        Task.status == TaskStatus.PAUSED, Task.status_reason.in_(HOURS_MARKS),
        Task.paused_at >= utcnow() - RESUME_WINDOW).order_by(Task.id)))
    if ledger.has_hours(db, user_id) and remote_builtin_refusal(db, settings, user) != HOURS_OUT:
        # A pause already asked for still comes, or ends in a cancel when its grace is over: the task goes on when the
        # run has ended (gateway._exit).
        for task in db.scalars(select(Task).where(
                Task.user_id == user_id, Task.status.in_(TaskStatus.ACTIVE), Task.status_reason == HOURS_OUT)):
            task.status_reason = HOURS_PAID
    machines: set[int] = set()
    for task in waiting:
        try:
            can_run(db, user, settings)
        except ApiError:
            # The same answer for every task: no hours yet, no model, a stopped machine. What was marked as paid waits
            # like the rest, under the reason the person can see.
            for left in waiting:
                if left.status_reason == HOURS_PAID:
                    left.status_reason = HOURS_OUT
            break
        task.status_reason = ""
        begin_again(db, task)
        task.resume_requested = _has_run(db, task)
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
        machines = resume_paused_for_hours(db, user_id, app.state.settings)
    for machine_id in machines:
        await dispatch(app, machine_id)


async def on_hours_exhausted(app: FastAPI, machine_id: int) -> None:
    """Hours are over: every running task gets a pause with the grace for its current command."""
    await _pause_for_hours(app, Task.machine_id == machine_id, Task.status.in_(TaskStatus.ACTIVE))


async def on_call_refused(app: FastAPI, caller: Caller) -> None:
    """Kvist asked for a model call the hours left cannot pay: its task waits for hours, like at zero.

    Unpaused, the core reports the refusal as its answer: the task ends as done and no payment brings it back.
    A Remote machine's key names no task, so it stands for what works on a built-in model on that machine.
    """
    if caller.task_id is not None:
        await _pause_for_hours(app, Task.id == caller.task_id, Task.status.in_(TaskStatus.ACTIVE))
    elif caller.machine_id is not None:
        with session_scope(app.state.session_factory) as db:
            task_ids = [task_id for task_id in db.scalars(select(Task.id).where(
                Task.machine_id == caller.machine_id, Task.status.in_(SLOT_HOLDERS))) if _may_be_built_in(db, task_id)]
        await _pause_for_hours(app, Task.id.in_(task_ids))


async def on_daily_limit(app: FastAPI, caller: Caller) -> None:
    """A new payer has spent today's share on built-in models: the task waits for the person, and says why."""
    if caller.task_id is not None:
        await _pause_for_hours(app, Task.id == caller.task_id, Task.status.in_(TaskStatus.ACTIVE), reason="daily_limit")


def _may_be_built_in(db: Session, task_id: int) -> bool:
    """Whether a Remote task may be the one on a built-in model, by what its Kvist said at hello. A task on the
    person's own DeepSeek or Anthropic key with a model of the same name looks the same."""
    hello = db.scalar(select(TaskEvent.payload).where(TaskEvent.task_id == task_id, TaskEvent.type == "hello")
                      .order_by(TaskEvent.seq.desc()).limit(1))
    models = hello.get("models") if hello else None
    return not isinstance(models, dict) or not models or any(name in catalog().models for name in models.values())


async def on_runner_back(app: FastAPI, machine_id: int) -> None:
    """A runner has said hello: a pause asked for while it was away is asked for again, and a task whose run ended
    with it, paid for meanwhile, goes on."""
    from .tasks import HOURS_MARKS, HOURS_OUT, HOURS_PAID

    with session_scope(app.state.session_factory) as db:
        marked = db.execute(select(Task.id, Task.user_id, Task.status, Task.status_reason).where(
            Task.machine_id == machine_id, Task.status_reason.in_(HOURS_MARKS))).all()
    for task_id, _user_id, status, mark in marked:
        if status in TaskStatus.ACTIVE and mark == HOURS_OUT:
            await _ask_to_pause(app, machine_id, task_id)
    paid = {user_id for _task_id, user_id, status, mark in marked if status == TaskStatus.PAUSED and mark == HOURS_PAID}
    for user_id in paid:
        await resume_after_payment(app, user_id)


async def _ask_to_pause(app: FastAPI, machine_id: int, task_id: int) -> None:
    await app.state.gateway.send(machine_id, {"type": "control", "task_id": task_id, "action": "hours_exhausted"})


async def _pause_for_hours(app: FastAPI, *which: ColumnElement[bool], reason: str = "hours_exhausted") -> None:
    with session_scope(app.state.session_factory) as db:
        # A task the person is cancelling stays cancelled: marked, it would come back with the next payment.
        # One that has not been sent to its machine has no run to pause: the dispatch looks at the hours itself, and a
        # mark left on it would keep the pause it needs later from being asked for.
        running = list(db.scalars(select(Task).where(
            *which, Task.status_reason.not_in(("hours_exhausted", "daily_limit", "cancelled")),
            or_(Task.status != TaskStatus.STARTING, Task.started_at.is_not(None)))))
        for task in running:
            if task.status_reason != "user":  # a pause the person asked for stays theirs: a payment does not end it
                task.status_reason = reason
        targets = [(task.machine_id, task.id) for task in running]
    for machine_id, task_id in targets:
        log.info("task %s: pausing (%s)", task_id, reason)
        await _ask_to_pause(app, machine_id, task_id)
