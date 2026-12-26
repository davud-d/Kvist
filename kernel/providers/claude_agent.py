# -*- coding: utf-8 -*-
"""Claude Agent via the installed Claude Code's stream-json interface.

Claude Code owns authentication. Each completion gets Kvist's current history
and no local tools, project settings, hooks or persistent Claude transcript.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

from kernel.config import user_config
from kernel.llm.llm_clients import _anthropic_usage_counts
from kernel.llm.responses_wire import chunk, collect
from kernel.vision.vision import anthropic_content

_CONNECTED = "claude_agent_connected"
_SIGN_IN = "Continue with Claude first (claude auth login) / Сначала войдите через Claude (claude auth login)."
_INVALID = "Invalid Claude Code response / Некорректный ответ Claude Code."
_TIMEOUT = "Claude Code timed out / Время ожидания Claude Code истекло."


def _executable() -> str:
    if user_config.provider_is_held_in_memory():
        raise RuntimeError("Claude Agent requires local sign-in / Для Claude Agent нужен локальный вход.")
    executable = shutil.which("claude")
    if not executable:
        raise RuntimeError("Install Claude Code and add claude to PATH / Установи Claude Code и добавь claude в PATH.")
    return str(Path(executable).absolute())


def _environment() -> dict[str, str]:
    # An API key or gateway in the calling shell must not replace subscription billing.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_"))}
    env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
               ENABLE_TOOL_SEARCH="false", DISABLE_AUTO_COMPACT="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    return env


def _run(args: list[str], timeout: int, data: bytes = b"") -> subprocess.CompletedProcess:
    try:
        return subprocess.run([_executable(), *args], input=data, capture_output=True, timeout=timeout,
                              env=_environment(), cwd=Path.home())
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(_TIMEOUT) from exc


def _json(line: bytes) -> dict:
    try:
        value = json.loads(line)
    except ValueError as exc:
        raise RuntimeError(_INVALID) from exc
    if not isinstance(value, dict):
        raise RuntimeError(_INVALID)
    return value


def signed_in() -> bool:
    result = _run(["auth", "status", "--json"], 10)
    status = _json(result.stdout)
    return (result.returncode == 0 and status.get("loggedIn") is True
            and status.get("authMethod") == "claude.ai" and status.get("apiProvider", "firstParty") == "firstParty")


def has_credentials(config_path: Path | None = None) -> bool:
    # Config snapshots must stay offline and agree with kvist-session.
    return not user_config.provider_is_held_in_memory() and user_config.load_user_config(config_path).get(_CONNECTED) == "yes"


def disconnect(config_path: Path | None = None) -> None:
    # Never sign the user out of the shared Claude Code installation.
    def clear(payload: dict) -> dict:
        payload.pop(_CONNECTED, None)
        if payload.get(user_config.LLM_PROVIDER_KEY) == "claude-agent":
            payload.pop(user_config.LLM_PROVIDER_KEY)
        return payload

    user_config._update_user_config(clear, config_path)


def login(config_path: Path | None = None, *, reauthenticate: bool = False) -> None:
    connected = has_credentials(config_path)
    if reauthenticate or not signed_in():
        if _run(["auth", "login", "--claudeai"], 165).returncode or not signed_in():
            if connected and not reauthenticate:
                disconnect(config_path)
            raise RuntimeError(_SIGN_IN)
    if not connected:
        user_config.set_provider_secret(_CONNECTED, "yes", config_path)


def _command() -> list[str]:
    return ["-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
            "--tools", "", "--setting-sources", "", "--settings", '{"disableAllHooks":true}',
            "--strict-mcp-config", "--disable-slash-commands", "--permission-mode", "dontAsk",
            "--no-session-persistence"]


def fetch_models() -> list[str]:
    if not has_credentials():
        raise RuntimeError(_SIGN_IN)
    request = {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}}
    result = _run(_command(), 15, (json.dumps(request) + "\n").encode())
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        response = _json(line).get("response") or {}
        if response.get("request_id") == "init" and response.get("subtype") == "success":
            models = response["response"].get("models", [])
            return sorted({m["value"] for m in models if m.get("value") and m["value"] != "default"})
    raise RuntimeError(_INVALID)


def _prompt(messages: list[dict]) -> tuple[str, bytes]:
    system, blocks = [], []
    history = any(m["role"] in ("assistant", "tool") for m in messages)
    for message in messages:
        role = message["role"]
        content = anthropic_content(message.get("content") or "")
        if role in ("system", "developer") and isinstance(content, str):
            system.append(content)
            continue
        # The CLI accepts one user turn. Preserve previous turns without
        # promoting anything from the conversation to system instructions.
        if history:
            blocks.append({"type": "text", "text": f"<{role}>"})
        if role == "tool":
            blocks.append({"type": "text", "text": f"Result for {message.get('tool_call_id', '')}"})
        if isinstance(content, list):
            blocks.extend(content)
        elif content:
            blocks.append({"type": "text", "text": content})
        for call in message.get("tool_calls") or []:
            blocks.append({"type": "text", "text": json.dumps(call, ensure_ascii=False)})
        if history:
            blocks.append({"type": "text", "text": f"</{role}>"})
    turn = {"type": "user", "message": {"role": "user", "content": blocks}}
    return "\n\n".join(system), (json.dumps(turn, ensure_ascii=False) + "\n").encode()


def _mcp_reply(item: dict, tools: list[dict]) -> bytes:
    """Expose schemas only. The usual Kvist executor handles calls after the turn."""
    request = item["request"]
    message = request.get("message", {})
    method = message.get("method")
    reply = {"jsonrpc": "2.0", "id": message.get("id")}
    if method == "initialize":
        reply["result"] = {"protocolVersion": message["params"]["protocolVersion"],
                           "capabilities": {"tools": {}}, "serverInfo": {"name": "kvist", "version": "1"}}
    elif method == "tools/list":
        reply["result"] = {"tools": [{"name": f["name"], "description": f.get("description", ""),
                                     "inputSchema": f.get("parameters") or {"type": "object"}} for f in tools]}
    elif method == "ping":
        reply["result"] = {}
    else:
        reply["error"] = {"code": -32601, "message": "Method not available"}
    response = {"subtype": "success", "request_id": item["request_id"],
                "response": {"mcp_response": reply} if "id" in message else {}}
    return (json.dumps({"type": "control_response", "response": response}) + "\n").encode()


def _exchange(process, data: bytes, tools: list[dict]):
    if tools:
        init = {"type": "control_request", "request_id": "init",
                "request": {"subtype": "initialize", "sdkMcpServers": ["kvist"]}}
        process.stdin.write((json.dumps(init) + "\n").encode())
    process.stdin.write(data)
    process.stdin.flush()
    if not tools:
        process.stdin.close()
    for line in process.stdout:
        if not line.strip():
            continue
        item = _json(line)
        if tools and item.get("type") == "control_request":
            request = item["request"]
            if request.get("subtype") != "mcp_message" or request.get("server_name") != "kvist":
                raise RuntimeError(_INVALID)
            process.stdin.write(_mcp_reply(item, tools))
            process.stdin.flush()
            continue
        yield item


def _events(args: list[str], data: bytes, timeout: float, tools: list[dict]):
    with subprocess.Popen([_executable(), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd=Path.home(), env=_environment()) as process:
        timer = threading.Timer(timeout, process.kill)
        timer.daemon = True
        timer.start()
        try:
            yield from _exchange(process, data, tools)
            if not timer.is_alive():
                raise RuntimeError(_TIMEOUT)
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def _call(block: dict, index: int) -> SimpleNamespace:
    name = block["name"].removeprefix("mcp__kvist__")
    function = SimpleNamespace(name=name, arguments=json.dumps(block["input"], ensure_ascii=False))
    return SimpleNamespace(index=index, id=block["id"], type="function", function=function)


def _chunks(events):
    streamed = False
    calls = 0
    for item in events:
        if item.get("type") == "stream_event":
            delta = item["event"].get("delta", {})
            if delta.get("type") == "text_delta":
                streamed = True
                yield chunk(delta["text"])
            elif delta.get("type") == "thinking_delta":
                yield chunk(reasoning=delta["thinking"])
        if item.get("type") == "assistant":
            for block in item["message"]["content"]:
                if block["type"] != "tool_use":
                    continue
                yield chunk(calls=[_call(block, calls)])
                calls += 1
        if item.get("type") != "result":
            continue
        # Claude Code stops at the turn boundary so Kvist can validate and execute the requests.
        stopped = calls and item.get("subtype") == "error_max_turns"
        if not stopped and (item.get("is_error") or item.get("subtype") != "success"):
            raise RuntimeError(item.get("result") or "Claude Code failed / Ошибка Claude Code.")
        usage = item.get("usage") or {}
        counts = _anthropic_usage_counts(usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
                                         usage.get("cache_creation_input_tokens"), usage.get("output_tokens"))
        last = chunk("" if streamed or calls else item.get("result", ""), usage=counts)
        finish = "tool_calls" if calls else "stop"
        last.choices[0].finish_reason = "length" if item.get("stop_reason") == "max_tokens" else finish
        yield last
        return
    raise RuntimeError(_INVALID)


class ClaudeAgentClient:
    def __init__(self):
        if not has_credentials():
            raise RuntimeError(_SIGN_IN)
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        stream = self._stream(**kwargs)
        return stream if kwargs.get("stream") else collect(stream)

    def _stream(self, **kwargs):
        if not has_credentials():
            raise RuntimeError(_SIGN_IN)
        system, data = _prompt(kwargs["messages"])
        args = [*_command(), "--include-partial-messages", "--model", kwargs["model"], "--max-turns", "1"]
        tools = [tool["function"] for tool in kwargs.get("tools") or []]
        if tools:
            args.extend(["--mcp-config", '{"mcpServers":{"kvist":{"type":"sdk","name":"kvist"}}}'])
        if effort := kwargs.get("reasoning_effort"):
            args.extend(["--effort", effort])
        with tempfile.TemporaryDirectory(prefix="kvist-claude-") as folder:
            if system:
                path = Path(folder) / "system.txt"
                path.write_text(system, encoding="utf-8")
                args.extend(["--system-prompt-file", str(path)])
            yield from _chunks(_events(args, data, kwargs.get("timeout") or 300, tools))
