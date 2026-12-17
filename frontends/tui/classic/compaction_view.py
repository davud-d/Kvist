# -*- coding: utf-8 -*-
"""``/compact`` in the classic terminal: the command's forms, and the lists it prints on request."""
from __future__ import annotations

from typing import Any

from kernel.agent.compaction_events import read_context
from kernel.sandbox.redaction import sanitize_display_text


def _k(tokens: int) -> str:
    return f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)


def items_text(payload: dict[str, Any]) -> str:
    """Every item of the conversation with what became of it, one line each, as the ``finished`` event lists them."""
    marks = {"kept": "kept   ", "trimmed": "trimmed", "dropped": "dropped"}
    lines = [payload["message"], ""]
    for row in payload["items"]:
        size = f"{_k(row['tokens_before'])} → {_k(row['tokens_after'])}" if row["state"] != "kept" else _k(row["tokens_before"])
        note = f"  — {row['note']}" if row["note"] else ""
        lines.append(f"{marks[row['state']]} {row['kind']:<7} {size:>13}  {row['label']}{note}")
    lines.append("")
    lines.append(f"{payload['id']}: .kvist/compact/…/{payload['id']}/ has the originals; /compact context shows what the model holds now.")
    return sanitize_display_text("\n".join(lines))


def context_text(agent: Any, compaction_id: str) -> tuple[bool, str]:
    """What the context held after a compaction (every page), or why it cannot be shown."""
    pages: list[str] = []
    offset: int | None = 0
    while offset is not None:
        page = read_context(agent, compaction_id, offset)
        if not page["ok"]:
            return False, page["error"]
        pages.append(page["text"])
        offset = page["next_offset"]
    return True, sanitize_display_text("".join(pages))
