# -*- coding: utf-8 -*-
"""The person's own list of files Kvist must not touch: ``KVIST-IGNORE.md`` in the workspace root.

Every line names one file or folder, relative to the workspace. A listed file is closed to reading,
changing, deleting and listing, a listed folder is closed with everything inside it, and the list file
itself is closed too: if the agent could rewrite it, the list would bind nothing.

The file is Markdown so the person can explain why: a heading (``#``), a ``<!--`` comment and a blank line
are skipped, a bullet marker and backticks around a path are dropped. Any other line is read as a path,
so a prose sentence is harmless: it names nothing that exists.

Three layers use this module, the same way they use ``secret_paths``: the file tools (``executor.py``),
the argv check of the terminal, and the OS mask of the sandbox (``secret_paths.enumerate_secret_targets``).
"""
from __future__ import annotations

import os
import posixpath
import stat
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

IGNORE_FILE_NAME = "KVIST-IGNORE.md"


class IgnoreFileError(ValueError):
    """The list file exists and cannot be read, so what it closes is unknown: callers fail closed."""


DENIED_MESSAGE = (
    "Access denied: the person closed this path to Kvist in {name}. This is a final denial, not a "
    "transient error: do not retry the path or a variant of it, and do not look for another way to "
    "reach it. If the task needs it, say so in your report and let the person decide."
).format(name=IGNORE_FILE_NAME)


@dataclass(slots=True, frozen=True)
class IgnoreList:
    """What the file closes: workspace-relative POSIX paths as written, and the inodes of the listed files."""

    paths: tuple[str, ...]
    inodes: frozenset[tuple[int, int]]
    # Folded once: every name in a patch is checked against the list, and folding a long one each time took
    # longer than the patch itself.
    _folded: frozenset[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_folded", frozenset(fold_path(path) for path in self.paths))

    def folded(self) -> frozenset[str]:
        return self._folded


def fold_path(path: str) -> str:
    """The form names are compared in: a file from macOS may store "й" as two code points, the list as one."""
    return unicodedata.normalize("NFC", path).casefold()


# One entry per workspace, valid while the file's mtime, size and inode stay the same.
_cache: dict[Path, tuple[tuple[int, int, int], IgnoreList]] = {}


def _entry_path(line: str) -> str | None:
    """The workspace-relative path a line names, or None for a line that names nothing usable."""
    text = line.strip()
    if not text or text.startswith(("#", "<!--")):
        return None
    if text[:2] in ("- ", "* ", "+ "):
        text = text[2:].strip()
    text = text.strip("`").strip().replace("\\", "/")
    if not text or "\x00" in text or text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        return None
    normal = posixpath.normpath(text)
    # Outside the workspace nothing is bound into the sandbox, so there is nothing to close.
    if normal in (".", "..") or normal.startswith("../"):
        return None
    return normal


def _listed_inodes(workspace: Path, paths: list[str]) -> frozenset[tuple[int, int]]:
    inodes: set[tuple[int, int]] = set()
    for rel in paths:
        try:
            info = os.lstat(workspace / rel)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            inodes.add((info.st_dev, info.st_ino))
    return frozenset(inodes)


def load_ignore_list(workspace: Path) -> IgnoreList:
    """The list for ``workspace``; the list file's own name is always in it, even when the file is absent.

    Raises ``IgnoreFileError`` when the file exists and cannot be read: the callers fail closed,
    because an unknown list would silently open what the person closed.
    """
    path = workspace / IGNORE_FILE_NAME
    try:
        info = os.stat(path)
    except FileNotFoundError as error:
        # A link to nowhere is a list that exists and cannot be read.
        if os.path.lexists(path):
            raise IgnoreFileError(f"Cannot read {IGNORE_FILE_NAME}: its list of closed files is unknown") from error
        return IgnoreList((IGNORE_FILE_NAME,), _listed_inodes(workspace, [IGNORE_FILE_NAME]))
    except OSError as error:
        raise IgnoreFileError(f"Cannot read {IGNORE_FILE_NAME}: its list of closed files is unknown") from error
    stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
    cached = _cache.get(workspace)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise IgnoreFileError(f"Cannot read {IGNORE_FILE_NAME}: its list of closed files is unknown") from error
    listed = [IGNORE_FILE_NAME]
    for line in text.splitlines():
        entry = _entry_path(line)
        if entry is not None and entry not in listed:
            listed.append(entry)
    result = IgnoreList(tuple(listed), _listed_inodes(workspace, listed))
    _cache[workspace] = (stamp, result)
    return result


def _relative_parts(workspace: Path, path: str | Path) -> str | None:
    """``path`` below the workspace as a normalised POSIX string, or None when it is not below it."""
    if isinstance(path, Path):
        try:
            text = path.relative_to(workspace).as_posix()
        except ValueError:
            return None
    else:
        text = path.replace("\\", "/").strip()
        if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
            try:
                text = Path(text).relative_to(workspace).as_posix()
            except ValueError:
                return None
    normal = posixpath.normpath(text)
    if normal == ".." or normal.startswith("../"):
        return None
    return normal


def covers(listed_folded: frozenset[str], rel: str) -> bool:
    """True when ``rel`` (workspace-relative, POSIX) is a listed path or lies inside a listed folder."""
    folded = fold_path(rel)
    if folded in listed_folded:
        return True
    parts = folded.split("/")
    return any("/".join(parts[:count]) in listed_folded for count in range(1, len(parts)))


def is_ignored(workspace: Path, path: str | Path) -> bool:
    """True when the list closes ``path``: by its name, by a listed folder above it, or by a listed file's inode.

    Case is folded because the person's file system may be case-insensitive. The inode test catches a
    hardlink of a listed file under another name; only a file with several names needs it.
    """
    rel = _relative_parts(workspace, path)
    if rel is None:
        return False
    listing = load_ignore_list(workspace)
    if covers(listing.folded(), rel):
        return True
    if not listing.inodes:
        return False
    try:
        info = os.lstat(workspace / rel)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and (info.st_dev, info.st_ino) in listing.inodes


def is_list_file(workspace: Path, path: str | Path) -> bool:
    """True when ``path`` names the list file itself, spelled exactly and not through a symlink.

    The one path the file tools may still add to: appending only closes more, and a list that does not
    exist yet may be created. A case variant or a symlinked list stays an ordinary closed path.
    """
    return _relative_parts(workspace, path) == IGNORE_FILE_NAME and not (workspace / IGNORE_FILE_NAME).is_symlink()


def has_ignore_file(workspace: Path) -> bool:
    """True when the workspace has the list file, so the sandbox mask has a list to apply."""
    try:
        os.lstat(workspace / IGNORE_FILE_NAME)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True
