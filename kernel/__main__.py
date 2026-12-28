# -*- coding: utf-8 -*-
"""Entry point: ``python -m kernel`` or ``python kernel/__main__.py``.

Run as a file, Python puts ``kernel/`` itself first on the import path, which
would make every core module importable a second time under its bare name and
let ``kernel/protocol/parser.py`` or ``kernel/protocol/ui.py`` shadow unrelated modules, so the
repository root takes its place. ``kernel.main`` runs as ``__main__`` because it
rejects bad arguments and serves ``--help`` before importing provider SDKs.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

# Before any other module of the core: an update may replace this program's file at any moment.
if getattr(sys, "frozen", False):
    from kernel.own_archive import hold as _hold_own_archive

    _hold_own_archive()

# Frontends talk to the core in UTF-8 over pipes; on Windows a pipe would otherwise use the locale's code
# page (cp1251 and the like): a Russian "ку" typed in a frontend reached the model as "РєСѓ", and Russian
# lines going out arrived as question marks. A console needs none of this.
if sys.platform == "win32":
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        if _stream is not None and not _stream.isatty():
            _stream.reconfigure(encoding="utf-8", errors="replace" if _stream is sys.stdin else "backslashreplace")


def _hold_unpacked_build() -> object | None:
    """A shared lock on this unpacked build's program, held for as long as the process lives.

    A later install removes older ``unpacked-*`` folders; it skips one whose program is locked, so a
    Kvist still running from it keeps its files (issue #5: prompts vanished mid-session).
    """
    executable = Path(sys.executable)
    if not getattr(sys, "frozen", False) or sys.platform == "win32" or not (executable.parent / "_internal").is_dir():
        return None
    import fcntl

    handle = executable.open("rb")
    fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
    return handle


_build_lock = _hold_unpacked_build()

if not __package__ and not getattr(sys, "frozen", False):
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

_web_modules = Path(__file__).resolve().parent.parent / "frontends" / "web-local"
if _web_modules.is_dir() and str(_web_modules) not in sys.path:
    sys.path.insert(1, str(_web_modules))

# The fork server keeps one imported core and starts the others from it (kernel/zygote.py).
if "--zygote" in sys.argv:
    from kernel.zygote import main as _zygote_main

    raise SystemExit(_zygote_main(sys.argv[sys.argv.index("--zygote") + 1 :]))

# The status bar keeps these running for as long as it lives; they must not import the core.
if "--tray-op" in sys.argv and sys.argv[sys.argv.index("--tray-op") + 1 :][:1] in (["bar-stream"], ["toggle"]):
    from kernel.tray.tray_bar_client import main as _tray_bar_main

    raise SystemExit(_tray_bar_main(sys.argv))

# A session operation the native program can serve needs none of the core either.
if "--session-op" in sys.argv:
    from kernel.session.native import hand_over_plain_request

    hand_over_plain_request(sys.argv[1:])

# So does a config operation: the saved provider, models, role, effort and API settings.
if "--config-op" in sys.argv or "--config-info" in sys.argv:
    from kernel.config.native import hand_over_config_request

    hand_over_config_request(sys.argv[1:])

if "--blender-mcp" in sys.argv:
    from kernel.blender_mcp.server import main as _blender_mcp_main

    raise SystemExit(_blender_mcp_main())

if "--cloud-mail-mcp" in sys.argv:
    from kernel.cloud_mail_mcp import main as _cloud_mail_main

    raise SystemExit(_cloud_mail_main())

# The browser MCP server and its session relay are standard-library only; they need none of the core.
if "--browser-bridge" in sys.argv:
    sys.argv.remove("--browser-bridge")
    from kernel.browser_mcp.install import main as _browser_bridge_main

    raise SystemExit(_browser_bridge_main([arg for arg in sys.argv[1:] if arg in ("install", "status")]))

if "--browser-relay" in sys.argv:
    sys.argv.remove("--browser-relay")
    from kernel.browser_mcp.relay import main as _browser_relay_main

    raise SystemExit(_browser_relay_main(sys.argv[1:]))

if "--browser-mcp" in sys.argv:
    sys.argv.remove("--browser-mcp")
    from kernel.browser_mcp.server import main as _browser_mcp_main

    raise SystemExit(_browser_mcp_main(sys.argv[1:]))

if "--web-controller" in sys.argv:
    sys.argv.remove("--web-controller")
    from kvist_web.cli import main as _web_main

    _web_main()
    raise SystemExit

if "--web-bridge" in sys.argv:
    sys.argv.remove("--web-bridge")
    from kvist_web.bridge_cli import main as _bridge_main

    _bridge_main()
    raise SystemExit

# A plain `kvist` that opens Space needs none of the core to draw its screen and take typing.
from kernel.launcher import open_space_directly

open_space_directly(sys.argv[1:])

runpy.run_module("kernel.main", run_name="__main__", alter_sys=True)
