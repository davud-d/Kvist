# -*- coding: utf-8 -*-
"""Errands: work Kvist does by itself at a set time, with nobody there and the machine asleep until then.

The person asks for one in a chat; Kvist's ``schedule`` tool (``kernel/agent/cloud_schedules.py``) calls
``/gateway/schedules`` with a token that names its task, and the errand is kept here. A pass every few seconds starts
what is due in a chat of the errand's own: the chat where it was asked for may be paused or busy, and a month of
reports would bury it. Kvist is started there with ``/scheduled-run e<id>`` and asks ``claim`` what to do; every run
is a clean session of the core (``kernel/agent/scheduled_run.py``), so the thirtieth costs what the first did.

An errand spends the plan's hours like any other work. It is never run twice for one time: runs that were missed
while the server was down, or while the chat was busy, come to one.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import ledger, telegram_chat
from .auth import ban_active, current_user
from .config import Settings
from .db import get_db, lock_account, releases_lock, session_scope, utcnow
from .errors import ApiError, not_found
from .models import Errand, Machine, Task, TaskEvent, TaskStatus, User
from .notifications import notify
from .validation import InputModel, RowId

log = logging.getLogger("kvist_cloud.errands")
router = APIRouter()

SWEEP_SECONDS = 15
MAX_ERRANDS = 20
# Each run wakes a machine and spends hours: more often than this is a program's work, not an errand's.
MIN_INTERVAL_MINUTES = 60
MAX_INSTRUCTION = 8000
# Failing every time costs hours and brings nothing: after this many in a row it waits for the person.
MAX_FAILURES = 3
TITLE_LENGTH = 60
LATE = timedelta(minutes=5)
COMMAND = "/scheduled-run"
# What the machine's runner must be able to do (its hello's "features").
FEATURE = "errands"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# -- when ------------------------------------------------------------------------------------


def zone_of(user: User) -> ZoneInfo:
    try:
        return ZoneInfo(user.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _bad_time(message: str) -> ApiError:
    return ApiError(400, "bad_time", message)


class Timing(InputModel):
    at: str | None = Field(default=None, max_length=40)
    time: str | None = Field(default=None, pattern=r"^([01]?\d|2[0-3]):[0-5]\d$")
    weekdays: list[Weekday] | None = Field(default=None, min_length=1, max_length=7)
    every_days: int | None = Field(default=None, ge=1, le=365)
    every_minutes: int | None = Field(default=None, ge=1, le=7 * 24 * 60)

    @property
    def given(self) -> bool:
        return any(value is not None for value in (self.at, self.time, self.weekdays, self.every_days,
                                                   self.every_minutes))


def _repeat(timing: Timing, today: date) -> dict:
    if timing.every_minutes is not None:
        if timing.time or timing.weekdays or timing.every_days:
            raise _bad_time("every_minutes cannot be combined with time, weekdays or every_days.")
        if timing.every_minutes < MIN_INTERVAL_MINUTES:
            raise _bad_time(f"In Kvist Cloud every_minutes is at least {MIN_INTERVAL_MINUTES}: each run wakes the "
                            "machine and spends the person's hours.")
        return {"every_minutes": timing.every_minutes}
    if timing.time is None:
        raise _bad_time("A schedule needs 'at' (one time) or 'time' / 'every_minutes' (recurring).")
    if timing.weekdays and timing.every_days:
        raise _bad_time("Use either weekdays or every_days, not both.")
    repeat: dict = {"time": timing.time.zfill(5)}
    if timing.weekdays:
        repeat["weekdays"] = sorted({WEEKDAYS.index(day) for day in timing.weekdays})
    elif timing.every_days:
        repeat |= {"every_days": timing.every_days, "anchor": today.isoformat()}
    return repeat


def next_after(repeat: dict, after: datetime, zone: ZoneInfo) -> datetime:
    """The first occurrence strictly after ``after``: by the person's wall clock, so a clock change keeps the hour."""
    if "every_minutes" in repeat:
        return after + timedelta(minutes=repeat["every_minutes"])
    clock = time.fromisoformat(repeat["time"])
    day = after.astimezone(zone).date()
    for _ in range(366 * 2):
        moment = datetime.combine(day, clock, tzinfo=zone).astimezone(UTC)
        fits = ("weekdays" not in repeat or day.weekday() in repeat["weekdays"]) and (
            "every_days" not in repeat or (day - date.fromisoformat(repeat["anchor"])).days % repeat["every_days"] == 0)
        if moment > after and fits:
            return moment
        day += timedelta(days=1)
    raise _bad_time("This recurrence never comes due.")


def plan_times(timing: Timing, now: datetime, zone: ZoneInfo) -> tuple[dict, datetime]:
    """The recurrence ({} for a one-time errand) and its first run."""
    if timing.at is None:
        repeat = _repeat(timing, now.astimezone(zone).date())
        return repeat, next_after(repeat, now, zone)
    if timing.time or timing.weekdays or timing.every_days or timing.every_minutes:
        raise _bad_time("'at' is a one-time schedule; it cannot be combined with a recurrence.")
    try:
        moment = datetime.fromisoformat(timing.at)
        # Converted inside: an offset or a year at the edge of the calendar overflows here.
        moment = (moment if moment.tzinfo else moment.replace(tzinfo=zone)).astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise _bad_time("'at' must be an ISO local time like 2026-10-18T14:00.") from error
    if moment <= now:
        raise _bad_time(f"'at' is not in the future; it is now {_local(now, zone)}.")
    return {}, moment


def runs_a_month(repeat: dict) -> float:
    if not repeat:
        return 0
    if "every_minutes" in repeat:
        return 30 * 24 * 60 / repeat["every_minutes"]
    return 30 * len(repeat["weekdays"]) / 7 if "weekdays" in repeat else 30 / repeat.get("every_days", 1)


def _local(moment: datetime, zone: ZoneInfo) -> str:
    return f"{moment.astimezone(zone):%Y-%m-%d %H:%M}"


# -- the list --------------------------------------------------------------------------------


def title_of(instruction: str) -> str:
    """What names an errand until the person renames its chat: the beginning of what is to be done."""
    line = " ".join(instruction.split())
    if len(line) <= TITLE_LENGTH:
        return line
    return line[:TITLE_LENGTH].rsplit(" ", 1)[0].rstrip(" ,.;:—-") + "…"


def _kept(db: Session, user_id: int) -> list[Errand]:
    """What still has something ahead of it, or went wrong; a one-time errand that is done lives on as its chat."""
    return list(db.scalars(select(Errand).where(
        Errand.user_id == user_id,
        or_(Errand.next_run.is_not(None), Errand.active.is_(True), Errand.last_status != "done")).order_by(Errand.id)))


def errand_view(db: Session, errand: Errand, coef: int) -> dict[str, object]:
    chat = db.get(Task, errand.task_id) if errand.task_id else None
    month = 0
    if chat is not None and errand.runs:
        month = round(ledger.task_used_seconds(db, chat.id) / errand.runs * runs_a_month(errand.repeat) / coef)
    return {
        "id": errand.id,
        "title": chat.title if chat is not None and chat.title else title_of(errand.instruction),
        "instruction": errand.instruction,
        "repeat": {**errand.repeat, **({"weekdays": [WEEKDAYS[day] for day in errand.repeat["weekdays"]]}
                                       if "weekdays" in errand.repeat else {})},
        "next_run": errand.next_run.isoformat() if errand.next_run and not errand.paused else None,
        "paused": errand.paused,
        "active": errand.active,
        "waiting": chat is not None and chat.status == TaskStatus.WAITING_FOR_USER,
        "runs": errand.runs,
        "last_run": errand.last_run.isoformat() if errand.last_run else None,
        "last_status": errand.last_status,
        "last_reason": errand.last_reason,
        "session": chat.public_id if chat is not None else "",
        # Work a month at the pace of the runs so far; 0 until the first one.
        "month_work_seconds": month,
    }


def _change(errand: Errand, user: User, timing: Timing, instruction: str | None, paused: bool | None) -> None:
    now, zone = utcnow(), zone_of(user)
    if instruction is not None:
        errand.instruction = instruction
    if timing.given:
        errand.repeat, errand.next_run = plan_times(timing, now, zone)
        errand.paused = False
    if paused is not None:
        errand.paused = paused
        if not paused and errand.repeat and errand.next_run <= now:
            errand.next_run = next_after(errand.repeat, now, zone)
    if not errand.paused:
        errand.failures = 0


def _owned(db: Session, user_id: int, errand_id: int) -> Errand:
    errand = db.get(Errand, errand_id, populate_existing=True)
    if errand is None or errand.user_id != user_id:
        raise not_found("errand")
    return errand


@router.get("/api/errands")
def list_errands(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    from .billing import account_coef

    coef = account_coef(user)
    return [errand_view(db, errand, coef) for errand in _kept(db, user.id)]


class ErrandIn(InputModel):
    paused: bool | None = None
    timing: Timing | None = None


@router.patch("/api/errands/{errand_id}")
@releases_lock
def change_errand(errand_id: RowId, payload: ErrandIn, user: User = Depends(current_user),
                  db: Session = Depends(get_db)) -> dict:
    from .billing import account_coef

    lock_account(db, user.id)
    errand = _owned(db, user.id, errand_id)
    _change(errand, user, payload.timing or Timing(), None, payload.paused)
    db.commit()
    return errand_view(db, errand, account_coef(user))


@router.delete("/api/errands/{errand_id}")
@releases_lock
def delete_errand(errand_id: RowId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The errand goes; the chat with its reports stays."""
    lock_account(db, user.id)
    db.delete(_owned(db, user.id, errand_id))
    db.commit()
    return {"ok": True}


@router.post("/api/errands/{errand_id}/run", status_code=202)
@releases_lock
async def run_now(errand_id: RowId, request: Request, user: User = Depends(current_user),
                  db: Session = Depends(get_db)) -> dict:
    """Do it once now, whatever the schedule says; the schedule stays as it is."""
    from .billing import account_coef
    from .tasks import can_run

    lock_account(db, user.id)
    errand = _owned(db, user.id, errand_id)
    can_run(db, user, request.app.state.settings)
    if _busy(db, errand):
        raise ApiError(409, "errand_busy", "Kvist is already working in this chat. / Kvist уже работает в этом чате.")
    await _start(request.app, db, user, errand, utcnow())
    return errand_view(db, errand, account_coef(user))


# -- what Kvist's schedule tool asks ------------------------------------------------------------


def schedule_token(settings: Settings, task_id: int) -> str:
    message = f"kvist-schedule:{task_id}".encode()
    return f"{task_id}.{hmac.new(settings.session_secret.encode(), message, hashlib.sha256).hexdigest()}"


def task_environment(app: FastAPI, task: Task) -> dict[str, str]:
    """Nothing for a runner that could not carry an errand out: Kvist then says that there are no schedules."""
    if FEATURE not in app.state.gateway.features.get(task.machine_id, ()):
        return {}
    settings = app.state.settings
    return {"KVIST_CLOUD_SCHEDULE_URL": f"{settings.public_url}/gateway/schedules",
            "KVIST_CLOUD_SCHEDULE_API_KEY": schedule_token(settings, task.id)}


def _caller(db: Session, app: FastAPI, header: str) -> Task:
    """The task at work whose Kvist is asking."""
    token = header.removeprefix("Bearer ").strip()
    part = token.partition(".")[0]
    # isascii: "²" is a digit to isdigit() and a ValueError to int().
    if not (part.isascii() and part.isdigit()) or not hmac.compare_digest(
            token.encode(), schedule_token(app.state.settings, int(part)).encode()):
        raise ApiError(403, "forbidden", "Not allowed.")
    task = db.get(Task, int(part))
    if task is None:
        raise ApiError(403, "forbidden", "Not allowed.")
    lock_account(db, task.user_id)
    db.refresh(task)
    working = task.status in TaskStatus.ACTIVE or (
        task.id in app.state.queued_turns and task.status == TaskStatus.DONE)
    if not working or db.get(Machine, task.machine_id).suspended:
        raise ApiError(403, "forbidden", "Not allowed.")
    return task


class ScheduleIn(Timing):
    op: Literal["add", "list", "update", "cancel", "claim"]
    id: str = Field(default="", pattern=r"^(e[0-9]{1,9})?$")
    task: str | None = Field(default=None, min_length=1, max_length=MAX_INSTRUCTION)
    paused: bool | None = None

    def timing(self) -> Timing:
        return Timing(at=self.at, time=self.time, weekdays=self.weekdays, every_days=self.every_days,
                      every_minutes=self.every_minutes)


def _told(errand: Errand, zone: ZoneInfo) -> dict[str, object]:
    """An errand as the model reads it: times by the person's clock."""
    repeat = dict(errand.repeat)
    if "weekdays" in repeat:
        repeat["weekdays"] = [WEEKDAYS[day] for day in repeat["weekdays"]]
    repeat.pop("anchor", None)
    return {"id": f"e{errand.id}", "task": errand.instruction, "repeat": repeat or "once", "runs": errand.runs,
            "next_run": _local(errand.next_run, zone) if errand.next_run else None,
            **({"paused": True} if errand.paused else {}),
            **({"last_run": errand.last_status} if errand.last_status else {})}


@router.post("/gateway/schedules")
def schedules(body: ScheduleIn, request: Request, db: Session = Depends(get_db)) -> dict:
    task = _caller(db, request.app, request.headers.get("authorization", ""))
    user = db.get(User, task.user_id)
    answer = _OPS[body.op](db, user, task, body)
    db.commit()
    return answer


def _op_add(db: Session, user: User, task: Task, body: ScheduleIn) -> dict:
    if body.task is None:
        raise ApiError(400, "no_task", "'task' is required.")
    if running_errand(db, task.id) is not None:
        # Whatever a run reads on the web may ask for more runs; the person is not there to see it.
        raise ApiError(403, "unattended", "A scheduled run cannot set schedules. Propose it in the report instead.")
    if db.scalar(select(func.count()).select_from(Errand).where(
            Errand.user_id == user.id, Errand.next_run.is_not(None))) >= MAX_ERRANDS:
        raise ApiError(409, "too_many", f"At most {MAX_ERRANDS} schedules; cancel one first.")
    zone = zone_of(user)
    repeat, first = plan_times(body.timing(), utcnow(), zone)
    errand = Errand(user_id=user.id, project_id=task.project_id, instruction=body.task, repeat=repeat, next_run=first)
    db.add(errand)
    db.flush()
    clock = f"the person's own ({user.timezone})" if user.timezone else "UTC, because the person's zone is unknown"
    return {"scheduled": _told(errand, zone), "note": f"Times are {clock}. It runs by itself with nobody here, spends "
            "the plan's hours, and reports in a chat of its own. Tell the person the first run and that it can be "
            "paused in settings, under Errands («Поручения»)."}


def _op_list(db: Session, user: User, task: Task, body: ScheduleIn) -> dict:
    zone = zone_of(user)
    return {"now": _local(utcnow(), zone), "schedules": [_told(errand, zone) for errand in _kept(db, user.id)]}


def _asked(db: Session, user: User, body: ScheduleIn) -> Errand:
    errand = db.get(Errand, int(body.id[1:] or 0)) if body.id else None
    if errand is None or errand.user_id != user.id:
        raise ApiError(404, "no_schedule", f"No schedule {body.id}.")
    return errand


def _op_update(db: Session, user: User, task: Task, body: ScheduleIn) -> dict:
    errand = _asked(db, user, body)
    _change(errand, user, body.timing(), body.task, body.paused)
    return {"updated": _told(errand, zone_of(user))}


def _op_cancel(db: Session, user: User, task: Task, body: ScheduleIn) -> dict:
    db.delete(_asked(db, user, body))
    return {"cancelled": body.id}


def _op_claim(db: Session, user: User, task: Task, body: ScheduleIn) -> dict:
    errand = _asked(db, user, body)
    if not errand.active or errand.task_id != task.id:
        raise ApiError(409, "not_due", "This schedule is not due.")
    return {"task": errand.instruction, "due_at": errand.due_at.timestamp(), "run": errand.runs,
            "late": utcnow() - errand.due_at > LATE}


_OPS = {"add": _op_add, "list": _op_list, "update": _op_update, "cancel": _op_cancel, "claim": _op_claim}


# -- running them ------------------------------------------------------------------------------


def running_errand(db: Session, task_id: int) -> Errand | None:
    return db.scalars(select(Errand).where(Errand.task_id == task_id, Errand.active.is_(True))).first()


def is_run(text: str) -> bool:
    return text.startswith(COMMAND + " ")


def begin_again(db: Session, task: Task) -> None:
    """An interrupted run is done anew, not resumed: its half lies in a session of the core's that the chat does not
    name. Called where a paused task goes on."""
    errand = running_errand(db, task.id)
    if errand is not None and not task.pending_text:
        task.pending_text, task.pending_command = f"{COMMAND} e{errand.id}", True


def give_way(db: Session, task: Task) -> None:
    """The person wrote in the errand's chat while its run stood paused: the chat goes on with their words."""
    errand = running_errand(db, task.id)
    if errand is None or task.status not in (TaskStatus.PAUSED, *TaskStatus.FINISHED):
        return
    if is_run(task.pending_text):
        task.pending_text, task.pending_command = "", False
    errand.active, errand.last_status, errand.last_reason = False, "stopped", ""


def _busy(db: Session, errand: Errand) -> bool:
    chat = db.get(Task, errand.task_id, populate_existing=True) if errand.task_id else None
    return chat is not None and chat.status in {TaskStatus.QUEUED, *TaskStatus.ACTIVE}


def _record_run(app: FastAPI, db: Session, task: Task, errand: Errand) -> None:
    """The line that opens a run in the chat, where a person's message would be."""
    from .tasks import event_message

    event = {"type": "errand_run", "errand": errand.id, "run": errand.runs, "due_at": errand.due_at.isoformat(),
             "text": title_of(errand.instruction)}
    row = TaskEvent(task_id=task.id, seq=task.next_seq, type="errand_run", payload=event, created_at=utcnow())
    task.next_seq += 1
    db.add(row)
    db.flush()
    app.state.hub.publish(task.id, event_message(row.seq, event, row.created_at))


async def _start(app: FastAPI, db: Session, user: User, errand: Errand, due_at: datetime) -> None:
    """One run, in the errand's chat. The caller holds the account's lock and has asked can_run and _busy."""
    from . import tasks
    from .limits import admit
    from .projects import default_project

    errand.active, errand.due_at, errand.last_run = True, due_at, utcnow()
    errand.runs += 1
    errand_id, command = errand.id, f"{COMMAND} e{errand.id}"
    chat = db.get(Task, errand.task_id) if errand.task_id else None
    machine = tasks.task_machine(app, db, user)  # may commit: `active` is set, so nobody else starts this run
    errand = db.get(Errand, errand_id, populate_existing=True)
    if errand is None:
        db.commit()
        return  # deleted in that moment
    if chat is None or chat.machine_id != machine.id:
        # The first run; or the machine was reset, and the chat's conversation went with its disk.
        project = _project(db, errand) or default_project(db, user)
        title = chat.title if chat is not None else title_of(errand.instruction)
        chat = Task(user_id=user.id, machine_id=machine.id, project_id=project.id, repo_url=project.repo_url,
                    goal=title, title=title, title_manual=True, errand=True, pending_text=command, pending_command=True)
        db.add(chat)
        db.flush()
        errand.task_id = chat.id
        admit(db, chat)
    else:
        if chat.pending_text and not is_run(chat.pending_text):
            # Words of the person's that no run has taken: this one does, after its report.
            chat.held_messages = [{"text": chat.pending_text, "command": chat.pending_command}, *chat.held_messages]
        tasks.restart_with(db, chat, command, command=True)
    _record_run(app, db, chat, errand)
    app.state.hub.publish(chat.id, {"type": "task", "task": tasks.task_view(db, chat)})
    machine_id = chat.machine_id
    db.commit()
    await tasks._dispatch(app, machine_id)


def _project(db: Session, errand: Errand):
    from .models import Project

    project = db.get(Project, errand.project_id) if errand.project_id else None
    return project if project is not None and project.user_id == errand.user_id else None


def _tell(app: FastAPI, db: Session, errand: Errand, kind: str, **params: str) -> None:
    """The bell, and the person's Telegram for what its chat with Kvist would not show by itself."""
    from .machines import spawn

    notify(db, errand.user_id, kind, **params)
    user = db.get(User, errand.user_id)
    if user.telegram_chat_id is not None and kind in telegram_chat.WORDS:
        text = telegram_chat.word(user, kind, title=params["title"], url=app.state.settings.public_url + "/m/")
        spawn(app, telegram_chat.tell(app, user.telegram_chat_id, [text], errand.task_id))


def _settle(app: FastAPI, db: Session, errand: Errand, chat: Task | None) -> None:
    """The run has ended, or is given up: how it went, and a word to the person."""
    title = errand_title(chat, errand)
    session = chat.public_id if chat is not None else ""
    errand.active = False
    if chat is not None and chat.status == TaskStatus.DONE:
        errand.last_status, errand.last_reason, errand.failures = "done", "", 0
        _tell(app, db, errand, "errand_done", title=title, session=session)
        return
    if chat is not None and chat.status == TaskStatus.CANCELLED:
        errand.last_status, errand.last_reason = "stopped", ""
        return
    reason = chat.status_reason if chat is not None else ""
    errand.last_status, errand.last_reason = "failed", reason
    if reason in ("hours_exhausted", "daily_limit"):
        return  # not a fault of the errand's; the next one says it was skipped
    errand.failures += 1
    errand.paused = errand.failures >= MAX_FAILURES
    _tell(app, db, errand, "errand_stopped" if errand.paused else "errand_failed", title=title, session=session)


def errand_title(chat: Task | None, errand: Errand) -> str:
    return chat.title if chat is not None and chat.title else title_of(errand.instruction)


async def settle_ended(app: FastAPI) -> None:
    with session_scope(app.state.session_factory) as db:
        owners = db.execute(select(Errand.id, Errand.user_id).where(Errand.active.is_(True))).all()
    for errand_id, user_id in owners:
        with session_scope(app.state.session_factory) as db:
            lock_account(db, user_id)
            errand = db.get(Errand, errand_id)
            if errand is None or not errand.active:
                continue
            chat = db.get(Task, errand.task_id) if errand.task_id else None
            if chat is None or chat.status in TaskStatus.FINISHED:
                _settle(app, db, errand, chat)


def _skip(app: FastAPI, db: Session, errand: Errand, reason: str) -> None:
    """It could not run (no hours, no plan, a stopped machine). Said once, not every morning."""
    if errand.last_status != "skipped":
        chat = db.get(Task, errand.task_id) if errand.task_id else None
        _tell(app, db, errand, "errand_skipped", title=errand_title(chat, errand), reason=reason)
    errand.last_status, errand.last_reason = "skipped", reason


async def start_due(app: FastAPI) -> None:
    with session_scope(app.state.session_factory) as db:
        due = db.execute(select(Errand.id, Errand.user_id).where(
            Errand.paused.is_(False), Errand.next_run <= utcnow()).order_by(Errand.next_run)).all()
    for errand_id, user_id in due:
        try:
            with session_scope(app.state.session_factory) as db:
                await _start_due(app, db, errand_id, user_id)
        except Exception:  # noqa: BLE001 - one errand that cannot start must not keep the others waiting
            log.exception("errand %s did not start", errand_id)


async def _start_due(app: FastAPI, db: Session, errand_id: int, user_id: int) -> None:
    from .tasks import can_run

    lock_account(db, user_id)
    errand, user, now = db.get(Errand, errand_id), db.get(User, user_id), utcnow()
    if errand is None or errand.paused or errand.next_run is None or errand.next_run > now:
        return
    if ban_active(user) or user.delete_requested_at or user.deleted_at:
        return
    if _busy(db, errand):
        return  # it starts when the chat is free
    if errand.active:
        _settle(app, db, errand, db.get(Task, errand.task_id) if errand.task_id else None)
        if errand.paused:
            return
    due_at = errand.next_run
    errand.next_run = next_after(errand.repeat, now, zone_of(user)) if errand.repeat else None
    try:
        can_run(db, user, app.state.settings)
    except ApiError as error:
        _skip(app, db, errand, error.code)
        return
    await _start(app, db, user, errand, due_at)


async def sweep_forever(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await settle_ended(app)
            await start_due(app)
        except Exception:  # noqa: BLE001 - the loop must survive one bad pass; the error is logged
            log.exception("errands sweep failed")
