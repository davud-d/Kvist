# -*- coding: utf-8 -*-
"""Who is calling the model gateway: a task's own token or a person's kvk_ API key."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from sqlalchemy.orm import Session

from .config import Settings
from .llm_catalog import catalog
from .models import Task, TaskStatus


@dataclass(frozen=True, slots=True)
class Caller:
    user_id: int
    task_id: int | None
    api_key_id: int | None
    models: frozenset[str]

    @property
    def is_sdk(self) -> bool:
        return self.task_id is None


def task_token(settings: Settings, task_id: int, machine_id: int) -> str:
    """The token a task's Kvist presents to the gateway: `<task>.<machine>.<hmac>`."""
    message = f"kvist-llm:{task_id}:{machine_id}".encode()
    return f"{task_id}.{machine_id}.{hmac.new(settings.session_secret.encode(), message, hashlib.sha256).hexdigest()}"


def resolve(db: Session, settings: Settings, raw_token: str, peer_ip: str) -> Caller | None:
    """The caller behind a token, or None (placeholder: task-token branch only, no network check)."""
    # Target: `kvk_` prefix -> SDK key (not revoked/frozen; plan allows SDK; models = catalog models with sdk=True);
    # otherwise a task token: task status STARTING/RUNNING, not llm_frozen, peer_ip inside settings.llm_task_networks,
    # models = catalog.task_models(task.model_id).
    parts = raw_token.split(".")
    if len(parts) != 3 or not parts[0].isascii() or not parts[0].isdigit() or not parts[1].isascii() \
            or not parts[1].isdigit():
        return None
    task = db.get(Task, int(parts[0]))
    if task is None or task.machine_id != int(parts[1]):
        return None
    if not hmac.compare_digest(task_token(settings, task.id, task.machine_id), raw_token):
        return None
    if task.status not in {TaskStatus.STARTING, TaskStatus.RUNNING} or task.llm_frozen:
        return None
    return Caller(user_id=task.user_id, task_id=task.id, api_key_id=None, models=catalog().task_models(task.model_id))
