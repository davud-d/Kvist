# -*- coding: utf-8 -*-
"""OpenAI persistent reasoning behind Kvist's completion interface.

Chat Completions does not have it, so these requests go to the Responses API in
background mode: one request may work for up to 24 hours, the server keeps it
running when the connection drops, and it has to be cancelled by name or it keeps
working (and billing) after Kvist stopped listening.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from kernel.lazy import lazy_import
from kernel.llm.responses_wire import chunk as _chunk, event_chunks, incomplete_reason, usage_of as _usage
from kernel.providers.chatgpt_client import _prompt_cache_key, _request

httpx = lazy_import("httpx")
openai = lazy_import("openai")

_log = logging.getLogger(__name__)

# A long silent stretch is normal here; a dead connection is resumed, not fatal.
_READ_TIMEOUT_SECONDS = 600
_MAX_RESUMES_WITHOUT_PROGRESS = 5
_RESUME_PAUSE_SECONDS = 5


def _persistent_request(kwargs: dict) -> dict:
    request = _request({**kwargs, "reasoning_effort": None, "timeout": None})
    request["background"] = True
    # Persistent reasoning and a fixed effort are mutually exclusive.
    request["reasoning"] = {"summary": "auto", "experimental": {"persistent": {"deadline": "24h"}}}
    request["tools"] = [*request.get("tools", []), {"type": "clock"}]
    request["prompt_cache_key"] = _prompt_cache_key("openai", request)
    if kwargs.get("extra_headers"):
        request["extra_headers"] = kwargs["extra_headers"]
    return request


class PersistentStream:
    """The chunks of one background response; ``close`` cancels it if it is still running."""

    def __init__(self, client: Any, kwargs: dict):
        timeout = httpx.Timeout(_READ_TIMEOUT_SECONDS, connect=10)
        # No SDK retries: a repeated create would start a second paid response.
        self._client = client.with_options(max_retries=0, timeout=timeout)
        self._response_id: str | None = None
        self._sequence = 0
        self._finished = False
        self._closed = threading.Event()
        # Opened and read once here, so a refusal raises from create() and the id is known early.
        self._events = self._client.responses.create(**_persistent_request(kwargs))
        self._iterator = iter(self._events)
        self._first = next(self._iterator, None)
        self._note(self._first)

    def _note(self, event: Any) -> None:
        if event is None:
            return
        response = getattr(event, "response", None)
        if response is not None:
            self._response_id = response.id
        self._sequence = getattr(event, "sequence_number", self._sequence)

    def __iter__(self):
        open_calls: dict[int, list] = {}
        event, self._first = self._first, None
        failures = 0
        while not self._closed.is_set():
            if event is not None:
                yield from self._chunks(event, open_calls)
                if self._finished:
                    return
            try:
                event = next(self._iterator, None)
            except (openai.APIConnectionError, httpx.TransportError) as error:
                _log.warning("persistent response stream dropped: %s", type(error).__name__)
                event = None
            if event is not None:
                self._note(event)
                failures = 0
                continue
            failures += 1
            if failures > _MAX_RESUMES_WITHOUT_PROGRESS or self._response_id is None:
                self.close()
                raise RuntimeError("The persistent response stream was lost / Поток долгого ответа потерян.")
            self._resume()

    def _resume(self) -> None:
        if self._closed.wait(_RESUME_PAUSE_SECONDS):
            return
        try:
            self._events = self._client.responses.retrieve(
                self._response_id, stream=True, starting_after=self._sequence
            )
        except openai.APIConnectionError as error:
            _log.warning("could not resume the persistent response: %s", type(error).__name__)
            self._iterator = iter(())
            return
        self._iterator = iter(self._events)

    def _chunks(self, event: Any, open_calls: dict[int, list]):
        if event.type in {"response.failed", "error"}:
            self._finished = True
            error = getattr(getattr(event, "response", None), "error", None) or event
            code = getattr(error, "code", None) or event.type
            # Server error text can echo inputs; expose only the structured code.
            raise RuntimeError(f"Persistent response failed ({code}) / Долгий ответ не завершён.")
        if event.type == "response.incomplete":
            # The deadline or the output cap: keep what was produced, as for any cut-off answer.
            self._finished = True
            chunk = _chunk(usage=_usage(event.response))
            chunk.choices[0].finish_reason = incomplete_reason(event.response)
            yield chunk
            return
        self._finished = event.type == "response.completed"
        yield from event_chunks(event, open_calls)

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        if not self._finished and self._response_id is not None:
            self._cancel()
        close = getattr(self._events, "close", None)
        if close is not None:
            close()

    def _cancel(self) -> None:
        try:
            self._client.responses.cancel(self._response_id)
        except openai.OpenAIError as error:
            _log.warning("could not cancel persistent response %s: %s", self._response_id, type(error).__name__)


def create_persistent(client: Any, kwargs: dict) -> PersistentStream:
    """Start a persistent response for a streamed chat-completion request."""
    return PersistentStream(client, kwargs)
