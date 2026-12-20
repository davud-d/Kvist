# -*- coding: utf-8 -*-
"""How a tool call is shown to the person: internal event -> event with a ``tool`` object.

Spec: docs/TOOL_VIEW.md; table: tool_view.json. kernel/session-rs/src/tool_view.rs is the twin and must give
byte-identical JSON, so every rule here follows the spec literally.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Callable

_TABLE: dict[str, Any] = json.loads(Path(__file__).with_name("tool_view.json").read_text(encoding="utf-8"))

_TOOL_EVENTS = {"step", "action_result", "helper_activity", "executor_activity"}
_INTERNAL_FIELDS = {
    "step": ("action_args", "action_description", "purpose", "view"),
    "action_result": (),
    "helper_activity": ("action_args", "label"),
    "executor_activity": ("action_args", "label"),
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


def _skill(a: dict, v: dict) -> str:
    return "" if v.get("skill") else _text(a.get("skill"))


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
    "skill": _skill,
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


def _named(name: dict, entry: dict, args: dict) -> dict:
    result = {}
    for language in ("en", "ru"):
        text = name[language]
        if "{duration}" in text:
            duration = _duration(args.get(entry.get("duration", "")), language)
            text = text.replace("{duration}", duration) if duration else text.replace(" {duration}", "")
        result[language] = text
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
    if action_type == "skills":
        return name, view.get("skill") or None
    return name, None


def _tool(event: dict, full: bool) -> dict:
    action_type = event["action_type"]
    args = event.get("action_args")
    args = args if isinstance(args, dict) else {}
    view = event.get("view")
    view = view if isinstance(view, dict) else {}
    entry = _TABLE["actions"].get(action_type, _TABLE["fallback"])
    op = _choice(args.get(entry.get("by", "op")))
    ops = entry.get("ops") or {}
    override = ops.get(op) if op is not None else None
    chosen = override or entry
    name = chosen["name"]
    rule = chosen.get("target", entry["target"]) if override else entry["target"]
    kind = entry["kind"]
    name, skill = _skill_names(action_type, args, view, name)
    tool: dict[str, Any] = {"kind": kind, "name": _named(name, entry, args)}
    if not full:
        return tool
    # The core may know better than the arguments what the call touches (a job's command, a skill tool's target).
    tool["target"] = _text(view.get("target")) or _TARGET_RULES[rule](args, view)
    if skill:
        tool["skill"] = {"en": skill["en"], "ru": skill["ru"]}
    purpose = event.get("purpose")
    if kind == "terminal" and isinstance(purpose, str) and purpose:
        tool["purpose"] = purpose
    tool["input"] = _input(entry, args)
    return tool


def present(event: dict) -> dict:
    """Return a new event with ``tool`` in place of the internal fields; idempotent."""
    kind = event.get("type")
    if kind == "manifest":
        return {key: value for key, value in event.items() if key != "action_types"}
    if kind not in _TOOL_EVENTS or "action_type" not in event:
        return dict(event)
    tool = _tool(event, full=kind != "action_result")
    dropped = _INTERNAL_FIELDS[kind]
    result: dict[str, Any] = {}
    for key, value in event.items():
        if key == "action_type":
            result["tool"] = tool
        elif key not in dropped:
            result[key] = value
    return result
