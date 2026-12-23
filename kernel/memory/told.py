# -*- coding: utf-8 -*-
"""Said once: what a person's message says about how they want to work goes on their page at once.

Each message the person types is read by the fast model beside the turn it starts, so the next
conversation knows a rule even when this one is closed a minute later. The model only proposes;
the runtime keeps a line when the words it claims to rest on stand in what the person typed, and
the person sees every line appear and can take it back.

The message goes to the provider that is answering it anyway, with its secrets masked the same way,
so nothing new leaves the machine. What the person's words are is decided by the caller: a command's
output, a plugin's answer, an attached file or an option the model wrote never gets here.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from kernel.config.user_config import config_sibling, get_memory_paused, get_memory_processing_refused
from kernel.memory.errors import (
    MemoryNotFound,
    MemoryPrivacyError,
    MemoryStorageError,
    MemoryStoreError,
    MemoryValidationError,
)
from kernel.memory.extractor import ModelAccess, unfenced
from kernel.memory.page import AGAIN, CHANGED, GONE, KINDS, KNOWS, RETIRED, Line, Page, Said, TakenBack
from kernel.sandbox.redaction import redact_text
from kernel.session.durable_json import JsonStorageError, read_json_object, update_json_object

# What became of a line, as the person is told.
KEPT = "kept"
UNDONE = "undone"

# Somebody who writes their rules down in one message means all of them; more than this is a document they pasted.
MAX_LINES_PER_MESSAGE = 25
# "commit" or "да" says what to do now; a wish that outlives the task takes at least a few words.
_MIN_WORDS = 3
# A person's own words stand around what they paste; the middle of a long message is rarely theirs.
_LONG_MESSAGE = 2400
_KEPT_ENDS = 900
_BEFORE_CHARS = 800
_LAST_READING_SECONDS = 15
_LOOK_AGAIN_SECONDS = 0.05
_UNHEARD_FILENAME = "unheard.json"
_KEPT_UNHEARD = 20
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "system" / "memory_told_prompt.txt"


@dataclass(frozen=True, slots=True)
class Heard:
    """One message as the listener reads it."""

    words: str
    session: str
    # What Kvist had said just before: "не надо так" means nothing without it.
    before: str = ""


@dataclass(frozen=True, slots=True)
class News:
    """What became of the page, as the one line on the person's screen."""

    state: str
    russian: str
    english: str
    line_id: str = ""
    line: Line | None = None
    # The line this one stands for now.
    replaces: str = ""

    def message(self, russian: bool) -> str:
        return self.russian if russian else self.english


class Listener:
    """Reads the person's messages one at a time on a thread of its own."""

    def __init__(self, workspace: Path, model: Callable[[], ModelAccess], tell: Callable[[News], None],
                 debug: Callable[[str], None], provider: Callable[[], str] = str) -> None:
        self._workspace = Path(workspace)
        self._model = model
        self._tell = tell
        self._debug = debug
        # Where this agent's messages go anyway: one meant for a model on this machine is never read by another.
        self._provider = provider
        self._lock = threading.Lock()
        # (folder, message): one may be left from a conversation in another project.
        self._waiting: list[tuple[Path, Heard]] = []
        self._thread: threading.Thread | None = None
        self._closed = False

    def hear(self, heard: Heard, *, later: bool = False) -> None:
        """Read a message beside the work it starts; the turn never waits for it.

        ``later`` leaves it until ``begin``: a server on this machine answers one request at a time,
        and the person's answer must not stand in line behind the reading.
        """
        if len(_WORD_RE.findall(heard.words)) < _MIN_WORDS or not listening():
            return
        with self._lock:
            if self._closed:
                # Nobody is there any more to see what it brings (the input ended at once): the next start reads it.
                self._leave([(self._workspace, heard)])
                return
            self._waiting.append((self._workspace, heard))
        if not later:
            self.begin()

    def withdraw(self, words: str) -> None:
        """The person took this message back before it was read."""
        with self._lock:
            for entry in reversed(self._waiting):
                if entry[1].words == words:
                    self._waiting.remove(entry)
                    return

    def begin(self) -> None:
        """Read what waits, and what an earlier process left unread."""
        with self._lock:
            if self._closed:
                return
            # Under the lock, so that ``close`` finds here what was taken from the file.
            self._waiting = self._take_left() + self._waiting
            if not self._waiting or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._work, daemon=True, name="kvist-told")
            self._thread.start()

    def finish(self, *beside: threading.Thread) -> None:
        """Wait a little for the reading going on: a process that lives for one message ends with its answer.

        ``beside`` is other work the process does not outlive. Closed meanwhile (whoever comes next has the message
        already), neither is waited for.
        """
        with self._lock:
            threads = [*beside, *([self._thread] if self._thread is not None else [])]
        deadline = time.monotonic() + _LAST_READING_SECONDS
        while any(thread.is_alive() for thread in threads) and not self._closed and time.monotonic() < deadline:
            time.sleep(_LOOK_AGAIN_SECONDS)

    def close(self) -> None:
        """The process ends, or another agent takes over: whoever comes next reads what is still unread."""
        # Written under the lock: a second thread that closes too must not end the process before it is done.
        with self._lock:
            self._closed = True
            unread, self._waiting = self._waiting, []
            if unread:
                self._leave(unread)

    def _leave(self, unread: list[tuple[Path, Heard]]) -> None:
        rows = [{**asdict(heard), "words": redact_text(heard.words), "before": redact_text(heard.before)[-_BEFORE_CHARS:],
                 "folder": str(folder), "provider": self._provider()} for folder, heard in unread]
        try:
            _change_left(lambda kept: [*kept, *rows][-_KEPT_UNHEARD:])
        except MemoryStorageError as error:
            self._debug(f"[memory] a message was not read for the page: {error}")

    def read(self, heard: Heard, folder: Path | None = None) -> None:
        """One reading, synchronously: what the thread does for each message."""
        page = Page(folder or self._workspace)
        words = own_words(redact_text(heard.words))
        try:
            known = page.lines()
            found = proposals(self._model().ask(build_messages(words, heard.before, known)), words, known)
            if self._closed:
                # Left for the next one, which would otherwise count it twice.
                return
            # What is taken back goes first: "not everywhere, only here" may come as the line taken back and said anew.
            for said in sorted(found, key=lambda said: bool(said.text)):
                self._keep(page, said, heard.session)
        except MemoryStoreError as error:
            # Said again it is heard again; a turn never fails because of it.
            self._debug(f"[memory] a message was not read for the page: {error}")

    def undo(self, line_id: str = "") -> News | None:
        """Take back what the line's own "undo" stands for, without an id the newest change; None when there is none."""
        try:
            taken = Page(self._workspace).undo(line_id)
        except MemoryNotFound:
            # Taken back elsewhere meanwhile: what the person wanted is so already.
            news = News(UNDONE, "этой строки на странице уже нет", "that line is no longer on the page", line_id)
        else:
            if taken is None:
                return None
            news = _taken_back(taken)
        self._tell(news)
        return news

    def _work(self) -> None:
        while True:
            with self._lock:
                if self._closed or not self._waiting:
                    self._thread = None
                    return
                folder, heard = first = self._waiting[0]
            # Asked before every message: the person may have turned it off meanwhile.
            if listening():
                self.read(heard, folder)
            with self._lock:
                if first in self._waiting:
                    self._waiting.remove(first)

    def _keep(self, page: Page, said: Said, session: str) -> None:
        if not said.text:
            if said.replaces in {line.id for line in page.lines()}:
                self._announce(page, news_of(UNDONE, page.drop(said.replaces)))
            return
        try:
            outcome, line = page.keep(said, origin="told", session=session)
        except (MemoryPrivacyError, MemoryValidationError) as error:
            # Only this one: the rules said beside an e-mail address are still theirs.
            self._debug(f"[memory] a line was not kept: {error}")
            return
        if line is None or outcome in (AGAIN, GONE):
            return
        if outcome == RETIRED:
            self._announce(page, news_of(UNDONE, line))
            return
        self._announce(page, news_of(CHANGED, line, said.replaces) if outcome == CHANGED else news_of(KEPT, line))

    def _announce(self, page: Page, news: News) -> None:
        # A line of another project is nothing to this conversation, and could not be taken back from it.
        if page.workspace == self._workspace or (news.line is not None and news.line.everywhere):
            self._tell(news)

    def _take_left(self) -> list[tuple[Path, Heard]]:
        """What an earlier process left unread for this same provider; the rest stays for its own."""
        path, boundary = config_sibling(_UNHEARD_FILENAME)
        if not path.exists():
            return []
        taken: list[dict[str, Any]] = []
        try:
            # Asked at every start and every step: naming the provider builds its client, which a start must not wait
            # for, and the file is rewritten only when something in it is for us.
            left = _left(read_json_object(path, boundary=boundary))
            provider = self._provider() if left else ""
            if not any(row["provider"] == provider for row in left):
                return []

            def take(kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
                taken.extend(row for row in kept if row["provider"] == provider)
                return [row for row in kept if row["provider"] != provider]

            _change_left(take)
        except (JsonStorageError, MemoryStorageError) as error:
            self._debug(f"[memory] messages left unread cannot be read: {error}")
        return [(Path(row["folder"]), Heard(row["words"], row["session"], row["before"]))
                for row in taken if Path(row["folder"]).is_dir()]


def listening() -> bool:
    """Whether messages are read for the page: not while memory is paused or its reading is turned off."""
    return not get_memory_paused() and not get_memory_processing_refused()


def _left(document: dict[str, Any]) -> list[dict[str, Any]]:
    rows = document.get("messages")
    keys = ("folder", "words", "session", "before", "provider")
    return [row for row in rows if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in keys)
            ] if isinstance(rows, list) else []


def _change_left(change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> None:
    """Rewrite the messages that no process has read yet."""
    path, boundary = config_sibling(_UNHEARD_FILENAME)
    try:
        # No recovery copy: a message is read once and is not to stay in one.
        update_json_object(path, lambda document: {"version": 1, "messages": change(_left(document))},
                           boundary=boundary, empty_as_missing=True, backup_existing=False)
    except (JsonStorageError, OSError) as error:
        raise MemoryStorageError(str(error)) from None


# state -> (Russian, English); Kvist speaks of herself in the feminine and in small letters.
_RETURNED = "returned"
_AS_BEFORE = "as before"
_MESSAGES = {KEPT: ("запомнила", "noted"), CHANGED: ("поправила", "changed"), UNDONE: ("забыла", "forgot"),
             _RETURNED: ("вернула", "brought back"), _AS_BEFORE: ("вернула, как было", "back as it was")}


def message_of(line: Line, state: str, russian: bool) -> str:
    """The one line the person sees when their page changes."""
    everywhere = (" · для всех проектов" if russian else " · for every project") if line.everywhere else ""
    return f"{_MESSAGES[state][0 if russian else 1]}: {line.text}{everywhere}"


def news_of(state: str, line: Line, replaces: str = "", *, words: str = "") -> News:
    words = words or state
    return News(state, message_of(line, words, True), message_of(line, words, False), line.id, line, replaces)


def _taken_back(taken: TakenBack) -> News:
    if len(taken.off) > 1:
        count = len(taken.off)
        return News(UNDONE, f"забыла то, что записала вместе, строк: {count}", f"forgot what was noted together, lines: {count}")
    if not taken.off:
        # The page is as before a line was taken off it: that line is there again, and can be taken back again.
        return news_of(KEPT, taken.back[0], words=_RETURNED)
    if not taken.back:
        return news_of(UNDONE, taken.off[0])
    was = news_of(UNDONE, taken.back[0], words=_AS_BEFORE)
    return News(UNDONE, was.russian, was.english, taken.off[0].id, taken.off[0])


def build_messages(words: str, before: str, known: list[Line]) -> list[dict[str, str]]:
    lines = "\n".join(f"{line.id} ({'every project' if line.everywhere else 'this project'}): {line.text}"
                      + (f" (for: {line.when})" if line.when else "") for line in known)
    context = f"== what Kvist said just before, for context only ==\n{before[-_BEFORE_CHARS:]}\n\n" if before.strip() else ""
    return [
        {"role": "system", "content": _PROMPT_PATH.read_text(encoding="utf-8").strip()},
        {"role": "user", "content": f"== lines on their page now ==\n{lines or '(none yet)'}\n\n{context}"
                                    f"== the person's message ==\n{words}"},
    ]


def proposals(reply: str, words: str, known: list[Line]) -> list[Said]:
    """The lines a reply proposes that rest on words the person really typed; a reply that is not JSON raises."""
    try:
        payload = json.loads(unfenced(reply))
    except json.JSONDecodeError:
        raise MemoryValidationError("the reader did not answer with JSON") from None
    rows = payload.get("lines") if isinstance(payload, dict) else None
    texts = {line.id: line.text for line in known}
    found = []
    for row in rows if isinstance(rows, list) else []:
        said = _proposal(row, words, texts)
        if said is not None:
            found.append(said)
    return found[:MAX_LINES_PER_MESSAGE]


def _proposal(row: Any, words: str, texts: dict[str, str]) -> Said | None:
    """One row as a thing said; ``texts`` are the known lines by their ids."""
    if not isinstance(row, dict):
        return None
    fields = {key: value.strip() if isinstance(value, str) else "" for key, value in row.items()}
    replaces = fields.get("replaces", "") if fields.get("replaces") in texts else ""
    same_as = fields.get("same_as", "") if fields.get("same_as") in texts else ""
    # Said again, a line needs no new wording, and a model may well give none.
    text = fields.get("text", "") or texts.get(same_as, "")
    if not text and not replaces:
        return None
    if fields.get("kind") not in KINDS or not said_so(fields.get("quote", ""), words):
        return None
    if not serves_explaining(fields):
        return None
    return Said(kind=fields["kind"], text=text, quote=fields["quote"], when=fields.get("when", ""),
                everywhere=fields.get("where") == "everywhere", replaces=replaces, same_as=same_as)


def serves_explaining(fields: dict[str, str]) -> bool:
    """A fact about the person is kept only with what it changes in explanations; one that changes nothing is their own business."""
    return fields.get("kind") != KNOWS or bool(fields.get("changes")) or not fields.get("text")


def said_so(quote: str, words: str) -> bool:
    """Whether the quote stands in the message word for word; case, spacing and punctuation may differ."""
    wanted = _plain(quote)
    return len(wanted.split()) >= 2 and f" {wanted} " in f" {_plain(words)} "


def _plain(text: str) -> str:
    return " ".join(_WORD_RE.findall(text.casefold().replace("ё", "е")))


def own_words(message: str) -> str:
    """A long message cut to its two ends, where the person's own words stand around what they pasted."""
    if len(message) <= _LONG_MESSAGE:
        return message
    return f"{message[:_KEPT_ENDS]}\n[... the middle of a long message is left out ...]\n{message[-_KEPT_ENDS:]}"
