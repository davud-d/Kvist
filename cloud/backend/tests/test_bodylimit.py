# -*- coding: utf-8 -*-
"""The request body cap: small by default, room for photos in a message, none for a machine's export upload."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from kvist_cloud.bodylimit import DEFAULT_MAX_BYTES, MESSAGE_MAX_BYTES, BodyLimit, limit_for


def test_limits_follow_the_endpoint():
    assert limit_for("PATCH", "/api/me") == DEFAULT_MAX_BYTES
    assert limit_for("POST", "/api/tasks") == MESSAGE_MAX_BYTES
    assert limit_for("POST", "/api/tasks/12/messages") == MESSAGE_MAX_BYTES
    assert limit_for("POST", "/api/tasks/12/cancel") == DEFAULT_MAX_BYTES
    assert limit_for("PUT", "/gateway/exports/abc") is None
    assert MESSAGE_MAX_BYTES > DEFAULT_MAX_BYTES


def test_nginx_lets_through_what_the_app_accepts():
    """A smaller number in front of the app answers 413 to photos the app would have taken."""
    units = {"k": 1024, "m": 1024 * 1024}
    for config in (Path(__file__).parents[2] / "deploy" / "nginx").glob("*.conf"):
        text = config.read_text(encoding="utf-8")
        patterns = {pattern: int(size) * units[unit] for pattern, size, unit in re.findall(
            r"location ~ (\S+) \{[^}]*?client_max_body_size (\d+)([km]);", text)}
        for path in ("/api/tasks", "/api/tasks/12/messages", "/api/projects/3/files", "/gateway/llm/v1/messages"):
            sizes = [size for pattern, size in patterns.items() if re.search(pattern, path)]
            assert sizes and sizes[0] >= limit_for("POST", path), (config.name, path)


def run(chunks: list[bytes], headers=(), path="/api/me", method="PATCH"):
    """Sends a body through the middleware; returns (status, the body the app read)."""
    seen = {}

    async def app(scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        seen["body"] = body
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    incoming = [{"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
                for index, chunk in enumerate(chunks)]
    sent = []

    async def receive():
        return incoming.pop(0)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": list(headers)}
    asyncio.run(BodyLimit(app)(scope, receive, send))
    return sent[0]["status"], seen.get("body")


def test_a_declared_length_over_the_limit_is_refused_unread():
    status, read = run([b"x"], headers=[(b"content-length", str(DEFAULT_MAX_BYTES + 1).encode())])
    assert (status, read) == (413, None)


def test_a_body_without_a_length_is_counted_as_it_comes():
    piece = b"x" * (64 * 1024)
    assert run([piece] * 17)[0] == 413
    status, read = run([piece] * 3)
    assert (status, read) == (200, piece * 3)


def test_a_message_with_photos_passes_and_an_export_is_not_capped_here():
    big = b"x" * (DEFAULT_MAX_BYTES * 3)
    assert run([big], path="/api/tasks", method="POST")[0] == 200
    assert run([big], path="/gateway/exports/abc", method="PUT")[0] == 200
