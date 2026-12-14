# -*- coding: utf-8 -*-
"""The built-in Gmail server of a Kvist Cloud machine."""
from __future__ import annotations

import io
import json
import urllib.error

from kernel import cloud_mail_mcp


def test_offered_only_with_the_cloud_environment(monkeypatch):
    monkeypatch.delenv(cloud_mail_mcp.URL_ENV, raising=False)
    assert not cloud_mail_mcp.configured()
    monkeypatch.setenv(cloud_mail_mcp.URL_ENV, "https://cloud.test/gateway/mail")
    monkeypatch.setenv(cloud_mail_mcp.KEY_ENV, "1.signature")
    server = cloud_mail_mcp.live_server()
    assert server.name == "gmail" and server.readonly_tools == {"search", "read_thread"}


def test_tools_ask_the_cloud(monkeypatch):
    monkeypatch.setenv(cloud_mail_mcp.URL_ENV, "https://cloud.test/gateway/mail")
    monkeypatch.setenv(cloud_mail_mcp.KEY_ENV, "1.signature")
    asked = []

    def answer(request, timeout):
        asked.append((request.full_url, json.loads(request.data), request.headers["Authorization"]))
        return io.BytesIO(b'{"messages": []}')

    monkeypatch.setattr(cloud_mail_mcp.urllib.request, "urlopen", answer)
    result = cloud_mail_mcp.call({"name": "read_thread", "arguments": {"thread_id": "f1"}})
    assert not result["isError"]
    assert asked == [("https://cloud.test/gateway/mail/thread", {"thread_id": "f1"}, "Bearer 1.signature")]

    def refuse(request, timeout):
        body = io.BytesIO(b'{"error": {"message": "not connected"}}')
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, body)

    monkeypatch.setattr(cloud_mail_mcp.urllib.request, "urlopen", refuse)
    result = cloud_mail_mcp.call({"name": "search", "arguments": {"query": "x"}})
    assert result["isError"] and result["content"][0]["text"] == "not connected"
