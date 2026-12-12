# -*- coding: utf-8 -*-
"""Standalone script run by Blender, without Kvist's Python packages.

Kvist runs it with --python in the window it opens. That window copies it into Blender's start-up scripts,
so windows the person opens themselves can be connected too.
"""
from __future__ import annotations

import base64
import contextlib
import hmac
import io
import json
import math
import os
import secrets
import struct
import sys
import tempfile
import time
import traceback
import zlib
from pathlib import Path

import bpy
import gpu

# Set only in the installed start-up copy: where its windows announce themselves.
ROOT = None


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
            "rendering": bpy.app.is_job_running("RENDER"),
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


def face_info(args):
    mesh = mesh_object(args["name"]).data
    start = args.get("offset", 0)
    return {"count": len(mesh.polygons), "faces": [
        {"index": face.index, "center": list(face.center), "normal": list(face.normal)}
        for face in mesh.polygons[start:start + 100]]}


def mesh_object(name):
    obj = bpy.context.scene.objects[name]
    if obj.type != "MESH":
        raise ValueError("Expected a mesh object.")
    return obj


def transform(obj, args):
    channels = []
    for key in ("location", "scale"):
        if key in args:
            setattr(obj, key, args[key])
            channels.append(key)
    if "rotation_degrees" in args:
        if obj.rotation_mode in {"QUATERNION", "AXIS_ANGLE"}:
            raise ValueError("Use Euler rotation mode for this tool.")
        obj.rotation_euler = tuple(map(math.radians, args["rotation_degrees"]))
        channels.append("rotation_euler")
    return channels


def create(tool, args):
    from mathutils import Vector

    if args["name"] in bpy.data.objects:
        raise ValueError("Object already exists. Choose a new name.")
    if tool == "create_camera":
        direction = Vector(args["target"]) - Vector(args["location"])
        if not direction.length:
            raise ValueError("Camera and target must differ.")
        bpy.ops.object.camera_add()
        obj = bpy.context.object
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        obj.data.lens = args.get("lens", 50)
        bpy.context.scene.camera = obj
    elif tool == "create_light":
        bpy.ops.object.light_add(type=args["kind"])
        obj = bpy.context.object
        obj.data.energy = args["energy"]
        obj.data.color = args.get("color", (1, 1, 1))
    else:
        mesh = bpy.ops.mesh
        operators = {"CUBE": mesh.primitive_cube_add, "PLANE": mesh.primitive_plane_add,
                     "SPHERE": mesh.primitive_uv_sphere_add, "ICO_SPHERE": mesh.primitive_ico_sphere_add,
                     "CYLINDER": mesh.primitive_cylinder_add, "CONE": mesh.primitive_cone_add,
                     "TORUS": mesh.primitive_torus_add, "MONKEY": mesh.primitive_monkey_add,
                     "EMPTY": bpy.ops.object.empty_add}
        if "FINISHED" not in operators[args["kind"]]():
            raise RuntimeError("Creation cancelled.")
        obj = bpy.context.object
    obj.name = args["name"]
    transform(obj, args)
    return {"name": obj.name, "type": obj.type}


def extrude(obj, args):
    import bmesh

    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        faces = [bm.faces[i] for i in sorted(set(args["faces"]))]
        edges = {edge for face in faces for edge in face.edges}
        geom = bmesh.ops.extrude_face_region(bm, geom=[*faces, *edges])["geom"]
        verts = [v for v in geom if isinstance(v, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, vec=args["offset"], verts=verts)
        bm.normal_update()
        bm.to_mesh(obj.data)
    finally:
        bm.free()
    obj.data.update()
    return {"faces": len(obj.data.polygons)}


def material(obj, args):
    mat = bpy.data.materials.new(args["material"])
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    mat.diffuse_color = (*args["color"], 1)
    shader.inputs["Base Color"].default_value = mat.diffuse_color
    shader.inputs["Metallic"].default_value = args.get("metallic", 0)
    shader.inputs["Roughness"].default_value = args.get("roughness", 0.5)
    obj.data.materials.append(mat)
    for polygon in obj.data.polygons:
        polygon.material_index = len(obj.data.materials) - 1
    return {"material": mat.name}


def geometry_nodes(obj, args):
    group = bpy.data.node_groups.new(f"{obj.name} Transform", "GeometryNodeTree")
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(name="Geometry", in_out=direction, socket_type="NodeSocketGeometry")
    source = group.nodes.new("NodeGroupInput")
    target = group.nodes.new("NodeGroupOutput")
    source.location.x, target.location.x = -250, 250
    node = group.nodes.new("GeometryNodeTransform")
    node.inputs["Translation"].default_value = args.get("location", (0, 0, 0))
    node.inputs["Rotation"].default_value = tuple(map(math.radians, args.get("rotation_degrees", (0, 0, 0))))
    node.inputs["Scale"].default_value = args.get("scale", (1, 1, 1))
    group.links.new(source.outputs["Geometry"], node.inputs["Geometry"])
    group.links.new(node.outputs["Geometry"], target.inputs["Geometry"])
    mod = obj.modifiers.new(group.name, "NODES")
    mod.node_group = group
    return {"modifier": mod.name, "group": group.name}


def edit_mesh(tool, args):
    obj = mesh_object(args["name"])
    if tool == "add_modifier":
        mod = obj.modifiers.new(args["kind"].title(), args["kind"])
        if mod.type == "BEVEL":
            mod.width = args.get("amount", 0.05)
            mod.segments = args.get("levels", 3)
        elif mod.type == "SUBSURF":
            mod.render_levels = mod.levels = args.get("levels", 1)
        elif mod.type == "SOLIDIFY":
            mod.thickness = args.get("amount", 0.1)
        return {"modifier": mod.name}
    if tool == "create_geometry_nodes":
        return geometry_nodes(obj, args)
    if obj.data.users > 1:
        raise ValueError("Mesh data is shared. Make a single-user copy first.")
    if tool == "apply_modifier":
        modifier = obj.modifiers[args["modifier"]]
        with bpy.context.temp_override(object=obj, active_object=obj):
            if "FINISHED" not in bpy.ops.object.modifier_apply(modifier=modifier.name):
                raise RuntimeError("Modifier application cancelled.")
        return {"applied": args["modifier"]}
    if tool == "extrude_faces":
        return extrude(obj, args)
    if tool == "create_material":
        return material(obj, args)
    raise ValueError("Unknown tool.")


def edit(tool, args):
    if bpy.context.window_manager.is_interface_locked or bpy.context.mode != "OBJECT":
        raise RuntimeError("Wait until Blender is idle in Object mode.")
    if tool in {"create_camera", "create_light", "create_object"}:
        return create(tool, args)
    if tool == "set_frame":
        bpy.context.scene.frame_set(args["frame"])
        return {"frame": bpy.context.scene.frame_current}
    if tool in {"move_object", "animate_object"}:
        obj = bpy.context.scene.objects[args["name"]]
        channels = transform(obj, args)
        if not channels:
            raise ValueError("Supply at least one transform.")
        if tool == "animate_object":
            for channel in channels:
                if not obj.keyframe_insert(data_path=channel, frame=args["frame"]):
                    raise RuntimeError("Keyframe insertion failed.")
        return {"name": obj.name, "channels": channels}
    return edit_mesh(tool, args)


def refresh(label):
    bpy.context.view_layer.update()
    if bpy.ops.ed.undo_push.poll():
        bpy.ops.ed.undo_push(message=label)
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()


def execute(request):
    namespace = {"__name__": "__main__", "bpy": bpy, "workspace": Path(request["workspace"]), "view3d": view3d}
    output = io.StringIO()
    steps = request["args"]["steps"]
    for index, source in enumerate(steps, 1):
        if bpy.context.window_manager.is_interface_locked:
            raise RuntimeError("Blender is busy. Wait until the render or bake finishes.")
        with contextlib.redirect_stdout(output):
            exec(compile(source, f"<Kvist step {index}>", "exec"), namespace)
        refresh(f"Kvist {index}/{len(steps)}")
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
    elif name == "face_info":
        yield text(face_info(args))
    elif name == "render_scene":
        if bpy.app.is_job_running("RENDER") or not bpy.context.scene.camera:
            raise ValueError("Need an active camera and no render in progress.")
        status = bpy.ops.render.render("INVOKE_DEFAULT", write_still=False)
        if "CANCELLED" in status:
            raise RuntimeError("Render cancelled.")
        yield text({"status": sorted(status)})
    elif name == "viewport":
        yield viewport()
    elif name == "execute":
        for response in execute(request):
            yield response
            if time.monotonic() >= request["deadline"]:
                raise TimeoutError("Expired between steps.")
    else:
        result = edit(name, args)
        refresh(f"Kvist {name}")
        yield text(result)


class Bridge:
    def __init__(self, folder, key):
        self.folder = folder
        self.key = key
        # A start-up script cannot read bpy.data yet; the first tick records the opened file.
        self.file = ""
        (folder / "file").write_text("", encoding="utf-8")
        with open(os.open(folder / "key", os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="ascii") as stored:
            stored.write(key.hex())
        # Held until Blender exits, however it exits: this is how Kvist tells an open window from a closed one.
        self.lock = hold(folder / "lock")
        (folder / "ready").touch()
        self.path = None
        self.steps = None

    def tick(self):
        if not self.folder.is_dir():
            return None
        try:
            self.note_file()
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

    def note_file(self):
        if bpy.data.filepath != self.file:
            self.file = bpy.data.filepath
            (self.folder / "file").write_text(self.file, encoding="utf-8")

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


def hold(path):
    handle = open(path, "wb")
    handle.write(b"\0")
    handle.flush()
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return handle


def start(folder, key):
    sys.kvist_bridge = Bridge(folder, key)
    bpy.app.timers.register(sys.kvist_bridge.tick, first_interval=0.1, persistent=True)


def install(root):
    startup = Path(bpy.utils.user_resource("SCRIPTS", path="startup", create=True))
    source = Path(__file__).read_text(encoding="utf-8") + f"\nROOT = {str(root)!r}\n"
    (startup / "kvist_bridge.py").write_text(source, encoding="utf-8")


def register():
    # A background render has no timers, and a window Kvist opens gets its session from --python.
    if bpy.app.background or "KVIST_BLENDER_SESSION" in os.environ or hasattr(sys, "kvist_bridge"):
        return
    root = Path(ROOT)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    start(Path(tempfile.mkdtemp(dir=root)), secrets.token_bytes(32))


def unregister():
    pass


if __name__ == "__main__":
    session = Path(os.environ.pop("KVIST_BLENDER_SESSION"))
    start(session, bytes.fromhex(os.environ.pop("KVIST_BLENDER_SECRET")))
    try:
        install(session.parent)
    except OSError:
        # This window works without it; only windows opened by hand stay unconnected.
        traceback.print_exc()
