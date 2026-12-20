# -*- coding: utf-8 -*-
"""What a tool call does, in words the person reads, built from its arguments.

The model no longer writes a line per action: the core knows what each call
touches, so it says it itself. The words are the ones the person's card shows
(docs/TOOL_VIEW.md: "Изменения src/x.py", "Браузер · Открытие страницы
https://x.org"), so a status line, a helper's last call and a card never name
one call two ways. Only run_shell carries a model-written purpose, because an
argv alone rarely says why a command runs.
"""
from __future__ import annotations

from typing import Any

from kernel.protocol.tool_view import present

MAX_PURPOSE_WORDS = 10

# The model's own closing calls have no card (the person reads what they say);
# a status line still says what the agent is doing. (russian, english)
_UNSEEN: dict[str, tuple[str, str]] = {
    "final_answer": ("отвечает", "answers"),
    "refuse": ("отказывается", "refuses"),
    "end_session": ("отвечает", "answers"),
}


def trim_purpose(purpose: Any) -> str:
    """The first ten words of a shell call's purpose; longer is cut, never refused."""
    if not isinstance(purpose, str):
        return ""
    return " ".join(purpose.split()[:MAX_PURPOSE_WORDS])


def call_label(action_type: str, args: dict[str, Any], language: str = "en", purpose: str = "",
               view: dict[str, Any] | None = None) -> str:
    if action_type == "run_shell" and purpose:
        return purpose
    if action_type in _UNSEEN:
        ru, en = _UNSEEN[action_type]
        return ru if language == "ru" else en
    shown = present({"type": "step", "action_type": action_type, "action_args": args, "view": view or {},
                     "user_message": ""})
    tool = (shown or {}).get("tool")
    if tool is None:
        return ""
    return tool_label(tool, language)


def tool_label(tool: dict[str, Any], language: str) -> str:
    """``skill · name target`` of a translated call, in ``language`` (English when it has no name in it)."""
    name = tool["name"].get(language) or tool["name"].get("en") or ""
    skill = tool.get("skill") or {}
    skill_name = skill.get(language) or skill.get("en") or ""
    label = f"{skill_name} · {name}" if skill_name else name
    return f"{label} {tool.get('target') or ''}".strip()
