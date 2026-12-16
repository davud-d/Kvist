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

import json
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kernel.agent import agent_model
from kernel.agent.agent_state import RunCancelled
from kernel.agent.native_tools import ToolCall, assistant_message, decode_arguments, tool_message
from kernel.context.context_budget import derived_prompt_budget, env_prompt_budget, learned_budget_for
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
# Longer than this a note is a retelling, which is not what it is for. Never cut for the surgeon.
NOTE_MAX_CHARS = 400

_REASONS = {
    "limit": "the conversation reached the context limit",
    "command": "the person ran /compact",
}
_COMPACTION_DIR_RE = re.compile(r"c(\d+)")
_PROMPT_KEY = "compact"


class CompactionFailed(RuntimeError):
    """The surgeon could not complete; nothing was written and the conversation is unchanged."""


@dataclass(slots=True)
class Item:
    number: int  # shown to the surgeon as #N, unique, ascending in conversation order
    kind: str  # "person" | "agent" | "call" | "output"
    label: str  # one line, e.g. "run_shell: pytest kernel/tests"
    text: str
    pair: int | None = None  # a call's output item and vice versa: dropping one drops both
    pinned: bool = False  # never touched (e.g. a skill attach result: the only copy of its instructions)


@dataclass(slots=True)
class ItemChange:
    action: str  # "trim" | "drop"
    text: str | None  # the item's new text for "trim"; None for "drop"
    note: str  # the surgeon's note ("" allowed only for drop)
    archive: str  # path of the archived original, relative to the session root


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
class _Spend:
    calls: int = 0
    cost: float = 0.0
    priced: bool = True


# ── formatting ──────────────────────────────────────────────────────────────


def _k(tokens: int) -> str:
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else str(tokens)


def _split(text: str) -> list[str]:
    lines = text.split("\n")
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    return lines


def _span(start: int, end: int) -> str:
    return f"[line {start}]" if start == end else f"[lines {start}-{end}]"


def _kind_text(item: Item) -> str:
    if item.kind == "output" and item.pair is not None:
        return f"output of #{item.pair}"
    return item.kind


def _numbered(lines: list[str], first: int, width: int) -> str:
    return "\n".join(f"{first + offset:>{width}}| {line}" for offset, line in enumerate(lines))


def compaction_notice(result: CompactionResult, reason: str) -> str:
    """What the main agent is told, once, where the compaction happened."""
    why = _REASONS.get(reason, reason)
    folder = result.archive_dir or ".kvist/compact/"
    complete = (
        "the person's own words are complete; long pastes in their messages may be cut."
        if result.person_trimmed
        else "the person's messages are complete."
    )
    return (
        "== context compacted ==\n"
        f"reason: {why}\n"
        f"before: {_k(result.tokens_before)} tokens · after: {_k(result.tokens_after)} tokens\n"
        "\n"
        "parts of this conversation were cut. every cut is marked ✂ with a short note\n"
        f"and the path of the archived original under {folder}/. the notes are\n"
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
            "Keep these original line ranges of an item word for word and cut the rest. keep=[] leaves only the note.",
            {
                "item": {"type": "integer"},
                "keep": {"type": "array", "items": _RANGE, "description": "[[start, end], ...] inclusive original lines"},
                "note": {"type": "string", "description": f"what was cut, at most {NOTE_MAX_CHARS} characters"},
            },
            ["item", "keep", "note"],
        ),
        _tool(
            "drop",
            "Remove items completely; a call and its output go together.",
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
        self.lines = {item.number: _split(item.text) for item in items}
        self.base = {item.number: self.count(item.text) for item in items}
        self.tokens = dict(self.base)
        self.edits: dict[int, _Edit] = {}
        self._shown: dict[int, int] = {}
        self.target = target_tokens
        self.archive_dir = archive_dir
        self.page_tokens = page_tokens

    @property
    def total(self) -> int:
        return sum(self.tokens.values())

    def status(self) -> str:
        return f"now ~{_k(self.total)} tokens, target ~{_k(self.target)}"

    def archive_path(self, number: int) -> str:
        return f"{self.archive_dir}/{number}.txt"

    # rendering for the surgeon

    def header(self, number: int) -> str:
        item = self.items[number]
        count = len(self.lines[number])
        parts = [f"#{number} {_kind_text(item)}"]
        if item.label:
            parts.append(item.label)
        parts += [f"{count} line{'' if count == 1 else 's'}", f"~{_k(self.base[number])} tokens"]
        line = " · ".join(parts)
        if item.pinned:
            return f"{line} [pinned — cannot be changed]"
        if item.kind == "person":
            return f"{line} [person — cannot be dropped]"
        return line

    def toc_line(self, number: int) -> str:
        item = self.items[number]
        edit = self.edits.get(number)
        state = "" if edit is None else " [trimmed]" if edit.action == "trim" else " [dropped]"
        label = f" {item.label}" if item.label else ""
        return f"#{number} {item.kind}{label} ~{_k(self.base[number])}{state}"

    def page(self, number: int, start: int, end: int) -> tuple[str, int]:
        """Lines start..end numbered, as many as fit one page; (text, last line shown). Never cuts a line."""
        lines = self.lines[number]
        width = len(str(len(lines)))
        used = 0
        last = start - 1
        for index in range(start, end + 1):
            cost = self.count(f"{index:>{width}}| {lines[index - 1]}")
            if index > start and used + cost > self.page_tokens:
                break
            used += cost
            last = index
        return _numbered(lines[start - 1:last], start, width), last

    def shown_tokens(self, number: int) -> int:
        """What the item costs the surgeon in full: its text with the line numbers it is shown with."""
        if number not in self._shown:
            lines = self.lines[number]
            self._shown[number] = self.count(_numbered(lines, 1, len(str(len(lines)))))
        return self._shown[number]

    def shown_cost(self, number: int, part_tokens: int) -> int:
        shown = self.shown_tokens(number)
        return shown if shown <= part_tokens else self.page_tokens

    def render(self, number: int, part_tokens: int) -> str:
        if self.shown_tokens(number) <= part_tokens:
            body = _numbered(self.lines[number], 1, len(str(len(self.lines[number]))))
            return f"{self.header(number)}\n{body}"
        total = len(self.lines[number])
        text, last = self.page(number, 1, total)
        more = (
            f"[lines {last + 1}-{total} are not shown here: read(item={number}, lines=[{last + 1}, {total}]) "
            "shows the next page]"
        )
        return f"{self.header(number)}\n{text}\n{more}"

    def parts(self, part_tokens: int) -> list[list[int]]:
        parts: list[list[int]] = [[]]
        used = 0
        for number in self.items:
            cost = self.shown_cost(number, part_tokens)
            if parts[-1] and used + cost > part_tokens:
                parts.append([])
                used = 0
            parts[-1].append(number)
            used += cost
        return parts

    # tools

    def run(self, call: ToolCall) -> tuple[str, bool]:
        """(the tool's result text, whether the surgeon finished the part)."""
        try:
            arguments = decode_arguments(call.arguments)
        except json.JSONDecodeError:
            return "error: the arguments are not valid JSON; send the call again.", False
        if not isinstance(arguments, dict):
            return "error: the arguments must be a JSON object.", False
        handlers = {"trim": self._trim, "drop": self._drop, "read": self._read}
        if call.name == "done":
            return "ok: part finished.", True
        handler = handlers.get(call.name)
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
        note = value.strip()
        if required and not note:
            return "", "error: a note is required: say in a line what was cut and what came of it."
        if len(note) > NOTE_MAX_CHARS:
            return "", f"error: the note is {len(note)} characters, the limit is {NOTE_MAX_CHARS}; shorten it and send the call again."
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
                return [], f"error: range [{start}, {end}] is not inside lines 1..{count} of #{number} (start <= end)."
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
        edit = self.edits.get(number)
        if edit is not None and edit.action == "drop":
            return f"error: #{number} is already dropped."
        ranges, error = self._ranges(number, arguments.get("keep"))
        if error:
            return error
        note, error = self._note(arguments.get("note"), required=True)
        if error:
            return error
        count = len(self.lines[number])
        if ranges == [(1, count)]:
            return f"error: keep covers every line of #{number}, so nothing would be cut; keep fewer lines or leave it."
        self.edits[number] = _Edit("trim", ranges, note)
        self.tokens[number] = self.count(self.trimmed_text(number))
        kept = ", ".join(f"{start}-{end}" for start, end in ranges) or "none"
        return f"ok: #{number} trimmed, kept lines {kept} of {count}. {self.status()}"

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
        for number in list(group):
            partner = self.items[number].pair
            if partner is not None and partner in self.items and partner not in group:
                group.append(partner)
                added.append(partner)
        for number in group:
            item = self.items[number]
            if item.pinned:
                return f"error: #{number} is pinned and cannot be dropped; nothing was dropped."
            if item.kind == "person":
                return f"error: #{number} is the person's message and cannot be dropped; nothing was dropped."
        # The note goes on the first item named, so an adapter places it once.
        first = min(group)
        for number in group:
            self.edits[number] = _Edit("drop", [], note if number == first else "")
            self.tokens[number] = self.count(note) if number == first and note else 0
        said = f" (with its pair: {', '.join(f'#{n}' for n in added)})" if added else ""
        return f"ok: dropped {', '.join(f'#{n}' for n in sorted(group))}{said}. {self.status()}"

    def _read(self, arguments: dict[str, Any]) -> str:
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
        more = (
            f"\n[showing lines {start}-{last} of the {start}-{end} asked; read(item={number}, lines=[{last + 1}, {end}]) continues]"
            if last < end
            else ""
        )
        return f"{self.header(number)}\n{text}{more}\n{self.status()}"

    # the result

    def trimmed_text(self, number: int) -> str:
        edit = self.edits[number]
        lines = self.lines[number]
        out = [f"✂ {edit.note} [original: {self.archive_path(number)}]"]
        for start, end in edit.ranges:
            out.append(_span(start, end))
            out.extend(lines[start - 1:end])
        return "\n".join(out)

    def changes(self) -> dict[int, ItemChange]:
        result: dict[int, ItemChange] = {}
        for number in sorted(self.edits):
            edit = self.edits[number]
            text = self.trimmed_text(number) if edit.action == "trim" else None
            result[number] = ItemChange(edit.action, text, edit.note, self.archive_path(number))
        return result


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


def _first_message(
    surgery: _Surgery, part: list[int], index: int, parts: list[list[int]], *, reason: str, part_tokens: int
) -> str:
    size = f"size now: ~{_k(surgery.total)} tokens, target: ~{_k(surgery.target)} tokens"
    lines = [f"why: {_REASONS[reason]}", size]
    if len(parts) > 1:
        lines.append(f"part {index + 1} of {len(parts)}")
        lines += ["", "table of contents of the whole conversation:"]
        lines += [surgery.toc_line(number) for number in surgery.items]
        lines += ["", f"items of this part (#{part[0]}..#{part[-1]}):"]
    lines.append("")
    lines.append("\n\n".join(surgery.render(number, part_tokens) for number in part))
    return "\n".join(lines)


def _run_part(
    agent: Any, model: str, surgery: _Surgery, user_text: str, tools: list[dict[str, Any]], window: int, spend: _Spend
) -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": load_compact_prompt()},
        {"role": "user", "content": user_text},
    ]
    for _round in range(MAX_ROUNDS_PER_PART):
        input_estimate = agent_model.native_input_tokens(agent, messages, tools)
        # Reads grow the conversation; a part that no longer fits ends with its valid edits kept.
        if _round and input_estimate > window:
            return
        started = time.monotonic()
        try:
            turn = agent_model._request_native_turn(agent, model, messages, tools, kind="compact")
        except RunCancelled:
            raise
        except Exception as error:
            raise CompactionFailed(redact_text(f"{type(error).__name__}: {error}")) from error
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
        messages.append(assistant_message(turn))
        if not turn.tool_calls:
            return
        finished = False
        for call in turn.tool_calls:
            text, done = surgery.run(call)
            messages.append(tool_message(call.call_id, text))
            finished = finished or done
        if finished:
            return


def _write_archives(session_root: Path, session: str, compaction_id: str, surgery: _Surgery) -> None:
    folder = session_root / ".kvist" / "compact" / session / compaction_id
    try:
        folder.mkdir(parents=True, mode=0o700)
        for number in surgery.edits:
            item = surgery.items[number]
            content = f"#{number} {item.kind} · {item.label}\n\n{item.text}".encode("utf-8")
            update_private_bytes(folder / f"{number}.txt", lambda _current, data=content: data, boundary=session_root)
    except (OSError, RuntimeError) as error:
        shutil.rmtree(folder, ignore_errors=True)
        raise CompactionFailed(f"could not archive the originals: {error}") from error


def _check_items(items: list[Item]) -> None:
    numbers = [item.number for item in items]
    if numbers != sorted(set(numbers)):
        raise ValueError("item numbers must be unique and ascending")
    known = set(numbers)
    for item in items:
        if item.kind not in ("person", "agent", "call", "output"):
            raise ValueError(f"unknown item kind {item.kind!r}")
        if item.pair is not None and item.pair not in known:
            raise ValueError(f"item #{item.number} is paired with unknown #{item.pair}")


def compact(
    agent: Any, items: list[Item], *, reason: str, target_tokens: int, session_root: Path, session: str
) -> CompactionResult:
    """Cut *items* down toward *target_tokens*; raises CompactionFailed with nothing written."""
    if reason not in _REASONS:
        raise ValueError(f"reason must be one of {sorted(_REASONS)}")
    if not session or Path(session).name != session or session in (".", ".."):
        raise ValueError(f"session must be a single folder name, got {session!r}")
    _check_items(items)
    model = agent.config.compact_model or agent.config.fast_model
    if not model:
        raise CompactionFailed("no model for compaction: neither compact_model nor fast_model is set")
    compaction_id = _next_compaction_id(session_root, session)
    window = surgeon_window(agent, model)
    part_tokens = int(window * PART_WINDOW_SHARE)
    surgery = _Surgery(
        agent,
        items,
        target_tokens=target_tokens,
        archive_dir=f".kvist/compact/{session}/{compaction_id}",
        # A read page is about a quarter of the window: two fit beside a part of items.
        page_tokens=max(1, part_tokens // 2),
    )
    tokens_before = surgery.total
    tools = surgeon_tools()
    spend = _Spend()
    parts = surgery.parts(part_tokens)
    for index, part in enumerate(parts):
        text = _first_message(surgery, part, index, parts, reason=reason, part_tokens=part_tokens)
        _run_part(agent, model, surgery, text, tools, window, spend)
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
