# -*- coding: utf-8 -*-
"""How a tool call is shown to the person: internal event -> event with a ``tool`` object.

Spec: docs/TOOL_VIEW.md; table: tool_view.json. kernel/session-rs/src/tool_view.rs is the twin and must give
byte-identical JSON, so every rule here follows the spec literally.
"""
from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Callable

_TABLE: dict[str, Any] = json.loads(Path(__file__).with_name("tool_view.json").read_text(encoding="utf-8"))

_TOOL_EVENTS = {"step", "action_result", "helper_activity", "executor_activity"}
_CALL_EVENTS = {"call_begin", "call_stream"}
_INTERNAL_FIELDS = {
    "step": ("action_args", "action_description", "purpose", "view"),
    "action_result": (),
    "helper_activity": ("action_args", "label", "purpose", "view"),
    "executor_activity": ("action_args", "label", "purpose", "view"),
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _readable(raw: Any) -> str:
    text = raw.replace("_", " ").replace("-", " ") if isinstance(raw, str) else ""
    return text[:1].upper() + text[1:]


def _joined(value: Any, sep: str) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list):
        return ""
    return sep.join(item for item in value if isinstance(item, str)).strip()


def _arg(key: str) -> Callable[[dict, dict], str]:
    return lambda a, v: _text(a.get(key))


def _folder(a: dict, v: dict) -> str:
    return _text(a.get("path")) or "."


def _query(a: dict, v: dict) -> str:
    text = _text(a.get("query"))
    return f'"{text}"' if text else ""


def _active_task(a: dict, v: dict) -> str:
    items = a.get("items")
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("status") == "in_progress":
            return _text(item.get("title"))
    return ""


_TARGET_RULES: dict[str, Callable[[dict, dict], str]] = {
    "none": lambda a, v: "",
    "path": _arg("path"),
    "folder": _folder,
    "paths": lambda a, v: _joined(a.get("paths"), ", "),
    "command": lambda a, v: _joined(a.get("command"), " "),
    "query": _query,
    "pattern": _arg("pattern"),
    "url": _arg("url"),
    "job_id": _arg("job_id"),
    "question": _arg("question"),
    "prompt": _arg("prompt"),
    "task": _arg("task"),
    "session": _arg("session"),
    "agent_id": _arg("agent_id"),
    "title": _arg("title"),
    "reference": _arg("reference"),
    "role": _arg("target_role"),
    "schedule_id": _arg("id"),
    "executor": _arg("executor_id"),
    "active_task": _active_task,
}

_UNITS = ((3600, "h", "ч"), (60, "min", "мин"), (1, "s", "с"))


def _duration(seconds: Any, language: str) -> str:
    """Exact, at most two units ("1 min 30 s"): rounding would differ between the twins."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
        return ""
    left = int(seconds)
    parts = []
    for size, en, ru in _UNITS:
        count, left = divmod(left, size)
        if count:
            parts.append(f"{count} {ru if language == 'ru' else en}")
    return " ".join(parts[:2]) or ("0 с" if language == "ru" else "0 s")


def _filled(text: str, placeholder: str, value: str) -> str:
    """``placeholder`` replaced by ``value``, or taken out with the space before it when there is none."""
    if placeholder not in text:
        return text
    return text.replace(placeholder, value) if value else text.replace(f" {placeholder}", "").replace(placeholder, "")


def _skill_in(language: str, args: dict, view: dict) -> str:
    """The skill a call is about, by its own name in ``language``, else by its id."""
    names = view.get("skill")
    shown = names.get(language) if isinstance(names, dict) else None
    return shown.strip() if isinstance(shown, str) and shown.strip() else _text(args.get("skill"))


def _named(name: dict, entry: dict, args: dict, view: dict) -> dict:
    result = {}
    for language in ("en", "ru"):
        text = _filled(name[language], "{duration}", _duration(args.get(entry.get("duration", "")), language))
        result[language] = _filled(text, "{skill}", _skill_in(language, args, view))
    return result


def _choice(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if isinstance(value, str) else None


def _input(entry: dict, args: dict) -> dict:
    result: dict[str, Any] = {}
    for source, key in entry["input"].items():
        value = args.get(source)
        if value is None:
            continue
        if source == "command" and isinstance(value, list):
            value = _joined(value, " ")
        result[key] = value
    return result


def _skill_names(action_type: str, args: dict, view: dict, name: dict) -> tuple[dict, dict | None]:
    if action_type == "skill_call":
        tool_name = view.get("name") or {"en": _readable(args.get("tool")), "ru": _readable(args.get("tool"))}
        skill = view.get("skill")
        if not skill and args.get("skill"):
            skill = {"en": _readable(args.get("skill")), "ru": _readable(args.get("skill"))}
        return tool_name, skill or None
    return name, None


def _entry(action_type: str) -> dict:
    return _TABLE["actions"].get(action_type, _TABLE["fallback"])


def _tool(action_type: str, args: dict, view: dict, purpose: Any, full: bool) -> dict:
    entry = _entry(action_type)
    op = _choice(args.get(entry.get("by", "op")))
    ops = entry.get("ops") or {}
    override = ops.get(op) if op is not None else None
    chosen = override or entry
    name = chosen["name"]
    rule = chosen.get("target", entry["target"]) if override else entry["target"]
    kind = entry["kind"]
    name, skill = _skill_names(action_type, args, view, name)
    tool: dict[str, Any] = {"kind": kind, "name": _named(name, entry, args, view)}
    if not full:
        return tool
    # The core may know better than the arguments what the call touches (a job's command, a skill tool's target).
    tool["target"] = _text(view.get("target")) or _TARGET_RULES[rule](args, view)
    if skill:
        tool["skill"] = {"en": skill["en"], "ru": skill["ru"]}
    if kind == "terminal" and isinstance(purpose, str) and purpose:
        tool["purpose"] = purpose
    tool["input"] = _input(entry, args)
    return tool


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _wire_call(name: str, path: Any) -> tuple[str, dict]:
    """The action a call is while the model still writes it, from the name it calls."""
    if name == "skill_tool":
        return "skill_call", {}
    if name.startswith("mcp__"):
        server, _, tool = name[len("mcp__"):].partition("__")
        return "skill_call", {"skill": f"mcp:{server}", "tool": tool}
    skill, separator, tool = name.partition("__")
    if separator:
        return "skill_call", {"skill": skill, "tool": tool}
    return name, ({"path": path} if isinstance(path, str) and path else {})


def _rebuilt(event: dict, dropped: tuple[str, ...], tool: dict, at: str) -> dict:
    """The event without ``dropped``; ``tool`` takes the place of ``at``."""
    result: dict[str, Any] = {}
    for key, value in event.items():
        if key == at:
            result["tool"] = tool
        elif key not in dropped:
            result[key] = value
    return result


def _present_call(event: dict) -> dict | None:
    action_type, args = _wire_call(event["tool"], event.get("path"))
    entry = _entry(action_type)
    if entry.get("hidden"):
        return None
    view = _dict(event.get("view"))
    if event["type"] == "call_begin":
        tool = _tool(action_type, args, view, event.get("description"), full=True)
        return _rebuilt(event, ("path", "description", "view"), tool, "tool")
    result = _rebuilt(event, ("view",), _tool(action_type, args, view, None, full=False), "tool")
    if isinstance(result.get("field"), str):
        result["field"] = entry["input"].get(result["field"], result["field"])
    return result


def present(event: dict) -> dict | None:
    """The event a frontend gets for one event of the core, or None when the person never sees it; idempotent."""
    kind = event.get("type")
    if kind == "manifest":
        return {key: value for key, value in event.items() if key != "action_types"}
    if kind in _CALL_EVENTS and isinstance(event.get("tool"), str):
        return _present_call(event)
    if kind not in _TOOL_EVENTS or "action_type" not in event:
        return dict(event)
    action_type = event["action_type"]
    dropped = ("action_type", *_INTERNAL_FIELDS[kind])
    if _entry(action_type).get("hidden"):
        return _words_only(event, dropped)
    tool = _tool(action_type, _dict(event.get("action_args")), _dict(event.get("view")), event.get("purpose"),
                 full=kind != "action_result")
    return _rebuilt(event, dropped, tool, "action_type")


def _words_only(event: dict, dropped: tuple[str, ...]) -> dict | None:
    """A hidden call's step keeps the model's words to the person, without a card; anything else about it goes."""
    if event["type"] != "step" or not _text(event.get("user_message")):
        return None
    return {key: value for key, value in event.items() if key not in dropped}


# Only a line holding one of these can change; the rest (the model's streamed words above all) pass unparsed.
_MARKS = ('"action_type"', '"call_begin"', '"call_stream"', '"manifest"')
# Set by the native gateway, which translates every line itself (kernel/session-rs/src/tool_view.rs).
NATIVE_ENV = "KVIST_TOOL_VIEW"


class FrontendWriter:
    """A text stream of one JSON event per line that hands each line on as a frontend gets it."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._pending = ""
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            *lines, self._pending = (self._pending + text).split("\n")
            for line in lines:
                shown = present_line(line)
                if shown is not None:
                    self._stream.write(shown + "\n")
        return len(text)

    def flush(self) -> None:
        self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def present_line(line: str) -> str | None:
    """One line of the core as a frontend gets it, None when the person never sees it."""
    if not any(mark in line for mark in _MARKS):
        return line
    try:
        event = json.loads(line)
    except ValueError:
        return line
    if not isinstance(event, dict):
        return line
    shown = present(event)
    return None if shown is None else json.dumps(shown)


def frontend_stream(stream: Any) -> Any:
    """``stream`` behind the translation, unless the native gateway in front of this core does it."""
    # Taken out at once: a core this one starts has no gateway in front of it.
    if os.environ.pop(NATIVE_ENV, "") == "native":
        return stream
    return FrontendWriter(stream)


def present_history(page: dict) -> dict:
    """A page of a session's journal as a frontend gets it: each record's event translated, hidden ones left out.

    ``seq`` stays as the journal gave it, so a page may hold fewer records than its limit and the cursors still hold.
    """
    events = []
    for record in page.get("events") or []:
        shown = present(record["event"]) if isinstance(record.get("event"), dict) else record.get("event")
        if shown is not None:
            events.append({**record, "event": shown})
    return {**page, "events": events}
