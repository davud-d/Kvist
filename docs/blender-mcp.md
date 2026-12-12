# Blender beside the Kvist terminal

[Русская версия](blender-mcp.ru.md)

Run `kvist` as usual in a local desktop project and ask for work in Blender.
Kvist can attach the bundled `blender` skill and connect its MCP tools to the
Blender window you already have open, preferring one with a saved file. With no
window it opens one. In manual mode you approve this. In auto mode the classifier
reviews it. Listing skills alone never launches Blender.

The first window Kvist opens copies the bridge into Blender's start-up scripts
(`scripts/startup/kvist_bridge.py` in Blender's user folder). From then on every
Blender window you open can be connected; windows that were already open need a
restart once. Each window keeps its own key under `~/.kvist/blender`, which
sandboxed commands cannot read. Delete `kvist_bridge.py` to remove the bridge.

Works on Linux, Windows, macOS and FreeBSD, OpenBSD, NetBSD, with Blender 4.0 or
newer. Kvist takes `KVIST_BLENDER`, then `blender` on PATH; on Windows it then
looks in `Program Files\Blender Foundation` for the newest release, on macOS in
`/Applications`. For a Steam or portable copy set `KVIST_BLENDER`. Tested with
a real Blender on Linux only (4.5.3 and 5.2.3 LTS). To open a window immediately, use `kvist --blender`.
To start with a specific file, use `kvist --blender "/path/to/studio.blend"`.

Put the Blender window next to the terminal, leave a 3D Viewport visible and try:

> In Blender, add a little desk lamp in its own collection. Show the base, arm,
> shade and warm light in stages. Frame the lamp and check the view. Leave the
> original objects alone and don't save yet.

The terminal shows progress, calls and confirmations. You can edit in Blender
between calls. When the terminal exits, the window and its bridge stay: the next
terminal connects to it again. `kvist --blender` without a file does the same;
with a file it opens a new window.

If Blender does not connect, Kvist reports the end of Blender's output. After
45 seconds without a connection it reports a timeout and leaves the window open;
check it for a dialog before trying again.

On Linux and BSD, Kvist puts the system package folder (`/usr/bin`,
`/usr/local/bin` or NetBSD's `/usr/pkg/bin`) first on Blender's `PATH`. A packaged
Blender finds Python's standard library through the first `python3.x` there, and
a uv or hand-built Python makes it crash at start-up. If Blender also crashes
when you start it yourself on Linux, start it with `PATH=/usr/bin:$PATH blender`.

## What you approve

Kvist asks to connect the MCP tools. `scene` lists objects in pages of 100,
`object_info` inspects an object by name, and `viewport` sends a PNG of the
first 3D view through Kvist's normal image and Vision pipeline. Scene data
and previews can reach your configured providers.

**Each edit is reviewed separately.** In manual mode you decide. In auto mode
the classifier can allow or deny the action, or ask you when unsure. This also
applies to `execute` batches. When asked, review the Python before approving. It runs in Blender with your OS privileges, including
file and network access. The bridge uses signed requests in a private session
directory and opens no listening port. Blender starts with automatic script
execution disabled. Only open files you trust.

Kvist can call Blender directly to create and transform objects, inspect and
extrude mesh faces, add and apply modifiers, assign materials, build a Transform
Geometry node group, keyframe transforms, change frames, add lights and cameras
and start a still render. Compositor output nodes can write files. For operations
outside these tools Kvist can use Python.

A batch runs 1–32 Python steps on Blender's UI thread. Steps share `bpy`,
`workspace` (the project Path), `view3d()` for viewport operators and their own
variables. Return data via `result`. Blender can redraw between steps. A long
step can freeze the UI. After 54 seconds Kvist stops waiting. Cancellation stops
pending steps and cannot interrupt Python already running. Check the scene
after an error. Blender undo can help with scene edits, but cannot restore files.
