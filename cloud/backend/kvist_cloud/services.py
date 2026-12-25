# -*- coding: utf-8 -*-
"""The sites a person has signed in to on their machine (Yandex Eda, Wildberries): the list, connecting, forgetting.

The sign-in itself happens between the person and the site, in a window on their own machine that Kvist's ``/food`` and
``/wildberries`` open (a task runs the command). The server never has the account: it keeps which sites are connected,
as the machine's runner says (``machines.connections``).
"""
from __future__ import annotations

import asyncio
import re
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import current_user
from .db import get_db, lock_account, releases_lock, session_scope
from .errors import ApiError, not_found
from .machines import live_machine
from .models import Machine, Task, TaskStatus, User
from .validation import SERVICES, InputModel

router = APIRouter()

COMMANDS = {"eda": "/food", "wb": "/wildberries"}
TITLES = {"eda": {"ru": "Подключить Яндекс Еду", "en": "Connect Yandex Eda"},
          "wb": {"ru": "Подключить Wildberries", "en": "Connect Wildberries"}}
# The first words of a connecting task, the only ones the gateway writes to Kvist as a command: what a person types
# themselves stays a goal, however it begins.
CONNECT_STARTS = frozenset(f"{command} {language}" for command in COMMANDS.values() for language in ("ru", "en"))
COUNTRY = re.compile(r"[a-z]{0,2}")
UNFINISHED = (TaskStatus.QUEUED, TaskStatus.STARTING, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER)
# What the runner must be able to do (its hello's "features").
FEATURE = "connections"
FORGET_SECONDS = 45.0


class ConnectIn(InputModel):
    language: Literal["ru", "en"]


def clean_connections(raw: object) -> list[dict]:
    """What a runner reports, shape-checked: known services, once each."""
    found: dict[str, str] = {}
    for item in raw[:len(SERVICES) * 4] if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("service") not in SERVICES:
            continue
        country = item.get("country")
        found[item["service"]] = country if isinstance(country, str) and COUNTRY.fullmatch(country) else ""
    return [{"service": service, "country": found[service]} for service in SERVICES if service in found]


def on_connections(app: FastAPI, machine_id: int, raw: object) -> None:
    """Keep what the machine says it is signed in to, and tell whoever waits for a site to be forgotten."""
    connections = clean_connections(raw)
    with session_scope(app.state.session_factory) as db:
        machine = db.get(Machine, machine_id)
        if machine is None:
            return
        machine.connections = connections
    connected = {item["service"] for item in connections}
    for waiter, (waiting_machine, service) in list(app.state.gateway.forget_waiters.items()):
        if waiting_machine == machine_id and service not in connected and not waiter.done():
            waiter.set_result(True)


def _views(machine: Machine | None) -> list[dict]:
    kept = {item["service"]: item["country"] for item in (machine.connections if machine is not None else [])}
    return [{"service": service, "connected": service in kept, "country": kept.get(service, "")}
            for service in SERVICES]


def _known(service: str) -> None:
    if service not in SERVICES:
        raise not_found("service")


def _connecting(db: Session, user_id: int, service: str) -> Task | None:
    """The person's connecting task for this site that has not ended. It is known by the name the server gave it."""
    return db.scalars(
        select(Task)
        .where(Task.user_id == user_id, Task.status.in_(UNFINISHED), Task.title_manual.is_(True),
               Task.goal.in_(TITLES[service].values()))
        .order_by(Task.id.desc())
    ).first()


@router.get("/api/services")
def list_services(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return _views(live_machine(db, user.id))


@router.post("/api/services/{service}/connect", status_code=201)
@releases_lock
async def connect_service(
    service: str,
    payload: ConnectIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """A task that runs Kvist's own sign-in command: the window it opens is shown beside the conversation."""
    from . import projects, tasks

    _known(service)
    app = request.app
    lock_account(db, user.id)
    running = _connecting(db, user.id, service)
    if running is not None:
        return tasks.task_payload(db, running)
    tasks.can_run(db, user, app.state.settings)
    project = projects.default_project(db, user)
    machine = tasks.task_machine(app, db, user)
    # Making a machine commits, which lets the lock go for a moment: a second press may have got in.
    running = _connecting(db, user.id, service)
    if running is not None:
        return tasks.task_payload(db, running)
    title = TITLES[service][payload.language]
    task = Task(user_id=user.id, machine_id=machine.id, project_id=project.id, repo_url=project.repo_url,
                goal=title, title=title, title_manual=True,
                start_envelope=f"{COMMANDS[service]} {payload.language}")
    return await tasks.launch(app, db, user, task, title)


async def _machine_for_forgetting(app: FastAPI, user_id: int) -> int:
    from .uploads import machine_ready

    try:
        # Whoever takes their sign-in back needs no plan for it.
        return await machine_ready(app, user_id, FEATURE, for_work=False)
    except ApiError as error:
        if error.code != "machine_waking":
            raise
        raise _offline() from error


def _offline() -> ApiError:
    return ApiError(503, "machine_offline", "The machine is not connected, try again in a minute. "
                                            "/ Машина не на связи, повторите через минуту.")


@router.delete("/api/services/{service}")
async def forget_service(
    service: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict]:
    """Delete the sign-in on the machine, waking it if it sleeps; answers once the machine says it is gone."""
    _known(service)
    app, user_id = request.app, user.id
    if live_machine(db, user_id) is None:
        return _views(None)
    db.commit()  # no database connection is held while the machine wakes and works
    machine_id = await _machine_for_forgetting(app, user_id)
    gateway = app.state.gateway
    waiter = asyncio.get_running_loop().create_future()
    gateway.forget_waiters[waiter] = (machine_id, service)
    try:
        if not await gateway.send(machine_id, {"type": "forget_connection", "service": service}):
            raise _offline()
        try:
            async with asyncio.timeout(FORGET_SECONDS):
                gone = await waiter
        except TimeoutError as error:
            raise _offline() from error
    finally:
        gateway.forget_waiters.pop(waiter, None)
    if not gone:  # the machine disconnected (gateway.detach)
        raise _offline()
    with session_scope(app.state.session_factory) as session:
        return _views(session.get(Machine, machine_id))
