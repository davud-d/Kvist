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
is known by the mark on its ``.kvist`` folder, which a rename does not change. The first change made
in a folder gives it a mark that no copy of it carries: a copy made later reads the lines of the
original until something is said in it, one made earlier has nothing to read. A folder that lost its
mark finds its page by its place on the disk.

Each file also keeps its last changes with the lines they took off (``log``), those made by hand in
``/memory`` too: any of them can be a mistake, and taking it back has to give the page as it was.
"""
from __future__ import annotations

import os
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
from kernel.sandbox.workspace_state import OWNED, StateKeyError, classify, folder_id, mark_anew
from kernel.session.durable_json import (
    JsonStorageCorruptError,
    JsonStorageError,
    create_json_object,
    exclusive_storage_lock,
    read_json_object,
    update_json_object,
    write_json_object,
)

EVERYWHERE_FILENAME = "page.json"
PROJECTS_FOLDER = "pages"
# rule: how to work; no: what they turned down and will again; name: their own word for a thing;
# knows: their experience, kept only as far as it changes how things are explained to them.
KNOWS = "knows"
KINDS = ("rule", "no", "name", KNOWS)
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
# Another line says it already, so the one it was to replace is off the page.
RETIRED = "retired"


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

    def rewords(self, line_id: str) -> bool:
        """Whether it gave a line other words: then the line's earlier self is what it removed."""
        return line_id in self.added and any(line.id == line_id for line in self.removed)

    def counts(self, here: Collection[str]) -> bool:
        """Whether taking it back would change a page that holds the lines ``here``."""
        return any(line_id in here for line_id in self.added) or bool(self.returns(here, ()))

    def returns(self, here: Collection[str], taken_off: Collection[str]) -> list[Line]:
        """What comes back to a page that holds ``here`` when the change is reversed and ``taken_off`` went with it.

        A line the change itself had put on (one it reworded, or a list too long for the page pushed off again) is not
        a line that was there before: only the earlier wording of one that stood until now comes back.
        """
        return [line for line in self.removed
                if line.id not in here and (line.id not in self.added or line.id in taken_off)]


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
        source read again. Said anew in a conversation, the same words count again. ``RETIRED`` comes
        with the line that went: "like everywhere again" ends an exception and adds nothing.
        ``change`` joins several calls into one change, taken back as one. ``apart_from`` are lines
        read from the same old message: they may rest on the same words and still be different wishes.
        """
        check(said, origin)
        moment = time.time() if at is None else at
        lines = self.lines()
        known = _known(said, lines)
        if known is None and origin == "meet":
            known = _read_before(said, lines, apart_from)
        old = next((line for line in lines if line.id == said.replaces), None)
        # A rule for every project outlives an exception made in one of them: there the two stand side by side.
        off = [old] if old is not None and old is not known and (said.everywhere or not old.everywhere) else []
        if known is not None:
            # "Everywhere now", or "no, only here" of the line it names: that line moves, with its history.
            moves = known.everywhere != said.everywhere and (said.everywhere or old is known)
            if not moves:
                again = self._said_again(known, session, moment)
                return (RETIRED, self.drop(off[0].id)) if off else (AGAIN, again)
            off = [known, *off]
        if origin == "meet" and content_hash(clean(said.quote)) in self.refused():
            return GONE, None
        line = Line(_new_id(said.everywhere), said.kind, clean(said.text), clean(said.quote), clean(said.when), origin,
                    moment, _with_session(known.sessions if known is not None else [], session))
        self._put(line, off, change or new_change())
        return (CHANGED if off else KEPT), line

    def edit(self, line_id: str, text: str) -> Line:
        """The person's own wording of a line; the words it rests on stay as they were said."""
        text = _checked_field(text, "line", MAX_TEXT, required=True)
        before = self.find(line_id)

        def reword(sheet: _Sheet) -> None:
            for line in sheet.lines:
                if line.id == line_id:
                    line.text = text
                    sheet.note(new_change(), added=[line_id], removed=[before])

        self._update(line_id, reword)
        return self.find(line_id)

    def drop(self, line_id: str) -> Line:
        """Take a line off; its words are not picked up again from an old source, and ``undo`` brings it back."""
        return self._take_off(line_id, new_change())

    def undo(self, line_id: str = "") -> TakenBack | None:
        """Take back the change that put ``line_id`` on the page, without an id the newest change of all.

        None when no change is left to take back. A line whose change is no longer known, or came
        with a whole list of others, simply goes off the page. Said once more, "undo" goes further
        back: it never brings back what it has just taken off.
        """
        sheets = self._sheets().values()
        here = {line.id for sheet in sheets for line in sheet.lines}
        changes = sorted((change for sheet in sheets for change in sheet.log if change.counts(here)),
                         key=lambda change: change.at, reverse=True)
        if not line_id:
            return self._reverse(changes[0].id) if changes else None
        line = self.find(line_id)
        change = next((change for change in changes if line_id in change.added and not change.rewords(line_id)), None)
        if change is None or len(change.added) > 1:
            return TakenBack([self._take_off(line.id)], [])
        return self._reverse(change.id)

    def refused(self) -> set[str]:
        """The keys (``content_hash``) of words the person took off the page or refused to have on it."""
        return {key for sheet in self._sheets().values() for key in sheet.gone}

    def refuse(self, quote: str) -> None:
        """The person said "not that" to a line offered from an old conversation: do not offer those words again."""
        self._update(EVERYWHERE_PREFIX, lambda sheet: sheet.gone.append(content_hash(clean(quote))))

    def _put(self, line: Line, off: list[Line], change: str) -> None:
        """Put a line on in the place of those in ``off``, which may lie in both files."""
        def put(sheet: _Sheet) -> None:
            replaced = sheet.without([one.id for one in off])
            sheet.refuse(replaced)
            crowded = [min(sheet.lines, key=lambda one: (len(one.sessions), one.said_at))] if len(sheet.lines) >= MAX_LINES else []
            sheet.without([one.id for one in crowded])
            sheet.allow([line])
            sheet.lines.append(line)
            sheet.note(change, added=[line.id], removed=[*replaced, *crowded])

        def take(sheet: _Sheet) -> None:
            replaced = sheet.without([one.id for one in off])
            sheet.refuse(replaced)
            sheet.note(change, removed=replaced)

        self._update(line.id, put)
        elsewhere = next((one for one in off if one.everywhere != line.everywhere), None)
        if elsewhere is not None:
            self._update(elsewhere.id, take)

    def _take_off(self, line_id: str, change: str = "") -> Line:
        line = self.find(line_id)

        def take(sheet: _Sheet) -> None:
            off = sheet.without([line_id])
            sheet.refuse(off)
            if change:
                sheet.note(change, removed=off)

        self._update(line_id, take)
        return line

    def _reverse(self, change_id: str) -> TakenBack:
        taken = TakenBack([], [])

        def reverse(sheet: _Sheet) -> None:
            change = next((change for change in sheet.log if change.id == change_id), None)
            if change is None:
                # Another window took it back in the meantime.
                return
            sheet.log.remove(change)
            off = sheet.without(change.added)
            back = change.returns({line.id for line in sheet.lines}, {line.id for line in off})
            returned = {line.id for line in back}
            gone = [line for line in off if line.id not in returned]
            # A whole list taken back was a reading they did not want, not words they turned down.
            if len(change.added) == 1:
                sheet.refuse(gone)
            sheet.allow(back)
            sheet.lines += back
            # Other words given to a line that is gone are nothing to take back.
            sheet.log = [entry for entry in sheet.log if not any(entry.rewords(line.id) for line in gone)]
            taken.off.extend(gone)
            taken.back.extend(back)

        for prefix, sheet in self._sheets().items():
            if any(change.id == change_id for change in sheet.log):
                self._update(prefix, reverse)
        if not taken.off and not taken.back:
            raise MemoryNotFound("this change of the page is taken back already")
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
            return {PROJECT_PREFIX: _sheet(self._project()), EVERYWHERE_PREFIX: _sheet(_read(self._file(EVERYWHERE_PREFIX)))}

    def _file(self, line_id: str) -> Path:
        if line_id.startswith(EVERYWHERE_PREFIX):
            return config_sibling(EVERYWHERE_FILENAME)[0]
        by_name = _project_file(folder_id(self.workspace))
        if classify(self.workspace) == OWNED:
            return by_name
        # The mark is gone while a window is open (git clean): the page goes on in the file it has.
        return _earlier_page(self.workspace) or by_name

    def _update(self, line_id: str, change: Callable[[_Sheet], None]) -> None:
        """Change the file that holds ids like ``line_id``."""
        everywhere = line_id.startswith(EVERYWHERE_PREFIX)

        def update(document: dict[str, Any]) -> dict[str, Any]:
            sheet = _sheet(document)
            change(sheet)
            return {"version": 1, **({} if everywhere else _place(self.workspace)),
                    "lines": [asdict(line) for line in sheet.lines], "gone": sheet.gone[-_KEPT_GONE:],
                    "log": [asdict(entry) for entry in sheet.log[-_KEPT_CHANGES:]]}

        with _storage_errors():
            if not everywhere:
                self._make_own()
            update_json_object(self._file(line_id), update, boundary=_boundary(), empty_as_missing=True)

    def _project(self) -> dict[str, Any]:
        """What is filed under this folder's mark; for a copy that is the page of the original."""
        path, place = self._file(PROJECT_PREFIX), _place(self.workspace)
        if (path, place["folder"]) in _SETTLED:
            return _read(path)
        document = _read(path)
        # At once, not with the next line said: until then the folder may be renamed, copied or cleaned.
        try:
            if not document:
                earlier = _earlier_page(self.workspace)
                document = _read(earlier) if earlier is not None else {}
                if document:
                    create_json_object(path, document, boundary=_boundary())
            elif not _stands_at(document, place) and _is_of(document, self.workspace):
                update_json_object(path, lambda current: {**current, **place}, boundary=_boundary())
        except (JsonStorageError, OSError):
            # Reading asks for no room on the disk: it is filed at the next look.
            return document
        _SETTLED.add((path, place["folder"]))
        return _read(path) or document

    def _make_own(self) -> None:
        """Before a change: a page of this very folder, under a mark that no other folder carries."""
        if self._has_own():
            return
        with exclusive_storage_lock(_project_file("marks"), boundary=_boundary()):
            # Another window may have done it meanwhile.
            if not self._has_own():
                page = {"version": 1, **self._project(), **_place(self.workspace)}
                mark_anew(self.workspace, lambda mark: write_json_object(_project_file(mark), page, boundary=_boundary()))

    def _has_own(self) -> bool:
        document = self._project()
        return bool(document) and _is_of(document, self.workspace)


# (a project's file, its folder) this process has looked after: a page looked for under an earlier mark (most projects
# never had one), or told where its folder is now.
_SETTLED: set[tuple[Path, str]] = set()


def _earlier_page(workspace: Path) -> Path | None:
    """The page of this very folder under a mark it has lost: ``git clean`` took it, or a pull brought another."""
    place, found = _place(workspace), []
    for path in _project_file("").parent.glob("*.json"):
        try:
            document = _read(path)
        except JsonStorageCorruptError:
            # Some other project's damaged file says nothing about this one.
            continue
        # By its place alone it could be another project's, moved away from here since.
        if place["inode"] is not None and _stands_at(document, place):
            found.append(path)
    return max(found, key=lambda path: path.stat().st_mtime, default=None)


def _place(workspace: Path) -> dict[str, Any]:
    """Where a project's folder is, as its file remembers it: a rename changes the first, a copy or a move the second."""
    info = _stat(workspace)
    return {"folder": os.path.realpath(workspace), "inode": info.st_ino or None if info is not None else None}


def _stands_at(document: dict[str, Any], place: dict[str, Any]) -> bool:
    return all(document.get(key) == value for key, value in place.items())


def _is_of(document: dict[str, Any], workspace: Path) -> bool:
    """Whether a project's file was written in this very folder, renamed since or not, and not in one it is a copy of."""
    folder, inode = document.get("folder"), document.get("inode")
    if inode is not None and inode != _place(workspace)["inode"]:
        return False
    there, here = _stat(folder if isinstance(folder, str) else ""), _stat(workspace)
    if there is None or here is None or os.path.samestat(there, here):
        return True
    # Another folder stands at the old place. It is the original when it has the mark and the number too (they are
    # counted on each disk anew), or when the version that wrote the file kept no number.
    return folder_id(folder) != folder_id(workspace) or inode not in (None, there.st_ino)


def _stat(folder: str | Path) -> os.stat_result | None:
    try:
        return os.stat(folder)
    except OSError:
        return None


def _read(path: Path) -> dict[str, Any]:
    return read_json_object(path, boundary=_boundary(), empty_as_missing=True)


def _boundary() -> Path:
    return config_sibling(EVERYWHERE_FILENAME)[1]


def _project_file(mark: str) -> Path:
    return config_sibling(EVERYWHERE_FILENAME)[0].parent / PROJECTS_FOLDER / f"{mark}.json"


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


def _known(said: Said, lines: list[Line]) -> Line | None:
    """The line that says this already: the one named, or one with the same text."""
    named = next((line for line in lines if line.id == said.same_as), None)
    text = normalized(clean(said.text))
    return named or next((line for line in lines if normalized(line.text) == text), None)


def _read_before(said: Said, lines: list[Line], apart_from: Collection[str]) -> Line | None:
    """The line an old conversation gave already: the same words are the same wish there, however it is put this time.

    Not so for words said anew: "больше так не делай" may be about another thing each time.
    """
    quote = normalized(clean(said.quote))
    return next((line for line in lines if normalized(line.quote) == quote and line.id not in apart_from), None)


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
