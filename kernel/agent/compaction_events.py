# -*- coding: utf-8 -*-
"""What a compaction tells the person: the ``compaction`` event, its text lines, and the context it leaves behind.

One compaction has one id (its folder's name, ``c3``) through its whole life: ``queued`` (asked for during a run),
``started``, ``progress`` (rate limited), then ``finished``, ``failed`` or ``cancelled``. A UI that draws the event
has ``print_compaction``; for one that does not, ``show_compaction`` prints the same facts as the text lines every
UI has, so nobody sees both. Every payload carries ``message``, the one line for the person in their language.

``context.txt`` in the compaction's folder is the conversation after the cut, rendered for reading, so a frontend can
show what the model now holds without reading ``.kvist`` itself (``read_context`` answers that request).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kernel.session.durable_json import JsonStorageError, read_private_bytes, update_private_bytes
from kernel.sandbox.redaction import redact_text

if TYPE_CHECKING:
    from kernel.agent.compaction import CompactionResult, Item

# A screen that redraws on every round of a surgeon that answers in a second would flicker.
PROGRESS_INTERVAL_SECONDS = 1.0
CONTEXT_FILE = "context.txt"
CONTEXT_PAGE_CHARS = 40_000
_ID = re.compile(r"c[1-9][0-9]{0,8}")


def show_compaction(ui: Any, payload: dict[str, Any]) -> None:
    """Hand the event to a UI that draws it; for any other, say it as the plain line."""
    printer = getattr(ui, "print_compaction", None)
    if printer is not None:
        printer(payload)
        return
    if payload["state"] == "progress":
        return
    (ui.print_error if payload["state"] == "failed" else ui.print_result)(payload["message"])


def _thousands(tokens: int) -> str:
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else str(tokens)


class Life:
    """The events of one compaction, with the same id and the numbers they share."""

    def __init__(self, agent: Any, compaction_id: str, reason: str) -> None:
        self.agent = agent
        self.id = compaction_id
        self.reason = reason
        self.ru = agent._state.response_language == "ru"
        self.began = time.monotonic()
        self._last_progress = 0.0
        self._last_part = 0

    def _emit(self, state: str, message: str, **fields: Any) -> None:
        payload = {"id": self.id, "state": state, "reason": self.reason, **fields, "message": message}
        if state != "progress":
            self.agent._last_compaction_message = message
        show_compaction(self.agent._ui, payload)

    def queued(self) -> None:
        self._emit("queued", "Сжатие поставлено в очередь: оно пройдёт перед следующим запросом к модели." if self.ru
                   else "Compaction queued: it runs before the next model request.")

    def started(self, before: int, limit: int) -> None:
        sizes = f"~{_thousands(before)} / {_thousands(limit)}"
        self.began = time.monotonic()
        self._emit(
            "started",
            f"Сжимаю разговор: занято {sizes} токенов. Дешёвая модель вырежет то, что уже не нужно; оригиналы "
            "останутся в .kvist/compact. Это займёт минуту или больше."
            if self.ru
            else f"Compacting the conversation: {sizes} tokens used. A cheap model cuts what is no longer needed; "
            "the originals stay in .kvist/compact. This takes a minute or more.",
            tokens_before=before, limit=limit,
        )

    def progress(self, part: int, parts: int, tokens: int, cuts: int) -> None:
        """Part k of n, what the conversation comes to now and how many items are cut so far; nothing else is known."""
        now = time.monotonic()
        if part == self._last_part and now - self._last_progress < PROGRESS_INTERVAL_SECONDS:
            return
        self._last_part, self._last_progress = part, now
        self._emit(
            "progress",
            f"Сжатие: часть {part} из {parts}, сейчас ~{_thousands(tokens)} токенов, вырезано фрагментов: {cuts}."
            if self.ru
            else f"Compacting: part {part} of {parts}, ~{_thousands(tokens)} tokens now, {cuts} cut so far.",
            part=part, parts=parts, tokens=tokens, cuts=cuts,
        )

    def finished(self, before: int, after: int, items: list[Item], result: CompactionResult) -> None:
        cut = len(result.changes)
        price = ""
        if result.cost_usd is not None:
            price = f", стоимость ${result.cost_usd:.4f}" if self.ru else f", cost ${result.cost_usd:.4f}"
        self._emit(
            "finished",
            f"Разговор сжат: ~{_thousands(before)} → ~{_thousands(after)} токенов, изменено фрагментов: {cut}{price}."
            if self.ru
            else f"Conversation compacted: ~{_thousands(before)} → ~{_thousands(after)} tokens, {cut} "
            f"item{'' if cut == 1 else 's'} changed{price}.",
            tokens_before=before, tokens_after=after, changed=cut, cost_usd=result.cost_usd,
            seconds=round(time.monotonic() - self.began, 1), items=item_rows(self.agent, items, result),
        )

    def nothing_to_cut(self, before: int, items: list[Item], why: str) -> None:
        """A compaction the person asked for that found nothing to do: an answer, not an error."""
        self._emit(
            "finished", why, tokens_before=before, tokens_after=before, changed=0, cost_usd=None,
            seconds=round(time.monotonic() - self.began, 1), items=item_rows(self.agent, items, None),
        )

    def failed(self, why: str) -> None:
        self.agent._ui.debug_print(f"[compaction] failed: {json.dumps(why, ensure_ascii=False)}")
        self._emit(
            "failed",
            f"Не удалось сжать разговор ({why}). Работа продолжается; когда места не хватит, старые выводы "
            "инструментов будут сокращены."
            if self.ru
            else f"The conversation could not be compacted ({why}). The run continues; when room runs out, "
            "older tool output is shortened instead.",
            error=why,
        )

    def cancelled(self) -> None:
        self._emit("cancelled", "Сжатие остановлено, разговор остался как был." if self.ru
                   else "Compaction stopped; the conversation is as it was.")


def item_rows(agent: Any, items: list[Item], result: CompactionResult | None) -> list[dict[str, Any]]:
    """Every item of the conversation in order: what it is, whether it was cut, and what that did to its size."""
    changes = result.changes if result is not None else {}
    rows = []
    for item in items:
        before = agent._count_tokens(item.text)
        change = changes.get(item.number)
        state = "kept" if change is None else ("trimmed" if change.action == "trim" else "dropped")
        after = before if change is None else (0 if change.text is None else agent._count_tokens(change.text))
        rows.append({
            "number": item.number, "kind": item.kind, "label": item.label, "state": state,
            "tokens_before": before, "tokens_after": after,
            "note": change.note if change is not None else "",
            "archive": change.archive if change is not None else "",
        })
    return rows


# ── the context a compaction left ───────────────────────────────────────────


def render_context(messages: list[dict[str, Any]]) -> str:
    """The conversation as a person reads it: who said what, the calls and what came back; no system prompt."""
    blocks = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            continue
        content = message.get("content")
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        calls = [
            f"  call {call.get('function', {}).get('name', '?')}: {call.get('function', {}).get('arguments', '')}"
            for call in message.get("tool_calls") or []
        ]
        heading = {"user": "PERSON OR RUNTIME", "assistant": "AGENT", "tool": "RESULT"}.get(str(role), str(role).upper())
        blocks.append("\n".join([f"── {heading} ──", text.strip(), *calls]).strip())
    return redact_text("\n\n".join(blocks)) + "\n"


def write_context(agent: Any, compaction_id: str, messages: list[dict[str, Any]]) -> None:
    """Keep the conversation after the cut beside the originals. Failing to is reported to the log, never to the run."""
    root = Path(agent.executor.workspace)
    path = root / ".kvist" / "compact" / agent.current_session / compaction_id / CONTEXT_FILE
    data = render_context(messages).encode("utf-8")
    try:
        update_private_bytes(path, lambda _current: data, boundary=root)
    except (JsonStorageError, OSError, RuntimeError) as error:
        agent._ui.debug_print(f"[compaction] {CONTEXT_FILE} not written: {redact_text(str(error))}")


def read_context(agent: Any, compaction_id: Any, offset: Any = 0) -> dict[str, Any]:
    """One page of ``context.txt`` of a compaction of THIS session, as the fields of a ``compaction_context`` answer."""
    if not isinstance(compaction_id, str) or not _ID.fullmatch(compaction_id):
        return {"ok": False, "error": "not a compaction id"}
    if type(offset) is not int or offset < 0:
        return {"ok": False, "error": "offset must be a non-negative integer"}
    root = Path(agent.executor.workspace)
    path = root / ".kvist" / "compact" / agent.current_session / compaction_id / CONTEXT_FILE
    try:
        raw = read_private_bytes(path, boundary=root)
    except (JsonStorageError, OSError) as error:
        return {"ok": False, "error": f"cannot be read: {redact_text(str(error))}"}
    if raw is None:
        return {"ok": False, "error": "no such compaction in this session"}
    text = raw.decode("utf-8", "replace")
    page = text[offset:offset + CONTEXT_PAGE_CHARS]
    end = offset + len(page)
    return {"ok": True, "text": page, "offset": offset, "next_offset": end if end < len(text) else None, "total": len(text)}
