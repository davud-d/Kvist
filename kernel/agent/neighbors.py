# -*- coding: utf-8 -*-
"""Live, local snapshots of independent Kvist runs.

Each writer holds a private OS lock for the lifetime of its run. Its sibling
JSON file can thus be atomically replaced without releasing the lock. No
heartbeat, process enumeration or writes to an ancestor workspace are needed.
"""
from __future__ import annotations

import errno
import json
import logging
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from kernel.sandbox.redaction import sanitize_display_text
from kernel.sandbox.secret_paths import is_secret_path
from kernel.sandbox.workspace_state import config_dir
from kernel.session.durable_json import (
    JsonStorageError, list_json_object_entries, read_private_bytes,
    validate_storage_directory, validate_storage_path,
)

_LOG = logging.getLogger(__name__)
_STORAGE_ERRORS = (OSError, JsonStorageError, ValueError)
_MAX_CARD = 32 * 1024


def _directory() -> Path:
    root = config_dir().resolve(strict=True)
    folder = validate_storage_directory(root / "neighbors-v1", root)
    if os.name != "nt" and folder.exists() and folder.stat().st_mode & 0o077:
        raise PermissionError("Insecure Kvist neighbors directory")
    return folder


def _try_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (errno.EAGAIN, errno.EACCES):
            return False
        raise
    return True


def _live(card: Path) -> bool:
    lock = validate_storage_path(card.with_suffix(".live"), card.parent)
    try:
        fd = os.open(lock, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        card.unlink(missing_ok=True)
        return False
    try:
        if not _try_lock(fd):
            return True
        # Only the original writer creates this random name, and it acquires
        # the lock before publishing. Nobody can revive a stale card.
        card.unlink(missing_ok=True)
    finally:
        os.close(fd)
    lock.unlink(missing_ok=True)
    return False


def _text(value: str) -> str:
    return " ".join(sanitize_display_text(value).split())[:100]


def _visible_path(path: Path) -> bool:
    return not (path.anchor or ".." in path.parts or ".kvist" in path.parts or is_secret_path(path))


def _replace_card(card: Path, data: dict[str, Any]) -> None:
    content = json.dumps(data, ensure_ascii=False).encode()
    if len(content) > _MAX_CARD:
        raise ValueError("Oversize Kvist presence")
    tmp = tempfile.NamedTemporaryFile(dir=card.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        os.replace(tmp.name, card)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class Presence:
    def __init__(self, agent: Any) -> None:
        self.root = Path(agent.executor.workspace).resolve(strict=True)
        self.key = uuid.uuid4().hex
        folder = _directory()
        folder.mkdir(mode=0o700, exist_ok=True)
        self.card = folder / (self.key + ".json")
        self.lock = self.card.with_suffix(".live")
        self.previous = None
        self.fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            if not _try_lock(self.fd):
                raise OSError("Kvist presence lock unavailable")
        except OSError:
            os.close(self.fd)
            self.lock.unlink(missing_ok=True)
            raise

    def publish(self, agent: Any, action: str) -> None:
        state = agent._state
        title = agent._session_title or agent.current_session
        files = tuple(state.files_changed[-8:])
        snapshot = (title, state.current_agent_role, action, files)
        if self.previous == snapshot:
            return
        data = {
            "workspace": str(self.root),
            "session": agent.current_session,
            "title": _text(title),
            "run": agent._run_id or self.key,
            "role": state.current_agent_role,
            "action": action,
            "files": [p for p in files if len(p) <= 512 and _visible_path(Path(p))],
        }
        try:
            _replace_card(self.card, data)
            self.previous = snapshot
        except _STORAGE_ERRORS as error:
            _LOG.debug("Cannot publish Kvist presence: %s", error)

    def close(self) -> None:
        try:
            self.card.unlink(missing_ok=True)
        finally:
            os.close(self.fd)
        self.lock.unlink(missing_ok=True)


@contextmanager
def registered(agent: Any) -> Iterator[None]:
    if agent.is_helper:
        yield
        return
    try:
        presence = Presence(agent)
    except _STORAGE_ERRORS as error:
        _LOG.debug("Kvist presence unavailable: %s", error)
        yield
        return
    agent._state.presence = presence
    try:
        presence.publish(agent, "model")
        yield
    finally:
        agent._state.presence = None
        try:
            presence.close()
        except _STORAGE_ERRORS as error:
            _LOG.debug("Cannot remove Kvist presence: %s", error)


def _project(data: dict[str, Any], root: Path) -> dict[str, Any] | None:
    other = Path(data["workspace"])
    if not other.is_absolute() or ".." in other.parts:
        return None
    if other.is_relative_to(root):
        relative = other.relative_to(root)
        if relative.parts and not _visible_path(relative):
            return None
        scope = "./" + relative.as_posix() if relative.parts else "."
    elif root.is_relative_to(other):
        if not _visible_path(root.relative_to(other)):
            return None
        scope = "ancestor"
    else:
        return None
    files = []
    if not isinstance(data["files"], list) or len(data["files"]) > 8:
        return None
    for item in data["files"]:
        path = other / item
        if _visible_path(Path(item)) and path.is_relative_to(root):
            files.append(_text(path.relative_to(root).as_posix()))
    return {
        "workspace": _text(scope), "files": files,
        **{key: _text(data[key]) for key in ("session", "title", "run", "role", "action")},
    }


def active(agent: Any) -> list[dict[str, Any]]:
    """Only direct containment counts. A common parent never connects siblings."""
    root = Path(agent.executor.workspace).resolve(strict=True)
    own = getattr(agent._state, "presence", None)
    folder = _directory()
    if not folder.exists():
        return []
    rows = []
    for card, _ in list_json_object_entries(folder, boundary=folder.parent):
        if not re.fullmatch("[0-9a-f]{32}", card.stem) or (own and own.card == card):
            continue
        try:
            if not _live(card):
                continue
            raw = read_private_bytes(card, boundary=folder.parent, max_bytes=_MAX_CARD)
            if raw and (row := _project(json.loads(raw), root)):
                rows.append(row)
        except (*_STORAGE_ERRORS, KeyError, TypeError, AttributeError, RecursionError) as error:
            _LOG.debug("Ignoring unreadable Kvist presence: %s", error)
    return sorted(rows, key=lambda row: (row["workspace"], row["title"], row["run"]))


def unread_overlap(agent: Any, preview: dict[str, Any]) -> bool:
    """A live peer's recent edit is a reason to read first, never proof of ownership."""
    if preview.get("action_kind") != "file" or not preview.get("existed"):
        return False
    path = Path(preview["path"])
    if path.is_absolute() or os.path.normcase(path) in agent._state.file_versions:
        return False
    try:
        return any(path == Path(item) for row in active(agent) for item in row["files"])
    except _STORAGE_ERRORS as error:
        _LOG.debug("Cannot check recent Kvist edits: %s", error)
        return False


def snapshot(agent: Any, limit: int) -> dict[str, Any]:
    from kernel.session.session_search import SessionSearchError

    try:
        rows = active(agent)
    except _STORAGE_ERRORS as error:
        raise SessionSearchError("Kvist neighbors unavailable / Список соседей недоступен") from error
    return {"neighbors": rows[:limit], "total": len(rows), "untrusted": True}


def describe(agent: Any, ru: bool) -> tuple[bool, str]:
    try:
        rows = active(agent)
    except _STORAGE_ERRORS as error:
        _LOG.debug("Cannot list Kvist neighbors: %s", error)
        return False, "Список соседей недоступен" if ru else "Neighbors unavailable"
    if not rows:
        return True, "Нет активных соседей Kvist" if ru else "No active Kvist neighbors"
    lines = [("Активные соседи Kvist" if ru else "Active Kvist neighbors") + f" ({len(rows)})"]
    for row in rows:
        scope = row["workspace"]
        if scope == "ancestor":
            scope = "родительская папка" if ru else "parent workspace"
        action = row["action"]
        if action == "model":
            action = "ожидает модель" if ru else "waiting for model"
        lines.append(f"• {row['title']} · {row['run'][:8]} · {scope} · {row['role']} · {action}")
        if row["files"]:
            lines.append("  " + ", ".join(row["files"]))
    return True, "\n".join(lines)
