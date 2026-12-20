# -*- coding: utf-8 -*-
"""A fake Anthropic and DeepSeek for gateway tests: an ``httpx.MockTransport`` handler that records every request."""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx

ANTHROPIC_HOST = "api.anthropic.com"
DEEPSEEK_HOST = "api.deepseek.com"


@dataclass(slots=True)
class Seen:
    host: str
    path: str
    headers: dict[str, str]
    body: dict


def _sse(events: list[tuple[str, dict] | str]) -> list[bytes]:
    chunks = []
    for item in events:
        if isinstance(item, str):
            chunks.append(f"data: {item}\n\n".encode())
            continue
        name, data = item
        head = f"event: {name}\n" if name else ""
        chunks.append(f"{head}data: {json.dumps(data)}\n\n".encode())
    return chunks


def anthropic_stream(final_usage: bool = True) -> list[bytes]:
    events: list[tuple[str, dict] | str] = [
        ("message_start", {"type": "message_start", "message": {"id": "msg_1", "usage": {
            "input_tokens": 11, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0, "output_tokens": 1}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": "Hi"}}),
    ]
    if final_usage:
        events.append(("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                         "usage": {"output_tokens": 7}}))
        events.append(("message_stop", {"type": "message_stop"}))
    return _sse(events)


def openai_stream(final_usage: bool = True) -> list[bytes]:
    events: list[tuple[str, dict] | str] = [
        ("", {"choices": [{"delta": {"content": "Hi"}}]}),
    ]
    if final_usage:
        events.append(("", {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 5,
                                                      "prompt_cache_hit_tokens": 4}}))
        events.append("[DONE]")
    return _sse(events)


ANTHROPIC_JSON = {"id": "msg_1", "type": "message", "content": [{"type": "text", "text": "Hi"}],
                  "usage": {"input_tokens": 11, "output_tokens": 7}}
OPENAI_JSON = {"id": "c1", "choices": [{"message": {"role": "assistant", "content": "Hi"}}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], die: bool) -> None:
        self.chunks = chunks
        self.die = die

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.die:
            raise httpx.ReadError("upstream died")


@dataclass(slots=True)
class VendorFake:
    """``mode``: ok | status (answers ``status`` with ``error_body``) | cut (the stream ends without final usage)
    | die (the stream breaks after its chunks) | unreachable (connect error)."""

    mode: str = "ok"
    status: int = 500
    error_body: dict = field(default_factory=lambda: {"error": {"message": "vendor says no"}})
    requests: list[Seen] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append(Seen(request.url.host, request.url.path, dict(request.headers), body))
        if self.mode == "unreachable":
            raise httpx.ConnectError("no route", request=request)
        if self.mode == "status":
            return httpx.Response(self.status, json=self.error_body)
        anthropic = request.url.host == ANTHROPIC_HOST
        if not body.get("stream"):
            return httpx.Response(200, json=ANTHROPIC_JSON if anthropic else OPENAI_JSON,
                                  headers={"set-cookie": "vendor=1", "x-vendor-secret": "leak"})
        final = self.mode not in ("cut", "die")
        chunks = anthropic_stream(final) if anthropic else openai_stream(final)
        return httpx.Response(200, headers={"content-type": "text/event-stream", "x-vendor-secret": "leak"},
                              stream=_Chunks(chunks, self.mode == "die"))
