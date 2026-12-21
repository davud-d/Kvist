# -*- coding: utf-8 -*-
"""Keep the text of secret and closed files out of the patches Git prints.

Inside the sandbox such a file reads as Kvist's mask, so ``git diff`` shows its whole committed text as
removed lines, and ``git show`` or ``git log -p`` print it from history. What is printed is filtered here.
A blob shown by its object id (``git show <id>``) carries no path and cannot be told apart.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored
from kernel.sandbox.secret_paths import is_secret_path

HIDDEN_LINE = "[hidden by Kvist: a secret or closed file / скрыто Kvist: секретный или закрытый файл]\n"

# The subcommands that can print file contents as a patch ("status" does with -vv).
_PATCH_COMMANDS = re.compile(
    r"(?<![\w-])(?:diff|diff-index|diff-tree|diff-files|show|log|stash|status|reflog|whatchanged|"
    r"format-patch|range-diff)(?![\w-])"
)
_GIT_WORD = re.compile(r"(?<![\w.-])git(?:\.exe)?(?![\w.-])", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HEADER = re.compile(r"^(?:[|*][|*\\/_ ]*)?diff --(git|cc|combined) (.+)$")
# With --graph a line may start with spaces only, which in a plain diff would be a context line.
_GRAPH_HEADER = re.compile(r"^[|*\\/_ ]*diff --(git|cc|combined) (.+)$")
_GRAPH_PREFIX = re.compile(r"^(?:[|*\\/_] ?)+")
_COMMIT = re.compile(r"^(?:commit )?[0-9a-f]{7,64}(?: |$)")
_BODY = (
    " ", "+", "-", "\\", "@@", "index ", "new file", "deleted file", "old mode", "new mode", "mode ",
    "similarity ", "dissimilarity ", "rename ", "copy ", "Binary files ",
)
# Under these a line of a patch need not start with a diff marker.
_LOOSE_OPTIONS = ("--word-diff", "--color-words", "--output-indicator")
_QUOTED = re.compile(r'"((?:\\.|[^"\\])*)"')
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_ESCAPED = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}


def patch_redactor(
    command: list[str], work_dir: Path, workspace: Path, targets: tuple[list[Path], list[Path]]
) -> Callable[[str], str] | None:
    """The filter for this command's output, or None when the command prints no Git patch.

    ``targets`` is the sandbox's own mask, which also holds other names of a secret file.
    """
    line = " ".join(command)
    if not (_GIT_WORD.search(line) and _PATCH_COMMANDS.search(line)):
        return None
    words = line.split()
    # Paths in a patch are relative to the repository root, which is the working folder or above it.
    bases = (work_dir, *work_dir.parents)
    files, dirs = set(targets[0]), targets[1]
    prefixes = [word.split("=", 1)[1] for word in words if word.startswith(("--src-prefix=", "--dst-prefix="))]
    line_prefix = next((word.split("=", 1)[1] for word in words if word.startswith("--line-prefix=")), "")

    def protected_name(name: str) -> bool:
        if is_secret_path(Path(name)):
            return True
        for base in bases:
            path = Path(os.path.normpath(base / name))
            if path in files or any(path.is_relative_to(folder) for folder in dirs):
                return True
            try:
                if is_ignored(workspace, path):
                    return True
            except IgnoreFileError:
                return True
        return False

    def protected(kind: str, rest: str) -> bool:
        return any(protected_name(name) for name in _header_paths(kind, rest, prefixes))

    graph = "--graph" in words
    loose = any(word.startswith(_LOOSE_OPTIONS) for word in words)
    return lambda text: _hide(text, protected, graph=graph, loose=loose, line_prefix=line_prefix)


def _unquote(text: str) -> str:
    """The path inside Git's C-style quotes, which spell non-ASCII bytes in octal."""

    def byte(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        return bytes([int(code, 8) & 0xFF]) if len(code) == 3 else _ESCAPED.get(code, code)

    return _ESCAPE.sub(byte, text.encode("utf-8")).decode("utf-8", errors="replace")


def _header_paths(kind: str, rest: str, prefixes: list[str]) -> set[str]:
    """Every path the header may name: unquoted names with spaces have no certain split."""
    names = {_unquote(quoted) for quoted in _QUOTED.findall(rest)}
    bare = _QUOTED.sub("", rest).strip()
    names.add(bare)
    if kind != "git":
        return names - {""}
    for index, char in enumerate(bare):
        if char == " ":
            names.update((bare[:index], bare[index + 1:]))
    # Drop the side prefix (a/, b/, i/, w/ ...); --no-prefix leaves none, so both forms are tried.
    stripped = {name.split("/", 1)[1] for name in names if "/" in name}
    stripped.update(name[len(prefix):] for name in names for prefix in prefixes if name.startswith(prefix))
    return (names | stripped) - {""}


def _hide(
    text: str, protected: Callable[[str, str], bool], *, graph: bool, loose: bool, line_prefix: str
) -> str:
    """``text`` with the body of every protected file's section replaced by ``HIDDEN_LINE``."""
    header_re = _GRAPH_HEADER if graph else _HEADER
    kept: list[str] = []
    hiding = False
    binary = False
    blank: list[str] = []  # Empty lines inside a hidden section: kept only if the section ends after them.
    for line in text.splitlines(keepends=True):
        bare = _ANSI.sub("", line).rstrip("\r\n").removeprefix(line_prefix)
        header = header_re.match(bare)
        if header is not None:
            kept += blank
            blank = []
            binary = False
            hiding = protected(header.group(1), header.group(2))
            kept.append(line)
            if hiding:
                kept.append(HIDDEN_LINE)
            continue
        if not hiding:
            kept.append(line)
            continue
        body = _GRAPH_PREFIX.sub("", bare) if graph else bare
        if not body:
            blank.append(line)
            continue
        binary = binary or body == "GIT binary patch"
        if _COMMIT.match(body) or not (loose or binary or body.startswith(_BODY) or body == "GIT binary patch"):
            kept += blank
            kept.append(line)
            hiding = False
        blank = []
    return "".join(kept)
