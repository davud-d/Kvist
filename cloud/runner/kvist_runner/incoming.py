# -*- coding: utf-8 -*-
"""Files the person uploaded through the cloud: written under the project's incoming folder and nowhere else.

The server sends each file as chunks of base64 (``upload_chunk``) and waits for one ``upload_done``. The bytes are
collected in a temporary file outside every project, then linked into place without overwriting anything, so the
agent never sees a half-written file. The server already made the path safe; this module does not trust that: it
re-checks every segment, refuses symlinks along the way and verifies that the final real path is inside the incoming
folder.
"""
from __future__ import annotations

import base64
import binascii
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .workspace import WorkspaceError, project_dir

log = logging.getLogger("kvist_runner.incoming")
INCOMING_NAMES = frozenset({"Входящие", "Incoming"})
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_SEGMENTS = 8
MAX_SEGMENT_BYTES = 255
MAX_UPLOADS_AT_ONCE = 8
STALE_SECONDS = 3600
TEMP_NAME = ".kvist-incoming"


class UploadError(RuntimeError):
    """The reason is a short code that goes back to the server in the acknowledgement."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(slots=True)
class _Pending:
    meta: dict
    temp: Path
    handle: object
    received: int = 0
    next_seq: int = 0
    started: float = field(default_factory=time.monotonic)


def _segments(path: object) -> list[str]:
    if not isinstance(path, str) or not path or "\0" in path or "\\" in path or path.startswith("/"):
        raise UploadError("bad_path")
    parts = path.split("/")
    if len(parts) > MAX_SEGMENTS or any(part in ("", ".", "..") for part in parts):
        raise UploadError("bad_path")
    if any(len(part.encode("utf-8")) > MAX_SEGMENT_BYTES for part in parts):
        raise UploadError("bad_path")
    return parts


def _enter_dir(parent: Path, name: str) -> Path:
    """A real directory ``name`` inside ``parent``, made when missing; a symlink or a file in its place is refused."""
    child = parent / name
    if child.is_symlink():
        raise UploadError("symlink")
    if not child.exists():
        child.mkdir(mode=0o755)
    if not child.is_dir():
        raise UploadError("not_a_folder")
    return child


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _free_name(parent: Path, name: str, temp: Path) -> Path:
    """Link the temporary file in as ``name``, or ``name (2)`` and so on when taken. Never replaces a file or a link."""
    stem, extension = os.path.splitext(name)
    for number in range(1, 1000):
        candidate = parent / (name if number == 1 else f"{stem} ({number}){extension}")
        try:
            os.link(temp, candidate)
        except FileExistsError:
            continue
        return candidate
    raise UploadError("too_many_names")


def place(work_dir: Path, meta: dict, temp: Path) -> tuple[str, int]:
    """Put the finished temporary file into the project's incoming folder; returns the relative path and the size."""
    incoming_name = str(meta.get("incoming") or "")
    if incoming_name not in INCOMING_NAMES:
        raise UploadError("bad_folder")
    parts = _segments(meta.get("path"))
    try:
        project = project_dir(work_dir, str(meta.get("folder") or ""))
    except WorkspaceError as error:
        raise UploadError("bad_folder") from error
    if project.is_symlink():
        raise UploadError("symlink")
    if not project.exists():
        if not meta.get("make_folder"):
            raise UploadError("no_project_folder")
        project.mkdir(parents=True, mode=0o755)
    incoming = _enter_dir(project, incoming_name)
    parent = incoming
    for part in parts[:-1]:
        parent = _enter_dir(parent, part)
    if not _inside(parent, incoming):
        raise UploadError("outside")
    final = _free_name(parent, parts[-1], temp)
    if not _inside(final.parent, incoming) or final.is_symlink():
        final.unlink(missing_ok=True)
        raise UploadError("outside")
    final.chmod(0o644)
    return f"{incoming_name}/{final.relative_to(incoming).as_posix()}", final.stat().st_size


class Incoming:
    """The uploads in flight on this runner."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.pending: dict[str, _Pending] = {}

    def _temp_dir(self) -> Path:
        directory = self.work_dir / TEMP_NAME
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def _drop(self, upload_id: str) -> None:
        pending = self.pending.pop(upload_id, None)
        if pending is not None:
            pending.handle.close()
            pending.temp.unlink(missing_ok=True)

    def _sweep(self) -> None:
        now = time.monotonic()
        for upload_id in [key for key, item in self.pending.items() if now - item.started > STALE_SECONDS]:
            self._drop(upload_id)

    def _begin(self, upload_id: str, message: dict) -> _Pending:
        self._sweep()
        size = message.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= MAX_FILE_BYTES:
            raise UploadError("bad_size")
        if len(self.pending) >= MAX_UPLOADS_AT_ONCE:
            raise UploadError("busy")
        temp = self._temp_dir() / f"{os.getpid()}-{upload_id}.part"
        meta = {key: message.get(key) for key in ("folder", "incoming", "path", "size", "make_folder")}
        pending = _Pending(meta=meta, temp=temp, handle=open(temp, "xb"))
        self.pending[upload_id] = pending
        return pending

    def chunk(self, message: dict) -> dict | None:
        """Take one chunk (blocking: run in a thread). The acknowledgement when done or failed, else None."""
        upload_id = str(message.get("upload_id") or "")
        try:
            if not upload_id or not upload_id.isalnum():
                raise UploadError("bad_id")
            return self._take(upload_id, message)
        except UploadError as error:
            self._drop(upload_id)
            log.warning("upload refused: %s", error.reason)
            return {"type": "upload_done", "upload_id": upload_id, "ok": False, "error": error.reason}
        except OSError as error:
            self._drop(upload_id)
            log.warning("upload failed: %s", type(error).__name__)
            return {"type": "upload_done", "upload_id": upload_id, "ok": False, "error": "io_error"}

    def _take(self, upload_id: str, message: dict) -> dict | None:
        pending = self.pending.get(upload_id)
        if pending is None:
            if message.get("seq") != 0:
                raise UploadError("unknown_upload")
            pending = self._begin(upload_id, message)
        if message.get("seq") != pending.next_seq:
            raise UploadError("out_of_order")
        try:
            data = base64.b64decode(str(message.get("data") or ""), validate=True)
        except (binascii.Error, ValueError) as error:
            raise UploadError("bad_data") from error
        pending.received += len(data)
        pending.next_seq += 1
        if pending.received > pending.meta["size"]:
            raise UploadError("too_large")
        pending.handle.write(data)
        if not message.get("last"):
            return None
        pending.handle.close()
        try:
            if pending.received != pending.meta["size"]:
                raise UploadError("size_mismatch")
            path, size = place(self.work_dir, pending.meta, pending.temp)
        finally:
            self._drop(upload_id)
        return {"type": "upload_done", "upload_id": upload_id, "ok": True, "path": path, "size": size}
