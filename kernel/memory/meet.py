# -*- coding: utf-8 -*-
"""Getting acquainted: what a person already told other coding agents about how they work.

Someone who has used other agents should not have to explain themselves to Kvist again. She reads
only the messages the person typed to them, never an answer or a file, and only from the places
they tick. The model proposes lines for the page; a line is kept after the person agrees to it.

Nothing about this reading is remembered as permission: the next one asks again.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kernel.memory.errors import MemoryProviderError, MemoryStoreError, MemoryValidationError
from kernel.memory.commands import Stoppable, refused_text
from kernel.memory.extractor import MAX_BATCH_TOKENS, WITHHELD, ModelAccess, unfenced, without_private_lines
from kernel.memory.page import KINDS, Page, Said, check, clean, new_change
from kernel.memory.text import content_hash, normalized
from kernel.memory.told import own_words, said_so, serves_explaining
from kernel.session.durable_json import JsonStorageError
from kernel.session_import import SOURCES, SourceUnreadable, aider, find_sessions
from kernel.session_import.model import SessionSummary, Source, is_inside

MAX_LINES_PER_BATCH = 15
# About a dozen requests. Somebody with thousands of conversations is best known by the newest of them, and a
# reading that never ends would spend their money on what they no longer do.
MAX_READ_TOKENS = 150_000
# "да" or "commit" says what to do now; a wish that outlives the task takes a few words.
_MIN_WORDS = 3
# The same long opening this many times was sent by a script, not typed. A short message said
# again and again is not one: it is the wish the person is tired of repeating.
_AUTOMATIC_OPENING = 80
_AUTOMATIC_REPEATS = 5
_WORD_RE = re.compile(r"\w+", re.UNICODE)
# A paste that was never closed runs to the end: better to lose words than to read it as the person's.
_PASTED_RE = re.compile(r"<pasted_content\b.*?(?:</pasted_content[^>]*>|\Z)", re.DOTALL)
# KeyError/TypeError: another agent changed its file layout.
_READ_ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, JsonStorageError)
_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "system" / "memory_meet_prompt.txt"


@dataclass(slots=True)
class _Place:
    """The conversations one agent had in one folder."""

    agent: Source
    folder: str
    current: bool
    sessions: list[SessionSummary] = field(default_factory=list)

    @property
    def newest(self) -> float:
        return max(summary.updated_at for summary in self.sessions)


@dataclass(slots=True)
class _Message:
    conversation: str
    place: str
    at: float
    text: str
    id: str = ""

    def line(self) -> str:
        day = time.strftime("%Y-%m-%d", time.localtime(self.at))
        return f"{self.id} | {day} | {' '.join(self.text.split())}"


@dataclass(slots=True)
class _Proposed:
    """A line found in the messages, before the person has said whether it is right."""

    key: str
    kind: str
    text: str
    quote: str
    when: str
    messages: list[_Message]
    approved: bool = False

    @property
    def said_at(self) -> float:
        return max(message.at for message in self.messages)

    def conversations(self) -> list[str]:
        """The conversations it was said in, the one that said it last at the end."""
        latest: dict[str, float] = {}
        for message in self.messages:
            latest[message.conversation] = max(latest.get(message.conversation, 0.0), message.at)
        return sorted(latest, key=latest.__getitem__)

    def said(self, *, same_as: str = "") -> Said:
        return Said(kind=self.kind, text=self.text, quote=self.quote, when=self.when, everywhere=True,
                    same_as=same_as)


@dataclass(slots=True)
class _Known:
    """A line the model is shown so it does not write it twice; ``found`` is None for one on the page."""

    text: str
    quote: str
    when: str
    found: _Proposed | None = None


def run_dialog(workspace: Path, ui: Any, confirm: Callable[[str, str], bool], ru: bool, *,
               model: ModelAccess | None, stoppable: Stoppable) -> str:
    """Offer to read what the person typed to other agents; returns text to print, or ``""`` if they left."""
    if model is None:
        return ("Чтобы познакомиться, открой Kvist и подключи провайдера." if ru else
                "To get acquainted, open Kvist and connect a provider.")
    try:
        return _Meeting(Path(workspace).resolve(), Page(workspace), ui, confirm, ru, model, stoppable).run()
    except MemoryStoreError as error:
        return str(error)


@dataclass(slots=True)
class _Meeting:
    workspace: Path
    page: Page
    ui: Any
    confirm: Callable[[str, str], bool]
    ru: bool
    model: ModelAccess
    stoppable: Stoppable
    # What could not be read, said with the outcome.
    notes: list[str] = field(default_factory=list)
    # Older conversations one reading has no room for.
    left_out: int = 0

    def run(self) -> str:
        places = self._places()
        if not places:
            return self._with_notes(self._pick("Разговоров с другими агентами я не нашла.",
                                               "I found no conversations with other agents."))
        picked = self._choose_places(places)
        if picked is None:
            return ""
        conversations = self._gather(picked)
        if not conversations:
            return self._with_notes(self._pick("В отмеченном нет твоих сообщений, которые стоило бы читать.",
                                               "The ticked places hold no messages of yours worth reading."))
        conversations = self._newest_that_fit(conversations)
        batches = _batches(conversations, self.model.count_tokens)
        known = [_Known(line.text, line.quote, line.when) for line in self.page.lines()]
        if not self._consent(batches, bool(known)):
            return self._pick("Хорошо, ничего не отправляла.", "All right, nothing was sent.")
        with self.stoppable() as stopped:
            read = self._read(batches, known, stopped)
        found = [line.found for line in known if line.found is not None]
        if found:
            return self._with_notes(self._keep(self._agree(found)))
        if not read:
            # Not "I found nothing": nobody has looked.
            return "\n".join(self.notes)
        return self._with_notes(self._pick("Ничего, что стоило бы записать, я не нашла.", "I found nothing worth keeping."))

    # --- choosing what to read -------------------------------------------

    def _places(self) -> list[_Place]:
        places: dict[tuple[str, str], _Place] = {}
        unreadable = []
        for source in SOURCES:
            if source.key == aider.SOURCE.key:
                # Its history lies in the project and comes with a clone: those may be somebody else's words.
                continue
            try:
                sessions = find_sessions(source, Path.home(), self.workspace)
            except SourceUnreadable:
                unreadable.append(source.label)
                continue
            for summary in sessions:
                folder = os.path.normpath(summary.cwd) if summary.cwd else ""
                place = places.get((source.key, folder))
                if place is None:
                    place = places[(source.key, folder)] = _Place(source, folder, is_inside(folder, self.workspace))
                place.sessions.append(summary)
        if unreadable:
            names = ", ".join(unreadable)
            self.notes.append(self._pick(f"Не смогла прочитать разговоры: {names}.",
                                         f"Could not read the conversations of: {names}."))
        # Other folders first: what holds there and here is how the person works, not how one project does.
        return sorted(places.values(), key=lambda place: (place.current, -place.newest))

    def _choose_places(self, places: list[_Place]) -> list[_Place] | None:
        ticked: set[int] = set()
        current = ""
        while True:
            options = [self._place_option(index, place, index in ticked) for index, place in enumerate(places)]
            options.append(self._read_option(sum(len(places[index].sessions) for index in ticked)))
            choice = self.ui.choose_option(
                self._pick("Какие разговоры мне прочитать?", "Which conversations should I read?"), options,
                current_value=current,
                help_text=self._pick("Enter — отметить, Esc — выйти. Читаю только твои сообщения.",
                                     "Enter — tick, Esc — leave. Only your own messages are read."))
            if choice is None:
                return None
            if choice == "read" and ticked:
                return [places[index] for index in sorted(ticked)]
            current = choice
            if choice != "read":
                ticked ^= {int(choice[1:])}

    def _place_option(self, index: int, place: _Place, ticked: bool) -> dict[str, str]:
        day = time.strftime("%Y-%m-%d", time.localtime(place.newest))
        latest = self._pick(f"последний разговор {day}", f"last conversation {day}")
        here = self._pick("этот проект · ", "this project · ") if place.current else ""
        return {"value": f"p{index}",
                "label": f"{'[✓]' if ticked else '[ ]'} {self._place_name(place)} ({len(place.sessions)})",
                "description": here + latest}

    def _place_name(self, place: _Place) -> str:
        folder, home = place.folder, str(Path.home())
        if folder == home or folder.startswith(home + os.sep):
            folder = "~" + folder[len(home):]
        return f"{place.agent.label} · {folder or self._pick('папка неизвестна', 'unknown folder')}"

    def _read_option(self, count: int) -> dict[str, str]:
        counted = self._pick(f"{count} {_plural(count, 'разговор', 'разговора', 'разговоров')}",
                             f"{count} conversation{'' if count == 1 else 's'}")
        return {"value": "read",
                "label": self._pick(f"Прочитать выбранное ({counted})", f"Read what is ticked ({counted})"),
                "description": self._pick("сначала покажу, что уйдёт модели", "you see what is sent before it goes")
                if count else self._pick("сначала отметь, откуда читать", "tick a place first")}

    # --- reading the messages from disk ----------------------------------

    def _gather(self, places: list[_Place]) -> list[list[_Message]]:
        """The person's typed messages, one list a conversation, the newest conversation first."""
        picked = sorted(((place, summary) for place in places for summary in place.sessions),
                        key=lambda pair: pair[1].updated_at, reverse=True)
        conversations: list[list[_Message]] = []
        seen: set[tuple[float, str]] = set()
        failed = 0
        for place, summary in picked:
            try:
                turns = place.agent.load(summary).turns
            except _READ_ERRORS:
                failed += 1
                continue
            messages = []
            for turn in turns:
                text = _typed(turn.user)
                # A resumed or forked conversation carries copies of its parent's messages.
                if not text or (turn.ts, text) in seen:
                    continue
                if turn.ts:
                    seen.add((turn.ts, text))
                messages.append(_Message(f"{place.agent.prefix}:{summary.id}", self._place_name(place),
                                         turn.ts or summary.updated_at, text))
            conversations.append(messages)
        if failed:
            self.notes.append(self._pick(f"Разговоров не открылось: {failed}.",
                                         f"Conversations that would not open: {failed}."))
        return _without_automatic(conversations)

    def _newest_that_fit(self, conversations: list[list[_Message]]) -> list[list[_Message]]:
        """The newest conversations within one reading; how many are left out is said before anything is sent."""
        fitting, used = [], 0
        for messages in conversations:
            used += sum(self.model.count_tokens(message.line()) for message in messages)
            if fitting and used > MAX_READ_TOKENS:
                break
            fitting.append(messages)
        self.left_out = len(conversations) - len(fitting)
        return fitting

    # --- consent and the model ---------------------------------------------

    def _consent(self, batches: list[list[_Message]], page_goes: bool) -> bool:
        messages = [message for batch in batches for message in batch]
        count = self.model.count_tokens
        tokens = count(_prompt()) * len(batches) + sum(count(message.line()) for message in messages)
        places: dict[str, list[str]] = {}
        for message in messages:
            places.setdefault(message.place, []).append(message.conversation)
        rows = [self._pick(f"- {place}: разговоров {len(set(names))}, сообщений {len(names)}",
                           f"- {place}: conversations {len(set(names))}, messages {len(names)}")
                for place, names in places.items()]
        conversations = len({message.conversation for message in messages})
        also = self._pick(" Вместе с ними уйдут строки, которые уже есть на твоей странице, чтобы не повторяться.",
                          " The lines already on your page go too, so they are not written twice.") if page_goes else ""
        if self.left_out:
            also += self._pick(f" Самые старые в этот раз не войдут, разговоров: {self.left_out}.",
                               f" The oldest do not fit this time, conversations: {self.left_out}.")
        details = self._pick(
            f"Отправлю модели {self.model.label}: разговоров {conversations}, сообщений {len(messages)}, "
            f"около {tokens} токенов.\n\n" + "\n".join(rows) + "\n\n"
            "Уйдут только твои сообщения, без ответов агентов и без файлов. Строки, похожие на ключи и личные "
            f"данные, вырезаны.{also}\nНичего не запомню, пока ты не согласишься: сначала покажу каждую строку.",
            f"I will send {self.model.label}: conversations {conversations}, messages {len(messages)}, "
            f"about {tokens} tokens.\n\n" + "\n".join(rows) + "\n\n"
            "Only the words you typed go, no answers of the agents and no files. Lines that look like keys or "
            f"personal data are cut.{also}\nNothing is kept until you agree: you see every line first.")
        return self.confirm(self._pick("Прочитать эти разговоры?", "Read these conversations?"), details)

    def _read(self, batches: list[list[_Message]], known: list[_Known], stopped: Callable[[], bool]) -> int:
        """Send the batches one by one, adding what they yield to ``known``; returns how many were read."""
        refused = self.page.refused()
        for number, batch in enumerate(batches, 1):
            if stopped():
                self._note_unread(self._pick("чтение остановлено", "the reading was stopped"), batches[number - 1:])
                return number - 1
            self._notify("print_notice", self._pick(f"читаю: {number} из {len(batches)}",
                                                    f"reading: {number} of {len(batches)}"))
            try:
                rows = _rows(self.model.ask(_request(batch, known)))
            except KeyboardInterrupt:
                # In a terminal a stop frees this thread from the request itself.
                self._note_unread(self._pick("чтение остановлено", "the reading was stopped"), batches[number - 1:])
                return number - 1
            except MemoryProviderError as error:
                # With the cause: a key that is not accepted, a limit and no connection are mended differently.
                cause = f": {error.reason}" if error.reason else ""
                self._note_unread(self._pick(f"модель не ответила{cause}", f"the model did not answer{cause}"),
                                  batches[number - 1:])
                return number - 1
            except MemoryStoreError as error:
                self._notify("debug_print", f"[memory] the reading ended early: {error}")
                self._note_unread(self._pick("ответ модели не разобрать", "the model's answer could not be read"),
                                  batches[number - 1:])
                return number - 1
            _take(rows, batch, known, refused)
        return len(batches)

    def _note_unread(self, why: str, batches: list[list[_Message]]) -> None:
        unread = [message for batch in batches for message in batch]
        conversations = len({message.conversation for message in unread})
        self.notes.append(self._pick(
            f"Не всё прочитано ({why}). Осталось сообщений: {len(unread)}, разговоров: {conversations}.",
            f"Not everything was read ({why}). Messages left: {len(unread)}, conversations: {conversations}."))

    # --- agreement -------------------------------------------------------

    def _agree(self, found: list[_Proposed]) -> list[_Proposed]:
        """The lines the person agreed to; a refused one is remembered as refused at once."""
        lines = sorted(found, key=lambda line: (len(line.conversations()), line.said_at), reverse=True)
        # Not on "all": the list comes up by itself after the reading, maybe under an Enter meant for something else.
        current = lines[0].key
        notice = ""
        while lines:
            title = self._pick(f"Вот что я поняла о том, как ты работаешь ({len(lines)})",
                               f"What I understood about how you work ({len(lines)})")
            choice = self.ui.choose_option(
                title, self._agreement_options(lines), current_value=current,
                help_text=notice or self._pick("Enter — открыть строку, Esc — закончить",
                                               "Enter — open a line, Esc — finish"))
            if choice is None or choice == "done":
                break
            if choice == "all":
                return lines
            current, notice = choice, self._card(lines, next(line for line in lines if line.key == choice))
        return [line for line in lines if line.approved]

    def _agreement_options(self, lines: list[_Proposed]) -> list[dict[str, str]]:
        approved = sum(line.approved for line in lines)
        everything = self._pick(f"Всё верно, запомнить ({len(lines)})", f"All correct, remember them ({len(lines)})")
        options = [{"value": "all", "label": everything, "description": ""}]
        options += [{"value": line.key, "label": f"{'✓ ' if line.approved else ''}{line.text}",
                     "description": self._basis(line)} for line in lines]
        options.append({"value": "done", "label": self._pick("Готово", "Done"),
                        "description": self._pick(f"запомнить только отмеченные «Верно» ({approved})",
                                                  f"keep only the ones marked right ({approved})")})
        return options

    def _basis(self, line: _Proposed) -> str:
        count = len(line.conversations())
        single = count % 10 == 1 and count % 100 != 11
        said = self._pick(f"в {count} {'разговоре' if single else 'разговорах'}",
                          f"in {count} conversation{'' if count == 1 else 's'}")
        return " · ".join(part for part in (f"«{line.quote}»", said, line.when) if part)

    def _card(self, lines: list[_Proposed], line: _Proposed) -> str:
        """One line's three answers; returns what has to be said on the list, if anything."""
        action = self.ui.choose_option(line.text, [
            {"value": "yes", "label": self._pick("Верно", "Right"), "description": self._basis(line)},
            {"value": "fix", "label": self._pick("Поправить…", "Reword…"),
             "description": self._pick("записать своими словами", "put it in your own words")},
            {"value": "no", "label": self._pick("Не то", "Not this"),
             "description": self._pick("больше не предлагать", "do not offer it again")},
        ])
        if action == "yes":
            line.approved = True
        elif action == "fix":
            return self._reword(line)
        elif action == "no":
            self.page.refuse(line.quote)
            lines.remove(line)
        return ""

    def _reword(self, line: _Proposed) -> str:
        text = self.ui.prompt_text(self._pick("Как записать?", "How should it read?"), current_value=line.text)
        if text is None or not text.strip():
            return ""
        try:
            check(Said(kind=line.kind, text=text, quote=line.quote), "meet")
        except MemoryStoreError as error:
            refused = refused_text(error, self.ru)
            self._notify("print_notice", refused)
            return refused
        line.text, line.approved = clean(text), True
        return ""

    # --- keeping ----------------------------------------------------------

    def _keep(self, lines: list[_Proposed]) -> str:
        # One change: "/memory undo" takes the whole acquaintance back, a single line is removed in /memory.
        change = new_change()
        kept: dict[str, None] = {}
        for line in lines:
            first, *others = line.conversations()
            _outcome, placed = self.page.keep(line.said(), origin="meet", session=first, at=line.said_at, change=change,
                                              apart_from=kept)
            if placed is None:
                continue
            kept[placed.id] = None
            for session in others:
                self.page.keep(line.said(same_as=placed.id), origin="meet", session=session, at=line.said_at)
        count = len(kept)
        if not count:
            return self._pick("Ничего не запомнила.", "Nothing was kept.")
        return self._pick(
            f"Запомнила {count} {_plural(count, 'строку', 'строки', 'строк')} о том, как ты работаешь. "
            "Посмотреть и поправить: /memory.",
            f"Lines kept about how you work: {count}. See and change them in /memory.")

    # --- small things -----------------------------------------------------

    def _pick(self, russian: str, english: str) -> str:
        return russian if self.ru else english

    def _with_notes(self, text: str) -> str:
        return "\n".join([text, *self.notes])

    def _notify(self, method: str, text: str) -> None:
        tell = getattr(self.ui, method, None)
        if tell is not None:
            tell(text)


def _plural(count: int, one: str, few: str, many: str) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return one
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return few
    return many


def _typed(message: str) -> str:
    """What of a message the person wrote themselves and may leave the machine; "" for nothing."""
    text = _PASTED_RE.sub(" ", message).strip()
    if text.startswith(("/", "!")):
        return ""
    text = without_private_lines(text).replace(WITHHELD, "").strip()
    return text if len(_WORD_RE.findall(text)) >= _MIN_WORDS else ""


def _without_automatic(conversations: list[list[_Message]]) -> list[list[_Message]]:
    """Without the prompts a script repeats; long messages then keep only their ends."""
    openings = Counter(normalized(message.text)[:_AUTOMATIC_OPENING]
                       for messages in conversations for message in messages)
    kept = []
    for messages in conversations:
        typed = []
        for message in messages:
            opening = normalized(message.text)[:_AUTOMATIC_OPENING]
            if len(opening) == _AUTOMATIC_OPENING and openings[opening] >= _AUTOMATIC_REPEATS:
                continue
            message.text = own_words(message.text)
            typed.append(message)
        if typed:
            kept.append(typed)
    return kept


def _batches(conversations: list[list[_Message]], count_tokens: Callable[[str], int]) -> list[list[_Message]]:
    """Messages numbered and packed into requests, a conversation kept whole when one request can hold it."""
    batches: list[list[_Message]] = []
    current: list[_Message] = []
    used = number = 0
    for messages in conversations:
        costs = []
        for message in messages:
            number += 1
            message.id = f"m{number}"
            costs.append(count_tokens(message.line()))
        if current and used + sum(costs) > MAX_BATCH_TOKENS >= sum(costs):
            batches.append(current)
            current, used = [], 0
        for message, cost in zip(messages, costs):
            if current and used + cost > MAX_BATCH_TOKENS:
                batches.append(current)
                current, used = [], 0
            current.append(message)
            used += cost
    if current:
        batches.append(current)
    return batches


def _prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


def _request(batch: list[_Message], known: list[_Known]) -> list[dict[str, str]]:
    lines = "\n".join(f"c{number}: {line.text}" + (f" (for: {line.when})" if line.when else "")
                      for number, line in enumerate(known, 1))
    messages = "\n".join(message.line() for message in batch)
    return [{"role": "system", "content": _prompt()},
            {"role": "user", "content": f"== lines already known ==\n{lines or '(none yet)'}\n\n"
                                        f"== the person's messages ==\n{messages}"}]


def _rows(reply: str) -> list[Any]:
    try:
        payload = json.loads(unfenced(reply))
    except json.JSONDecodeError:
        raise MemoryValidationError("the reader did not answer with JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
        raise MemoryValidationError('the reader\'s answer has no "lines" list')
    return payload["lines"]


def _take(rows: list[Any], batch: list[_Message], known: list[_Known], refused: set[str]) -> None:
    """Add what the reply's rows rest on to the known lines; a row that does not hold up adds nothing."""
    by_id = {message.id: message for message in batch}
    before = len(known)
    taken = 0
    for row in rows:
        checked = _checked_row(row, by_id)
        if checked is None:
            continue
        said, messages = checked
        line = _known_line(said, known, before)
        if line is None and content_hash(said.quote) not in refused:
            proposed = _Proposed(f"l{len(known) + 1}", said.kind, said.text, said.quote, said.when, messages)
            known.append(_Known(said.text, said.quote, said.when, proposed))
        elif line is not None and line.found is not None:
            line.found.messages += messages
        taken += 1
        if taken == MAX_LINES_PER_BATCH:
            return


def _checked_row(row: Any, by_id: dict[str, _Message]) -> tuple[Said, list[_Message]] | None:
    """The row as a thing said, with the messages that say it: only if its words stand in one of them."""
    if not isinstance(row, dict):
        return None
    cited = row.get("messages")
    if not isinstance(cited, list) or not cited or not all(isinstance(ref, str) and ref in by_id for ref in cited):
        return None
    fields = {key: clean(value) if isinstance(value, str) else "" for key, value in row.items()}
    said = Said(kind=fields.get("kind", ""), text=fields.get("text", ""), quote=fields.get("quote", ""),
                when=fields.get("when", ""), everywhere=True, same_as=fields.get("same_as", ""))
    messages = [by_id[ref] for ref in dict.fromkeys(cited)]
    if not serves_explaining(fields) or said.kind not in KINDS or not any(said_so(said.quote, message.text) for message in messages):
        return None
    try:
        check(said, "meet")
    except MemoryStoreError:
        return None
    return said, messages


def _known_line(said: Said, known: list[_Known], before: int) -> _Known | None:
    """The line that says this already: the one the model named, or one with the same text or words.

    Only the ``before`` lines known when the reply came are matched by their words: one sentence can hold two
    wishes, and then the reply itself made two lines of it.
    """
    named = {f"c{number}": line for number, line in enumerate(known, 1)}.get(said.same_as)
    if named is not None:
        return named
    text, quote = normalized(said.text), normalized(said.quote)
    return next((line for index, line in enumerate(known)
                 if text == normalized(line.text) or (index < before and quote == normalized(line.quote))), None)
