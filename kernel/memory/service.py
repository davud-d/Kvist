# -*- coding: utf-8 -*-
"""Memory as its three users reach it: the model's ``memory`` tool, ``ctx.memory`` and the person.

The same operations and the same rules for all three; only the actor
differs, and the actor is set by the caller's code, never by an argument a
model or a skill passes. A record id names its store (``mem_`` this
workspace, ``memu_`` the person's preferences for every project), so no
argument can point an operation at another project.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from kernel.memory.errors import (
    MemoryForeignError,
    MemoryNotFound,
    MemoryPermissionError,
    MemoryStoreError,
    MemoryValidationError,
)
from kernel.memory.page import Line, Page
from kernel.memory.retrieval import MAX_PREFERENCES, Pick, confirmed, relevant, render_block, shown
from kernel.memory.schema import KINDS, STATUSES
from kernel.memory.store import PERSON, USER_PREFIX, WORKSPACE_PREFIX, MemoryStore, Source
from kernel.memory.told import listening
from kernel.config.user_config import get_memory_paused, get_memory_processing_allowed

SCOPES = ("workspace", "user")


class MemoryService:
    def __init__(self, workspace: Path, *, with_user_scope: bool, with_page: bool = True) -> None:
        self.workspace = MemoryStore.for_workspace(workspace)
        # Skills see only their workspace: the person's preferences are about the person.
        self.user = MemoryStore.for_user() if with_user_scope else None
        self.page = Page(workspace) if with_user_scope and with_page else None
        # What the last block had to do without, for the log.
        self.problem = ""

    def remember(self, content: str, *, kind: str, trust: str, actor: str, scope: str = "workspace",
                 topic: str = "", files: list[str] | None = None, sources: list[Source] | None = None) -> dict[str, Any]:
        self._check_write(actor)
        outcome, record = self._scope(scope).remember(content, kind=kind, trust=trust, actor=actor, topic=topic,
                                                      files=files, sources=sources)
        return {"result": outcome, "record": record.public()}

    def search(self, query: str, *, kinds: tuple[str, ...] = KINDS, include_inactive: bool = False,
               limit: int = 10) -> list[dict[str, Any]]:
        statuses = STATUSES if include_inactive else ("active", "stale", "conflicted")
        hits = []
        for store in self._stores():
            hits.extend(store.search(query, statuses=statuses, kinds=kinds, limit=limit))
        hits.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
        return [{"relevance_score": round(score, 3), **record.public()} for score, record in hits[:limit]]

    def get(self, record_id: str) -> dict[str, Any]:
        return self._store_of(record_id).get(record_id).public()

    def update(self, record_id: str, *, actor: str, expected_version: int, reason: str, **changes: Any) -> dict[str, Any]:
        self._check_write(actor)
        return self._store_of(record_id).update(record_id, actor=actor, expected_version=expected_version,
                                                reason=reason, **changes).public()

    def forget(self, record_id: str, *, actor: str) -> dict[str, Any]:
        self._check_write(actor)
        return self._store_of(record_id).forget(record_id, actor=actor)

    def link(self, source_id: str, target_id: str, relation: str, *, actor: str, reason: str = "") -> dict[str, Any]:
        self._check_write(actor)
        store = self._store_of(source_id)
        if self._store_of(target_id) is not store:
            raise MemoryValidationError("a project record and a preference for every project cannot be linked")
        return store.link(source_id, target_id, relation, actor=actor, reason=reason)

    def explain(self, record_id: str) -> dict[str, Any]:
        return self._store_of(record_id).explain(record_id)

    def status(self) -> dict[str, Any]:
        stores = {"workspace": self.workspace.counts()}
        if self.user is not None:
            stores["user"] = self.user.counts()
        return {"paused": get_memory_paused(), "processing_allowed": get_memory_processing_allowed(),
                "listening": listening(),
                "last_processed": self.workspace.last_processed(), "stores": stores}

    def prompt_block(self, text: str, count_tokens: Callable[[str], int], session: str = "",
                     shown_before: str = "") -> str:
        """What a request that says ``text`` gets from memory.

        ``session`` is the conversation it is for (its own recap is not shown back to it) and
        ``shown_before`` the text that conversation already holds.
        """
        return self._block(lambda: relevant(self._stores(), text, session=session), count_tokens, shown_before)

    def person_block(self, count_tokens: Callable[[str], int], shown_before: str, *, corrections: bool = False) -> str:
        """Only how the person works, less what ``shown_before`` holds: for a conversation that goes on.

        ``corrections`` keeps to the lines it has shown already: the ones that read otherwise now or hold no more.
        """
        return self._block(lambda: confirmed(self._stores()), count_tokens, shown_before, corrections=corrections)

    def _block(self, pick: Callable[[], list[Pick]], count_tokens: Callable[[str], int], shown_before: str, *,
               corrections: bool = False) -> str:
        """The page and the databases lie apart, so one that cannot be read costs only itself."""
        self.problem = ""
        lines: list[Line] = []
        picks: list[Pick] = []
        told = shown(shown_before)
        holding = {line_id for line_id, holds in told.items() if holds}
        try:
            lines = self.page.lines() if self.page is not None else []
        except MemoryStoreError as error:
            self.problem = str(error)
            holding = {line_id for line_id in holding if _is_record(line_id)}
        try:
            picks = pick()
        except MemoryForeignError:
            # It is out of its place now: asked again, the store answers.
            raise
        except MemoryStoreError as error:
            self.problem = str(error)
        holding -= {line.id for line in lines} | {found.record.id for found in picks}
        if corrections:
            lines = [line for line in lines if line.id in told]
            picks = [found for found in picks if found.record.id in told]
        return render_block(lines, picks, count_tokens, shown_before,
                            taken_back={line_id for line_id in holding if not self._still_holds(line_id)})

    def _still_holds(self, line_id: str) -> bool:
        """Whether a preference shown earlier is only past the newest few now; a line of the page never is."""
        if not _is_record(line_id):
            return False
        try:
            return self._store_of(line_id).get(line_id).status == "active"
        except MemoryNotFound:
            return False
        except MemoryStoreError:
            # Not known: nothing is said about it.
            return True

    def preferences(self) -> list[str]:
        """The person's active preferences, newest first; only the person can set one (the store enforces it)."""
        return [record.content for store in self._stores()
                for record in store.list(statuses=("active",), kinds=("preference",), limit=MAX_PREFERENCES)]

    def _stores(self) -> list[MemoryStore]:
        return [self.workspace] + ([self.user] if self.user is not None else [])

    def _scope(self, scope: str) -> MemoryStore:
        if scope not in SCOPES:
            raise MemoryValidationError(f"scope must be one of {', '.join(SCOPES)}")
        if scope == "user":
            if self.user is None:
                raise MemoryPermissionError("this caller works with its workspace's memory only")
            return self.user
        return self.workspace

    def _store_of(self, record_id: str) -> MemoryStore:
        record_id = str(record_id)
        if record_id.startswith(USER_PREFIX) and self.user is not None:
            return self.user
        if record_id.startswith(WORKSPACE_PREFIX):
            return self.workspace
        # The same answer whether the record exists elsewhere or nowhere: an error is not a probe.
        raise MemoryNotFound(f"no record {record_id} in this memory")

    def _check_write(self, actor: str) -> None:
        if actor != PERSON and get_memory_paused():
            raise MemoryPermissionError("the person paused memory: nothing is written until they resume it "
                                        "(/memory resume)")


def _is_record(line_id: str) -> bool:
    return line_id.startswith((USER_PREFIX, WORKSPACE_PREFIX))
