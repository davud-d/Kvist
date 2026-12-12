# -*- coding: utf-8 -*-
"""stdio MCP endpoint. Only the Blender UI thread touches the scene."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import signal
import sys
import threading
import time
from pathlib import Path

from kernel.blender_mcp import KEY, SESSION


def tool(name, description, properties, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required),
                            "additionalProperties": False}}


TOOLS = [
    tool("scene", "Live scene, camera, timeline, selection and 100 objects per page.", {
        "offset": {"type": "integer", "minimum": 0},
    }),
    tool("object_info", "Inspect transforms, geometry, materials, modifiers, constraints and key data.", {
        "name": {"type": "string"},
    }, ["name"]),
    tool("viewport", "Capture the live 3D editor as a PNG for visual review.", {}),
    tool("execute", "Run approved Python steps with full user privileges in Blender. Redraw between steps. "
         "Shared bpy, workspace (Path), view3d() context manager. Assign result for JSON output.", {
             "steps": {"type": "array", "minItems": 1, "maxItems": 32,
                       "items": {"type": "string", "description": "A short Python script."}},
         }, ["steps"]),
]


def failure(message):
    return {"isError": True, "content": [{"type": "text", "text": message}]}


def call(params, cancelled):
    name = params.get("name")
    args = params.get("arguments", {})
    schema = next((item["inputSchema"] for item in TOOLS if item["name"] == name), None)
    if not schema or not isinstance(args, dict) or args.keys() - schema["properties"].keys():
        return failure("Unknown tool or invalid arguments.")
    if name == "execute":
        steps = args.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 32 or not all(isinstance(s, str) for s in steps):
            return failure("Provide 1–32 Python strings in steps.")
    if name == "object_info" and not isinstance(args.get("name"), str):
        return failure("Provide an object name.")
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        return failure("Invalid offset.")
    folder = Path(os.environ[SESSION])
    token = secrets.token_hex(16)
    deadline = time.monotonic() + 54
    payload = json.dumps({"id": token, "name": name, "args": args, "workspace": str(Path.cwd()),
                          "deadline": deadline}).encode()
    signature = hmac.digest(bytes.fromhex(os.environ[KEY]), payload, "sha256").hex().encode()
    pending = folder / (token + ".request")
    reply = folder / (token + ".reply")
    temp = folder / (token + ".tmp")
    try:
        temp.write_bytes(signature + b"\n" + payload)
        temp.replace(pending)
        while not cancelled.wait(0.05):
            if reply.exists():
                return json.loads(reply.read_bytes())
            if time.monotonic() >= deadline or not (folder / "ready").is_file():
                return failure("Blender closed or busy. A step may have run. Inspect the scene before retrying.")
        return failure("Cancelled. A running step may still finish.")
    finally:
        pending.unlink(missing_ok=True)
        reply.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)


def main() -> int:
    if not os.environ.get(SESSION) or not os.environ.get(KEY):
        sys.exit("Start with kvist --blender. / Запусти kvist --blender.")
    cancelled = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        return serve(cancelled)
    finally:
        # A task can end while Blender is between two approved steps.
        cancelled.set()


def serve(cancelled: threading.Event) -> int:
    lock = threading.Lock()
    worker = None
    current = None

    def respond(request_id, result):
        with lock:
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)

    def run(request_id, params):
        try:
            result = call(params, cancelled)
        except (ValueError, OSError) as error:
            result = failure(f"Blender bridge unavailable: {error}")
        respond(request_id, result)

    for line in sys.stdin:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(message, dict):
            continue
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "notifications/cancelled" and params.get("requestId") == current:
            cancelled.set()
        if request_id is None:
            continue
        if method == "initialize":
            respond(request_id, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                 "serverInfo": {"name": "kvist-blender", "version": "1"}})
        elif method == "tools/list":
            respond(request_id, {"tools": TOOLS})
        elif method == "ping":
            respond(request_id, {})
        elif method == "tools/call":
            if worker and worker.is_alive():
                respond(request_id, failure("Blender is busy. Send one call at a time."))
                continue
            current = request_id
            cancelled.clear()
            worker = threading.Thread(target=run, args=(request_id, params))
            worker.start()
        else:
            with lock:
                print(json.dumps({"jsonrpc": "2.0", "id": request_id,
                                  "error": {"code": -32601, "message": "Unknown method"}}), flush=True)
    return 0
