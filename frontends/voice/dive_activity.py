# -*- coding: utf-8 -*-
"""The current Dive turn, from the same frontend events as Glass."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class Row:
    kind: str
    text: str = ""
    duration: float | None = None


class Activity:
    def __init__(self, goal="", ru=False):
        self.goal = goal
        self.lang = "ru" if ru else "en"
        self.rows = []
        self.calls = {}
        self.thoughts = {}

    def tail(self):
        row = next(
            (r for r in reversed(self.thoughts.values()) if r.text.strip()), None
        )
        if not row:
            return ""
        # Glass skips blank paragraphs. Keep one extra paragraph so Pango
        # can animate the outgoing line as the next six scroll into view.
        lines = (line.strip() for line in row.text.splitlines())
        return "\n".join([line for line in lines if line][-7:])

    def update(self, event):
        kind = event.get("type")
        if kind in ("reasoning_start", "reasoning_chunk", "reasoning_commit"):
            key = event.get("stream_id")
            row = self.thoughts.get(key)
            if kind == "reasoning_commit" and row is None:
                return True
            if row is None:
                row = Row("thought")
                self.thoughts[key] = row
                self.rows.append(row)
            if kind == "reasoning_chunk":
                prefix = row.text if event.get("append") else ""
                row.text = prefix + event["text"]
            if kind == "reasoning_commit":
                row.duration = event.get("duration_seconds")
                del self.thoughts[key]
            return True
        if kind not in ("call_begin", "step", "action_result"):
            return False
        key = event.get("call_id") or event.get("step")
        row = self.calls.get(key)
        if kind == "action_result":
            if not row:
                return False
            row.kind = "done" if event.get("ok") else "failed"
            return True
        # A step without a tool is the model's words only: nothing to draw as work.
        tool = event.get("tool")
        if not tool:
            return False
        label = self.label(tool)
        if not label:
            return False
        if not row:
            row = Row("step")
            self.rows.append(row)
            if key is not None:
                self.calls[key] = row
        row.text = label
        return True

    def label(self, tool):
        """What a call is shown as: why a command runs, else `skill · name target`."""
        name = tool.get("name", {}).get(self.lang, "").strip()
        target = (tool.get("target") or "").strip()
        if tool.get("kind") == "terminal":
            return (tool.get("purpose") or "").strip() or target or name
        line = " ".join(part for part in (name, target) if part)
        skill = (tool.get("skill") or {}).get(self.lang, "").strip()
        return f"{skill} · {line}" if skill and line else line
