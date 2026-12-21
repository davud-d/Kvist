#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kvide commit-message generator backed by ``kvist-core --commit-message``.

kvide runs this script as a generator (see kvide's docs/generators.md): it
reads ``{"version", "files", "diff"}`` on stdin and prints the message, or a
JSON error envelope on failure. The model call, the provider choice and the
protected-path filter all stay in Kvist; this file only translates between the
two payloads, so it uses the standard library alone.

    python kvist_generator.py --core ~/.local/share/kvist/kvist-core
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAX_RECENT_SUBJECTS = 15
_DIFF_HEADER_RE = re.compile(r"^diff --git a/.+? b/(?P<path>.+)$")
_NEW_FILE_PREFIX = "New file: "


def fail(code: str, message: str) -> None:
    print(json.dumps({"error": {"code": code, "message": message}}))
    sys.exit(1)


def split_diff(diff: str, files: list[str]) -> list[dict[str, str]]:
    """Cut kvide's diff into one patch per file.

    kvide appends ``New file: <path>`` blocks for untracked files after the
    ``git diff`` output, so both kinds of section header start a new patch.
    """
    patches: list[dict[str, str]] = []
    path: str | None = None
    lines: list[str] = []

    def close() -> None:
        if path is not None:
            patches.append({"path": path, "patch": "\n".join(lines)})

    for line in diff.splitlines():
        header = _DIFF_HEADER_RE.match(line)
        if header is not None:
            close()
            path, lines = header.group("path"), [line]
        elif line.startswith(_NEW_FILE_PREFIX) and line[len(_NEW_FILE_PREFIX):] in files:
            close()
            path, lines = line[len(_NEW_FILE_PREFIX):], [line]
        elif path is not None:
            lines.append(line)
    close()
    return patches


def _git_outside(folder: Path) -> tuple[str | None, str]:
    """git from a PATH without the opened folder's own directories (an activated project venv stands first there),
    and that PATH."""
    root = folder.resolve()
    # A folder that holds the home folder holds the account's own programs, not a project's: PATH stays whole then.
    whole_account = Path.home().resolve().is_relative_to(root)

    def outside(path: str) -> bool:
        return whole_account or not Path(path).resolve().is_relative_to(root)

    listed = os.environ.get("PATH", "").split(os.pathsep)
    if os.name == "nt":  # Windows allows an entry written in quotes
        listed = [entry.removeprefix('"').removesuffix('"') for entry in listed]
    entries = [entry for entry in listed if os.path.isabs(entry) and outside(entry)]
    search_path = os.pathsep.join(entries)
    names = ("git.exe",) if os.name == "nt" else ("git",)
    found = (os.path.join(entry, name) for entry in entries for name in names)
    git = next((path for path in found if shutil.which(path) and outside(path)), None)
    return git, search_path


def recent_subjects() -> list[str]:
    git, search_path = _git_outside(Path.cwd())
    if git is None:
        return []
    try:
        result = subprocess.run(
            # The repository's own config may come from anywhere and can name programs for git to run.
            [
                git, "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
                "-c", "log.showSignature=false", "--no-pager", "log", f"-{MAX_RECENT_SUBJECTS}", "--format=%s",
            ],
            env={**os.environ, "PATH": search_path, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []  # history only tunes the style; a repository without it still works
    return result.stdout.splitlines() if result.returncode == 0 else []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--core", required=True, help="path to the kvist-core binary")
    args = parser.parse_args()

    context = json.load(sys.stdin)
    if context.get("version") != 1:
        fail("unsupported_version", f"Unsupported protocol version: {context.get('version')!r}")

    patches = split_diff(context["diff"], context["files"])
    payload = {"files": patches, "recent_subjects": recent_subjects()}
    try:
        result = subprocess.run(
            [args.core, "--commit-message"],
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True,
        )
    except OSError as error:
        fail("core_missing", f"Cannot run {args.core}: {error}")

    try:
        reply = json.loads(result.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        tail = result.stderr.decode("utf-8", errors="replace").strip()[-300:]
        fail("bad_reply", tail or "kvist-core returned no JSON.")
    if not reply.get("ok"):
        fail("kvist_error", str(reply.get("error") or "Unknown error."))
    print(reply["message"])


if __name__ == "__main__":
    main()
