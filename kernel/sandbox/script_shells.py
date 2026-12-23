# -*- coding: utf-8 -*-
"""Which shell runs the agent's scripts on this computer.

Linux, macOS, BSD: zsh, else bash, else sh, from the system's own folders. Windows: MSYS2 when it is installed (the
same three names inside it), else PowerShell. cmd runs no scripts: it keeps the few built-ins it always had.
"""
from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from kernel.sandbox.powershell_reader import needs_powershell
from kernel.sandbox.script_commands import needs_shell
from kernel.sandbox.terminal_env import system_exec_path
from kernel.sandbox.terminal_rules import CHAIN_OPERATORS, POWERSHELLS, SCRIPT_SHELLS

_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
# Both are in every MSYS2 folder and not in Git for Windows, which brings a cut-down copy.
_MSYS2_FILES = ("msys2_shell.cmd", "usr/bin/msys-2.0.dll")


@dataclass(frozen=True, slots=True)
class ScriptShell:
    name: str  # argv[0] of a script: zsh, bash, sh, pwsh or powershell
    folder: Path  # where its program is
    msys2: Path | None = None  # the root of the MSYS2 it belongs to

    def argv(self, text: str) -> list[str]:
        return [self.name, "-Command" if self.name in POWERSHELLS else "-c", text]

    def label(self) -> str:
        """How the model is told about it."""
        if self.msys2 is not None:
            return f"{self.name} (MSYS2: Unix paths and tools, C:\\ is /c)"
        return self.name

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        """``env`` with what the shell itself needs to start on Windows."""
        if os.name != "nt":
            return env
        # PowerShell does not start without SystemRoot.
        added = {name: os.environ[name] for name in ("SystemRoot", "windir") if name in os.environ}
        if self.msys2 is not None:
            folders = [self.msys2 / part for part in ("ucrt64/bin", "mingw64/bin", "usr/bin")]
            present = [str(folder) for folder in folders if folder.is_dir()]
            added |= {"PATH": os.pathsep.join([*present, env["PATH"]]), "MSYSTEM": "UCRT64"}
        return {**env, **added}


@functools.lru_cache(maxsize=1)
def script_shell() -> ScriptShell | None:
    """None where there is none: such a computer runs plain commands only."""
    if os.name != "nt":
        return _first_of(SCRIPT_SHELLS, system_exec_path())
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
    return windows_shell(_msys2_roots(), os.pathsep.join([system_exec_path(), str(system)]))


def windows_shell(msys2_roots: Iterable[Path], system_path: str) -> ScriptShell | None:
    for root in msys2_roots:
        if all((root / name).is_file() for name in _MSYS2_FILES):
            found = _first_of(SCRIPT_SHELLS, str(root / "usr" / "bin"), msys2=root)
            if found is not None:
                return found
    return _first_of(POWERSHELLS, system_path)


def is_script_line(line: str, shell: ScriptShell) -> bool:
    """Whether a command line the model wrote is run by ``shell`` whole, not as programs with their arguments."""
    if shell.name in POWERSHELLS:
        return needs_powershell(line)
    # The sh that joins plain commands is the system's own, and Windows has none.
    return needs_shell(line) or os.name == "nt" and any(operator in line for operator in CHAIN_OPERATORS)


def _first_of(names: tuple[str, ...], path: str, msys2: Path | None = None) -> ScriptShell | None:
    for name in names:
        found = shutil.which(name, path=path)
        if found:
            return ScriptShell(name, Path(found).parent, msys2)
    return None


def _msys2_roots() -> Iterator[Path]:
    yield from _installed_msys2()
    drive = os.environ.get("SystemDrive", "C:")
    yield from (Path(f"{drive}\\msys64"), Path(f"{drive}\\tools\\msys64"))
    home = os.environ.get("USERPROFILE")
    if home:
        yield Path(home) / "scoop" / "apps" / "msys2" / "current"


def _installed_msys2() -> Iterator[Path]:
    """Where its installer says it put it."""
    import winreg

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, _UNINSTALL_KEY) as programs:
                names = [winreg.EnumKey(programs, index) for index in range(winreg.QueryInfoKey(programs)[0])]
        except OSError:
            continue
        for name in names:
            try:
                with winreg.OpenKey(hive, f"{_UNINSTALL_KEY}\\{name}") as program:
                    if str(winreg.QueryValueEx(program, "DisplayName")[0]).startswith("MSYS2"):
                        yield Path(str(winreg.QueryValueEx(program, "InstallLocation")[0]))
            except OSError:
                continue
