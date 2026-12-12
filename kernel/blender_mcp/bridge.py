# -*- coding: utf-8 -*-
"""Standalone --python script run by Blender, without Kvist's Python packages."""
from __future__ import annotations

import base64
import contextlib
import hmac
import io
import json
import os
import struct
import time
import zlib
import traceback
from pathlib import Path

import bpy
import gpu


@contextlib.contextmanager
def view3d():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next(r for r in area.regions if r.type == "WINDOW")
                with bpy.context.temp_override(window=window, area=area, region=region):
                    yield area.spaces.active
                return
    raise RuntimeError("Open a 3D Viewport in Blender.")


def scene_info(offset):
    scene = bpy.context.scene
    active = bpy.context.view_layer.objects.active
    return {"version": bpy.app.version_string, "file": bpy.data.filepath, "dirty": bpy.data.is_dirty,
            "scene": scene.name, "mode": bpy.context.mode, "active": active.name if active else None,
            "camera": scene.camera.name if scene.camera else None, "engine": scene.render.engine,
            "frame": scene.frame_current, "start": scene.frame_start, "end": scene.frame_end,
            "fps": scene.render.fps / scene.render.fps_base, "count": len(scene.objects),
            "objects": [{"name": obj.name, "type": obj.type, "selected": obj.select_get(),
                         "location": list(obj.matrix_world.translation)}
                        for obj in scene.objects[offset:offset + 100]]}


def object_info(name):
    obj = bpy.context.scene.objects[name]
    data = obj.data
    return {"name": obj.name, "type": obj.type, "parent": obj.parent.name if obj.parent else None,
            "world_matrix": [list(row) for row in obj.matrix_world], "dimensions": list(obj.dimensions),
            "collections": [item.name for item in obj.users_collection],
            "materials": [slot.name for slot in obj.material_slots],
            "modifiers": [(mod.name, mod.type) for mod in obj.modifiers],
            "constraints": [(item.name, item.type) for item in obj.constraints],
            "data": data.name if data else None,
            "mesh": {"vertices": len(data.vertices), "faces": len(data.polygons)} if obj.type == "MESH" else None,
            "animated": obj.animation_data is not None}


def png(width, height, pixels):
    # Read back bottom-up RGB rows without creating an image data-block or
    # touching the person's render output, resolution or file format.
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    stride = width * 3
    rows = b"".join(b"\0" + pixels[i:i + stride] for i in range((height - 1) * stride, -1, -stride))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 3)) + chunk(b"IEND", b""))


def viewport():
    # A window screenshot can be black when Blender swaps the back buffer.
    with view3d() as space:
        ctx = bpy.context
        region = ctx.region
        view = ctx.region_data
        scale = min(1, 1000 / max(region.width, region.height))
        w, h = max(1, int(region.width * scale)), max(1, int(region.height * scale))
        buffer = gpu.types.GPUOffScreen(w, h)
        try:
            buffer.draw_view3d(ctx.scene, ctx.view_layer, space, region, view.view_matrix,
                               view.window_matrix, do_color_management=True)
            with buffer.bind():
                pixels = gpu.state.active_framebuffer_get().read_color(0, 0, w, h, 3, 0, 'UBYTE')
                pixels.dimensions = w * h * 3
                data = png(w, h, bytes(pixels))
        finally:
            buffer.free()
    return {"content": [{"type": "image", "mimeType": "image/png",
                         "data": base64.b64encode(data).decode()}]}


def text(value, error=False):
    report = json.dumps(value, ensure_ascii=False, default=str)
    return {"isError": error, "content": [{"type": "text", "text": report[:100_000]}]}


def execute(request):
    namespace = {"__name__": "__main__", "bpy": bpy, "workspace": Path(request["workspace"]), "view3d": view3d}
    output = io.StringIO()
    steps = request["args"]["steps"]
    for index, source in enumerate(steps, 1):
        if bpy.context.window_manager.is_interface_locked:
            raise RuntimeError("Blender is busy. Wait until the render or bake finishes.")
        with contextlib.redirect_stdout(output):
            exec(compile(source, f"<Kvist step {index}>", "exec"), namespace)
        bpy.context.view_layer.update()
        if bpy.ops.ed.undo_push.poll():
            bpy.ops.ed.undo_push(message=f"Kvist {index}/{len(steps)}")
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
        if index < len(steps):
            yield None
    yield text({"completed": len(steps), "stdout": output.getvalue()[-8000:], "result": namespace.get("result")})


def dispatch(path, key):
    signature, payload = path.read_bytes().split(b"\n", 1)
    expected = hmac.digest(key, payload, "sha256").hex().encode()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("Invalid request signature.")
    request = json.loads(payload)
    if request["id"] != path.stem or time.monotonic() >= request["deadline"]:
        raise ValueError("Invalid or expired request.")
    args = request["args"]
    name = request["name"]
    if name == "scene":
        yield text(scene_info(args.get("offset", 0)))
    elif name == "object_info":
        yield text(object_info(args["name"]))
    elif name == "viewport":
        yield viewport()
    elif name == "execute":
        for response in execute(request):
            yield response
            if time.monotonic() >= request["deadline"]:
                raise TimeoutError("Expired between steps.")
    else:
        raise ValueError("Unknown tool.")


class Bridge:
    def __init__(self, folder, key):
        self.folder = folder
        self.key = key
        (folder / "ready").touch()
        self.path = None
        self.steps = None

    def tick(self):
        if not self.folder.is_dir():
            return None
        try:
            if self.path is None:
                self.path = next(self.folder.glob("*.request"), None)
                if self.path is None:
                    return 0.1
                self.steps = dispatch(self.path, self.key)
            if self.path.exists():
                return self.advance()
        except OSError:
            traceback.print_exc()
        self.path = self.steps = None
        return 0.1

    def advance(self):
        # User scripts may raise custom exceptions. Keep the UI timer alive and
        # return the failing step and line so the model can inspect partial work.
        try:
            reply = next(self.steps)
        except Exception:
            reply = text({"error": traceback.format_exc()[-4000:], "partial_changes_possible": True}, error=True)
        if reply is None:
            return 0.45
        # Consume before writing the reply so a full disk cannot repeat an edit.
        self.path.unlink(missing_ok=True)
        temp = self.path.with_suffix(".out")
        temp.write_text(json.dumps(reply), encoding="utf-8")
        temp.replace(self.path.with_suffix(".reply"))
        self.path = self.steps = None
        return 0.1


if __name__ == "__main__":
    bridge = Bridge(Path(os.environ.pop("KVIST_BLENDER_SESSION")), bytes.fromhex(os.environ.pop("KVIST_BLENDER_SECRET")))
    bpy.app.timers.register(bridge.tick, first_interval=0.1, persistent=True)
