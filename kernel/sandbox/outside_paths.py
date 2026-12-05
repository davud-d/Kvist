# -*- coding: utf-8 -*-
"""Paths outside the workspace that a sandboxed command may be given.

The sandbox shows a command the workspace and the system runtime. A path beyond
them is not refused outright: the classifier or the person is asked about it,
and once allowed it is bound into the sandbox for that one run. ``home`` is the
same grant for the whole home directory, with the well-known credential stores
in it hidden, because walking a home tree for every secret takes most of a minute.
"""
from __future__ import annotations

from pathlib import Path

from kernel.sandbox.sandbox import RUNTIME_MOUNT_ROOTS, user_home
from kernel.sandbox.secret_paths import _SECRET_BASENAMES, _SECRET_DIR_NAMES

# Read-only system trees every sandboxed command already sees.
_VISIBLE_ROOTS = tuple(Path(root) for root in RUNTIME_MOUNT_ROOTS)
_VISIBLE_FILES = frozenset({"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr"})

# Where logins and keys live in a home besides the names secret_paths already knows.
_HOME_CREDENTIAL_STORES = (
    ".config/gh", ".docker", ".local/share/keyrings", ".password-store", ".gnupg",
    ".mozilla", ".config/google-chrome", ".config/chromium", ".config/BraveSoftware",
)


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def visible_in_sandbox(path: Path, home_granted: bool) -> bool:
    """Whether a sandboxed command already sees ``path`` without a grant."""
    if str(path) in _VISIBLE_FILES or any(_is_within(path, root) for root in _VISIBLE_ROOTS):
        return True
    home = user_home()
    return home_granted and home is not None and _is_within(path, home)


def grant_target(path: Path) -> Path | None:
    """What to bind for ``path``: itself, or for a file still to be made, the folder it goes in.

    None when neither exists: such a token names nothing a command could reach
    (a sed address like ``/start/,/end/p`` is one), so there is nothing to ask about.
    """
    if path.exists():
        return path
    parent = path.parent
    return parent if parent != path and parent.is_dir() else None


def grant_problem(target: Path, kvist_config: Path) -> str:
    """Why ``target`` can never be granted, or "" when the person may decide."""
    if target == Path(target.anchor):
        return "the whole filesystem cannot be granted"
    if _is_within(kvist_config, target) or _is_within(target, kvist_config):
        return "it holds Kvist's own settings and keys"
    home = user_home()
    if home is not None and _is_within(home, target):
        return 'it holds the whole home folder; run with "home": true instead'
    return ""


def covered(target: Path, granted: frozenset[Path]) -> bool:
    return any(_is_within(target, root) for root in granted)


def home_credential_masks(home: Path, kvist_config: Path) -> tuple[list[Path], list[Path]]:
    """(files, dirs) of a home that stay hidden when the command is given the home."""
    files: list[Path] = []
    dirs: list[Path] = [kvist_config] if kvist_config.is_dir() else []
    for name in sorted(_SECRET_DIR_NAMES) + list(_HOME_CREDENTIAL_STORES):
        candidate = home / name
        # Bubblewrap cannot mount over a symlink, so the folder it points to is hidden.
        if candidate.is_dir():
            dirs.append(candidate.resolve())
    for name in sorted(_SECRET_BASENAMES):
        candidate = home / name
        if candidate.is_file():
            files.append(candidate.resolve())
    return files, list(dict.fromkeys(dirs))


def kvist_config_dir() -> Path:
    """The folder of Kvist's own config: keys, skill grants. Never shown to a command."""
    # Imported here: kernel.config imports the sandbox package.
    from kernel.config.user_config import get_user_config_path

    return get_user_config_path().parent.resolve()
