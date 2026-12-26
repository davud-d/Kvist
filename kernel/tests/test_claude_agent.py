# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.agent import agent_model
from kernel.config import user_config
from kernel.config.config_info import build_config_info
from kernel.llm import llm_clients as llm
from kernel.llm.reasoning_effort import reasoning_request_kwargs
from kernel.providers import claude_agent as claude
from kernel.ssh import credentials


def _summary():
    return next(p for p in build_config_info()["providers"] if p["id"] == "claude-agent")


@pytest.fixture(autouse=True)
def no_real_cli(monkeypatch):
    monkeypatch.setattr(claude, "_executable", lambda: "fixture-claude")


def test_subscription_is_separate_from_anthropic_and_fast(monkeypatch):
    assert llm.normalize_provider("Claude Agent") == "claude-agent"
    assert llm.normalize_provider("Claude") == "anthropic"
    assert llm.required_secret_keys_for_provider("claude-agent", []) == ()
    assert llm.provider_supports_streaming("claude-agent")
    assert not llm.takes_request_headers("claude-agent")
    assert credentials.from_this_computer("claude-agent") is None
    entry = _summary()
    assert entry["auth_type"] == "oauth" and not entry["has_credentials"]
    assert entry["icon"] == "anthropic"
    assert entry["defaults"] == {"fast": "haiku", "smart": "sonnet"}
    monkeypatch.delenv("AGENT_API_INTERVAL", raising=False)
    config = SimpleNamespace(provider="claude-agent", api_request_interval=5)
    agent = SimpleNamespace(config=config, _rate_limited=True)
    assert agent_model._get_api_interval(agent) == 0
    config.api_interval_user_set = True
    assert agent_model._get_api_interval(agent) == 5


def test_login_reuses_cli_account_and_disconnect_is_local(monkeypatch):
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "do-not-send")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")

    def run(args, **kwargs):
        assert "ANTHROPIC_API_KEY" not in kwargs["env"]
        assert "CLAUDE_CODE_USE_BEDROCK" not in kwargs["env"]
        calls.append(args[1:])
        status = {"loggedIn": len(calls) > 1, "authMethod": "claude.ai", "email": "private@example.org"}
        return subprocess.CompletedProcess(args, 0, json.dumps(status).encode())

    monkeypatch.setattr(subprocess, "run", run)
    assert user_config.ensure_provider_credentials("claude-agent", "sonnet", save_selection=True) == {}
    assert user_config.get_saved_provider() == "claude-agent"
    assert _summary()["has_credentials"]
    assert "private@example.org" not in json.dumps(user_config.load_user_config())
    claude.login()
    claude.disconnect()
    assert user_config.get_saved_provider_or_none() is None
    assert not _summary()["has_credentials"]
    status = ["auth", "status", "--json"]
    assert calls == [status, ["auth", "login", "--claudeai"], status, status]


def test_failed_login_does_not_change_provider(monkeypatch):
    monkeypatch.setattr(claude, "_run", lambda *args: subprocess.CompletedProcess(args, 1, b'{"loggedIn":false}'))
    before = user_config.load_user_config()
    with pytest.raises(RuntimeError, match="claude auth login"):
        user_config.ensure_provider_credentials("claude-agent", "sonnet", save_selection=True)
    assert user_config.load_user_config() == before


def test_list_models_uses_initialize_without_a_prompt(monkeypatch):
    monkeypatch.setattr(claude, "has_credentials", lambda: True)

    def run(args, timeout, data):
        assert json.loads(data)["request"] == {"subtype": "initialize"}
        response = {"request_id": "init", "subtype": "success",
                    "response": {"models": [{"value": "default"}, {"value": "opus"}, {"value": "fable"}]}}
        return subprocess.CompletedProcess(args, 0, json.dumps({"response": response}).encode())

    monkeypatch.setattr(claude, "_run", run)
    assert llm.fetch_available_models("claude-agent", {}) == (["fable", "opus"], None)


@pytest.mark.parametrize(("level", "expected"), [
    ("false", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"),
    ("xhigh", "xhigh"), ("max", "max"), ("persistent", "max"),
])
def test_stream_yields_before_final_result_and_passes_effort(monkeypatch, level, expected):
    finished = []
    monkeypatch.setattr(claude, "has_credentials", lambda: True)

    def events(args, data, timeout, tools):
        assert args[args.index("--effort") + 1] == expected
        assert args[args.index("--tools") + 1] == ""
        assert "--include-partial-messages" in args and "--strict-mcp-config" in args
        assert Path(args[args.index("--system-prompt-file") + 1]).read_text() == "system instructions"
        assert "hello" in json.loads(data)["message"]["content"][0]["text"]
        yield {"type": "stream_event", "event": {"delta": {"type": "thinking_delta", "thinking": "reason"}}}
        for text in ("first", " second"):
            yield {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": text}}}
        finished.append(True)
        yield {"type": "result", "subtype": "success", "result": "first second",
               "usage": {"input_tokens": 4, "cache_read_input_tokens": 3, "output_tokens": 2}}

    monkeypatch.setattr(claude, "_events", events)
    client = llm.create_llm_client("claude-agent", {})
    messages = [{"role": "system", "content": "system instructions"}, {"role": "user", "content": "hello"}]
    request = dict(model="sonnet", messages=messages, **reasoning_request_kwargs("claude-agent", level))
    stream = client.chat.completions.create(**request, stream=True)
    assert next(stream).choices[0].delta.reasoning_content == "reason"
    assert next(stream).choices[0].delta.content == "first"
    assert not finished
    rest = list(stream)
    assert "".join(item.choices[0].delta.content for item in rest) == " second"
    assert rest[-1].usage.prompt_tokens == 7 and rest[-1].usage.completion_tokens == 2
    assert client.chat.completions.create(**request).choices[0].message.content == "first second"


def test_incomplete_and_failed_streams_are_not_successes():
    with pytest.raises(RuntimeError, match="Invalid Claude Code"):
        list(claude._chunks([]))
    with pytest.raises(RuntimeError, match="limit"):
        list(claude._chunks([{"type": "result", "is_error": True, "result": "limit"}]))


def test_mcp_exposes_schemas_but_does_not_execute():
    tools = [{"name": "ping", "parameters": {"type": "object"}}]
    message = {"id": 5, "method": "tools/list"}
    request = {"request_id": "a", "request": {"subtype": "mcp_message", "server_name": "kvist", "message": message}}
    reply = json.loads(claude._mcp_reply(request, tools))["response"]["response"]["mcp_response"]
    assert reply["result"]["tools"] == [{"name": "ping", "description": "", "inputSchema": {"type": "object"}}]
    message["method"] = "tools/call"
    denied = json.loads(claude._mcp_reply(request, tools))["response"]["response"]["mcp_response"]
    assert denied["error"]["code"] == -32601


def test_native_calls_are_returned_to_kvist_and_results_stay_in_history():
    block = {"type": "tool_use", "id": "call1", "name": "mcp__kvist__ping", "input": {"ok": True}}
    events = [{"type": "assistant", "message": {"content": [block]}},
              {"type": "result", "subtype": "error_max_turns", "is_error": True}]
    answer = claude.collect(claude._chunks(events)).choices[0]
    assert answer.finish_reason == "tool_calls"
    call, = answer.message.tool_calls
    assert call.id == "call1" and call.function.name == "ping"
    assert json.loads(call.function.arguments) == {"ok": True}
    system, data = claude._prompt([
        {"role": "system", "content": "instructions"},
        {"role": "assistant", "tool_calls": [{"id": call.id, "function": vars(call.function)}]},
        {"role": "tool", "tool_call_id": call.id, "content": "pong"},
    ])
    assert system == "instructions"
    assert data.count(b"call1") == 2 and b"pong" in data and b"ping" in data
