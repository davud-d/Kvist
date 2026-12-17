# -*- coding: utf-8 -*-
"""A message sent by pressing "allow" on a question that had closed without an answer.

The host that kept the question (the cloud) sends it as the next goal in an envelope: the person's words, and the
exact command line they allowed. The command then runs once without being asked about again; a command that
differs in anything is asked about as usual.
"""
from __future__ import annotations

import json

ENVELOPE_TYPE = "kvist-approved-goal"


def unpack_approval(goal: str) -> tuple[str, str]:
    """``(words, allowed command line)``; the line is "" for an ordinary goal."""
    if not goal.lstrip().startswith("{"):
        return goal, ""
    try:
        value = json.loads(goal)
    except json.JSONDecodeError:
        return goal, ""
    if not isinstance(value, dict) or value.get("type") != ENVELOPE_TYPE:
        return goal, ""
    words, command = value.get("text"), value.get("command")
    if not isinstance(words, str) or not words.strip() or not isinstance(command, str):
        raise ValueError("An approved goal needs text and command")
    return words.strip(), command
