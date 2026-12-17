# -*- coding: utf-8 -*-
"""Attribute current Git deltas from confirmed file writes, never from activity or a diff alone."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from kernel.sandbox import workspace_state
from kernel.sandbox.redaction import sanitize_display_text
from kernel.session.agent_logging import is_valid_session_name
from kernel.session.change_journal import (
    JournalPathBindingError, _SafeChild, blob_ids, journal_path, journal_path_violation,
)
from kernel.session.durable_json import JsonStorageError, read_private_bytes


@dataclass(frozen=True, slots=True)
class _Write:
    when: int
    session: str
    run: str
    before: str
    after: str


def _oid(values: Any, width: int) -> str:
    if values == []:
        return "0" * width
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and len(value) == width and re.fullmatch("[0-9a-f]+", value):
                return value
    raise ValueError("Invalid Git object id in change journal")


def _writes(entry: dict, prefix: Path, width: int) -> list[_Write]:
    result = []
    for change in entry.get("session_changes", []):
        if not isinstance(change, dict):
            raise ValueError("Invalid journal change")
        if change.get("reverted") or "written_ns" not in change:
            continue
        session = change.get("session")
        if not is_valid_session_name(session):
            raise ValueError("Invalid journal session")
        run = change.get("run") or ""
        if not isinstance(run, str):
            raise ValueError("Invalid journal run")
        before = _oid(change.get("before"), width)
        after = _oid(change.get("after"), width)
        when = change["written_ns"]
        if not isinstance(when, int) or when <= 0:
            raise ValueError("Invalid journal timestamp")
        if before != after:
            result.append(_Write(when, str(prefix / session), run, before, after))
    return result


def _parent_session(root: Path, name: str) -> str:
    path = root / ".kvist" / "sessions" / f"{name}.json"
    if not is_valid_session_name(name) or not path.exists():
        return ""
    service = json.loads(read_private_bytes(path, boundary=root) or b"{}").get("service")
    parent = service.get("parent_session") if isinstance(service, dict) else None
    return parent if isinstance(parent, str) else ""


def _works_for(root: Path, name: str, session: str, cache: dict) -> bool:
    """A helper's edits belong to the session that started it, at any depth."""
    key = ("works for", name)
    if key not in cache:
        seen = {name}
        parent = _parent_session(root, name)
        while parent and parent != session and parent not in seen:
            seen.add(parent)
            parent = _parent_session(root, parent)
        cache[key] = parent == session
    return cache[key]


def _history(root: Path, path: Path, width: int, cache: dict) -> tuple[list[_Write], bool]:
    """A parent can inspect trusted descendant journals. Never read above the workspace."""
    writes = []
    pending = False
    for parent in reversed(path.parents):
        folder = root / parent
        if folder not in cache:
            # A corrupt journal should cost one read, even with many changed paths.
            cache[folder] = None
            cache[folder] = _journal(root, folder)
        if cache[folder] is None:
            raise ValueError("Unavailable journal")
        entry = cache[folder].get(str(path.relative_to(parent)))
        if not entry:
            continue
        if entry.get("commit_unconfirmed") or "pending_session_change" in entry or entry.get("pending_session_history_missing"):
            pending = True
        writes.extend(_writes(entry, parent, width))
    writes.sort(key=lambda write: write.when)
    return writes, pending


def _journal(root: Path, folder: Path) -> dict:
    if folder != root:
        if folder.is_symlink():
            raise ValueError("Linked directory")
        if not (folder / ".kvist").exists() or workspace_state.classify(folder) != workspace_state.OWNED:
            return {}
    # Normal recovery may write a stale backup back to disk. An inspection
    # must never repair a different workspace or claim ownership from a backup.
    raw = read_private_bytes(journal_path(folder), boundary=root)
    if raw is None:
        return {}
    document = json.loads(raw)
    if not isinstance(document, dict) or not isinstance(document.get("baseline"), dict):
        raise ValueError("Invalid change journal")
    baseline = document["baseline"]
    for entry in baseline.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("session_changes", []), list):
            raise ValueError("Invalid change journal entry")
        # Do not retain file contents and patches for each nested workspace.
        entry.pop("content", None)
        entry.pop("turn", None)
        for change in entry.get("session_changes", []):
            if isinstance(change, dict):
                change.pop("diff", None)
    return baseline


def _trace(writes: list[_Write], base: str, tip: str, session: str, run: str | None) -> dict:
    """Walk backwards only through matching content. Stop at today's base, even after a commit."""
    if base == tip:
        return {"state": "unknown"}
    authors = set()
    for write in reversed(writes):
        if write.after != tip:
            break
        authors.add((write.session, write.run if run else ""))
        tip = write.before
        if tip == base:
            break
    if not authors:
        return {"state": "unknown"}
    if tip != base or len(authors) > 1:
        state = "mixed"
    else:
        name, task = next(iter(authors))
        if name != session:
            state = "other"
        elif run and task != run:
            state = "previous" if task else "unknown"
        else:
            state = "own"
    return {"state": state, "sessions": sorted({name for name, _ in authors})}


def _disk_oid(root: Path, path: Path, width: int, mode: str) -> str:
    with _SafeChild(root, str(path)) as child:
        info = child._final_info()
        if (info is None) != (mode == "000000"):
            raise ValueError("File changed during status")
        if info is None:
            return "0" * width
        # Never walk an entire workspace to prove hard link containment for a warning.
        if info.st_nlink != 1 or info.st_size > 2 * 1024 * 1024:
            raise ValueError("Linked or oversized file")
        if os.name == "posix" and bool(info.st_mode & 0o100) != (mode == "100755"):
            raise ValueError("Executable bit changed")
        content = child.read_bytes()
        current = child._final_info()
        if (content is None or current is None or not os.path.samestat(info, current)
                or current.st_mtime_ns != info.st_mtime_ns or current.st_ctime_ns != info.st_ctime_ns):
            raise ValueError("File changed during read")
        return _oid(blob_ids(content), width)


def _classify(root: Path, path: Path, fields: list[str], session: str, run: str | None, cache: dict) -> dict:
    _, xy, sub, head_mode, index_mode, disk_mode, head, index = fields
    if len(xy) != 2 or sub != "N..." or len(head) not in (40, 64) or len(index) != len(head):
        return {"state": "unknown"}
    writes, pending = _history(root, path, len(head), cache)
    writes = [replace(write, session=session) if write.session != session
              and _works_for(root, write.session, session, cache) else write for write in writes]
    if pending:
        return {"state": "pending"}
    if not writes:
        return {"state": "unknown"}
    # Mode changes and links have no proof in a text-write journal.
    modes = {head_mode, index_mode, disk_mode} - {"000000"}
    if modes not in ({"100644"}, {"100755"}) or ("100755" in modes and head_mode == "000000"):
        return {"state": "unknown"}
    disk = _disk_oid(root, path, len(head), disk_mode)
    if xy[1] == "." and disk != index:
        return {"state": "unknown"}
    result = _trace(writes, head, disk, session, run)
    if xy[0] != ".":
        # A partially staged file is safe to attribute only where the index
        # corresponds to a complete recorded intermediate version.
        split = len(writes)
        tip = disk
        while split and tip != index and writes[split - 1].after == tip:
            tip = writes[split - 1].before
            split -= 1
        staged = _trace(writes[:split] if tip == index else writes, head, index, session, run)
        result["staged"] = staged
        if staged["state"] != result["state"] or staged.get("sessions") != result.get("sessions"):
            result["state"] = "mixed" if result.get("sessions") or staged.get("sessions") else "unknown"
    return result


def classify_status(root: Path, status: str, session: str, run: str | None, *, prefix: Path = Path()) -> dict:
    """Parse NUL-separated porcelain v2 with rename detection off. Never infer a clean tree from clipped output."""
    cache = {}
    files = {}
    complete = not status or status.endswith("\0")
    for record in status.split("\0")[:-1]:
        if record.startswith("? "):
            name = record[2:]
            fields = ["1", ".A", "N...", "000000", "000000", "100644", "0" * 40, "0" * 40]
        elif record.startswith("1 ") and record.count(" ") >= 8:
            *fields, name = record.split(" ", 8)
        elif record.startswith("u ") and record.count(" ") >= 10:
            name = record.split(" ", 10)[-1]
            fields = []
        else:
            complete = False
            continue
        path = prefix / name
        if path.anchor or "\ufffd" in name or ".." in path.parts:
            complete = False
            continue
        if journal_path_violation(root, str(path)):
            continue
        name = path.as_posix()
        if name in files:
            # A staged deletion and a replacement at the same path can be
            # separate records. Neither row alone describes that file.
            files[name] = {"path": name, "state": "unknown", "staged": {"state": "unknown"}}
            continue
        try:
            info = _classify(root, path, fields, session, run, cache) if fields else {"state": "unknown"}
        except (OSError, ValueError, RecursionError, JournalPathBindingError,
                JsonStorageError, workspace_state.StateKeyError):
            info = {"state": "unknown"}
        if fields and not fields[1].startswith(".") and "staged" not in info:
            info["staged"] = {"state": "pending" if info["state"] == "pending" else "unknown"}
        files[name] = {"path": name, **info}
    return {"files": list(files.values()), "complete": complete}


_LABELS = {
    "own": ("this session", "эта сессия"),
    "previous": ("earlier task", "другая задача сессии"),
    "other": ("other session", "другая сессия"),
    "mixed": ("mixed", "смешанные правки"),
    "pending": ("unconfirmed", "запись не подтверждена"),
    "unknown": ("unknown", "автор неизвестен"),
}


def _label(data: dict, ru: bool) -> str:
    names = ", ".join(data.get("sessions", []))
    return _LABELS[data["state"]][int(ru)] + (f" ({names})" if names else "")


def describe(report: dict, ru: bool) -> str:
    if not report["complete"] and not report["files"]:
        return "Не удалось проверить изменения Git в корне проекта." if ru else "Cannot check Git at the workspace root."
    if not report["complete"]:
        lines = ["Неполный список изменений Git." if ru else "Incomplete Git change list."]
    elif not report["files"]:
        return "Нет видимых изменений Git." if ru else "No visible Git changes."
    else:
        lines = ["Незакоммиченные изменения" if ru else "Uncommitted changes"]
    for row in report["files"]:
        line = f"{row['path']} — {_label(row, ru)}"
        if "staged" in row:
            line += (" · в индексе — " if ru else " · staged — ") + _label(row["staged"], ru)
        lines.append(sanitize_display_text(line).replace("\n", r"\n").replace("\r", r"\r"))
    return "\n".join(lines)


def caution(report: dict) -> str:
    """Surface conflicts once per explicit status result, with a fixed size budget."""
    risks = [row for row in report["files"] if row["state"] != "own"]
    if report["complete"] and not risks:
        return ""
    if report["complete"] and all(row["state"] == "unknown" and "staged" not in row for row in report["files"]):
        return ""
    risks.sort(key=lambda row: ("staged" not in row, row["state"] == "unknown"))
    lines = ["Check diffs and index before committing. Preserve unrelated changes."]
    for row in risks[:5]:
        path = repr(sanitize_display_text(row["path"]))
        label = _label(row, False)
        if "staged" in row:
            label += " | staged " + _label(row["staged"], False)
        label = sanitize_display_text(label).replace("\n", r"\n").replace("\r", r"\r")
        lines.append(f"{path[:100]} — {label[:100]}")
    if len(risks) > 5 or not report["complete"]:
        lines.append("Partial list.")
    return "\n".join(lines)
