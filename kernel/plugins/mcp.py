# -*- coding: utf-8 -*-
"""Model Context Protocol servers behind the same tool registry as skills.

Only servers the person configured themselves are used, from
``<config_dir>/plugins/mcp.json`` (managed with ``kvist --mcp-op``)::

    {"servers": {"github": {"command": ["github-mcp", "stdio"], "env": {"TOKEN": "…"},
                            "sandbox": "none", "network": true, "workspace": "none",
                            "readonly_tools": ["search_issues"], "description": "…"}}}

The rules the registry applies to skills apply here:

* tools appear as ``mcp__<server>__<tool>`` only after the server is attached
  to the task; their list (names and schemas) is pinned by the person's
  approval and a changed list needs a new approval;
* a tool counts as read-only only if the person listed it in
  ``readonly_tools`` — what the server says about itself is not trusted;
* ``confirm_tools`` need separate human confirmation on every call, including
  when automatic approval is enabled; these tools cannot be read-only;
* results are untrusted data; secrets in ``env`` stay in the core's process
  table and are never shown to the model or to skills;
* images in a result become attachments of the session and reach the model as
  the Vision model's description, the way every other picture does: the main
  model never receives pixels;
* a sandboxed server's HOME is a folder of its own beside Kvist's settings, kept between tasks (a sign-in token
  goes there); of the project it sees what a shell command sees, without secret files and KVIST-IGNORE.md entries;
* the server process belongs to the task and stops with it;
* cancelling a call sends ``notifications/cancelled``, but what a server
  already did cannot be undone and is reported as unknown.

A remote server has ``"url"`` and ``"headers"`` instead of ``"command"``: ``kvist-session --mcp-bridge`` then
stands between, HTTP on one side and stdio on the other. ``"inherit_env"`` names variables of Kvist's own
environment the server gets; only these are also filled in where a text of the definition says ``${NAME}``
or ``${NAME:-default}``, so a secret can stay in the environment.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kernel.session.durable_json import JsonStorageError, read_json_object, update_json_object
from kernel.session.native import bundled_session_binary, find_session_binary
from kernel.plugins.paths import make_private_data_dir, plugins_root, private_data_dir
from kernel.sandbox.redaction import redact_text
from kernel.plugins.resources import ManagedProcess, Owner, Resource, ResourceManager
from kernel.sandbox.sandbox import (
    RUNTIME_MOUNT_ROOTS,
    append_secret_masks,
    git_protection_mounts,
    kvist_config_inside,
    resolve_bubblewrap_path,
)
from kernel.sandbox.secret_paths import UnsafeSecretPathError, enumerate_secret_targets
from kernel.agent.task_control import TaskControl

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}[a-z0-9]$")
CALL_TIMEOUT = 60.0
START_TIMEOUT = 30.0
MAX_RESULT_CHARS = 200_000
MAX_TOOLS = 100
# Images per result the Vision model is asked about; a screenshot tool returns one.
MAX_IMAGES = 4
MAX_IMAGE_DATA_CHARS = 28 * 1024 * 1024  # base64 of the 20 MiB a derived attachment may hold
_WIRE_RE = re.compile(r"[^a-z0-9_]")
_REFERENCE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
# What the bridge needs to get out of a network that has a proxy.
_PROXY_VARIABLES = tuple(name for upper in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY") for name in (upper, upper.lower()))


class McpError(Exception):
    """An MCP operation the core refuses or that failed; the message goes to the model."""


@dataclass(frozen=True, slots=True)
class ServerConfig:
    name: str
    command: list[str]
    env: dict[str, str]
    sandbox: str  # "bwrap" | "none"
    network: bool
    workspace: str  # "none" | "read" | "write"
    readonly_tools: frozenset[str]
    description: str
    confirm_tools: frozenset[str] = frozenset()
    review_changes: bool = False  # Built-in sessions only. Never inferred from a server or mcp.json.
    url: str = ""  # A remote server; ``command`` is then empty.
    headers: dict[str, str] = field(default_factory=dict)
    inherit_env: tuple[str, ...] = ()


def config_path() -> Path:
    return plugins_root() / "mcp.json"


def load_servers(path: Path | None = None) -> dict[str, ServerConfig]:
    return {name: parse_server(name, raw) for name, raw in load_definitions(path).items()}


def load_definitions(path: Path | None = None) -> dict[str, Any]:
    """The servers as they are written in the file."""
    target = path or config_path()
    if not target.is_file():
        return {}
    try:
        document = read_json_object(target, boundary=target.parent, empty_as_missing=True)
    except JsonStorageError as error:
        raise McpError(f"mcp.json is damaged: {error}") from None
    return document.get("servers") or {}


def parse_server(name: str, raw: Any) -> ServerConfig:
    if not SERVER_NAME_RE.match(name or "") or "__" in name:
        raise McpError(f"server name {name!r} must be lowercase letters, digits and single underscores")
    if not isinstance(raw, dict):
        raise McpError(f"server {name} must be an object")
    url = raw.get("url", "")
    if not isinstance(url, str) or (url and "command" in raw):
        raise McpError(f"server {name}: it has either a command or a url")
    command = raw.get("command", [] if url else None)
    if not url and (not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command) or not command[0]):
        raise McpError(f"server {name}: command must be a non-empty list of strings")
    headers = raw.get("headers", {})
    if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
        raise McpError(f"server {name}: headers must be an object of strings")
    inherit = raw.get("inherit_env", [])
    if not isinstance(inherit, list) or not all(isinstance(item, str) and item for item in inherit):
        raise McpError(f"server {name}: inherit_env must be a list of variable names")
    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise McpError(f"server {name}: env must be an object of strings")
    # The bridge to a remote server is Kvist's own program; there is no code of the server's to confine.
    sandbox = "none" if url else raw.get("sandbox", "bwrap")
    workspace = raw.get("workspace", "none")
    if sandbox not in ("bwrap", "none") or workspace not in ("none", "read", "write"):
        raise McpError(f"server {name}: sandbox is bwrap|none and workspace is none|read|write")
    readonly = raw.get("readonly_tools", [])
    if not isinstance(readonly, list) or not all(isinstance(item, str) for item in readonly):
        raise McpError(f"server {name}: readonly_tools must be a list of tool names")
    confirm = raw.get("confirm_tools", [])
    if not isinstance(confirm, list) or not all(isinstance(item, str) and item for item in confirm):
        raise McpError(f"server {name}: confirm_tools must be a list of tool names")
    if set(confirm) & set(readonly):
        raise McpError(f"server {name}: confirmation tools cannot be read-only")
    return ServerConfig(name, list(command), dict(env), sandbox, bool(raw.get("network", False)), workspace,
                        frozenset(readonly), str(raw.get("description", ""))[:300], frozenset(confirm),
                        url=url, headers=dict(headers), inherit_env=tuple(inherit))


def save_server(name: str, raw: dict[str, Any], path: Path | None = None) -> ServerConfig:
    server = parse_server(name, raw)
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def update(document: dict[str, Any]) -> dict[str, Any]:
        document.setdefault("servers", {})[name] = raw
        return document

    update_json_object(target, update, boundary=target.parent, empty_as_missing=True)
    return server


def remove_server(name: str, path: Path | None = None) -> bool:
    target = path or config_path()
    removed = {"value": False}

    def update(document: dict[str, Any]) -> dict[str, Any]:
        removed["value"] = document.get("servers", {}).pop(name, None) is not None
        return document

    if target.is_file():
        update_json_object(target, update, boundary=target.parent, empty_as_missing=True)
    if removed["value"]:
        # Its sign-ins go with it: a later server of the same name must not inherit them.
        shutil.rmtree(private_data_dir("mcp", name), ignore_errors=True)
    return removed["value"]


def _with_usual_places(path: str) -> str:
    """``path`` with the folders npx and uvx are installed to: a program started from the macOS Dock has not got them."""
    if os.name == "nt":
        return path
    places = ["/usr/local/bin", str(Path.home() / ".local" / "bin")]
    if sys.platform == "darwin":
        places.insert(0, "/opt/homebrew/bin")
    known = path.split(os.pathsep)
    return os.pathsep.join([*known, *(place for place in places if place not in known and Path(place).is_dir())])


def wire_tool_name(server: str, tool: str) -> str:
    """``mcp__<server>__<tool>`` with the tool name folded to provider-safe characters."""
    folded = _WIRE_RE.sub("_", tool.lower()).strip("_")[:40] or "tool"
    return f"mcp__{server}__{folded}"


def tools_digest(tools: list[dict[str, Any]]) -> str:
    material = json.dumps([{"name": tool.get("name"), "inputSchema": tool.get("inputSchema")} for tool in tools],
                          sort_keys=True)
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


class McpClient:
    """One running server: newline-delimited JSON-RPC 2.0 over its stdin and stdout."""

    # How the person sees its calls: only a server built into Kvist has names of its own.
    views: dict[str, dict[str, Any]] = {}

    def __init__(self, server: ServerConfig, *, workspace: Path, resources: ResourceManager, owner: Owner) -> None:
        self.server = server
        self._workspace = workspace
        self._resources = resources
        self._owner = owner
        self.process: ManagedProcess | None = None
        self.resource: Resource | None = None
        self._next_id = 0
        self._pending: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self.tools_changed = False
        self.server_info: dict[str, Any] = {}

    def start(self) -> None:
        env = self._environment()
        argv = self._argv()
        if os.name == "nt" and self.server.sandbox == "none":
            # "npx" is npx.cmd there, and starting a process looks for .exe files only.
            argv[0] = shutil.which(argv[0], path=env["PATH"]) or argv[0]
        self.process = ManagedProcess(argv, label=f"MCP server {self.server.name}", env=env,
                                      cwd=str(self._workspace) if self.server.workspace != "none" else None,
                                      memory_mb=2048, pids_max=512, protocol=True)
        try:
            self.resource = self._resources.spawn(self.process, self._owner, details={"mcp": self.server.name})
        except FileNotFoundError:
            raise McpError(f"the program {argv[0]!r} was not found; install it, or write its full path") from None
        threading.Thread(target=self._read_loop, name=f"kvist-mcp-{self.server.name}", daemon=True).start()
        reply = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "kvist", "version": "1"},
        }, timeout=START_TIMEOUT)
        self.server_info = reply.get("serverInfo") or {}
        self.notify("notifications/initialized", {})

    def _environment(self) -> dict[str, str]:
        server = self.server
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               **{name: os.environ[name] for name in server.inherit_env if name in os.environ},
               **{name: self._filled(value) for name, value in server.env.items()}}
        if "PATH" in server.inherit_env:
            env["PATH"] = _with_usual_places(env["PATH"])
        if os.name == "nt":
            # Without it Windows opens no network connection for a program.
            env.setdefault("SYSTEMROOT", os.environ.get("SYSTEMROOT", r"C:\Windows"))
        if server.url:
            env.update({name: os.environ[name] for name in _PROXY_VARIABLES if name in os.environ})
            env["KVIST_MCP_URL"] = self._filled(server.url)
            env["KVIST_MCP_HEADERS"] = json.dumps({name: self._filled(value) for name, value in server.headers.items()})
        return env

    def _filled(self, text: str) -> str:
        """``text`` with the variables the definition may read (``inherit_env``) in place of ``${NAME}``."""
        def value(found: re.Match[str]) -> str:
            name, default = found[1], found[2]
            if name not in self.server.inherit_env:
                return found[0]
            # Claude Code gives its servers the project's folder under this name.
            known = os.environ.get(name, str(self._workspace) if name == "CLAUDE_PROJECT_DIR" else default)
            if known is None:
                raise McpError(f"server {self.server.name} needs the environment variable {name}, and it is not set")
            return known

        return _REFERENCE_RE.sub(value, text)

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor = None
        while True:
            reply = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=CALL_TIMEOUT)
            batch = reply.get("tools") or []
            if not isinstance(batch, list):
                raise McpError("tools/list returned no list")
            tools.extend(tool for tool in batch if isinstance(tool, dict) and isinstance(tool.get("name"), str))
            cursor = reply.get("nextCursor")
            if not cursor or len(tools) >= MAX_TOOLS:
                break
        self.tools_changed = False
        return tools[:MAX_TOOLS]

    def call_tool(self, name: str, arguments: dict[str, Any], control: TaskControl, timeout: float = CALL_TIMEOUT) -> dict[str, Any]:
        request_id, answer = self._send("tools/call", {"name": name, "arguments": arguments})
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self._result(answer.get(timeout=0.1))
            except queue.Empty:
                pass
            if control.interrupted() or time.monotonic() > deadline:
                self.notify("notifications/cancelled", {"requestId": request_id,
                                                        "reason": "stopped by the person" if control.interrupted() else "timeout"})
                with self._lock:
                    self._pending.pop(request_id, None)
                raise McpError("the call was cancelled; whether the server already acted on it is unknown"
                               if control.interrupted() else f"the call took longer than {timeout:.0f} s; "
                               "whether the server acted on it is unknown")
            if self.process is not None and not self.process.alive():
                raise McpError(f"the MCP server exited: {self.process.output_tail(800)}")

    def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        _request_id, answer = self._send(method, params)
        try:
            return self._result(answer.get(timeout=timeout))
        except queue.Empty:
            tail = self.process.output_tail(800) if self.process else ""
            raise McpError(f"{method}: no answer within {timeout:.0f} s {tail}".strip()) from None

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def stop(self) -> None:
        if self.resource is not None:
            self._resources.stop(self.resource.id, grace=2.0)
            self.resource = None

    def _send(self, method: str, params: dict[str, Any]) -> tuple[int, queue.Queue]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            answer: queue.Queue = queue.Queue(maxsize=1)
            self._pending[request_id] = answer
        self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return request_id, answer

    def _write(self, message: dict[str, Any]) -> None:
        if self.process is None or self.process.proc is None or self.process.proc.stdin is None:
            raise McpError("the MCP server is not running")
        try:
            self.process.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.process.proc.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise McpError(f"the MCP server is not accepting input: {error}") from None

    def _read_loop(self) -> None:
        assert self.process is not None and self.process.proc is not None
        stream = self.process.proc.stdout
        for line in iter(stream.readline, b""):
            if len(line) > 4 * 1024 * 1024:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("method") == "notifications/tools/list_changed":
                self.tools_changed = True
                continue
            request_id = message.get("id")
            if "method" in message and request_id is not None:
                # Requests from the server (sampling, roots) are not offered: refuse them.
                self._write({"jsonrpc": "2.0", "id": request_id,
                             "error": {"code": -32601, "message": "not supported by Kvist"}})
                continue
            with self._lock:
                answer = self._pending.pop(request_id, None)
            if answer is not None:
                answer.put(message)

    @staticmethod
    def _result(message: dict[str, Any]) -> dict[str, Any]:
        if "error" in message:
            error = message["error"] if isinstance(message["error"], dict) else {}
            raise McpError(f"server error {error.get('code')}: {redact_text(str(error.get('message', '')))[:500]}")
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    def _argv(self) -> list[str]:
        if self.server.url:
            program = bundled_session_binary() or find_session_binary()
            if program is None:
                raise McpError(f"server {self.server.name} is remote, which needs the native program kvist-session")
            return [program, "--mcp-bridge"]
        command = [self._filled(part) for part in self.server.command]
        if self.server.sandbox == "none":
            return command
        bwrap = resolve_bubblewrap_path()
        if bwrap is None:
            raise McpError(f"server {self.server.name} asks for a sandbox, and Bubblewrap is unavailable")
        argv = [bwrap, "--die-with-parent", "--new-session", "--unshare-all", "--cap-drop", "ALL",
                "--setenv", "HOME", "/tmp/home"]
        if self.server.network:
            argv.append("--share-net")
            for path in ("/etc/resolv.conf", "/etc/hosts", "/etc/ssl", "/etc/ca-certificates", "/etc/nsswitch.conf"):
                if Path(path).exists():
                    argv += ["--ro-bind", path, path]
        for root in RUNTIME_MOUNT_ROOTS:
            if Path(root).exists():
                argv += ["--ro-bind", root, root]
        if Path("/etc/ld.so.cache").exists():
            argv += ["--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache"]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                 "--bind", str(make_private_data_dir("mcp", self.server.name)), "/tmp/home"]
        if self.server.workspace != "none":
            try:
                targets = enumerate_secret_targets(self._workspace)
            except UnsafeSecretPathError as error:
                raise McpError(f"server {self.server.name} was not started: the project's secret files cannot all "
                               f"be found, so they cannot be hidden from it ({error})") from None
            mode = "--bind" if self.server.workspace == "write" else "--ro-bind"
            argv += [mode, str(self._workspace), str(self._workspace),
                     "--tmpfs", str(self._workspace / ".kvist")]
            if self.server.workspace == "write":
                argv += git_protection_mounts(self._workspace.resolve())
            config_dir = kvist_config_inside(self._workspace)
            if config_dir is not None:
                argv += ["--tmpfs", str(config_dir)]
            append_secret_masks(argv, self._workspace, targets)
            argv += ["--chdir", str(self._workspace)]
        return [*argv, "--", *command]


@dataclass(slots=True)
class AttachedServer:
    config: ServerConfig
    client: McpClient
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)  # wire name -> tool
    digest: str = ""


def decode_image(item: dict[str, Any]) -> bytes | None:
    """The bytes of an ``image`` content item, or None when its data is not valid base64."""
    data = item.get("data")
    if not isinstance(data, str) or len(data) > MAX_IMAGE_DATA_CHARS:
        return None
    try:
        return base64.b64decode(data, validate=True) or None
    except (binascii.Error, ValueError):
        return None


def render_result(result: dict[str, Any]) -> dict[str, Any]:
    """The text a model may read from a tools/call result; resources are named, not inlined.

    Images come back separately under ``images`` (bytes), each marked in the text as
    ``[image #n]``: the caller turns them into attachments the Vision model describes.
    """
    parts: list[str] = []
    images: list[bytes] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            parts.append(str(item.get("text", "")))
        elif item.get("type") == "image" and len(images) < MAX_IMAGES:
            data = decode_image(item)
            if data is None:
                parts.append(f"[image {item.get('mimeType', '')} unreadable]")
                continue
            images.append(data)
            parts.append(f"[image #{len(images)}]")
        elif item.get("type") in ("image", "audio"):
            parts.append(f"[{item.get('type')} {item.get('mimeType', '')} not shown]")
        elif item.get("type") in ("resource", "resource_link"):
            resource = item.get("resource") or item
            parts.append(f"[resource {resource.get('uri', '')}]")
    text = "\n".join(parts)
    truncated = len(text) > MAX_RESULT_CHARS
    rendered: dict[str, Any] = {"text": text[:MAX_RESULT_CHARS], "truncated": truncated,
                                "is_error": bool(result.get("isError")), "untrusted": True, "images": images}
    if isinstance(result.get("structuredContent"), dict):
        rendered["structured"] = result["structuredContent"]
    return rendered
