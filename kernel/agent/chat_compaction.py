# -*- coding: utf-8 -*-
"""Compaction of a chat reply's conversation: the same surgeon, the history a chat turn replays.

A chat turn has no tools and no run: its conversation is ``agent._chat_history``, and what the model is sent is the
history's ``_wire_message`` form (a person's message as it was first sent, with the runtime facts around it). When that
request comes to 90% of the limit, ``compact_if_due`` hands the wire form to ``compaction_run.compacted`` and writes
the result back as history entries; what the old trimming does (``trim_chat_messages_to_token_limit``) is still the
fallback and still runs after this, whatever came of it.

What is stored, so that a reopened session and the next turn continue from the cut:

- an entry the compaction left alone stays the very same entry;
- an assistant message that was trimmed keeps its entry (``reasoning_content`` and the other keys) with the new text;
- a person's message that lost part of a paste keeps its entry with the new ``sent`` (what the model is sent) and, when
  the paste was the request itself, the new ``content`` (what the person wrote, as screens show it);
- what the runtime wrote into the conversation (cut notes, the notice) is an entry with ``content`` "" and the text in
  ``sent``: a screen that draws ``content`` shows nothing for it, and ``sent`` is what the model is sent;
- the session history (``_session_history``), which later runs read as "earlier turns", gets the same texts for the
  chat turns it holds: otherwise the first run after a chat would bring the full replies back in its prompt.

``/compact`` between turns comes here when the last turn was a chat reply (``compaction_command``).
"""
from __future__ import annotations

from typing import Any

from kernel.agent import compaction_events, compaction_run
from kernel.agent.compaction import PASTE_MIN_TOKENS
from kernel.agent.conversation_items import SPLIT_KEY, to_items
from kernel.agent.native_tools import RUNTIME_KEY, runtime_message
from kernel.sandbox.redaction import defang_prompt_boundary_tags, redact_value
from kernel.session.durable_json import JsonStorageError

# The position of a wire message's history entry, carried by the message through the compaction (every rebuilt message
# keeps its other keys), so that the result can be written back without guessing which message is which.
INDEX_KEY = "kvist_history_index"
_NOTICE_START = "== context compacted =="


def _is_runtime(entry: dict[str, Any]) -> bool:
    return entry["role"] == "user" and entry.get("content") == "" and isinstance(entry.get("sent"), str)


def _wire(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The conversation as the model is sent it, each message knowing its place in *history*."""
    from kernel.agent.agent import _wire_message

    wire = []
    for index, entry in enumerate(history):
        if _is_runtime(entry):
            label = "compaction" if entry["sent"].startswith(_NOTICE_START) else "cut"
            wire.append({**runtime_message(defang_prompt_boundary_tags(entry["sent"]), label), INDEX_KEY: index})
        else:
            wire.append({**_wire_message(entry), INDEX_KEY: index})
    for message, entry in zip(wire, history):
        if _is_runtime(entry) or entry["role"] != "user" or not entry["content"] or "sent" not in entry:
            continue
        # The request is the person's words, which end the message. In one sent when files still came after them the
        # split is certain where the words occur once; else (a short "ok" is also in the runtime's) it is one piece.
        words = defang_prompt_boundary_tags(entry["content"])
        if message["content"].endswith(words):
            message[SPLIT_KEY] = (message["content"].removesuffix(words), words, "")
            continue
        head, found, tail = message["content"].partition(words)
        if found and words not in tail:
            message[SPLIT_KEY] = (head, found, tail)
    return wire


def _entry_after(entry: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """The history entry for a message the compaction kept, rewritten when it was trimmed."""
    if after is before:
        return entry
    if after["role"] == "assistant":
        return {**entry, "content": after["content"]}
    if "sent" not in entry:
        return {**entry, "content": after["content"]}
    rewritten = {**entry, "sent": after["content"]}
    split = before.get(SPLIT_KEY)
    if split is None:
        return rewritten
    head, request, tail = split
    text = after["content"]
    if len(text) >= len(head) + len(tail) and text.startswith(head) and text.endswith(tail):
        trimmed = text[len(head):len(text) - len(tail)]
        if trimmed != request:
            rewritten["content"] = trimmed
    return rewritten


def _history_after(
    history: list[dict[str, Any]], wire: list[dict[str, Any]], smaller: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """The chat history that *smaller* stands for, and the entries it still holds by their old position."""
    rebuilt: list[dict[str, Any]] = []
    kept: dict[int, dict[str, Any]] = {}
    for message in smaller:
        index = message.get(INDEX_KEY)
        if index is None:
            # Written by the compaction: a cut note or the notice.
            rebuilt.append({"role": "user", "content": "", "sent": message["content"]})
            continue
        kept[index] = _entry_after(history[index], wire[index], message)
        rebuilt.append(kept[index])
    return rebuilt, kept


def _session_after(
    agent: Any, history: list[dict[str, Any]], kept: dict[int, dict[str, Any]], archive: str,
) -> list[dict[str, Any]]:
    """The session history with its chat turns carrying the texts the compaction left them.

    A turn is found by what it asked and what it was answered: the chat history's pair of messages is its twin.
    The entries are stored redacted, so a turn whose text a mask changed is not found and stays as it is.
    """
    sessions = [dict(entry) if isinstance(entry, dict) else entry for entry in agent._session_history]
    scanned = 0
    for index in range(len(history) - 1):
        asked, answered = history[index], history[index + 1]
        if asked["role"] != "user" or _is_runtime(asked) or answered["role"] != "assistant":
            continue
        goal = kept[index]["content"] if index in kept else asked["content"]
        sent = str(kept[index].get("sent", "")) if index in kept else ""
        if index + 1 in kept:
            result = kept[index + 1]["content"]
        else:
            result = f"✂ dropped from the chat history to save room [originals: {archive}/]"
        if (goal, result, sent) == (asked["content"], answered["content"], str(asked.get("sent", ""))):
            continue
        for position in range(scanned, len(sessions)):
            entry = sessions[position]
            if (
                isinstance(entry, dict) and entry.get("role") == "chat"
                and entry.get("goal") in (asked["content"], redact_value(asked["content"]))
                and entry.get("result") in (answered["content"], redact_value(answered["content"]))
            ):
                entry["goal"], entry["result"] = redact_value(goal), redact_value(result)
                # What is cut stays cut: a later run would read the file that came with the message back from here,
                # and the full reply from the turn's recorded model call.
                if entry.get("attached", "").strip() not in sent:
                    entry["attached"] = f"✂ cut from the chat history to save room [originals: {archive}/]"
                entry.pop("exchange_records", None)
                entry.pop("exchange_run_id", None)
                scanned = position + 1
                break
    return sessions


def _compact(
    agent: Any, history: list[dict[str, Any]], wire: list[dict[str, Any]], *, reason: str, tail: int,
    persist: bool, compaction_id: str | None = None,
) -> bool:
    """Compact the *wire* conversation (its last *tail* messages are kept apart); whether history was replaced."""
    compaction_id = compaction_id or compaction_events.allocate_id(agent)
    archive = f".kvist/compact/{agent.current_session}/{compaction_id}"
    held = len(wire) - tail
    old_session = agent._session_history

    def store(smaller: list[dict[str, Any]]) -> None:
        rebuilt, kept = _history_after(history, wire, smaller)
        agent._session_history = _session_after(agent, history, kept, archive)
        agent._chat_history = rebuilt
        if not persist:
            return
        try:
            agent.save_session()
        except (JsonStorageError, OSError):
            agent._chat_history, agent._session_history = history, old_session
            raise

    try:
        smaller = compaction_run.compacted(
            agent, wire[:held], reason=reason, native=False, tail=tuple(wire[held:]), persist=store,
            compaction_id=compaction_id, chat=True,
        )
    finally:
        _remember(agent)
    return smaller is not None


def _remember(agent: Any) -> None:
    """Carry the retry mark over to the next chat turn: a turn's state is new each time, the conversation is not."""
    agent._chat_compaction_mark = (agent.current_session, agent._state.compaction_next_at)


def _has_something_to_cut(agent: Any, wire: list[dict[str, Any]]) -> bool:
    """Whether the surgeon could cut anything: a first message that is one huge paste has nothing before it to give up,
    and a paid call that can only say so is not made."""
    return any(
        not item.pinned and (item.kind != "person" or agent._count_tokens(item.text) >= PASTE_MIN_TOKENS)
        for item in to_items(wire, native=False).items
    )


def compact_if_due(agent: Any) -> bool:
    """At the start of a chat turn, with the person's new message already last in the history.

    The new message is not yet answered, so it is pinned whole; the model is told the originals are archived. When
    nothing is cut (the surgeon failed, or found nothing) the caller goes on with the old trimming.
    """
    history = agent._chat_history
    wire = _wire(history)
    session, mark = getattr(agent, "_chat_compaction_mark", (None, 0))
    agent._state.compaction_next_at = mark if session == agent.current_session else 0
    due = compaction_run.due(agent, wire)
    _remember(agent)
    return due and _has_something_to_cut(agent, wire) and _compact(agent, history, wire, reason="limit", tail=0, persist=False)


def compact_last_reply(agent: Any, compaction_id: str) -> bool:
    """``/compact`` between turns, the last turn being a chat reply: the conversation before it is cut, the reply stays.

    False when the last turn has no chat conversation to cut (a shell command, or a reply that never reached it).
    """
    history = getattr(agent, "_chat_history", None) or []
    previous = agent._session_history[-1] if agent._session_history else {}
    if not history or history[-1]["role"] != "assistant" or previous.get("result") not in (
        history[-1]["content"], redact_value(history[-1]["content"])
    ):
        return False
    _compact(agent, history, _wire(history), reason="command", tail=1, persist=True, compaction_id=compaction_id)
    return True
