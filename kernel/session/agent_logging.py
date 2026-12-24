# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from kernel.session.durable_json import (
    JsonStorageCorruptError,
    JsonStorageError,
    SyncBarrier,
    create_json_object,
    delete_json_object,
    delete_private_tree,
    exclusive_storage_lock,
    hold_publish_until,
    list_json_object_entries,
    read_backup_bytes,
    read_private_bytes,
    read_json_object,
    update_json_object,
    validate_storage_directory,
    validate_storage_path,
    write_json_object,
)
from kernel.plan import end_session
from kernel.sandbox.redaction import redact_text, redact_value
from kernel.session.session_events import (
    JOURNAL_SUFFIX,
    NATIVE_SUFFIX,
    delete_journal,
    delete_native_conversation,
    journal_size,
)
from kernel.session.session_titler import REVIEW_TURNS, TitleReview, conversation_turns
from kernel.session.session_usage import UsageTotals

_SESSION_VERSION = 1
_SESSION_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z", re.ASCII)


def get_logs_dir(self):
    return validate_storage_directory(
        self.executor.workspace / self.config.logs_dirname,
        self.executor.workspace,
    )


def is_valid_session_name(session_name: object) -> bool:
    return (
        isinstance(session_name, str)
        and _SESSION_NAME_RE.fullmatch(session_name) is not None
    )


def log_barrier(self) -> SyncBarrier:
    """The run's appended logs (exchanges, native conversation) that wait for their flush to disk."""
    barrier = getattr(self, "_log_barrier", None)
    if barrier is None:
        barrier = self._log_barrier = SyncBarrier()
    return barrier


def start_log_flush(self) -> Callable[[], None]:
    """Begin putting the appended logs on disk; the returned function waits for it.

    A failing disk costs the run its logs, never the run, so a failure is said, once, and not raised.
    """
    wait = log_barrier(self).start_flush()
    said = False

    def wait_and_say() -> None:
        nonlocal said
        try:
            wait()
        except JsonStorageError as error:
            if not said:
                said = True
                self._ui.debug_print(f"[session logs] not flushed to disk: {redact_text(str(error))}")

    return wait_and_say


def session_root(self) -> Path:
    """The folder whose ``.kvist`` holds the sessions of this host.

    An executor of a best-of run works in its own git worktree, but its session belongs
    beside its parent's, where the parent can read it; everything else works in the workspace.
    """
    return getattr(self, "session_workspace", None) or self.executor.workspace


def resolve_session_root(session_workspace: str | Path | None, workspace: Path) -> Path:
    """The session root a host is built with; the workspace itself unless one is named."""
    if session_workspace is None:
        return workspace
    return Path(session_workspace).resolve(strict=True)


def get_state_path(self, session_name: str = "default"):
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return validate_storage_path(
        session_root(self) / ".kvist" / "sessions" / f"{session_name}.json",
        session_root(self),
    )


def get_journal_path(self, session_name: str):
    """The session's event journal; its lifecycle is the session's own."""
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return validate_storage_path(
        session_root(self)
        / ".kvist"
        / "sessions"
        / f"{session_name}{JOURNAL_SUFFIX}",
        session_root(self),
    )


def get_native_path(self, session_name: str):
    """The conversation of the session's native run, kept for /resume; its lifecycle is the session's own."""
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return validate_storage_path(
        session_root(self)
        / ".kvist"
        / "sessions"
        / f"{session_name}{NATIVE_SUFFIX}",
        session_root(self),
    )


def get_exchange_path(self, session_name: str) -> Path:
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return session_root(self) / ".kvist" / "sessions" / f"{session_name}.exchanges.jsonl"


def get_btw_path(self, session_name: str) -> Path:
    """What /btw needs beside the conversation (kernel/agent/btw_card.py); its lifecycle is the session's own."""
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return validate_storage_path(
        session_root(self) / ".kvist" / "sessions" / f"{session_name}.btw.json", session_root(self)
    )


def get_compaction_path(self, session_name: str) -> Path:
    """The folder the originals of the session's compactions are archived in; its lifecycle is the session's own."""
    if not is_valid_session_name(session_name):
        raise ValueError(f"Invalid session name: {session_name!r}")
    return validate_storage_directory(
        session_root(self) / ".kvist" / "compact" / session_name,
        session_root(self),
    )


def _delete_compaction_archives(self, session: str) -> None:
    """Cut pieces of a conversation are part of it: they go when it goes."""
    delete_private_tree(get_compaction_path(self, session), boundary=session_root(self))


def _delete_conversations(self, session: str) -> None:
    root = session_root(self)
    delete_native_conversation(get_native_path(self, session), root)
    delete_journal(get_exchange_path(self, session), root)
    delete_journal(get_btw_path(self, session), root)


def get_active_session_path(self):
    return validate_storage_path(
        session_root(self) / ".kvist" / "active_session.json",
        session_root(self),
    )


def get_sessions_dir(self):
    return validate_storage_directory(
        session_root(self) / ".kvist" / "sessions",
        session_root(self),
    )


def _read_json_object(path, boundary=None) -> dict[str, Any]:
    root = boundary or path.parent.resolve(strict=True)
    return read_json_object(path, boundary=root)


def _write_json_object(path, data: dict[str, Any], boundary=None, *, durable: bool = True) -> None:
    root = boundary or path.parent.resolve(strict=True)
    write_json_object(path, data, boundary=root, durable=durable)


def _validated_session_document(
    data: dict[str, Any],
    session: str,
) -> dict[str, Any]:
    version = data.get("version")
    if version is None:
        return data
    if type(version) is not int or version != _SESSION_VERSION:
        detail = (
            f" {version}"
            if type(version) is int
            else " with an invalid type"
        )
        raise JsonStorageCorruptError(
            f"Unsupported session version{detail} for session {session!r}"
        )
    saved_session = data.get("session")
    if saved_session is not None and saved_session != session:
        raise JsonStorageCorruptError(
            f"Session file identity does not match session {session!r}"
        )
    return data


_STYLE_FAMILIES = ("agents", "chat")


def session_styles(data: dict[str, Any]) -> dict[str, str]:
    """The styles a session was opened with, falling back to the current pick.

    One session, one style: a plan and the steps that follow it must never come
    from different beliefs, so the choice is stamped when the session starts and
    every run inside it resolves the same files. A session written before styles
    existed carries none; it adopts the current preference once, when it is
    loaded, and keeps it from then on.
    """
    from kernel.config.user_config import get_saved_style

    stored = data.get("styles")
    resolved: dict[str, str] = {}
    for family in _STYLE_FAMILIES:
        value = stored.get(family) if isinstance(stored, dict) else None
        resolved[family] = (
            value if isinstance(value, str) and value.strip() else get_saved_style(family)
        )
    return resolved


def _session_checkpoint(data: dict[str, Any]) -> dict[str, Any] | None:
    checkpoint = data.get("checkpoint")
    if isinstance(checkpoint, dict) and "goal" in checkpoint:
        return checkpoint
    # Backward compatibility with the original flat checkpoint format.
    if "goal" in data:
        return data
    return None


_PERSISTED_MESSAGE_KEYS = ("role", "content", "reasoning_content", "sent", "framed")


def _serializable_chat_history(self) -> list[dict[str, Any]]:
    history = getattr(self, "_chat_history", [])
    if not isinstance(history, list):
        return []
    # ``reasoning_content`` is kept alongside role/content: DeepSeek thinking
    # mode returns HTTP 400 for a resumed history that carries an assistant
    # ``content`` without the ``reasoning_content`` it was produced with.
    return [
        {
            key: value
            for key, value in message.items()
            if key in _PERSISTED_MESSAGE_KEYS
        }
        for message in history
        if isinstance(message, dict)
    ]


MODEL_CHOICE_KEY = "model_choice"
# The folder of the session's own copy of the project (kernel/session/session_worktree.py).
WORKTREE_KEY = "worktree"


def model_choice_fields(config: Any) -> dict[str, Any]:
    """What the session runs with, for its document (kernel/session/model_choice.py); nothing without an agent's config."""
    names = {"provider": "provider", "fast": "fast_model", "smart": "smart_model", "effort": "reasoning_effort"}
    values = {key: getattr(config, name, None) for key, name in names.items()}
    if not all(isinstance(value, str) and value for value in values.values()):
        return {}
    return {MODEL_CHOICE_KEY: values}


def _session_document(
    self,
    checkpoint: dict[str, Any] | None = None,
    history_file: str | None = None,
) -> dict[str, Any]:
    """The document every checkpoint rewrites: everything but the two history lists.

    The lists are the bulk of a session and do not change during a run, so they live in an immutable sidecar
    (``_stage_history``) that the document names in ``history_file``. Without one the lists are empty.
    """
    document = {
        "version": _SESSION_VERSION,
        "session": getattr(self, "current_session", "default"),
        "updated_at": time.time(),
        "response_language": getattr(self, "_last_response_language", None),
        "styles": getattr(self, "_session_styles", None) or session_styles({}),
        "checkpoint": checkpoint,
        "title": getattr(self, "_session_title", None),
        "title_manual": bool(getattr(self, "_title_manual", False)),
        **end_session.document_fields(self),
        **model_choice_fields(getattr(self, "config", None)),
    }
    if getattr(self, "worktree", None):
        document[WORKTREE_KEY] = self.worktree
    if history_file is None:
        document["session_history"] = []
        document["chat_history"] = []
    else:
        document["history_file"] = history_file
    totals = getattr(self, "_usage_totals", None)
    if totals is not None and totals.calls:
        document["usage_totals"] = totals.to_dict()
    service = getattr(self, "service_session", None)
    if isinstance(service, dict):
        document["service"] = service
    sanitized = redact_value(document)
    assert isinstance(sanitized, dict)
    return sanitized


# --- The history sidecar ------------------------------------------------------
#
# ``<session>.history.<digest>.json`` holds ``{"session_history": [...], "chat_history": [...]}``, named by the
# digest of its own redacted bytes, so a file never changes after it is written. The session document names it
# in ``history_file`` and that write is the commit point: a crash before it leaves the document on the old
# sidecar, a crash after it on the new one. A document without ``history_file`` (every session written before
# this layout) carries the lists itself and is read as always; its next write moves them out.

_HISTORY_DIGEST_LENGTH = 16


def _history_name_re(session: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(session)}\.history\.[0-9a-f]{{{_HISTORY_DIGEST_LENGTH}}}\.json\Z")


def _history_path(self, session: str, name: str) -> Path:
    return validate_storage_path(
        session_root(self) / ".kvist" / "sessions" / name,
        session_root(self),
    )


def _history_lock_path(self, session: str) -> Path:
    # Not a session file: only the lock beside it is ever created.
    return session_root(self) / ".kvist" / "sessions" / f"{session}.history"


def _history_sidecars(self, session: str) -> list[Path]:
    folder = get_sessions_dir(self)
    if not folder.exists():
        return []
    pattern = _history_name_re(session)
    return [path for path in folder.glob(f"{session}.history.*.json") if pattern.match(path.name)]


def _history_lists(self) -> dict[str, Any]:
    return {
        "session_history": getattr(self, "_session_history", []),
        "chat_history": _serializable_chat_history(self),
    }


def _history_fingerprint(lists: dict[str, Any]) -> str | None:
    """Digest of the lists as they are in memory, cheap enough to take at every checkpoint."""
    try:
        encoded = json.dumps(lists, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(encoded).hexdigest()


def _stage_history(self, session: str) -> str | None:
    """Make the session's history durable in its sidecar and return the name for the document; None when empty.

    Call it under ``_history_transaction``, before the document that names the result is written.
    """
    lists = _history_lists(self)
    if not lists["session_history"] and not lists["chat_history"]:
        self._history_staged = None
        return None
    fingerprint = _history_fingerprint(lists)
    staged = getattr(self, "_history_staged", None)
    if (
        fingerprint is not None
        and staged is not None
        and staged[0] == session
        and staged[1] == fingerprint
        and _history_path(self, session, staged[2]).is_file()
    ):
        return staged[2]
    redacted = redact_value(lists)
    encoded = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:_HISTORY_DIGEST_LENGTH]
    name = f"{session}.history.{digest}.json"
    path = _history_path(self, session, name)
    if not path.is_file():
        write_json_object(path, redacted, boundary=session_root(self), backup_existing=False)
    self._history_staged = (session, fingerprint, name) if fingerprint is not None else None
    return name


def _referenced_history(raw: bytes | None) -> str | None:
    """The sidecar a stored document names, or None when it names none or is unreadable."""
    try:
        document = json.loads(raw) if raw else None
    except ValueError:
        return None
    name = document.get("history_file") if isinstance(document, dict) else None
    return name if isinstance(name, str) else None


def _remove_history_file(self, path: Path) -> None:
    """Unlink an immutable sidecar with the lock file its write left beside it; nobody else writes it."""
    boundary = session_root(self)
    for victim in (path, path.with_name(f".{path.name}.lock")):
        try:
            validate_storage_path(victim, boundary).unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise JsonStorageError(f"Cannot remove storage file {victim.name!r}") from error


def _drop_stale_history(self, session: str) -> None:
    """Remove the sidecars neither the document nor its backup names.

    The backup is the previous generation after a non-durable write and the same one after a durable write; a
    sidecar it still names is what a recovery from a damaged document would need.
    """
    state_path = get_state_path(self, session)
    boundary = session_root(self)
    keep = {
        _referenced_history(read_private_bytes(state_path, boundary=boundary)),
        _referenced_history(read_backup_bytes(state_path, boundary=boundary)),
    }
    for path in _history_sidecars(self, session):
        if path.name not in keep:
            _remove_history_file(self, path)


def _delete_history(self, session: str) -> None:
    """The history of a session goes with it."""
    for path in _history_sidecars(self, session):
        _remove_history_file(self, path)
    self._history_staged = None


@contextlib.contextmanager
def _history_transaction(self, session: str) -> Iterator[None]:
    """Serialize the stage-document-cleanup sequence of one session across threads and processes.

    Always taken before the document's own lock, never after it.
    """
    with exclusive_storage_lock(_history_lock_path(self, session), boundary=session_root(self)):
        yield
        _drop_stale_history(self, session)


def _persist_document(
    self,
    session: str,
    checkpoint: dict[str, Any] | None,
    *,
    durable: bool = True,
) -> None:
    """Write the session's document and, when its history changed, the sidecar first.

    A durable document may point into the appended logs (its exchange records, its native conversation),
    so they reach the disk first.
    """
    if not durable:
        with _history_transaction(self, session):
            _write_json_object(
                get_state_path(self, session),
                _session_document(self, checkpoint, _stage_history(self, session)),
                boundary=session_root(self),
                durable=False,
            )
        return
    # The logs are flushed while the document is written; it becomes the document only once they are.
    wait = start_log_flush(self)
    try:
        with _history_transaction(self, session), hold_publish_until(wait):
            _write_json_object(
                get_state_path(self, session),
                _session_document(self, checkpoint, _stage_history(self, session)),
                boundary=session_root(self),
            )
    finally:
        wait()


def _resolve_history(self, data: dict[str, Any], session: str) -> dict[str, Any]:
    """``data`` with the lists of its sidecar in place; a document that holds them itself is returned as it is."""
    name = data.get("history_file")
    if name is None:
        return data
    if not isinstance(name, str) or _history_name_re(session).match(name) is None:
        raise JsonStorageCorruptError(f"History reference of session {session!r} is invalid")
    sidecar = _read_json_object(_history_path(self, session, name), boundary=session_root(self))
    session_history = sidecar.get("session_history")
    chat_history = sidecar.get("chat_history")
    if not isinstance(session_history, list) or not isinstance(chat_history, list):
        raise JsonStorageCorruptError(f"History of session {session!r} is missing or damaged")
    resolved = {key: value for key, value in data.items() if key != "history_file"}
    resolved["session_history"] = session_history
    resolved["chat_history"] = chat_history
    return resolved


def _empty_session_document(session: str) -> dict[str, Any]:
    return {
        "version": _SESSION_VERSION,
        "session": session,
        "updated_at": time.time(),
        "session_history": [],
        "chat_history": [],
        "response_language": None,
        "styles": session_styles({}),
        "checkpoint": None,
        "title": None,
        "title_manual": False,
    }


# Prefix of the names Kvist allocates on its own (app launch, ``/new``). Only
# such a session may be dropped automatically when it is left empty; a session
# the user named is always kept.
_AUTO_SESSION_PREFIX = "chat-"


def generate_session_name(self) -> str:
    """Allocate an unused, timestamped name for an auto-created session."""
    base = _AUTO_SESSION_PREFIX + time.strftime("%Y%m%d-%H%M%S", time.localtime())
    taken = set(list_sessions(self))
    if base not in taken:
        return base
    for suffix in range(2, 1000):
        candidate = f"{base}-{suffix}"
        if candidate not in taken:
            return candidate
    raise ValueError("Could not allocate a new session name")


def session_is_empty(self, session: str) -> bool:
    """True when a session holds no history, no chat, no checkpoint and no copy of the project.

    A damaged session counts as non-empty: it may still hold the user's work,
    and destroying what cannot be read is never the safe answer.
    """
    try:
        document = read_session_document(self, session)
        recorded = journal_size(get_journal_path(self, session)) > 0
    except JsonStorageError:
        return False
    if recorded:
        return False
    if not document:
        return True
    return not (
        document.get("session_history")
        or document.get("chat_history")
        or document.get("checkpoint")
        or document.get(WORKTREE_KEY)
    )


def discard_session_if_empty(self, session: str) -> bool:
    """Drop an auto-created session that was left without any content."""
    if not session.startswith(_AUTO_SESSION_PREFIX):
        return False
    if session == getattr(self, "current_session", "default"):
        return False
    if not session_is_empty(self, session):
        return False
    return delete_session(self, session)


def find_resumable_session(
    self, documents: dict[str, dict[str, Any]] | None = None
) -> str | None:
    """Name the session holding the most recent resumable checkpoint.

    A launch opens its own session, so an interrupted run's checkpoint is
    usually not in the active one any more. Scanning is what keeps ``/resume``
    reachable without pinning a launch to the previous conversation. Damaged
    sessions are skipped rather than reported as resumable, and so are sessions
    end_session closed: nobody continues those. ``documents`` lets a caller that
    just read every document (the listing) pass them on instead of reading twice.
    """
    if documents is None:
        documents = {}
        for session in list_sessions(self):
            try:
                documents[session] = read_session_document(self, session)
            except JsonStorageCorruptError:
                continue
    newest: tuple[float, str] | None = None
    for session, document in documents.items():
        if not document or _session_checkpoint(document) is None or document.get("closed") is True:
            continue
        if isinstance(document.get("service"), dict):
            # A helper's service session is continued by its main agent, never by /resume.
            continue
        updated_at = document.get("updated_at")
        stamp = float(updated_at) if isinstance(updated_at, (int, float)) else 0.0
        if newest is None or stamp > newest[0]:
            newest = (stamp, session)
    return newest[1] if newest else None


def rotate_to_new_session(self) -> str:
    """Create, activate, and return a fresh auto-named session.

    Storage only: the caller owns whatever in-memory state belongs to the
    outgoing session. The outgoing session is dropped when Kvist created it
    automatically and it was never used, so repeated launches cannot litter
    the session list with empty entries.
    """
    previous = getattr(self, "current_session", "default")
    session = generate_session_name(self)
    if not create_session(self, session):
        raise ValueError(f"Session {session!r} already exists")
    save_active_session(self, session)
    self.current_session = session
    discard_session_if_empty(self, previous)
    return session


def create_session(self, session: str, fields: dict[str, Any] | None = None) -> bool:
    """Create an empty session; ``fields`` start it with content (an import)."""
    if not is_valid_session_name(session):
        raise ValueError(f"Invalid session name: {session!r}")
    created = create_json_object(
        get_state_path(self, session),
        {**_empty_session_document(session), **(fields or {})},
        boundary=session_root(self),
    )
    if created:
        # A journal left behind by a session of the same name must not be
        # replayed into this one, nor a conversation continued.
        delete_journal(get_journal_path(self, session), session_root(self))
        _delete_conversations(self, session)
        _delete_compaction_archives(self, session)
        _delete_history(self, session)
    return created


def save_active_session(self, name: str | None = None) -> None:
    session = name or getattr(self, "current_session", "default")
    if not is_valid_session_name(session):
        raise ValueError(f"Invalid session name: {session!r}")
    if getattr(self, "service_session", None):
        # A helper's service session is read and stopped from the main
        # conversation; it never becomes the person's active session.
        return
    path = get_active_session_path(self)
    # Saved several times a turn, and the name almost never changes between them.
    if _marked_session(path, session_root(self)) == session:
        return
    _write_json_object(
        path,
        {"session": session, "updated_at": time.time()},
        boundary=session_root(self),
    )


def _marked_session(path, root) -> object:
    try:
        return _read_json_object(path, boundary=root).get("session")
    except JsonStorageCorruptError:
        # A damaged marker names nothing; the write that follows replaces it.
        return None


def load_active_session(self) -> str:
    try:
        marker = _read_json_object(
            get_active_session_path(self),
            boundary=session_root(self),
        )
    except JsonStorageCorruptError:
        warnings = getattr(self, "_storage_warnings", None)
        if not isinstance(warnings, list):
            warnings = []
            self._storage_warnings = warnings
        warnings.append(
            "The active-session marker was damaged; Kvist selected the "
            "most recent usable session."
        )
        marker = {}
    saved_name = marker.get("session")
    if is_valid_session_name(saved_name):
        if saved_name == "default" or get_state_path(self, saved_name).is_file():
            return saved_name

    sessions_dir = get_sessions_dir(self)
    if not sessions_dir.exists():
        return "default"
    candidates = [
        (path, info)
        for path, info in list_json_object_entries(
            sessions_dir,
            boundary=session_root(self),
        )
        if is_valid_session_name(path.stem)
    ]
    if not candidates:
        return "default"
    ordered = sorted(
        candidates,
        key=lambda candidate: candidate[1].st_mtime_ns,
        reverse=True,
    )
    for candidate, _info in ordered:
        try:
            data = _read_json_object(
                candidate,
                boundary=session_root(self),
            )
            if data:
                _validated_session_document(data, candidate.stem)
        except JsonStorageCorruptError:
            continue
        if isinstance(data.get("service"), dict):
            # A helper's service session is never the person's conversation.
            continue
        return candidate.stem
    return "default"


def list_sessions(self) -> list[str]:
    sessions_dir = get_sessions_dir(self)
    if not sessions_dir.exists():
        return []
    sessions: list[str] = []
    for path, info in list_json_object_entries(
        sessions_dir,
        boundary=session_root(self),
    ):
        if (
            info.st_size > 0
            and is_valid_session_name(path.stem)
        ):
            sessions.append(path.stem)
    return sorted(sessions)


def _refuse_with_worktree(self, name: str) -> None:
    """Nothing but the session names its copy: without it the changes there would be lost from sight."""
    if _read_json_object(get_state_path(self, name), boundary=session_root(self)).get(WORKTREE_KEY):
        raise ValueError(f"Session {name!r} has a worktree; take its changes or drop it first (/worktree).")


def delete_session(self, name: str) -> bool:
    if name == getattr(self, "current_session", "default"):
        raise ValueError(f"Cannot delete the active session {name!r}")
    path = get_state_path(self, name)
    _refuse_with_worktree(self, name)
    # First: an archive that cannot be removed is an error with the session still listed, so the
    # person can try again; once the document is gone nothing names the session any more.
    _delete_compaction_archives(self, name)
    with _history_transaction(self, name):
        # The sidecars go once the document that named them is gone, never before.
        removed = delete_json_object(path, boundary=session_root(self))
    delete_journal(get_journal_path(self, name), session_root(self))
    _delete_conversations(self, name)
    _delete_session_attachments(self, name)
    if removed:
        # Re-assert the marker so a stale marker pointing at the deleted
        # session can never resurrect it on the next start.
        save_active_session(self)
    return removed


def begin_run(self, user_goal: str, run_id: str) -> None:
    """Durably activate a NEW run before its first step.

    Writes a ``phase="starting"`` checkpoint that atomically replaces any prior
    resumable checkpoint in a single durable write — so a crash before the
    first step leaves NEW (restartable, no external side effect yet)
    recoverable and OLD unreachable, never a window where neither exists.
    """
    session = getattr(self, "current_session", "default")
    checkpoint = {
        "goal": user_goal,
        "run_id": run_id,
        "phase": "starting",
        "step": 0,
        "attached": self._state.attached,
        "pending_action": None,
        "current_agent_role": self._state.current_agent_role,
        "selected_action_role": self._state.selected_action_role,
        "selected_action_model": self._state.selected_action_model,
        "selected_action_provider": self.config.provider,
    }
    # Nothing has happened yet, so the request must not wait for the disk.
    _persist_document(self, session, checkpoint, durable=False)
    save_active_session(self, session)


def reset_session(self) -> None:
    """Durably reset the active session to an empty document (the /new
    contract): history, chat, and checkpoint are gone; the name is kept.

    A session end_session closed is refused: emptying it would reopen it.
    """
    session = getattr(self, "current_session", "default")
    if read_session_document(self, session).get("closed") is True:
        raise ValueError(f"Session {session!r} is closed and cannot be reset; start a new one.")
    _refuse_with_worktree(self, session)
    # The journal goes first: a crash in between must leave the conversation
    # without its display log, never a reset session that still shows its old feed.
    delete_journal(get_journal_path(self, session), session_root(self))
    _delete_conversations(self, session)
    _delete_compaction_archives(self, session)
    _delete_session_attachments(self, session)
    with _history_transaction(self, session):
        _write_json_object(
            get_state_path(self, session),
            _empty_session_document(session),
            boundary=session_root(self),
        )
    self._history_staged = None
    save_active_session(self, session)


def mark_checkpoint_paused(self) -> None:
    """Record on the stored checkpoint that the person paused (not stopped) the task.

    The loop reaches its safe point after its last checkpoint write; the flag is
    what makes the next message read as the correction after a pause.
    """
    session = getattr(self, "current_session", "default")

    def update(document: dict[str, Any]) -> dict[str, Any]:
        checkpoint = document.get("checkpoint")
        if isinstance(checkpoint, dict):
            checkpoint["paused_by_user"] = True
        return document

    update_json_object(get_state_path(self, session), update, boundary=session_root(self))


def _delete_session_attachments(self, session: str) -> None:
    """An attachment lives as long as its session; its index entry stays as "deleted"."""
    from kernel.context.attachments import AttachmentError, AttachmentStore

    try:
        AttachmentStore(session_root(self)).delete_session(session)
    except AttachmentError:
        # A damaged index cannot say which files belong to the session; they
        # are left for the age-based cleanup rather than guessed at.
        return


def peek_checkpoint(
    self,
    session: str | None = None,
) -> dict[str, Any] | None:
    """Report the resumable checkpoint of a session without loading it into
    the run state. Returns ``{"goal", "step", "progress"}`` or ``None``."""
    resolved = session or getattr(self, "current_session", "default")
    data = _read_json_object(
        get_state_path(self, resolved),
        boundary=session_root(self),
    )
    if not data:
        return None
    checkpoint = _session_checkpoint(_validated_session_document(data, resolved))
    if checkpoint is None:
        return None
    return {
        "goal": str(checkpoint.get("goal", "")),
        "step": checkpoint.get("step", 1),
        "progress": checkpoint.get("progress", 0),
    }


def _has_session_content(self) -> bool:
    """True when the in-memory session holds something worth persisting."""
    return bool(getattr(self, "_session_history", None)) or bool(
        _serializable_chat_history(self)
    )


def save_session(self) -> None:
    session = getattr(self, "current_session", "default")
    state_path = get_state_path(self, session)
    # An untouched session is never materialised: starting Kvist and leaving
    # without saying anything must not add an entry to the session list.
    if not _has_session_content(self) and not state_path.exists():
        return
    with _history_transaction(self, session):
        history_file = _stage_history(self, session)
        update_json_object(
            state_path,
            lambda existing: _session_document(self, _session_checkpoint(existing), history_file),
            boundary=session_root(self),
        )
    save_active_session(self, session)


class _ObsoleteTitle(Exception):
    """Abort the locked update without rewriting or recreating a session."""


def store_session_title(self, session: str, title: str, review: TitleReview | None = None) -> bool:
    """Publish only if the session still belongs to this generation window."""
    def update(existing: dict[str, Any]) -> dict[str, Any]:
        if not existing or existing.get("title_manual") or existing.get("title") == title:
            raise _ObsoleteTitle
        if not review and existing.get("title"):
            raise _ObsoleteTitle
        history = _resolve_history(self, existing, session).get("session_history", [])
        turns = conversation_turns(history, set(existing.get("messages", {}).get("user_ids", [])))
        count = len(review.turns) if review else 0
        if len(turns) >= count + REVIEW_TURNS or (review and turns[:count] != review.turns):
            raise _ObsoleteTitle
        existing["title"] = title
        totals = getattr(self, "_usage_totals", None)
        if totals is not None and totals.calls and session == self.current_session:
            existing["usage_totals"] = totals.to_dict()
        return existing

    try:
        update_json_object(get_state_path(self, session), update, boundary=session_root(self))
    except (_ObsoleteTitle, JsonStorageError):
        return False
    if session == self.current_session:
        if self._title_manual:
            return False
        self._session_title = title
    return True


def rename_session(self, title: str) -> None:
    """Set the active session's title by hand; automatic generation never
    overwrites a manually-set title again.

    Naming a session is deliberate content in its own right, so this writes
    even for an otherwise-untouched session — unlike ``save_session``, which
    skips materializing one that holds nothing yet.
    """
    self._session_title = title
    self._title_manual = True
    session = getattr(self, "current_session", "default")
    with _history_transaction(self, session):
        history_file = _stage_history(self, session)
        update_json_object(
            get_state_path(self, session),
            lambda existing: _session_document(self, _session_checkpoint(existing), history_file),
            boundary=session_root(self),
            empty_as_missing=True,
        )
    save_active_session(self, session)


def session_style(self, style_type: str) -> str:
    """The style this session runs under, whatever the global preference says."""
    styles = getattr(self, "_session_styles", None)
    if isinstance(styles, dict) and isinstance(styles.get(style_type), str):
        return styles[style_type]
    return session_styles({})[style_type]


def adopt_session_style(self, agent_style: str) -> bool:
    """Apply an agent style choice, and the chat style that goes with it, to the active session.

    One session, one style. A session that has produced nothing yet can adopt
    the new choice: no plan, no step and no answer came out of the old one. A
    session that already holds work keeps the styles its history was made with,
    and the choice starts with the next session. Returns True when the active
    session adopted it.
    """
    from kernel.config.user_config import chat_style_for

    styles = getattr(self, "_session_styles", None)
    if not isinstance(styles, dict):
        styles = session_styles({})
        self._session_styles = styles
    if _has_session_content(self):
        return False
    styles["agents"] = agent_style
    styles["chat"] = chat_style_for(agent_style)
    save_session(self)
    return True


def read_session_document(
    self,
    session: str | None = None,
) -> dict[str, Any]:
    resolved_session = session or getattr(self, "current_session", "default")
    state_path = get_state_path(self, resolved_session)
    data = _read_json_object(
        state_path,
        boundary=session_root(self),
    )
    if not data:
        return {}
    validated = _validated_session_document(data, resolved_session)
    # A sidecar was redacted when it was written and is not touched here: it is immutable.
    sanitized = redact_value(validated)
    assert isinstance(sanitized, dict)
    if sanitized != validated:
        _write_json_object(
            state_path,
            sanitized,
            boundary=session_root(self),
        )
    return _resolve_history(self, sanitized, resolved_session)


def restore_session_document(self, data: dict[str, Any]) -> bool:
    self._session_history = []
    # Loaded per conversation: another session's model never asked for them.
    self._last_response_language = None
    if hasattr(self, "_chat_history"):
        del self._chat_history
    # Stamped before the empty-document exit: a session that starts here owns a
    # style from its first step, not from its first save.
    self._session_styles = session_styles(data)
    title = data.get("title") if isinstance(data, dict) else None
    self._session_title = title if isinstance(title, str) and title.strip() else None
    self._title_manual = bool(data.get("title_manual")) if isinstance(data, dict) else False
    end_session.restore(self, data if isinstance(data, dict) else {})
    worktree = data.get(WORKTREE_KEY) if isinstance(data, dict) else None
    self.worktree = worktree if isinstance(worktree, str) and worktree else None
    # Before the empty-document exit too: a new session counts from zero.
    self._usage_totals = (
        UsageTotals.from_document(data.get("usage_totals")) if isinstance(data, dict) else None
    ) or UsageTotals()
    if not data:
        return False

    saved_history = data.get("session_history")
    self._session_history = saved_history if isinstance(saved_history, list) else []

    saved_language = data.get("response_language")
    if saved_language in ("ru", "en"):
        self._last_response_language = saved_language

    saved_chat = data.get("chat_history")
    if isinstance(saved_chat, list) and saved_chat:
        self._chat_history = [
            message
            for message in saved_chat
            if isinstance(message, dict)
            and message.get("role") in ("system", "user", "assistant")
            and isinstance(message.get("content"), str)
        ]
    return True


def load_session(self) -> bool:
    return restore_session_document(self, read_session_document(self))


def sanitize_for_log(self, value: Any, max_str_len: int = 300) -> Any:
    return redact_value(value, max_str_len=max_str_len)


def persist_logs(self, user_goal: str) -> None:
    if not self.config.persist_logs:
        return

    logs_dir = get_logs_dir(self)
    payload = {
        "goal": user_goal,
        "current_agent_role": self._state.current_agent_role,
        "response_language": self._state.response_language,
        "create_goal": self._state.create_goal,
        "selected_action_role": self._state.selected_action_role,
        "selected_action_model": self._state.selected_action_model,
        "plan_phase": self._state.plan_phase,
        "approved_plan": self._state.approved_plan,
        "task_updates": self._state.task_updates,
        "status": self._state.run_status,
        "progress": self._state.progress,
        "summary": self._state.summary,
        "files_read": self._state.files_read,
        "files_changed": self._state.files_changed,
        "required_artifacts": self._state.required_artifacts,
        "missing_artifacts": self._state.missing_artifacts,
        "verification_evidence": self._state.verification_evidence,
        "completion_blockers": self._state.completion_blockers,
        "errors": self._state.error_history,
        "user_messages": self._state.user_messages,
        "auto_mode_decisions": self._state.auto_decisions,
        "web_research": {
            "dependency_versions": self._state.dependency_versions,
            "searches": self._state.web_search_history,
            "sources": self._state.web_sources,
            "facts": self._state.web_facts,
            "applied_facts": self._state.applied_facts,
        },
        "steps": self._state.step_logs,
    }
    sanitized_payload = self._sanitize_for_log(payload)
    assert isinstance(sanitized_payload, dict)
    with exclusive_storage_lock(
        logs_dir / "run-allocation",
        boundary=self.executor.workspace,
    ):
        indices = []
        for candidate in logs_dir.glob("run_*.json"):
            suffix = candidate.stem.removeprefix("run_")
            if suffix.isdigit():
                indices.append(int(suffix))
        next_index = max(indices, default=0) + 1
        log_path = logs_dir / f"run_{next_index:03d}.json"
        _write_json_object(
            log_path,
            sanitized_payload,
            boundary=self.executor.workspace,
        )


def save_checkpoint(
    self,
    user_goal: str,
    step: int,
    pending_action: dict[str, Any] | None = None,
) -> None:
    session = getattr(self, "current_session", "default")
    checkpoint = {
        "goal": user_goal,
        # Identifies the run this checkpoint belongs to. A new run supersedes the
        # previous one before execution, so a stale checkpoint can never be
        # reconciled against a different run's pending action.
        "run_id": getattr(self, "_run_id", None),
        # Lifecycle phase: an executing checkpoint carries real step state; a
        # "starting" checkpoint (written by begin_run) represents an accepted
        # run that has not taken a step, so resume starts it from step 1 rather
        # than reviving an older run.
        "phase": "executing",
        "plan_phase": self._state.plan_phase,
        "approved_plan": self._state.approved_plan,
        "tasks": self._state.tasks,
        "attached": self._state.attached,
        "task_updates": self._state.task_updates,
        "paused_by_user": self._state.paused_by_user,
        "attached_skills": (
            self.skills.checkpoint_state() if getattr(self, "skills", None) is not None else []
        ),
        # A mutating action that is about to run is recorded here BEFORE it
        # executes, so a crash in the mutation window is reconciled on resume
        # instead of blindly replayed. Cleared (None) on the post-action save.
        "pending_action": pending_action,
        "current_agent_role": self._state.current_agent_role,
        "response_language": self._state.response_language,
        "create_goal": self._state.create_goal,
        "selected_action_role": self._state.selected_action_role,
        "selected_action_model": self._state.selected_action_model,
        "selected_action_provider": self.config.provider,
        "step": step,
        "progress": self._state.progress,
        "summary": self._state.summary,
        "files_read": self._state.files_read,
        "file_versions": self._state.file_versions,
        "files_changed": self._state.files_changed,
        "required_artifacts": self._state.required_artifacts,
        "missing_artifacts": self._state.missing_artifacts,
        "verification_evidence": self._state.verification_evidence,
        "pending_verification_paths": self._state.pending_verification_paths,
        "destructive_diff": self._state.destructive_diff,
        "completion_blockers": self._state.completion_blockers,
        "required_next_actions": self._state.required_next_actions,
        "recent_feedback": self._state.recent_feedback,
        "recent_events": self._state.recent_events,
        "recent_result_details": self._state.recent_result_details,
        "recent_result_signatures": self._state.recent_result_signatures,
        "error_history": self._state.error_history,
        "error_patterns": self._state.error_patterns,
        "seen_actions": self._state.seen_actions,
        "run_status": self._state.run_status,
        "hard_denial_rules": self._state.hard_denial_rules,
        "recovery_signatures": list(self._state.recovery_signatures),
        "recovery_pending": self._state.recovery_pending,
        "user_messages": self._state.user_messages,
        "exchange_records": self._state.exchange_records,
        "dependency_versions": self._state.dependency_versions,
        "web_facts": self._state.web_facts,
        "web_sources": self._state.web_sources,
        "consecutive_errors": self._state.consecutive_errors,
        "stagnation_count": self._state.stagnation_count,
        "parse_errors": self._state.parse_errors,
        "read_only_streak": self._state.read_only_streak,
        "pending_instruction": self._state.pending_instruction,
        "last_action_signature": self._state.last_action_signature,
        "corrective_read_budget": self._state.corrective_read_budget,
        "stalled_reasons": self._state.stalled_reasons,
        "last_progress": self._state.last_progress,
        "last_web_query": self._state.last_web_query,
        "last_web_thought": self._state.last_web_thought,
        # JSON forces dict keys to strings; load_checkpoint casts step keys
        # back to int so sorted()/max() over rolling_summaries stay numeric.
        "rolling_summaries": {
            str(step_num): text
            for step_num, text in self._state.rolling_summaries.items()
        },
    }
    _persist_document(self, session, checkpoint)
    save_active_session(self, session)


def load_checkpoint(self) -> tuple[str, int] | None:
    session = getattr(self, "current_session", "default")
    session_data = _read_json_object(
        get_state_path(self, session),
        boundary=session_root(self),
    )
    if not session_data:
        return None
    session_data = _resolve_history(self, _validated_session_document(session_data, session), session)

    # Histories are session data, not checkpoint data, and must survive
    # completed tasks as well as interrupted ones.
    saved_history = session_data.get("session_history")
    if isinstance(saved_history, list):
        self._session_history = saved_history
    saved_chat = session_data.get("chat_history")
    if isinstance(saved_chat, list) and saved_chat:
        self._chat_history = saved_chat

    data = _session_checkpoint(session_data)
    if data is None:
        self._pending_action = None
        return None

    pending = data.get("pending_action")
    self._pending_action = pending if isinstance(pending, dict) else None
    self._run_id = data.get("run_id")
    self._resumed_phase = data.get("phase", "executing")

    self._state.plan_phase = str(data.get("plan_phase") or "")
    self._state.approved_plan = str(data.get("approved_plan") or "")
    self._state.tasks = list(data.get("tasks") or [])
    self._state.attached = str(data.get("attached") or "")
    self._state.task_updates = list(data.get("task_updates") or [])
    self._state.paused_by_user = bool(data.get("paused_by_user"))
    attached = data.get("attached_skills")
    self._state.attached_skills = list(attached) if isinstance(attached, list) else []
    self._state.progress = data.get("progress", 0)
    self._state.current_agent_role = str(data.get("current_agent_role") or "coder")
    saved_response_language = data.get("response_language")
    self._state.response_language = (
        saved_response_language if saved_response_language in ("ru", "en") else ""
    )
    self._state.create_goal = bool(data.get("create_goal", False))
    self._state.selected_action_role = str(data.get("selected_action_role") or "")
    # A model id is only valid for the provider that served it; after a provider
    # switch the run re-selects instead of sending the old id to the new gateway.
    same_provider = data.get("selected_action_provider") == self.config.provider
    self._state.selected_action_model = str(data.get("selected_action_model") or "") if same_provider else ""
    self._state.summary = data.get("summary", "")
    self._state.files_read = data.get("files_read", [])
    self._state.files_changed = data.get("files_changed", [])
    versions = data.get("file_versions")
    self._state.file_versions = versions if isinstance(versions, dict) else {}
    self._state.required_artifacts = []
    self._state.missing_artifacts = []
    self._state.verification_evidence = data.get("verification_evidence", [])
    self._state.pending_verification_paths = data.get("pending_verification_paths", [])
    self._state.destructive_diff = ""
    self._state.completion_blockers = []
    self._state.required_next_actions = []
    self._state.recent_feedback = data.get("recent_feedback", [])
    self._state.recent_events = data.get("recent_events", [])
    self._state.recent_result_details = data.get("recent_result_details", [])
    self._state.recent_result_signatures = data.get("recent_result_signatures", [])
    self._state.error_history = data.get("error_history", [])
    self._state.error_patterns = data.get("error_patterns", {})
    self._state.seen_actions = data.get("seen_actions", {})
    self._state.run_status = str(data.get("run_status") or "in_progress")
    self._state.hard_denial_rules = data.get("hard_denial_rules", [])
    self._state.recovery_signatures = set(data.get("recovery_signatures", []))
    self._state.recovery_pending = bool(data.get("recovery_pending", False))
    self._state.user_messages = data.get("user_messages", [])
    self._state.exchange_records = data.get("exchange_records", [])
    self._state.dependency_versions = data.get("dependency_versions", {})
    self._state.web_facts = data.get("web_facts", [])
    self._state.web_sources = data.get("web_sources", [])
    self._state.consecutive_errors = data.get("consecutive_errors", 0)
    self._state.stagnation_count = data.get("stagnation_count", 0)
    self._state.parse_errors = data.get("parse_errors", 0)
    self._state.read_only_streak = data.get("read_only_streak", 0)
    # Old checkpoints may contain orders to write/verify that were removed.
    self._state.pending_instruction = "" if data.get("required_next_actions") else data.get("pending_instruction", "")
    if self._state.pending_instruction:
        # Whose words it holds is not saved with it; compaction must not take it for the runtime's.
        self._state.outside_instructions.append(self._state.pending_instruction)
    self._state.last_action_signature = data.get("last_action_signature", "")
    self._state.corrective_read_budget = 0
    self._state.stalled_reasons = data.get("stalled_reasons", [])
    self._state.last_progress = data.get("last_progress", 0)
    self._state.last_web_query = data.get("last_web_query", "")
    self._state.last_web_thought = data.get("last_web_thought", "")
    saved_summaries = data.get("rolling_summaries", {})
    if isinstance(saved_summaries, dict):
        self._state.rolling_summaries = {
            int(step_num): text
            for step_num, text in saved_summaries.items()
            if str(step_num).lstrip("-").isdigit()
        }

    # The legacy flat format stored histories inside the checkpoint.
    if "checkpoint" not in session_data:
        legacy_history = data.get("session_history")
        if isinstance(legacy_history, list):
            self._session_history = legacy_history
        legacy_chat = data.get("chat_history")
        if isinstance(legacy_chat, list) and legacy_chat:
            self._chat_history = legacy_chat

    return data["goal"], data.get("step", 1)


def clear_checkpoint(self) -> None:
    session = getattr(self, "current_session", "default")
    _persist_document(self, session, None)
    save_active_session(self, session)
