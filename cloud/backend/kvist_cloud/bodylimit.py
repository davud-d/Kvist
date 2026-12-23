# -*- coding: utf-8 -*-
"""A cap on request bodies, checked before any endpoint reads one.

Without it every JSON endpoint buffers and parses whatever size arrives, so one signed-in person could make the app
hold tens of megabytes per request. Most bodies are small; a message with photos is the one big thing a person sends,
and a machine's export upload streams under its own limit (exports.MAX_ARCHIVE_BYTES).
"""
from __future__ import annotations

import json
import re

from . import images

DEFAULT_MAX_BYTES = 1024 * 1024
# A message with photos: the text limit images.prepare enforces, and room for the JSON around it.
MESSAGE_MAX_BYTES = images.MAX_MESSAGE_CHARS + 64 * 1024
# The model gateway carries a whole conversation per call: the context cap in tokens (Russian is ~5 bytes a token in
# JSON) plus base64 screenshots. Keep deploy/nginx `location ~ ^/gateway/llm/` at the same number.
LLM_MAX_BYTES = 32 * 1024 * 1024
LLM_PATHS = re.compile(r"^/gateway/llm/")
MESSAGE_PATHS = re.compile(r"^/api/tasks(/\d+/messages)?$")
# One uploaded file (uploads.MAX_FILE_BYTES, 20 MiB) and the multipart framing around it. Keep the matching location
# in deploy/nginx at the same number.
UPLOAD_MAX_BYTES = 20 * 1024 * 1024 + 256 * 1024
UPLOAD_PATHS = re.compile(r"^/api/projects/[^/]+/files$")
UNCAPPED_PATHS = re.compile(r"^/gateway/exports/[^/]+$")


def limit_for(method: str, path: str) -> int | None:
    """The largest body this request may carry; None when the endpoint keeps its own limit."""
    if method == "PUT" and UNCAPPED_PATHS.match(path):
        return None
    if method == "POST" and LLM_PATHS.match(path):
        return LLM_MAX_BYTES
    if method == "POST" and UPLOAD_PATHS.match(path):
        return UPLOAD_MAX_BYTES
    if method == "POST" and MESSAGE_PATHS.match(path):
        return MESSAGE_MAX_BYTES
    return DEFAULT_MAX_BYTES


class BodyLimit:
    """ASGI middleware: 413 for a declared length over the limit; a body without one is read up to it, then replayed."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = limit_for(scope["method"], scope["path"])
        if limit is None:
            return await self.app(scope, receive, send)
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            if not declared.isdigit() or int(declared) > limit:
                return await _too_large(send, scope["path"])
            return await self.app(scope, receive, send)
        # No declared length (chunked): the server cannot tell ahead, so the body is read here, counted, and replayed.
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return await self.app(scope, _replay([message]), send)
            size += len(message.get("body", b""))
            if size > limit:
                return await _too_large(send, scope["path"])
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        whole = {"type": "http.request", "body": b"".join(chunks), "more_body": False}
        return await self.app(scope, _replay([whole], receive), send)


def _replay(messages: list[dict], then=None):
    async def receive() -> dict:
        if messages:
            return messages.pop(0)
        if then is None:
            return {"type": "http.disconnect"}
        return await then()

    return receive


async def _too_large(send, path: str) -> None:
    message = "The request is too large. / Запрос слишком большой."
    if path.startswith("/gateway/llm/anthropic/"):
        error = {"type": "error", "error": {"type": "request_too_large", "message": message}}
    elif LLM_PATHS.match(path):
        error = {"error": {"message": message, "type": "request_too_large", "code": "request_too_large"}}
    else:
        error = {"error": {"code": "too_large", "message": message}}
    body = json.dumps(error).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
