# -*- coding: utf-8 -*-
"""Claude Agent via the installed Claude Code's stream-json interface.

Claude Code owns authentication. A matching history continues on the same
process. Kvist remains the only executor and the only durable history.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import weakref
from pathlib import Path
from types import SimpleNamespace

from kernel.config import user_config
from kernel.llm.llm_clients import ModelRefused, _anthropic_usage_counts, get_model_options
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
            # Claude Code lists shortcuts, not every version accepted by --model.
            ids = {option["value"] for option in get_model_options("claude-agent")}
            for model in models:
                ids.update(model.get(field) for field in ("value", "resolvedModel") if model.get(field))
            ids.discard("default")
            return sorted(ids)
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


def _mcp_reply(item: dict, tools: list[dict], results: dict[str, str] | None = None) -> bytes:
    """Serve schemas and relay only the results already produced by the Kvist executor."""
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
    elif method == "tools/call" and results is not None:
        call_id = message["params"].get("_meta", {}).get("claudecode/toolUseId")
        if call_id not in results:
            raise RuntimeError(_INVALID)
        reply["result"] = {"content": [{"type": "text", "text": results.pop(call_id)}]}
    elif method == "ping":
        reply["result"] = {}
    else:
        reply["error"] = {"code": -32601, "message": "Method not available"}
    response = {"subtype": "success", "request_id": item["request_id"],
                "response": {"mcp_response": reply} if "id" in message else {}}
    return (json.dumps({"type": "control_response", "response": response}) + "\n").encode()


def _digest(value) -> bytes:
    # Keep a fingerprint instead of a second copy of the transcript (including images).
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).digest()


def _history(messages: list[dict]) -> bytes:
    return _digest([{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages])


def _stop(process, folder) -> None:
    if process.poll() is None:
        process.kill()
    process.wait()
    try:
        process.stdin.close()
    except BrokenPipeError:
        logging.getLogger(__name__).debug("Claude Code exited with a pending write")
    finally:
        process.stdout.close()
        folder.cleanup()


class _Session:
    """One isolated Claude Code conversation. Only one request owns its pipes at a time."""

    def __init__(self, model, effort, system, tools):
        args = [_executable(), *_command(), "--include-partial-messages", "--model", model, "--max-turns", "1"]
        if tools:
            args.extend(["--mcp-config", '{"mcpServers":{"kvist":{"type":"sdk","name":"kvist"}}}',
                         "--allowedTools", "mcp__kvist__*"])
        if effort:
            args.extend(["--effort", effort])
        folder = tempfile.TemporaryDirectory(prefix="kvist-claude-")
        if system:
            path = Path(folder.name) / "system.txt"
            path.write_text(system, encoding="utf-8")
            args.extend(["--system-prompt-file", str(path)])
        try:
            self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, cwd=Path.home(), env=_environment())
        except OSError:
            folder.cleanup()
            raise
        self.close = weakref.finalize(self, _stop, self.process, folder)
        self.tools = tools
        self.pending = []
        self.calls = set()
        self.heard_at = time.monotonic()
        if tools:
            init = {"type": "control_request", "request_id": "init",
                    "request": {"subtype": "initialize", "sdkMcpServers": ["kvist"]}}
            self._write((json.dumps(init) + "\n").encode())

    def _write(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def _read(self):
        for line in self.process.stdout:
            self.heard_at = time.monotonic()
            if not line.strip():
                continue
            item = _json(line)
            if item.get("type") != "control_request":
                return item
            request = item["request"]
            if request.get("subtype") != "mcp_message" or request.get("server_name") != "kvist":
                raise RuntimeError(_INVALID)
            if request["message"].get("method") == "tools/call":
                return item
            self._write(_mcp_reply(item, self.tools))
        raise RuntimeError(_INVALID)

    def _finish_tools(self, results):
        # Some tools arrive serially, after the previous MCP reply. The one-turn
        # limit prevents another generation before Kvist sends the next prompt.
        while True:
            item = self.pending.pop(0) if self.pending else self._read()
            if item["type"] == "control_request":
                self._write(_mcp_reply(item, self.tools, results))
            elif item["type"] == "result":
                if results or item.get("subtype") != "error_max_turns":
                    raise RuntimeError(_INVALID)
                self.calls.clear()
                return

    def events(self, data, results):
        if self.calls:
            self._finish_tools(results)
        self._write(data)
        usage = {}
        while True:
            item = self._read()
            if item["type"] == "control_request":
                self.pending.append(item)
                continue
            if item["type"] == "assistant":
                self.calls.update(b["id"] for b in item["message"]["content"] if b["type"] == "tool_use")
            event = item.get("event") if item["type"] == "stream_event" else {}
            if event.get("type") == "message_start":
                usage.update(event["message"].get("usage") or {})
            if event.get("type") == "message_delta":
                usage.update(event.get("usage") or {})
            if event.get("type") == "message_stop" and self.calls:
                # The real result waits for Kvist to run the tools. End this
                # completion here and deliver their outputs on the next call.
                yield {"type": "result", "subtype": "success", "usage": usage}
                return
            if item["type"] == "result" and self.calls:
                # An older CLI may finish without a message_stop boundary.
                # The output is usable, but there is no MCP turn left to resume.
                self.close()
            yield item
            if item["type"] == "result":
                return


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
            if delta.get("stop_reason") == "refusal":
                raise ModelRefused(SimpleNamespace(**(delta.get("stop_details") or {})))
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
        if item.get("stop_reason") == "refusal":
            raise ModelRefused(None)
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


class _SilenceWatch:
    """Kill the session's process once it has said nothing for ``timeout`` seconds.

    An answer may take any time while it keeps coming: other providers' read timeout counts the same way.
    """

    def __init__(self, session, timeout):
        self._session = session
        self._timeout = timeout
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True, name="kvist-claude-silence")
        self.expired = False

    def start(self):
        # A kept process was silent between two requests, which is not the provider's doing.
        self._session.heard_at = time.monotonic()
        self._thread.start()

    def _watch(self):
        while True:
            left = self._session.heard_at + self._timeout - time.monotonic()
            if left <= 0:
                self.expired = True
                self._session.process.kill()
                return
            if self._done.wait(left):
                return

    def cancel(self):
        self._done.set()

    def settle(self):
        """Stop watching; afterwards ``expired`` no longer changes."""
        self.cancel()
        self._thread.join()


class _Stream:
    """Allow cancellation from the UI thread while the reader is blocked in readline."""

    def __init__(self, client, session, data, results, messages, settings, timeout):
        self._session = session
        self._watch = None
        self._lock = threading.Lock()
        self._iterator = self._run(client, session, data, results, messages, settings, timeout)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iterator)

    def close(self):
        with self._lock:
            if self._session is not None:
                if self._watch is not None:
                    self._watch.cancel()
                self._session.close()
                self._session = None

    def _run(self, client, session, data, results, messages, settings, timeout):
        text, calls = [], []
        watch = _SilenceWatch(session, timeout)
        with self._lock:
            if self._session is None:
                return
            self._watch = watch
            watch.start()
        try:
            for part in _chunks(session.events(data, results)):
                delta = part.choices[0].delta
                text.append(delta.content)
                calls.extend(delta.tool_calls)
                if part.choices[0].finish_reason:
                    break
                yield part
            watch.settle()
            if watch.expired:
                raise RuntimeError(_TIMEOUT)
            assistant = {"role": "assistant", "content": "".join(text)}
            if calls:
                assistant["tool_calls"] = [{"id": c.id, "type": "function", "function": vars(c.function)} for c in calls]
            key = (settings, _history([*messages, assistant]))
            with self._lock:
                if self._session is None:
                    return
                client._release(key, session)
                self._session = None
            yield part
        except (OSError, RuntimeError) as exc:
            if watch.expired:
                raise RuntimeError(_TIMEOUT) from exc
            raise
        finally:
            watch.cancel()
            self.close()


class ClaudeAgentClient:
    def __init__(self):
        if not has_credentials():
            raise RuntimeError(_SIGN_IN)
        self._lock = threading.Lock()
        self._idle = {}
        self._sessions = weakref.WeakSet()
        self._closed = False

    @property
    def chat(self):
        return SimpleNamespace(completions=self)

    def close(self):
        with self._lock:
            self._closed = True
            self._idle.clear()
            sessions = list(self._sessions)
        for session in sessions:
            session.close()

    def close_idle_sessions(self):
        # A helper may still be using this client after the parent switches models.
        with self._lock:
            idle, self._idle = self._idle, {}
        for session in idle.values():
            session.close()

    def _release(self, key, session):
        # A title or another side question must not evict the main conversation.
        with self._lock:
            if self._closed or session.process.poll() is not None:
                session.close()
                return
            old = self._idle.pop(key, None)
            if old is None and len(self._idle) >= 2:
                # Prefer retiring an auxiliary call over a tool loop waiting for results.
                oldest = next(iter(self._idle))
                retire = next((k for k, s in self._idle.items() if not s.calls), oldest)
                old = self._idle.pop(retire)
            self._idle[key] = session
        if old is not None:
            old.close()

    def _resume(self, settings, messages):
        last = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "assistant"), -1)
        if last < 0 or last + 1 == len(messages):
            return None
        added = messages[last + 1:]
        if any(m["role"] not in ("user", "tool") for m in added):
            return None
        key = (settings, _history(messages[:last + 1]))
        with self._lock:
            session = self._idle.pop(key, None)
        if session is None:
            return None
        results = {m["tool_call_id"]: m["content"] for m in added if m["role"] == "tool"}
        if session.process.poll() is not None or session.calls != results.keys():
            session.close()
            return None
        followup = [m for m in added if m["role"] == "user"]
        _, data = _prompt(followup or [{"role": "user", "content": "Continue."}])
        return session, data, results

    def create(self, **kwargs):
        if not has_credentials():
            self.close()
            raise RuntimeError(_SIGN_IN)
        messages = kwargs["messages"]
        model, effort = kwargs["model"], kwargs.get("reasoning_effort")
        tools = [tool["function"] for tool in kwargs.get("tools") or []]
        settings = _digest([kwargs.get("kvist_session_id"), model, effort, tools])
        resumed = self._resume(settings, messages)
        if resumed is None:
            system, data = _prompt(messages)
            with self._lock:
                if self._closed:
                    raise RuntimeError("Claude Agent is closed / Claude Agent остановлен.")
                session = _Session(model, effort, system, tools)
                self._sessions.add(session)
            results = {}
        else:
            session, data, results = resumed
        stream = _Stream(self, session, data, results, messages, settings, kwargs.get("timeout") or 300)
        return stream if kwargs.get("stream") else collect(stream)
