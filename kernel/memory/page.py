# -*- coding: utf-8 -*-
"""How this person works, in their own words: the short page every conversation starts with.

A line is here because the person said it in a conversation (``told``), agreed to it on the
acquaintance list (``meet``) or typed it in ``/memory`` (``typed``). Beside the line a later
conversation reads stand the words it rests on, copied from the person's message, so a wrong
reading can be seen for what it is and taken back.

It is a page of wishes, never of rights. Nothing that decides about permissions reads it: auto
mode's classifier is given only the preferences the person confirmed one by one.

One JSON file holds this project's lines (``.kvist/memory/page.json``), one beside
``config.json`` holds the lines for every project. The project's file counts only while it is the
one Kvist wrote (``workspace_trust``): ``git pull`` can replace any file of the folder, ignored
ones too, and a planted line would speak in the person's name.
"""
from __future__ import annotations

import json
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from kernel.config.user_config import config_sibling
from kernel.memory import privacy
from kernel.memory.errors import MemoryNotFound, MemoryStorageError, MemoryValidationError
from kernel.memory.text import content_hash, normalized
from kernel.sandbox import workspace_trust
from kernel.sandbox.redaction import quote_outside_text
from kernel.sandbox.workspace_trust import PAGE_RELATIVE_PATH
from kernel.session.durable_json import JsonStorageError, read_json_object, update_json_object

EVERYWHERE_FILENAME = "page.json"
# rule: how to work; no: what they turned down and will again; name: their own word for a thing.
KINDS = ("rule", "no", "name")
ORIGINS = ("told", "meet", "typed")
PROJECT_PREFIX = "w_"
EVERYWHERE_PREFIX = "e_"
MAX_TEXT = 240
MAX_WHEN = 160
MAX_QUOTE = 300
# Past this many lines the page stops being one; the line said once, the longest ago, makes room.
MAX_LINES = 200
# How many conversations a line remembers having been said in, and how many removed quotes are kept.
_KEPT_SESSIONS = 50
_KEPT_GONE = 500

# What became of a thing said.
KEPT = "kept"
AGAIN = "again"
CHANGED = "changed"
GONE = "gone"


@dataclass(slots=True)
class Said:
    """One thing the person said about how they want the work done, before it has a place on the page."""

    kind: str
    text: str
    quote: str
    when: str = ""
    everywhere: bool = False
    # A line of the page that says this already, and one this replaces.
    same_as: str = ""
    replaces: str = ""


@dataclass(slots=True)
class Line:
    id: str
    kind: str
    text: str
    quote: str
    when: str
    origin: str
    said_at: float
    sessions: list[str]

    @property
    def everywhere(self) -> bool:
        return self.id.startswith(EVERYWHERE_PREFIX)

    def public(self) -> dict[str, Any]:
        return {**asdict(self), "everywhere": self.everywhere}


class Page:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    # --- reading --------------------------------------------------------

    def lines(self) -> list[Line]:
        """Every line, the most often said first; a project file Kvist did not write holds none."""
        found = _lines_of(self._project_document()) + _lines_of(self._everywhere_document())
        return sorted(found, key=lambda line: (len(line.sessions), line.said_at), reverse=True)

    def find(self, line_id: str) -> Line:
        for line in self.lines():
            if line.id == line_id:
                return line
        raise MemoryNotFound(f"no line {line_id} on this page")

    # --- writing --------------------------------------------------------

    def keep(self, said: Said, *, origin: str, session: str = "", at: float | None = None) -> tuple[str, Line | None]:
        """Give a thing said its place: a new line, one more time on a known one, or a changed one.

        ``GONE`` with no line: the person removed exactly these words before and this is an old
        source read again. Said anew in a conversation, the same words count again.
        """
        check(said, origin)
        moment = time.time() if at is None else at
        known = self._known(said)
        if known is not None and known.id != said.replaces:
            return AGAIN, self._said_again(known, session, moment)
        line = Line(_new_id(said.everywhere), said.kind, clean(said.text), clean(said.quote), clean(said.when),
                    origin, moment, [session] if session else [])
        quote_key = content_hash(line.quote)
        refused = False

        def change(document: dict[str, Any]) -> dict[str, Any]:
            nonlocal refused
            gone = _gone_of(document)
            if origin == "meet" and quote_key in gone:
                refused = True
                return document
            lines = _room_for_one(_lines_of(document))
            return _document([*lines, line], [key for key in gone if key != quote_key])

        self._update(line.id, change)
        if refused:
            return GONE, None
        if said.replaces:
            self._take_out(said.replaces)
            return CHANGED, line
        return KEPT, line

    def edit(self, line_id: str, text: str) -> Line:
        """The person's own wording of a line; the words it rests on stay as they were said."""
        text = _checked_field(text, "line", MAX_TEXT, required=True)
        return self._change_line(line_id, lambda line: setattr(line, "text", text))

    def drop(self, line_id: str) -> Line:
        """Take a line off for good; its words are not picked up again from the same old source."""
        line = self.find(line_id)
        self._take_out(line_id, remember=content_hash(line.quote))
        return line

    def refused(self) -> set[str]:
        """The keys (``content_hash``) of words the person took off the page or refused to have on it."""
        return {*_gone_of(self._project_document()), *_gone_of(self._everywhere_document())}

    def refuse(self, quote: str) -> None:
        """The person said "not that" to a line offered from an old conversation: do not offer those words again."""
        key = content_hash(clean(quote))
        self._update(EVERYWHERE_PREFIX, lambda document: _document(_lines_of(document), [*_gone_of(document), key]))

    def _known(self, said: Said) -> Line | None:
        """The line that says this already: the one named, or one with the same text or the same words."""
        lines = self.lines()
        if said.same_as:
            named = next((line for line in lines if line.id == said.same_as), None)
            if named is not None:
                return named
        text, quote = normalized(clean(said.text)), normalized(clean(said.quote))
        return next((line for line in lines if text == normalized(line.text) or quote == normalized(line.quote)), None)

    def _said_again(self, line: Line, session: str, moment: float) -> Line:
        def note(found: Line) -> None:
            if session and session not in found.sessions:
                found.sessions = [*found.sessions, session][-_KEPT_SESSIONS:]
            found.said_at = max(found.said_at, moment)

        return self._change_line(line.id, note)

    def _change_line(self, line_id: str, change: Callable[[Line], None]) -> Line:
        changed: list[Line] = []

        def update(document: dict[str, Any]) -> dict[str, Any]:
            lines = _lines_of(document)
            for line in lines:
                if line.id == line_id:
                    change(line)
                    changed.append(line)
            return _document(lines, _gone_of(document))

        self._update(line_id, update)
        if not changed:
            raise MemoryNotFound(f"no line {line_id} on this page")
        return changed[0]

    def _take_out(self, line_id: str, *, remember: str = "") -> None:
        def update(document: dict[str, Any]) -> dict[str, Any]:
            gone = _gone_of(document)
            return _document([line for line in _lines_of(document) if line.id != line_id],
                             [*gone, remember] if remember else gone)

        self._update(line_id, update)

    # --- storage --------------------------------------------------------

    def _project_document(self) -> dict[str, Any]:
        with _storage_errors():
            inspection = workspace_trust.inspect(self.workspace, PAGE_RELATIVE_PATH)
            return json.loads(inspection.raw) if inspection.status == workspace_trust.TRUSTED else {}

    def _everywhere_document(self) -> dict[str, Any]:
        path, boundary = config_sibling(EVERYWHERE_FILENAME)
        with _storage_errors():
            return read_json_object(path, boundary=boundary, empty_as_missing=True)

    def _update(self, line_id: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        with _storage_errors():
            if line_id.startswith(EVERYWHERE_PREFIX):
                path, boundary = config_sibling(EVERYWHERE_FILENAME)
                update_json_object(path, change, boundary=boundary, empty_as_missing=True)
            else:
                workspace_trust.update_trusted_json(self.workspace, PAGE_RELATIVE_PATH, change)


def prompt_line(line: Line) -> str:
    """A line as a request carries it: when it was said, how often, for what, and the words themselves."""
    facts = [f"said {time.strftime('%Y-%m-%d', time.localtime(line.said_at))}"]
    if len(line.sessions) > 1:
        facts.append(f"in {len(line.sessions)} conversations")
    if line.when:
        facts.append(f"for: {line.when}")
    words = f" — «{line.quote}»" if normalized(line.quote) != normalized(line.text) else ""
    return "- " + quote_outside_text(f"({'; '.join(facts)}) {line.text}{words}")


def check(said: Said, origin: str) -> None:
    """Refuse a thing said that may not stand on the page: no words, too long, a secret or personal data."""
    if said.kind not in KINDS:
        raise MemoryValidationError(f"kind must be one of {', '.join(KINDS)}")
    if origin not in ORIGINS:
        raise MemoryValidationError(f"origin must be one of {', '.join(ORIGINS)}")
    _checked_field(said.text, "line", MAX_TEXT, required=True)
    _checked_field(said.quote, "quote", MAX_QUOTE, required=True)
    _checked_field(said.when, "situation", MAX_WHEN, required=False)


def _checked_field(text: str, field: str, limit: int, *, required: bool) -> str:
    text = clean(text)
    if required and not text:
        raise MemoryValidationError(f"a {field} needs words")
    if len(text) > limit:
        raise MemoryValidationError(f"a {field} is at most {limit} characters")
    privacy.check_text(text, field)
    return text


def clean(text: str) -> str:
    """One line without control and invisible characters: hidden text must not ride along in a remembered one."""
    visible = "".join(char if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf") else ""
                      for char in str(text or ""))
    return " ".join(visible.split())


def _new_id(everywhere: bool) -> str:
    return f"{EVERYWHERE_PREFIX if everywhere else PROJECT_PREFIX}{uuid.uuid4().hex[:8]}"


def _room_for_one(lines: list[Line]) -> list[Line]:
    if len(lines) < MAX_LINES:
        return lines
    weakest = min(lines, key=lambda line: (len(line.sessions), line.said_at))
    return [line for line in lines if line is not weakest]


def _document(lines: list[Line], gone: list[str]) -> dict[str, Any]:
    return {"version": 1, "lines": [asdict(line) for line in lines], "gone": gone[-_KEPT_GONE:]}


def _gone_of(document: dict[str, Any]) -> list[str]:
    gone = document.get("gone")
    return [key for key in gone if isinstance(key, str)] if isinstance(gone, list) else []


def _lines_of(document: dict[str, Any]) -> list[Line]:
    """The document's lines; one damaged by hand costs only itself."""
    rows = document.get("lines")
    found = []
    for row in rows if isinstance(rows, list) else []:
        try:
            line = Line(**row)
            sessions = [name for name in line.sessions if isinstance(name, str)]
        except TypeError:
            continue
        texts = (line.id, line.text, line.quote, line.when)
        if line.kind in KINDS and all(isinstance(text, str) for text in texts) and isinstance(line.said_at, (int, float)):
            line.sessions = sessions
            found.append(line)
    return found


@contextmanager
def _storage_errors() -> Iterator[None]:
    try:
        yield
    except workspace_trust.UntrustedFileError as error:
        raise MemoryStorageError(str(error)) from None
    except (JsonStorageError, OSError, ValueError) as error:
        raise MemoryStorageError(f"the page of how you work cannot be used: {error}") from None
