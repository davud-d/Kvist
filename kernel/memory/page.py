# -*- coding: utf-8 -*-
"""How this person works, in their own words: the short page every conversation starts with.

A line is here because the person said it in a conversation (``told``) or agreed to it on the
acquaintance list (``meet``). Beside the line a later conversation reads stand the words it rests
on, copied from the person's message, so a wrong reading can be seen for what it is and taken back.

It is a page of wishes, never of rights. Nothing that decides about permissions reads it: auto
mode's classifier is given only the preferences the person confirmed one by one.

The page lies in the config folder, never in the project: a file there can come with ``git pull``
and would speak in the person's name. What holds everywhere is in ``page.json``; each project has a
file of its own in ``pages/``, so no wrong filter can show one project's lines to another. A project
is known by the mark on its ``.kvist`` folder, which a rename does not change.

Each file also keeps its last changes with the lines they took off (``log``). A change the person
did not make themselves can be a mistake, and taking it back has to give the page as it was.
"""
from __future__ import annotations

import time
import unicodedata
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from kernel.config.user_config import config_sibling
from kernel.memory import privacy
from kernel.memory.errors import MemoryNotFound, MemoryStorageError, MemoryValidationError
from kernel.memory.text import content_hash, normalized
from kernel.sandbox.redaction import quote_outside_text
from kernel.sandbox.workspace_state import StateKeyError, folder_id
from kernel.session.durable_json import JsonStorageError, read_json_object, update_json_object

EVERYWHERE_FILENAME = "page.json"
PROJECTS_FOLDER = "pages"
# rule: how to work; no: what they turned down and will again; name: their own word for a thing.
KINDS = ("rule", "no", "name")
ORIGINS = ("told", "meet")
PROJECT_PREFIX = "w_"
EVERYWHERE_PREFIX = "e_"
MAX_TEXT = 240
MAX_WHEN = 160
MAX_QUOTE = 300
# Past this many lines a file stops being a page; the line said once, the longest ago, makes room.
MAX_LINES = 200
# How many conversations a line remembers having been said in, how many refused quotes and changes are kept.
_KEPT_SESSIONS = 50
_KEPT_GONE = 500
_KEPT_CHANGES = 20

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


@dataclass(slots=True)
class TakenBack:
    """A change that was undone: the lines it had put on the page, now off it, and those that are back."""

    off: list[Line]
    back: list[Line]


@dataclass(slots=True)
class _Change:
    """What one change did to one file. A change over both files has the same id in each."""

    id: str
    at: float
    added: list[str]
    removed: list[Line]


@dataclass(slots=True)
class _Sheet:
    """One file of the page."""

    lines: list[Line] = field(default_factory=list)
    # Hashes of quotes the person took off the page or refused to have on it.
    gone: list[str] = field(default_factory=list)
    log: list[_Change] = field(default_factory=list)

    def without(self, line_ids: Collection[str]) -> list[Line]:
        """Take the lines off and return them."""
        off = [line for line in self.lines if line.id in line_ids]
        self.lines = [line for line in self.lines if line.id not in line_ids]
        return off

    def refuse(self, lines: list[Line]) -> None:
        self.gone += [content_hash(line.quote) for line in lines]

    def allow(self, lines: list[Line]) -> None:
        allowed = {content_hash(line.quote) for line in lines}
        self.gone = [key for key in self.gone if key not in allowed]

    def note(self, change: str, *, added: Collection[str] = (), removed: Collection[Line] = ()) -> None:
        """Write a change down; what belongs to the same one is written into it."""
        entry = next((entry for entry in self.log if entry.id == change), None)
        if entry is None:
            entry = _Change(change, time.time(), [], [])
            self.log.append(entry)
        entry.added += added
        entry.removed += removed


class Page:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    # --- reading --------------------------------------------------------

    def lines(self) -> list[Line]:
        """Every line that holds in this project, the most often said first."""
        found = [line for sheet in self._sheets().values() for line in sheet.lines]
        return sorted(found, key=lambda line: (len(line.sessions), line.said_at), reverse=True)

    def find(self, line_id: str) -> Line:
        for line in self.lines():
            if line.id == line_id:
                return line
        raise MemoryNotFound(f"no line {line_id} on this page")

    # --- writing --------------------------------------------------------

    def keep(self, said: Said, *, origin: str, session: str = "", at: float | None = None, change: str = "",
             apart_from: Collection[str] = ()) -> tuple[str, Line | None]:
        """Give a thing said its place: a new line, one more time on a known one, or a changed one.

        ``GONE`` with no line: the person removed exactly these words before and this is an old
        source read again. Said anew in a conversation, the same words count again.
        ``change`` joins several calls into one change, taken back as one. ``apart_from`` are lines
        read from the same message: they may rest on the same words and still be different wishes.
        """
        check(said, origin)
        moment = time.time() if at is None else at
        lines = self.lines()
        known = _known(said, lines, apart_from)
        # Said of one project before and of all of them now: the line moves, with its history.
        moves = known is not None and said.everywhere and not known.everywhere
        if known is not None and not moves:
            return AGAIN, self._said_again(known, session, moment)
        if origin == "meet" and content_hash(clean(said.quote)) in self.refused():
            return GONE, None
        old = known if moves else next((line for line in lines if line.id == said.replaces), None)
        # A rule for every project outlives an exception made in one of them: there the two stand side by side.
        off = old if old is not None and (said.everywhere or not old.everywhere) else None
        line = Line(_new_id(said.everywhere), said.kind, clean(said.text), clean(said.quote), clean(said.when), origin,
                    moment, _with_session(known.sessions if moves else [], session))
        self._put(line, off, change or new_change())
        return (CHANGED if off is not None else KEPT), line

    def edit(self, line_id: str, text: str) -> Line:
        """The person's own wording of a line; the words it rests on stay as they were said."""
        text = _checked_field(text, "line", MAX_TEXT, required=True)
        return self._change_line(line_id, lambda line: setattr(line, "text", text))

    def drop(self, line_id: str) -> Line:
        """The person took a line off themselves: it is not kept for ``undo``, nor picked up again from an old source."""
        line = self.find(line_id)

        def forget(sheet: _Sheet) -> None:
            sheet.refuse(sheet.without([line_id]))
            for change in sheet.log:
                if line_id in change.added:
                    change.added.remove(line_id)
                    # What this line had replaced is an earlier wording of what they are forgetting.
                    change.removed = change.removed if change.added else []
            sheet.log = [change for change in sheet.log if change.added or change.removed]

        self._update(line_id, forget)
        return line

    def withdraw(self, line_id: str) -> Line:
        """The person said a line no longer holds; heard wrong, ``undo`` brings it back."""
        line = self.find(line_id)

        def take(sheet: _Sheet) -> None:
            off = sheet.without([line_id])
            sheet.refuse(off)
            sheet.note(new_change(), removed=off)

        self._update(line_id, take)
        return line

    def undo(self, line_id: str = "") -> TakenBack | None:
        """Take back the change that put ``line_id`` on the page, without an id the newest change of all.

        None when no change is left to take back. A line whose change is no longer known, or came
        with a whole list of others, simply goes off the page.
        """
        changes = sorted((change for sheet in self._sheets().values() for change in sheet.log),
                         key=lambda change: change.at, reverse=True)
        if not line_id:
            return self._reverse(changes[0].id) if changes else None
        line = self.find(line_id)
        change = next((change for change in changes if line_id in change.added), None)
        if change is None or len(change.added) > 1:
            return TakenBack([self.drop(line.id)], [])
        return self._reverse(change.id)

    def refused(self) -> set[str]:
        """The keys (``content_hash``) of words the person took off the page or refused to have on it."""
        return {key for sheet in self._sheets().values() for key in sheet.gone}

    def refuse(self, quote: str) -> None:
        """The person said "not that" to a line offered from an old conversation: do not offer those words again."""
        self._update(EVERYWHERE_PREFIX, lambda sheet: sheet.gone.append(content_hash(clean(quote))))

    def _put(self, line: Line, off: Line | None, change: str) -> None:
        def put(sheet: _Sheet) -> None:
            replaced = sheet.without([off.id] if off is not None else [])
            sheet.refuse(replaced)
            crowded = [min(sheet.lines, key=lambda one: (len(one.sessions), one.said_at))] if len(sheet.lines) >= MAX_LINES else []
            sheet.without([one.id for one in crowded])
            sheet.allow([line])
            sheet.lines.append(line)
            sheet.note(change, added=[line.id], removed=[*replaced, *crowded])

        self._update(line.id, put)
        if off is not None and off.everywhere != line.everywhere:
            def take(sheet: _Sheet) -> None:
                replaced = sheet.without([off.id])
                sheet.refuse(replaced)
                sheet.note(change, removed=replaced)

            self._update(off.id, take)

    def _reverse(self, change_id: str) -> TakenBack:
        taken = TakenBack([], [])

        def reverse(sheet: _Sheet) -> None:
            change = next(change for change in sheet.log if change.id == change_id)
            sheet.log.remove(change)
            off = sheet.without(change.added)
            # A whole list taken back was a reading they did not want, not words they turned down.
            if len(change.added) == 1:
                sheet.refuse(off)
            here = {line.id for line in sheet.lines}
            back = [line for line in change.removed if line.id not in here]
            sheet.allow(back)
            sheet.lines += back
            taken.off.extend(off)
            taken.back.extend(back)

        for prefix, sheet in self._sheets().items():
            if any(change.id == change_id for change in sheet.log):
                self._update(prefix, reverse)
        return taken

    def _said_again(self, line: Line, session: str, moment: float) -> Line:
        def note(found: Line) -> None:
            found.sessions = _with_session(found.sessions, session)
            found.said_at = max(found.said_at, moment)

        return self._change_line(line.id, note)

    def _change_line(self, line_id: str, change: Callable[[Line], None]) -> Line:
        changed: list[Line] = []

        def update(sheet: _Sheet) -> None:
            for line in sheet.lines:
                if line.id == line_id:
                    change(line)
                    changed.append(line)

        self._update(line_id, update)
        if not changed:
            raise MemoryNotFound(f"no line {line_id} on this page")
        return changed[0]

    # --- storage --------------------------------------------------------

    def _sheets(self) -> dict[str, _Sheet]:
        """The page's two files by the prefix of the ids they hold."""
        with _storage_errors():
            return {prefix: _sheet(read_json_object(path, boundary=boundary, empty_as_missing=True))
                    for prefix in (PROJECT_PREFIX, EVERYWHERE_PREFIX) for path, boundary in [self._file(prefix)]}

    def _file(self, line_id: str) -> tuple[Path, Path]:
        path, boundary = config_sibling(EVERYWHERE_FILENAME)
        if line_id.startswith(EVERYWHERE_PREFIX):
            return path, boundary
        return path.parent / PROJECTS_FOLDER / f"{folder_id(self.workspace)}.json", boundary

    def _update(self, line_id: str, change: Callable[[_Sheet], None]) -> None:
        """Change the file that holds ids like ``line_id``."""
        def update(document: dict[str, Any]) -> dict[str, Any]:
            sheet = _sheet(document)
            change(sheet)
            # The folder is for the person who opens the file to see which project it is about.
            about = {} if line_id.startswith(EVERYWHERE_PREFIX) else {"folder": str(self.workspace)}
            return {"version": 1, **about, "lines": [asdict(line) for line in sheet.lines],
                    "gone": sheet.gone[-_KEPT_GONE:], "log": [asdict(entry) for entry in sheet.log[-_KEPT_CHANGES:]]}

        with _storage_errors():
            path, boundary = self._file(line_id)
            update_json_object(path, update, boundary=boundary, empty_as_missing=True)


def new_change() -> str:
    return f"c_{uuid.uuid4().hex[:8]}"


def prompt_line(line: Line, *, words: bool = True) -> str:
    """A line as a request carries it: its id, when and how often it was said, where it holds, and the words themselves."""
    facts = [f"said {time.strftime('%Y-%m-%d', time.localtime(line.said_at))}"]
    if len(line.sessions) > 1:
        facts.append(f"in {len(line.sessions)} conversations")
    if not line.everywhere:
        facts.append("this project")
    if line.when:
        facts.append(f"for: {line.when}")
    quote = f" — «{line.quote}»" if words and normalized(line.quote) != normalized(line.text) else ""
    return f"- {line.id} " + quote_outside_text(f"({'; '.join(facts)}) {line.text}{quote}")


def check(said: Said, origin: str) -> None:
    """Refuse a thing said that may not stand on the page: no words, too long, a secret or personal data."""
    if said.kind not in KINDS:
        raise MemoryValidationError(f"kind must be one of {', '.join(KINDS)}")
    if origin not in ORIGINS:
        raise MemoryValidationError(f"origin must be one of {', '.join(ORIGINS)}")
    _checked_field(said.text, "line", MAX_TEXT, required=True)
    _checked_field(said.quote, "quote", MAX_QUOTE, required=True)
    _checked_field(said.when, "situation", MAX_WHEN, required=False)


def _checked_field(text: str, field_name: str, limit: int, *, required: bool) -> str:
    text = clean(text)
    if required and not text:
        raise MemoryValidationError(f"a {field_name} needs words")
    if len(text) > limit:
        raise MemoryValidationError(f"a {field_name} is at most {limit} characters")
    privacy.check_text(text, field_name)
    return text


def clean(text: str) -> str:
    """One line without control and invisible characters: hidden text must not ride along in a remembered one."""
    visible = "".join(char if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf") else ""
                      for char in str(text or ""))
    return " ".join(visible.split())


def _known(said: Said, lines: list[Line], apart_from: Collection[str]) -> Line | None:
    """The line that says this already: the one named, or one with the same text or the same words."""
    named = next((line for line in lines if line.id == said.same_as), None)
    if named is not None:
        return named
    text, quote = normalized(clean(said.text)), normalized(clean(said.quote))
    for line in lines:
        if normalized(line.text) == text:
            return line
        if normalized(line.quote) == quote and line.id != said.replaces and line.id not in apart_from:
            return line
    return None


def _with_session(sessions: list[str], session: str) -> list[str]:
    if not session or session in sessions:
        return sessions
    return [*sessions, session][-_KEPT_SESSIONS:]


def _new_id(everywhere: bool) -> str:
    return f"{EVERYWHERE_PREFIX if everywhere else PROJECT_PREFIX}{uuid.uuid4().hex[:8]}"


def _sheet(document: dict[str, Any]) -> _Sheet:
    gone = document.get("gone")
    return _Sheet(_lines_of(document.get("lines")),
                  [key for key in gone if isinstance(key, str)] if isinstance(gone, list) else [],
                  _changes_of(document.get("log")))


def _lines_of(rows: Any) -> list[Line]:
    """The lines among ``rows``; one damaged by hand costs only itself."""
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


def _changes_of(rows: Any) -> list[_Change]:
    found = []
    for row in rows if isinstance(rows, list) else []:
        try:
            change = _Change(**row)
            added = [line_id for line_id in change.added if isinstance(line_id, str)]
        except TypeError:
            continue
        if isinstance(change.id, str) and isinstance(change.at, (int, float)):
            found.append(_Change(change.id, change.at, added, _lines_of(change.removed)))
    return found


@contextmanager
def _storage_errors() -> Iterator[None]:
    try:
        yield
    except (JsonStorageError, StateKeyError, OSError, ValueError) as error:
        raise MemoryStorageError(f"the page of how you work cannot be used: {error}") from None
