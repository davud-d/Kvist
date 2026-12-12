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
from kernel.plugins.schema import validate


def tool(name, description, properties, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required),
                            "additionalProperties": False}}


NAME = {"type": "string", "minLength": 1, "maxLength": 63}
VECTOR = {"type": "array", "items": {"type": "number", "minimum": -1e6, "maximum": 1e6},
          "minItems": 3, "maxItems": 3}
COLOR = {**VECTOR, "items": {"type": "number", "minimum": 0, "maximum": 1}}
FRAME = {"type": "integer", "minimum": -1048574, "maximum": 1048574}
TRANSFORM = {"location": VECTOR, "rotation_degrees": VECTOR, "scale": VECTOR}
UNIT = {"type": "number", "minimum": 0, "maximum": 1}


TOOLS = [
    tool("scene", "Live scene, camera, timeline, selection and 100 objects per page.", {
        "offset": {"type": "integer", "minimum": 0},
    }),
    tool("object_info", "Inspect transforms, geometry, materials, modifiers, constraints and key data.", {
        "name": {"type": "string"},
    }, ["name"]),
    tool("viewport", "Capture the live 3D editor as a PNG for visual review.", {}),
    tool("create_object", "Add a named object. XYZ transforms are local, rotation in degrees.", {
        "name": NAME, "kind": {"type": "string", "enum": [
            "CUBE", "PLANE", "SPHERE", "ICO_SPHERE", "CYLINDER", "CONE", "TORUS", "MONKEY", "EMPTY"]},
        **TRANSFORM}, ["name", "kind"]),
    tool("move_object", "Set absolute local XYZ transforms on a named object.",
         {"name": NAME, **TRANSFORM}, ["name"]),
    tool("extrude_faces", "Extrude base mesh polygon indices together by a local XYZ vector. "
         "Use face_info first.", {
             "name": NAME, "faces": {"type": "array", "items": {"type": "integer", "minimum": 0},
                                      "minItems": 1, "maxItems": 256}, "offset": VECTOR}, ["name", "faces", "offset"]),
    tool("face_info", "Inspect base mesh polygon indices, local centers and normals. Pages of 100.",
         {"name": NAME, "offset": {"type": "integer", "minimum": 0}}, ["name"]),
    tool("add_modifier", "Append a non-destructive modifier. Amount sets bevel width or solidify thickness.",
         {"name": NAME, "kind": {"type": "string", "enum": ["BEVEL", "SUBSURF", "SOLIDIFY", "MIRROR"]},
          "amount": {"type": "number", "minimum": 0, "maximum": 1000},
          "levels": {"type": "integer", "minimum": 1, "maximum": 4}}, ["name", "kind"]),
    tool("apply_modifier", "Permanently bake an existing named modifier into the mesh.",
         {"name": NAME, "modifier": NAME}, ["name", "modifier"]),
    tool("create_material", "Create a Principled material with linear RGB and assign to all faces.",
         {"name": NAME, "material": NAME, "color": COLOR, "roughness": UNIT, "metallic": UNIT},
         ["name", "material", "color"]),
    tool("create_geometry_nodes", "Add a Geometry Nodes modifier with an editable Transform Geometry node.",
         {"name": NAME, **TRANSFORM}, ["name"]),
    tool("animate_object", "Insert transform keys at a frame, for supplied channels only.",
         {"name": NAME, "frame": FRAME, **TRANSFORM}, ["name", "frame"]),
    tool("set_frame", "Show a timeline frame.", {"frame": FRAME}, ["frame"]),
    tool("create_light", "Add a named light with RGB color and energy.",
         {"name": NAME, "kind": {"type": "string", "enum": ["POINT", "AREA", "SUN", "SPOT"]},
          "energy": {"type": "number", "minimum": 0, "maximum": 1e8}, "color": COLOR, **TRANSFORM},
         ["name", "kind", "energy"]),
    tool("create_camera", "Add and activate a perspective camera aimed at a world-space point.",
         {"name": NAME, "location": VECTOR, "target": VECTOR,
          "lens": {"type": "number", "minimum": 1, "maximum": 1000}}, ["name", "location", "target"]),
    tool("render_scene", "Start an interactive still render. Compositor output nodes may write files. "
         "Check scene.rendering for completion.", {}),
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
    if not schema:
        return failure("Unknown tool.")
    if errors := validate(args, schema):
        return failure("; ".join(errors))
    folder = Path(os.environ[SESSION])
    token = secrets.token_hex(16)
    deadline = time.monotonic() + 54
    payload = json.dumps({"id": token, "name": name, "args": args, "workspace": str(Path.cwd()),
                          "deadline": deadline}, allow_nan=False).encode()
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
