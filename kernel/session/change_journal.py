# -*- coding: utf-8 -*-
"""Workspace-global write-ahead journal of the file content that existed before
the agent's first write to each path, so agent changes can be reverted.

The journal is a *safety* mechanism, not best-effort history: a reversible
agent-owned mutation may only proceed once its pre-change baseline is durably
recorded, so :func:`record_baseline` refuses (raises) on a corrupt journal and
the executor aborts the write before touching the file.

Provenance is tracked per path with three digests plus transaction identity:

* ``last_digest`` — hash of the content the agent last *successfully committed*
  (advanced only by :func:`promote_baseline` after the atomic write returns and
  only when the run/action identity of the pending write still matches).
* ``pending_digest`` (+ ``pending_run_id`` / ``pending_action_id``) — the
  in-flight write recorded write-ahead, bound to the exact action that created
  it so a different action can never finalise it.
* ``commit_unconfirmed`` — set when the filesystem write landed but journal
  promotion did not, marking a partial commit for conservative recovery.

Every filesystem access driven by a journal path goes through the fd-relative
primitives below, which bind validation and use to the same directory object
(closing the validate-then-use TOCTOU window) and enforce the same symlink,
hardlink/inode-containment, ``.kvist`` and secret-path policy as the executor.

Format. The journal is one JSON document that every change rewrites whole (with its backup, flushed to the
disk), so its size is paid on every file edit and every request. The big parts are texts: a baseline's
``content``, the ``turn.content`` and the ``diff`` of each pending and committed session change. Such a text
longer than ``_INLINE_LIMIT`` bytes lives in ``.kvist/journal-blobs/<sha256 of the UTF-8 text>`` and the
document holds ``{"blob": "<sha256>"}`` in its place; shorter texts, and every text of a journal written
before blobs existed, stay inline strings and read as before. A blob is immutable and named by its hash, so
equal texts (the baseline and the turn start of a file, the same diff twice) are one file and an existing one
is never rewritten. A blob is flushed and renamed into place before the document update that names it, so a
crash leaves at worst an unreferenced blob, never a reference to a missing one. The first
:func:`record_baseline` that finds a long inline text moves all of them out. Nothing on the write path
(record, promote, mark, status) reads a blob; reading happens where a text is used (revert, diff reports) and
checks the hash, and a missing or altered blob is as unusable as a corrupt journal. Blobs that no entry
references are deleted by the sweep after a revert; :func:`clear_journal` removes the folder.
"""
from __future__ import annotations

import difflib
import errno
import hashlib
import os
import re
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kernel.session.durable_json import (
    JsonStorageCorruptError,
    JsonStorageError,
    _ensure_private_parents,
    delete_json_object,
    delete_private_tree,
    read_json_object,
    read_private_bytes,
    _fsync_directory,
    _replace_path,
    update_json_object,
    validate_storage_path,
)
from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored
from kernel.sandbox.secret_paths import (
    UnsafeSecretPathError,
    count_workspace_inode_aliases,
    is_secret_basename,
    is_secret_dir_name,
)

_JOURNAL_VERSION = 1
_JOURNAL_RELATIVE_PATH = Path(".kvist") / "change_journal.json"
_BLOB_DIR_RELATIVE_PATH = Path(".kvist") / "journal-blobs"
# A text up to this many UTF-8 bytes stays inline: a reference would cost about as much as the text.
_INLINE_LIMIT = 1024
_BLOB_ID = re.compile(r"[0-9a-f]{64}\Z")
# Texts stored or read by this process, so the second edit of a file in one request does not read its
# baseline back from the disk. Small on purpose: it only has to cover the last few files written.
_RECENT_LIMIT = 8
# More new blobs than this are flushed with one sync instead of one flush each.
_SYNC_BATCH = 8
_recent_texts: dict[str, str] = {}
# Stands where a content digest would when the agent's write removed the file; never a hex digest.
DELETED_DIGEST = "deleted"

# fd-relative operations are only race-safe if every primitive we bind to a
# directory fd actually accepts one. os.replace lacks dir_fd support, so the
# atomic rename uses os.rename (equally atomic and overwriting on POSIX).
_HAS_DIR_FD = os.name != "nt" and {
    os.open, os.stat, os.unlink, os.rename
} <= os.supports_dir_fd


class JournalUnavailableError(RuntimeError):
    """The change journal cannot be read or written safely.

    Raised for a reversible mutation when the pre-change baseline cannot be
    durably recorded (corrupt journal), so the caller can refuse the mutation
    instead of silently losing the ability to revert it.
    """


@dataclass(slots=True)
class RevertedFile:
    path: str
    action: str  # "restored", "deleted", or "skipped"
    reason: str = ""


def journal_path(workspace: Path) -> Path:
    return workspace / _JOURNAL_RELATIVE_PATH


def content_digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def blob_ids(content: bytes | None) -> list[str]:
    """Git hashes the object header too. Record both formats without invoking Git at write time."""
    if content is None:
        return []
    data = f"blob {len(content)}\0".encode("ascii") + content
    return [hashlib.sha1(data, usedforsecurity=False).hexdigest(), hashlib.sha256(data).hexdigest()]


# ── Blob store ───────────────────────────────────────────────────────────────


def _blob_dir(workspace: Path) -> Path:
    return workspace / _BLOB_DIR_RELATIVE_PATH


def _remember(digest: str, text: str) -> None:
    _recent_texts.pop(digest, None)
    _recent_texts[digest] = text
    while len(_recent_texts) > _RECENT_LIMIT:
        del _recent_texts[next(iter(_recent_texts))]


def _blob_id(value: Any) -> str:
    """The hash named by a ``{"blob": ...}`` reference; anything else is a damaged journal.

    The id becomes a file name, so a forged one must never be able to name another path.
    """
    ident = value.get("blob") if isinstance(value, dict) and len(value) == 1 else None
    if not isinstance(ident, str) or not _BLOB_ID.match(ident):
        raise JournalUnavailableError("The change journal holds a damaged text reference")
    return ident


def _store_text(workspace: Path, value: Any, pending: dict[str, bytes]) -> Any:
    """``value`` itself when it is short or not a text, else the reference to its blob.

    A blob that is not on the disk yet is queued in ``pending`` for :func:`_write_blobs`.
    """
    if not isinstance(value, str) or len(value) * 4 <= _INLINE_LIMIT:
        return value
    data = value.encode("utf-8")
    if len(data) <= _INLINE_LIMIT:
        return value
    digest = hashlib.sha256(data).hexdigest()
    target = validate_storage_path(_blob_dir(workspace) / digest, workspace)
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    # Renamed into place only when complete, so a file of the right size is the blob.
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_size != len(data):
        pending[digest] = data
    _remember(digest, value)
    return {"blob": digest}


def _write_blobs(workspace: Path, pending: dict[str, bytes]) -> None:
    """Make the queued blobs durable: written and flushed under temporary names, then renamed.

    Flushing one file costs a disk round trip on a hard disk, so a long list (the first migration of a
    big journal) is flushed together with one ``sync`` instead.
    """
    if not pending:
        return
    folder = _blob_dir(workspace)
    first = validate_storage_path(folder / next(iter(pending)), workspace)
    _ensure_private_parents(first, workspace)
    staged: list[tuple[int, str, Path]] = []
    unclosed: list[int] = []
    try:
        for digest, data in pending.items():
            target = validate_storage_path(folder / digest, workspace)
            descriptor, temp = tempfile.mkstemp(prefix=f".{digest}.", suffix=".tmp", dir=folder)
            staged.append((descriptor, temp, target))
            unclosed.append(descriptor)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
        if len(staged) > _SYNC_BATCH and hasattr(os, "sync"):
            os.sync()
        else:
            for descriptor, _, _ in staged:
                os.fsync(descriptor)
        # Windows renames no file that is still open.
        while unclosed:
            os.close(unclosed.pop())
        for _, temp, target in staged:
            _replace_path(Path(temp), target)
        staged.clear()
        _fsync_directory(folder)
    except OSError as error:
        raise JsonStorageError("Cannot write the change journal's texts") from error
    finally:
        for descriptor in unclosed:
            os.close(descriptor)
        for _, temp, _ in staged:
            try:
                os.unlink(temp)
            except OSError:
                pass


def _externalize(workspace: Path, baseline: dict[str, Any]) -> None:
    """Move every inline text above the limit into blobs (new texts and an old journal alike)."""
    pending: dict[str, bytes] = {}
    for entry in baseline.values():
        if not isinstance(entry, dict):
            continue
        holders: list[Any] = [entry, entry.get("turn"), entry.get("pending_session_change")]
        changes = entry.get("session_changes")
        if isinstance(changes, list):
            holders.extend(changes)
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            for key in ("content", "diff"):
                if key in holder:
                    holder[key] = _store_text(workspace, holder[key], pending)
    _write_blobs(workspace, pending)


def resolve_text(workspace: Path, value: Any) -> str | None:
    """The text behind an inline string or a blob reference, hash-checked.

    Raises :class:`JournalUnavailableError` for a missing, unreadable or altered blob: a wrong text is
    never handed back.
    """
    if value is None or isinstance(value, str):
        return value
    ident = _blob_id(value)
    cached = _recent_texts.get(ident)
    if cached is not None:
        return cached
    try:
        raw = read_private_bytes(_blob_dir(workspace) / ident, boundary=workspace)
    except JsonStorageError as error:
        raise JournalUnavailableError(f"The change journal's text {ident[:12]} cannot be read") from error
    if raw is None or hashlib.sha256(raw).hexdigest() != ident:
        raise JournalUnavailableError(f"The change journal's text {ident[:12]} is missing or damaged")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise JournalUnavailableError(f"The change journal's text {ident[:12]} is damaged") from error
    _remember(ident, text)
    return text


def _text_key(value: Any) -> str | None:
    """Equal for equal texts whether inline or a blob; reads nothing."""
    if value is None:
        return None
    return content_digest(value) if isinstance(value, str) else _blob_id(value)


def _text_digest(value: Any) -> str:
    """``content_digest`` of the text (empty for None) without reading its blob."""
    if isinstance(value, dict):
        return _blob_id(value)
    return content_digest(value or "")


def _sweep_blobs(workspace: Path) -> None:
    """Delete the blobs that no entry references. Runs under the journal's lock, so no writer is half-way."""
    folder = _blob_dir(workspace)
    if not folder.is_dir():
        return

    def _sweep(document: dict[str, Any]) -> dict[str, Any]:
        used: set[str] = set()
        baseline = document.get("baseline")
        for entry in baseline.values() if isinstance(baseline, dict) else ():
            if not isinstance(entry, dict):
                continue
            holders: list[Any] = [entry, entry.get("turn"), entry.get("pending_session_change")]
            if isinstance(entry.get("session_changes"), list):
                holders.extend(entry["session_changes"])
            for holder in holders:
                for key in ("content", "diff"):
                    value = holder.get(key) if isinstance(holder, dict) else None
                    if isinstance(value, dict) and isinstance(value.get("blob"), str):
                        used.add(value["blob"])
        with os.scandir(folder) as listing:
            names = [item.name for item in listing if not item.is_dir(follow_symlinks=False)]
        for name in names:
            if name not in used:
                try:
                    os.unlink(folder / name)
                except FileNotFoundError:
                    pass
        return document

    try:
        # Unchanged document: not flushed again, the durable copy already says the same.
        update_json_object(
            journal_path(workspace), _sweep, boundary=workspace, empty_as_missing=True, durable=False
        )
    except JsonStorageError:
        pass  # Leftover blobs are harmless and the next sweep takes them.


def _materialized(workspace: Path, state: dict[str, Any]) -> dict[str, Any]:
    """A copy of a baseline/turn state with its content as text."""
    return {**state, "content": resolve_text(workspace, state.get("content"))}


# ── Journal document access ──────────────────────────────────────────────────


def journal_status(workspace: Path) -> str:
    """Classify the journal: ``absent`` / ``empty`` / ``valid`` / ``corrupt``."""
    path = journal_path(workspace)
    if not path.exists() and not path.with_suffix(path.suffix + ".bak").exists():
        return "absent"
    try:
        document = read_json_object(path, boundary=workspace, empty_as_missing=True)
    except JsonStorageCorruptError:
        return "corrupt"
    if not document:
        return "empty"
    baseline = document.get("baseline")
    if not isinstance(baseline, dict) or not baseline:
        return "empty"
    return "valid"


def load_baseline(workspace: Path) -> dict[str, dict[str, Any]]:
    """Return the per-path baseline, raising on corruption.

    Safety-sensitive callers (revert, reconciliation) must NOT mistake a corrupt
    journal for an empty one, so corruption propagates as
    :class:`JournalUnavailableError` rather than being swallowed.
    """
    try:
        document = read_json_object(
            journal_path(workspace), boundary=workspace, empty_as_missing=True
        )
    except JsonStorageCorruptError as error:
        raise JournalUnavailableError(
            "The change journal is corrupt and has no valid backup"
        ) from error
    baseline = document.get("baseline")
    if not isinstance(baseline, dict):
        return {}
    return {path: entry for path, entry in baseline.items() if isinstance(entry, dict)}


def record_baseline(
    workspace: Path,
    *,
    relative_path: str,
    existed: bool,
    content: str | None,
    session: str | None = None,
    new_content: str | None = None,
    pending_digest: str | None = None,
    run_id: str | None = None,
    action_id: str | None = None,
) -> str | None:
    """Record the write and return the text before this request (None for a new path).

    Called BEFORE the irreversible mutation. Stores the baseline on first touch
    and (re)binds the in-flight ``pending_digest`` to the ``run_id``/``action_id``
    of the exact action. Raises :class:`JournalUnavailableError` if the record
    cannot be durably written, so the caller can refuse the mutation.
    """

    def _record(document: dict[str, Any]) -> dict[str, Any]:
        baseline = document.get("baseline")
        if not isinstance(baseline, dict):
            baseline = {}
        request = document.get("request", 0)
        entry = baseline.get(relative_path)
        if not isinstance(entry, dict):
            entry = {
                "existed": existed,
                "content": content,
                "session": session,
                "session_changes": [],
            }
            baseline[relative_path] = entry
        if pending_digest is not None:
            # What the path held before this request first wrote it: /revert of the last request.
            turn = entry.get("turn")
            if not isinstance(turn, dict) or turn.get("request") != request:
                entry["turn"] = {
                    "request": request, "existed": existed, "content": content if existed else None,
                    "history_start": len(entry["session_changes"]) if isinstance(entry.get("session_changes"), list) else 0,
                }
            # A first-touch baseline cannot attribute later writes by other
            # sessions. Keep each write's patch until its transaction commits.
            entry.pop("pending_session_change", None)
            deleted = pending_digest == DELETED_DIGEST
            entry["pending_session_history_missing"] = new_content is None and not deleted
            if new_content is not None or deleted:
                entry["pending_session_change"] = {
                    "session": session,
                    "run": run_id,
                    "before": blob_ids((content or "").encode("utf-8") if existed else None),
                    "after": blob_ids(None if deleted else new_content.encode("utf-8")),
                    "diff": "".join(difflib.unified_diff(
                        (content or "").splitlines(keepends=True),
                        (new_content or "").splitlines(keepends=True),
                        fromfile=relative_path if existed else "/dev/null",
                        tofile="/dev/null" if deleted else relative_path,
                    )),
                }
            entry["pending_digest"] = pending_digest
            entry["pending_run_id"] = run_id
            entry["pending_action_id"] = action_id
            entry.pop("commit_unconfirmed", None)
        # Blobs are written here, before the document that names them.
        _externalize(workspace, baseline)
        return {**document, "version": _JOURNAL_VERSION, "baseline": baseline}

    try:
        document = update_json_object(
            journal_path(workspace), _record, boundary=workspace, empty_as_missing=True
        )
        if pending_digest is not None:
            # The text this very call (or an earlier edit of the request) stored: the process remembers it.
            return resolve_text(workspace, document["baseline"][relative_path]["turn"]["content"])
        return None
    except JsonStorageCorruptError as error:
        raise JournalUnavailableError(
            "Cannot record write-ahead recovery state: the change journal is corrupt"
        ) from error


def mark_request(workspace: Path) -> None:
    """A new request of the person starts: its writes are what ``/revert`` of the last request undoes."""
    if journal_status(workspace) != "valid":
        return

    def _mark(document: dict[str, Any]) -> dict[str, Any]:
        document["request"] = document.get("request", 0) + 1
        return document

    try:
        # A counter, written before the request is sent; the write-ahead record of the first change
        # flushes it together with the journal.
        update_json_object(
            journal_path(workspace), _mark, boundary=workspace, empty_as_missing=True, durable=False
        )
    except JsonStorageError as error:
        raise JournalUnavailableError("Cannot mark a new request in the change journal") from error


def promote_baseline(
    workspace: Path,
    relative_path: str,
    expected_pending_digest: str,
    *,
    run_id: str | None = None,
    action_id: str | None = None,
) -> bool:
    """Compare-and-promote: ``last_digest = pending_digest`` iff the pending
    write still matches the completing transaction (digest AND run/action id).

    Binds promotion to one transaction so a stale or interleaved pending write
    from a different action can never be promoted. Returns whether the promotion
    happened; raises :class:`JournalUnavailableError` on corruption.
    """
    promoted = False

    def _promote(document: dict[str, Any]) -> dict[str, Any]:
        nonlocal promoted
        baseline = document.get("baseline")
        if not isinstance(baseline, dict):
            baseline = {}
        entry = baseline.get(relative_path)
        if (
            isinstance(entry, dict)
            and entry.get("pending_digest") == expected_pending_digest
            and entry.get("pending_run_id") == run_id
            and entry.get("pending_action_id") == action_id
        ):
            entry["last_digest"] = expected_pending_digest
            change = entry.pop("pending_session_change", None)
            if isinstance(change, dict):
                changes = entry.get("session_changes")
                if not isinstance(changes, list):
                    changes = []
                    entry["session_history_incomplete"] = True
                # Nested workspaces have separate journals but serialize their writes to one path.
                change["written_ns"] = time.time_ns()
                changes.append(change)
                entry["session_changes"] = changes
            if entry.pop("pending_session_history_missing", False):
                entry["session_history_incomplete"] = True
            entry.pop("commit_unconfirmed", None)
            promoted = True
        return {**document, "version": _JOURNAL_VERSION, "baseline": baseline}

    try:
        update_json_object(
            journal_path(workspace), _promote, boundary=workspace, empty_as_missing=True
        )
    except JsonStorageCorruptError as error:
        raise JournalUnavailableError(
            "Cannot promote the write-ahead journal: it is corrupt"
        ) from error
    return promoted


def mark_commit_unconfirmed(workspace: Path, relative_path: str) -> None:
    """Flag a path whose filesystem write landed but journal promotion did not.

    Best-effort diagnostic marker for a partial commit; recovery already treats
    unpromoted content as unowned, this only makes the state visible.
    """

    def _mark(document: dict[str, Any]) -> dict[str, Any]:
        baseline = document.get("baseline")
        if not isinstance(baseline, dict):
            baseline = {}
        entry = baseline.get(relative_path)
        if isinstance(entry, dict):
            entry["commit_unconfirmed"] = True
        return {**document, "version": _JOURNAL_VERSION, "baseline": baseline}

    try:
        update_json_object(
            journal_path(workspace), _mark, boundary=workspace, empty_as_missing=True
        )
    except JsonStorageCorruptError:
        pass


def forget_outside_entries(workspace: Path) -> None:
    """Drop the entries with absolute paths from a journal that another computer's Kvist wrote.

    An absolute path stands for a file the person named with ``@file:``; in a folder that came from
    elsewhere nobody here named it, and /revert would write wherever it says.
    """

    def _forget(document: dict[str, Any]) -> dict[str, Any]:
        baseline = document.get("baseline")
        if isinstance(baseline, dict):
            document["baseline"] = {path: entry for path, entry in baseline.items() if not Path(path).anchor}
        return document

    try:
        if journal_status(workspace) == "absent":
            return
        # The write mirrors the new document into the backup, so no dirty copy stays behind.
        update_json_object(journal_path(workspace), _forget, boundary=workspace, empty_as_missing=True)
    except JsonStorageCorruptError:
        pass  # No copy of it can be read, so nothing can be reverted from it either.


def clear_journal(workspace: Path) -> None:
    delete_json_object(journal_path(workspace), boundary=workspace)
    # After the journal: a crash in between leaves unreferenced blobs, never a journal without its texts.
    delete_private_tree(_blob_dir(workspace), boundary=workspace)


# ── TOCTOU-safe workspace filesystem primitives ──────────────────────────────


def journal_path_violation(workspace: Path, relative_path: str) -> str | None:
    """Cheap lexical/secret pre-check for a journal path (no fs binding).

    Rejects boundary escapes, ``.kvist`` and ``.git`` (case-insensitively) and secret paths.
    ``.git`` holds hooks and config that run on the host, so a journal entry (which may have arrived with a
    cloned project) must never write there; ``.gitignore`` and the like are different names and stay allowed.
    Symlink/hardlink/identity enforcement is bound to the actual operation by
    the fd-relative primitives below, so this is only the first gate.
    """
    candidate = Path(relative_path)
    # An absolute path is a file outside the workspace that the person named with @file: and Kvist changed.
    if not candidate.parts:
        return "path is empty"
    if any(part in ("..", ".") for part in candidate.parts):
        return "path traverses outside the workspace"
    if any(
        part.casefold() in (".kvist", ".git") or is_secret_dir_name(part)
        for part in candidate.parts
    ):
        return "path names protected internal or secret storage"
    if is_secret_basename(candidate.name):
        return "path names a protected secret file"
    return None


class JournalPathBindingError(RuntimeError):
    def __init__(self, relative_path: str, reason: str = "cannot be bound safely") -> None:
        super().__init__(f"Journal path {relative_path!r} {reason}")
        self.relative_path = relative_path
        self.reason = reason


class _SafeChild:
    """An open handle to a validated workspace parent directory + final name.

    On POSIX every directory component is opened with ``O_NOFOLLOW|O_DIRECTORY``
    relative to the previous one, so a component swapped to a symlink after the
    lexical check fails the open — validation and use refer to the same objects.
    """

    __slots__ = ("workspace", "relative_path", "dir_fd", "name", "_parent_path", "_create_parents")

    def __init__(self, workspace: Path, relative_path: str, *, create_parents: bool = False) -> None:
        """``create_parents`` makes missing directories on the way, one component at a time:
        a file deleted together with its folder can only be restored into a folder that exists."""
        self.workspace = workspace
        self.relative_path = relative_path
        self.dir_fd: int | None = None
        self._create_parents = create_parents
        parts = Path(relative_path).parts
        self.name = parts[-1]
        self._parent_path = workspace.joinpath(*parts[:-1]) if len(parts) > 1 else workspace

    def __enter__(self) -> _SafeChild:
        if not _HAS_DIR_FD:
            # Checked before mkdir too: a linked folder must not get even an empty directory made outside.
            self._require_unlinked_parent()
            if self._create_parents:
                self._parent_path.mkdir(parents=True, exist_ok=True)
            elif not self._parent_path.is_dir():
                # As where the folders are opened one by one: the caller decides whether to make them again.
                raise JournalPathBindingError(self.relative_path)
            self._require_unlinked_parent()
            return self
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        root = os.open(self.workspace, flags)
        fd = root
        try:
            for part in Path(self.relative_path).parts[:-1]:
                if self._create_parents:
                    try:
                        os.mkdir(part, mode=0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                nxt = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = nxt
        except OSError:
            os.close(fd)
            raise JournalPathBindingError(self.relative_path)
        self.dir_fd = fd
        return self

    def _require_unlinked_parent(self) -> None:
        """Without descriptor-relative calls: no folder on the way may have become a link or a junction."""
        expected = self.workspace.resolve().joinpath(*Path(self.relative_path).parts[:-1])
        if self._parent_path.resolve() != expected:
            raise JournalPathBindingError(self.relative_path, "symbolic link")

    def __exit__(self, *exc: object) -> None:
        if self.dir_fd is not None:
            os.close(self.dir_fd)
            self.dir_fd = None

    def _final_info(self) -> os.stat_result | None:
        if _HAS_DIR_FD:
            try:
                return os.stat(self.name, dir_fd=self.dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                return None
        try:
            return (self._parent_path / self.name).lstat()
        except FileNotFoundError:
            return None

    def _reject_unsafe(self, info: os.stat_result) -> None:
        if stat.S_ISLNK(info.st_mode):
            raise JournalPathBindingError(self.relative_path, "symbolic link")
        if not stat.S_ISREG(info.st_mode):
            raise JournalPathBindingError(self.relative_path, "not a regular file")
        # Hardlink/inode containment, matching the executor's policy: a
        # multiply-linked inode is safe only if every alias lives in the
        # workspace. Aliases inside ``.kvist`` are not counted, so containment
        # there stays unproven and the target is rejected.
        if info.st_nlink > 1:
            try:
                aliases = count_workspace_inode_aliases(
                    self.workspace, (info.st_dev, info.st_ino)
                )
            except UnsafeSecretPathError:
                raise JournalPathBindingError(self.relative_path, "unprovable hard links")
            if aliases < info.st_nlink:
                raise JournalPathBindingError(self.relative_path, "unsafe hard links")

    def read_bytes(self) -> bytes | None:
        info = self._final_info()
        if info is None:
            return None
        self._reject_unsafe(info)
        if _HAS_DIR_FD:
            fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.dir_fd)
            with os.fdopen(fd, "rb", closefd=True) as handle:
                return handle.read()
        return (self._parent_path / self.name).read_bytes()

    def is_regular_file(self) -> bool:
        info = self._final_info()
        return info is not None and stat.S_ISREG(info.st_mode)

    def atomic_write_text(self, text: str) -> None:
        encoded = text.encode("utf-8")
        existing = self._final_info()
        if existing is not None:
            self._reject_unsafe(existing)
        mode = stat.S_IMODE(existing.st_mode) if existing is not None else 0o644
        if _HAS_DIR_FD:
            temp_name = f".{self.name}.{os.getpid()}.revert.tmp"
            fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                mode,
                dir_fd=self.dir_fd,
            )
            replaced = False
            try:
                os.write(fd, encoded)
                os.fsync(fd)
                os.close(fd)
                fd = -1
                os.rename(temp_name, self.name, src_dir_fd=self.dir_fd, dst_dir_fd=self.dir_fd)
                replaced = True
                _fsync_dir_fd(self.dir_fd)
            finally:
                if fd >= 0:
                    os.close(fd)
                if not replaced:
                    try:
                        os.unlink(temp_name, dir_fd=self.dir_fd)
                    except OSError:
                        pass
            return
        # mkstemp: an unpredictable name opened exclusively, so nothing planted there is written through.
        descriptor, temp = tempfile.mkstemp(prefix=f".{self.name}.", suffix=".revert.tmp", dir=self._parent_path)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encoded)
            os.chmod(temp, mode)
            os.replace(temp, self._parent_path / self.name)
        except OSError:
            Path(temp).unlink(missing_ok=True)
            raise

    def unlink(self) -> None:
        info = self._final_info()
        if info is None:
            return
        self._reject_unsafe(info)
        if _HAS_DIR_FD:
            os.unlink(self.name, dir_fd=self.dir_fd)
        else:
            (self._parent_path / self.name).unlink()


def _fsync_dir_fd(dir_fd: int | None) -> None:
    if dir_fd is None:
        return
    try:
        os.fsync(dir_fd)
    except OSError as error:
        if error.errno not in {errno.EBADF, errno.EINVAL, errno.ENOTSUP}:
            raise


# ── Reporting, revert, reconciliation ────────────────────────────────────────


def _entry_label(relative_path: str, entry: dict[str, Any]) -> str:
    session = entry.get("session")
    if isinstance(session, str) and session:
        return f"{relative_path} (session: {session})"
    return relative_path


def _closed_by_person(workspace: Path, relative_path: str) -> bool:
    """A diff shows contents, so a path in KVIST-IGNORE.md (or an unreadable list) leaves it out."""
    try:
        return is_ignored(workspace, relative_path)
    except IgnoreFileError:
        return True


def _render_diff_sections(
    workspace: Path,
    baseline: dict[str, dict[str, Any]],
) -> list[str]:
    """Build the per-path unified-diff sections for a baseline mapping."""
    sections: list[str] = []
    for relative_path in sorted(baseline):
        if journal_path_violation(workspace, relative_path) is not None:
            continue
        if _closed_by_person(workspace, relative_path):
            continue
        entry = baseline[relative_path]
        before = resolve_text(workspace, entry.get("content")) or "" if entry.get("existed") else ""
        try:
            with _SafeChild(workspace, relative_path) as child:
                raw = child.read_bytes()
        except JournalPathBindingError:
            continue
        after = raw.decode("utf-8", errors="replace") if raw is not None else ""

        if before == after:
            continue

        from_label = relative_path if entry.get("existed") else "/dev/null"
        to_label = relative_path if raw is not None else "/dev/null"
        diff_lines = difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=from_label,
            tofile=to_label,
        )
        note = " [filesystem write unconfirmed in journal]" if entry.get("commit_unconfirmed") else ""
        sections.append(f"# {_entry_label(relative_path, entry)}{note}\n" + "".join(diff_lines))
    return sections


_DAMAGED_TEXT_REPORT = (
    "The change journal is damaged: a stored text is missing or altered, so its history "
    "cannot be shown. Reset it to start tracking afresh "
    "(remove .kvist/change_journal.json and .kvist/journal-blobs)."
)


def build_diff_report(workspace: Path) -> str:
    """Unified diff between baseline and current content for every tracked path.

    Reports corruption explicitly rather than pretending the journal is empty,
    and reads through the TOCTOU-safe primitive so a tampered/raced path can
    neither disclose content outside the workspace nor follow a symlink.
    """
    try:
        baseline = load_baseline(workspace)
    except JournalUnavailableError:
        return (
            "The change journal is corrupt and cannot be read. Its history and "
            "revert data are unavailable until the journal is reset "
            "(remove .kvist/change_journal.json to start tracking afresh)."
        )
    if not baseline:
        return "No tracked agent changes — the change journal is empty."

    try:
        sections = _render_diff_sections(workspace, baseline)
    except JournalUnavailableError:
        return _DAMAGED_TEXT_REPORT
    if not sections:
        return "No net agent changes remain — every tracked file matches its baseline."
    return "\n".join(sections)


def build_session_diff_report(workspace: Path, session: str | None) -> str:
    """Show committed write patches attributed to one session.

    Historical patches must not use current filesystem content: a later
    session or an external editor may have changed the same path again.
    """
    try:
        baseline = load_baseline(workspace)
    except JournalUnavailableError:
        return (
            "The change journal is corrupt and cannot be read. Its history and "
            "revert data are unavailable until the journal is reset "
            "(remove .kvist/change_journal.json to start tracking afresh)."
        )

    try:
        return _session_diff_sections(workspace, baseline, session)
    except JournalUnavailableError:
        return _DAMAGED_TEXT_REPORT


def _session_diff_sections(workspace: Path, baseline: dict[str, dict[str, Any]], session: str | None) -> str:
    sections: list[str] = []
    history_missing = False
    for path, entry in sorted(baseline.items()):
        if journal_path_violation(workspace, path) is not None:
            continue
        try:
            with _SafeChild(workspace, path) as child:
                child.read_bytes()
        except JournalPathBindingError:
            continue
        changes = entry.get("session_changes")
        history_missing = history_missing or bool(entry.get("session_history_incomplete"))
        if not isinstance(changes, list):
            history_missing = True
            continue
        for change in changes:
            if not isinstance(change, dict) or change.get("session") != session:
                continue
            diff = resolve_text(workspace, change.get("diff"))
            if isinstance(diff, str) and diff:
                sections.append(f"# {_entry_label(path, change)}\n{diff}")

    if history_missing:
        sections.append(
            "Earlier journal entries have no per-session history. "
            "Use /changes for the workspace-wide diff."
        )
    if not sections:
        return (
            f"No recorded agent changes for session {session or '?'} — either "
            "nothing was committed yet, or the journal holds other sessions."
        )
    return "\n".join(sections)


def revert_workspace(workspace: Path) -> list[RevertedFile]:
    """Restore tracked paths to their recorded baselines.

    Only content whose hash matches the agent's last *promoted* write
    (``last_digest``) is overwritten or deleted; anything else — later user
    edits, user deletions of pre-existing files, and unconfirmed partial commits
    — is skipped and keeps its baseline. Restores/deletes go through the
    TOCTOU-safe primitive, and a corrupt journal raises rather than silently
    doing nothing.
    """
    baseline = load_baseline(workspace)
    # Every text is read and checked before the first file is touched: a damaged one refuses the whole revert.
    states = {path: _materialized(workspace, entry) for path, entry in baseline.items()}
    reverted: list[RevertedFile] = []
    remaining: dict[str, dict[str, Any]] = {}
    for relative_path in sorted(baseline):
        result = _restore(workspace, relative_path, states[relative_path])
        if result is None:
            continue
        if result.action == "skipped":
            remaining[relative_path] = baseline[relative_path]
        reverted.append(result)
    _save_baseline(workspace, remaining)
    return reverted


def last_request_paths(baseline: dict[str, dict[str, Any]]) -> list[str]:
    """The paths written by the latest request that wrote any."""
    turns = {path: entry["turn"] for path, entry in baseline.items() if isinstance(entry.get("turn"), dict)}
    if not turns:
        return []
    latest = max(turn.get("request", 0) for turn in turns.values())
    return sorted(path for path, turn in turns.items() if turn.get("request", 0) == latest)


def last_request_differs(baseline: dict[str, dict[str, Any]]) -> bool:
    """Whether undoing the last request would leave something that undoing everything would not."""
    paths = last_request_paths(baseline)
    if not paths:
        return False
    return len(paths) < len(baseline) or any(
        (baseline[path]["turn"]["existed"], _text_key(baseline[path]["turn"]["content"]))
        != (baseline[path].get("existed"), _text_key(baseline[path].get("content")))
        for path in paths
    )


def revert_last_request(workspace: Path) -> list[RevertedFile]:
    """Put back what the latest writing request changed, keeping earlier work.

    The same ownership rules as :func:`revert_workspace`. Only that one request
    can be undone this way: no earlier snapshots are kept.
    """
    baseline = load_baseline(workspace)
    reverted: list[RevertedFile] = []
    paths = last_request_paths(baseline)
    states = {
        path: {**_materialized(workspace, baseline[path]["turn"]), "last_digest": baseline[path].get("last_digest")}
        for path in paths
    }
    for relative_path in paths:
        entry = baseline[relative_path]
        before = states[relative_path]
        result = _restore(workspace, relative_path, before)
        if result is not None:
            reverted.append(result)
        if result is not None and result.action == "skipped":
            continue
        entry["last_digest"] = content_digest(before["content"] or "") if before["existed"] else DELETED_DIGEST
        start = before.get("history_start")
        if isinstance(start, int) and isinstance(entry.get("session_changes"), list):
            for change in entry["session_changes"][start:]:
                if isinstance(change, dict):
                    change["reverted"] = True
        if (before["existed"], _text_key(entry["turn"]["content"])) == (
            entry.get("existed"), _text_key(entry.get("content"))
        ):
            del baseline[relative_path]
    for entry in baseline.values():
        entry.pop("turn", None)
    _save_baseline(workspace, baseline)
    return reverted


def _save_baseline(workspace: Path, baseline: dict[str, dict[str, Any]]) -> None:
    if not baseline:
        clear_journal(workspace)
        return
    update_json_object(
        journal_path(workspace),
        lambda document: {**document, "version": _JOURNAL_VERSION, "baseline": baseline},
        boundary=workspace,
    )
    _sweep_blobs(workspace)


def _restore(workspace: Path, relative_path: str, state: dict[str, Any]) -> RevertedFile | None:
    """Put one path back to ``state`` (existed/content) or say why not; None when it is there already."""
    violation = journal_path_violation(workspace, relative_path)
    if violation is not None:
        return RevertedFile(relative_path, "skipped", violation)
    try:
        return _restore_child(workspace, relative_path, state, create_parents=False)
    except JournalPathBindingError as error:
        # The folder went away with the file (delete_file on a folder): only a file that is
        # to come back gets its folders made again, never a file that is to stay deleted.
        if _plan_revert(state, None) != "restore":
            return RevertedFile(relative_path, "skipped", error.reason)
    try:
        return _restore_child(workspace, relative_path, state, create_parents=True)
    except JournalPathBindingError as error:
        return RevertedFile(relative_path, "skipped", error.reason)


def _restore_child(
    workspace: Path, relative_path: str, state: dict[str, Any], *, create_parents: bool
) -> RevertedFile | None:
    """One restore attempt; JournalPathBindingError when a folder on the way is missing or unsafe."""
    with _SafeChild(workspace, relative_path, create_parents=create_parents) as child:
        if child._final_info() is not None and not child.is_regular_file():
            return RevertedFile(relative_path, "skipped", "target is not a regular file")
        outcome = _plan_revert(state, child.read_bytes())
        if outcome == "noop":
            return None
        if outcome.startswith("skip:"):
            return RevertedFile(relative_path, "skipped", outcome[len("skip:"):])
        if outcome == "restore":
            child.atomic_write_text(state.get("content") or "")
            return RevertedFile(relative_path, "restored")
        child.unlink()
        return RevertedFile(relative_path, "deleted")


def _plan_revert(entry: dict[str, Any], current_bytes: bytes | None) -> str:
    existed = bool(entry.get("existed"))
    last_digest = entry.get("last_digest")
    current_digest = (
        hashlib.sha256(current_bytes).hexdigest() if current_bytes is not None else None
    )
    baseline_digest = content_digest(entry.get("content") or "") if existed else None

    if current_digest == baseline_digest:
        return "noop"
    agent_owned = (
        isinstance(last_digest, str)
        and current_digest is not None
        and current_digest == last_digest
    )
    if current_bytes is None:
        if last_digest == DELETED_DIGEST:
            return "restore"
        return "skip:file was deleted outside the agent's tracked writes"
    if not agent_owned:
        if entry.get("commit_unconfirmed"):
            return "skip:filesystem write was never confirmed in the journal"
        return "skip:changed outside the agent's tracked writes"
    return "restore" if existed else "delete"


def classify_pending_write(
    workspace: Path,
    relative_path: str,
    pre_digest: str | None,
    intended_digest: str,
    *,
    run_id: str | None = None,
    action_id: str | None = None,
) -> str:
    """Reconcile a crash-interrupted mutation against the current workspace.

    Returns ``agent_committed`` (intended content present AND promoted for this
    exact transaction), ``desired_present`` (intended content present but not
    provably agent-authored), ``not_executed`` (pre-content still present), or
    ``ambiguous``. Intent never implies authorship.
    """
    if journal_path_violation(workspace, relative_path) is not None:
        return "ambiguous"
    try:
        with _SafeChild(workspace, relative_path) as child:
            current_bytes = child.read_bytes()
    except JournalPathBindingError:
        return "ambiguous"
    if current_bytes is not None:
        current_digest = hashlib.sha256(current_bytes).hexdigest()
    else:
        current_digest = DELETED_DIGEST if intended_digest == DELETED_DIGEST else None
    if current_digest == intended_digest:
        try:
            entry = load_baseline(workspace).get(relative_path)
        except JournalUnavailableError:
            return "ambiguous"
        if isinstance(entry, dict) and entry.get("last_digest") == intended_digest and (
            entry.get("pending_run_id") in (None, run_id)
            and entry.get("pending_action_id") in (None, action_id)
        ):
            return "agent_committed"
        return "desired_present"
    if current_digest == pre_digest:
        return "not_executed"
    return "ambiguous"
