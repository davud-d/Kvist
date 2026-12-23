# -*- coding: utf-8 -*-
"""Files the person uploaded through the cloud: written under the project's incoming folder and nowhere else.

The server sends each file as chunks of base64 (``upload_chunk``) and waits for one ``upload_done``. The bytes are
collected in a temporary file outside every project, then linked into place without overwriting anything, so the
agent never sees a half-written file. The server already made the path safe; this module does not trust that: it
re-checks every segment and refuses symlinks along the way. The agent works in the same folders at the same time, so
every folder is opened from the one before it and the file is linked into the opened folder: a folder swapped for a
link after its check changes nothing.
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import errno
import logging
import os
import stat
import threading
import time
from collections.abc import Iterator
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


def _open_dir(parent: int, name: str) -> int:
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        if error.errno not in (errno.ENOTDIR, errno.ELOOP):
            raise
        linked = stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
        raise UploadError("symlink" if linked else "not_a_folder") from error


@contextlib.contextmanager
def _folder(work_dir: Path, names: list[str], make: bool) -> Iterator[int]:
    """The folder ``work_dir/names[0]/names[1]/...`` opened step by step; a symlink or a file on the way is refused.

    What is missing is made, except the first one (the project's own folder) unless ``make``.
    """
    current = os.open(work_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, name in enumerate(names):
            if index or make:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o755, dir_fd=current)
            entered = _open_dir(current, name)
            os.close(current)
            current = entered
        yield current
    finally:
        os.close(current)


def _link_free_name(parent: int, name: str, temp: Path) -> str:
    """Link the temporary file in as ``name``, or ``name (2)`` and so on when taken. Never replaces a file or a link."""
    stem, extension = os.path.splitext(name)
    for number in range(1, 1000):
        candidate = name if number == 1 else f"{stem} ({number}){extension}"
        try:
            os.link(temp, candidate, dst_dir_fd=parent)
        except FileExistsError:
            continue
        return candidate
    raise UploadError("too_many_names")


def place(work_dir: Path, meta: dict, temp: Path) -> tuple[str, int]:
    """Put the finished temporary file into the project's incoming folder; returns the relative path and the size."""
    incoming_name = str(meta.get("incoming") or "")
    if incoming_name not in INCOMING_NAMES:
        raise UploadError("bad_folder")
    *folders, name = _segments(meta.get("path"))
    try:
        project = project_dir(work_dir, str(meta.get("folder") or ""))
    except WorkspaceError as error:
        raise UploadError("bad_folder") from error
    if not meta.get("make_folder") and not os.path.lexists(project):
        raise UploadError("no_project_folder")
    # Before it is linked in: afterwards the name is the agent's to replace, and a chmod would follow a link.
    temp.chmod(0o644)
    with _folder(work_dir, [project.name, incoming_name, *folders], bool(meta.get("make_folder"))) as parent:
        final = _link_free_name(parent, name, temp)
    return "/".join([incoming_name, *folders, final]), temp.stat().st_size


class Incoming:
    """The uploads in flight on this runner."""

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = work_dir
        self.pending: dict[str, _Pending] = {}
        # A chunk still being written when its connection ends goes on in its thread while the next one starts.
        self._lock = threading.Lock()

    def reset(self) -> None:
        """A new connection: the server has given up on every upload of the old one, so nothing half-received can go
        on. What a runner that was killed left on the disk goes too."""
        with self._lock:
            for upload_id in list(self.pending):
                self._drop(upload_id)
            try:
                for leftover in (self.work_dir / TEMP_NAME).glob("*.part"):
                    leftover.unlink(missing_ok=True)
            except OSError as error:
                log.warning("half-received uploads were not removed: %s", type(error).__name__)

    def _temp_dir(self) -> Path:
        directory = self.work_dir / TEMP_NAME
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def _drop(self, upload_id: str) -> None:
        pending = self.pending.pop(upload_id, None)
        if pending is not None:
            # On a full disk close() fails again on the bytes it still holds; the file must go all the same.
            with contextlib.suppress(OSError):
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
        with self._lock:
            return self._chunk(message)

    def _chunk(self, message: dict) -> dict | None:
        upload_id = str(message.get("upload_id") or "")
        try:
            if not upload_id or not upload_id.isalnum():
                raise UploadError("bad_id")
            return self._take(upload_id, message)
        except UploadError as error:
            self._drop(upload_id)
            log.warning("upload refused: %s", error.reason)
            return {"type": "upload_done", "upload_id": upload_id, "ok": False, "error": error.reason}
        except (OSError, ValueError) as error:  # ValueError: a name the disk cannot hold (a lone surrogate)
            self._drop(upload_id)
            log.warning("upload failed: %s", type(error).__name__)
            full = isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
            return {"type": "upload_done", "upload_id": upload_id, "ok": False,
                    "error": "disk_full" if full else "io_error"}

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
