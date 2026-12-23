# -*- coding: utf-8 -*-
"""What Kvist asked while the person was away, to be put in front of them when they come back.

Two kinds. A question still open: the agent waits, the answer goes to it (``/api/tasks/{id}/input``). And an
approval that closed by itself, because in auto mode an unanswered one counts as "no" after two minutes: the agent
went on without it, so a later "yes" is a new message that allows exactly that command.
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import current_user
from .db import get_db, lock_account, utcnow
from .errors import ApiError
from .images import Prepared
from .models import Task, TaskEvent, TaskStatus, User
from .tasks import _catch_up, deliver, ingest_event, owned_task
from .validation import InputModel, RowId

router = APIRouter()
# Older ones are about work long past.
REMEMBERED = timedelta(days=14)
# The envelope Kvist's core reads an allowed command from (kernel/protocol/approved_goal.py).
APPROVED_GOAL = "kvist-approved-goal"


class LateAnswerIn(InputModel):
    approved: bool


def _unanswered(db: Session, task: Task) -> list[tuple[dict, bool]]:
    """The task's questions the person has not answered, oldest first: (request, still open)."""
    rows = db.scalars(
        select(TaskEvent)
        .where(TaskEvent.task_id == task.id, TaskEvent.type.in_(("input_request", "input_closed", "turn_end")),
               TaskEvent.created_at > utcnow() - REMEMBERED)
        .order_by(TaskEvent.seq)
    )
    opened: dict[str, dict] = {}
    lapsed: dict[str, dict] = {}
    for row in rows:
        event = row.payload
        if row.type == "turn_end":
            opened.clear()
            continue
        request_id = str(event.get("request_id") or "")
        if row.type == "input_request":
            opened[request_id] = event
            continue
        request = opened.pop(request_id, None)
        if request is not None and event.get("reason") == "timeout" and request.get("kind") == "confirm":
            lapsed[request_id] = request
        else:
            lapsed.pop(request_id, None)
    waiting = list(opened.values()) if task.status == TaskStatus.WAITING_FOR_USER else []
    return [(request, True) for request in waiting] + [(request, False) for request in lapsed.values()]


@router.get("/api/questions")
def list_questions(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict[str, object]]:
    tasks = db.scalars(
        select(Task)
        .where(Task.user_id == user.id,
               Task.id.in_(select(TaskEvent.task_id).where(TaskEvent.type == "input_request",
                                                           TaskEvent.created_at > utcnow() - REMEMBERED)))
        .order_by(Task.id.desc())
    )
    return [{"task_id": task.id, "public_id": task.public_id, "title": task.title or task.goal.split("\n")[0][:120],
             "open": still_open, "request": request}
            for task in tasks for request, still_open in _unanswered(db, task)]


def _allowing(request: dict, locale: str) -> Prepared:
    """The message a late "yes" is: words the person could have typed, and the command they allow."""
    subject = request.get("subject") or {}
    command = str(subject.get("command") or "") if subject.get("kind") == "command" else ""
    asked = command or "\n".join(filter(None, (str(request.get("title") or ""), str(request.get("body") or ""),
                                                str(subject.get("path") or ""))))
    words = (f"Разрешаю то, о чём был вопрос без ответа:\n\n{asked}\n\nПродолжай с этого." if locale == "ru"
             else f"I allow what the unanswered question was about:\n\n{asked}\n\nGo on from there.")
    envelope = json.dumps({"type": APPROVED_GOAL, "text": words, "command": command}, separators=(",", ":"))
    return Prepared(envelope if command else words, words, words, 0)


@router.post("/api/questions/{task_id}/{request_id}")
async def answer_late(
    task_id: RowId, request_id: Annotated[str, Path(max_length=200)], payload: LateAnswerIn, request: Request,
    user: User = Depends(current_user), db: Session = Depends(get_db),
) -> dict[str, bool]:
    """The person's answer to an approval that had closed without one."""
    lock_account(db, user.id)
    task = owned_task(db, user, task_id)
    asked = next((item for item, still_open in _unanswered(db, task)
                  if not still_open and item.get("request_id") == request_id), None)
    if asked is None:
        raise ApiError(409, "not_waiting", "This question is already closed. / Этот вопрос уже закрыт.")
    if payload.approved:
        await deliver(request.app, db, user, task, _allowing(asked, user.locale))
        _catch_up(db, task)  # events of the run it started may be stored already
    closed = {"type": "input_closed", "request_id": request_id,
              "reason": "allowed_later" if payload.approved else "refused_later"}
    ingest_event(request.app, db, task, closed)
    db.commit()
    return {"ok": True}
