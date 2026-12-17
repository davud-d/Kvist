# -*- coding: utf-8 -*-
"""When a run's conversation is compacted, and how one compaction is carried out.

Before each model request the run measures the request the way ``call_native_action_model`` does
(scaled to the provider's tokens, system prompt and tool schemas included). When it has come close to
the context limit the surgeon (``compaction``) cuts the conversation, and the run continues with the
result. A failure leaves everything as it was: the size-based trimming of old tool output
(``native_tools.compact_history``) is still there as the fallback.

The person is told through the ``compaction`` event (``compaction_events``); a UI that does not draw it gets
the same facts as ``print_result`` lines (a failure through ``print_error``, as the other "the run goes on in a
poorer way" lines do).

The person can also ask for a compaction (``/compact``), at any size: ``request`` queues it for the next safe point,
before the next model request, and ``compact_if_due`` carries it out; ``compacted(reason="command")`` is what both
that and the conversation between turns (``compaction_command``) use.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kernel.agent import compaction, compaction_events
from kernel.agent.agent_model import context_token_limit, native_input_tokens
from kernel.agent.agent_state import RunCancelled
from kernel.agent.compaction import CompactionFailed
from kernel.agent.conversation_items import apply, to_items
from kernel.agent.native_tools import text_protocol_messages
from kernel.sandbox.redaction import redact_text
from kernel.session.durable_json import JsonStorageError

# Compaction costs a minute or more and a paid call per round, so it is not started early: at 90% a
# provider that counts a little differently from us (the ledger's scale is only learned from replies)
# is still short of its real limit, and the old trimming has not yet begun (it acts above 100%).
TRIGGER_SHARE = 0.9
# What the conversation should come to afterwards: a share of the room that the system prompt and the tool
# schemas leave it. Those take tens of thousands of tokens, so on a small window a share of the whole
# limit would leave the conversation nothing. Low enough that compaction does not come back after a few
# steps, high enough that what the run still needs is not cut for the sake of the number.
TARGET_SHARE = 0.3
# A compaction the person asked for is refused below this much conversation (of items, local tokens): the surgeon
# itself costs a cent or more and half a minute, and cutting a few thousand tokens does not pay it back.
COMMAND_MIN_TOKENS = 5000
# What a requested compaction aims at: this share of the conversation's own items, so that it saves money on a
# window far larger than the conversation too (the limit-based target is 30% of the whole room).
COMMAND_TARGET_SHARE = 0.3
# After an attempt (it failed, or cut too little) the next one waits until the request has grown by
# this much: the same conversation would meet the same surgeon and the same result.
RETRY_GROWTH_SHARE = 0.1
# Counting a conversation of hundreds of thousands of tokens costs about a tenth of a second, at every step.
# Far below the trigger the size is the last request's plus the messages added since; from this share of the
# limit on, the exact count decides. The estimate errs by a few percent at most, so 80% cannot be 90%.
ESTIMATE_TRUSTED_BELOW = 0.8

# What a failure can be besides CompactionFailed: a conversation that does not have the shape the items
# expect (a damaged resumed file). The run must outlive a defect in a step that only saves space, so
# it is reported (with its type) and the run goes on.
_MALFORMED = (ValueError, KeyError, TypeError, IndexError)


def request_size(agent: Any, messages: list[dict[str, Any]], native: bool | None = None) -> int:
    """The request these messages make, in the provider's tokens (as the model call measures it).

    ``native`` says which protocol the messages are written for; between turns the state does not know.
    """
    state = agent._state
    if state.native_tools if native is None else native:
        tokens = native_input_tokens(agent, messages, state.native_tool_defs)
    else:
        tokens = sum(agent._count_tokens(message["content"]) for message in text_protocol_messages(messages))
    return agent._context_ledger.scaled(tokens)


def note_sent(agent: Any, messages: list[dict[str, Any]]) -> None:
    """A request with these messages has just been made: its size (the ledger's) is the start of the next estimate."""
    agent._state.compaction_sent = (messages, len(messages), agent._context_ledger.prompt)


def _message_tokens(agent: Any, message: dict[str, Any]) -> int:
    if agent._state.native_tools:
        return agent._count_tokens(json.dumps(message, ensure_ascii=False))
    return agent._count_tokens(message["content"]) if message.get("role") != "tool" else agent._count_tokens(
        text_protocol_messages([message])[0]["content"]
    )


def estimated_size(agent: Any, messages: list[dict[str, Any]]) -> int | None:
    """The request's size from the last request's and the messages added since; None when there is no such start."""
    sent = agent._state.compaction_sent
    if sent is None or sent[0] is not messages or sent[1] > len(messages) or sent[2] <= 0:
        return None
    added = sum(_message_tokens(agent, message) for message in messages[sent[1]:])
    return sent[2] + agent._context_ledger.scaled(added)


def _fixed_tokens(agent: Any, messages: list[dict[str, Any]], native: bool) -> int:
    """What every request carries whatever is cut (local tokens): the system messages and the tool schemas."""
    state = agent._state
    system = [message for message in messages if message.get("role") == "system"]
    if native:
        return native_input_tokens(agent, system, state.native_tool_defs)
    return sum(agent._count_tokens(str(message.get("content") or "")) for message in system)


def may_try(agent: Any, size: int) -> bool:
    """False while the request has not grown enough since the last attempt.

    "Grown" is measured from the lowest size seen since then: when the old trimming of tool output (or
    anything else) brings the request down, the mark comes down with it. Otherwise a failed attempt at 91%
    followed by a fall to 75% would wait for 101%, which a conversation that is trimmed at 100% never reaches.
    """
    state = agent._state
    if state.compaction_next_at:
        growth = int(context_token_limit(agent) * RETRY_GROWTH_SHARE)
        state.compaction_next_at = min(state.compaction_next_at, size + growth)
    return size >= state.compaction_next_at


def due(agent: Any, messages: list[dict[str, Any]]) -> bool:
    limit = context_token_limit(agent)
    size = estimated_size(agent, messages)
    if size is None or size >= limit * ESTIMATE_TRUSTED_BELOW:
        size = request_size(agent, messages)
    # may_try first, every time: it lowers the mark as the request falls, even while it is far below the trigger.
    allowed = may_try(agent, size)
    return allowed and size >= limit * TRIGGER_SHARE


def request(agent: Any) -> bool:
    """The person asked for a compaction while a run goes on: it is carried out before the run's next request.

    False when no run is going on, or one is already queued (the person is told either way by the caller).
    """
    with agent._compaction_lock:
        if not agent._run_active or agent._compaction_queued:
            return False
        queued = agent._compaction_queued = compaction_events.allocate_id(agent)
    compaction_events.Life(agent, queued, "command").queued()
    return True


def compact_if_due(agent: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The conversation after a compaction, or None when none was due or it did not cut anything."""
    if not messages:
        return None
    with agent._compaction_lock:
        asked, agent._compaction_queued = agent._compaction_queued, ""
    if asked:
        return compacted(agent, messages, reason="command", compaction_id=asked)
    if not due(agent, messages):
        return None
    return compacted(agent, messages)


def compacted(
    agent: Any,
    messages: list[dict[str, Any]],
    *,
    reason: str = "limit",
    native: bool | None = None,
    tail: tuple[dict[str, Any], ...] = (),
    persist: Callable[[list[dict[str, Any]]], None] | None = None,
    compaction_id: str | None = None,
    chat: bool = False,
) -> list[dict[str, Any]] | None:
    """Compact *messages* now; the new list, or None (failed or nothing to cut), with the person told.

    ``tail`` is what comes after *messages* and is not cut (a finished run's last answer, which the next turn
    expects to find last); it is in the sizes, the context and the result, and since an answer follows *messages*
    the model has read all of them. ``persist(result)`` stores the
    result before the person is told it is done; a storage failure it raises is a failed compaction.

    ``chat`` says the conversation is a chat reply's, whose model has no tools: the notice and the failure line
    are written for that (``chat_compaction`` is the caller).

    ``RunCancelled`` is passed on after the person is told: Esc during the surgeon's calls stops the run as it
    does anywhere else, and the conversation is as it was.
    """
    state = agent._state
    native = bool(state.native_tools) if native is None else native
    asked = reason == "command"
    limit = context_token_limit(agent)
    before = request_size(agent, [*messages, *tail], native)
    growth = int(limit * RETRY_GROWTH_SHARE)
    # Set first so that every way out below (a failure included) waits for the conversation to grow.
    state.compaction_next_at = before + growth
    life = compaction_events.Life(agent, compaction_id or compaction_events.allocate_id(agent), reason, chat=chat)
    if not (agent.config.compact_model or agent.config.fast_model):
        # Nothing to run the surgeon on: said once for the automatic kind (not at every attempt for the rest of
        # the run), always for a person who asked.
        if asked or not state.compaction_unavailable_told:
            state.compaction_unavailable_told = True
            life.failed("no model is set for it: neither compact_model nor fast_model" if not life.ru
                        else "для этого не задана модель: ни compact_model, ни fast_model")
        return None
    scale = agent._context_ledger.scale or 1.0
    target = max(1, int((limit / scale - _fixed_tokens(agent, messages, native)) * TARGET_SHARE))
    try:
        conversation = to_items(messages, native=native, answered=bool(tail))
    except _MALFORMED as error:
        life.failed(f"{type(error).__name__}: {error}")
        return None
    if asked:
        items_tokens = sum(agent._count_tokens(item.text) for item in conversation.items)
        if items_tokens < COMMAND_MIN_TOKENS:
            life.nothing_to_cut(
                before, conversation.items,
                f"Nothing to compact: the conversation is only ~{compaction_events.thousands(items_tokens)} tokens, and a compaction "
                f"(a cent or more, half a minute) pays off from ~{compaction_events.thousands(COMMAND_MIN_TOKENS)}."
                if not life.ru else
                f"Сжимать нечего: в разговоре всего ~{compaction_events.thousands(items_tokens)} токенов, а сжатие (цент и больше, "
                f"полминуты) окупается от ~{compaction_events.thousands(COMMAND_MIN_TOKENS)}.",
            )
            return None
        target = max(1, min(target, int(items_tokens * COMMAND_TARGET_SHARE)))
    life.started(before, limit)
    try:
        result = compaction.compact(
            agent,
            conversation.items,
            reason=reason,
            target_tokens=target,
            # Where the agent's read_file finds ".kvist/compact/...": its own workspace, which for a best-of
            # executor is its worktree, not the folder its sessions are kept in.
            session_root=agent.executor.workspace,
            session=agent.current_session,
            progress=life.progress,
            compaction_id=life.id,
            working=not tail,
        )
        smaller = apply(conversation, result, reason=reason, chat=chat)
    except (RunCancelled, KeyboardInterrupt):
        life.cancelled()
        raise
    except CompactionFailed as error:
        life.failed(str(error))
        return None
    except _MALFORMED as error:
        life.failed(f"{type(error).__name__}: {error}")
        return None
    if not result.changes:
        if asked:
            life.nothing_to_cut(before, conversation.items, "Nothing to compact: the surgeon found nothing to cut."
                                if not life.ru else "Сжимать нечего: резать там нечего.", cost_usd=result.cost_usd)
        else:
            life.failed("nothing in it could be cut" if not life.ru else "резать там нечего")
        return None
    smaller = [*smaller, *tail]
    after = request_size(agent, smaller, native)
    state.compaction_next_at = after + growth
    state.compaction_sent = None
    if persist is not None:
        try:
            persist(smaller)
        except (JsonStorageError, OSError) as error:
            life.failed(f"could not store it: {redact_text(str(error))}")
            return None
    compaction_events.write_context(agent, result.compaction_id, smaller, native=native)
    life.finished(before, after, conversation.items, result)
    return smaller


