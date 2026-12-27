# -*- coding: utf-8 -*-
"""WebSocket for runners. The machine dials out; it never accepts a connection.

Runner → server: hello, heartbeat, event, task_reason, task_exit, export_done, upload_done, page_answer, connections.
Server → runner: start_task, input_response, control, export, chatgpt_access, upload_chunk, page_call,
forget_connection.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from . import (
    chatgpt,
    commands,
    delivery,
    errands,
    exports,
    ledger,
    limits,
    mail,
    pages,
    plans,
    projects,
    regions,
    screens,
    search,
    services,
    tasks,
    telegram_chat,
    updates,
    uploads,
)
from .chatgpt import ChatGPTError
from .config import Settings
from .db import lock_account, session_scope, utcnow
from .keys import (
    BUILTIN_PROVIDER,
    BUILTIN_WIRES,
    builtin_environment_for,
    ensure_default,
    has_model_access,
    kvist_environment,
    settle_region,
)
from .llm_catalog import catalog
from .machines import is_blocked, remote_builtin_environment, remote_builtin_refusal, spawn, wake
from .models import Machine, MachineStatus, Project, Task, TaskStatus, User
from .secrets import SecretError

log = logging.getLogger("kvist_cloud.gateway")
router = APIRouter()
POLICY_VIOLATION = 4401
# A token is renewed when less than ten minutes of it is left (chatgpt.RENEW_BEFORE_SECONDS), so looking this
# often means a machine never holds one that is about to end.
CHATGPT_PUSH_SECONDS = 240.0
REPLACED = 4000


class Gateway:
    """The live runner connections, one per machine."""

    def __init__(self) -> None:
        self.sockets: dict[int, WebSocket] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        # The ChatGPT access token each machine was last given, so only a changed one is sent again.
        self.lent: dict[int, str] = {}
        self.probes: dict[int, tuple[str, asyncio.Event]] = {}
        # What each connected runner says it can do (hello "features"); an old runner says nothing.
        self.features: dict[int, frozenset[str]] = {}
        # Uploads waiting for a runner's acknowledgement: upload id -> (machine id, future).
        self.upload_waiters: dict[str, tuple[int, asyncio.Future]] = {}
        # Order page calls waiting for their page_answer: call id -> (machine id, task id, future).
        self.page_waiters: dict[str, tuple[int, int, asyncio.Future]] = {}
        # Requests waiting for a site to be forgotten: future -> (machine id, service).
        self.forget_waiters: dict[asyncio.Future, tuple[int, str]] = {}

    async def responsive(self, machine_id: int) -> bool:
        nonce, reply = secrets.token_hex(12), asyncio.Event()
        self.probes[machine_id] = nonce, reply
        try:
            async with asyncio.timeout(5):
                if not await self.send(machine_id, {"type": "migration_ping", "nonce": nonce}):
                    return False
                await reply.wait()
                return True
        except TimeoutError:
            return False
        finally:
            self.probes.pop(machine_id, None)

    def attach(self, machine_id: int, socket: WebSocket) -> WebSocket | None:
        previous = self.sockets.get(machine_id)
        self.sockets[machine_id] = socket
        self._locks.setdefault(machine_id, asyncio.Lock())
        return previous

    def detach(self, machine_id: int, socket: WebSocket) -> bool:
        if self.sockets.get(machine_id) is socket:
            del self.sockets[machine_id]
            self.lent.pop(machine_id, None)
            self.features.pop(machine_id, None)
            for owner, waiter in self.upload_waiters.values():
                if owner == machine_id and not waiter.done():
                    waiter.set_result({"ok": False, "error": "disconnected"})
            for owner, _task_id, waiter in self.page_waiters.values():
                if owner == machine_id and not waiter.done():
                    waiter.set_result(None)
            for waiter, (owner, _service) in self.forget_waiters.items():
                if owner == machine_id and not waiter.done():
                    waiter.set_result(False)
            return True
        return False

    def connected(self, machine_id: int) -> bool:
        return machine_id in self.sockets

    async def send(self, machine_id: int, message: dict) -> bool:
        socket = self.sockets.get(machine_id)
        if socket is None:
            return False
        async with self._locks[machine_id]:
            try:
                await socket.send_json(message)
            except (WebSocketDisconnect, RuntimeError, OSError):
                return False
        return True


def start_message(app: FastAPI, db: Session, task: Task, chatgpt_access: dict | None = None) -> dict | None:
    """Everything the runner needs for one task, the decrypted key included. None: cannot start.

    ``chatgpt_access`` is the customer's short-lived ChatGPT token, for a customer who signed in instead of
    pasting a key; without it such a task cannot start.
    """
    user = db.get(User, task.user_id)
    if user is None:
        return None
    ensure_default(user)
    settle_region(db, user)
    if not has_model_access(user):
        return None
    key = ""
    headers: dict[str, str] = {}
    builtin = None
    if user.model_provider == BUILTIN_PROVIDER:
        builtin = catalog().model(user.model_name)
        if builtin.vendor not in BUILTIN_WIRES or regions.locked(db, user.id, builtin.vendor, utcnow()):
            log.warning("task %s: built-in model %s is not served to this account", task.id, builtin.id)
            return None
    elif user.model_provider == chatgpt.PROVIDER_ID:
        if chatgpt_access is None:
            return None
    else:
        try:
            key = app.state.vault.decrypt(user.model_key_enc)
            if user.model_headers_enc:
                headers = json.loads(app.state.vault.decrypt(user.model_headers_enc))
        except (SecretError, ValueError):
            log.error("task %s: the stored key or headers cannot be decrypted", task.id)
            return None
    settings = app.state.settings
    subscription = ledger.current_subscription(db, user.id)
    if subscription is None or not ledger.has_hours(db, user.id):
        return None
    plan = plans.get_plan(subscription.plan)
    # What the task will be charged by, fixed at its start (llm_auth reads it; later model switches do not move it).
    remote_env = None
    if builtin is not None and plan.own_machine:
        remote_env = remote_builtin_environment(db, settings, task, builtin, user)
        if remote_env is None:
            log.warning("task %s: built-in model %s cannot run on this Remote account", task.id, builtin.id)
            return None
    # A Remote task has no model id: its calls carry the machine's key and are never charged by its clock.
    task.model_id = builtin.id if builtin and remote_env is None else ""
    task.model_coef = builtin.coef if builtin and remote_env is None else 1
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is not None:
        # A project's tasks share its folder, so each keeps its conversation in a session of its own, named
        # for the task: a first run opens it, a later one switches back into it.
        session = f"task-{task.id}"
    else:
        session = tasks.core_session(db, task) if task.pending_text else ""
    # A task the server made to connect a site begins with Kvist's own command (services.py).
    connecting = not task.pending_text and task.start_envelope in services.CONNECT_STARTS
    return {
        "type": "start_task",
        "task_id": task.id,
        # The first goal starts the task; what was written later goes into the same conversation.
        "goal": task.pending_text or task.start_envelope or task.goal,
        "folder": project.folder if project is not None else "",
        "session": session,
        # An errand's first run opens its chat's conversation: there is none to go back to yet.
        "follow_up": bool(task.pending_text) and (not errands.is_run(task.pending_text) or limits.was_up(db, task)),
        # A slash command for Kvist, not a message: one the person ran (tasks.post_command), or the sign-in above.
        "command": connecting or (bool(task.pending_text) and task.pending_command),
        # Kvist starts without what the cloud runs itself or the plan does not include (commands.py).
        "commands_off": commands.commands_off(plan.id),
        "repo_url": task.repo_url,
        "github_token": app.state.vault.decrypt(user.github_token_enc) if user.github_token_enc else "",
        "resume": task.resume_requested,
        "env": {
            **(remote_env if remote_env is not None
               else builtin_environment_for(settings, task, builtin, user) if builtin
               else kvist_environment(user, key, headers)),
            **search.task_environment(settings, task.machine_id),
            **mail.task_environment(settings, user, task),
            **errands.task_environment(app, task),
            **({"KVIST_CLOUD_MEMORY": user.memory} if user.memory else {}),
        },
        **({"chatgpt": chatgpt_access} if chatgpt_access is not None else {}),
        "limits": {
            "command_seconds": plan.command_minutes * 60,
            "background_seconds": plan.background_minutes * 60,
            "vcpu": plan.vcpu,
            "memory_gb": plan.memory_gb,
            "hours_grace_seconds": settings.hours_grace_seconds,
            "provider_outage_seconds": settings.provider_outage_seconds,
            "allow_local_repos": settings.allow_local_endpoints,
        },
    }


async def _chatgpt_access(app: FastAPI, machine_id: int) -> dict | None:
    """The owner's ChatGPT token for this machine, or None (not their choice, or the sign-in is gone).

    Fetched before any database transaction is opened: renewing it talks to OpenAI and writes the new token.
    """
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        user = db.get(User, machine.user_id) if machine is not None else None
        if user is None or user.model_provider != chatgpt.PROVIDER_ID:
            return None
        user_id = user.id
    try:
        return await chatgpt.lent_access(app, user_id)
    except ChatGPTError as error:
        log.warning("machine %s: no ChatGPT access to hand out (%s)", machine_id, error.code)
        return None


async def push_chatgpt_tokens(app: FastAPI) -> None:
    """Gives every connected machine of a ChatGPT customer a renewed token before the one it holds runs out."""
    gateway: Gateway = app.state.gateway
    with session_scope(app.state.session_factory) as db:
        machine_ids = list(
            db.scalars(
                select(Machine.id)
                .join(User, User.id == Machine.user_id)
                .where(User.model_provider == chatgpt.PROVIDER_ID, Machine.connected.is_(True))
            )
        )
    for machine_id in machine_ids:
        if not gateway.connected(machine_id):
            continue
        access = await _chatgpt_access(app, machine_id)
        if access is None or gateway.lent.get(machine_id) == access["access_token"]:
            continue
        if await gateway.send(machine_id, {"type": "chatgpt_access", **access}):
            gateway.lent[machine_id] = str(access["access_token"])


async def push_chatgpt_forever(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(CHATGPT_PUSH_SECONDS)
        try:
            await push_chatgpt_tokens(app)
        except Exception:  # noqa: BLE001 - the loop must survive one bad pass; the error is logged
            log.exception("handing out ChatGPT tokens failed")


async def dispatch(app: FastAPI, machine_id: int, known: set[int] | None = None) -> None:
    """Send every task waiting to start on this machine; wake the machine if it is not here."""
    if not app.state.gateway.connected(machine_id):
        spawn(app, wake(app, machine_id))
        return
    if updates.is_applying(app, machine_id):
        # The runner is switching to a new release and restarts; its hello dispatches what waits.
        return
    access = await _chatgpt_access(app, machine_id)
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        if machine is None or is_blocked(db, machine):
            return
        lock_account(db, machine.user_id)
        waiting = list(
            db.scalars(
                select(Task).where(Task.machine_id == machine_id, Task.status == TaskStatus.STARTING).order_by(Task.id)
            )
        )
        messages = []
        for task in waiting:
            if task.started_at is not None and (known is None or task.id in known):
                continue
            if not ledger.has_hours(db, task.user_id):
                # Hours can run out between admission and start; Continue picks it up after a purchase.
                tasks.apply_exit(task, "hours_exhausted")
                app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
                continue
            can_do_errands = errands.FEATURE in app.state.gateway.features.get(machine_id, ())
            if errands.is_run(task.pending_text) and not can_do_errands:
                # An older runner would wait for ever for the end of a command it does not know.
                tasks.apply_exit(task, "runner_outdated")
                app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
                continue
            message = start_message(app, db, task, access)
            if message is None:
                # A ChatGPT sign-in that is gone pauses the task (the customer signs in and continues);
                # a missing key fails it, as before.
                tasks.apply_exit(task, _start_refusal_reason(db, task, app.state.settings))
                app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
                continue
            task.started_at = utcnow()
            messages.append(message)
    for message in messages:
        if not await app.state.gateway.send(machine_id, message):
            log.warning("task %s: start not delivered, it goes again when the runner is back", message["task_id"])


def _start_refusal_reason(db: Session, task: Task, settings: Settings) -> str:
    """Why `start_message` said no: a lost ChatGPT sign-in, a built-in model locked for the region, or no key."""
    owner = db.get(User, task.user_id)
    if owner is None:
        return "no_key"
    if owner.model_provider == chatgpt.PROVIDER_ID:
        return "invalid_key"
    remote = remote_builtin_refusal(db, settings, owner)
    if remote:
        return remote
    builtin = catalog().model(owner.model_name) if owner.model_provider == BUILTIN_PROVIDER else None
    if builtin is not None and regions.locked(db, owner.id, builtin.vendor, utcnow()):
        return "region_locked"
    return "no_key"


def _machine_for_token(db: Session, token: str) -> Machine | None:
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    machine = db.scalars(select(Machine).where(Machine.token_hash == digest)).first()
    if machine is None or machine.status == MachineStatus.DELETED:
        return None
    return machine


def _on_connect(app: FastAPI, machine_id: int) -> None:
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        machine.connected = True
        machine.status = MachineStatus.AWAKE
        machine.status_detail = ""
        machine.last_active_at = utcnow()
        ledger.stop_meter(machine)


def _on_disconnect(app: FastAPI, machine_id: int) -> None:
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        if machine is None:
            return
        machine.connected = False
        # Heartbeats are gone: billing stops at the last one received.
        ledger.stop_meter(machine)
        if machine.status in (MachineStatus.AWAKE, MachineStatus.SLEEPING):
            machine.status = MachineStatus.ASLEEP


async def _hello(app: FastAPI, machine_id: int, message: dict) -> None:
    features = message.get("features")
    app.state.gateway.features[machine_id] = frozenset(
        item for item in features if isinstance(item, str)) if isinstance(features, list) else frozenset()
    known = {int(item.get("task_id", 0)) for item in message.get("tasks") or [] if isinstance(item, dict)}
    with session_scope(app.state.session_factory) as db:
        lost = db.scalars(
            select(Task).where(
                Task.machine_id == machine_id,
                or_(Task.status.in_((TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER)),
                    and_(Task.status == TaskStatus.STARTING, Task.status_reason == "cancelled"),
                    and_(Task.status == TaskStatus.CANCELLED, Task.pending_text != "")),
            )
        )
        for task in lost:
            if task.id not in known:
                # The runner restarted and its Kvist process with it; the checkpoint is on disk.
                tasks.apply_exit(task, "machine_restarted")
                tasks.start_what_followed_the_stop(db, task)
                app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
        # Nor are its windows and order pages there any more.
        shown = app.state.screens.task_ids() | app.state.pages.task_ids()
        for task_id in db.scalars(select(Task.id).where(Task.machine_id == machine_id, Task.id.in_(shown - known))):
            app.state.screens.forget_task(task_id)
            app.state.pages.forget_task(task_id)
        # A runner that no longer has a task ended its process, queued turns and all.
        app.state.queued_turns -= set(db.scalars(select(Task.id).where(
            Task.machine_id == machine_id, Task.id.not_in(known))))
        machine = db.get(Machine, machine_id)
        if machine is not None:
            # Slots the server freed while this runner was away (a release that counts them differently, say).
            limits.promote(db, machine.user_id)
    if "connections" in message:  # an older runner says nothing: what was known stays
        services.on_connections(app, machine_id, message["connections"])
    await updates.on_hello(app, machine_id, message)
    await dispatch(app, machine_id, known)
    # After dispatch, which would send a second start for what this one starts.
    await limits.on_runner_back(app, machine_id)
    await exports.send_pending(app, machine_id)
    await _send_projects(app, machine_id)


async def _send_projects(app: FastAPI, machine_id: int) -> None:
    """Every project of the machine's owner gets its folder: ones added while it slept, or lost since.

    A folder that is already there is left alone, so this is cheap and says the same thing every time.
    """
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        if machine is None:
            return
        messages = [
            projects.prepare_message(app, project, db.get(User, machine.user_id))
            for project in db.scalars(select(Project).where(Project.user_id == machine.user_id))
        ]
    for message in messages:
        await app.state.gateway.send(machine_id, message)


def _heartbeat(app: FastAPI, machine_id: int, message: dict) -> ledger.BeatResult:
    running = [int(item) for item in message.get("running") or []]
    background = [int(item) for item in message.get("background") or []]
    settings = app.state.settings
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        lock_account(db, machine.user_id)
        db.refresh(machine)
        result = ledger.record_heartbeat(db, machine, running, app.state.clock(), settings.heartbeat_max_gap_seconds)
        if running or background:
            machine.last_active_at = utcnow()
        for task_id, seconds in result.per_task.items():
            app.state.hub.publish(task_id, {"type": "usage", "task_id": task_id, "billed_seconds": seconds,
                                            "used_seconds": ledger.task_used_seconds(db, task_id),
                                            "balance_seconds": result.balance_seconds})
    return result


def _owned_task(db: Session, machine_id: int, task_id: int) -> Task | None:
    machine = db.get(Machine, machine_id)
    if machine is None:
        return None
    lock_account(db, machine.user_id)
    task = db.get(Task, task_id, populate_existing=True)
    if task is None or task.machine_id != machine_id:
        return None
    return task


def _follow_queued_turn(app: FastAPI, task: Task, event: dict) -> None:
    """Remember a finished task whose Kvist is working again, for the mail gateway.

    A message sent during a turn is the next turn of the same process, after the first turn_end has finished the
    task, and it opens with neither hello nor wake. The status stays: billing and parallel slots follow it.
    """
    if event.get("type") == "turn_end":
        app.state.queued_turns.discard(task.id)
    elif event.get("type") == "task_state" and event.get("state") == "running" and task.status == TaskStatus.DONE:
        app.state.queued_turns.add(task.id)


def _event(app: FastAPI, machine_id: int, message: dict) -> bool:
    """Ingest one relayed event; True when it freed a parallel-task slot."""
    event = message.get("event")
    if not isinstance(event, dict):
        return False
    with session_scope(app.state.session_factory) as db:
        task = _owned_task(db, machine_id, int(message.get("task_id") or 0))
        if task is None:
            log.warning("machine %s sent an event for a task it does not own", machine_id)
            return False
        before = tasks.ingest_event(app, db, task, event)
        _follow_queued_turn(app, task, event)
        send = (before in TaskStatus.ACTIVE and task.status == TaskStatus.DONE and task.delivery
                and task.final_message and task.outcome in {"done", "replied", "success", "completed"})
        if send:
            task.delivery_status = "sending"
        told = telegram_chat.on_status(app, db, task, before)
    if send:
        spawn(app, delivery.deliver(app, task.id, task.delivery, task.final_message))
    if told is not None:
        spawn(app, telegram_chat.tell(app, *told))
    return before in limits.SLOT_HOLDERS and task.status not in limits.SLOT_HOLDERS


def _screen_frame(app: FastAPI, machine_id: int, message: dict) -> None:
    """A picture of the agent's screen: kept in memory for its owner, never written anywhere."""
    with session_scope(app.state.session_factory) as db:
        task = _owned_task(db, machine_id, int(message.get("task_id") or 0))
        task_id = task.id if task is not None else None
    if task_id is None:
        log.warning("machine %s sent a screen picture for a task it does not own", machine_id)
        return
    jpeg = screens.decode_frame(message)
    if jpeg is None or not app.state.screens.put_frame(task_id, str(message.get("screen_id") or ""), jpeg):
        log.info("machine %s: a screen picture was refused", machine_id)


async def _undelivered(app: FastAPI, machine_id: int, message: dict) -> None:
    """The run that should have taken a message had just ended: the message starts the next run."""
    with session_scope(app.state.session_factory) as db:
        task = _owned_task(db, machine_id, int(message.get("task_id") or 0))
        text = str(message.get("text") or "")
        if task is None or not text:
            return
        command = bool(message.get("command"))
        if task.pending_text or task.status in (TaskStatus.QUEUED, TaskStatus.STARTING) or tasks.stopping(task):
            tasks.keep(task, {"text": text, "command": command})  # another one already begins the next run
        else:
            tasks.restart_with(db, task, text, command)
        app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
    await dispatch(app, machine_id)


def _reason(app: FastAPI, machine_id: int, message: dict) -> None:
    if message.get("reason") in tasks.HOURS_MARKS:
        # The server's own mark (limits._pause_for_hours), set before it asked for the pause. Writing it again here
        # could undo a payment that has changed it since.
        return
    with session_scope(app.state.session_factory) as db:
        task = _owned_task(db, machine_id, int(message.get("task_id") or 0))
        if task is not None and task.status not in TaskStatus.FINISHED:
            task.status_reason = str(message.get("reason", ""))[:60]


# The runner's reasons for a task whose project folder could not be made (kvist_runner/workspace.py).
WORKSPACE_REASONS = frozenset({"clone_failed", "repo_access", "repo_not_allowed", "bad_folder"})


def _was_the_run_before(task: Task, message: dict) -> bool:
    """Whether the run that ended is the one before the run asked for by a message or "continue" that came meanwhile.

    The next run's hello clears what it was asked for with, so while that stands, a run that had said hello is the
    earlier one, and one that had not is this very run failing: waiting for it would leave the task starting for ever.
    """
    if task.status not in (TaskStatus.QUEUED, TaskStatus.STARTING) or not (task.pending_text or task.resume_requested):
        return False
    if "said_hello" in message:
        return bool(message["said_hello"])
    # A runner from before it said so. A run that pauses at once ends as "finished"; a new one cannot, unseen.
    reason = message.get("reason")
    return reason not in WORKSPACE_REASONS if task.pending_text else reason == "finished"


def _exit(app: FastAPI, machine_id: int, message: dict) -> int | None:
    """Settles a task whose Kvist ended. The account to resume when it paused for hours it has since been paid."""
    with session_scope(app.state.session_factory) as db:
        task = _owned_task(db, machine_id, int(message.get("task_id") or 0))
        if task is None:
            return None
        app.state.queued_turns.discard(task.id)
        # The process is gone, and with it every window and order page it showed.
        app.state.screens.forget_task(task.id)
        app.state.pages.forget_task(task.id)
        cancelled = task.status_reason == "cancelled"
        if not cancelled and _was_the_run_before(task, message):
            if task.resume_requested and "said_hello" not in message:
                # An older runner drops a "continue" that reaches it before the paused run has left: asked again.
                task.started_at = None
                spawn(app, dispatch(app, machine_id))
            return None
        before = task.status
        if (message.get("reason") == "core_updated" and task.status in TaskStatus.ACTIVE
                and task.status_reason not in ("cancelled", "user") and updates.is_applying(app, machine_id)):
            # Stopped to switch Kvist's release, not paused: it goes on in the same session once the runner is back.
            # Only while this server has a switch under way: otherwise the claim is just a pause (PAUSE_REASONS).
            # Kvist may have been stopped before it saw the task: then there is nothing to resume.
            errands.begin_again(db, task)
            task.resume_requested = not task.pending_text and (
                before != TaskStatus.STARTING or limits._has_run(db, task))
            task.started_at = None
            task.status_reason = ""
            limits.admit(db, task)
            app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
            return None
        if (message.get("reason") == tasks.HOURS_OUT and before in (TaskStatus.QUEUED, TaskStatus.STARTING)
                and not task.status_reason):
            # The paused run ending after the next one was already asked for. The runner drops a start that reaches it
            # while the old process still listens, so it is asked for again.
            task.status_reason = tasks.HOURS_PAID
        if getattr(app.state, "shutting_down", False):
            reason = "machine_restarted"
        else:
            reason = "cancelled" if cancelled else str(message.get("reason", "crashed"))[:60]
        tasks.apply_exit(task, reason)
        if tasks.start_what_followed_the_stop(db, task):
            spawn(app, dispatch(app, machine_id))
        if task.status != before:
            app.state.hub.publish(task.id, {"type": "task", "task": tasks.task_view(db, task)})
        told = telegram_chat.on_status(app, db, task, before)
        if told is not None:
            spawn(app, telegram_chat.tell(app, *told))
        # A payment that landed while the pause was on its way found nothing paused to resume: do it now. Only then:
        # hours left but too few for a call would run into the same refusal again and again.
        if task.status == TaskStatus.PAUSED and task.status_reason == tasks.HOURS_PAID:
            return task.user_id
    return None


async def handle(app: FastAPI, machine_id: int, message: dict) -> None:
    kind = message.get("type")
    if kind == "migration_pong":
        probe = app.state.gateway.probes.get(machine_id)
        if probe and probe[0] == message.get("nonce"):
            probe[1].set()
    elif kind == "hello":
        await _hello(app, machine_id, message)
    elif kind == "heartbeat":
        result = _heartbeat(app, machine_id, message)
        if result.exhausted:
            await limits.on_hours_exhausted(app, machine_id)
    elif kind == "event":
        if _event(app, machine_id, message):
            await limits.admit_queued(app, machine_id)
        event = message.get("event")
        if isinstance(event, dict) and event.get("type") == "task_state" and event.get("state") == "running":
            await tasks.send_held(app, machine_id, int(message.get("task_id") or 0))
    elif kind == "screen_frame":
        _screen_frame(app, machine_id, message)
    elif kind == "message_undelivered":
        await _undelivered(app, machine_id, message)
    elif kind == "task_reason":
        _reason(app, machine_id, message)
    elif kind == "task_exit":
        paused_for_hours = _exit(app, machine_id, message)
        if paused_for_hours is not None:
            await limits.resume_after_payment(app, paused_for_hours)
        await limits.admit_queued(app, machine_id)
    elif kind == "export_done":
        exports.on_export_done(app, machine_id, message)
    elif kind == "upload_done":
        uploads.on_upload_done(app, machine_id, message)
    elif kind == "page_answer":
        pages.on_page_answer(app, machine_id, message)
    elif kind == "connections":
        services.on_connections(app, machine_id, message.get("connections"))
    elif kind == "update_ready":
        await updates.on_ready(app, machine_id, message)
    elif kind == "update_failed":
        updates.on_failed(app, machine_id, message)
        await dispatch(app, machine_id)  # what was stopped for the switch goes on without it
    else:
        log.warning("machine %s sent an unknown message type %r", machine_id, kind)


@router.websocket("/gateway/ws")
async def gateway_socket(socket: WebSocket) -> None:
    app = socket.app
    header = socket.headers.get("authorization", "")
    token = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else ""
    with session_scope(app.state.session_factory) as db:
        machine = _machine_for_token(db, token)
        machine_id = machine.id if machine is not None else None
    if machine_id is None:
        await socket.close(code=POLICY_VIOLATION)
        return
    await socket.accept()
    previous = app.state.gateway.attach(machine_id, socket)
    if previous is not None:
        await previous.close(code=REPLACED)
    _on_connect(app, machine_id)
    log.info("machine %s connected", machine_id)
    try:
        while True:
            message = await socket.receive_json()
            if isinstance(message, dict):
                await handle(app, machine_id, message)
    except WebSocketDisconnect:
        pass
    finally:
        if app.state.gateway.detach(machine_id, socket):
            _on_disconnect(app, machine_id)
            log.info("machine %s disconnected", machine_id)
