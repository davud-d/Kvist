# Blender beside the Kvist terminal

[Русская версия](blender-mcp.ru.md)

Start in a local project on a graphical desktop. Use a Blender executable on
PATH or set `KVIST_BLENDER` to its full path. Tested with Blender 4.5.3 LTS on Linux.

```sh
kvist --local --blender
kvist --local --blender "/path/to/studio.blend"
```

Choose one command. The first opens the startup scene, the second an existing file.
Put the Blender window next to the terminal, leave a 3D Viewport visible and try:

> In Blender, add a little desk lamp in its own collection. Show the base, arm,
> shade and warm light in stages. Frame the lamp and check the view. Leave the
> original objects alone and don't save yet.

The bundled `blender` skill guides the agent. The terminal offers
`mcp:blender_live` for this launch only. It leaves your MCP settings alone and
connects only to the window it opened. A separate launch gets a separate scene.
The terminal shows progress, calls and confirmations. You can edit in Blender
between calls. When the terminal exits normally, the bridge stops and the
window stays open for you to save. To reconnect, save and reopen the file
with the second command.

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
