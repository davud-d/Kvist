#!/usr/bin/env python3
"""Installs the kvist agent binary as a `kvist` command, on Linux, Windows or macOS (best-effort).

If a prebuilt binary isn't found, builds one first: creates/reuses a venv
next to this script, installs requirements.txt + pyinstaller into it, and
runs pyinstaller against kvist.spec. When npm is available it first builds
the Ink terminal UI (`npm run build`) so the binary carries it; it needs
Node.js again at run time.

Either way, the resulting binary (core + terminal frontend bundled together
by PyInstaller) is copied into a per-user data dir, and a small `kvist`
launcher is placed on a per-user bin dir. The launcher's job: `kvist` with
no arguments starts the agent with --workspace set to whatever directory you
ran it from, since the binary itself requires --workspace and has no default.

The build is quiet by default: pip and PyInstaller write into an install log
in the temp dir while a single spinner reports the current step, and a failed
command prints the tail of that log plus its path. Pass --verbose to watch
those commands directly instead, with no spinner and no log.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shlex
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from _common import (
    OS_STEPS,
    InstallCommandError,
    begin_quiet_mode,
    close_log,
    hold_last_step,
    log,
    probe_command,
    report_command_failure,
    run_logged,
    show_detected_os,
    show_step,
    spinner,
)

from install_rust import find_cargo

if TYPE_CHECKING:
    from rich.status import Status

STEPS = {
    "starting": "Starting installation",
    "venv_check": "Checking Python environment",
    "venv_needed": "Setting up Python environment",
    "venv_found": "Found suitable Python environment",
    "check_objdump": "Searching for objdump utility",
    "objdump_missing": "[red]objdump not found — install binutils[/red]",
    "objdump_found": "Found objdump",
    "check_libpython": "Searching for libpython",
    "libpython_missing": "[red]libpython not found[/red]",
    "libpython_found": "Found libpython",
    "bin_check": "Checking for existing binary",
    "build_ui": "Building the Ink terminal UI",
    "ui_no_npm": "[yellow]npm not found — the Ink terminal UI will not be included[/yellow]",
    "ui_failed": "[yellow]Ink terminal UI build failed — it will not be included (see the log)[/yellow]",
    "build_glass": "Building Kvist Glass",
    "glass_no_cargo": "[yellow]Rust not found — Kvist Glass will not be included (install Rust from the installer)[/yellow]",
    "glass_failed": "[yellow]Kvist Glass build failed — it will not be included (see the log)[/yellow]",
    "build_codex": "Building Kvist CLI",
    "codex_no_cargo": "[yellow]Rust not found — Kvist CLI will not be included (install Rust from the installer)[/yellow]",
    "codex_failed": "[yellow]Kvist CLI build failed — it will not be included (see the log)[/yellow]",
    "build_space": "Building Kvist Space",
    "space_no_cargo": "[yellow]Rust not found — Kvist Space will not be included (install Rust from the installer)[/yellow]",
    "space_failed": "[yellow]Kvist Space build failed — it will not be included (see the log)[/yellow]",
    "build_voice": "Building the Kvist voice screen",
    "voice_no_cargo": "[yellow]Rust not found — the Kvist voice screen will not be included (install Rust from the installer)[/yellow]",
    "voice_failed": "[yellow]Kvist voice screen build failed — it will not be included (see the log)[/yellow]",
    "build_session": "Building the native session program",
    "session_no_cargo": "[yellow]Rust not found — session operations will run in Python (install Rust from the installer)[/yellow]",
    "session_failed": "[yellow]Native session program build failed — session operations will run in Python (see the log)[/yellow]",
    "build_recorder": "Building the screen recorder",
    "recorder_no_cargo": "[yellow]Rust not found — the agent will not be able to record its screen (install Rust from the installer)[/yellow]",
    "recorder_failed": "[yellow]Screen recorder build failed — the agent will not be able to record its screen (see the log)[/yellow]",
    "build_opencode": "Installing the OpenCode-style UI packages",
    "opencode_no_bun": "[yellow]Bun not found — the OpenCode-style UI will not be included (tick Bun in the release installer, or set KVIST_BUN)[/yellow]",
    "build_opencode_binary": "Compiling the OpenCode-style UI",
    "opencode_failed": "[yellow]OpenCode-style UI build failed — it will not be included (see the log)[/yellow]",
    "build_binary": "Building binary",
    "build_done": "Binary built successfully",
    "copy_binary": "Copying binary to install directory",
    "create_launcher": "Creating launcher script",
    "done": "Installation complete",
}

IS_WINDOWS = platform.system() == "Windows"
IS_MACOS = platform.system() == "Darwin"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SPEC_FILE = PROJECT_ROOT / "kvist.spec"
# The Ink terminal UI as one file; kvist.spec packs it into the binary when present.
UI_DIR = PROJECT_ROOT / "frontends" / "tui" / "ink"
UI_BUNDLE = UI_DIR / "dist-ui" / "kvist-tui.mjs"
# Kvist Glass, a Rust program; kvist.spec packs the release build into the binary when present.
GLASS_DIR = PROJECT_ROOT / "frontends" / "tui" / "glass"
GLASS_BINARY = GLASS_DIR / "target" / "release" / "kvist-glass"
# The Codex-style interface (`--frontend codex` / `codex-full`), a Rust program packed the same way.
CODEX_DIR = PROJECT_ROOT / "frontends" / "tui" / "codex"
CODEX_BINARY = CODEX_DIR / "target" / "release" / ("kvist-codex.exe" if IS_WINDOWS else "kvist-codex")
# Space (`--frontend space`), a Rust program packed the same way.
SPACE_DIR = PROJECT_ROOT / "frontends" / "tui" / "space"
SPACE_BINARY = SPACE_DIR / "target" / "release" / ("kvist-space.exe" if IS_WINDOWS else "kvist-space")
# The voice screen, another Rust program of its own; kvist.spec packs it the same way.
VOICE_SCREEN_DIR = PROJECT_ROOT / "frontends" / "voice" / "screen"
VOICE_SCREEN_BINARY = VOICE_SCREEN_DIR / "target" / "release" / "kvist-voice-screen"
# The native session program (--session-op without starting Python); kvist.spec packs it too.
SESSION_PROGRAM_DIR = PROJECT_ROOT / "kernel" / "session-rs"
SESSION_PROGRAM_BINARY = SESSION_PROGRAM_DIR / "target" / "release" / ("kvist-session.exe" if IS_WINDOWS else "kvist-session")
# The screen recorder of the app_screen skill; Linux only, kvist.spec packs it.
RECORDER_DIR = PROJECT_ROOT / "kernel" / "recorder-rs"
RECORDER_BINARY = RECORDER_DIR / "target" / "release" / "kvist-rec"
# The OpenCode-style UI runs from source on Bun; the checkout only needs its packages.
OPENCODE_DIR = PROJECT_ROOT / "frontends" / "tui" / "opencode"
OPENCODE_PACKAGES = OPENCODE_DIR / "node_modules" / "@opentui"
# The compiled interface kvist.spec packs into the binary (OPENCODE_DIR/build.ts makes it).
OPENCODE_BINARY = OPENCODE_DIR / "dist" / ("kvist-opencode.exe" if IS_WINDOWS else "kvist-opencode")
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements.txt"
# Dedicated venv, kept separate from the project's own dev .venv so building
# never touches (or has to match the interpreter of) the dev environment.
VENV_DIR = PROJECT_ROOT / ".venv-build"
# Where every command's stdout+stderr goes in quiet mode. Kept in the temp dir
# so the first command (which may be the one that creates VENV_DIR) can already
# write it. Truncated per run: one install, one log.
LOG_FILE = Path(tempfile.gettempdir()) / "kvist-install.log"

BINARY_NAME = "kvist.exe" if IS_WINDOWS else "kvist"
CORE_NAME = "kvist-core.exe" if IS_WINDOWS else "kvist-core"
# Installed beside the core: the frontends that start without a launcher (Tauri, the tray) look for it there.
SESSION_NAME = "kvist-session.exe" if IS_WINDOWS else "kvist-session"
WRAPPER_NAME = "kvist.cmd" if IS_WINDOWS else "kvist"
# The unpacked build: kvist.spec makes dist/<UNPACKED_NAME> when asked, and <lib>/<UNPACKED_LINK>
# points at the installed copy, whose program the `kvist` launcher runs.
UNPACKED_ENV = "KVIST_BUILD_UNPACKED"
UNPACKED_NAME = "kvist-app"
# Not "app": that folder is Kvist Pixel's (install_app.py).
UNPACKED_LINK = "unpacked"
WEB_WRAPPER_NAME = "kvist-web.cmd" if IS_WINDOWS else "kvist-web"
BRIDGE_WRAPPER_NAME = "kvist-web-bridge.cmd" if IS_WINDOWS else "kvist-web-bridge"

if IS_WINDOWS:
    DEFAULT_LIB_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Kvist"
    DEFAULT_BIN_DIR = DEFAULT_LIB_DIR / "bin"
else:
    DEFAULT_LIB_DIR = Path.home() / ".local" / "share" / "kvist"
    DEFAULT_BIN_DIR = Path.home() / ".local" / "bin"

UNIX_WRAPPER = """#!/usr/bin/env bash
# Auto-generated by install_cli.py. Re-run install_cli.py to update.
CORE={core_path}
SESSION={session_path}
# A plain launch opens Space without starting Python: the native program does it, or exits with 3
# (nothing printed) when the request is anything else. A missing or unrunnable program (126, 127)
# is the same as no program.
if [ -x "$SESSION" ]; then
    "$SESSION" --open-space --core "$CORE" -- --workspace "$PWD" "$@"
    status=$?
    case $status in 3|126|127) ;; *) exit "$status" ;; esac
fi
# --workspace comes first so extra flags do not have to repeat it; argparse
# keeps the last occurrence, so an explicit --workspace still wins.
exec "$CORE" --workspace "$PWD" "$@"
"""

WINDOWS_WRAPPER = """@echo off
setlocal
set "KVIST_CORE={core_path}"
"%KVIST_CORE%" --workspace "%CD%" %*
exit /b %ERRORLEVEL%
"""

UNIX_WEB_WRAPPER = """#!/usr/bin/env bash
# Auto-generated by install_cli.py. Re-run install_cli.py to update.
exec {core_path} --web-controller "$@"
"""

UNIX_BRIDGE_WRAPPER = """#!/usr/bin/env bash
# Auto-generated by install_cli.py. Re-run install_cli.py to update.
exec {core_path} --web-bridge "$@"
"""

WINDOWS_WEB_WRAPPER = """@echo off
"{core_path}" --web-controller %*
exit /b %ERRORLEVEL%
"""

WINDOWS_BRIDGE_WRAPPER = """@echo off
"{core_path}" --web-bridge %*
exit /b %ERRORLEVEL%
"""


def venv_python(venv_dir: Path) -> Path:
    if IS_WINDOWS:
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _has_shared_libpython(python_exe: str) -> bool:
    # Only Linux needs one: Windows and macOS builds (macOS framework builds
    # report Py_ENABLE_SHARED=0) are bundled by PyInstaller as they are.
    if not sys.platform.startswith("linux"):
        return True
    result = probe_command(
        [python_exe, "-c", "import sysconfig; print(sysconfig.get_config_var('Py_ENABLE_SHARED'))"]
    )
    return result.returncode == 0 and result.stdout.strip() == "1"


def _python_sysconfig_info(python_exe: str) -> dict[str, object]:
    """Ask python_exe for the sysconfig facts PyInstaller depends on."""
    probe = (
        "import json, sys, sysconfig;"
        "print(json.dumps({"
        "'version': '%d.%d.%d' % sys.version_info[:3],"
        "'executable': sys.executable,"
        "'Py_ENABLE_SHARED': sysconfig.get_config_var('Py_ENABLE_SHARED'),"
        "'LIBDIR': sysconfig.get_config_var('LIBDIR'),"
        "'LDLIBRARY': sysconfig.get_config_var('LDLIBRARY'),"
        "}))"
    )
    result = probe_command([python_exe, "-c", probe], timeout=60)
    if result.returncode != 0:
        raise SystemExit(f"error: cannot inspect {python_exe}: {result.stderr.strip()}")
    output = result.stdout
    try:
        return json.loads(output)
    except ValueError:
        raise SystemExit(f"error: unexpected output from {python_exe}: {output!r}") from None


def _distro_hints(commands: dict[str, str]) -> str:
    """Per-distribution install commands, one per line, for error messages."""
    return "\n".join(f"      {distro:<15}{command}" for distro, command in commands.items())


def find_system_library(python_exe: str, status: Status | None = None) -> str:
    """Check PyInstaller's OS prerequisites; return the shared libpython path.

    PyInstaller can only bundle an interpreter built with a shared libpython,
    and on Linux it additionally needs GNU binutils' objdump to read the
    dynamic-library table of every dependency it bundles. This is the fail-fast
    gate for the build: a missing prerequisite stops the installer with install
    instructions instead of a cryptic PyInstaller traceback. Returns "" on
    platforms where no system check applies (Windows/macOS).

    `status` (optional) advances a spinner line through each prerequisite
    check; the red failure texts are shown right before the error is raised.
    """
    if not sys.platform.startswith("linux"):
        return ""

    show_step(status, STEPS["check_libpython"])
    info = _python_sysconfig_info(python_exe)
    version_short = ".".join(str(info.get("version", "?")).split(".")[:2])
    libdir = str(info.get("LIBDIR") or "")
    ldlibrary = str(info.get("LDLIBRARY") or "")
    libpython = os.path.join(libdir, ldlibrary) if libdir and ldlibrary else ""
    problems: list[str] = []

    # Shared libpython: sysconfig must know LIBDIR/LDLIBRARY and the file must
    # actually exist (some pythons report --enable-shared without shipping it).
    libpython_ok = True
    if str(info.get("Py_ENABLE_SHARED")) != "1" or not libpython:
        libpython_ok = False
        problems.append(
            f"Python {info.get('version')} ({info.get('executable')}) was built without a "
            "shared libpython "
            f"(Py_ENABLE_SHARED={info.get('Py_ENABLE_SHARED')!r}, LIBDIR={libdir!r}, "
            f"LDLIBRARY={ldlibrary!r}); PyInstaller can only bundle an interpreter built "
            "with --enable-shared.\n"
            "    Install a python3 built with --enable-shared, e.g.:\n"
            + _distro_hints(
                {
                    "Debian/Ubuntu:": "sudo apt install python3 python3-dev",
                    "Fedora/RHEL:": "sudo dnf install python3 python3-devel",
                    "Arch:": "sudo pacman -S python",
                }
            )
        )
    elif not os.path.isfile(libpython):
        libpython_ok = False
        problems.append(
            f"sysconfig reports a shared libpython that is not installed:\n"
            f"    LIBDIR={libdir!r}\n"
            f"    LDLIBRARY={ldlibrary!r}\n"
            f"    (expected {libpython})\n"
            "    Install the matching runtime, e.g.:\n"
            + _distro_hints(
                {
                    "Debian/Ubuntu:": f"sudo apt install libpython{version_short}-dev",
                    "Fedora/RHEL:": "sudo dnf install python3-libs",
                    "Arch:": "sudo pacman -S python",
                }
            )
        )
    show_step(status, STEPS["libpython_found" if libpython_ok else "libpython_missing"])

    # objdump: PyInstaller parses the dynamic-library table of every dependency.
    show_step(status, STEPS["check_objdump"])
    objdump_ok = shutil.which("objdump") is not None
    if not objdump_ok:
        problems.append(
            "objdump was not found on PATH; PyInstaller needs GNU binutils' objdump to "
            "inspect the shared libraries the binary links against.\n"
            "    Install binutils, e.g.:\n"
            + _distro_hints(
                {
                    "Debian/Ubuntu:": "sudo apt install binutils",
                    "Fedora/RHEL:": "sudo dnf install binutils",
                    "Arch:": "sudo pacman -S binutils",
                }
            )
        )
    show_step(status, STEPS["objdump_found" if objdump_ok else "objdump_missing"])

    if problems:
        raise SystemExit(
            "error: PyInstaller prerequisites are missing, kvist cannot be built:\n\n"
            + "\n\n".join(f"  - {problem}" for problem in problems)
            + "\n\nFix the issues above, then re-run install_cli.py."
        )

    return libpython

def find_base_python() -> str:
    """Pick an interpreter PyInstaller can actually link against.

    Some systems have a python3 earlier on PATH that was built without
    --enable-shared (fine for normal use, but PyInstaller refuses it). Prefer
    sys.executable, but fall back to other interpreters on PATH that do have
    a shared libpython.
    """
    if IS_WINDOWS:
        return sys.executable

    candidates = [sys.executable, "python3", "/usr/bin/python3", "python"]
    seen: set[str] = set()
    for candidate in candidates:
        resolved = shutil.which(candidate) or candidate
        if resolved in seen or not Path(resolved).is_file():
            continue
        seen.add(resolved)
        if _has_shared_libpython(resolved):
            return resolved

    raise SystemExit(
        "error: no Python interpreter with a shared libpython was found (PyInstaller "
        "requires one). Install a python3 built with --enable-shared (e.g. via your "
        "system package manager) and re-run."
    )


def ensure_build_venv(status: Status | None = None) -> Path:
    """Create (or reuse) the dedicated build venv and install its dependencies.

    `status`, when given, advances a spinner line through the Python-environment
    steps; without one (piped output, no rich) the same progress is printed as
    plain lines instead.
    """
    python_path = venv_python(VENV_DIR)
    show_step(status, STEPS["venv_check"])
    if python_path.is_file() and not _has_shared_libpython(str(python_path)):
        show_step(status, STEPS["venv_needed"])
        log(f"{VENV_DIR} was built with an interpreter PyInstaller can't use; recreating")
        shutil.rmtree(VENV_DIR)

    if not python_path.is_file():
        base_python = find_base_python()
        show_step(status, STEPS["venv_needed"])
        log(f"creating build venv at {VENV_DIR} using {base_python}")
        run_logged([base_python, "-m", "venv", str(VENV_DIR)])
    else:
        show_step(status, STEPS["venv_found"])

    # Fail before any pip work if PyInstaller's OS prerequisites are missing
    # (shared libpython + objdump on Linux): find_system_library raises SystemExit
    # with per-distribution install instructions in that case.
    find_system_library(str(python_path), status)

    # the animated line appends its own pulsing ellipsis, so no literal one
    show_step(status, "Installing build dependencies")
    run_logged([str(python_path), "-m", "pip", "install", "--upgrade", "pip"])
    if REQUIREMENTS_FILE.is_file():
        run_logged([str(python_path), "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)])
    run_logged([str(python_path), "-m", "pip", "install", "--upgrade", "pyinstaller"])
    return python_path


def build_terminal_ui(status: Status | None = None) -> bool:
    """Build the Ink terminal UI bundle that kvist.spec packs into the binary.

    The UI is optional — it needs Node.js at build time and again at run time —
    so a missing npm or a failed build only costs the binary this UI (`--frontend
    tui` then falls back to the classic terminal). The step line says so, because
    a binary that quietly lacks it is exactly what this step exists to prevent.
    Returns whether a bundle exists afterwards.
    """
    npm = shutil.which("npm")
    if npm is None:
        if not UI_BUNDLE.is_file():
            show_step(status, STEPS["ui_no_npm"])
        return UI_BUNDLE.is_file()

    show_step(status, STEPS["build_ui"])
    try:
        if not (UI_DIR / "node_modules").is_dir():
            run_logged([npm, "install"], cwd=UI_DIR)
        run_logged([npm, "run", "build"], cwd=UI_DIR)
    except InstallCommandError as error:
        log(str(error))
        show_step(status, STEPS["ui_failed"])
        return False
    return UI_BUNDLE.is_file()


def _build_rust_screen(
    status: Status | None, directory: Path, binary: Path, steps: tuple[str, str, str]
) -> bool:
    """Run ``cargo build --release`` in ``directory``; ``steps`` are the STEPS keys for
    building, no cargo and failed. Returns whether ``binary`` exists afterwards."""
    building, no_cargo, failed = steps
    cargo = find_cargo()
    if cargo is None:
        show_step(status, STEPS[no_cargo])
        return binary.is_file()
    show_step(status, STEPS[building])
    try:
        run_logged([cargo, "build", "--release", "--locked"], cwd=directory)
    except InstallCommandError as error:
        log(str(error))
        show_step(status, STEPS[failed])
        return False
    return binary.is_file()


def build_glass(status: Status | None = None) -> bool:
    """Build Kvist Glass, which kvist.spec packs into the binary.

    Optional like the Ink UI: it needs Rust (``install_rust.py``) at build time,
    and Windows is skipped because its terminals have no kitty graphics. A
    missing cargo or a failed build only costs the binary Glass (``--frontend
    glass`` then falls back to the Ink UI). Returns whether a build exists.
    """
    if IS_WINDOWS:
        return False
    return _build_rust_screen(
        status, GLASS_DIR, GLASS_BINARY, ("build_glass", "glass_no_cargo", "glass_failed")
    )


def build_codex(status: Status | None = None) -> bool:
    """Build the Codex-style interface (``--frontend codex`` and ``codex-full``), which kvist.spec packs.

    Optional like Glass, but built on every system, Windows included: it needs no
    kitty graphics. No Rust or a failed build only costs the binary this interface
    (the launcher then opens the Ink UI). Returns whether a build exists.
    """
    return _build_rust_screen(status, CODEX_DIR, CODEX_BINARY, ("build_codex", "codex_no_cargo", "codex_failed"))


def build_space(status: Status | None = None) -> bool:
    """Build Space (``--frontend space``), which kvist.spec packs.

    Built on every system, Windows included: it is plain text cells. It is also where an
    interface the terminal cannot draw falls back to. No Rust or a failed build only costs
    the binary this interface (the launcher then opens the Ink UI). Returns whether a build exists.
    """
    return _build_rust_screen(status, SPACE_DIR, SPACE_BINARY, ("build_space", "space_no_cargo", "space_failed"))


def build_voice_screen(status: Status | None = None) -> bool:
    """Build the voice screen (``--frontend voice``), which kvist.spec packs into the binary.

    Optional in the same way as Glass: no Rust, a failed build or Windows only costs the
    binary this interface. The ears and the voice are Python programs with their own
    environment (``frontends/voice/README.md``) and are not built here.
    """
    if IS_WINDOWS:
        return False
    return _build_rust_screen(
        status,
        VOICE_SCREEN_DIR,
        VOICE_SCREEN_BINARY,
        ("build_voice", "voice_no_cargo", "voice_failed"),
    )


def build_session_program(status: Status | None = None) -> bool:
    """Build ``kvist-session``, which serves ``--session-op`` and which kvist.spec packs into the binary.

    Optional: without Rust or after a failed build the core serves session operations in
    Python. It builds on every system the core runs on, Windows included. Returns whether
    a build exists.
    """
    return _build_rust_screen(
        status,
        SESSION_PROGRAM_DIR,
        SESSION_PROGRAM_BINARY,
        ("build_session", "session_no_cargo", "session_failed"),
    )


def build_recorder(status: Status | None = None) -> bool:
    """Build ``kvist-rec``, which records the app_screen skill's screen and which kvist.spec packs.

    Linux only, like that screen. Without it everything else works and the skill's ``record``
    tool reports that the recorder is not built. Returns whether a build exists.
    """
    if not sys.platform.startswith("linux"):
        return False
    return _build_rust_screen(
        status, RECORDER_DIR, RECORDER_BINARY, ("build_recorder", "recorder_no_cargo", "recorder_failed")
    )


def find_bun() -> str | None:
    """Same search order as ``kernel.main.find_bun``: this script cannot import the core."""
    for candidate in (
        os.environ.get("KVIST_BUN"),
        str(Path.home() / ".local" / "share" / "kvist" / "bun" / "bun"),
        shutil.which("bun"),
        str(Path.home() / ".bun" / "bin" / "bun"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def build_opencode(status: Status | None = None) -> bool:
    """Compile the OpenCode-style UI (``--frontend opencode``) into one executable that kvist.spec packs.

    Optional like the other interfaces: without Bun or on a failed build the binary lacks
    it and the launcher falls back to the Ink UI. Returns whether the executable exists.
    """
    bun = find_bun()
    if bun is None:
        show_step(status, STEPS["opencode_no_bun"])
        return OPENCODE_BINARY.is_file()
    try:
        if not OPENCODE_PACKAGES.is_dir():
            show_step(status, STEPS["build_opencode"])
            run_logged([bun, "install", "--frozen-lockfile"], cwd=OPENCODE_DIR)
        show_step(status, STEPS["build_opencode_binary"])
        run_logged([bun, "build.ts", str(OPENCODE_BINARY)], cwd=OPENCODE_DIR)
    except InstallCommandError as error:
        log(str(error))
        show_step(status, STEPS["opencode_failed"])
        return False
    return OPENCODE_BINARY.is_file()


def build_binary(status: Status | None = None) -> Path:
    if not SPEC_FILE.is_file():
        raise SystemExit(f"error: spec file not found: {SPEC_FILE}")

    python_path = ensure_build_venv(status)
    build_terminal_ui(status)
    build_glass(status)
    build_codex(status)
    build_space(status)
    build_voice_screen(status)
    build_session_program(status)
    build_recorder(status)
    build_opencode(status)

    show_step(status, STEPS["build_binary"])
    # The same run also leaves the build unpacked, which starts much faster (kvist.spec).
    os.environ[UNPACKED_ENV] = "1"
    run_logged(
        [str(python_path), "-m", "PyInstaller", "--noconfirm", str(SPEC_FILE)],
        cwd=PROJECT_ROOT,
    )

    built = PROJECT_ROOT / "dist" / BINARY_NAME
    if not built.is_file():
        raise SystemExit(f"error: build finished but binary not found at {built}")
    show_step(status, STEPS["build_done"])
    return built


def install_session_program(lib_dir: Path, program: Path | None = None) -> bool:
    """Put ``kvist-session`` beside the installed core; True when one is installed afterwards.

    The copy inside the frozen core is not enough for a frontend: it would have to start the
    whole core to reach it. A copy left by an earlier install belongs to an earlier core, so
    when this build has none it is removed rather than kept next to a core it may not match.
    """
    program = SESSION_PROGRAM_BINARY if program is None else program
    target = lib_dir / SESSION_NAME
    if not program.is_file():
        target.unlink(missing_ok=True)
        return False
    temporary = _new_temporary(lib_dir, f".{SESSION_NAME}.")
    try:
        shutil.copy2(program, temporary)
        make_executable(temporary)
        clear_quarantine(temporary)
        temporary.replace(target)
    except PermissionError as exc:
        raise SystemExit(
            f"error: cannot overwrite {target}. Close every running kvist session and re-run install_cli.py."
        ) from exc
    finally:
        temporary.unlink(missing_ok=True)
    return True


def find_unpacked_build(binary: Path) -> Path | None:
    """The unpacked build made together with ``binary``, or None (Windows, or a single file built some other way).

    The spec writes the folder after the single file, so an older folder is left from another build.
    """
    folder = binary.parent / UNPACKED_NAME
    program = folder / CORE_NAME
    if IS_WINDOWS or not program.is_file() or program.stat().st_mtime < binary.stat().st_mtime:
        return None
    return folder


def is_build_running(folder: Path) -> bool:
    """Whether a Kvist runs from this unpacked build: its core holds a shared lock on its program."""
    import fcntl  # only reached off Windows, which keeps no unpacked builds

    program = folder / CORE_NAME
    if not program.is_file():
        return False
    with program.open("rb") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return False


def install_unpacked_build(lib_dir: Path, folder: Path | None) -> Path | None:
    """Copy the unpacked build to ``<lib>/unpacked-<random>/`` and point ``<lib>/unpacked`` at it; its program, or None.

    A new folder every time: a Kvist still running from the previous one keeps its files, so only
    older folders are removed. Without a build the link goes, so no launcher runs older code.
    """
    link = lib_dir / UNPACKED_LINK
    if folder is None:
        if link.is_symlink():
            link.unlink()
        return None
    previous = os.readlink(link) if link.is_symlink() else None
    lib_dir.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix=f"{UNPACKED_LINK}-", dir=lib_dir))
    shutil.copytree(folder, target, symlinks=True, dirs_exist_ok=True)
    clear_quarantine(target / CORE_NAME)
    temporary = lib_dir / f".{UNPACKED_LINK}-{os.getpid()}"
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target.name)
    try:
        temporary.replace(link)
    finally:
        temporary.unlink(missing_ok=True)
    for old in lib_dir.glob(f"{UNPACKED_LINK}-*"):
        if old.name in (target.name, previous) or old.is_symlink() or not old.is_dir():
            continue
        if is_build_running(old):
            log(f"kept the old build {old}: a Kvist still runs from it")
            continue
        try:
            shutil.rmtree(old)
        except OSError as error:
            log(f"could not remove the old build {old}: {error}")
    return link / CORE_NAME


def find_default_binary() -> Path | None:
    candidate = PROJECT_ROOT / "dist" / BINARY_NAME
    return candidate if candidate.is_file() else None


def is_already_installed(lib_dir: Path) -> bool:
    return (lib_dir / CORE_NAME).is_file()


def _new_temporary(directory: Path, prefix: str) -> Path:
    """A named temp file whose own descriptor is already closed.

    mkstemp hands back an open descriptor; leaving it open keeps the file
    locked on Windows, where os.replace/unlink then fail with WinError 32.
    """
    descriptor, raw_path = tempfile.mkstemp(prefix=prefix, dir=directory)
    os.close(descriptor)
    return Path(raw_path)


def make_executable(path: Path) -> None:
    if IS_WINDOWS:
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def clear_quarantine(path: Path) -> None:
    """Drop the quarantine mark a browser puts on a download.

    Gatekeeper refuses to run a quarantined binary that is not notarized. A binary
    built here or fetched with curl carries no mark, so a failure only means there
    was nothing to drop.
    """
    if IS_MACOS:
        probe_command(["xattr", "-d", "com.apple.quarantine", str(path)], timeout=30)


def install_web_launchers(core_path: Path, bin_dir: Path) -> tuple[Path, Path]:
    """Install the web/controller and remote-bridge launchers idempotently."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    core_literal = str(core_path) if IS_WINDOWS else shlex.quote(str(core_path))
    pairs = (
        (
            bin_dir / WEB_WRAPPER_NAME,
            (WINDOWS_WEB_WRAPPER if IS_WINDOWS else UNIX_WEB_WRAPPER).format(
                core_path=core_literal
            ),
        ),
        (
            bin_dir / BRIDGE_WRAPPER_NAME,
            (WINDOWS_BRIDGE_WRAPPER if IS_WINDOWS else UNIX_BRIDGE_WRAPPER).format(
                core_path=core_literal
            ),
        ),
    )
    installed = []
    for target, text in pairs:
        temporary = _new_temporary(bin_dir, f".{target.name}.")
        try:
            temporary.write_text(
                text.replace("\n", "\r\n") if IS_WINDOWS else text,
                newline="" if IS_WINDOWS else "\n",
            )
            make_executable(temporary)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        installed.append(target)
    return installed[0], installed[1]


def install(binary: Path, lib_dir: Path, bin_dir: Path, status: Status | None = None, program: Path | None = None) -> Path:
    """Put ``binary`` in ``lib_dir`` as the core and write the launcher, which runs ``program`` when given."""
    if not binary.is_file():
        raise SystemExit(f"error: binary not found: {binary}")

    if lib_dir.exists() and not lib_dir.is_dir():
        raise SystemExit(f"error: library path is not a directory: {lib_dir}")
    if bin_dir.exists() and not bin_dir.is_dir():
        raise SystemExit(f"error: binary path is not a directory: {bin_dir}")
    lib_dir.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    core_path = lib_dir / CORE_NAME
    wrapper_path = bin_dir / WRAPPER_NAME
    core_tmp = _new_temporary(lib_dir, f".{CORE_NAME}.")
    wrapper_tmp = _new_temporary(bin_dir, f".{WRAPPER_NAME}.")
    try:
        show_step(status, STEPS["copy_binary"])
        shutil.copy2(binary, core_tmp)
        make_executable(core_tmp)
        clear_quarantine(core_tmp)
        template = WINDOWS_WRAPPER if IS_WINDOWS else UNIX_WRAPPER
        launched = program or core_path
        core_literal = str(launched) if IS_WINDOWS else shlex.quote(str(launched))
        # Not formatted into the Windows wrapper, which has no such field; format ignores an unused one.
        session_literal = shlex.quote(str(lib_dir / SESSION_NAME))
        wrapper_text = template.format(core_path=core_literal, session_path=session_literal)
        show_step(status, STEPS["create_launcher"])
        if IS_WINDOWS:
            wrapper_tmp.write_text(wrapper_text.replace("\n", "\r\n"), newline="")
        else:
            wrapper_tmp.write_text(wrapper_text, newline="\n")
        make_executable(wrapper_tmp)

        core_backup = core_path.with_name(f".{core_path.name}.old")
        wrapper_backup = wrapper_path.with_name(f".{wrapper_path.name}.old")
        for backup in (core_backup, wrapper_backup):
            if backup.exists():
                backup.unlink()
        try:
            if core_path.exists():
                core_path.replace(core_backup)
            if wrapper_path.exists():
                wrapper_path.replace(wrapper_backup)
            core_tmp.replace(core_path)
            wrapper_tmp.replace(wrapper_path)
        except BaseException:
            if core_path.exists():
                core_path.unlink()
            if wrapper_path.exists():
                wrapper_path.unlink()
            if core_backup.exists():
                core_backup.replace(core_path)
            if wrapper_backup.exists():
                wrapper_backup.replace(wrapper_path)
            raise
        finally:
            for backup in (core_backup, wrapper_backup):
                if backup.exists():
                    backup.unlink()
    except PermissionError as exc:
        raise SystemExit(
            f"error: cannot overwrite {core_path}. Close every running kvist "
            "session and re-run install_cli.py."
        ) from exc
    finally:
        for temporary in (core_tmp, wrapper_tmp):
            if temporary.exists():
                temporary.unlink()

    install_web_launchers(core_path, bin_dir)
    return wrapper_path


def path_contains(bin_dir: Path) -> bool:
    entries = os.environ.get("PATH", "").split(os.pathsep)
    target = os.path.normcase(os.path.normpath(str(bin_dir)))
    return any(os.path.normcase(os.path.normpath(e)) == target for e in entries if e)


def path_hint(bin_dir: Path) -> str:
    """The command that puts bin_dir on PATH for the user's login shell."""
    shell = Path(os.environ.get("SHELL", "")).name
    if shell == "fish":
        return f"fish_add_path {bin_dir}"
    export = f'export PATH="{bin_dir}:$PATH"'
    # Terminal.app starts login shells, which read .bash_profile and not .bashrc.
    rc_files = {"zsh": "~/.zshrc", "bash": "~/.bash_profile" if IS_MACOS else "~/.bashrc"}
    rc_file = rc_files.get(shell)
    return f"echo {shlex.quote(export)} >> {rc_file}" if rc_file else export


def add_to_user_path_windows(bin_dir: Path) -> bool:
    """Append bin_dir to the persistent per-user PATH via the registry.

    `setx` truncates PATH at 1024 chars and would mangle a real user's PATH, so
    edit HKCU\\Environment directly, then broadcast the change so newly started
    shells inherit it. Returns True once the entry is present.
    """
    import winreg

    target = os.path.normcase(os.path.normpath(str(bin_dir)))
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
        ) as key:
            try:
                current, value_type = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                current, value_type = "", winreg.REG_EXPAND_SZ
            entries = [e for e in str(current).split(os.pathsep) if e]
            if any(os.path.normcase(os.path.normpath(e)) == target for e in entries):
                return True
            entries.append(str(bin_dir))
            winreg.SetValueEx(
                key, "Path", 0, value_type or winreg.REG_EXPAND_SZ, os.pathsep.join(entries)
            )
    except OSError:
        return False

    _broadcast_environment_change()
    return True


def _broadcast_environment_change() -> None:
    import ctypes

    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(ctypes.c_ulong())
        )
    except (OSError, AttributeError):
        # The PATH entry is already written; a missed broadcast only means
        # already-open programs keep the old environment until relaunch.
        pass


def _hold_step(status: Status, text: str, seconds: int = 8) -> None:
    """Keep `text` on the status line before the install proceeds.

    Used for warnings the user should be able to read and act on (e.g. macOS
    is untested): the line counts down once per second, any keypress on a real
    terminal skips the wait, and Ctrl+C aborts the install via the handler in
    main(). termios/tty are POSIX-only, which is fine: macOS is the only
    caller.
    """
    import select
    import termios
    import tty

    deadline = time.monotonic() + seconds
    fd = sys.stdin.fileno()
    interactive = sys.stdin.isatty()
    # One-keypress input mode (same as tty.setcbreak), with TCSADRAIN instead
    # of setcbreak's default TCSAFLUSH so keys typed before the wait started
    # are still delivered rather than flushed. Original mode is restored in
    # the finally below.
    old_mode = termios.tcgetattr(fd) if interactive else None
    if interactive:
        _ = tty.setcbreak(fd, termios.TCSADRAIN)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            status.update(
                f"{text} — continuing in {math.ceil(remaining)}s "
                "— any key to skip, Ctrl+C to abort"
            )
            wait = min(1.0, remaining)
            if interactive:
                if select.select([sys.stdin], [], [], wait)[0]:
                    _ = sys.stdin.read(1)  # consume the key, proceed right away
                    return
            else:
                time.sleep(wait)
    finally:
        if old_mode is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_mode)


def _install_cli(args: argparse.Namespace, status: Status | None = None) -> Path:
    """Resolve (or build) the binary, install it, and return the launcher path.

    Every phase advances `status` (the run's single spinner line) when one is
    given; without one, progress is reported with plain prints instead.
    """
    if show_detected_os(status) == "macos" and status is not None:
        # Hold the yellow untested-platform warning on screen; see _hold_step.
        _hold_step(status, OS_STEPS["macos"])

    binary = args.binary
    if binary is None:
        show_step(status, STEPS["bin_check"])
        # A leftover dist/ binary is only trustworthy on a first install. Once
        # kvist is already installed, re-running install_cli.py means "update", so a
        # stale dist/ artifact must be rebuilt rather than reused.
        reinstalling = is_already_installed(args.lib_dir)
        if args.rebuild:
            binary = build_binary(status)
        elif reinstalling and find_default_binary() is not None:
            if status is None:
                print(f"kvist is already installed and a {BINARY_NAME} exists in dist/; rebuilding it ...")
            binary = build_binary(status)
        else:
            binary = find_default_binary()
            if binary is None:
                if status is None:
                    print(f"No {BINARY_NAME} found in dist/, building it ...")
                binary = build_binary(status)

    program = install_unpacked_build(args.lib_dir, find_unpacked_build(binary.resolve()))
    wrapper_path = install(binary.resolve(), args.lib_dir, args.bin_dir, status=status, program=program)
    install_session_program(args.lib_dir)
    show_step(status, STEPS["done"])
    hold_last_step()
    return wrapper_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "binary",
        nargs="?",
        type=Path,
        help=f"Path to a prebuilt {BINARY_NAME}. If omitted and none is found, it gets built.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Build a fresh binary even if one is already found in dist/.",
    )
    parser.add_argument(
        "--lib-dir",
        type=Path,
        default=DEFAULT_LIB_DIR,
        help=f"Where to store the actual binary (default: {DEFAULT_LIB_DIR}).",
    )
    parser.add_argument(
        "--bin-dir",
        type=Path,
        default=DEFAULT_BIN_DIR,
        help=f"Where to place the `kvist` launcher (default: {DEFAULT_BIN_DIR}).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show the full output of pip and PyInstaller instead of a spinner.",
    )
    args = parser.parse_args()

    # Quiet unless asked otherwise: every command's output goes to the log and
    # a single spinner names the step. spinner() yields None when there is
    # nobody to show it to (verbose, no rich, no terminal), and every step
    # falls back to a plain print on None.
    if not args.verbose:
        begin_quiet_mode(LOG_FILE)
    try:
        with spinner(STEPS["starting"]) as status:
            wrapper_path = _install_cli(args, status)
    except InstallCommandError as exc:
        # Reported out here on purpose: leaving the `with` above already
        # stopped the spinner and erased its line, so this cannot print over it.
        report_command_failure(exc)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        # Ctrl+C during any step (most useful while a warning is held on
        # screen) aborts cleanly instead of ending in a raw traceback.
        print("Installation cancelled.", file=sys.stderr)
        raise SystemExit(130) from None
    finally:
        close_log()

    print(f"Installed core binary to {args.lib_dir / CORE_NAME}")
    print(f"Installed launcher to {wrapper_path}")

    if not path_contains(args.bin_dir):
        if IS_WINDOWS and add_to_user_path_windows(args.bin_dir):
            print(
                f"\nAdded {args.bin_dir} to your user PATH. Open a new terminal, "
                "then run `kvist` in any directory to start the agent there."
            )
        elif IS_WINDOWS:
            print(
                f"\nWarning: could not update PATH automatically. Add {args.bin_dir} "
                "yourself, e.g. in PowerShell:\n"
                '  [Environment]::SetEnvironmentVariable("Path", '
                '[Environment]::GetEnvironmentVariable("Path", "User") + '
                f'";{args.bin_dir}", "User")\n'
                "  (then restart your terminal)"
            )
        else:
            print(
                f"\nWarning: {args.bin_dir} is not on your PATH. Add it, e.g.:\n"
                f"  {path_hint(args.bin_dir)}\n"
                "  (then open a new terminal)"
            )
    else:
        print("\nDone. Run `kvist` in any directory to start the agent there.")


if __name__ == "__main__":
    sys.exit(main())
