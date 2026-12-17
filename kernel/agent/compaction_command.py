# -*- coding: utf-8 -*-
"""``/compact`` between turns: cut the conversation the next turn will replay.

The next turn opens with the last run's record in the session's ``.native.jsonl`` (``agent_runtime._previous_native_turn``),
and gives it up when the record does not end with an assistant message without calls whose text is the stored result.
So the last answer is never cut and stays last: the compaction works on everything before it, the notice lands
before the answer, and the record is written back with the run, provider, model and tools it was written for.

During a run the same thing is asked for with ``compaction_run.request`` and happens before the run's next request;
a request the run ended before reaching is carried out here, right after the turn.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from kernel.agent import compaction, compaction_events, compaction_run
from kernel.agent.agent_runtime import _written_for_protocol
from kernel.agent.agent_state import RunCancelled
from kernel.agent.task_control import PAUSED
from kernel.session.agent_logging import get_native_path, session_root
from kernel.session.durable_json import JsonStorageError
from kernel.session.session_events import native_run_identity, read_native_conversation, write_native_messages


def _life(agent: Any) -> compaction_events.Life:
    next_id = compaction._next_compaction_id(Path(agent.executor.workspace), agent.current_session)
    return compaction_events.Life(agent, next_id, "command")


def _nothing(agent: Any, why_en: str, why_ru: str) -> None:
    life = _life(agent)
    life.nothing_to_cut(0, [], why_ru if life.ru else why_en)


def compact_between_turns(agent: Any) -> str:
    """Compact the conversation the next turn will replay, now; the line that says how it went.

    Esc ends it with a ``cancelled`` event and the conversation as it was; nothing is raised for it.
    """
    if not agent._idle_compaction.acquire(blocking=False):
        _nothing(agent, "A compaction is already running.", "Сжатие уже идёт.")
        return agent._last_compaction_message
    try:
        if agent.control.state == PAUSED:
            _nothing(agent, "A paused task is waiting: resume or stop it first.",
                     "Задача на паузе: сначала продолжи её или останови.")
            return agent._last_compaction_message
        # Clears a stop that came before this started, and reads "running" while it goes on.
        agent._reset_cancel()
        try:
            _compact_last_run(agent)
        except (RunCancelled, KeyboardInterrupt):
            agent.control.request_cancel("user_cancelled")
            agent.control.reached_safe_point()
        else:
            agent.control.finish()
        return agent._last_compaction_message
    finally:
        agent._idle_compaction.release()


def _compact_last_run(agent: Any) -> None:
    history = agent._session_history
    previous = history[-1] if history and isinstance(history[-1], dict) else {}
    run_id = previous.get("native_run_id")
    if not run_id:
        _nothing(agent, "Nothing to compact yet: there is no finished answer in this session.",
                 "Сжимать пока нечего: в этой сессии нет завершённого ответа.")
        return
    path, root = get_native_path(agent, agent.current_session), session_root(agent)
    try:
        identity = native_run_identity(path, root, run_id)
        messages = None if identity is None else read_native_conversation(
            path, root, run_id=run_id, provider=identity[0], model=identity[1], tools=identity[2],
            require_intact_prefix=True,
        )
    except (JsonStorageError, OSError) as error:
        _nothing(agent, f"Nothing to compact: the saved conversation cannot be read ({error}).",
                 f"Сжимать нечего: сохранённый разговор не читается ({error}).")
        return
    last = messages[-1] if messages else {}
    # What the next turn's replay insists on: it ends on the answer the history holds.
    if (identity is None or last.get("role") != "assistant" or last.get("tool_calls")
            or str(last.get("content", "")).strip() != previous.get("result")):
        _nothing(agent, "Nothing to compact: the last answer has no saved conversation to cut.",
                 "Сжимать нечего: у последнего ответа нет сохранённого разговора.")
        return
    provider, model, tools = identity

    def store(compacted: list[dict[str, Any]]) -> None:
        write_native_messages(path, root, run_id=run_id, provider=provider, model=model, tools=tools,
                              messages=compacted, start=0)

    compaction_run.compacted(
        agent, messages[:-1], reason="command", native=_written_for_protocol(messages, native=True),
        tail=(last,), persist=store,
    )


def compact_after_turn(agent: Any) -> None:
    """A compaction asked for during a run that ended before its next request: now, with the run's conversation."""
    with agent._compaction_lock:
        asked, agent._compaction_queued = agent._compaction_queued, False
    if asked:
        compact_between_turns(agent)
