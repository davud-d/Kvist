# -*- coding: utf-8 -*-
"""One memory database: records, their sources, the links between them and their history.

A workspace keeps its records in ``<workspace>/.kvist/memory/memory.db``; the
person's preferences that hold in every project live in
``<config dir>/memory.db``. Two files instead of a ``workspace_id`` column:
a query cannot reach another project's records by a wrong filter, because
they are in no file it opens.

Every rule about who may change what is here, in the runtime, never in a
prompt. ``trust`` says how a record came to be: ``person`` (the person wrote
or confirmed it; only an actor ``person`` can set it), ``observed`` (an agent
or a skill saw it happen) or ``inferred`` (a conclusion to check before
relying on it). Preferences are always the person's. A record the person
confirmed is changed, forgotten or replaced only by the person; anyone may
mark it stale or contradict it, which is how a later task says "this no
longer holds" without overruling the person.

Forgetting deletes the row, its sources, links and history, rebuilds the
full-text index and truncates the write-ahead log, with ``secure_delete`` on,
so the text does not survive in free pages; only the content hash stays, so
an agent cannot store the same thing again.

A workspace's database also carries a mark that only this computer's trust store knows
(``workspace_trust``): ``git pull`` silently overwrites ignored files, and a database that came
that way would speak in the person's name. It changes in place, so a hash of it says nothing.
The mark says whose file it is, the seals say whose content: a log laid beside the file (``memory.db-wal``,
``memory.db-journal``) can rewrite any page and leave the mark's alone, so every record is hashed under
the mark, the records are counted, the schema is compared with Kvist's own, and such a log is judged
before SQLite may write it into the file.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from hashlib import blake2b
from pathlib import Path
from typing import Any, NoReturn

from kernel.sandbox import workspace_trust
from kernel.session.durable_json import JsonStorageError, exclusive_storage_lock, validate_storage_path
from kernel.memory import privacy
from kernel.memory.errors import (
    MemoryBusyError,
    MemoryConflictError,
    MemoryForeignError,
    MemoryNotFound,
    MemoryPermissionError,
    MemoryQuotaExceeded,
    MemoryStorageError,
    MemoryValidationError,
)
from kernel.memory.schema import (
    DIRECTED_RELATIONS,
    KINDS,
    RELATIONS,
    SCHEMA_VERSION,
    STATUSES,
    TRUST_LEVELS,
    has_own_schema,
    migrate,
    refuse_newer,
)
from kernel.memory.text import content_hash, query_terms

MAX_CONTENT = 2000
MAX_TOPIC = 80
MAX_REASON = 500
MAX_FILES = 20
MAX_RECORDS = 2000
PERSON = "person"
WORKSPACE_PREFIX = "mem_"
USER_PREFIX = "memu_"
# Not a stored relation: the extractor's "this candidate says what that record says".
DUPLICATE = "duplicates"
_TRUST_RANK = {"inferred": 0, "observed": 1, "person": 2}
_UPDATABLE_STATUSES = ("active", "stale")
MEMORY_RELATIVE_PATH = ".kvist/memory/memory.db"
# Recorded for a folder that had no database: one that turns up later is not the first start's.
_NO_DATABASE = "none"
# What SQLite keeps beside a database. They move with it: one left behind would be laid over the next file.
_SIDE_FILES = ("-wal", "-shm", "-journal")
_SHOWN_PREFERENCES = 5
_DISK_TROUBLE = frozenset({sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_FULL, sqlite3.SQLITE_NOMEM,
                           sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PROTOCOL})
# (database path, mark) this process already found in the trust store: a prompt costs no extra read.
_VOUCHED: set[tuple[str, str | None]] = set()
# What the person has yet to hear about a database set aside, by its path: a reader in the background
# may be the one that found it.
_UNSHOWN: dict[str, str] = {}


@dataclass(slots=True)
class Record:
    id: str
    scope: str
    kind: str
    content: str
    topic: str
    files: list[str]
    status: str
    status_reason: str
    trust: str
    author: str
    version: int
    superseded_by: str | None
    created_at: float
    updated_at: float
    verified_at: float | None
    # The session a recap sums up; empty for every other kind.
    session: str = ""

    def public(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Source:
    origin: str
    session: str = ""
    event_seq: int | None = None
    run_id: str = ""
    added_at: float = field(default_factory=time.time)
    # Set only by runtime code that read this exact event from the journal a moment
    # ago (the extractor), so the store need not read the journal again per source.
    seen_in_journal: bool = False


@dataclass(slots=True)
class NewRecord:
    """A record that passed every check that needs no database."""

    content: str
    kind: str
    trust: str
    topic: str
    files: list[str]
    sources: list[Source]
    # A proposed relation to a known record ("mem_…") or to another candidate of the
    # same batch ("c0"): (relation or "duplicates", target, reason). The store decides.
    link: tuple[str, str, str] | None = None


@dataclass(slots=True)
class SetAside:
    """A database that was set aside, with what the person is shown before trusting it."""

    path: Path
    records: int
    preferences: list[str]


class MemoryStore:
    def __init__(self, path: Path, *, scope: str, boundary: Path, workspace: Path | None = None) -> None:
        self.path = Path(path)
        self.scope = scope
        self.boundary = Path(boundary)
        self.workspace = workspace
        self.prefix = USER_PREFIX if scope == "user" else WORKSPACE_PREFIX

    @classmethod
    def for_workspace(cls, workspace: Path) -> "MemoryStore":
        workspace = Path(workspace)
        return cls(workspace / MEMORY_RELATIVE_PATH, scope="workspace", boundary=workspace, workspace=workspace)

    @classmethod
    def for_user(cls) -> "MemoryStore":
        from kernel.config.user_config import get_user_config_path

        folder = get_user_config_path().parent
        return cls(folder / "memory.db", scope="user", boundary=folder.parent)

    # --- writing --------------------------------------------------------

    def remember(self, content: str, *, kind: str, trust: str, actor: str, topic: str = "",
                 files: list[str] | None = None, sources: list[Source] | None = None) -> tuple[str, Record]:
        """Store a record, or merge it into an equal one; returns ("accepted" | "merged", record)."""
        record = self.checked_new_record(content, kind=kind, trust=trust, actor=actor, topic=topic, files=files,
                                         sources=sources)
        with self._write() as db:
            return self._remember_in(db, record, actor)

    def checked_new_record(self, content: str, *, kind: str, trust: str, actor: str, topic: str = "",
                           files: list[str] | None = None, sources: list[Source] | None = None) -> "NewRecord":
        """Every check that needs no database: fields, privacy, who may state it."""
        self._check_new_record(kind, trust, actor)
        return NewRecord(content=self._checked_content(content), kind=kind, trust=trust,
                         topic=self._checked_topic(topic), files=self._checked_files(files or []),
                         sources=list(sources or []))

    def checked_recap(self, content: str, sources: list[Source]) -> "NewRecord":
        """A session recap passes the same content and privacy checks as any record."""
        return NewRecord(content=self._checked_content(content), kind="session_recap", trust="inferred", topic="",
                         files=[], sources=list(sources))

    def processed_up_to(self, session: str) -> int:
        """The last journal event of ``session`` the extractor took in; 0 when none."""
        if not self._has_data():
            return 0
        with self._read() as db:
            row = db.execute("SELECT last_seq FROM processing WHERE session = ?", (session,)).fetchone()
        return int(row[0]) if row else 0

    def apply_extraction(self, *, session: str, first_seq: int, last_seq: int, key: str, records: list["NewRecord"],
                         actor: str, recap: "NewRecord | None" = None) -> dict[str, Any]:
        """Store one batch of extracted records with the session's new checkpoint, all in one transaction.

        A record the store refuses (forgotten, over quota) is listed as rejected and the
        rest go in; a database failure stores nothing and leaves the checkpoint where it was.
        A batch whose ``key`` is already recorded is not stored again. ``recap`` replaces
        the session's recap, unless the person had it forgotten.
        """
        now = time.time()
        outcome: dict[str, Any] = {"accepted": [], "merged": [], "rejected": [], "links": [], "already": False,
                                   "recap": None}
        with self._write() as db:
            if db.execute("SELECT 1 FROM processed_batches WHERE idempotency_key = ?", (key,)).fetchone():
                return {**outcome, "already": True}
            self._consolidate(db, records, actor, outcome)
            if recap is not None and not _is_forgotten(db, recap_marker(session)):
                outcome["recap"] = self._upsert_recap(db, session, recap, actor)
            db.execute("INSERT INTO processed_batches (idempotency_key, session, first_seq, last_seq, accepted, merged, "
                       "rejected, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (key, session, first_seq, last_seq, len(outcome["accepted"]), len(outcome["merged"]),
                        len(outcome["rejected"]), now))
            db.execute("INSERT INTO processing (session, last_seq, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(session) DO UPDATE SET last_seq = MAX(last_seq, excluded.last_seq), "
                       "updated_at = excluded.updated_at", (session, last_seq, now))
        return outcome

    def _consolidate(self, db: sqlite3.Connection, records: list["NewRecord"], actor: str,
                     outcome: dict[str, Any]) -> None:
        """NEW, MERGE, LINK, CONFLICT, SUPERSEDE or REJECT for each extracted record, inside the batch's transaction.

        A model's "this says the same as mem_x" only adds sources to mem_x: it never
        rewrites it, so a wrong guess costs a citation, not a fact. Links are applied
        after every record exists, so one candidate may point at another ("c0").
        """
        stored_ids: dict[str, str] = {}
        links: list[tuple[str, tuple[str, str, str]]] = []
        for index, record in enumerate(records):
            twin = self._duplicate_target(db, record)
            if twin is not None:
                self._add_sources(db, twin, record.sources)
                db.execute("UPDATE records SET version = version + 1, updated_at = ? WHERE id = ?", (time.time(), twin))
                _history(db, twin, actor, "merged", "an extracted finding said the same")
                outcome["merged"].append(twin)
                stored_ids[f"c{index}"] = twin
                continue
            try:
                result, stored = self._remember_in(db, record, actor)
            except (MemoryValidationError, MemoryQuotaExceeded) as error:
                outcome["rejected"].append({"content": record.content, "reason": str(error)})
                continue
            outcome[result].append(stored.id)
            stored_ids[f"c{index}"] = stored.id
            if record.link is not None:
                links.append((stored.id, record.link))
        for source_id, (relation, target, reason) in links:
            outcome["links"].append(self._extracted_link(db, source_id, stored_ids.get(target, target), relation,
                                                         actor, reason))

    def _duplicate_target(self, db: sqlite3.Connection, record: "NewRecord") -> str | None:
        if record.link is None or record.link[0] != DUPLICATE or not record.link[1].startswith(self.prefix):
            return None
        row = db.execute("SELECT id FROM records WHERE id = ? AND status != 'superseded' AND kind != 'session_recap'",
                         (record.link[1],)).fetchone()
        return row["id"] if row else None

    def _extracted_link(self, db: sqlite3.Connection, source_id: str, target_id: str, relation: str, actor: str,
                        reason: str) -> dict[str, str]:
        """Apply a proposed link; a replacement the rules refuse becomes a recorded conflict instead."""
        result = {"source": source_id, "relation": relation, "target": target_id}
        if source_id == target_id:
            return {**result, "result": "refused", "reason": "a record cannot be linked to itself"}
        try:
            self._link_in(db, source_id, target_id, relation, actor, reason)
            return {**result, "result": "linked"}
        except MemoryPermissionError as error:
            if relation != "supersedes":
                return {**result, "result": "refused", "reason": str(error)}
        except (MemoryValidationError, MemoryNotFound) as error:
            return {**result, "result": "refused", "reason": str(error)}
        # The record it would replace is the person's: say they disagree, and the person decides.
        self._link_in(db, source_id, target_id, "contradicts", actor, reason)
        return {**result, "relation": "contradicts", "result": "conflict",
                "reason": f"{target_id} was confirmed by the person, so it is marked as contradicted, not replaced"}

    def recaps(self, *, limit: int, exclude_session: str = "") -> list[Record]:
        """The newest session recaps, never the one of ``exclude_session`` (it is that session's own history)."""
        if not self._has_data():
            return []
        # Recaps written in one clock tick (about 16 ms on Windows before Python 3.13) tie on
        # updated_at; seq then keeps the later-written one first instead of an arbitrary pick.
        with self._read() as db:
            rows = db.execute("SELECT * FROM records WHERE kind = 'session_recap' AND status = 'active' "
                              "AND session != ? ORDER BY updated_at DESC, seq DESC LIMIT ?",
                              (exclude_session, limit)).fetchall()
        return [self._record(row) for row in rows]

    def recap_of(self, session: str) -> Record | None:
        if not self._has_data():
            return None
        with self._read() as db:
            row = db.execute("SELECT * FROM records WHERE kind = 'session_recap' AND session = ?", (session,)).fetchone()
        return self._record(row) if row else None

    def try_lease(self, session: str, holder: str, seconds: float) -> bool:
        """Claim the right to process ``session`` for a while; False when another core holds it."""
        now = time.time()
        with self._write() as db:
            row = db.execute("SELECT holder, expires_at FROM leases WHERE session = ?", (session,)).fetchone()
            if row is not None and row["holder"] != holder and row["expires_at"] > now:
                return False
            db.execute("INSERT INTO leases (session, holder, expires_at) VALUES (?, ?, ?) ON CONFLICT(session) "
                       "DO UPDATE SET holder = excluded.holder, expires_at = excluded.expires_at",
                       (session, holder, now + seconds))
        return True

    def release_lease(self, session: str, holder: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM leases WHERE session = ? AND holder = ?", (session, holder))

    def take_model_calls(self, day: str, wanted: int, limit: int) -> int:
        """Reserve up to ``wanted`` model calls under the day's ``limit``; returns how many were granted."""
        key = f"model_calls:{day}"
        with self._write() as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            used = int(row[0]) if row else 0
            granted = max(0, min(wanted, limit - used))
            db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                       (key, str(used + granted)))
        return granted

    def last_processed(self) -> dict[str, Any] | None:
        if not self._has_data():
            return None
        with self._read() as db:
            row = db.execute("SELECT session, updated_at FROM processing ORDER BY updated_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def _upsert_recap(self, db: sqlite3.Connection, session: str, recap: "NewRecord", actor: str) -> str:
        """One recap per session, rewritten as the session grows; its history keeps each rewrite."""
        now = time.time()
        existing = db.execute("SELECT id, content FROM records WHERE kind = 'session_recap' AND session = ?",
                              (session,)).fetchone()
        if existing is None:
            record_id = f"{self.prefix}{uuid.uuid4().hex[:12]}"
            db.execute(
                "INSERT INTO records (id, kind, content, topic, files, status, trust, author, content_hash, created_at, "
                "updated_at, session) VALUES (?, 'session_recap', ?, '', '[]', 'active', 'inferred', ?, ?, ?, ?, ?)",
                (record_id, recap.content, actor, content_hash(recap.content), now, now, session))
            _history(db, record_id, actor, "created", "session recap")
        else:
            record_id = existing["id"]
            if existing["content"] == recap.content:
                return record_id
            db.execute("UPDATE records SET content = ?, content_hash = ?, version = version + 1, updated_at = ? "
                       "WHERE id = ?", (recap.content, content_hash(recap.content), now, record_id))
            _history(db, record_id, actor, "updated", "the session went on")
        self._add_sources(db, record_id, recap.sources)
        return record_id

    def _remember_in(self, db: sqlite3.Connection, record: "NewRecord", actor: str) -> tuple[str, Record]:
        digest = content_hash(record.content)
        now = time.time()
        forgotten = db.execute("SELECT actor FROM forgotten WHERE content_hash = ?", (digest,)).fetchone()
        if forgotten is not None:
            if actor != PERSON:
                who = "the person asked Kvist to forget" if forgotten["actor"] == PERSON else "earlier Kvist forgot"
                raise MemoryValidationError(f"{who} exactly this; it is not stored again")
            db.execute("DELETE FROM forgotten WHERE content_hash = ?", (digest,))
        twin = db.execute("SELECT * FROM records WHERE content_hash = ? AND status != 'superseded'",
                          (digest,)).fetchone()
        if twin is not None:
            return "merged", self._merge(db, twin, record, actor, now)
        if db.execute("SELECT COUNT(*) FROM records").fetchone()[0] >= MAX_RECORDS:
            raise MemoryQuotaExceeded(f"this memory already holds {MAX_RECORDS} records; forget or merge some first")
        record_id = f"{self.prefix}{uuid.uuid4().hex[:12]}"
        db.execute(
            "INSERT INTO records (id, kind, content, topic, files, status, trust, author, content_hash, "
            "created_at, updated_at, verified_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
            (record_id, record.kind, record.content, record.topic, json.dumps(record.files), record.trust, actor,
             digest, now, now, now if record.trust != "inferred" else None),
        )
        self._add_sources(db, record_id, record.sources or [Source(origin=actor)])
        _history(db, record_id, actor, "created", f"{record.kind}, {record.trust}")
        return "accepted", self._row(db, record_id)

    def update(self, record_id: str, *, actor: str, expected_version: int, reason: str,
               content: str | None = None, topic: str | None = None, files: list[str] | None = None,
               kind: str | None = None, status: str | None = None) -> Record:
        reason = self._checked_reason(reason, required=True)
        if kind is not None and kind not in KINDS:
            raise MemoryValidationError(f"kind must be one of {', '.join(KINDS)}")
        if status is not None and status not in _UPDATABLE_STATUSES:
            raise MemoryValidationError("status can be set to active or stale; a record is superseded or "
                                        "conflicted through link")
        content = self._checked_content(content) if content is not None else None
        topic = self._checked_topic(topic) if topic is not None else None
        files = self._checked_files(files) if files is not None else None
        with self._write() as db:
            current = self._row(db, record_id)
            if current.version != expected_version:
                raise MemoryConflictError(f"{record_id} is at version {current.version}, not {expected_version}; "
                                          "get it again and decide on the current text")
            rewrites = content is not None or kind is not None or files is not None or topic is not None
            if rewrites and current.trust == PERSON and actor != PERSON:
                raise MemoryPermissionError("a record the person confirmed is rewritten only by the person; "
                                            "mark it stale with a reason, or link a contradicting record")
            # Rewriting a record is the person stating it, so it becomes theirs.
            trust = PERSON if rewrites and actor == PERSON else current.trust
            if (kind or current.kind) == "preference" and trust != PERSON:
                raise MemoryPermissionError("a preference is the person's; only a record they confirmed can be one")
            if current.status == "superseded" and status is not None and actor != PERSON:
                raise MemoryPermissionError("a superseded record is brought back only by the person")
            if content is not None and actor != PERSON and _is_forgotten(db, content_hash(content)):
                raise MemoryValidationError("this text was forgotten; it is not stored again")
            changes: dict[str, Any] = {"trust": trust}
            if content is not None:
                changes["content"] = content
                changes["content_hash"] = content_hash(content)
            if topic is not None:
                changes["topic"] = topic
            if files is not None:
                changes["files"] = json.dumps(files)
            if kind is not None:
                changes["kind"] = kind
            if status is not None:
                changes["status"] = status
                changes["status_reason"] = reason if status == "stale" else ""
                if status == "active":
                    changes["verified_at"] = time.time()
                    changes["superseded_by"] = None
            changes["version"] = current.version + 1
            changes["updated_at"] = time.time()
            assignments = ", ".join(f"{column} = ?" for column in changes)
            db.execute(f"UPDATE records SET {assignments} WHERE id = ?", (*changes.values(), record_id))
            changed = sorted(set(changes) - {"version", "updated_at", "content_hash", "status_reason", "verified_at",
                                             "superseded_by", "trust"})
            _history(db, record_id, actor, "updated", f"{', '.join(changed)}: {reason}")
            return self._row(db, record_id)

    def forget(self, record_id: str, *, actor: str) -> dict[str, Any]:
        with self._write() as db:
            current = self._row(db, record_id)
            if current.trust == PERSON and actor != PERSON:
                raise MemoryPermissionError("a record the person confirmed is forgotten only by the person")
            links = db.execute("SELECT COUNT(*) FROM relations WHERE source_id = ? OR target_id = ?",
                               (record_id, record_id)).fetchone()[0]
            digest = db.execute("SELECT content_hash FROM records WHERE id = ?", (record_id,)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO forgotten (content_hash, forgotten_at, actor) VALUES (?, ?, ?)",
                       (digest, time.time(), actor))
            if current.kind == "session_recap":
                # A forgotten recap means "do not sum up this session", not just "not this wording".
                db.execute("INSERT OR REPLACE INTO forgotten (content_hash, forgotten_at, actor) VALUES (?, ?, ?)",
                           (recap_marker(current.session), time.time(), actor))
            reopened = _reopen_dependents(db, record_id, actor)
            db.execute("DELETE FROM records WHERE id = ?", (record_id,))
            # The index keeps deleted rows' tokens in old segments until they are merged; a rebuild drops them.
            db.execute("INSERT INTO records_fts(records_fts) VALUES ('rebuild')")
        return {"forgotten": record_id, "links_removed": links, "now_stale": reopened,
                "log_cleared": self._clear_log()}

    def link(self, source_id: str, target_id: str, relation: str, *, actor: str, reason: str = "") -> dict[str, Any]:
        if relation not in RELATIONS:
            raise MemoryValidationError(f"relation must be one of {', '.join(RELATIONS)}")
        if source_id == target_id:
            raise MemoryValidationError("a record cannot be linked to itself")
        reason = self._checked_reason(reason, required=relation in ("supersedes", "contradicts"))
        with self._write() as db:
            return self._link_in(db, source_id, target_id, relation, actor, reason)

    def _link_in(self, db: sqlite3.Connection, source_id: str, target_id: str, relation: str, actor: str,
                 reason: str) -> dict[str, Any]:
        """Every check runs before the first write, so a refused link leaves the transaction clean."""
        source, target = self._row(db, source_id), self._row(db, target_id)
        if _linked(db, source_id, target_id, relation):
            return {"linked": False, "already": True, "relation": relation}
        if relation in DIRECTED_RELATIONS and _reaches(db, target_id, source_id, relation):
            raise MemoryValidationError(f"{target_id} already leads back to {source_id} through {relation}; "
                                        "the link would make a cycle")
        if relation == "supersedes":
            self._supersede(db, source, target, actor, reason)
        if relation == "contradicts":
            self._mark_conflicted(db, (source, target), actor, reason)
        db.execute("INSERT INTO relations (source_id, target_id, relation, author, reason, created_at) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (source_id, target_id, relation, actor, reason, time.time()))
        _history(db, source_id, actor, "linked", f"{relation} {target_id}")
        return {"linked": True, "relation": relation, "source": self._row(db, source_id).public(),
                "target": self._row(db, target_id).public()}

    # --- reading --------------------------------------------------------

    def get(self, record_id: str) -> Record:
        self._require_database(record_id)
        with self._read() as db:
            return self._row(db, record_id)

    def list(self, *, statuses: tuple[str, ...] = STATUSES, kinds: tuple[str, ...] = KINDS,
             limit: int = 50) -> list[Record]:
        if not self._has_data():
            return []
        with self._read() as db:
            rows = db.execute(
                f"SELECT * FROM records WHERE status IN ({_marks(statuses)}) AND kind IN ({_marks(kinds)}) "
                "ORDER BY updated_at DESC LIMIT ?", (*statuses, *kinds, limit)).fetchall()
            return [self._record(row) for row in rows]

    def search(self, query: str, *, statuses: tuple[str, ...] = STATUSES, kinds: tuple[str, ...] = KINDS,
               limit: int = 10) -> list[tuple[float, Record]]:
        """Records ranked by the share of query terms they contain; newest first without a query."""
        terms = query_terms(query)
        if not terms:
            return [(0.0, record) for record in self.list(statuses=statuses, kinds=kinds, limit=limit)]
        if not self._has_data():
            return []
        match = " OR ".join(f'"{term}"' for term in terms)
        with self._read() as db:
            rows = db.execute(
                f"SELECT records.* FROM records_fts JOIN records ON records.seq = records_fts.rowid "
                f"WHERE records_fts MATCH ? AND status IN ({_marks(statuses)}) AND kind IN ({_marks(kinds)}) "
                "ORDER BY bm25(records_fts) LIMIT ?", (match, *statuses, *kinds, limit * 4)).fetchall()
        ranked = []
        for row in rows:
            record = self._record(row)
            haystack = " ".join([record.content, record.topic, *record.files]).casefold()
            matched = sum(1 for term in terms if term in haystack)
            ranked.append((matched / len(terms), record))
        ranked.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
        return ranked[:limit]

    def explain(self, record_id: str) -> dict[str, Any]:
        """Where a record came from, built only from what is stored; a source that is gone is said to be gone."""
        self._require_database(record_id)
        with self._read() as db:
            record = self._row(db, record_id)
            sources = [dict(row) for row in db.execute(
                "SELECT origin, session, event_seq, run_id, added_at FROM sources WHERE record_id = ? ORDER BY id",
                (record_id,))]
            relations = [dict(row) for row in db.execute(
                "SELECT source_id, target_id, relation, author, reason, created_at FROM relations "
                "WHERE source_id = ? OR target_id = ? ORDER BY created_at", (record_id, record_id))]
            history = [dict(row) for row in db.execute(
                "SELECT at, actor, action, detail FROM history WHERE record_id = ? ORDER BY id", (record_id,))]
            for relation in relations:
                other = relation["target_id"] if relation["source_id"] == record_id else relation["source_id"]
                row = db.execute("SELECT id, kind, status, content FROM records WHERE id = ?", (other,)).fetchone()
                relation["other"] = dict(row) if row else None
        for source in sources:
            source["available"] = self._source_available(source)
        return {"record": record.public(), "sources": sources, "relations": relations, "history": history}

    def counts(self) -> dict[str, Any]:
        if not self._has_data():
            return {"total": 0, "by_status": {}, "by_kind": {}}
        with self._read() as db:
            by_status = dict(db.execute("SELECT status, COUNT(*) FROM records GROUP BY status").fetchall())
            by_kind = dict(db.execute("SELECT kind, COUNT(*) FROM records GROUP BY kind").fetchall())
        return {"total": sum(by_status.values()), "by_status": by_status, "by_kind": by_kind}

    # --- rules ----------------------------------------------------------

    def _check_new_record(self, kind: str, trust: str, actor: str) -> None:
        if kind not in KINDS:
            raise MemoryValidationError(f"kind must be one of {', '.join(KINDS)}")
        if trust not in TRUST_LEVELS:
            raise MemoryValidationError(f"trust must be one of {', '.join(TRUST_LEVELS)}")
        if trust == PERSON and actor != PERSON:
            raise MemoryPermissionError("only the person can confirm a record")
        if kind == "preference" and trust != PERSON:
            raise MemoryPermissionError("a preference is the person's: it is saved only when they confirm it")
        if self.scope == "user" and kind != "preference":
            raise MemoryValidationError("only preferences hold in every project; project facts and decisions "
                                        "stay with their workspace")

    def _checked_content(self, content: str) -> str:
        content = " ".join(str(content or "").split())
        if not content:
            raise MemoryValidationError("a record needs content")
        if len(content) > MAX_CONTENT:
            raise MemoryValidationError(f"a record is at most {MAX_CONTENT} characters")
        privacy.check_text(content, "content")
        return content

    def _checked_topic(self, topic: str) -> str:
        topic = " ".join(str(topic or "").split())
        if len(topic) > MAX_TOPIC:
            raise MemoryValidationError(f"a topic is at most {MAX_TOPIC} characters")
        privacy.check_text(topic, "topic")
        return topic

    def _checked_files(self, files: list[str]) -> list[str]:
        if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
            raise MemoryValidationError("files must be a list of workspace-relative paths")
        files = [item.strip() for item in files if item.strip()]
        if len(files) > MAX_FILES:
            raise MemoryValidationError(f"a record names at most {MAX_FILES} files")
        if files and self.workspace is None:
            raise MemoryValidationError("a preference for every project names no files")
        if files:
            privacy.check_files(self.workspace, files)
        return files

    def _checked_reason(self, reason: str, *, required: bool) -> str:
        reason = " ".join(str(reason or "").split())
        if required and not reason:
            raise MemoryValidationError("this change needs a reason; it is kept in the record's history")
        if len(reason) > MAX_REASON:
            raise MemoryValidationError(f"a reason is at most {MAX_REASON} characters")
        privacy.check_text(reason, "reason")
        return reason

    def _merge(self, db: sqlite3.Connection, twin: sqlite3.Row, record: NewRecord, actor: str, now: float) -> Record:
        record_id, trust = twin["id"], record.trust
        stronger = _TRUST_RANK[trust] > _TRUST_RANK[twin["trust"]]
        # Seen again is checked again: a stale record observed once more holds, a conflict stays for a decision.
        confirmed_again = twin["status"] == "stale" and trust != "inferred"
        db.execute("UPDATE records SET trust = ?, updated_at = ?, version = version + 1, "
                   "verified_at = COALESCE(?, verified_at), status = ?, status_reason = ? WHERE id = ?",
                   (trust if stronger else twin["trust"], now, now if trust != "inferred" else None,
                    "active" if confirmed_again else twin["status"],
                    "" if confirmed_again else twin["status_reason"], record_id))
        if stronger and trust == PERSON:
            # The person confirmed what their question showed: an agent's earlier topic and files were not in it.
            db.execute("UPDATE records SET topic = ?, files = ? WHERE id = ?",
                       (record.topic, json.dumps(record.files), record_id))
        self._add_sources(db, record_id, record.sources or [Source(origin=actor)])
        _history(db, record_id, actor, "merged", f"the same content again ({trust})"
                 + ("; active again" if confirmed_again else ""))
        return self._row(db, record_id)

    def _supersede(self, db: sqlite3.Connection, source: Record, target: Record, actor: str, reason: str) -> None:
        if source.status != "active":
            raise MemoryValidationError(f"{source.id} is {source.status}; only an active record replaces another")
        if target.trust == PERSON and (source.trust != PERSON or actor != PERSON):
            raise MemoryPermissionError(f"{target.id} is the person's; only a record the person confirmed replaces "
                                        "it. Link it with contradicts instead, and the person decides")
        db.execute("UPDATE records SET status = 'superseded', superseded_by = ?, status_reason = ?, "
                   "version = version + 1, updated_at = ? WHERE id = ?", (source.id, reason, time.time(), target.id))
        _history(db, target.id, actor, "superseded", f"by {source.id}: {reason}")

    def _mark_conflicted(self, db: sqlite3.Connection, records: tuple[Record, Record], actor: str,
                         reason: str) -> None:
        for record in records:
            if record.status == "superseded":
                continue
            db.execute("UPDATE records SET status = 'conflicted', status_reason = ?, version = version + 1, "
                       "updated_at = ? WHERE id = ?", (reason, time.time(), record.id))
            _history(db, record.id, actor, "conflicted", reason)

    def _add_sources(self, db: sqlite3.Connection, record_id: str, sources: list[Source]) -> None:
        for source in sources:
            if source.event_seq is not None and not source.seen_in_journal:
                self._check_session_source(source.session, source.event_seq)
            db.execute("INSERT INTO sources (record_id, origin, session, event_seq, run_id, added_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)",
                       (record_id, source.origin, source.session, source.event_seq, source.run_id or "",
                        source.added_at))

    def _check_session_source(self, session: str, seq: int) -> None:
        if not self._source_available({"session": session, "event_seq": seq}):
            raise MemoryValidationError(f"session {session!r} has no event {seq} in this workspace; "
                                        "cite only events a sessions search or read returned")

    def _source_available(self, source: dict[str, Any]) -> bool | None:
        """True or False for a cited journal event; None when the source names no event."""
        session, seq = source.get("session"), source.get("event_seq")
        if not session or seq is None or self.workspace is None:
            return None
        from kernel.session.agent_logging import get_journal_path, is_valid_session_name
        from kernel.session.session_events import read_history
        from kernel.session.session_store import SessionStore

        if not is_valid_session_name(session):
            return False
        try:
            page = read_history(get_journal_path(SessionStore(self.workspace), session), self.workspace,
                                limit=1, before=int(seq) + 1)
        except (JsonStorageError, OSError, ValueError):
            return False
        return bool(page["events"]) and page["events"][-1]["seq"] == int(seq)

    # --- storage --------------------------------------------------------

    def _require_database(self, record_id: str) -> None:
        if not self._has_data():
            raise MemoryNotFound(f"no record {record_id} in this memory")

    def _has_data(self) -> bool:
        """Reading never creates the file: a workspace without memory stays without a database.

        Old notes waiting to be moved in count as data, so the first read imports them.
        """
        if self.path.exists():
            return True
        if self.workspace is None:
            return False
        self._note_absent()
        from kernel.memory.legacy import legacy_notes_path

        return legacy_notes_path(self.workspace).exists()

    def _row(self, db: sqlite3.Connection, record_id: str) -> Record:
        row = db.execute("SELECT * FROM records WHERE id = ?", (str(record_id),)).fetchone()
        if row is None:
            raise MemoryNotFound(f"no record {record_id} in this memory")
        return self._record(row)

    def _record(self, row: sqlite3.Row) -> Record:
        return Record(
            id=row["id"], scope=self.scope, kind=row["kind"], content=row["content"], topic=row["topic"],
            files=json.loads(row["files"]), status=row["status"], status_reason=row["status_reason"],
            trust=row["trust"], author=row["author"], version=row["version"], superseded_by=row["superseded_by"],
            created_at=row["created_at"], updated_at=row["updated_at"], verified_at=row["verified_at"],
            session=row["session"],
        )

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            yield db

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                raise MemoryBusyError(f"the memory database is busy: {error}") from None
            try:
                # Sealing must not vouch for what somebody else wrote since the look at the start.
                if not self._holds_still(_connections()[str(self.path)]):
                    raise MemoryBusyError("the memory database was changed from outside; try again")
                yield db
                if self.workspace is not None:
                    _seal_touched(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = self._open()
        try:
            yield db
        except sqlite3.DatabaseError as error:
            # A connection that failed is not trusted again.
            _evict(self.path)
            raise _storage_error(error) from None

    def _open(self) -> sqlite3.Connection:
        """This thread's connection to the database, reused while it still points at the same file.

        Opening one per operation cost a spinning disk ~130 ms per write: when the last
        connection to a WAL database closes, SQLite checkpoints it, syncs and deletes the
        log, every time. A connection is reused only while the file keeps its inode (a
        deleted database must not be written into a ghost) and its schema version (a
        newer Kvist may have migrated it meanwhile).
        """
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            validate_storage_path(self.path, self.boundary)
        except (JsonStorageError, OSError) as error:
            raise MemoryStorageError(f"the memory database path is unsafe: {error}") from None
        cached = _reusable(self.path)
        if cached is not None:
            if self._holds_still(cached):
                return cached.db
            # A new connection judges the files from the start.
            _evict(self.path)
        db, seen = self._connect()
        _remember_connection(self.path, db, seen)
        return db

    def _holds_still(self, kept: "_Kept") -> bool:
        """Whether what somebody else wrote since this connection last looked is sealed; True when nobody wrote."""
        if self.workspace is None:
            return True
        try:
            version = _data_version(kept.db)
            if version == kept.seen:
                return True
            if not self._accepts(_read_mark(kept.db)) or not _check_seals(kept.db):
                return False
        except (sqlite3.DatabaseError, JsonStorageError, OSError):
            return False
        kept.seen = version
        return True

    def _connect(self) -> tuple[sqlite3.Connection, int]:
        if self.workspace is None:
            return self._connect_file()
        with self._marking():
            return self._connect_file()

    def _connect_file(self) -> tuple[sqlite3.Connection, int]:
        """The connection, with the ``data_version`` its content was checked at."""
        created = not self.path.exists() or self.path.stat().st_size == 0
        if self.workspace is not None and not created:
            self._check_main_file()
            self._check_logs()
        try:
            db = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        except sqlite3.DatabaseError as error:
            raise _storage_error(error) from None
        try:
            seen = self._prepare(db, created)
        except sqlite3.DatabaseError as error:
            db.close()
            raise _storage_error(error) from None
        except MemoryStorageError:
            db.close()
            raise
        except JsonStorageError as error:
            db.close()
            raise MemoryStorageError(f"the memory database cannot be prepared: {error}") from None
        return db, seen

    def _prepare(self, db: sqlite3.Connection, created: bool) -> int:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        # With WAL, NORMAL never corrupts and survives a killed process; a power cut may lose
        # the last few commits. A record can be learned again; a forget cannot be undone that
        # way, because forget ends with a TRUNCATE checkpoint, which syncs the file. FULL cost
        # a spinning disk 40 ms per write against 0.4 ms.
        db.execute("PRAGMA synchronous = NORMAL")
        if created:
            os.chmod(self.path, 0o600)
        # Checked on every open, not cached: a file deleted meanwhile is recreated with its schema.
        if not self._ready(db):
            # Switching a fresh file to WAL fails at once, without waiting, while another
            # connection does the same; the first setup is serialized across processes.
            with exclusive_storage_lock(self.path, boundary=self.boundary):
                if not self._ready(db):
                    db.execute("PRAGMA journal_mode = WAL")
                    migrate(db)
        if self.workspace is None:
            return 0
        # Read before the check: a commit that falls during it is looked at again.
        seen = _data_version(db)
        self._check_mark(db, created)
        _watch(db)
        from kernel.memory.legacy import import_legacy_notes

        import_legacy_notes(db, self.workspace, before_commit=lambda: _seal_touched(db))
        return seen

    @staticmethod
    def _ready(db: sqlite3.Connection) -> bool:
        return (db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                and db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION)

    def _clear_log(self) -> bool:
        """Fold the write-ahead log into the file and truncate it; False when a reader still holds it."""
        with self._connection() as db:
            busy, _log, _done = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return busy == 0

    # --- whose database -------------------------------------------------

    def set_aside(self) -> SetAside | None:
        """The newest set-aside database that is not Kvist's own, or None.

        One that cannot be read is passed over for an older one, so that it does not stand in its way.
        """
        unreadable = None
        for path in sorted(self.path.parent.glob("foreign-*.db"), key=lambda found: found.stem, reverse=True):
            try:
                found = self._judged(path)
            except (JsonStorageError, OSError, sqlite3.DatabaseError) as error:
                unreadable = unreadable or MemoryStorageError(
                    f"The set-aside memory file {path.name} cannot be read ({error}); it was left as it is. / "
                    f"Отложенный файл памяти {path.name} не читается ({error}); он оставлен как есть.")
                continue
            if found is not None:
                return found
        if unreadable is not None:
            raise unreadable
        return None

    def _judged(self, path: Path) -> SetAside | None:
        validate_storage_path(path, self.boundary)
        recorded = self._recorded_marks()
        with closing(sqlite3.connect(_uri(path, "mode=ro"), uri=True)) as db:
            # The one that was in use before a restore is set aside too, and is nothing to trust.
            if _read_mark(db) in recorded and _mark_in_main_file(path) in recorded and _check_seals(db):
                return None
            records = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            rows = db.execute("SELECT content FROM records WHERE kind = 'preference' AND status = 'active' "
                              "ORDER BY updated_at DESC LIMIT ?", (_SHOWN_PREFERENCES,)).fetchall()
        return SetAside(path, records, [_visible(str(row[0])) for row in rows])

    def restore(self, aside: Path) -> Path | None:
        """Put a set-aside database back in use, the person having agreed to it.

        Returns where the database that was in use went, or None when there was none.
        """
        with self._marking():
            validate_storage_path(aside, self.boundary)
            _evict(self.path)
            current = _set_aside_path(self.path.parent) if self.path.exists() else None
            if current is not None:
                _move_database(self.path, current)
            try:
                _move_database(aside, self.path)
                try:
                    self._take_as_own()
                except BaseException:
                    _move_database(self.path, aside)
                    raise
            except BaseException as error:
                if current is not None:
                    _move_database(current, self.path)
                if isinstance(error, sqlite3.DatabaseError):
                    raise _storage_error(error) from None
                raise
        return current

    def _take_as_own(self) -> None:
        with closing(sqlite3.connect(self.path, timeout=5.0, isolation_level=None)) as db:
            migrate(db)
            # Trusting is about what the records say; a trigger would go on writing under the person's name.
            if not has_own_schema(db):
                raise MemoryStorageError(
                    "this memory file has a schema Kvist did not make, so it cannot be trusted; it stays set aside / "
                    "схему этого файла памяти создавала не Kvist, поэтому довериться ему нельзя; "
                    "он остаётся отложенным")
            # A new mark, not the file's: it folds what the person was shown into the main file.
            self._mark(db)

    @contextmanager
    def _marking(self) -> Iterator[None]:
        """One core at a time: a database another one has just created carries no mark yet."""
        try:
            with exclusive_storage_lock(self.path.with_name("memory.mark"), boundary=self.boundary):
                yield
        except (JsonStorageError, OSError) as error:
            raise MemoryStorageError(f"the memory database cannot be used: {error}") from None

    def _note_absent(self) -> None:
        seen = (str(self.path), _NO_DATABASE)
        if seen in _VOUCHED:
            return
        try:
            if not workspace_trust.marks(self.workspace, MEMORY_RELATIVE_PATH):
                workspace_trust.record_mark(self.workspace, MEMORY_RELATIVE_PATH, _NO_DATABASE)
        except (JsonStorageError, OSError) as error:
            raise MemoryStorageError(f"the memory database cannot be checked: {error}") from None
        _VOUCHED.add(seen)

    def _accepts(self, mark: str | None) -> bool:
        """Whether a database carrying ``mark`` may be used: it is this folder's, or nothing is recorded yet."""
        seen = (str(self.path), mark)
        if mark != _NO_DATABASE and seen in _VOUCHED:
            return True
        recorded = workspace_trust.marks(self.workspace, MEMORY_RELATIVE_PATH)
        if mark != _NO_DATABASE and mark in recorded:
            _VOUCHED.add(seen)
            return True
        return not recorded

    def _recorded_marks(self) -> set[str]:
        return set(workspace_trust.marks(self.workspace, MEMORY_RELATIVE_PATH)) - {_NO_DATABASE}

    def _check_main_file(self) -> None:
        """Judge the file before SQLite opens it for use.

        The log beside it may be Kvist's own, left from the database that stood here before git replaced it.
        SQLite would lay that log over the newcomer, so that it could pass for ours and be written into.
        """
        try:
            mark = _mark_in_main_file(self.path)
        except sqlite3.DatabaseError:
            # Not a database at all: opening it says so, and leaves it where it is.
            return
        if not self._accepts(mark):
            self._set_aside()

    def _check_logs(self) -> None:
        """Judge what lies beside the database before SQLite may lay it over the file."""
        # The database has been in WAL mode since it was made, so no rollback journal beside it is Kvist's.
        if os.path.lexists(f"{self.path}-journal") and _in_wal_mode(self.path):
            self._set_log_aside("-journal")
        if not self._recorded_marks():
            # The first start in this folder takes what is there as it is: a renamed project may well come with
            # the log of a Kvist that was killed.
            return
        log = Path(f"{self.path}-wal")
        if not os.path.lexists(log) or not log.lstat().st_size or self._holds("mode=ro"):
            return
        # The log goes alone when the file is usable without it; one that is not keeps its log beside it.
        if not self._holds("immutable=1"):
            self._set_aside()
        self._set_log_aside("-wal", "-shm")

    def _holds(self, query: str) -> bool:
        """Whether the database is Kvist's as ``query`` opens it: "mode=ro" reads through the log, "immutable=1"
        without it. Neither can write one into the other."""
        try:
            with closing(sqlite3.connect(_uri(self.path, query), uri=True, timeout=5.0, isolation_level=None)) as db:
                # A newer Kvist's log is neither moved nor folded in.
                refuse_newer(db.execute("PRAGMA user_version").fetchone()[0])
                return _read_mark(db) in self._recorded_marks() and _check_seals(db)
        except sqlite3.DatabaseError as error:
            failure = _storage_error(error)
            # Another core holding the file, or a disk that fails, says nothing about whose log it is.
            if isinstance(failure, MemoryBusyError) or error.sqlite_errorcode & 0xFF in _DISK_TROUBLE:
                raise failure from None
            return False

    def _set_log_aside(self, *suffixes: str) -> None:
        """Move a log out of SQLite's reach; the database stays in use."""
        target = _set_aside_path(self.path.parent)
        try:
            _move_database(self.path, target, suffixes)
        except OSError as error:
            message = _not_moved_message(error, suffixes[0])
            _UNSHOWN[str(self.path)] = message
            raise MemoryForeignError(message) from None
        _UNSHOWN[str(self.path)] = _log_set_aside_message(f"{target.name}{suffixes[0]}")

    def _check_mark(self, db: sqlite3.Connection, created: bool) -> None:
        """The same as SQLite reads it, log included: a log can be planted too."""
        mark = None if created else _read_mark(db)
        if not created and not self._accepts(mark):
            self._set_aside(db)
        if (str(self.path), mark) not in _VOUCHED:
            # Just created, or the first start in this folder.
            self._mark(db, mark)
        elif not _check_seals(db):
            self._set_aside(db)

    def _mark(self, db: sqlite3.Connection, mark: str | None = None) -> None:
        """Take what the database holds as the person's: record its mark and seal every record under it."""
        db.execute("BEGIN IMMEDIATE")
        try:
            if mark in (None, _NO_DATABASE):
                mark = secrets.token_hex(16)
                db.execute("INSERT INTO meta (key, value) VALUES ('mark', ?) ON CONFLICT(key) DO UPDATE SET "
                           "value = excluded.value", (mark,))
            _seal(db, mark)
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
        # Into the main file, which is read for the mark before any log is applied to it.
        db.execute("PRAGMA wal_checkpoint(FULL)")
        workspace_trust.record_mark(self.workspace, MEMORY_RELATIVE_PATH, mark)
        _VOUCHED.add((str(self.path), mark))

    def _set_aside(self, db: sqlite3.Connection | None = None) -> NoReturn:
        # Windows renames no open file; elsewhere closing afterwards leaves the moved files as they are.
        if db is not None and os.name == "nt":
            db.close()
        target = _set_aside_path(self.path.parent)
        try:
            _move_database(self.path, target)
        except OSError as error:
            message = _not_moved_message(error)
        else:
            message = _set_aside_message(target.name)
        _UNSHOWN[str(self.path)] = message
        raise MemoryForeignError(message)


def _history(db: sqlite3.Connection, record_id: str, actor: str, action: str, detail: str) -> None:
    db.execute("INSERT INTO history (record_id, at, actor, action, detail) VALUES (?, ?, ?, ?, ?)",
               (record_id, time.time(), actor, action, detail))


@dataclass(slots=True)
class _Kept:
    """A thread's connection to one database, kept between operations."""

    db: sqlite3.Connection
    inode: int
    # ``PRAGMA data_version`` when the content was last checked: it moves only for another connection's commits.
    seen: int


def _data_version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA data_version").fetchone()[0]


def _records(db: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return [dict(row) for row in cursor.execute(query)]


def _seal_of(record: dict[str, Any], mark: str) -> str:
    """A record's row hashed under the database's mark, which no file made elsewhere can know."""
    content = {name: value for name, value in record.items() if name not in ("seq", "seal")}
    text = json.dumps(content, sort_keys=True, default=repr)
    # A mark Kvist made fits the key; one a database arrived with at a first start may be longer.
    return blake2b(text.encode("utf-8"), key=mark.encode("utf-8")[:blake2b.MAX_KEY_SIZE], digest_size=16).hexdigest()


def _seal(db: sqlite3.Connection, mark: str, query: str = "SELECT * FROM records") -> None:
    """Seal the records ``query`` selects and count them all, inside the caller's transaction."""
    for record in _records(db, query):
        seal = _seal_of(record, mark)
        if record["seal"] != seal:
            db.execute("UPDATE records SET seal = ? WHERE seq = ?", (seal, record["seq"]))
    db.execute("INSERT INTO meta (key, value) VALUES ('records', (SELECT COUNT(*) FROM records)) "
               "ON CONFLICT(key) DO UPDATE SET value = excluded.value WHERE value != excluded.value")


def _watch(db: sqlite3.Connection) -> None:
    """Note every record this connection writes, so that no writer has to remember to seal.

    TEMP: these live in the connection, where a file cannot bring or change them.
    """
    db.execute("CREATE TEMP TABLE touched (seq INTEGER)")
    for event in ("INSERT", "UPDATE"):
        db.execute(f"CREATE TEMP TRIGGER records_touched_{event.lower()} AFTER {event} ON records "
                   "BEGIN INSERT INTO touched VALUES (new.seq); END")


def _seal_touched(db: sqlite3.Connection) -> None:
    _seal(db, _read_mark(db), "SELECT * FROM records WHERE seq IN (SELECT seq FROM temp.touched)")
    # Writing a seal notes its row once more.
    db.execute("DELETE FROM temp.touched")


def _check_seals(db: sqlite3.Connection) -> bool:
    """Whether the schema is Kvist's and every record is as it was sealed, none taken away or added."""
    # One moment: another core's commit must not fall between the rows and their count.
    db.execute("SAVEPOINT seals")
    try:
        mark = _read_mark(db)
        if mark is None or not has_own_schema(db):
            return False
        records = _records(db, "SELECT * FROM records")
        counted = db.execute("SELECT value FROM meta WHERE key = 'records'").fetchone()
        # No count yet: a database from before the seals, which holds only while it has no record.
        return (str(len(records)) == (counted[0] if counted else "0")
                and all(record.get("seal") == _seal_of(record, mark) for record in records))
    finally:
        db.execute("RELEASE seals")


_THREAD = threading.local()


def _connections() -> dict[str, _Kept]:
    if not hasattr(_THREAD, "connections"):
        _THREAD.connections = {}
    return _THREAD.connections


def _reusable(path: Path) -> _Kept | None:
    kept = _connections().get(str(path))
    if kept is None:
        return None
    try:
        same_file = path.stat().st_ino == kept.inode
        current = same_file and kept.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    except (OSError, sqlite3.DatabaseError):
        current = False
    if current:
        return kept
    _evict(path)
    return None


def _remember_connection(path: Path, db: sqlite3.Connection, seen: int) -> None:
    _connections()[str(path)] = _Kept(db, path.stat().st_ino, seen)


def _evict(path: Path) -> None:
    kept = _connections().pop(str(path), None)
    if kept is not None:
        kept.db.close()


def close_connections() -> None:
    """Close this thread's memory connections (a scratch folder can then be removed on Windows)."""
    for key in list(_connections()):
        _evict(Path(key))


def take_foreign_notice(workspace: Path) -> str:
    """The message about this workspace's database set aside, once; empty when there is none."""
    return _UNSHOWN.pop(str(MemoryStore.for_workspace(workspace).path), "")


def _read_mark(db: sqlite3.Connection) -> str | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return None
    row = db.execute("SELECT value FROM meta WHERE key = 'mark'").fetchone()
    return str(row[0]) if row else None


def _mark_in_main_file(path: Path) -> str | None:
    """The mark the file itself holds: ``immutable`` makes SQLite ignore any log beside it."""
    with closing(sqlite3.connect(_uri(path, "immutable=1"), uri=True)) as db:
        return _read_mark(db)


def _uri(path: Path, query: str) -> str:
    uri = path.absolute().as_uri()
    # A Windows network share: SQLite takes no host in a URI, only a path that begins with two slashes.
    if not uri.startswith("file:///"):
        uri = uri.replace("file://", "file:////", 1)
    return f"{uri}?{query}"


def _in_wal_mode(path: Path) -> bool:
    """What the file's header says, read without SQLite, which would play a journal back on opening it."""
    with path.open("rb") as file:
        file.seek(18)
        return file.read(2) == b"\x02\x02"


def _set_aside_path(folder: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = folder / f"foreign-{stamp}.db"
    number = 1
    while any(os.path.lexists(f"{path}{suffix}") for suffix in ("", *_SIDE_FILES)):
        number += 1
        path = folder / f"foreign-{stamp}-{number}.db"
    return path


def _move_database(source: Path, target: Path, suffixes: tuple[str, ...] = (*_SIDE_FILES, "")) -> None:
    """Rename a database with what SQLite keeps beside it, or only ``suffixes`` of them: all, or none."""
    moved: list[tuple[str, str]] = []
    try:
        for suffix in suffixes:
            origin, destination = f"{source}{suffix}", f"{target}{suffix}"
            if suffix and not os.path.lexists(origin):
                continue
            os.rename(origin, destination)
            moved.append((origin, destination))
    except OSError:
        for origin, destination in reversed(moved):
            os.rename(destination, origin)
        raise


def _set_aside_message(name: str) -> str:
    return (
        f"The memory file of this folder, {MEMORY_RELATIVE_PATH}, was not made by Kvist here, so it is not used. "
        f"It may have come with git pull or with a copy of the project. It is set aside as .kvist/memory/{name}; "
        "nothing was deleted, and memory starts a new file. If it is yours, /permissions trust brings it back. / "
        f"Файл памяти этой папки, {MEMORY_RELATIVE_PATH}, Kvist здесь не создавала, поэтому не использует его. "
        f"Он мог прийти вместе с git pull или с копией проекта. Я отложила его в .kvist/memory/{name}: ничего не "
        "удалено, а память начнёт новый файл. Если это твой файл, вернуть его можно через /permissions trust."
    )


def _log_set_aside_message(name: str) -> str:
    return (
        f"A change log that Kvist did not write lay beside the memory of this folder ({MEMORY_RELATIVE_PATH}). It may "
        f"have come with git pull. It is set aside as .kvist/memory/{name}; your memory is as it was. / "
        f"Рядом с памятью этой папки ({MEMORY_RELATIVE_PATH}) лежал журнал изменений, который Kvist не записывала. Он "
        f"мог прийти вместе с git pull. Я отложила его в .kvist/memory/{name}; твоя память осталась прежней."
    )


def _not_moved_message(error: OSError, suffix: str = "") -> str:
    reason = error.strerror or type(error).__name__
    return (
        f"The memory file of this folder, {MEMORY_RELATIVE_PATH}{suffix}, was not made by Kvist here; it may have "
        f"come with git pull. It could not be set aside ({reason}), so memory is not used. Nothing was deleted. Close what "
        "else has the file open, or move it away yourself. / "
        f"Файл памяти этой папки, {MEMORY_RELATIVE_PATH}{suffix}, Kvist здесь не создавала; он мог прийти вместе с "
        "git pull. "
        f"Отложить его не получилось ({reason}), поэтому память не используется. Ничего не удалено. Закрой то, "
        "что ещё держит этот файл, или убери его сам."
    )


def _visible(text: str) -> str:
    """One line of a stranger's text for a dialog: no line breaks and no terminal control characters."""
    return "".join(char for char in " ".join(text.split()) if char.isprintable())


def recap_marker(session: str) -> str:
    """The forgotten-table key that keeps a session from being summed up again."""
    return content_hash(f"session recap of {session}")


def _is_forgotten(db: sqlite3.Connection, digest: str) -> bool:
    return db.execute("SELECT 1 FROM forgotten WHERE content_hash = ?", (digest,)).fetchone() is not None


def _reopen_dependents(db: sqlite3.Connection, record_id: str, actor: str) -> list[str]:
    """Records whose state rested on the one being forgotten become stale, not orphaned.

    A record it replaced would otherwise stay superseded by nothing, and one it
    contradicted would stay conflicted with nothing; both are worth a fresh look.
    """
    replaced = [row[0] for row in db.execute(
        "SELECT id FROM records WHERE superseded_by = ? AND status = 'superseded'", (record_id,))]
    contradicted = [row[0] for row in db.execute(
        "SELECT records.id FROM relations JOIN records ON records.id = "
        "CASE WHEN relations.source_id = ? THEN relations.target_id ELSE relations.source_id END "
        "WHERE relation = 'contradicts' AND ? IN (source_id, target_id) AND records.status = 'conflicted'",
        (record_id, record_id))]
    still_conflicted = {
        other for other in contradicted
        if db.execute("SELECT 1 FROM relations WHERE relation = 'contradicts' AND ? IN (source_id, target_id) "
                      "AND ? NOT IN (source_id, target_id)", (other, record_id)).fetchone()
    }
    reopened = replaced + [other for other in contradicted if other not in still_conflicted]
    for other in reopened:
        reason = f"{record_id}, which this record depended on, was forgotten; check it again"
        db.execute("UPDATE records SET status = 'stale', status_reason = ?, superseded_by = NULL, "
                   "version = version + 1, updated_at = ? WHERE id = ?", (reason, time.time(), other))
        _history(db, other, actor, "reopened", reason)
    return reopened


def _reaches(db: sqlite3.Connection, start: str, goal: str, relation: str) -> bool:
    seen, frontier = {start}, [start]
    while frontier:
        current = frontier.pop()
        if current == goal:
            return True
        for (following,) in db.execute("SELECT target_id FROM relations WHERE source_id = ? AND relation = ?",
                                       (current, relation)):
            if following not in seen:
                seen.add(following)
                frontier.append(following)
    return False


def _linked(db: sqlite3.Connection, source_id: str, target_id: str, relation: str) -> bool:
    pairs = [(source_id, target_id)]
    if relation not in DIRECTED_RELATIONS:
        pairs.append((target_id, source_id))
    return any(db.execute("SELECT 1 FROM relations WHERE source_id = ? AND target_id = ? AND relation = ?",
                          (source, target, relation)).fetchone() for source, target in pairs)


def _marks(values: tuple[str, ...]) -> str:
    return ", ".join("?" for _ in values)


def _storage_error(error: sqlite3.DatabaseError) -> MemoryStorageError:
    text = str(error)
    if "locked" in text or "busy" in text:
        return MemoryBusyError(f"the memory database is busy: {text}")
    return MemoryStorageError(f"the memory database cannot be used ({text}); it was left as is")
