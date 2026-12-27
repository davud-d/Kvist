# -*- coding: utf-8 -*-
"""Tasks: their status, derived from Kvist's own events, and the events kept for history."""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from pydantic import Field
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from . import commands, errands, images, ledger
from .auth import ban_active, current_user, session_value, user_from_cookie
from .config import Settings
from .db import get_db, lock_account, releases_lock, session_scope, utcnow
from .errors import ApiError, not_found
from .events import PIECES
from .funnel import record_step
from .keys import BUILTIN_PROVIDER, ensure_default, has_model_access
from .models import Machine, MachineStatus, Project, Task, TaskEvent, TaskStatus, User
from .secrets import redact_obj
from .validation import InputModel, Offset, RowId

router = APIRouter()
GOAL_LIMIT = 20_000
HISTORY_PAGE = 500
MAX_TITLE = 120
# Messages kept for an agent that is still starting; past that the person is asked to wait.
MAX_HELD = 20

# Kept in task_events for the history; everything else (snapshots, deltas) is live only,
# the same split Kvist's own session journal makes.
PERSISTED = frozenset(
    {
        "hello", "route", "plan", "step", "action_result", "job_started", "job_finished", "job_notice",
        "message", "final", "error", "input_request", "input_closed", "stream_start", "stream_commit",
        "reasoning_start", "reasoning_commit", "usage", "session_title", "artifact", "helper", "skill",
        "turn_end", "wake", "command_result", "session", "notice", "sandbox_notice", "task_state", "user",
        "manifest", "errand_run", "remembered",
    }
)
# The page needs commands and optional mention completions. The rest (providers, themes,
# models) is the desktop app's and is large, so it is not kept.
MANIFEST_KEPT = ("slash_commands", "plugin_commands")
# Reasons the runner gives for stopping a task that can be continued later.
PAUSE_REASONS = frozenset(
    {"hours_exhausted", "provider_unavailable", "invalid_key", "command_time_limit", "machine_restarted",
     "machine_sleeping", "machine_suspended", "core_updated", "region_locked", "task_frozen",
     "no_model_for_remote", "daily_limit"}
)
# The server's marks on a task it has asked to pause because the hours ran out (limits.py): asked, and paid for before
# the pause has come. Kept until the run has ended (gateway._exit), so whichever way it ends, the task goes on after a
# payment and never without one. Only the first is a reason the pages have words for; the second stays inside.
HOURS_OUT, HOURS_PAID = "hours_exhausted", "hours_paid"
HOURS_MARKS = frozenset({HOURS_OUT, HOURS_PAID})
STOPPING = PAUSE_REASONS | HOURS_MARKS
# A pause the person made stays theirs when the hours run out as well, or a release is switched: only they end it.
LEAVES_A_PAUSE = (HOURS_OUT, "core_updated")
# The core's own words when the model's provider answered with a client error (400-499) again and again.
MODEL_AWAY = "Agent stopped: the model is unavailable."
MODEL_REFUSED = re.compile(r"Failed to get model response: Error code: 4\d\d")


@event.listens_for(Task.status, "set")
def _stamp_pause(task: Task, value: str, old: object, _initiator: object) -> None:
    """The moment a task is paused, whoever pauses it (events, limits, abuse, the gateway): `resume_after_payment`
    resumes only what waited less than a day. Set here, not at each call site, so no path can forget it."""
    if value == TaskStatus.PAUSED:
        if old != TaskStatus.PAUSED:  # a task already paused keeps the time it was paused at
            task.paused_at = utcnow()
    elif task.paused_at is not None:
        task.paused_at = None


def _finish(task: Task, status: str, reason: str = "") -> None:
    task.status = status
    if reason:
        task.status_reason = reason
    if status in TaskStatus.FINISHED:
        task.finished_at = utcnow()
        if task.status_reason in STOPPING:
            task.status_reason = ""  # it ended before the pause came: there is nothing left to go on with
    if status == TaskStatus.CANCELLED and not task.pending_text:
        # What waited for the work goes with the work the person stopped (not what they wrote after that, `keep`).
        task.held_messages = []


def apply_event(task: Task, event: dict) -> None:
    """Move the task's status the way the event says. Unknown events change nothing."""
    kind = event.get("type")
    # A chat title can arrive after turn_end. Keep any name already chosen by the owner.
    if kind == "session_title":
        title = event.get("title")
        if not task.title_manual and isinstance(title, str) and title.strip():
            task.title = " ".join(title.split())[:MAX_TITLE].rstrip()
        return
    if kind == "wake" and task.status == TaskStatus.DONE:
        # Background work the answer left running ended and the agent took a turn about it.
        task.status = TaskStatus.RUNNING
        task.finished_at = None
        return
    if task.status in TaskStatus.FINISHED:
        return
    if (task.status in (TaskStatus.QUEUED, TaskStatus.STARTING) and (task.pending_text or task.resume_requested)
            and kind != "hello" and event.get("state") not in ("running", "resuming")):
        return  # the last words of the run before: the one asked for begins with its hello
    if kind == "command_result" and event.get("name") not in commands.RUNNER_ONLY:
        # A command ends with this, not with a final: without it a run that was only a command reads as failed.
        task.final_message = str(event.get("message", ""))
        task.outcome = "replied" if event.get("ok") else ""
        return
    if kind == "hello":
        if task.status in (TaskStatus.STARTING, TaskStatus.PAUSED):
            task.status = TaskStatus.RUNNING
            task.outcome = ""
            task.resume_requested = False
        return
    if kind == "task_state":
        _apply_task_state(task, str(event.get("state", "")))
        return
    if kind == "final":
        task.final_message = str(event.get("message", ""))
        task.outcome = str(event.get("outcome", "")) or "done"
        out_of_hours = task.status_reason in HOURS_MARKS
        if task.status_reason == "cancelled":
            _finish(task, TaskStatus.CANCELLED)
        elif task.status_reason in STOPPING and task.outcome != "incomplete" and not event.get("paused"):
            # Kvist finished the work before it saw the pause. Resumed later, it would find nothing to go on with.
            _finish(task, TaskStatus.DONE)
        elif not out_of_hours and task.outcome == "incomplete" and MODEL_REFUSED.search(task.final_message):
            # The agent gave up because the model's provider kept refusing: a setting to fix, not a task to retry.
            _finish(task, TaskStatus.FAILED, "model_refused")
        elif not task.status_reason and task.outcome == "incomplete" and task.final_message.startswith(MODEL_AWAY):
            _finish(task, TaskStatus.FAILED, "model_unavailable")
        elif (task.status_reason in STOPPING or event.get("paused")
              or (task.status == TaskStatus.PAUSED and task.outcome == "incomplete")):
            _finish(task, TaskStatus.PAUSED, task.status_reason or "user")
        else:
            _finish(task, TaskStatus.DONE)
        return
    if kind == "message" and event.get("source", "reply") == "reply":
        # A chat reply ends its turn with no final event (UI_API.md, turn_end): it is the answer.
        task.final_message = str(event.get("markdown", ""))
        task.outcome = task.outcome or "replied"
        return
    if kind == "stream_commit" and str(event.get("text", "")).strip():
        # The same answer when the provider streams it. An empty commit is the end-of-session tag that is
        # never shown: its answer comes as a message or a final.
        task.final_message = str(event["text"])
        task.outcome = task.outcome or "replied"
        return
    if kind == "error" and task.outcome == "replied":
        task.outcome = ""
        return
    if kind == "turn_end" and task.status in (TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER):
        if task.status_reason in HOURS_MARKS and task.outcome:
            _finish(task, TaskStatus.DONE)  # a chat reply that came whole before the pause did
        elif task.status_reason in STOPPING:
            # The runner stopped it on purpose (a wrong key, hours out, ...): it can continue later.
            _finish(task, TaskStatus.PAUSED)
        elif task.outcome:
            _finish(task, TaskStatus.DONE)
        else:
            # A turn that ended with neither a final answer nor a reply ended on an error.
            _finish(task, TaskStatus.FAILED, "agent_error")


def _apply_task_state(task: Task, state: str) -> None:
    if state in ("running", "resuming"):
        task.status = TaskStatus.RUNNING
    elif state == "awaiting_input":
        task.status = TaskStatus.WAITING_FOR_USER
    elif state == "paused":
        _finish(task, TaskStatus.PAUSED, task.status_reason or "user")
    elif state == "cancelled":
        # The person's own cancel is marked "cancelled". Under any other mark it is the runner's: the pause asked for,
        # by the server or by the person, did not come in its time.
        if task.status_reason in STOPPING or task.status_reason == "user":
            _finish(task, TaskStatus.PAUSED)
        else:
            _finish(task, TaskStatus.CANCELLED)
    elif state == "failed":
        _finish(task, TaskStatus.FAILED, "agent_error")


def apply_exit(task: Task, reason: str) -> None:
    """The Kvist process ended; settle a status the events did not."""
    if task.status in TaskStatus.FINISHED:
        return
    if task.status_reason == "cancelled" and (task.status == TaskStatus.PAUSED or reason in PAUSE_REASONS):
        # The person cancelled while a pause was already on its way: a payment must not bring the task back.
        _finish(task, TaskStatus.CANCELLED)
        return
    if task.status == TaskStatus.PAUSED:
        if reason in PAUSE_REASONS and (not task.status_reason
                                        or (task.status_reason == "user" and reason not in LEAVES_A_PAUSE)):
            task.status_reason = reason
        return
    if reason in PAUSE_REASONS:
        # With a mark on it, the hours are why it stopped, whatever ended the process (a restart, a machine asleep).
        theirs = task.status_reason == "user" and reason in LEAVES_A_PAUSE
        _finish(task, TaskStatus.PAUSED, "" if theirs or task.status_reason in HOURS_MARKS else reason)
    elif reason == "cancelled":
        _finish(task, TaskStatus.CANCELLED)
    elif reason == "finished" and task.outcome:
        _finish(task, TaskStatus.DONE)
    elif reason == "finished":
        _finish(task, TaskStatus.FAILED, "agent_error")
    else:
        _finish(task, TaskStatus.FAILED, reason)


def task_view(db: Session, task: Task) -> dict[str, object]:
    used = ledger.task_used_seconds(db, task.id)
    return {
        "id": task.id,
        "public_id": task.public_id,
        **({"delivery": task.delivery} if task.delivery else {}),
        "machine_id": task.machine_id,
        "project_id": task.project_id,
        "goal": task.goal,
        "title": task.title,
        "repo_url": task.repo_url,
        "status": task.status,
        "reason": "" if task.status_reason == HOURS_PAID else task.status_reason,
        "files_made": task.files_made,
        "errand": task.errand,
        # When the task last stopped to wait for the person: a window that opens once per pause keys on it.
        "paused_at": task.paused_at.isoformat() if task.paused_at else None,
        "human_estimate": task.human_estimate,
        "outcome": task.outcome,
        "final_message": task.final_message,
        "used_seconds": used,
        "used_minutes": ledger.minutes(used),
        "created_at": task.created_at.isoformat(),
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
    }


def event_message(seq: int | None, event: dict, at: datetime) -> dict[str, object]:
    """An event as the browser gets it; `at` (Unix seconds) lets the page say how long a turn took."""
    return {"type": "event", "seq": seq, "event": event, "at": at.timestamp()}


def record_user(app: FastAPI, db: Session, task: Task, text: str) -> None:
    """What the person wrote, kept in the task's history like any event: the core's own journal never reaches us."""
    event = redact_obj({"type": "user", "text": text})
    seq = task.next_seq
    task.next_seq += 1
    row = TaskEvent(task_id=task.id, seq=seq, type="user", payload=event, created_at=utcnow())
    db.add(row)
    db.flush()
    app.state.hub.publish(task.id, event_message(seq, event, row.created_at))


def core_session(db: Session, task: Task) -> str:
    """The name Kvist gave this conversation, so a later run of Kvist can switch back into it.

    Every run starts a session of its own (hello); the conversation stays in the one the first run opened,
    and a `session` event (the switch back) names it again.
    """
    rows = db.scalars(
        select(TaskEvent)
        .where(TaskEvent.task_id == task.id, TaskEvent.type.in_(("session", "hello")))
        .order_by(TaskEvent.seq)
    )
    first_hello = ""
    switched = ""
    for row in rows:
        name = str(row.payload.get("session") or "")
        if row.type == "session" and name:
            switched = name
        elif row.type == "hello" and name and not first_hello:
            first_hello = name
    return switched or first_hello


def ingest_event(app: FastAPI, db: Session, task: Task, event: dict) -> str:
    """Store (if it is kept), update the status, fan out. Returns the status before the event."""
    before = task.status
    previous_title = task.title
    # Second line of defence after the runner's own scrub: every secret this process has seen.
    event = redact_obj(event)
    kind = str(event.get("type", ""))
    if kind in ("screen", "order_page"):
        # Live only, and only the whitelisted view with our own address: never the machine's URL or token.
        store = app.state.screens if kind == "screen" else app.state.pages
        view = store.apply(task.id, event)
        if view is not None:
            app.state.hub.publish(task.id, {"type": "event", "seq": None, "event": view})
        return task.status
    if (kind == "hello" or (kind == "task_state" and event.get("state") == "running")) and not stopping(task):
        # Kvist on the machine is up and working, so it has the message that started this turn.
        task.pending_text = ""
        task.start_envelope = ""
        task.pending_command = False
    if kind == "manifest":
        event = {"type": "manifest", **{name: event.get(name) or [] for name in MANIFEST_KEPT},
                 **({"mentions": event["mentions"]} if "mentions" in event else {})}
    seq = None
    at = utcnow()
    if kind in PERSISTED:
        seq = task.next_seq
        task.next_seq += 1
        db.add(TaskEvent(task_id=task.id, seq=seq, type=kind[:40], payload=event, created_at=at))
    apply_event(task, event)
    if kind in ("final", "turn_end"):
        task.files_made = count_files_made(db, task.id)
    db.flush()
    app.state.hub.publish(task.id, event_message(seq, event, at))
    if task.status != before and task.status in TaskStatus.FINISHED:
        app.state.screens.forget_task(task.id)
        app.state.pages.forget_task(task.id)
    if task.status != before or task.title != previous_title:
        app.state.hub.publish(task.id, {"type": "task", "task": task_view(db, task)})
    if task.status != before and task.status == TaskStatus.DONE:
        _first_done(db, task)
    return before


def _first_done(db: Session, task: Task) -> None:
    done_before = db.scalar(
        select(func.count())
        .select_from(Task)
        .where(Task.user_id == task.user_id, Task.status == TaskStatus.DONE, Task.id != task.id)
    )
    if not done_before:
        record_step(db, "first_task_done", user_id=task.user_id)


# -- API ---------------------------------------------------------------------------------


def prepare_text(text: str, limit: int = GOAL_LIMIT) -> images.Prepared:
    """What the person wrote, ready to go on: photos rewritten (images.py), anything else checked for length."""
    try:
        return images.prepare(text, limit)
    except images.ImageError as error:
        raise ApiError(400, "bad_message", str(error)) from error


class TaskIn(InputModel):
    # Photos make a message large: the real limits are images.prepare's, which looks at the text first.
    goal: str = Field(min_length=1, max_length=images.MAX_MESSAGE_CHARS)
    # A task belongs to a project (a folder on the machine). Without one it gets a folder of its own, as it
    # did before projects: the older screens still start tasks that way.
    # The id, or "default" for the person's everyday folder; none means the same.
    project_id: int | Literal["default"] | None = None
    repo_url: str = Field(default="", max_length=500)
    # Paths the person uploaded into the task's project (uploads.py); the message names them as data.
    files: list[str] = Field(default_factory=list, max_length=50)


class MessageIn(InputModel):
    text: str = Field(min_length=1, max_length=images.MAX_MESSAGE_CHARS)
    files: list[str] = Field(default_factory=list, max_length=50)


def _append_to_words(text: str, extra: str) -> str:
    """`extra` after the person's words; a message with photos is an envelope, so it goes into the envelope's text."""
    envelope = images.envelope_of(text)
    if envelope is None:
        return f"{text}\n\n{extra}"
    envelope["text"] = f"{envelope.get('text', '')}\n\n{extra}"
    return json.dumps(envelope, separators=(",", ":"))


def prepare_with_files(
    db: Session, user: User, project: Project | None, prepared: images.Prepared, files: list[str]
) -> images.Prepared:
    """The message for a person who attached uploads. Kvist gets the server's note naming them as data; the person's
    own bubble, the history and the title get their words and a plain list of names (never the note, never a path).

    The words were measured and the photos rewritten before: the lines added here are ours, not the person's length.
    """
    if not files:
        return prepared
    if project is None:
        raise ApiError(400, "bad_files", "This task has no folder for files. / У этой задачи нет папки для файлов.")
    from . import uploads

    note = uploads.files_note(db, user, project, files, user.locale)
    line = uploads.files_line(files, user.locale)
    return images.Prepared(_append_to_words(prepared.forward, note), _append_to_words(prepared.stored, line),
                           f"{prepared.shown}\n\n{line}".strip(), prepared.count)


class CommandIn(InputModel):
    # A name as Kvist's manifest gives it ("memory", "best-of"); the arguments as typed after it.
    name: str = Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9-]*$")
    args: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=20)


class TitleIn(InputModel):
    title: str = Field(max_length=300)



class InputIn(InputModel):
    request_id: str = Field(min_length=1, max_length=200)
    value: str | None = Field(default=None, max_length=GOAL_LIMIT)
    approved: bool | None = None
    # "Always allow": the approval holds for this kind of command in the project from now on.
    remember: bool = False


def owned_task(db: Session, user: User, task_id: int) -> Task:
    task = db.get(Task, task_id)
    if task is None or task.user_id != user.id:
        raise not_found("task")
    return task


def repo_problem(url: str, allow_local: bool) -> str:
    if not url:
        return ""
    if re.fullmatch(r"https://github\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+(?:\.git)?", url):
        return "" if url.rsplit("/", 1)[-1] not in {".", ".."} else "bad_repo"
    if allow_local and urlparse(url).scheme == "file":
        return ""
    return "bad_repo"


def can_run(db: Session, user: User, settings: Settings | None = None) -> None:
    """Raise the reason a task cannot start now, in words the person can act on."""
    if ledger.current_subscription(db, user.id) is None:
        raise ApiError(402, "no_subscription", "Start the trial first. / Сначала начните пробный период.")
    if not ledger.has_hours(db, user.id):
        raise ApiError(402, "no_hours", "Your hours are used up. / Часы закончились.")
    ensure_default(user)
    if not has_model_access(user):
        if user.model_provider == BUILTIN_PROVIDER:
            raise ApiError(400, "model_unavailable", "This model is not available now; pick another. "
                           "/ Эта модель сейчас недоступна, выберите другую.")
        if user.model_provider == "chatgpt":
            raise ApiError(400, "chatgpt_login", "Sign in with ChatGPT again. / Войдите через ChatGPT снова.")
        raise ApiError(400, "no_key", "Add your model key first. / Сначала добавьте ключ модели.")
    from .machines import live_machine, machine_plan

    machine = live_machine(db, user.id)
    if machine_plan(db, user.id).own_machine and machine is None:
        raise ApiError(409, "no_machine", "Connect your machine first. / Сначала подключите свою машину.")
    if machine is not None and machine.suspended:
        raise ApiError(409, "machine_suspended", "The machine is stopped by the administrator. "
                       "/ Машина остановлена администратором.")
    if settings is None:
        return
    from .machines import remote_builtin_refusal

    reason = remote_builtin_refusal(db, settings, user)
    if reason == "no_model_for_remote":
        raise ApiError(400, reason, "This model does not run on your own machine; pick another. "
                       "/ Эта модель не работает на вашей машине, выберите другую.")
    if reason:
        raise ApiError(402, reason, "The hours you bought are used up. / Купленные часы закончились.")


def _machine_for_task(app: FastAPI, db: Session, user: User) -> Machine:
    from .machines import live_machine, new_machine, provision, spawn

    machine = live_machine(db, user.id)
    if machine is not None and (machine.status != MachineStatus.ERROR or machine.provider_ref):
        return machine
    spec = new_machine(app, db, user)
    if machine is not None:
        # Never created at the provider, so nothing to clean up there; retiring the row keeps one machine per user.
        machine.status = MachineStatus.DELETED
        db.execute(update(Task).where(Task.machine_id == machine.id, Task.status.not_in(TaskStatus.FINISHED))
                   .values(machine_id=spec.machine_id))
    db.commit()
    spawn(app, provision(app, spec))
    return db.get(Machine, spec.machine_id)


def task_payload(db: Session, task: Task) -> dict[str, object]:
    view = task_view(db, task)
    view["balance_seconds"] = ledger.balance_seconds(db, task.user_id)
    return view


def task_machine(app: FastAPI, db: Session, user: User) -> Machine:
    """The machine a new task goes to, with the account locked: making one commits and lets the lock go."""
    machine = _machine_for_task(app, db, user)
    lock_account(db, user.id)
    return machine


async def launch(app: FastAPI, db: Session, user: User, task: Task, said: str) -> dict[str, object]:
    """What every new task goes through: a slot or the queue, the person's line in its history, the start."""
    from .limits import admit

    first = not db.scalar(select(func.count()).select_from(Task).where(Task.user_id == user.id))
    db.add(task)
    db.flush()
    admit(db, task)
    record_user(app, db, task, said)
    if first:
        record_step(db, "first_task_started", user_id=user.id)
    db.commit()
    await _dispatch(app, task.machine_id)
    return task_payload(db, task)


@router.post("/api/tasks", status_code=201)
async def create_task(
    payload: TaskIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    app = request.app
    # First of all and cheapest: a photo that is not one is refused before a machine is woken for it.
    prepared = prepare_text(payload.goal.strip())
    lock_account(db, user.id)
    can_run(db, user, app.state.settings)
    from .projects import default_project, owned_project

    if payload.project_id is None and payload.repo_url.strip():
        project = None  # a task that clones its own repository keeps a folder of its own
        repo_url = payload.repo_url.strip()
    else:
        if payload.project_id is None or payload.project_id == "default":
            project = default_project(db, user)
        else:
            project = owned_project(db, user, payload.project_id)
        repo_url = project.repo_url
    prepared = prepare_with_files(db, user, project, prepared, payload.files)
    if repo_problem(repo_url, app.state.settings.allow_local_endpoints):
        raise ApiError(400, "bad_repo", "That is not a repository link. / Это не ссылка на репозиторий.")
    machine = task_machine(app, db, user)
    task = Task(
        user_id=user.id,
        machine_id=machine.id,
        # What names the task: the words; with photos only, a word for the photos.
        goal=prepared.shown or "Photo",
        start_envelope=prepared.forward if prepared.count or payload.files else "",
        repo_url=repo_url,
        project_id=project.id if project is not None else None,
    )
    return await launch(app, db, user, task, prepared.stored)


async def _dispatch(app: FastAPI, machine_id: int) -> None:
    from .gateway import dispatch

    await dispatch(app, machine_id)


@router.get("/api/tasks")
def list_tasks(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict[str, object]]:
    rows = db.scalars(select(Task).where(Task.user_id == user.id).order_by(Task.id.desc()).limit(100))
    return [task_view(db, task) for task in rows]


@router.get("/api/sessions/{public_id}")
def get_session(
    public_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    """A session by the id in its address. Someone else's, or one that does not exist, is the same answer."""
    task = db.scalar(select(Task).where(Task.public_id == public_id, Task.user_id == user.id))
    if task is None:
        raise not_found("session")
    return task_payload(db, task)


@router.get("/api/tasks/{task_id}")
def get_task(task_id: RowId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    return task_payload(db, owned_task(db, user, task_id))


@router.patch("/api/tasks/{task_id}")
@releases_lock
def rename_task(
    task_id: RowId, payload: TitleIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    """The person's own name for the task; empty goes back to the first line of the goal."""
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    title = " ".join(payload.title.split())
    if len(title) > MAX_TITLE:
        raise ApiError(400, "title_too_long", "Make the name shorter. / Сделай название короче.")
    task.title = title
    task.title_manual = bool(title)
    db.commit()
    return task_payload(db, task)


@router.get("/api/tasks/{task_id}/events")
def get_events(
    task_id: RowId, after: Offset = 0, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    owned_task(db, user, task_id)
    rows = list(
        db.scalars(
            select(TaskEvent)
            .where(TaskEvent.task_id == task_id, TaskEvent.seq > after)
            .order_by(TaskEvent.seq)
            .limit(HISTORY_PAGE)
        )
    )
    events = [{"seq": row.seq, "event": row.payload, "at": row.created_at.timestamp()} for row in rows]
    return {"events": events, "more": len(rows) == HISTORY_PAGE}


def _file_writes(db: Session, task_id: int):
    """The task's successful writes (those with a diff), in order."""
    rows = db.scalars(
        select(TaskEvent)
        .where(TaskEvent.task_id == task_id, TaskEvent.type == "action_result")
        .order_by(TaskEvent.seq)
    )
    for row in rows:
        event = row.payload
        if event.get("path") and event.get("ok") and event.get("patch"):
            yield event


def count_files_made(db: Session, task_id: int) -> int:
    """How many different files the task has written so far: the same number the changes list shows."""
    made = {event["path"] for event in _file_writes(db, task_id)}
    ends = select(TaskEvent.payload).where(TaskEvent.task_id == task_id, TaskEvent.type == "turn_end")
    for payload in db.scalars(ends):
        for name in ("presentations", "documents"):  # written by a script, found by the runner
            paths = payload.get(name)
            made.update(path for path in (paths if isinstance(paths, list) else []) if isinstance(path, str))
    return len(made)


# What a person's own guess of the time a task would have cost them is worth, as a lower bound (spec 2.3): "under
# 10 minutes" counts 5, "about an hour" 45 minutes, "half a day or more" 3 hours; "not sure" counts nothing.
ESTIMATE_SECONDS = {"10m": 300, "1h": 2700, "4h": 10800, "unknown": 0}


class EstimateIn(InputModel):
    bucket: Literal["10m", "1h", "4h", "unknown"]


@router.post("/api/tasks/{task_id}/estimate")
def estimate_task(
    task_id: RowId, payload: EstimateIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    task = owned_task(db, user, task_id)
    task.human_estimate = payload.bucket
    db.commit()
    return task_payload(db, task)


def estimated_saved_seconds(db: Session, user_id: int) -> int:
    rows = db.scalars(select(Task.human_estimate).where(Task.user_id == user_id, Task.human_estimate != ""))
    return sum(ESTIMATE_SECONDS.get(bucket, 0) for bucket in rows)


@router.get("/api/tasks/{task_id}/changes")
def get_changes(task_id: RowId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Files the task changed, from the writes' own diffs, in the order they were first touched."""
    owned_task(db, user, task_id)
    files: dict[str, dict] = {}
    for write in _file_writes(db, task_id):
        path = write["path"]
        entry = files.setdefault(path, {"path": path, "lines_added": 0, "lines_removed": 0, "patches": []})
        entry["lines_added"] += int(write.get("lines_added") or 0)
        entry["lines_removed"] += int(write.get("lines_removed") or 0)
        entry["patches"].append(write["patch"])
    return list(files.values())


async def _control(app: FastAPI, task: Task, action: str) -> bool:
    return await app.state.gateway.send(task.machine_id, {"type": "control", "task_id": task.id, "action": action})


@router.post("/api/tasks/{task_id}/cancel")
@releases_lock
async def cancel_task(
    task_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    if task.status in TaskStatus.FINISHED:
        return task_payload(db, task)
    task.pending_text, task.pending_command, task.held_messages = "", False, []
    if task.status in (TaskStatus.QUEUED, TaskStatus.PAUSED) or (
        task.status == TaskStatus.STARTING and task.started_at is None
    ):
        held_slot = task.status == TaskStatus.STARTING
        _finish(task, TaskStatus.CANCELLED, "cancelled")
        db.commit()
        request.app.state.hub.publish(task.id, {"type": "task", "task": task_view(db, task)})
        if held_slot:
            from .limits import admit_queued

            await admit_queued(request.app, task.machine_id)
        return task_payload(db, task)
    task.status_reason = "cancelled"
    db.commit()
    if not await _control(request.app, task, "cancel"):
        # No runner to tell: the process is gone with it, so the task is over.
        from .limits import admit_queued

        _finish(task, TaskStatus.CANCELLED)
        db.commit()
        await admit_queued(request.app, task.machine_id)
    return task_payload(db, task)


@router.post("/api/tasks/{task_id}/pause")
async def pause_task(
    task_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    if task.status not in (TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER):
        raise ApiError(409, "not_running", "The task is not running. / Задача сейчас не выполняется.")
    task.status_reason = "user"
    db.commit()
    await _control(request.app, task, "pause")
    return task_payload(db, task)


@router.post("/api/tasks/{task_id}/resume")
async def resume_task(
    task_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    if task.status != TaskStatus.PAUSED:
        raise ApiError(409, "not_paused", "Only a paused task can continue. / Продолжить можно только задачу на паузе.")
    can_run(db, user)
    _go_on(db, task)
    db.commit()
    await _dispatch(request.app, task.machine_id)
    return task_payload(db, task)


def _go_on(db: Session, task: Task) -> None:
    """A paused task continues: from its checkpoint, or from its own words when Kvist never got them."""
    from .limits import _has_run, admit

    task.status_reason = ""
    errands.begin_again(db, task)
    task.resume_requested = _has_run(db, task)
    task.started_at = None
    admit(db, task)


def restart_with(db: Session, task: Task, text: str, command: bool = False) -> None:
    """The session goes on in a new run of Kvist: it switches back into the conversation and takes `text`
    (a slash command for Kvist when `command`)."""
    from .limits import admit

    task.pending_text = text
    task.pending_command = command
    task.resume_requested = False
    task.status_reason = ""
    task.outcome = ""
    task.final_message = ""
    task.finished_at = None
    task.started_at = None
    admit(db, task)


@router.post("/api/tasks/{task_id}/messages")
async def post_message(
    task_id: RowId,
    payload: MessageIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Another message in the conversation. A task is a session: it takes as many as the hours allow."""
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    text = payload.text.strip()
    if not text:
        raise ApiError(400, "empty", "Write something first. / Сначала напишите что-нибудь.")
    project = db.get(Project, task.project_id) if task.project_id is not None else None
    prepared = prepare_with_files(db, user, project, prepare_text(text), payload.files)
    return await deliver(request.app, db, user, task, prepared)


@router.post("/api/tasks/{task_id}/commands")
async def post_command(
    task_id: RowId,
    payload: CommandIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """A slash command of Kvist's (`/memory forget …`) run in the task's session, as the desktop app runs it:
    its dialogs come as the task's questions. What the cloud takes away (commands.py) is refused here too."""
    from . import commands

    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    if not commands.allowed(commands.plan_of(db, user), payload.name):
        raise ApiError(
            403, "command_unavailable", "This command is not available here. / Эта команда здесь недоступна."
        )
    line = " ".join(["/" + payload.name, *payload.args])
    return await deliver(request.app, db, user, task, prepare_text(line), command=True)


class ForgetIn(InputModel):
    line_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


@router.post("/api/tasks/{task_id}/forget")
async def forget_line(
    task_id: RowId,
    payload: ForgetIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Take back a line Kvist noted about the person, from the place in the chat that told of it."""
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    prepared = replace(prepare_text(f"/memory undo {payload.line_id}"), stored="")
    return await deliver(request.app, db, user, task, prepared, command=True)


async def send_held(app: FastAPI, machine_id: int, task_id: int) -> None:
    """The agent has begun its turn: what was written while it was starting goes to it, in order, and Kvist queues it.

    Not at its hello: until the turn has begun the runner may still be switching it back into the conversation, and
    a message sent then would overtake the one the run was started for.
    """
    with session_scope(app.state.session_factory) as db:
        task = db.get(Task, task_id)
        if task is None or task.machine_id != machine_id or not task.held_messages:
            return
        held, task.held_messages = list(task.held_messages), []
    for index, message in enumerate(held):
        sent = {"type": "message", "task_id": task_id, "text": message["text"]}
        if message.get("command"):
            sent["command"] = True
        if await app.state.gateway.send(machine_id, sent):
            continue
        # The machine went away: the rest waits for the next run.
        with session_scope(app.state.session_factory) as db:
            task = db.get(Task, task_id)
            if task is not None:
                task.held_messages = [*held[index:], *task.held_messages]
        return


def stopping(task: Task) -> bool:
    """The person stopped the work and its run has not ended yet."""
    return task.status in TaskStatus.ACTIVE and task.status_reason == "cancelled"


def keep(task: Task, message: dict) -> None:
    """Words nobody can take now. After a stop they begin the next run (gateway._exit), else they wait their turn."""
    if stopping(task) and not task.pending_text:
        task.pending_text, task.pending_command = message["text"], message["command"]
    else:
        task.held_messages = [*task.held_messages, message]


def start_what_followed_the_stop(db: Session, task: Task) -> bool:
    """The stopped run has ended: what the person wrote after the stop begins the next one."""
    if task.status != TaskStatus.CANCELLED or not task.pending_text:
        return False
    restart_with(db, task, task.pending_text, task.pending_command)
    return True


def _take_up(db: Session, task: Task, message: dict) -> None:
    """A new run begins: with the words Kvist never got, if there are any, and `message` after them."""
    from .limits import _has_run

    errands.give_way(db, task)
    unseen = task.pending_text
    if not unseen and task.status in (TaskStatus.PAUSED, TaskStatus.FAILED) and not _has_run(db, task):
        unseen = task.start_envelope or task.goal
    if unseen:
        if message["text"] != unseen:  # after a failed start the pages ask to send it again: once is enough
            keep(task, message)
        task.outcome, task.final_message, task.finished_at = "", "", None
        _go_on(db, task)
        return
    first, *task.held_messages = [*task.held_messages, message]
    restart_with(db, task, first["text"], bool(first.get("command")))


def _record_said(app: FastAPI, db: Session, task: Task, prepared: images.Prepared) -> None:
    if prepared.stored:  # nothing for a button of the page's: the person said no words
        record_user(app, db, task, prepared.stored)


async def deliver(
    app: FastAPI, db: Session, user: User, task: Task, prepared: images.Prepared, command: bool = False
) -> dict[str, object]:
    """Gives the running Kvist the message (or command), or starts it again in the conversation to take it."""
    can_run(db, user, app.state.settings)
    words = {"text": prepared.forward, "command": command}
    if len(task.held_messages) >= MAX_HELD:
        raise ApiError(
            409,
            "not_ready",
            "The agent is still starting, and many messages already wait for it. "
            "/ Агент ещё запускается, и его уже ждёт много сообщений.",
        )
    # While older ones wait, a new one waits behind them; and a run that is being stopped takes nothing more.
    if task.status in (TaskStatus.QUEUED, TaskStatus.STARTING) or stopping(task) or (
        task.held_messages and task.status in (TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER)
    ):
        keep(task, words)
        _record_said(app, db, task, prepared)
        db.commit()
        return task_payload(db, task)
    if task.status in (TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER):
        # Kvist queues a goal that arrives during a turn and takes it when the turn ends.
        db.commit()
        message = {"type": "message", "task_id": task.id, "text": prepared.forward}
        if command:
            message["command"] = True
        delivered = await app.state.gateway.send(task.machine_id, message)
        if not delivered:
            raise ApiError(503, "machine_offline", "The machine is not reachable. / Машина недоступна.")
        _catch_up(db, task)
        _record_said(app, db, task, prepared)
        db.commit()
        return task_payload(db, task)
    _take_up(db, task, words)
    _record_said(app, db, task, prepared)
    db.commit()
    await _dispatch(app, task.machine_id)
    return task_payload(db, task)


def _catch_up(db: Session, task: Task) -> None:
    """After a wait for the machine: its events were stored meanwhile, so the task read before is out of date, and
    the next event would take a number that is already used."""
    lock_account(db, task.user_id)
    db.refresh(task)


@router.post("/api/tasks/{task_id}/input")
async def answer_input(
    task_id: RowId,
    payload: InputIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    task = owned_task(db, user, task_id)
    if task.status != TaskStatus.WAITING_FOR_USER:
        raise ApiError(409, "not_waiting", "The agent is not waiting for an answer. / Агент сейчас ничего не ждёт.")
    can_run(db, user)
    response: dict[str, object] = {"request_id": payload.request_id}
    if payload.approved is not None:
        response["approved"] = payload.approved
        if payload.approved and payload.remember:
            response["remember"] = True
    else:
        response["value"] = payload.value
    db.commit()
    delivered = await request.app.state.gateway.send(
        task.machine_id, {"type": "input_response", "task_id": task.id, "response": response}
    )
    if not delivered:
        raise ApiError(503, "machine_offline", "The machine is not reachable. / Машина недоступна.")
    # The core closes a request itself only on a timeout or a cancel. Without this line an answered one stays "open"
    # in the stored history and every page that reloads it asks the person the same question again.
    _catch_up(db, task)
    closed = {"type": "input_closed", "request_id": payload.request_id, "reason": "answered"}
    ingest_event(request.app, db, task, closed)
    db.commit()
    return {"ok": True}


def _same_origin(socket: WebSocket, public_url: str) -> bool:
    origin = socket.headers.get("origin")
    # Browsers always send Origin on a WebSocket; a missing one is a non-browser client with the cookie.
    return origin is None or origin.rstrip("/") == public_url


def _still_unfinished(texts: list[dict], event: dict) -> list[dict]:
    """The texts still being written after ``event``."""
    if event.get("type") == "turn_end":
        return []
    return [text for text in texts
            if (PIECES[text["type"]], text["stream_id"]) != (event.get("type"), event.get("stream_id"))]


@router.websocket("/api/tasks/{task_id}/stream")
async def stream(socket: WebSocket, task_id: RowId, after: Offset = 0) -> None:
    """History after ``after``, then live events, until the browser goes away."""
    app = socket.app
    settings = app.state.settings
    if not _same_origin(socket, settings.public_url):
        await socket.close(code=4403)
        return
    with session_scope(app.state.session_factory) as db:
        user = user_from_cookie(db, settings, session_value(socket.cookies))
        task = db.get(Task, task_id)
        allowed = (user is not None and not ban_active(user) and task is not None
                   and task.user_id == user.id)
    if not allowed:
        await socket.close(code=4401)
        return
    await socket.accept()
    # Subscribe before reading the history, so nothing falls between the two; the browser drops
    # a live event whose seq it already has.
    queue = app.state.hub.subscribe(task_id)
    unfinished = app.state.hub.unfinished(task_id)
    try:
        with session_scope(app.state.session_factory) as db:
            task = db.get(Task, task_id)
            # Events stored from here on arrived after `unfinished` was taken, and may have ended one of its texts.
            joined_at = task.next_seq
            await socket.send_json({"type": "task", "task": task_payload(db, task)})
            rows = db.scalars(
                select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.seq > after).order_by(TaskEvent.seq)
            )
            for row in rows:
                await socket.send_json(event_message(row.seq, row.payload, row.created_at))
                if row.seq >= joined_at:
                    unfinished = _still_unfinished(unfinished, row.payload)
        await socket.send_json({"type": "history_end"})
        for pending in unfinished:
            await socket.send_json({"type": "event", "seq": None, "event": pending})
        # Screens and order pages are live only: a page that joins late is told which are open (owner only, as above).
        for view in (*app.state.screens.views(task_id), *app.state.pages.views(task_id)):
            await socket.send_json({"type": "event", "seq": None, "event": view})
        receiver = asyncio.create_task(_drain_browser(socket))
        try:
            while not receiver.done():
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    break
                await socket.send_json(getter.result())
        finally:
            receiver.cancel()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        app.state.hub.unsubscribe(task_id, queue)
        # The browser is often gone by now (tab closed, laptop asleep, Ctrl+C on the server): closing then
        # raises WebSocketDisconnect, which is not news and must not reach the log as a traceback.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await socket.close()


async def _drain_browser(socket: WebSocket) -> None:
    """The browser sends nothing we need; reading tells us when it leaves."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            await socket.receive_text()
