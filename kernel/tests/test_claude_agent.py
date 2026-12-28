# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import json
import threading
import subprocess
import time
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
                    "response": {"models": [{"value": "default"}, {"value": "opus", "resolvedModel": "claude-opus-5-6"},
                                            {"value": "fable", "resolvedModel": "claude-fable-5-2"},
                                            {"value": "new-family", "resolvedModel": "claude-new-family-1"}]}}
        return subprocess.CompletedProcess(args, 0, json.dumps({"response": response}).encode())

    monkeypatch.setattr(claude, "_run", run)
    ids, error = llm.fetch_available_models("claude-agent", {})
    assert error is None and "default" not in ids
    assert {"opus", "fable", "claude-new-family-1", "new-family"} <= set(ids)
    chosen = {"fast": "claude-fable-5", "smart": "claude-opus-5-5"}
    assert llm.resolve_accessible_models("claude-agent", chosen, ids) == (chosen, [])
    for options in (llm.get_model_options("claude-agent", ids), _summary()["options"]):
        labels = {entry["value"]: entry["label"] for entry in options}
        assert len(labels) == len(options)
        for family, versions in [("Opus", ["5.6", "5.5"]), ("Fable", ["5.2", "5.1", "5"]),
                                 ("Sonnet", ["5.6", "5.5"]), ("Haiku", ["5.5"])]:
            for version in versions:
                key = f"claude-{family.lower()}-{version.replace('.', '-')}"
                assert key in ids and labels[key] == f"Claude {family} {version}"


class _Process:
    def __init__(self, args):
        self.args = args
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO()
        self.stopped = threading.Event()

    def poll(self):
        return 0 if self.stopped.is_set() else None

    def kill(self):
        self.stopped.set()

    def wait(self):
        assert self.stopped.wait(1)

    def feed(self, *items):
        self.stdout = io.BytesIO(b"".join((json.dumps(item) + "\n").encode() for item in items))

    def sent(self):
        return [json.loads(line) for line in self.stdin.getvalue().splitlines()]


class _Lines:
    """A stdout whose lines arrive over time."""

    def __init__(self, lines):
        self._lines = lines

    def __iter__(self):
        return self._lines

    def close(self):
        pass


@pytest.fixture
def processes(monkeypatch):
    started = []

    def start(args, **kwargs):
        process = _Process(args)
        started.append(process)
        return process

    monkeypatch.setattr(claude, "has_credentials", lambda: True)
    monkeypatch.setattr(subprocess, "Popen", start)
    return started


@pytest.mark.parametrize(("level", "expected"), [
    ("false", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"),
    ("xhigh", "xhigh"), ("max", "max"), ("persistent", "max"),
])
def test_stream_yields_before_final_result_and_passes_effort(monkeypatch, processes, level, expected):
    finished = []
    monkeypatch.setattr(claude, "has_credentials", lambda: True)

    def events(session, data, results):
        args = session.process.args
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

    monkeypatch.setattr(claude._Session, "events", events)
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
    client.close()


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


def _start(client, messages, **options):
    request = {"model": "sonnet", "messages": messages, "stream": True}
    return client.create(**{**request, **options})


def _reply(stream, process, text="reply"):
    process.feed({"type": "result", "subtype": "success", "result": text, "usage": {"input_tokens": 3}})
    assert claude.collect(stream).choices[0].message.content == text


def _conversation():
    return [{"role": "system", "content": "instructions"}, {"role": "user", "content": "hello"}]


def _more():
    return [*_conversation(), {"role": "assistant", "content": "reply"}, {"role": "user", "content": "next"}]


def test_one_process_for_growing_history_and_side_call_isolated(processes):
    client = claude.ClaudeAgentClient()
    _reply(_start(client, _conversation()), processes[0])
    side = _start(client, [{"role": "user", "content": "title"}])
    _reply(_start(client, _more()), processes[0])
    _reply(side, processes[1], "title")
    assert len(processes) == 2
    first, second = processes[0].sent()
    assert first["message"]["content"][0]["text"] == "hello"
    assert second["message"]["content"] == [{"type": "text", "text": "next"}]
    assert processes[0].poll() is None
    client.close()
    assert all(p.poll() is not None for p in processes)


@pytest.mark.parametrize("change", ["system", "history", "assistant", "model", "effort", "tools", "exit"])
def test_changed_context_or_dead_process_replays_in_fresh_process(processes, change):
    client = claude.ClaudeAgentClient()
    _reply(_start(client, _conversation()), processes[0])
    messages = _more()
    options = {}
    if change in ("system", "history", "assistant"):
        messages[["system", "history", "assistant"].index(change)]["content"] = "changed"
    if change == "model":
        options["model"] = "opus"
    if change == "effort":
        options["reasoning_effort"] = "high"
    if change == "tools":
        options["tools"] = [{"function": {"name": "ping"}}]
    if change == "exit":
        processes[0].kill()
    _reply(_start(client, messages, **options), processes[1])
    assert len(processes) == 2
    assert "<assistant>" in str(processes[1].sent()[-1])
    client.close()


def _mcp_call(call_id):
    message = {"method": "tools/call", "id": call_id, "params": {"_meta": {"claudecode/toolUseId": call_id}}}
    request = {"subtype": "mcp_message", "server_name": "kvist", "message": message}
    return {"type": "control_request", "request_id": call_id, "request": request}


def test_tool_results_match_by_id_before_next_turn(processes):
    client = claude.ClaudeAgentClient()
    tools = [{"function": {"name": "ping"}}]
    messages = _conversation()
    stream = _start(client, messages, tools=tools)
    process, = processes
    blocks = [{"type": "tool_use", "id": name, "name": "mcp__kvist__ping", "input": {}} for name in ("a", "b")]
    process.feed(
        {"type": "stream_event", "event": {"type": "message_start", "message": {"usage": {"input_tokens": 9}}}},
        {"type": "assistant", "message": {"content": blocks}},
        _mcp_call("b"),
        {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 2}}},
        {"type": "stream_event", "event": {"type": "message_stop"}},
    )
    response = claude.collect(stream)
    assert response.usage.prompt_tokens == 9 and response.usage.completion_tokens == 2
    assert len(process.sent()) == 2  # Initialization and prompt only.
    calls = response.choices[0].message.tool_calls
    messages.append({"role": "assistant", "content": "", "reasoning_content": "summary", "tool_calls": [
        {"type": "function", "id": c.id, "function": vars(c.function)} for c in calls]})
    messages.extend({"role": "tool", "tool_call_id": c.id, "content": f"output {c.id}"} for c in calls)
    messages.append({"role": "user", "content": "extra instruction"})
    process.feed(_mcp_call("a"), {"type": "result", "subtype": "error_max_turns"},
                 {"type": "result", "subtype": "success", "result": "complete", "usage": {"input_tokens": 11}})
    response = client.create(messages=messages, model="sonnet", tools=tools)
    assert response.usage.prompt_tokens == 11
    assert len(processes) == 1
    b, a, followup = process.sent()[2:]
    assert "output b" in str(b) and "output a" in str(a)
    assert followup["message"]["content"] == [{"type": "text", "text": "extra instruction"}]
    client.close()


def test_cancel_and_failed_response_are_never_reused(processes):
    client = claude.ClaudeAgentClient()
    stream = _start(client, _conversation())
    processes[0].feed({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "reply"}}})
    assert next(stream).choices[0].delta.content == "reply"
    stream.close()
    assert processes[0].stopped.is_set()
    stream = _start(client, _more())
    processes[1].feed({"type": "result", "is_error": True, "result": "model error"})
    with pytest.raises(RuntimeError, match="model error"):
        list(stream)
    assert processes[1].stopped.is_set()
    client.close()


def test_timeout_kills_blocked_cli(processes, monkeypatch):
    client = claude.ClaudeAgentClient()
    stream = _start(client, _conversation(), timeout=0.05)

    def read(session):
        assert session.process.stopped.wait(2)
        raise RuntimeError("EOF")

    monkeypatch.setattr(claude._Session, "_read", read)
    with pytest.raises(RuntimeError, match="timed out"):
        list(stream)
    assert processes[0].stopped.is_set()
    client.close()


def test_answer_that_keeps_coming_outlives_the_timeout(processes):
    client = claude.ClaudeAgentClient()
    stream = _start(client, _conversation(), timeout=0.5)
    delta = {"type": "stream_event", "event": {"delta": {"type": "input_json_delta", "partial_json": "x"}}}
    result = {"type": "result", "subtype": "success", "result": "whole answer"}

    def lines():
        for item in [*[delta] * 12, result]:
            time.sleep(0.1)
            yield json.dumps(item).encode()

    processes[0].stdout = _Lines(lines())
    started = time.monotonic()
    assert [part.choices[0].delta.content for part in stream] == ["whole answer"]
    assert time.monotonic() - started > 1
    assert not processes[0].stopped.is_set()
    client.close()


def test_silence_after_a_started_answer_is_a_timeout(processes):
    client = claude.ClaudeAgentClient()
    stream = _start(client, _conversation(), timeout=0.2)
    delta = {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "begun"}}}

    def lines():
        yield json.dumps(delta).encode()
        assert processes[0].stopped.wait(2)

    processes[0].stdout = _Lines(lines())
    assert next(stream).choices[0].delta.content == "begun"
    with pytest.raises(RuntimeError, match="timed out"):
        list(stream)
    client.close()


def test_shared_client_and_agent_shutdown(processes, agent_factory):
    parent = agent_factory(provider="claude-agent")
    parent.client = claude.ClaudeAgentClient()
    helper = agent_factory(provider="claude-agent")
    helper.client = parent.client
    helper.is_helper = True

    def send(agent, messages):
        return agent_model._send_completion(agent, {"model": "sonnet", "stream": True, "messages": messages})

    _reply(send(parent, _conversation()), processes[0])
    _reply(send(helper, _more()), processes[1])
    assert "<assistant>" in str(processes[1].sent()[0])
    helper.shutdown()
    _reply(send(parent, _more()), processes[0])
    assert len(processes) == 2
    parent.shutdown()
    assert all(p.stopped.is_set() for p in processes)


def test_cli_released_on_provider_switch(processes, agent_factory):
    from kernel.agent import model_switch

    agent = agent_factory(provider="claude-agent")
    agent.client = claude.ClaudeAgentClient()
    _reply(_start(agent.client, _conversation()), processes[0])
    model_switch.request(agent, model_switch.ModelSwitch("openai", "fast", "smart", object(), True))
    model_switch.apply_pending(agent)
    assert processes[0].stopped.is_set()


def test_close_unblocks_reader_and_abandoned_process_is_not_reused(processes, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    reading = threading.Event()

    def read(session):
        reading.set()
        assert session.process.stopped.wait(2)
        raise RuntimeError("reader stopped")

    client = claude.ClaudeAgentClient()
    stream = _start(client, _conversation())
    monkeypatch.setattr(claude._Session, "_read", read)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(next, stream)
        assert reading.wait(2)
        stream.close()
        with pytest.raises(RuntimeError, match="reader stopped"):
            pending.result(timeout=2)
    assert processes[0].stopped.is_set()
    client.close()


def test_limit_idle_processes_and_clean_prompt_files(processes):
    client = claude.ClaudeAgentClient()
    for model in ("sonnet", "haiku", "opus"):
        _reply(_start(client, _conversation(), model=model), processes[-1])
    paths = [Path(p.args[p.args.index("--system-prompt-file") + 1]) for p in processes]
    assert processes[0].stopped.is_set() and not paths[0].exists()
    assert all(p.exists() for p in paths[1:])
    client.close()
    assert all(not p.exists() for p in paths)
