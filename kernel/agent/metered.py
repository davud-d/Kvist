# -*- coding: utf-8 -*-
"""The cost of the model calls that do not report themselves.

The step loop knows what it sent and reports each call. The permission classifier, memory, the
line said aside, the session title and the like only want an answer, and their tokens are billed
all the same: such a request names its kind under ``USAGE_KIND_KEY``, and ``_send_completion``
reports what the provider counted for it, streamed or whole.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from kernel.context.context_meter import context_usage

# Names the kind of a request for the report; taken out before the request is sent.
USAGE_KIND_KEY = "kvist_usage_kind"
# The calls that are the conversation itself. Every other kind is a side call: it is money spent,
# but not the model the person talks to, and not the answer a frontend is timing.
OWN_USAGE_KINDS = frozenset({"step", "chat", "model", "report"})


def report_usage(
    caller: Any, kind: str, model: str, messages: list, *, usage: Any, text: str, seconds: float,
) -> None:
    """Count one answered call: the provider's numbers, or a local estimate where it sent none.

    ``caller`` is the agent, or a stand-in for it that names the agent to bill in ``usage_owner``
    (the title generator).
    """
    from kernel.agent.agent_model import _emit_usage, _prompt_usage, _usage_token_count

    agent = getattr(caller, "usage_owner", caller)
    if agent is None:
        return
    input_tokens, cache_read, cache_write = _prompt_usage(usage)
    output_tokens = _usage_token_count(usage, "completion_tokens")
    source = "estimated" if input_tokens is None or output_tokens is None else "provider"
    if input_tokens is None:
        input_tokens = sum(agent._count_tokens(str(message.get("content") or "")) for message in messages)
    if output_tokens is None:
        output_tokens = agent._count_tokens(text)
    _emit_usage(agent, model=model, input_tokens=input_tokens,
                output_tokens=output_tokens, kind=kind, duration_seconds=seconds,
                cache_read_tokens=cache_read, cache_write_tokens=cache_write, usage_source=source)


class MeteredStream:
    """A streamed answer that is counted once: when it ends, fails, or is closed early.

    ``done(usage, text)`` gets the usage of the last chunk that carried one (None when the stream
    was left before it) and the text received.
    """

    def __init__(self, stream: Any, done: Any) -> None:
        self._stream = stream
        self._done = done
        self._usage: Any = None
        self._pieces: list[str] = []
        self._counted = False

    def __iter__(self) -> Iterator[Any]:
        try:
            for chunk in self._stream:
                self._usage = getattr(chunk, "usage", None) or self._usage
                self._keep_text(chunk)
                yield chunk
        finally:
            self._count()

    def close(self) -> None:
        self._count()
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def _keep_text(self, chunk: Any) -> None:
        choices = getattr(chunk, "choices", None)
        delta = getattr(choices[0], "delta", None) if choices else None
        for field in ("reasoning_content", "content"):
            piece = getattr(delta, field, None)
            if isinstance(piece, str):
                self._pieces.append(piece)

    def _count(self) -> None:
        if self._counted:
            return
        self._counted = True
        self._done(self._usage, "".join(self._pieces))


def forward_spend(main: Any, usage: dict[str, Any], agent_id: str, kind: str) -> None:
    """Show the main conversation what an agent working for it spent on one call.

    Only the report: that agent's own session keeps the totals, as a child of the main one.
    Interfaces take the context and the model of a ``usage`` as the conversation's own, so those
    stay the main agent's.
    """
    printer = getattr(main._ui, "print_usage", None)
    if printer is None:
        return
    context = context_usage(main)
    printer({**usage, "agent_id": agent_id, "kind": kind, "step": 0, "model": "", "side": True,
             "context_tokens": context.used, "context_limit": context.limit, "duration_seconds": 0.0})
