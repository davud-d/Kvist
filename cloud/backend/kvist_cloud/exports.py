# -*- coding: utf-8 -*-
"""Archive export of a machine's files (all task folders), of one task's folder, or of chosen files of it.

Chosen files are the ones the agent made in a task: one comes back as itself, several as a .zip.

The runner packs the folder and uploads it with an HTTP PUT carrying a one-time token; the
browser then downloads it. Going through the runner, not the provider, keeps it the same on any
hosting.
"""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import secrets
from pathlib import Path, PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .auth import current_user
from .db import get_db, session_scope
from .errors import ApiError, not_found
from .machines import live_machine, owned_machine, spawn, wake
from .models import Export, Machine, Project, Task, User
from .validation import InputModel, RowId

log = logging.getLogger("kvist_cloud.exports")
router = APIRouter()
CHUNK = 1024 * 1024
# Above the largest plan's disk: an upload past it is not an archive of that machine.
MAX_ARCHIVE_BYTES = 160 * 1024 ** 3
# A turn of an agent rarely makes more than a few dozen files; the runner checks every path again.
MAX_PATHS = 500


class ChosenFiles(InputModel):
    slides: bool = False
    paths: list[Annotated[str, Field(min_length=1, max_length=1024)]] = Field(min_length=1, max_length=MAX_PATHS)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def archive_path(app: FastAPI, export: Export) -> Path:
    suffix = ".files" if export.paths else ".tar.gz"
    return app.state.settings.data_dir / "exports" / f"{export.id}{suffix}"


def _chosen(export: Export) -> list[str]:
    stored = json.loads(export.paths) if export.paths else []
    return [stored["slides"]] if isinstance(stored, dict) else stored


def _slides(export: Export) -> bool:
    return bool(export.paths and export.paths.startswith("{"))


def _download_name(export: Export) -> tuple[str, str]:
    """The file name and media type the browser saves it under."""
    if _slides(export):
        return "slides.txt", "text/plain"
    chosen = _chosen(export)
    if len(chosen) == 1:
        name = PurePosixPath(chosen[0]).name or "file"
        return name, mimetypes.guess_type(name)[0] or "application/octet-stream"
    if chosen:
        return f"kvist-task-{export.task_id}-files.zip", "application/zip"
    if export.task_id:
        return f"kvist-task-{export.task_id}.tar.gz", "application/gzip"
    return f"kvist-machine-{export.machine_id}.tar.gz", "application/gzip"


def export_view(export: Export) -> dict[str, object]:
    return {
        "id": export.id,
        "status": export.status,
        "task_id": export.task_id,
        "size_bytes": export.size_bytes,
        "error": export.error,
        "download_url": f"/api/exports/{export.id}/download" if export.status == "ready" else None,
    }


def _task_folder(db: Session, task_id: int | None) -> str:
    """The folder of the task's project; empty for a task with a folder of its own."""
    task = db.get(Task, task_id) if task_id else None
    project = db.get(Project, task.project_id) if task is not None and task.project_id else None
    return project.folder if project is not None else ""


def _request_message(app: FastAPI, db: Session, export: Export) -> dict[str, object]:
    """A fresh one-time token each time the request is (re)sent; only its hash is kept."""
    token = secrets.token_urlsafe(32)
    export.upload_token_hash = _hash(token)
    return {
        "type": "export",
        "export_id": export.id,
        "task_id": export.task_id,
        "folder": _task_folder(db, export.task_id),
        "paths": _chosen(export),
        "slides": _slides(export),
        "upload_url": f"{app.state.settings.public_url}/gateway/exports/{export.id}",
        "upload_token": token,
    }


async def send_pending(app: FastAPI, machine_id: int) -> None:
    """Ask the runner for every export still waiting; called when it connects."""
    with session_scope(app.state.session_factory) as db:
        pending = db.scalars(select(Export).where(Export.machine_id == machine_id, Export.status == "pending"))
        messages = [_request_message(app, db, export) for export in pending]
    for message in messages:
        await app.state.gateway.send(machine_id, message)


def on_export_done(app: FastAPI, machine_id: int, message: dict) -> None:
    """The runner could not make the archive: say so instead of waiting forever."""
    if message.get("ok"):
        return
    with session_scope(app.state.session_factory) as db:
        export = db.get(Export, int(message.get("export_id") or 0))
        if export is None or export.machine_id != machine_id or export.status != "pending":
            return
        export.status = "failed"
        export.error = str(message.get("error", "failed"))[:300]


def _fail(app: FastAPI, export_id: int, error: str) -> None:
    with session_scope(app.state.session_factory) as db:
        export = db.get(Export, export_id)
        export.status = "failed"
        export.error = error


async def _start(
    app: FastAPI, db: Session, user: User, machine: Machine, task_id: int | None, body: ChosenFiles | None = None
) -> dict[str, object]:
    chosen = json.dumps(list(dict.fromkeys(body.paths))) if body else ""
    if body and body.slides:
        if len(body.paths) != 1 or PurePosixPath(body.paths[0]).suffix.lower() not in {".pptx", ".ppt", ".odp"}:
            raise ApiError(422, "bad_deck", "Choose one presentation. / Выберите одну презентацию.")
        chosen = json.dumps({"slides": body.paths[0]})
    export = Export(user_id=user.id, machine_id=machine.id, task_id=task_id, status="pending", paths=chosen)
    db.add(export)
    db.flush()
    message = _request_message(app, db, export)
    db.commit()
    if app.state.gateway.connected(machine.id):
        await app.state.gateway.send(machine.id, message)
    else:
        # Asleep: wake it; the request goes out when its runner connects.
        # Whoever takes their own files needs no plan for it.
        spawn(app, wake(app, machine.id, for_work=False))
    return export_view(export)


@router.post("/api/machines/{machine_id}/export", status_code=202)
async def export_machine(
    machine_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    machine = owned_machine(db, user, machine_id)
    return await _start(request.app, db, user, machine, None)


@router.post("/api/tasks/{task_id}/export", status_code=202)
async def export_task(
    task_id: RowId,
    request: Request,
    body: ChosenFiles | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    task = db.get(Task, task_id)
    if task is None or task.user_id != user.id:
        raise not_found("task")
    machine = live_machine(db, user.id)
    if machine is None or machine.id != task.machine_id:
        raise ApiError(410, "machine_gone", "The machine of this task was deleted. / Машина этой задачи удалена.")
    return await _start(request.app, db, user, machine, task.id, body)


def _owned_export(db: Session, user: User, export_id: int) -> Export:
    export = db.get(Export, export_id)
    if export is None or export.user_id != user.id:
        raise not_found("export")
    return export


@router.get("/api/exports/{export_id}")
def get_export(export_id: RowId, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return export_view(_owned_export(db, user, export_id))


@router.get("/api/exports/{export_id}/download")
def download_export(
    export_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    export = _owned_export(db, user, export_id)
    path = archive_path(request.app, export)
    if export.status != "ready" or not path.exists():
        raise not_found("archive")
    name, media_type = _download_name(export)
    return FileResponse(path, media_type=media_type, filename=name)


@router.put("/gateway/exports/{export_id}")
async def upload_export(export_id: RowId, request: Request) -> dict[str, bool]:
    """The runner's upload. Authorised by the one-time token of this export only."""
    app = request.app
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ").strip()
    with session_scope(app.state.session_factory) as db:
        export = db.get(Export, export_id)
        valid = (
            export is not None
            and export.status == "pending"
            and bool(token)
            and secrets.compare_digest(export.upload_token_hash, _hash(token))
        )
        target = archive_path(app, export) if valid else None
        limit = 64 * 1024**2 if valid and _slides(export) else MAX_ARCHIVE_BYTES
        # Claim the token before any byte is written: of two PUTs that both passed the check above, the database
        # lets one clear the hash. The export stays "pending" for the page; a runner that reconnects gets a new token.
        claimed = valid and db.execute(
            update(Export).where(Export.id == export_id, Export.status == "pending",
                                 Export.upload_token_hash == _hash(token))
            .values(upload_token_hash="")).rowcount == 1
    if not claimed:
        raise ApiError(403, "forbidden", "Not allowed.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # A name of its own, so a re-issued token's upload never writes into this one's file.
    partial = target.with_name(f"{target.name}.{secrets.token_hex(4)}.part")
    size = 0
    finished = False
    try:
        with open(partial, "wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    _fail(app, export_id, "Archive too large.")
                    raise ApiError(413, "too_large", "Archive too large.")
                handle.write(chunk)
        partial.replace(target)
        finished = True
    finally:
        # A dropped connection or a refusal leaves no half archive behind.
        if not finished:
            partial.unlink(missing_ok=True)
    with session_scope(app.state.session_factory) as db:
        export = db.get(Export, export_id)
        export.status = "ready"
        export.size_bytes = size
    log.info("export %s ready (%s bytes)", export_id, size)
    return {"ok": True}
