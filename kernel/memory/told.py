# -*- coding: utf-8 -*-
"""Said once: what a person's message says about how they want to work goes on their page at once.

Each message the person types is read by the fast model beside the turn it starts, so the next
conversation knows a rule even when this one is closed a minute later. The model only proposes;
the runtime keeps a line when the words it claims to rest on stand in what the person typed, and
the person sees every line appear and can take it back.

The message goes to the provider that is answering it anyway, so nothing new leaves the machine.
What the person's words are is decided by the caller: a command's output, a plugin's answer or a
picture's description never gets here.
"""
from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kernel.config.user_config import get_memory_paused
from kernel.memory.errors import MemoryStoreError, MemoryValidationError
from kernel.memory.extractor import ModelAccess, unfenced
from kernel.memory.page import AGAIN, CHANGED, GONE, KINDS, Line, Page, Said

# What became of a line, as the person is told.
KEPT = "kept"
UNDONE = "undone"

MAX_LINES_PER_MESSAGE = 3
# "commit" or "да" says what to do now; a wish that outlives the task takes at least a few words.
_MIN_WORDS = 3
# A person's own words stand around what they paste; the middle of a long message is rarely theirs.
_LONG_MESSAGE = 2400
_KEPT_ENDS = 900
_BEFORE_CHARS = 800
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "system" / "memory_told_prompt.txt"


@dataclass(frozen=True, slots=True)
class Heard:
    """One message as the listener reads it."""

    words: str
    session: str
    # What Kvist had said just before: "не надо так" means nothing without it.
    before: str = ""


class Listener:
    def __init__(self, workspace: Path, model: Callable[[], ModelAccess], tell: Callable[[Line, str, str], None],
                 debug: Callable[[str], None]) -> None:
        self._page = Page(workspace)
        self._model = model
        self._tell = tell
        self._debug = debug
        # Two messages in a row must not each add the line the other is about to add.
        self._reading = threading.Lock()

    def hear(self, heard: Heard) -> None:
        """Read a message beside the work it starts; the turn never waits for it."""
        if len(_WORD_RE.findall(heard.words)) < _MIN_WORDS or get_memory_paused():
            return
        threading.Thread(target=self.read, args=(heard,), daemon=True, name="kvist-told").start()

    def read(self, heard: Heard) -> None:
        """One reading, synchronously: what the thread does."""
        words = own_words(heard.words)
        with self._reading:
            try:
                known = self._page.lines()
                reply = self._model().ask(build_messages(words, heard.before, known))
                for said in proposals(reply, words, known):
                    self._keep(said, heard.session)
            except MemoryStoreError as error:
                # Said again it is heard again; a turn never fails because of it.
                self._debug(f"[memory] a message was not read for the page: {error}")

    def undo(self, line_id: str = "") -> Line | None:
        """Take a line back, without an id the one said last; None when the page is empty."""
        if not line_id:
            newest = max(self._page.lines(), key=lambda line: line.said_at, default=None)
            if newest is None:
                return None
            line_id = newest.id
        line = self._page.drop(line_id)
        self._tell(line, UNDONE, "")
        return line

    def _keep(self, said: Said, session: str) -> None:
        if not said.text:
            self.undo(said.replaces)
            return
        try:
            outcome, line = self._page.keep(said, origin="told", session=session)
        except MemoryValidationError as error:
            self._debug(f"[memory] a line was not kept: {error}")
            return
        if line is not None and outcome not in (AGAIN, GONE):
            self._tell(line, CHANGED if outcome == CHANGED else KEPT, said.replaces)


# state -> (Russian, English); Kvist speaks of herself in the feminine and in small letters.
_MESSAGES = {KEPT: ("запомнила", "noted"), CHANGED: ("поправила", "changed"), UNDONE: ("забыла", "forgot")}


def message_of(line: Line, state: str, russian: bool) -> str:
    """The one line the person sees when their page changes."""
    everywhere = (" · для всех проектов" if russian else " · for every project") if line.everywhere else ""
    return f"{_MESSAGES[state][0 if russian else 1]}: {line.text}{everywhere}"


def build_messages(words: str, before: str, known: list[Line]) -> list[dict[str, str]]:
    lines = "\n".join(f"{line.id}: {line.text}" + (f" (for: {line.when})" if line.when else "") for line in known)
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
    ids = {line.id for line in known}
    found = []
    for row in rows if isinstance(rows, list) else []:
        said = _proposal(row, words, ids)
        if said is not None:
            found.append(said)
    return found[:MAX_LINES_PER_MESSAGE]


def _proposal(row: Any, words: str, ids: set[str]) -> Said | None:
    if not isinstance(row, dict):
        return None
    fields = {key: value.strip() if isinstance(value, str) else "" for key, value in row.items()}
    replaces = fields.get("replaces", "") if fields.get("replaces") in ids else ""
    text = fields.get("text", "")
    if not text and not replaces:
        return None
    if fields.get("kind") not in KINDS or not said_so(fields.get("quote", ""), words):
        return None
    return Said(kind=fields["kind"], text=text, quote=fields["quote"], when=fields.get("when", ""),
                everywhere=fields.get("where") == "everywhere", replaces=replaces,
                same_as=fields.get("same_as", "") if fields.get("same_as") in ids else "")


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
