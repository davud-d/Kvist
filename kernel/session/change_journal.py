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
"""
from __future__ import annotations

import difflib
import errno
import hashlib
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kernel.session.durable_json import (
    JsonStorageCorruptError,
    JsonStorageError,
    delete_json_object,
    read_json_object,
    update_json_object,
)
from kernel.sandbox.secret_paths import (
    UnsafeSecretPathError,
    count_workspace_inode_aliases,
    is_secret_basename,
    is_secret_dir_name,
)

_JOURNAL_VERSION = 1
_JOURNAL_RELATIVE_PATH = Path(".kvist") / "change_journal.json"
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
        return {**document, "version": _JOURNAL_VERSION, "baseline": baseline}

    try:
        document = update_json_object(
            journal_path(workspace), _record, boundary=workspace, empty_as_missing=True
        )
        if pending_digest is not None:
            return document["baseline"][relative_path]["turn"]["content"]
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


def clear_journal(workspace: Path) -> None:
    delete_json_object(journal_path(workspace), boundary=workspace)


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
            if self._create_parents:
                self._parent_path.mkdir(parents=True, exist_ok=True)
            elif not self._parent_path.is_dir():
                # As where the folders are opened one by one: the caller decides whether to make them again.
                raise JournalPathBindingError(self.relative_path)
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
        temp_name = f".{self.name}.{os.getpid()}.revert.tmp"
        if _HAS_DIR_FD:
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
        target = self._parent_path / self.name
        tmp = self._parent_path / temp_name
        tmp.write_bytes(encoded)
        try:
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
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


def _render_diff_sections(
    workspace: Path,
    baseline: dict[str, dict[str, Any]],
) -> list[str]:
    """Build the per-path unified-diff sections for a baseline mapping."""
    sections: list[str] = []
    for relative_path in sorted(baseline):
        if journal_path_violation(workspace, relative_path) is not None:
            continue
        entry = baseline[relative_path]
        before = entry.get("content") or "" if entry.get("existed") else ""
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

    sections = _render_diff_sections(workspace, baseline)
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
            diff = change.get("diff")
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
    reverted: list[RevertedFile] = []
    remaining: dict[str, dict[str, Any]] = {}
    for relative_path in sorted(baseline):
        result = _restore(workspace, relative_path, baseline[relative_path])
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
        (baseline[path]["turn"]["existed"], baseline[path]["turn"]["content"])
        != (baseline[path].get("existed"), baseline[path].get("content"))
        for path in paths
    )


def revert_last_request(workspace: Path) -> list[RevertedFile]:
    """Put back what the latest writing request changed, keeping earlier work.

    The same ownership rules as :func:`revert_workspace`. Only that one request
    can be undone this way: no earlier snapshots are kept.
    """
    baseline = load_baseline(workspace)
    reverted: list[RevertedFile] = []
    for relative_path in last_request_paths(baseline):
        entry = baseline[relative_path]
        before = {**entry["turn"], "last_digest": entry.get("last_digest")}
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
        if (before["existed"], before["content"]) == (entry.get("existed"), entry.get("content")):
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
