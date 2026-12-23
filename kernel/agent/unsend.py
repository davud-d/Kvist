# -*- coding: utf-8 -*-
"""Taking back a message the person stopped before Kvist said or did anything about it.

Enter was pressed too early: the session is put back as it stood before the message, and the frontend returns
the words to the input. Once an answer has begun to appear or a call has run, a stop is only a stop.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from kernel.session.agent_logging import get_btw_path, get_native_path, get_state_path, session_root
from kernel.session.durable_json import read_private_bytes, update_private_bytes
from kernel.session.session_events import delete_journal, delete_native_conversation

_NOT_READ = object()


@dataclass(slots=True)
class TurnUndo:
    """The session before a message, held until the turn has something to show for it."""

    text: str
    words: str
    session: str
    document: bytes | None
    # What /btw knows of the conversation (btw_card.py): it names the run the conversation file belongs to.
    card: bytes | None
    history: list[dict[str, Any]]
    chat: list[dict[str, Any]] | None
    ledger: dict[str, Any]
    language: str | None
    run_id: str | None
    # Read just before the turn first writes there: it can be large, and most turns are never taken back.
    native: Any = _NOT_READ
    begun: bool = False


def remember(agent: Any, text: str, words: str) -> TurnUndo:
    """``text`` is the message as typed; ``words`` what of it was given to the listener."""
    chat = getattr(agent, "_chat_history", None)
    return TurnUndo(
        text=text,
        words=words,
        session=agent.current_session,
        document=read_private_bytes(get_state_path(agent, agent.current_session), boundary=session_root(agent)),
        card=read_private_bytes(get_btw_path(agent, agent.current_session), boundary=session_root(agent)),
        history=list(agent._session_history),
        chat=None if chat is None else [dict(message) for message in chat],
        ledger=copy.deepcopy(getattr(agent, "_message_ledger", None) or {"last_id": 0, "user_ids": []}),
        language=agent._last_response_language,
        run_id=agent._run_id,
    )


def begun(agent: Any) -> None:
    """Something of the turn reached the person or the workspace: it can no longer be taken back."""
    undo = getattr(agent, "_undo", None)
    if undo is not None:
        undo.begun = True
        # The copies are of no use from here on.
        undo.native = undo.document = undo.card = None


def before_native_write(agent: Any) -> None:
    undo = getattr(agent, "_undo", None)
    if undo is not None and not undo.begun and undo.native is _NOT_READ:
        undo.native = read_private_bytes(get_native_path(agent, undo.session), boundary=session_root(agent))


def due(agent: Any) -> bool:
    """Whether the turn that is ending is one to take back."""
    undo = getattr(agent, "_undo", None)
    return undo is not None and not undo.begun and agent._unsend_asked and agent.control.stopped_at_once()


def restore(agent: Any, undo: TurnUndo) -> None:
    """Put the session back; raises JsonStorageError or OSError when the disk refuses."""
    root = session_root(agent)
    if undo.document is None:
        agent._clear_checkpoint()
    else:
        update_private_bytes(get_state_path(agent, undo.session), lambda _now: undo.document, boundary=root)
    card_path = get_btw_path(agent, undo.session)
    if undo.card is None:
        delete_journal(card_path, root)
    else:
        update_private_bytes(card_path, lambda _now: undo.card, boundary=root)
    agent._btw_noted = None
    native_path = get_native_path(agent, undo.session)
    if undo.native is None:
        delete_native_conversation(native_path, root)
    elif undo.native is not _NOT_READ:
        update_private_bytes(native_path, lambda _now: undo.native, boundary=root)
    agent._native_log = None
    agent._run_id = undo.run_id
    agent._session_history = undo.history
    if undo.chat is not None:
        agent._chat_history = undo.chat
    elif hasattr(agent, "_chat_history"):
        del agent._chat_history
    agent._message_ledger = undo.ledger
    agent._last_response_language = undo.language
    # Notices the turn had already collected are told with the next message.
    agent.returned_note = agent._state.job_note
    agent._journal.discard_turn()
