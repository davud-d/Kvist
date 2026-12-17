# -*- coding: utf-8 -*-
"""A run's conversation as the items the compaction surgeon cuts, and its result applied back.

``to_items`` reads ``state.native_messages`` (both protocols keep the run's conversation in that
one list) and returns the numbered items with whatever is needed to apply a result; ``apply``
returns a NEW message list, so a failure anywhere leaves the run's own list untouched.

What is an item, and what may be cut:

- System messages are not items and are never changed.
- A user message the runtime wrote (``RUNTIME_KEY``) is "runtime". Any other user message is the
  person's: that includes every message of a session written before the key existed.
- A turn prompt (``agent_context.build_runtime_prompt``) mixes the person's request with runtime
  blocks, so it is split into consecutive items that concatenate back to it exactly: the head
  (system facts and the history of earlier turns, which holds the person's words), the request, and
  the tail (runtime state). The headers are found so that a mistake puts MORE text under the
  person's protection, never less.
- Assistant text is "agent"; a native call is "call" and its tool message "output", paired.
- Pinned, never offered for cutting: skill attach results (the only copy of a skill's instructions),
  everything after the last assistant message (the model has not read it yet), calls whose
  arguments do not parse, and on the text protocol the assistant messages that contain calls.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from kernel.agent.compaction import (
    CompactionResult,
    Item,
    ItemChange,
    _units,
    compaction_notice,
)
from kernel.agent.native_tools import RUNTIME_KEY, decode_arguments, runtime_message
from kernel.llm.anthropic_wire import THINKING_KEY
from kernel.protocol.parser import parse_model_response
from kernel.sandbox.executor import UNTRUSTED_CONTENT_NOTICE
from kernel.sandbox.redaction import defang_prompt_boundary_tags

_PROMPT_START = "system environment:\n"
_TASK_HEADER = re.compile(r"^user task:$", re.MULTILINE)
_STEP_HEADER = re.compile(r"^step: \d+$", re.MULTILINE)
_BLOCK_OPEN = "<UNTRUSTED_TOOL_OUTPUT "
_BLOCK_CLOSE = "</UNTRUSTED_TOOL_OUTPUT>"
# A string this long, or with a line break, is shown to the surgeon as a block of real lines.
_BLOCK_STRING_CHARS = 200
# The tools whose result IS the person's answer or decision: a question put to them, a plan they were asked
# about, the choice of a plan or of best-of. Their answers exist nowhere else in the conversation.
_PERSON_TOOLS = frozenset({"ask_user", "offer_plan", "propose_plan", "offer_best_of"})
# What the runtime's own words say when the person (or the permission classifier acting for them) decided
# something: a command, a change, a read or a deletion declined (executor, terminal, approvals), a plan or
# best-of answered. They are looked for ONLY where the runtime speaks: an answer that is not a tool result
# block, and in a block the error, status and decision fields below. Never in content, stdout, stderr, matches
# or fetched text: a file that quotes "the person declined" (Kvist's own executor does) must not pin itself.
_PERSON_MARKERS = (
    "the person declined",
    "the person said no",
    "said no to what",
    "the person did not accept",
    "the person chose",
    "the person wants a plan",
    "the person accepted",
    "classifier declined",
)
# The fields of a result's JSON in which the runtime states an outcome, as feedback_to_detail and the
# services of plugins/services.py build them: the normalized error, and from the data a status, a decision
# or an approval, the answer, the reason and the note.
_SPOKEN_FIELDS = ("normalized_error",)
_SPOKEN_DATA_FIELDS = ("status", "note", "decision", "answer", "reason", "error")
_PERSON_STATUSES = ("answered", "no_interactive_user")
# An argument shown in a call's label; longer ones are what the surgeon trims, not what names the call.
_LABEL_ARGUMENT_CHARS = 80
_STAGE = "stage"
# A message may carry its own (head, request, tail) split (a chat message, whose request is the person's words
# between the runtime's facts and the runtime's mentions). It counts only while the three still join back to
# the content: a message the surgeon has since trimmed no longer matches its split and is read as one piece.
SPLIT_KEY = "kvist_split"


@dataclass(slots=True)
class _Wrapper:
    opening: str  # the opening tag line, with its newline
    notice: str  # the untrusted-content line the runtime adds for untrusted data, with its newline, or ""
    suffix: str  # what the runtime wrote after the closing tag


@dataclass(slots=True)
class _Slot:
    """Where an item lives in the conversation."""

    part: str  # "whole" | "head" | "request" | "tail" | "text" | "call" | "output"
    message: int
    call: int = -1  # position in the assistant message's tool_calls
    call_id: str = ""
    owner: int = -1  # an output's call's message: where a note about the pair belongs
    path: tuple[str | int, ...] = ()  # where in a call's arguments the item's text is
    arguments: Any = None  # a call's decoded arguments
    wrapper: _Wrapper | None = None
    # A read_file output: (the file line its content starts at, how many lines of the shown text come before
    # the content), and the text shown, so a trim can name the kept lines by the file's own numbers.
    read: tuple[int, int] | None = None
    shown: str = ""


@dataclass(slots=True)
class Conversation:
    items: list[Item]
    native: bool
    messages: list[dict[str, Any]]
    slots: dict[int, _Slot] = field(default_factory=dict)
    # A split turn prompt's three parts, by message index.
    prompts: dict[int, tuple[str, str, str]] = field(default_factory=dict)


# ── turn prompts ────────────────────────────────────────────────────────────


def split_turn_prompt(text: str) -> tuple[str, str, str] | None:
    """(head, request, tail) of a turn prompt, which concatenate back to *text*; None when it is not one.

    The request starts at the FIRST ``user task:`` header and ends at the LAST ``step: <n>`` header after it.
    The person can type both lines, but the real step header comes after all of the person's words, so a
    typed one is never the last. When a header is missing or a tool result quotes one, the cut falls
    later (more text counted as the request), which only protects more.
    """
    from kernel.agent.system_prompt import message_ethics

    # Prompts written before the ethics note open straight with the environment.
    opening = text.removeprefix(message_ethics() + "\n\n")
    if not opening.startswith(_PROMPT_START):
        return None
    task = _TASK_HEADER.search(text)
    if task is None:
        return None
    steps = list(_STEP_HEADER.finditer(text, task.end()))
    if not steps:
        return None
    step = steps[-1]
    return text[: task.start()], text[task.start() : step.start()], text[step.start() :]


def _declared_split(message: dict[str, Any], content: str) -> tuple[str, str, str] | None:
    declared = message.get(SPLIT_KEY)
    if isinstance(declared, tuple) and len(declared) == 3 and "".join(declared) == content:
        return declared
    return None


# ── tool output, as the surgeon reads it ────────────────────────────────────


def _split_wrapper(content: str) -> tuple[_Wrapper | None, str]:
    """The ``<UNTRUSTED_TOOL_OUTPUT>`` block's parts and its body; (None, content) for an unwrapped answer."""
    if not content.startswith(_BLOCK_OPEN):
        return None, content
    newline = content.find("\n")
    if newline < 0 or not content[:newline].endswith(">"):
        return None, content
    opening = content[: newline + 1]
    closing = content.rfind(_BLOCK_CLOSE)
    if closing < newline:
        body, suffix = content[newline + 1 :], ""
    else:
        body, suffix = content[newline + 1 : closing].removesuffix("\n"), content[closing + len(_BLOCK_CLOSE) :]
    notice = ""
    if body.startswith(UNTRUSTED_CONTENT_NOTICE + "\n"):
        notice = UNTRUSTED_CONTENT_NOTICE + "\n"
        body = body[len(notice) :]
    return _Wrapper(opening, notice, suffix), body


def _is_block(value: str) -> bool:
    return "\n" in value or len(value) > _BLOCK_STRING_CHARS


def _shown(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _flatten(path: str, value: Any, lines: list[str], blocks: list[tuple[str, str]]) -> None:
    if isinstance(value, dict) and value:
        for key, inner in value.items():
            _flatten(f"{path}.{key}" if path else str(key), inner, lines, blocks)
    elif isinstance(value, list) and any(isinstance(item, (dict, list)) or (isinstance(item, str) and _is_block(item)) for item in value):
        for index, inner in enumerate(value):
            _flatten(f"{path}[{index}]", inner, lines, blocks)
    elif isinstance(value, str) and _is_block(value):
        blocks.append((path, value))
    else:
        lines.append(f"{path}: {_shown(value)}")


def _render_payload(payload: dict[str, Any]) -> tuple[str, int, str, dict[str, Any]]:
    """The executor's result as lines: short fields first, then each long text with its real line breaks.

    Returns the text, how many lines come before the first long text's own lines, that text's name, and the
    data dict.
    """
    lines: list[str] = []
    blocks: list[tuple[str, str]] = []
    data: dict[str, Any] = {}
    for key, value in payload.items():
        if key == "data" and isinstance(value, dict):
            data = value
            for inner_key, inner in value.items():
                if inner_key == "notice" and inner == UNTRUSTED_CONTENT_NOTICE:
                    continue  # the wrapper says it already
                _flatten(str(inner_key), inner, lines, blocks)
        else:
            _flatten(str(key), value, lines, blocks)
    text = list(lines)
    first_block = len(text) + 1 if blocks else 0
    for path, value in blocks:
        text.append(f"{path}:")
        text.extend(value.split("\n"))
    return "\n".join(text), first_block, blocks[0][0] if blocks else "", data


def _decode_output(content: str) -> tuple[str, _Wrapper | None, tuple[int, int] | None, bool]:
    """(the text the surgeon sees, the wrapper to restore, where a read_file's content starts, whether a person spoke)."""
    wrapper, body = _split_wrapper(content)
    if wrapper is None:
        return content, None, None, _mentions_person(content)
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body, wrapper, None, _mentions_person(wrapper.suffix)
    if not isinstance(payload, dict):
        return body, wrapper, None, _mentions_person(wrapper.suffix)
    text, before_content, first_block, data = _render_payload(payload)
    person = _mentions_person(wrapper.suffix) or _person_in_fields(payload, data)
    if payload.get("action_type") == "read_file" and first_block == "content":
        start = data.get("start_line", 1)
        return text, wrapper, (start if type(start) is int else 1, before_content), person
    return text, wrapper, None, person


# ── tool calls ──────────────────────────────────────────────────────────────


def _longest_string(value: Any, path: tuple[str | int, ...] = ()) -> tuple[int, tuple[str | int, ...]] | None:
    if isinstance(value, str):
        return len(value), path
    if isinstance(value, dict):
        children = [(key, inner) for key, inner in value.items()]
    elif isinstance(value, list):
        children = list(enumerate(value))
    else:
        return None
    best = None
    for key, inner in children:
        found = _longest_string(inner, (*path, key))
        if found is not None and (best is None or found[0] > best[0]):
            best = found
    return best


def _at(value: Any, path: tuple[str | int, ...]) -> Any:
    for key in path:
        value = value[key]
    return value


def _with_text(arguments: Any, path: tuple[str | int, ...], text: str) -> Any:
    """A copy of *arguments* with the string at *path* replaced; the shape stays the same."""
    if not path:
        return text
    key, rest = path[0], path[1:]
    if isinstance(arguments, dict):
        return {name: (_with_text(inner, rest, text) if name == key else inner) for name, inner in arguments.items()}
    return [_with_text(inner, rest, text) if index == key else inner for index, inner in enumerate(arguments)]


def _call_label(name: str, arguments: Any) -> str:
    parts = [name]
    if isinstance(arguments, dict):
        for key, value in arguments.items():
            if key == _STAGE:
                continue
            shown = _shown(value)
            if len(shown) <= _LABEL_ARGUMENT_CHARS and "\n" not in shown:
                parts.append(f"{key}={shown}")
    return " ".join(parts)


# ── building the items ──────────────────────────────────────────────────────


class _Builder:
    def __init__(self, messages: list[dict[str, Any]], native: bool, answered: bool) -> None:
        self.messages = messages
        self.native = native
        self.items: list[Item] = []
        self.slots: dict[int, _Slot] = {}
        self.prompts: dict[int, tuple[str, str, str]] = {}
        self.open_calls: dict[str, Item] = {}
        # With an answer after the last message, the model has read all of it.
        self.last_assistant = len(messages) if answered else max(
            (index for index, message in enumerate(messages) if message.get("role") == "assistant"), default=-1
        )
        self.newest_prompt = max(
            (
                index
                for index, message in enumerate(messages)
                if self._is_turn_prompt(message)
            ),
            default=-1,
        )

    @staticmethod
    def _is_turn_prompt(message: dict[str, Any]) -> bool:
        content = message.get("content")
        return (
            message.get("role") == "user"
            and RUNTIME_KEY not in message
            and isinstance(content, str)
            and split_turn_prompt(content) is not None
        )

    def add(self, kind: str, label: str, text: str, slot: _Slot, *, pinned: bool = False) -> Item:
        item = Item(len(self.items) + 1, kind, label, text, pinned=pinned)
        self.items.append(item)
        self.slots[item.number] = slot
        return item

    def build(self) -> Conversation:
        for index, message in enumerate(self.messages):
            role = message.get("role")
            if role == "user":
                self.user(index, message)
            elif role == "assistant":
                self.assistant(index, message)
            elif role == "tool":
                self.tool(index, message)
        # A call nothing answered is not offered for cutting: dropping it alone would break the pairing.
        for item in self.open_calls.values():
            item.pinned = True
        return Conversation(self.items, self.native, self.messages, self.slots, self.prompts)

    def user(self, index: int, message: dict[str, Any]) -> None:
        content = message.get("content")
        unseen = index > self.last_assistant
        if not isinstance(content, str):
            parts = content if isinstance(content, list) else []
            text = "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
            self.add("person", "the person's message", text, _Slot("whole", index), pinned=True)
            return
        if RUNTIME_KEY in message:
            source = message[RUNTIME_KEY]
            label = source if isinstance(source, str) else "runtime message"
            self.add("runtime", label, content, _Slot("whole", index), pinned=unseen)
            return
        prompt = _declared_split(message, content) or split_turn_prompt(content)
        if prompt is None:
            self.add("person", "the person's message", content, _Slot("whole", index), pinned=unseen)
            return
        self.prompts[index] = prompt
        head, request, tail = prompt
        self.add(
            "person", "earlier turns and system facts, which hold the person's earlier words", head,
            _Slot("head", index), pinned=unseen,
        )
        self.add("person", "the person's request", request, _Slot("request", index), pinned=unseen)
        self.add(
            "runtime", "runtime state of this turn: recent results, instructions", tail,
            _Slot("tail", index), pinned=unseen or index == self.newest_prompt,
        )

    def assistant(self, index: int, message: dict[str, Any]) -> None:
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if isinstance(content, str) and content:
            holds_calls = not self.native and bool(parse_model_response(content).calls)
            label = "reply with tool calls" if holds_calls else "reply"
            self.add("agent", label, content, _Slot("text", index), pinned=holds_calls)
        for position, call in enumerate(calls):
            self.call(index, position, call)

    def call(self, index: int, position: int, call: dict[str, Any]) -> None:
        function = call["function"]
        name = function["name"]
        try:
            arguments = decode_arguments(function.get("arguments"))
        except json.JSONDecodeError:
            arguments = None
        slot = _Slot("call", index, call=position, call_id=call["id"], arguments=arguments)
        found = _longest_string(arguments) if isinstance(arguments, dict) else None
        text = ""
        if found is not None:
            slot.path = found[1]
            text = _at(arguments, found[1])
        # Arguments that are not a JSON object cannot be rewritten into one of the same shape.
        attach = name == "skills" and '"attach"' in str(function.get("arguments"))
        item = self.add(
            "call", _call_label(name, arguments), text, slot,
            pinned=not isinstance(arguments, dict) or attach or name in _PERSON_TOOLS,
        )
        self.open_calls[call["id"]] = item

    def tool(self, index: int, message: dict[str, Any]) -> None:
        content = message.get("content")
        unseen = index > self.last_assistant
        if not isinstance(content, str):
            self.add("output", "tool result", "", _Slot("output", index), pinned=True)
            return
        text, wrapper, read, person = _decode_output(content)
        slot = _Slot("output", index, wrapper=wrapper, read=read, shown=text if read else "")
        if not self.native:
            name = str(message.get("name") or "tool")
            self.add("output", name, text, slot, pinned=unseen or person or name == "skills" or name in _PERSON_TOOLS)
            return
        call = self.open_calls.pop(str(message.get("tool_call_id")), None)
        if call is None:
            self.add("output", "tool result", text, slot, pinned=unseen or person)
            return
        slot.call_id = self.slots[call.number].call_id
        slot.owner = self.slots[call.number].message
        output = self.add("output", call.label, text, slot, pinned=unseen or call.pinned or person)
        output.pair, call.pair = call.number, output.number
        call.pinned = output.pinned


def _mentions_person(text: str) -> bool:
    folded = text.casefold()
    return any(marker in folded for marker in _PERSON_MARKERS)


def _person_in_fields(payload: dict[str, Any], data: dict[str, Any]) -> bool:
    """Whether the fields in which the runtime reports an outcome tell of an answer or a decision of the person."""
    if "approved" in data or data.get("status") in _PERSON_STATUSES:
        return True
    spoken = [payload.get(name) for name in _SPOKEN_FIELDS] + [data.get(name) for name in _SPOKEN_DATA_FIELDS]
    return any(isinstance(value, str) and _mentions_person(value) for value in spoken)


def to_items(messages: list[dict[str, Any]], *, native: bool, answered: bool = False) -> Conversation:
    """The conversation's items, in order, and the mapping that lets ``apply`` put a result back.

    *native* is how the run's calls travel: as tool calls on the assistant message, or inside its text.
    *answered* says that an answer of the model follows *messages* (a finished run's last answer, kept apart
    so that it stays last): everything in them has been read, so nothing is pinned for being new.
    """
    return _Builder(list(messages), native, answered).build()


# ── applying a result ───────────────────────────────────────────────────────


def _archive_dir(result: CompactionResult, change: ItemChange) -> str:
    return result.archive_dir or change.archive.rpartition("/")[0]


def _stub(change: ItemChange) -> str:
    return f"✂ {change.note or 'dropped'} [original: {change.archive}]"


def _kept_text(pieces: list[str], continues: list[bool], first: int, last: int) -> str:
    """Display units first..last (1-based) joined back; a unit that continues a line follows it without a newline."""
    out = []
    for index in range(first, last + 1):
        if index > first and not continues[index - 1]:
            out.append("\n")
        out.append(pieces[index - 1])
    return "".join(out)


def _trimmed_read(slot: _Slot, change: ItemChange) -> str:
    """A cut read_file result whose marks name lines of the FILE, not of the text the surgeon was shown.

    The shown text is the result's fields (path, line counts, the "content:" label) and then the file's
    lines. A kept range in the fields is marked as such; one in the content says which lines of the file it
    holds, from the read's own start line, so the agent does no arithmetic.
    """
    assert slot.read is not None
    start_line, before = slot.read
    pieces, continues = _units(slot.shown)
    rows: list[int] = []
    row = 0
    for continued in continues:
        row += 0 if continued else 1
        rows.append(row)
    out = [(change.text or "").split("\n", 1)[0]]
    for first, last in change.kept:
        index = first
        while index <= last:
            in_fields = rows[index - 1] <= before
            end = index
            while end < last and (rows[end] <= before) == in_fields:
                end += 1
            out.append(_read_mark(rows, continues, index, end, in_fields, before, start_line))
            out.append(_kept_text(pieces, continues, index, end))
            index = end + 1
    return "\n".join(out)


def _read_mark(rows: list[int], continues: list[bool], first: int, last: int, in_fields: bool, before: int, start_line: int) -> str:
    if in_fields:
        return "[result fields]"
    low, high = start_line + rows[first - 1] - before - 1, start_line + rows[last - 1] - before - 1
    span = f"[file line {low}" if low == high else f"[file lines {low}-{high}"
    notes = []
    if continues[first - 1]:
        notes.append("from the middle of the line")
    if last < len(continues) and continues[last]:
        notes.append("cut inside the line")
    return span + (f" ({', '.join(notes)})" if notes else "") + "]"


def _trimmed_output(slot: _Slot, change: ItemChange) -> str:
    text = _trimmed_read(slot, change) if slot.read is not None else change.text or ""
    if slot.wrapper is None:
        return text
    body = defang_prompt_boundary_tags(text)
    return f"{slot.wrapper.opening}{slot.wrapper.notice}{body}\n{_BLOCK_CLOSE}{slot.wrapper.suffix}"


def _without_thinking(message: dict[str, Any]) -> dict[str, Any]:
    # A signed block binds to everything before it: after any change none can be replayed.
    return {key: value for key, value in message.items() if key != THINKING_KEY} if THINKING_KEY in message else message


class _Applier:
    def __init__(self, conversation: Conversation, result: CompactionResult) -> None:
        self.conversation = conversation
        self.result = result
        self.messages = conversation.messages
        self.by_message: dict[int, list[tuple[_Slot, ItemChange]]] = {}
        self.removed_calls: set[str] = set()
        # Dropped items that carry the group's note, by the message they belong to.
        self.notes: dict[int, list[str]] = {}
        for number, change in sorted(result.changes.items()):
            slot = conversation.slots.get(number)
            if slot is None:
                continue
            self.by_message.setdefault(slot.message, []).append((slot, change))
            if change.action == "drop" and slot.call_id and slot.part in ("call", "output"):
                self.removed_calls.add(slot.call_id)
            if change.action == "drop" and change.note and not self._carries_its_note(slot):
                self.notes.setdefault(slot.owner if slot.owner >= 0 else slot.message, []).append(
                    f"✂ {change.note} [originals: {_archive_dir(result, change)}/]"
                )

    def _carries_its_note(self, slot: _Slot) -> bool:
        """A dropped text-protocol output stays as a stub that holds its note; nothing else does."""
        return slot.part == "output" and not self.conversation.native

    def rebuild(self, index: int) -> dict[str, Any] | None:
        """The message as it is after the result, or None when it goes away."""
        message = self.messages[index]
        edits = self.by_message.get(index, [])
        role = message.get("role")
        if role == "user":
            return self._user(index, message, edits)
        if role == "assistant":
            return self._assistant(message, edits)
        if role == "tool":
            return self._tool(message, edits)
        return message

    def _user(self, index: int, message: dict[str, Any], edits: list[tuple[_Slot, ItemChange]]) -> dict[str, Any] | None:
        if not edits:
            return message
        parts = self.conversation.prompts.get(index)
        if parts is None:
            slot, change = edits[0]
            if change.action == "drop":
                return None
            return {**message, "content": change.text}
        by_part = {slot.part: change for slot, change in edits}
        pieces = []
        for name, original in zip(("head", "request", "tail"), parts):
            change = by_part.get(name)
            if change is None:
                pieces.append(original)
            elif change.action == "trim":
                pieces.append(change.text or "")
        content = "".join(pieces)
        return {**message, "content": content} if content else None

    def _assistant(self, message: dict[str, Any], edits: list[tuple[_Slot, ItemChange]]) -> dict[str, Any] | None:
        if not edits and not self.removed_calls:
            return message
        content = message.get("content")
        changed = False
        for slot, change in edits:
            if slot.part == "text":
                content = "" if change.action == "drop" else change.text
                changed = True
        calls = message.get("tool_calls")
        if calls:
            kept = [self._call(call, edits) for call in calls if call["id"] not in self.removed_calls]
            changed = changed or len(kept) != len(calls) or any(new is not old for new, old in zip(kept, calls))
            calls = kept
        if not changed:
            return message
        if not content and not calls:
            return None
        rebuilt = dict(message)
        rebuilt["content"] = content
        if calls:
            rebuilt["tool_calls"] = calls
        else:
            rebuilt.pop("tool_calls", None)
        return rebuilt

    def _call(self, call: dict[str, Any], edits: list[tuple[_Slot, ItemChange]]) -> dict[str, Any]:
        for slot, change in edits:
            if slot.part != "call" or slot.call_id != call["id"] or change.action != "trim":
                continue
            arguments = _with_text(slot.arguments, slot.path, change.text or "")
            return {**call, "function": {**call["function"], "arguments": json.dumps(arguments, ensure_ascii=False)}}
        return call

    def _tool(self, message: dict[str, Any], edits: list[tuple[_Slot, ItemChange]]) -> dict[str, Any] | None:
        native = self.conversation.native
        if native and message.get("tool_call_id") in self.removed_calls:
            return None
        for slot, change in edits:
            if change.action == "trim":
                return {**message, "content": _trimmed_output(slot, change)}
            if not native:
                return {**message, "content": _stub(change)}
            return None
        return message

    def run_end(self, index: int) -> int:
        end = index
        while end + 1 < len(self.messages) and self.messages[end + 1].get("role") == "tool":
            end += 1
        return end

    def applied(self, reason: str, chat: bool) -> list[dict[str, Any]]:
        rebuilt = [self.rebuild(index) for index in range(len(self.messages))]
        here: dict[int, list[str]] = {}  # notes of messages that are gone, where they were
        after: dict[int, list[str]] = {}  # notes of messages that stay, after their results
        for index, notes in self.notes.items():
            target = here if rebuilt[index] is None else after
            target.setdefault(index if rebuilt[index] is None else self.run_end(index), []).extend(notes)
        out: list[dict[str, Any]] = []
        pending: list[str] = []

        def flush() -> None:
            if pending:
                out.append(runtime_message("\n".join(pending), "cut"))
                pending.clear()

        for index, message in enumerate(rebuilt):
            if message is None:
                pending.extend(here.get(index, ()))
            else:
                flush()
                out.append(message)
            pending.extend(after.get(index, ()))
        flush()
        # What the model has not answered yet stays last: it must answer the person, not the notice. After
        # trailing tool results the notice is the last thing, as nothing there is a request.
        place = len(out)
        while place > 0 and out[place - 1]["role"] == "user":
            place -= 1
        out.insert(place, runtime_message(compaction_notice(self.result, reason, chat=chat), "compaction"))
        return [_without_thinking(message) for message in out]


def apply(conversation: Conversation, result: CompactionResult, *, reason: str, chat: bool = False) -> list[dict[str, Any]]:
    """The conversation with *result* applied, as a new list; the input's messages are not touched.

    A result with no changes returns the messages as they were, with no notice. *chat* writes the notice for a
    model that has no tools (see ``compaction_notice``).
    """
    if not result.changes:
        return list(conversation.messages)
    return _Applier(conversation, result).applied(reason, chat)
