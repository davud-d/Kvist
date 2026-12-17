# -*- coding: utf-8 -*-
"""Surgical compaction: a cheap model cuts a long conversation down piece by piece.

The conversation arrives as numbered ``Item`` s. The surgeon (the fast model) sees them with line
numbers and works with four tools: ``trim`` keeps exact line ranges of an item and replaces the
rest with a short note, ``drop`` removes items completely, ``read`` shows an original, ``done``
ends a part. It never summarizes and never rewrites: what stays is verbatim, what it adds is a
marked note, and every original is archived under ``.kvist/compact/<session>/c<k>/`` so a cut
that was too deep costs one read.

This module is the mode-independent core. An adapter turns a conversation (native tools, action
protocol, chat) into items and applies the ``CompactionResult`` back to it.

Nothing is written until every part is done: a failure leaves the disk and the caller's
conversation untouched, and the caller falls back to size-based trimming.
"""
from __future__ import annotations

import dataclasses
import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from kernel.agent import agent_model
from kernel.agent.agent_state import RunCancelled
from kernel.agent.native_tools import ToolCall, assistant_message, decode_arguments, tool_message
from kernel.context.context_budget import derived_prompt_budget, env_prompt_budget, learned_budget_for
from kernel.context.context_meter import ContextLedger
from kernel.sandbox.redaction import redact_text
from kernel.session.durable_json import update_private_bytes

# A person's message this long is a paste (a log, a file), and the person's own words around it are
# what must survive; only then may the surgeon trim a person's item. The prompt tells it to keep them.
PASTE_MIN_TOKENS = 1500
# Cost: every round is a paid call that resends the whole part, so a surgeon that keeps reading and
# re-trimming must be stopped. The edits made so far are each valid and are kept.
MAX_ROUNDS_PER_PART = 40
# A part's items take at most this share of the surgeon's window: the rest holds the system
# prompt, the table of contents, tool results and the surgeon's replies within one conversation.
PART_WINDOW_SHARE = 0.5
# Reads may not fill the surgeon's window to the brim: it still has to write its cuts after them.
REPLY_WINDOW_SHARE = 0.1
# Longer than this a note is a retelling, which is not what it is for. Never cut for the surgeon. The prompt asks
# for a line or two; the limit is far above that because a model cannot count characters: at 400 it sent good
# notes of 450-1000 again and again, every one was refused, and a whole compaction ended with nothing cut.
NOTE_MAX_CHARS = 1200
# An item this large is not dropped without a word: in a live run a group note about something else was all that
# was left of two files the agent still needed.
LARGE_ITEM_TOKENS = 1000
# A line longer than this is shown (and kept) in numbered parts: one minified bundle or one curl
# answer can be a hundred thousand tokens on a single line, which no page of a read could hold.
LONG_LINE_CHARS = 2000
# The surgeon picks lines; it does not reason about the agent's task. On the same real session a run
# without reasoning cut as well as one on "low" (its notes held up against the originals) at a seventh
# of the price, so whatever effort the agent runs on, the surgeon asks for none.
SURGEON_EFFORT = "false"

_REASONS = {
    "limit": "the conversation reached the context limit",
    "command": "the person ran /compact",
}
_COMPACTION_DIR_RE = re.compile(r"c(\d+)")
# "#14" in a note: the agent never sees item numbers, so a note that cites one points nowhere.
# Not after a word character, so "C#5" and "a/b#3" are left alone.
_ITEM_CITATION_RE = re.compile(r"(?<![\w/&])#(\d+)\b")
_KINDS = ("person", "agent", "call", "output", "runtime")
_PROMPT_KEY = "compact"


class CompactionFailed(RuntimeError):
    """The surgeon could not complete; nothing was written and the conversation is unchanged."""


@dataclass(slots=True)
class Item:
    number: int  # shown to the surgeon as #N, unique, ascending in conversation order
    # "person" | "agent" | "call" | "output" | "runtime" (a message the runtime wrote into the
    # conversation as the user: job results, extra instructions, earlier cut notes; not the person)
    kind: str
    label: str  # one line, e.g. "run_shell: pytest kernel/tests"
    # What the adapter chose to show of the item. For a "call" that is not necessarily its JSON
    # arguments: the surgeon may trim it (a large write_file is a real share of a conversation),
    # and the adapter must turn a trimmed call's text back into valid arguments when it applies
    # the result.
    text: str
    pair: int | None = None  # a call's output item and vice versa: dropping one drops both
    pinned: bool = False  # never touched (e.g. a skill attach result: the only copy of its instructions)


@dataclass(slots=True)
class ItemChange:
    action: str  # "trim" | "drop"
    text: str | None  # the item's new text for "trim"; None for "drop"
    note: str  # the surgeon's note ("" allowed only for drop)
    archive: str  # path of the archived original, relative to the session root
    # For "trim": the kept ranges, inclusive 1-based display units of the item's text (the numbers the
    # surgeon used), so an adapter can name them in its own terms without parsing ``text`` back.
    kept: tuple[tuple[int, int], ...] = ()


@dataclass(slots=True)
class CompactionResult:
    compaction_id: str  # "c1", "c2", ... per session
    changes: dict[int, ItemChange]
    tokens_before: int
    tokens_after: int
    calls: int  # surgeon model calls made
    cost_usd: float | None  # None when the model has no price
    # The folder the originals are in, relative to the session root; for the notice.
    archive_dir: str = ""
    # A person's long paste was trimmed: the notice must not say their messages are complete.
    person_trimmed: bool = False


@dataclass(slots=True)
class _Edit:
    action: str
    ranges: list[tuple[int, int]]
    note: str


@dataclass(slots=True)
class _Group:
    """Items dropped by one call, and the note that goes for all of them (carried by the first still dropped)."""

    items: set[int]
    note: str


@dataclass(slots=True)
class _Spend:
    calls: int = 0
    cost: float = 0.0
    priced: bool = True


# ── formatting ──────────────────────────────────────────────────────────────


def _k(tokens: int) -> str:
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else str(tokens)


def _units(text: str) -> tuple[list[str], list[bool]]:
    """The text as numbered display units, and for each whether it continues the line before it.

    A line over ``LONG_LINE_CHARS`` becomes several units; joining kept neighbours back without a
    newline restores it exactly.
    """
    rows = text.split("\n")
    if len(rows) > 1 and rows[-1] == "":
        rows.pop()
    pieces: list[str] = []
    continues: list[bool] = []
    for row in rows:
        starts = range(0, max(len(row), 1), LONG_LINE_CHARS)
        for start in starts:
            pieces.append(row[start:start + LONG_LINE_CHARS])
            continues.append(start > 0)
    return pieces, continues


def _span(start: int, end: int, word: str) -> str:
    return f"[{word} {start}]" if start == end else f"[{word}s {start}-{end}]"


def _kind_text(item: Item) -> str:
    if item.kind == "output" and item.pair is not None:
        return f"output of #{item.pair}"
    return "runtime message" if item.kind == "runtime" else item.kind


def compaction_notice(result: CompactionResult, reason: str, *, chat: bool = False) -> str:
    """What the main agent is told, once, where the compaction happened.

    A chat reply has no tools, so it cannot open the archive: *chat* says what the archive is for instead of
    telling it to read the originals.
    """
    why = _REASONS.get(reason, reason)
    folder = (result.archive_dir or ".kvist/compact") + "/"
    complete = (
        "the person's own words are complete; long pastes in their messages may be cut."
        if result.person_trimmed
        else "the person's messages are complete."
    )
    if chat:
        return (
            "== context compacted ==\n"
            f"reason: {why}\n"
            f"before: {_k(result.tokens_before)} tokens · after: {_k(result.tokens_after)} tokens\n"
            "\n"
            "parts of this conversation were cut. a trimmed item is marked ✂ with a short note\n"
            "and the path of its original. items judged irrelevant were removed whole and may\n"
            f"have left no mark. the originals are archived on the person's disk in {folder}.\n"
            "you cannot open files while you chat, so the notes are all you have of what was cut:\n"
            "do not guess what they stand for. when an answer needs the exact words or output that\n"
            "was cut, say so, and offer to look it up in a working turn, where the originals can be\n"
            f"read. {complete}"
        )
    return (
        "== context compacted ==\n"
        f"reason: {why}\n"
        f"before: {_k(result.tokens_before)} tokens · after: {_k(result.tokens_after)} tokens\n"
        "\n"
        "parts of this conversation were cut. a trimmed item is marked ✂ with a short note\n"
        "and the path of its original. items judged irrelevant were removed whole and may\n"
        f"have left no mark. the originals of everything cut are in {folder} and\n"
        f"{folder}index.txt lists every cut item with its note. the notes are\n"
        "a second-hand account; when you need what was there — the exact output, the\n"
        "full file, the page — read the original instead of relying on the note.\n"
        f"{complete}"
    )


# ── the surgeon's tools ─────────────────────────────────────────────────────


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_RANGE = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}


def surgeon_tools() -> list[dict[str, Any]]:
    return [
        _tool(
            "trim",
            "Keep these original line ranges of an item word for word and cut the rest. keep=[] leaves only the note. "
            "Trimming an item you dropped brings it back, whole with its pair, and trims it.",
            {
                "item": {"type": "integer"},
                "keep": {"type": "array", "items": _RANGE, "description": "[[start, end], ...] inclusive original lines"},
                "note": {"type": "string", "description": f"what was cut, at most {NOTE_MAX_CHARS} characters"},
            },
            ["item", "keep", "note"],
        ),
        _tool(
            "drop",
            "Remove items completely; a call and its output go together (the result names the ones added). "
            "Dropping the whole earlier group again with a new note replaces its note.",
            {
                "items": {"type": "array", "items": {"type": "integer"}},
                "note": {"type": "string", "description": f"one note for the whole group, at most {NOTE_MAX_CHARS} characters"},
            },
            ["items"],
        ),
        _tool(
            "read",
            "Show an item's original numbered lines.",
            {"item": {"type": "integer"}, "lines": _RANGE},
            ["item"],
        ),
        _tool("done", "Finish this part.", {}, []),
    ]


class _Surgery:
    """The state of one compaction: the originals, the edits so far, the tools that make them."""

    def __init__(self, agent: Any, items: list[Item], *, target_tokens: int, archive_dir: str, page_tokens: int):
        self.count = agent._count_tokens
        self.items = {item.number: item for item in items}
        self.lines: dict[int, list[str]] = {}
        self.continues: dict[int, list[bool]] = {}
        for item in items:
            self.lines[item.number], self.continues[item.number] = _units(item.text)
        self.base = {item.number: self.count(item.text) for item in items}
        self.tokens = dict(self.base)
        self.edits: dict[int, _Edit] = {}
        self.groups: list[_Group] = []
        self._shown: dict[int, int] = {}
        self.target = target_tokens
        self.archive_dir = archive_dir
        self.page_tokens = page_tokens
        # What the table of contents was planned to take (set with the parts) and how far the notes
        # of finished parts may stretch it; past that the table is shown without notes.
        self.toc_budget = 0
        self.notes_room = 0

    @property
    def total(self) -> int:
        return sum(self.tokens.values())

    def status(self) -> str:
        size = f"now ~{_k(self.total)} tokens, target ~{_k(self.target)}"
        return f"{size}: reached, call done unless something is still worth cutting" if self.total <= self.target else size

    def archive_path(self, number: int) -> str:
        return f"{self.archive_dir}/{number}.txt"

    def segmented(self, number: int) -> bool:
        return any(self.continues[number])

    # rendering for the surgeon

    def numbered(self, number: int, start: int, end: int) -> str:
        """Units start..end (1-based, inclusive) with their numbers; a continuing part is marked "+"."""
        width = len(str(len(self.lines[number])))
        return "\n".join(
            self._numbered_unit(number, index, width) for index in range(start, end + 1)
        )

    def _numbered_unit(self, number: int, index: int, width: int) -> str:
        mark = "+" if self.continues[number][index - 1] else "|"
        return f"{index:>{width}}{mark} {self.lines[number][index - 1]}"

    def header(self, number: int) -> str:
        item = self.items[number]
        units = len(self.lines[number])
        count = units - sum(self.continues[number])
        parts = [f"#{number} {_kind_text(item)}"]
        if item.label:
            parts.append(item.label)
        parts.append(f"{count} line{'' if count == 1 else 's'}")
        if self.segmented(number):
            parts.append(
                f"lines over {LONG_LINE_CHARS} characters are shown in numbered parts "
                f"({units} parts; + marks one that continues the line above)"
            )
        parts.append(f"~{_k(self.base[number])} tokens")
        line = " · ".join(parts)
        if item.pinned:
            return f"{line} [pinned — cannot be changed]"
        if item.kind == "person":
            return f"{line} [person — cannot be dropped]"
        return line

    def _toc_head(self, number: int) -> str:
        item = self.items[number]
        label = f" {item.label}" if item.label else ""
        return f"#{number} {_kind_text(item)}{label} ~{_k(self.base[number])}"

    def toc_line(self, number: int, *, notes: bool = True) -> str:
        """An item as the table of contents shows it; an edited one with its size before and now, so that
        the surgeon of a later part can see the work is done. A dropped group's note stands once, on its first item."""
        edit = self.edits.get(number)
        if edit is None:
            return self._toc_head(number)
        verb = "trimmed" if edit.action == "trim" else "dropped"
        note = f": {edit.note}" if notes and edit.note else ""
        return f"{self._toc_head(number)} -> ~{_k(self.tokens[number])} [{verb}{note}]"

    def toc_tokens(self) -> int:
        """The table's size with every item edited and no notes: what it can grow to without them."""
        return self.count("\n".join(f"{self._toc_head(number)} -> ~{_k(self.base[number])} [trimmed]" for number in self.items))

    def toc_text(self) -> str:
        """The table of contents now: with the notes of what was cut while they fit the room planned for them."""
        with_notes = "\n".join(self.toc_line(number) for number in self.items)
        if self.count(with_notes) <= self.toc_budget + self.notes_room:
            return with_notes
        return "\n".join(self.toc_line(number, notes=False) for number in self.items)

    def page(self, number: int, start: int, end: int) -> tuple[str, int]:
        """Units start..end numbered, as many as fit one page; (text, last unit shown).

        A unit is at most ``LONG_LINE_CHARS`` characters, so one is always shown whole and the
        page never overshoots by more than that.
        """
        width = len(str(len(self.lines[number])))
        used = 0
        last = start - 1
        for index in range(start, end + 1):
            cost = self.count(self._numbered_unit(number, index, width))
            if index > start and used + cost > self.page_tokens:
                break
            used += cost
            last = index
        return self.numbered(number, start, last), last

    def shown_tokens(self, number: int) -> int:
        """What the item costs the surgeon in full: its text with the numbers it is shown with."""
        if number not in self._shown:
            self._shown[number] = self.count(self.numbered(number, 1, len(self.lines[number])))
        return self._shown[number]

    def shown_cost(self, number: int, part_tokens: int) -> int:
        shown = self.shown_tokens(number)
        return shown if shown <= part_tokens else self.page_tokens

    def render(self, number: int, part_tokens: int) -> str:
        total = len(self.lines[number])
        if self.shown_tokens(number) <= part_tokens:
            return f"{self.header(number)}\n{self.numbered(number, 1, total)}"
        text, last = self.page(number, 1, total)
        more = (
            f"[{last + 1}-{total} are not shown here: read(item={number}, lines=[{last + 1}, {total}]) "
            "shows the next page]"
        )
        return f"{self.header(number)}\n{text}\n{more}"

    def parts(self, part_tokens: int) -> list[list[int]]:
        """The items in parts of at most *part_tokens*, evenly filled: the same number of parts a plain
        left-to-right fill makes, but its last part is not left with the scraps (a live run ended 45k + 5k).
        A tiny part costs the surgeon a full request, and a full table of contents, for nearly nothing."""
        costs = {number: self.shown_cost(number, part_tokens) for number in self.items}
        count = len(self._packed(costs, part_tokens))
        low = max(max(costs.values(), default=0), -(-sum(costs.values()) // count))
        high = part_tokens
        while low < high:
            middle = (low + high) // 2
            if len(self._packed(costs, middle)) == count:
                high = middle
            else:
                low = middle + 1
        return self._packed(costs, high)

    @staticmethod
    def _packed(costs: dict[int, int], limit: int) -> list[list[int]]:
        parts: list[list[int]] = [[]]
        used = 0
        for number, cost in costs.items():
            if parts[-1] and used + cost > limit:
                parts.append([])
                used = 0
            parts[-1].append(number)
            used += cost
        return parts

    # tools

    def run(self, call: ToolCall, room: int) -> tuple[str, bool]:
        """(the tool's result text, whether the surgeon finished the part).

        *room* is what is left of the surgeon's window in this conversation; a read must fit it.
        """
        try:
            arguments = decode_arguments(call.arguments)
        except json.JSONDecodeError:
            return "error: the arguments are not valid JSON; send the call again.", False
        if not isinstance(arguments, dict):
            return "error: the arguments must be a JSON object.", False
        if call.name == "done":
            return "ok: part finished.", True
        if call.name == "read":
            return self._read(arguments, room), False
        handler = {"trim": self._trim, "drop": self._drop}.get(call.name)
        if handler is None:
            return f"error: no tool named {call.name!r}; the tools are trim, drop, read, done.", False
        return handler(arguments), False

    def _item(self, value: Any) -> tuple[int | None, str]:
        if type(value) is not int or value not in self.items:
            return None, f"error: there is no item {value!r}; items are #{min(self.items)}..#{max(self.items)}."
        return value, ""

    def _note(self, value: Any, *, required: bool) -> tuple[str, str]:
        if value is None:
            value = ""
        if not isinstance(value, str):
            return "", "error: note must be a string."
        # One line: the "✂" mark is a single line everywhere, and the adapters take its header from it.
        note = " ".join(value.split())
        if required and not note:
            return "", "error: a note is required: say in a line what was cut and what came of it."
        if len(note) > NOTE_MAX_CHARS:
            return "", f"error: the note is {len(note)} characters, the limit is {NOTE_MAX_CHARS}; shorten it and send the call again."
        for match in _ITEM_CITATION_RE.finditer(note):
            if int(match.group(1)) in self.items:
                return "", (
                    f"error: the note cites {match.group(0)}, but the agent does not see item numbers; "
                    "name the thing instead (the file, the command, \"the later read\"). "
                    "If it is a real outside reference such as a PR number, write it without the #."
                )
        return note, ""

    def _ranges(self, number: int, value: Any) -> tuple[list[tuple[int, int]], str]:
        count = len(self.lines[number])
        if not isinstance(value, list):
            return [], "error: keep must be a list of [start, end] pairs, [] for none."
        pairs: list[tuple[int, int]] = []
        for entry in value:
            if (
                not isinstance(entry, (list, tuple))
                or len(entry) != 2
                or any(type(part) is not int for part in entry)
            ):
                return [], f"error: {entry!r} is not a [start, end] pair of integers."
            start, end = entry
            if not 1 <= start <= end <= count:
                return [], f"error: range [{start}, {end}] is not inside 1..{count} of #{number} (start <= end)."
            pairs.append((start, end))
        merged: list[tuple[int, int]] = []
        for start, end in sorted(pairs):
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged, ""

    def _trim(self, arguments: dict[str, Any]) -> str:
        number, error = self._item(arguments.get("item"))
        if number is None:
            return error
        item = self.items[number]
        if item.pinned:
            return f"error: #{number} is pinned and cannot be changed."
        if item.kind == "person" and self.base[number] < PASTE_MIN_TOKENS:
            return (
                f"error: #{number} is the person's message and is too short to trim "
                f"(only a paste of ~{PASTE_MIN_TOKENS}+ tokens may be); it stays as it is."
            )
        ranges, error = self._ranges(number, arguments.get("keep"))
        if error:
            return error
        note, error = self._note(arguments.get("note"), required=True)
        if error:
            return error
        count = len(self.lines[number])
        if ranges == [(1, count)]:
            return f"error: keep covers every line of #{number}, so nothing would be cut; keep fewer lines or leave it."
        candidate = _Edit("trim", ranges, note)
        size = self.count(self.trimmed_text(number, candidate))
        if size >= self.base[number]:
            return (
                f"error: trimmed, #{number} would be ~{size} tokens with the note and the marks, "
                f"not smaller than the original ~{self.base[number]}; leave it as it is."
            )
        restored = self._restore(number) if self._dropped(number) else []
        unchanged = self.edits.get(number) == candidate
        self.edits[number] = candidate
        self.tokens[number] = size
        if unchanged:
            return f"ok: #{number} was already trimmed exactly so; nothing changed. If no other cut is left, call done. {self.status()}"
        kept = ", ".join(f"{start}-{end}" for start, end in ranges) or "none"
        back = ""
        if restored:
            back = (
                f" It was dropped and is back; also back with it, whole: "
                f"{', '.join(self._describe(n) for n in restored if n != number) or 'nothing else'}."
                if len(restored) > 1
                else " It was dropped and is back."
            )
        return f"ok: #{number} trimmed, kept {kept} of {count}.{back} {self.status()}"

    def _drop(self, arguments: dict[str, Any]) -> str:
        value = arguments.get("items")
        if not isinstance(value, list) or not value:
            return "error: items must be a non-empty list of item numbers."
        group: list[int] = []
        for entry in value:
            number, error = self._item(entry)
            if number is None:
                return error
            if number not in group:
                group.append(number)
        note, error = self._note(arguments.get("note"), required=False)
        if error:
            return error
        added: list[int] = []
        staying: list[int] = []
        for number in list(group):
            partner = self.items[number].pair
            if partner is None or partner not in self.items or partner in group:
                continue
            edit = self.edits.get(partner)
            if edit is not None and edit.action == "trim":
                # Lines of the partner were chosen to stay, and a pair cannot be split: a drop that does not
                # name the partner must not undo that choice (a live run lost three trims of eight this way).
                group.remove(number)
                staying.append(number)
                continue
            group.append(partner)
            added.append(partner)
        stays = ""
        if staying:
            # No hint here that naming both would drop both: a live surgeon took it as advice and threw away
            # the lines it had just kept, under a note that said they were kept.
            pairs = ", ".join(f"#{n} beside #{self.items[n].pair}" for n in staying)
            stays = (
                f" These stay: {pairs}. You kept lines of the second of each pair, and neither half can stand "
                "alone. That is as it should be; there is nothing more to do about them."
            )
        if not group:
            return f"ok: nothing to drop.{stays} {self.status()}"
        for number in group:
            item = self.items[number]
            if item.pinned:
                return f"error: #{number} is pinned and cannot be dropped; nothing was dropped."
            if item.kind == "person":
                return f"error: #{number} is the person's message and cannot be dropped; nothing was dropped."
        large = [n for n in sorted(group) if self.base[n] >= LARGE_ITEM_TOKENS]
        held = ", ".join(f"{self.items[n].label or self.items[n].kind} (~{_k(self.base[n])})" for n in large)
        if large and not note:
            return f"error: nothing was dropped. This would remove {held} without a word: say in a note what it held."
        touched = [g for g in self.groups if g.items & set(group)]
        if touched:
            error = self._refuse_overlap(group, note, touched)
            if error:
                return error
        for earlier in touched:
            self.groups.remove(earlier)
        for number in group:
            for other in self.groups:
                other.items.discard(number)
        self.groups.append(_Group(set(group), note))
        self._sync_drops()
        said = ""
        if added:
            said = f" Also removed with them: {', '.join(self._describe(n) for n in sorted(added))}."
        if touched:
            said += " This replaced the earlier drop and its note."
        if large:
            said += (
                f" Gone with it: {held}. If the note does not say what that held, or the agent still needs it, "
                "correct it: trim it instead, or drop the group again with a fuller note."
            )
        said += stays
        return f"ok: dropped {', '.join(f'#{n}' for n in sorted(group))}.{said} {self.status()}"

    def _dropped(self, number: int) -> bool:
        edit = self.edits.get(number)
        return edit is not None and edit.action == "drop"

    def _describe(self, number: int) -> str:
        item = self.items[number]
        return f"#{number} ({_kind_text(item)}{' ' + item.label if item.label else ''})"

    def _refuse_overlap(self, group: list[int], note: str, touched: list[_Group]) -> str:
        """Dropping what is already dropped may only replace whole earlier groups, with a note of its own."""
        wanted = set(group)
        for earlier in touched:
            outside = sorted(earlier.items - wanted)
            if outside:
                everything = sorted(earlier.items | wanted)
                return (
                    f"error: {', '.join(f'#{n}' for n in sorted(earlier.items & wanted))} already dropped together with "
                    f"{', '.join(f'#{n}' for n in outside)}, with the note given then; nothing was changed. To correct it, "
                    f"drop the whole group again with a new note (items {', '.join(str(n) for n in everything)}), or "
                    "trim an item of it to bring it back."
                )
        if not note:
            return (
                "error: some of these are already dropped, with a note; a new drop of them replaces it, so it needs a "
                "note of its own. Nothing was changed."
            )
        return ""

    def _restore(self, number: int) -> list[int]:
        """Bring a dropped item back whole, with its pair; returns the items restored."""
        back = [number]
        partner = self.items[number].pair
        if partner is not None and self._dropped(partner):
            back.append(partner)
        for member in back:
            del self.edits[member]
            self.tokens[member] = self.base[member]
            for group in self.groups:
                group.items.discard(member)
        self.groups = [group for group in self.groups if group.items]
        self._sync_drops()
        return back

    def _sync_drops(self) -> None:
        """Each group's note sits on its first item that is still dropped, once; a group that is gone takes its note along."""
        for group in self.groups:
            first = min(group.items)
            for number in group.items:
                carries = number == first and bool(group.note)
                self.edits[number] = _Edit("drop", [], group.note if carries else "")
                self.tokens[number] = self.count(group.note) if carries else 0

    def _read(self, arguments: dict[str, Any], room: int) -> str:
        number, error = self._item(arguments.get("item"))
        if number is None:
            return error
        total = len(self.lines[number])
        window = arguments.get("lines")
        if window is None:
            start, end = 1, total
        elif (
            isinstance(window, list)
            and len(window) == 2
            and all(type(part) is int for part in window)
            and 1 <= window[0] <= window[1] <= total
        ):
            start, end = window
        else:
            return f"error: lines must be [start, end] inside 1..{total} of #{number}."
        text, last = self.page(number, start, end)
        if self.count(json.dumps(text, ensure_ascii=False)) > room:
            return "error: no room left for reading in this part; make your cuts and finish."
        more = (
            f"\n[showing {start}-{last} of the {start}-{end} asked; read(item={number}, lines=[{last + 1}, {end}]) continues]"
            if last < end
            else ""
        )
        return f"{self.header(number)}\n{text}{more}\n{self.status()}"

    # the result

    def kept_text(self, number: int, start: int, end: int) -> str:
        """Units start..end joined back: a continuing part follows its line without a newline."""
        pieces = []
        for index in range(start, end + 1):
            if index > start and not self.continues[number][index - 1]:
                pieces.append("\n")
            pieces.append(self.lines[number][index - 1])
        return "".join(pieces)

    def trimmed_text(self, number: int, edit: _Edit | None = None) -> str:
        edit = edit or self.edits[number]
        word = "part" if self.segmented(number) else "line"
        out = [f"✂ {edit.note} [original: {self.archive_path(number)}]"]
        for start, end in edit.ranges:
            out.append(_span(start, end, word))
            out.append(self.kept_text(number, start, end))
        return "\n".join(out)

    def changes(self) -> dict[int, ItemChange]:
        result: dict[int, ItemChange] = {}
        for number in sorted(self.edits):
            edit = self.edits[number]
            # The conversation the surgeon saw may carry a secret the agent's own record would have masked.
            text = redact_text(self.trimmed_text(number)) if edit.action == "trim" else None
            kept = tuple(edit.ranges) if edit.action == "trim" else ()
            result[number] = ItemChange(edit.action, text, redact_text(edit.note), self.archive_path(number), kept)
        return result

    def index_text(self) -> str:
        rows = []
        for number in sorted(self.edits):
            edit = self.edits[number]
            item = self.items[number]
            note = " ".join(edit.note.split()) or "no note"
            rows.append(f"#{number} {item.kind} · {item.label} · {'trimmed' if edit.action == 'trim' else 'dropped'} · {note}")
        return redact_text("\n".join(rows)) + "\n"


# ── the surgeon's own caller ────────────────────────────────────────────────


class _QuietUI:
    """The ``_ui`` the surgeon's calls see: nothing of it reaches the person's screen.

    ``_request_native_turn`` and what it calls push the model's reasoning, its tool calls and its
    "writing a call" progress to whatever UI they are given. The surgeon's are not the agent's own
    thoughts or actions, so they have nowhere to go; only errors and debug lines are kept, in the
    agent's debug log.
    """

    def __init__(self, report: Callable[[str], None]) -> None:
        self._report = report

    def debug_print(self, message: str) -> None:
        self._report(message)

    def print_error(self, message: str) -> None:
        self._report(message)

    def update_live(self, **_fields: Any) -> None:
        return None


class _SurgeonCaller:
    """What ``_request_native_turn`` reads as the agent, made for one compaction.

    The agent's client and cancel event are the agent's own, so Esc still stops a surgeon call;
    the rest that decides what the person sees or what is recorded is the surgeon's:

    - ``_ui`` is quiet and ``_narrator`` is none: no thinking panel, no call cards.
    - ``_run_id`` is none, so nothing is written to the session's exchange log or trajectories:
      those are the agent's own steps, and a surgeon request carries the whole conversation again.
    - ``config`` asks for ``SURGEON_EFFORT``; ``llm_session_id`` is its own, so a provider that
      keys its prompt cache on it does not mix the surgeon's prompts into the agent's.
    - the context ledger and ``_last_reasoning_seconds`` are its own: they are the agent's meter.

    Everything else (``_state``, the token counter, the session) is read through from the agent.
    Usage is still reported through the real agent, as kind "compact".
    """

    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self.config = dataclasses.replace(agent.config, reasoning_effort=SURGEON_EFFORT)
        self.client = agent.client
        self._ui = _QuietUI(getattr(agent._ui, "debug_print", lambda _message: None))
        self._narrator = None
        self._run_id = None
        self.llm_session_id = str(uuid.uuid4())
        self._context_ledger = ContextLedger()
        self._last_reasoning_seconds = 0.0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._agent, name)


# ── the run ─────────────────────────────────────────────────────────────────


def load_compact_prompt() -> str:
    from kernel.agent.system_prompt import _PROMPT_CACHE, _PROMPT_DIR

    if _PROMPT_KEY not in _PROMPT_CACHE:
        _PROMPT_CACHE[_PROMPT_KEY] = (_PROMPT_DIR / "compact_prompt.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE[_PROMPT_KEY]


def surgeon_window(agent: Any, model: str) -> int:
    """Tokens the surgeon's conversation may occupy: the same budget the agent uses for a model.

    ``AGENT_MAX_CONTEXT_TOKENS`` applies as it does for the agent's own calls. ``config.max_context_tokens``
    does not: it is an embedder's limit for the run's model, which is not this one.
    """
    budget = env_prompt_budget() or derived_prompt_budget(agent.config.provider, model)
    learned = learned_budget_for(model)
    return budget if learned is None else min(budget, learned)


def _next_compaction_id(session_root: Path, session: str) -> str:
    folder = session_root / ".kvist" / "compact" / session
    highest = 0
    if folder.is_dir():
        for entry in folder.iterdir():
            match = _COMPACTION_DIR_RE.fullmatch(entry.name)
            if match and entry.is_dir():
                highest = max(highest, int(match.group(1)))
    return f"c{highest + 1}"


# Without it a later part's surgeon re-reads and re-cuts the finished parts: a live run spent 12 calls and 40 seconds
# on part 1's items in part 2, and trimmed them the same way again.
_EARLIER_PARTS_DONE = (
    "{done} of this conversation are finished. in the table above an item cut there shows its size before and now "
    "and its note; an item with no mark was looked at and kept. the work now is the items of this part. do not "
    "go back to the finished ones unless something here changes the picture, for example a file that was read "
    "there is edited or read again here, so the earlier read has become stale: then cutting it is worth the calls."
)


# What may go depends on it: a live surgeon dropped two files in the middle of the request that was about them,
# and the agent read both again, so the compaction saved nothing.
_WORKING = (
    "the agent is in the middle of the person's latest request and goes on right after you. what it read and ran for "
    "that request is its working material: trim it to the parts the request still needs rather than drop it, or the "
    "agent will read it all again and nothing is saved. earlier, finished requests can be cut harder."
)
_ANSWERED = (
    "the person's latest request is answered and the next one is not known. keep what a later question may build on: "
    "decisions, results, what was changed and why. a file that was only read can be cut hard, it can be read again."
)


def _first_message(
    surgery: _Surgery, part: list[int], index: int, parts: list[list[int]], *, reason: str, part_tokens: int,
    working: bool,
) -> str:
    size = f"size now: ~{_k(surgery.total)} tokens, target: ~{_k(surgery.target)} tokens"
    lines = [f"why: {_REASONS[reason]}", size, _WORKING if working else _ANSWERED]
    if len(parts) > 1:
        lines.append(f"part {index + 1} of {len(parts)}")
        lines += ["", "table of contents of the whole conversation:", surgery.toc_text()]
        if index:
            lines += ["", _EARLIER_PARTS_DONE.format(done=f"part {index}" if index == 1 else f"parts 1-{index}")]
        lines += ["", f"items of this part (#{part[0]}..#{part[-1]}):"]
    lines.append("")
    lines.append("\n\n".join(surgery.render(number, part_tokens) for number in part))
    return "\n".join(lines)


_STATUS_IN_TEXT_RE = re.compile(r"error code:\s*(\d{3})", re.IGNORECASE)
_TRANSIENT_STATUSES = (408, 409, 429)
# A 429 that is a spent allowance or an empty account stays that way between retries.
_SPENT_MARKERS = ("insufficient", "plan usage", "payment required", "quota")


def _is_transient(error: Exception) -> bool:
    """Whether another try can help. The status code decides first: a gateway's 503 reads
    "Account authentication is unavailable", and the main loop's wording check would call it a bad key."""
    if agent_model.is_context_overflow_error(error):
        return False
    status = getattr(error, "status_code", None)
    if type(status) is not int:
        found = _STATUS_IN_TEXT_RE.search(str(error))
        status = int(found.group(1)) if found else None
    if status is None:
        return agent_model._should_retry_model_error(error)
    if status in _TRANSIENT_STATUSES or 500 <= status < 600:
        return not any(marker in str(error).casefold() for marker in _SPENT_MARKERS)
    return False


def _request_turn(agent: Any, caller: Any, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
    """One surgeon call, tried again after a transient provider error as often as the agent's own calls."""
    attempts = max(1, agent.config.max_retries)
    for attempt in range(1, attempts + 1):
        try:
            return agent_model._request_native_turn(caller, model, messages, tools)
        except RunCancelled:
            raise
        except Exception as error:
            if attempt == attempts or not _is_transient(error):
                raise CompactionFailed(redact_text(f"{type(error).__name__}: {error}")) from error
        # Waiting on the cancel event, not sleeping: Esc ends the wait.
        if agent._cancel_event.wait(agent.config.retry_base_delay * (2 ** (attempt - 1))):
            raise RunCancelled
    raise AssertionError("unreachable")


def _run_part(
    agent: Any, caller: Any, model: str, surgery: _Surgery, user_text: str, tools: list[dict[str, Any]],
    window: int, spend: _Spend, tick: Callable[[], None],
) -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": load_compact_prompt()},
        {"role": "user", "content": user_text},
    ]
    rounds_seen: set[tuple[tuple[str, str], ...]] = set()
    for _round in range(MAX_ROUNDS_PER_PART):
        tick()
        input_estimate = agent_model.native_input_tokens(agent, messages, tools)
        # The last guard: reads are refused when they do not fit (see below), but a part whose
        # conversation grew past the window ends with its valid edits kept.
        if _round and input_estimate > window:
            return
        started = time.monotonic()
        turn = _request_turn(agent, caller, model, messages, tools)
        output_text = turn.reasoning + turn.content + "".join(call.arguments for call in turn.tool_calls)
        cost = agent_model._emit_usage(
            agent,
            model=model,
            input_tokens=turn.input_tokens if turn.input_tokens is not None else input_estimate,
            output_tokens=turn.output_tokens if turn.output_tokens is not None else agent._count_tokens(output_text),
            kind="compact",
            duration_seconds=time.monotonic() - started,
            cache_read_tokens=turn.cache_read_tokens,
            cache_write_tokens=turn.cache_write_tokens,
            usage_source=turn.usage_source,
        )
        spend.calls += 1
        if cost is None:
            spend.priced = False
        else:
            spend.cost += cost
        reply = assistant_message(turn)
        messages.append(reply)
        if not turn.tool_calls:
            return
        # What the next request will hold: this one, the reply, and every result so far this round.
        used = input_estimate + agent._count_tokens(json.dumps(reply, ensure_ascii=False))
        finished = False
        for call in turn.tool_calls:
            text, done = surgery.run(call, window - used - int(window * REPLY_WINDOW_SHARE))
            answer = tool_message(call.call_id, text)
            # Measured as the next request is (native_input_tokens): escaped, so line breaks count.
            used += agent._count_tokens(json.dumps(answer, ensure_ascii=False))
            messages.append(answer)
            finished = finished or done
        # The same calls again get the same answers: the surgeon is going round in circles (a live run sent
        # one pair of trims some thirty times, until the round limit). What it cut so far is valid.
        this_round = tuple((call.name, call.arguments) for call in turn.tool_calls)
        if finished or this_round in rounds_seen:
            return
        rounds_seen.add(this_round)


def _write_archives(session_root: Path, session: str, compaction_id: str, surgery: _Surgery) -> None:
    folder = session_root / ".kvist" / "compact" / session / compaction_id
    try:
        folder.mkdir(parents=True, mode=0o700)
        for number in surgery.edits:
            item = surgery.items[number]
            # Like everything else Kvist writes to disk, the archive is redacted.
            content = redact_text(f"#{number} {item.kind} · {item.label}\n\n{item.text}").encode("utf-8")
            update_private_bytes(folder / f"{number}.txt", lambda _current, data=content: data, boundary=session_root)
        index = surgery.index_text().encode("utf-8")
        update_private_bytes(folder / "index.txt", lambda _current: index, boundary=session_root)
    except (OSError, RuntimeError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        raise CompactionFailed(f"could not archive the originals: {error}") from error


def _check_items(items: list[Item]) -> None:
    numbers = [item.number for item in items]
    if numbers != sorted(set(numbers)):
        raise ValueError("item numbers must be unique and ascending")
    known = set(numbers)
    for item in items:
        if item.kind not in _KINDS:
            raise ValueError(f"unknown item kind {item.kind!r}")
        if item.pair is not None and item.pair not in known:
            raise ValueError(f"item #{item.number} is paired with unknown #{item.pair}")


def _plan_parts(surgery: _Surgery, window: int) -> tuple[list[list[int]], int]:
    """The parts and what one part's items may take.

    With more than one part every request also carries the table of contents of all items, so
    it comes out of the part's share; a table that alone fills the window cannot be worked with.
    """
    part_tokens = int(window * PART_WINDOW_SHARE)
    surgery.page_tokens = max(1, part_tokens // 2)
    parts = surgery.parts(part_tokens)
    if len(parts) == 1:
        return parts, part_tokens
    contents = surgery.toc_tokens()
    if contents > part_tokens:
        raise CompactionFailed(
            f"the table of contents of {len(surgery.items)} items (~{contents} tokens) does not fit the surgeon's window"
        )
    surgery.toc_budget = contents
    surgery.notes_room = window // 10
    part_tokens = max(part_tokens - contents, part_tokens // 4)
    surgery.page_tokens = max(1, part_tokens // 2)
    return surgery.parts(part_tokens), part_tokens


def compact(
    agent: Any, items: list[Item], *, reason: str, target_tokens: int, session_root: Path, session: str,
    progress: Callable[[int, int, int, int], None] | None = None,
    compaction_id: str | None = None,
    working: bool = True,
) -> CompactionResult:
    """Cut *items* down toward *target_tokens*; raises CompactionFailed with nothing written.

    ``progress(part, parts, tokens, cuts)`` is called at the start of every round of the surgeon's calls: the
    part it is on, how many there are, what the conversation comes to now and how many items are cut so far.
    ``compaction_id`` is the id the person was already told (the next free one when omitted). ``working`` says
    whether the agent is still at the person's latest request, which the surgeon is told: it decides what may go.
    """
    if reason not in _REASONS:
        raise ValueError(f"reason must be one of {sorted(_REASONS)}")
    if not session or Path(session).name != session or session in (".", ".."):
        raise ValueError(f"session must be a single folder name, got {session!r}")
    _check_items(items)
    model = agent.config.compact_model or agent.config.fast_model
    if not model:
        raise CompactionFailed("no model for compaction: neither compact_model nor fast_model is set")
    compaction_id = compaction_id or _next_compaction_id(session_root, session)
    window = surgeon_window(agent, model)
    surgery = _Surgery(
        agent,
        items,
        target_tokens=target_tokens,
        archive_dir=f".kvist/compact/{session}/{compaction_id}",
        page_tokens=1,
    )
    tokens_before = surgery.total
    tools = surgeon_tools()
    spend = _Spend()
    caller = _SurgeonCaller(agent)
    parts, part_tokens = _plan_parts(surgery, window)
    for index, part in enumerate(parts):
        text = _first_message(surgery, part, index, parts, reason=reason, part_tokens=part_tokens, working=working)

        def tick(index: int = index) -> None:
            if progress is not None:
                progress(index + 1, len(parts), surgery.total, len(surgery.edits))

        _run_part(agent, caller, model, surgery, text, tools, window, spend, tick)
    if surgery.edits:
        _write_archives(session_root, session, compaction_id, surgery)
    changes = surgery.changes()
    return CompactionResult(
        compaction_id=compaction_id,
        changes=changes,
        tokens_before=tokens_before,
        tokens_after=surgery.total,
        calls=spend.calls,
        cost_usd=spend.cost if spend.priced and spend.calls else None,
        archive_dir=surgery.archive_dir,
        person_trimmed=any(
            change.action == "trim" and surgery.items[number].kind == "person" for number, change in changes.items()
        ),
    )
