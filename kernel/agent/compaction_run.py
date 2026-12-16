# -*- coding: utf-8 -*-
"""When a run's conversation is compacted, and how one compaction is carried out.

Before each model request the run measures the request the way ``call_native_action_model`` does
(scaled to the provider's tokens, system prompt and tool schemas included). When it has come close to
the context limit the surgeon (``compaction``) cuts the conversation, and the run continues with the
result. A failure leaves everything as it was: the size-based trimming of old tool output
(``native_tools.compact_history``) is still there as the fallback.

The person is told when it starts and when it ends through ``print_result``, the channel that every
frontend renders in the transcript (``print_notice`` is a toast that some screens do not have); a failure
goes through ``print_error``, as the other "the run goes on in a poorer way" lines do.
"""
from __future__ import annotations

import json
from typing import Any

from kernel.agent import compaction
from kernel.agent.agent_model import context_token_limit, native_input_tokens
from kernel.agent.compaction import CompactionFailed
from kernel.agent.conversation_items import apply, to_items
from kernel.agent.native_tools import text_protocol_messages

# Compaction costs a minute or more and a paid call per round, so it is not started early: at 90% a
# provider that counts a little differently from us (the ledger's scale is only learned from replies)
# is still short of its real limit, and the old trimming has not yet begun (it acts above 100%).
TRIGGER_SHARE = 0.9
# What the whole request should come to afterwards. Low enough that compaction does not come back
# after a few steps, high enough that what the run still needs is not cut for the sake of the number.
TARGET_SHARE = 0.3
# After an attempt (it failed, or cut too little) the next one waits until the request has grown by
# this much: the same conversation would meet the same surgeon and the same result.
RETRY_GROWTH_SHARE = 0.1

# What a failure can be besides CompactionFailed: a conversation that does not have the shape the items
# expect (a damaged resumed file). The run must outlive a defect in a step that only saves space, so
# it is reported (with its type) and the run goes on.
_MALFORMED = (ValueError, KeyError, TypeError, IndexError)


def request_size(agent: Any, messages: list[dict[str, Any]]) -> int:
    """The request these messages make, in the provider's tokens (as the model call measures it)."""
    state = agent._state
    if state.native_tools:
        tokens = native_input_tokens(agent, messages, state.native_tool_defs)
    else:
        tokens = sum(agent._count_tokens(message["content"]) for message in text_protocol_messages(messages))
    return agent._context_ledger.scaled(tokens)


def _fixed_tokens(agent: Any, messages: list[dict[str, Any]]) -> int:
    """What every request carries whatever is cut (local tokens): the system messages and the tool schemas."""
    state = agent._state
    system = [message for message in messages if message.get("role") == "system"]
    if state.native_tools:
        return native_input_tokens(agent, system, state.native_tool_defs)
    return sum(agent._count_tokens(str(message.get("content") or "")) for message in system)


def may_try(agent: Any, size: int) -> bool:
    """False while the request has not grown enough since the last attempt."""
    return size >= agent._state.compaction_next_at


def due(agent: Any, messages: list[dict[str, Any]]) -> bool:
    size = request_size(agent, messages)
    return size >= context_token_limit(agent) * TRIGGER_SHARE and may_try(agent, size)


def compact_if_due(agent: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The conversation after a compaction, or None when none was due or it did not cut anything."""
    if not messages or not due(agent, messages):
        return None
    return compacted(agent, messages)


def compacted(agent: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Compact *messages* now; the new list, or None (failed or nothing to cut), with the person told.

    ``RunCancelled`` is not caught: Esc during the surgeon's calls stops the run as it does anywhere else.
    """
    state = agent._state
    limit = context_token_limit(agent)
    before = request_size(agent, messages)
    growth = int(limit * RETRY_GROWTH_SHARE)
    # Set first so that every way out below (a failure included) waits for the conversation to grow.
    state.compaction_next_at = before + growth
    scale = agent._context_ledger.scale or 1.0
    target = max(1, int(limit * TARGET_SHARE / scale) - _fixed_tokens(agent, messages))
    _say_start(agent, before, limit)
    try:
        conversation = to_items(messages, native=bool(state.native_tools))
        result = compaction.compact(
            agent,
            conversation.items,
            reason="limit",
            target_tokens=target,
            # Where the agent's read_file finds ".kvist/compact/...": its own workspace, which for a best-of
            # executor is its worktree, not the folder its sessions are kept in.
            session_root=agent.executor.workspace,
            session=getattr(agent, "current_session", "default"),
        )
        smaller = apply(conversation, result, reason="limit")
    except CompactionFailed as error:
        _say_failure(agent, str(error))
        return None
    except _MALFORMED as error:
        _say_failure(agent, f"{type(error).__name__}: {error}")
        return None
    if not result.changes:
        _say_failure(agent, "nothing in it could be cut" if state.response_language != "ru" else "резать там нечего")
        return None
    after = request_size(agent, smaller)
    state.compaction_next_at = after + growth
    _say_end(agent, before, after, result)
    return smaller


# ── what the person is told ─────────────────────────────────────────────────


def _thousands(tokens: int) -> str:
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else str(tokens)


def _russian(agent: Any) -> bool:
    return agent._state.response_language == "ru"


def _say_start(agent: Any, before: int, limit: int) -> None:
    sizes = f"~{_thousands(before)} / {_thousands(limit)}"
    agent._ui.print_result(
        f"Сжимаю разговор: занято {sizes} токенов. Дешёвая модель вырежет то, что уже не нужно; оригиналы "
        "останутся в .kvist/compact. Это займёт минуту или больше."
        if _russian(agent)
        else f"Compacting the conversation: {sizes} tokens used. A cheap model cuts what is no longer needed; "
        "the originals stay in .kvist/compact. This takes a minute or more."
    )


def _say_end(agent: Any, before: int, after: int, result: compaction.CompactionResult) -> None:
    cut = len(result.changes)
    ru = _russian(agent)
    price = "" if result.cost_usd is None else (f", стоимость ${result.cost_usd:.4f}" if ru else f", cost ${result.cost_usd:.4f}")
    agent._ui.print_result(
        f"Разговор сжат: ~{_thousands(before)} → ~{_thousands(after)} токенов, изменено фрагментов: {cut}{price}."
        if ru
        else f"Conversation compacted: ~{_thousands(before)} → ~{_thousands(after)} tokens, {cut} "
        f"item{'' if cut == 1 else 's'} changed{price}."
    )


def _say_failure(agent: Any, why: str) -> None:
    agent._ui.print_error(
        f"Не удалось сжать разговор ({why}). Работа продолжается; когда места не хватит, старые выводы "
        "инструментов будут сокращены."
        if _russian(agent)
        else f"The conversation could not be compacted ({why}). The run continues; when room runs out, "
        "older tool output is shortened instead."
    )
    agent._ui.debug_print(f"[compaction] failed: {json.dumps(why, ensure_ascii=False)}")
