# -*- coding: utf-8 -*-
"""Where Kvist finds the programs it starts on the host by itself (git, node, ffmpeg, ...).

The sandbox can write a workspace, and an activated project venv puts ``<workspace>/.venv/bin``
first on the inherited PATH: a bare name would start outside the sandbox whatever a sandboxed
command left there. Imported before the core by the native fast paths, so it stays light.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

_workspaces: set[Path] = set()


def user_home() -> Path | None:
    """The account's real home directory, not whatever $HOME says."""
    if hasattr(os, "geteuid"):
        try:
            import pwd

            return Path(pwd.getpwuid(os.geteuid()).pw_dir).resolve(strict=True)
        except (KeyError, OSError):
            pass
    try:
        return Path.home().resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def protect_workspace(workspace: Path) -> None:
    """Remember a folder sandboxed commands write; no host program is taken from it from now on."""
    _workspaces.add(Path(workspace).resolve())


def keep_platform_from_starting_programs() -> None:
    """Keep ``platform.platform()`` from starting ``uname -p`` and ``file``, both found through PATH.

    The provider SDKs call it for their request headers. ``file`` only runs off Linux and Windows
    (macOS, the BSDs) and nothing here depends on either answer. A Python whose ``platform`` has no
    such names is left as it is.
    """
    facts = platform.uname()
    if hasattr(facts, "__dict__"):
        vars(facts).setdefault("processor", "")  # where ``platform`` caches it
    if hasattr(platform, "_syscmd_file"):
        platform._syscmd_file = lambda target, default="": default


def host_search_path(workspace: str | Path | None = None) -> str:
    """The inherited PATH without the folders that lie inside a workspace.

    Without any known workspace the current folder is taken for one, as ``kvist`` started
    in a project does.
    """
    search = os.environ.get("PATH", os.defpath)
    roots = _closed_roots(workspace)
    if not roots:
        return search
    return os.pathsep.join(entry for entry in search.split(os.pathsep) if _is_open_folder(entry, roots))


def host_program(name: str, workspace: str | Path | None = None) -> str | None:
    """``shutil.which`` for a program Kvist runs on the host, never answering with a workspace file."""
    roots = _closed_roots(workspace)
    found = shutil.which(name)
    if found is None or not roots or _is_outside(found, roots):
        return found
    for folder in host_search_path(workspace).split(os.pathsep):
        found = shutil.which(os.path.join(folder, name)) if folder else None
        if found and _is_outside(found, roots):
            return found
    return None


def host_environment() -> dict[str, str]:
    """The environment for a graphical program of the person: without the libraries a frozen Kvist brought along."""
    env = dict(os.environ)
    if not getattr(sys, "frozen", False):
        return env
    # Nested cores can inherit another PyInstaller build in the original path.
    original = env.pop("LD_LIBRARY_PATH_ORIG", "")
    paths = [path for path in original.split(os.pathsep)
             if path and Path(path).name != "_internal" and not Path(path).name.startswith("_MEI")]
    if paths:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def _is_outside(program: str, roots: set[Path]) -> bool:
    return _is_open_folder(os.path.dirname(program), roots) and not _inside(Path(program).resolve(), roots)


def _closed_roots(workspace: str | Path | None) -> set[Path]:
    roots = set(_workspaces)
    if workspace:
        roots.add(Path(workspace).expanduser().resolve())
    if not roots:
        roots.add(Path.cwd().resolve())
    home = user_home()
    # A workspace that holds the home folder holds the account's own programs too.
    return {root for root in roots if home is None or not home.is_relative_to(root)}


def _is_open_folder(entry: str, roots: set[Path]) -> bool:
    folder = Path(entry)
    # A relative entry is read against the current folder, which is the project.
    return (
        folder.is_absolute()
        and not _inside(Path(os.path.abspath(folder)), roots)
        and not _inside(folder.resolve(), roots)
    )


def _inside(path: Path, roots: set[Path]) -> bool:
    return path in roots or any(parent in roots for parent in path.parents)
