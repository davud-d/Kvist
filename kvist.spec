# -*- mode: python ; coding: utf-8 -*-

import os
import sys
import pkgutil

# Bundle every first-party module so the build never silently drops a source
# file that is reached only via a dynamic/lazy import; kernel.main itself is
# run through runpy by the entry script, so static analysis never sees it.
# New files in these directories are picked up without touching this spec.
_CLASSIC_DIR = os.path.join(SPECPATH, 'frontends', 'tui', 'classic')
_ZED_DIR = os.path.join(SPECPATH, 'frontends', 'zed')
_WEB_DIR = os.path.join(SPECPATH, 'frontends', 'web-local', 'kvist_web')


def _module_names(directory, prefix=''):
    return [
        prefix + name[:-3]
        for name in os.listdir(directory)
        if name.endswith('.py') and name != '__main__.py'
    ]


local_hiddenimports = sorted(
    _module_names(os.path.join(SPECPATH, 'kernel'), 'kernel.')
    + [
        name
        for group in (
            'agent', 'plan', 'protocol', 'sandbox', 'session', 'context',
            'vision', 'llm', 'tray', 'config', 'ide', 'plugins', 'ssh', 'browser_mcp', 'food', 'market',
        )
        for name in _module_names(os.path.join(SPECPATH, 'kernel', group), f'kernel.{group}.')
    ]
    + _module_names(os.path.join(SPECPATH, 'kernel', 'providers'), 'kernel.providers.')
    + _module_names(os.path.join(SPECPATH, 'kernel', 'session_import'), 'kernel.session_import.')
    + _module_names(os.path.join(SPECPATH, 'kernel', 'memory'), 'kernel.memory.')
    + _module_names(_CLASSIC_DIR)
    + _module_names(_ZED_DIR)
    + _module_names(_WEB_DIR, 'kvist_web.')
    + _module_names(os.path.join(_WEB_DIR, 'runtime'), 'kvist_web.runtime.')
    + _module_names(os.path.join(_WEB_DIR, 'ssh'), 'kvist_web.ssh.')
    + _module_names(os.path.join(_WEB_DIR, 'bridge'), 'kvist_web.bridge.')
    + _module_names(os.path.join(_WEB_DIR, 'installers'), 'kvist_web.installers.')
)
local_hiddenimports = [name.removesuffix('.__init__') for name in local_hiddenimports]


def _acp_hiddenimports():
    """Every submodule of the ACP SDK, so `kvist --acp` cannot ship without it.

    `acp_frontend` imports the SDK from a nested package (`acp.agent.*`) that
    the static analysis reaches, but a frozen binary with a silently missing
    SDK would make `--acp` fail at handshake time instead of at build time.
    """
    try:
        import acp
    except ImportError:
        return []
    return sorted(
        module.name
        for module in pkgutil.walk_packages(acp.__path__, prefix='acp.')
    )


local_hiddenimports = sorted(set(local_hiddenimports) | set(_acp_hiddenimports()))

# The Ink terminal UI is one self-contained file made by `npm run build` in
# frontends/tui/ink; it is optional because building it needs Node.js. Without
# it the binary still works and `--frontend tui` falls back to the classic
# terminal with an explanation.
_UI_BUNDLE = os.path.join(SPECPATH, 'frontends', 'tui', 'ink', 'dist-ui', 'kvist-tui.mjs')
# The setup screen's demo clips sit beside it and are optional at run time (no clip, no video).
_UI_CLIPS = [os.path.join(SPECPATH, 'frontends', 'tui', 'ink', 'dist-ui', name)
             for name in ('claude-style.mp4', 'classic-style.mp4')]
_ui_datas = [(_UI_BUNDLE, 'frontends/tui/ink/dist-ui')] if os.path.isfile(_UI_BUNDLE) else []
if _ui_datas:
    _ui_datas.extend((clip, 'frontends/tui/ink/dist-ui') for clip in _UI_CLIPS if os.path.isfile(clip))

# Kvist Glass is a Rust program made by `cargo build --release` in frontends/tui/glass;
# optional like the Ink UI (no build, `--frontend glass` falls back to it). It keeps its
# checkout path, where the launcher looks for it (main._GLASS_BUILD). Not on Windows:
# its terminals have no kitty graphics.
_GLASS_BIN = os.path.join(SPECPATH, 'frontends', 'tui', 'glass', 'target', 'release', 'kvist-glass')
_glass_binaries = (
    [(_GLASS_BIN, 'frontends/tui/glass/target/release')]
    if sys.platform != 'win32' and os.path.isfile(_GLASS_BIN) else []
)

# The Codex-style interface (frontends/tui/codex, `--frontend codex` and `codex-full`) is another
# Rust program, packed the same way and optional too. It draws with plain terminal sequences, so
# unlike Glass it goes into every system's binary, Windows included.
_CODEX_EXE = 'kvist-codex.exe' if sys.platform == 'win32' else 'kvist-codex'
_CODEX_BIN = os.path.join(SPECPATH, 'frontends', 'tui', 'codex', 'target', 'release', _CODEX_EXE)
_codex_binaries = [(_CODEX_BIN, 'frontends/tui/codex/target/release')] if os.path.isfile(_CODEX_BIN) else []

# Space (frontends/tui/space, `--frontend space`): plain text cells too, so every system gets it,
# and it is where an interface the terminal cannot draw falls back to.
_SPACE_EXE = 'kvist-space.exe' if sys.platform == 'win32' else 'kvist-space'
_SPACE_BIN = os.path.join(SPECPATH, 'frontends', 'tui', 'space', 'target', 'release', _SPACE_EXE)
_space_binaries = [(_SPACE_BIN, 'frontends/tui/space/target/release')] if os.path.isfile(_SPACE_BIN) else []

# The voice screen (frontends/voice/screen) is packed the same way, and the Python programs the
# kvist-voice launcher starts with it (the ears and the voice) go along as plain files: they run
# under their own interpreter, not inside this binary. Models are never packed (tts_setup.sh).
_VOICE_DIR = os.path.join(SPECPATH, 'frontends', 'voice')
_VOICE_BIN = os.path.join(_VOICE_DIR, 'screen', 'target', 'release', 'kvist-voice-screen')
_voice_binaries = (
    [(_VOICE_BIN, 'frontends/voice/screen/target/release')]
    if sys.platform != 'win32' and os.path.isfile(_VOICE_BIN) else []
)
_voice_datas = (
    [(os.path.join(_VOICE_DIR, name), 'frontends/voice')
     for name in sorted(os.listdir(_VOICE_DIR))
     if os.path.isfile(os.path.join(_VOICE_DIR, name))
     and (name.endswith('.py') or name in ('kvist-voice', 'tts_setup.sh', 'requirements.txt'))
     and not name.startswith('test_')]
    if _voice_binaries else []
)

# The native session program (kernel/session-rs) serves `--session-op`; optional too: without
# it the core serves those requests in Python. It keeps its checkout path, where the core
# looks for it (kernel/session/native.py).
_SESSION_EXE = 'kvist-session.exe' if sys.platform == 'win32' else 'kvist-session'
_SESSION_BIN = os.path.join(SPECPATH, 'kernel', 'session-rs', 'target', 'release', _SESSION_EXE)
_session_binaries = (
    [(_SESSION_BIN, 'kernel/session-rs/target/release')] if os.path.isfile(_SESSION_BIN) else []
)

# The screen recorder of the app_screen skill (kernel/recorder-rs). Linux only, like the virtual
# screen it records; without it the skill's `record` tool says how to build it.
_REC_BIN = os.path.join(SPECPATH, 'kernel', 'recorder-rs', 'target', 'release', 'kvist-rec')
_rec_binaries = (
    [(_REC_BIN, 'kernel/recorder-rs/target/release')]
    if sys.platform.startswith('linux') and os.path.isfile(_REC_BIN) else []
)

# The OpenCode-style interface compiled into one executable by `bun build --compile`
# (frontends/tui/opencode/build.ts, run by install_cli.build_opencode); optional like the others.
_OPENCODE_EXE = 'kvist-opencode.exe' if sys.platform == 'win32' else 'kvist-opencode'
_OPENCODE_BIN = os.path.join(SPECPATH, 'frontends', 'tui', 'opencode', 'dist', _OPENCODE_EXE)
_opencode_binaries = [(_OPENCODE_BIN, 'frontends/tui/opencode/dist')] if os.path.isfile(_OPENCODE_BIN) else []

# The Node.js the terminal UI runs on, packed for the single-binary release
# (.github/workflows/release-binary.yml): KVIST_BUNDLE_NODE names the node executable. It goes in as
# plain data, not as a binary, so PyInstaller leaves the file untouched (macOS keeps Node's own code
# signature); main.find_node runs it from the unpack folder. Named but missing is a build error: a
# release without Node would only fail on the first launch.
_NODE_BUNDLE = os.environ.get('KVIST_BUNDLE_NODE', '')
if _NODE_BUNDLE and not os.path.isfile(_NODE_BUNDLE):
    raise SystemExit(f'KVIST_BUNDLE_NODE names a missing file: {_NODE_BUNDLE}')
_node_datas = [(_NODE_BUNDLE, 'node')] if _NODE_BUNDLE else []

# Data keeps its path relative to the module that reads it: kernel modules
# unpack under kernel/, the classic terminal's modules at the top level.
a = Analysis(
    ['kernel/__main__.py'],
    pathex=[SPECPATH, _CLASSIC_DIR, _ZED_DIR, os.path.join(SPECPATH, 'frontends', 'web-local')],
    binaries=_glass_binaries + _codex_binaries + _space_binaries + _voice_binaries + _session_binaries + _rec_binaries + _opencode_binaries,
    datas=[
        ('kernel/prompts', 'kernel/prompts'),
        ('kernel/llm/model_prices.json', 'kernel/llm'),
        ('kernel/llm/catalog.json', 'kernel/llm'),
        # Read by kernel/protocol/tool_view.py at import: without it the frozen core does not start.
        ('kernel/protocol/tool_view.json', 'kernel/protocol'),
        ('kernel/themes', 'kernel/themes'),
        # Mounted into skill sandboxes as files, run by the system python3.
        ('kernel/plugins/runner', 'kernel/plugins/runner'),
        ('kernel/plugins/plain', 'kernel/plugins/plain'),
        ('kernel/plugins/telegram_service.py', 'kernel/plugins'),
        ('kernel/plugins/service_browser.py', 'kernel/plugins'),
        ('kernel/skills_bundled', 'kernel/skills_bundled'),
        ('kernel/blender_mcp/bridge.py', 'kernel/blender_mcp'),
        ('kernel/browser_mcp/page', 'kernel/browser_mcp/page'),
        ('kernel/food/page_files', 'kernel/food/page_files'),
        ('kernel/market/pages', 'kernel/market/pages'),
        ('kernel/browser_mcp/firefox', 'kernel/browser_mcp/firefox'),
        ('frontends/tui/classic/assets', 'assets'),
        ('frontends/web-local/kvist_web/client', 'kvist_web/client'),
        ('frontends/gui/electron-legacy/renderer/image-attachments.js', 'kvist_web/client/utils'),
        # version.py's pyproject.toml fallback (no installed distribution
        # metadata exists inside a frozen build either).
        ('pyproject.toml', '.'),
        *_ui_datas,
        *_node_datas,
        *_voice_datas,
    ],
    hiddenimports=local_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='kvist',
    debug=False,
    # Onefile builds run a bootloader parent process plus a child process
    # (the real interpreter). Both sit in the same foreground process group,
    # so the kernel already delivers Ctrl+C (SIGINT) straight to the child.
    # With the default False, the bootloader *also* forwards the signal to
    # the child itself, so the child receives SIGINT twice in quick
    # succession. A second SIGINT arriving while CPython's `threading`/
    # `queue` internals are mid-cleanup from the first one (re-acquiring a
    # Condition's lock) corrupts that lock's state and raises an unhandled
    # "release unlocked lock" RuntimeError before the app's own
    # KeyboardInterrupt handling ever runs. Setting this to True stops the
    # bootloader from re-forwarding, so the child gets exactly one SIGINT,
    # matching `python -m kernel` behavior.
    bootloader_ignore_signals=True,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# The same build unpacked into a folder, dist/kvist-app, which starts without unpacking
# 100+ MB to a temporary folder first (1.5 s or more on every start). The installer from
# source asks for it (KVIST_BUILD_UNPACKED=1) and runs the terminal from it; the single
# file above is still what the other frontends, ssh and the releases use. Not on Windows,
# where the installer cannot switch between two such folders with a link.
if os.environ.get('KVIST_BUILD_UNPACKED') == '1' and sys.platform != 'win32':
    unpacked_exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='kvist-core',
        debug=False,
        strip=False,
        upx=False,
        console=True,
    )
    COLLECT(unpacked_exe, a.binaries, a.datas, strip=False, upx=False, name='kvist-app')
