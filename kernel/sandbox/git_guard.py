# -*- coding: utf-8 -*-
"""Checks, on the host, what a sandboxed command did to the repositories' git directories.

The read-only mounts (``sandbox.git_protection_mounts``) cannot stop a file from appearing that does not exist
yet. Git honours ``<git dir>/commondir`` even in an ordinary repository and then reads the config of the
directory it names, so a planted one would send the person's own git to a config the command wrote.
Git itself never creates it there (only ``.git/worktrees/<name>/`` has one).
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from kernel.sandbox.sandbox import git_dirs_to_protect
from kernel.sandbox.host_programs import host_program
from kernel.sandbox.terminal_git import git_config_keys

_PROGRAM_KEY_PREFIXES = ("filter.", "include.", "includeif.")
_PROGRAM_KEYS = frozenset({
    "core.hookspath", "core.sshcommand", "core.pager", "core.editor", "core.alternaterefscommand",
    "core.askpass", "diff.external", "gpg.program", "credential.helper", "sequence.editor",
    "uploadpack.packobjectshook",
})
# Subsectioned keys: diff.<driver>.textconv, merge.<driver>.driver, gpg.<format>.program
_PROGRAM_KEY_SUFFIXES = (("diff.", ".textconv"), ("diff.", ".command"), ("merge.", ".driver"), ("gpg.", ".program"))


class GitGuard:
    """Remembers each git directory as first seen and compares later looks with it."""

    def __init__(self) -> None:
        # git dir -> (device, inode, had a commondir when first seen)
        self._seen: dict[Path, tuple[int, int, bool]] = {}
        # The first look only records what the person already had; later newcomers are examined.
        self._primed = False

    def inspect(self, workspace: Path) -> list[str]:
        """Notes (English / Russian) for the model and the person; empty when all is as it was."""
        notes: list[str] = []
        current = git_dirs_to_protect(workspace)[0]
        for git_dir in dict.fromkeys([*self._seen, *current]):
            note = self._inspect_one(git_dir)
            if note:
                notes.append(note)
        self._primed = True
        return notes

    def _inspect_one(self, git_dir: Path) -> str:
        try:
            info = git_dir.lstat()
        except OSError:
            info = None
        known = self._seen.get(git_dir)
        has_commondir = os.path.lexists(git_dir / "commondir")
        if known is None:
            if info is not None and stat.S_ISDIR(info.st_mode):
                self._seen[git_dir] = (info.st_dev, info.st_ino, has_commondir)
                return self._examine_newcomer(git_dir) if self._primed else ""
            return ""
        if info is None or (info.st_dev, info.st_ino) != (known[0], known[1]):
            if info is not None:
                self._seen[git_dir] = (info.st_dev, info.st_ino, has_commondir)
            return (
                f"[Kvist WARNING: the git directory {git_dir} was replaced or removed during a sandboxed "
                "command. Its config and hooks may no longer be the person's: do not run git there; tell the "
                "person. / ВНИМАНИЕ: git-каталог " f"{git_dir} заменён или удалён командой в песочнице. Его "
                "config и hooks могут быть не вашими: не запускай там git, скажи человеку.]"
            )
        if has_commondir and not known[2]:
            return self._remove_commondir(git_dir)
        return ""

    @staticmethod
    def _remove_commondir(git_dir: Path) -> str:
        target = git_dir / "commondir"
        try:
            if target.is_dir() and not target.is_symlink():
                os.rmdir(target)
            else:
                target.unlink()
        except OSError as error:
            return (
                f"[Kvist WARNING: a command created {target} and it could not be removed ({error}). Git "
                "would take its config from the directory it names: do not run git there; tell the person. / "
                f"ВНИМАНИЕ: команда создала {target}, удалить не удалось ({error}). Git возьмёт config из "
                "названного там каталога: не запускай там git, скажи человеку.]"
            )
        return (
            f"[Kvist: a command created {target} and it was removed. Git reads the config of the directory "
            "that file names, so it would have run a command from there outside the sandbox. Do not create "
            "it again. / Kvist: команда создала "
            f"{target}, файл удалён. Git берёт config из каталога, названного в этом файле, и выполнил бы "
            "оттуда команду вне песочницы. Не создавай его снова.]"
        )


    @staticmethod
    def _examine_newcomer(git_dir: Path) -> str:
        """A git directory that appeared during a command: does its own config or hooks run a program?

        Nothing is deleted: the person may have meant it. A repository that is a registered submodule is read by
        the parent's ``git status`` too, so the warning names both.
        """
        found = _program_findings(git_dir)
        if not found:
            return ""
        listing = ", ".join(found)
        return (
            f"[Kvist WARNING: a command created the git repository {git_dir}, and it can run programs: {listing}. "
            "Do not run git in that folder or in a parent that lists it as a submodule, and tell the person: "
            "their own git there would run it outside the sandbox. / ВНИМАНИЕ: команда создала git-репозиторий "
            f"{git_dir}, и он способен запускать программы: {listing}. Не запускай git в этой папке и в "
            "родительской, где она записана как сабмодуль, и скажи человеку: его собственный git там "
            "выполнил бы это вне песочницы.]"
        )


def _is_program_key(key: str) -> bool:
    if key.startswith(_PROGRAM_KEY_PREFIXES) or key in _PROGRAM_KEYS:
        return True
    return any(key.startswith(head) and key.endswith(tail) and len(key) > len(head) + len(tail)
               for head, tail in _PROGRAM_KEY_SUFFIXES)


def _fsmonitor_runs_program(config: str) -> bool:
    """core.fsmonitor is a program unless it is a boolean (git's built-in daemon, or off)."""
    git = host_program("git")
    if git is None:
        return True
    try:
        done = subprocess.run(
            [git, "config", "--file", "-", "--get", "core.fsmonitor"], input=config.encode("utf-8"),
            capture_output=True, env={**os.environ, "LC_ALL": "C"}, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    return done.stdout.decode("utf-8", errors="replace").strip().casefold() not in {"true", "false"}


def _program_findings(git_dir: Path) -> list[str]:
    """What in a git directory makes git run a program; a config git cannot parse counts as one."""
    found: list[str] = []
    try:
        config = (git_dir / "config").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        config = ""
    except OSError as error:
        return [f"config (unreadable: {error})"]
    try:
        keys = git_config_keys(config)
    except ValueError as error:
        return [f"config (cannot be parsed: {error})"]
    found.extend(sorted({key for key in keys if _is_program_key(key)}))
    if "core.fsmonitor" in keys and _fsmonitor_runs_program(config):
        found.append("core.fsmonitor")
    if os.path.lexists(git_dir / "commondir"):
        found.append("commondir")
    hooks = git_dir / "hooks"
    try:
        with os.scandir(hooks) as scan:
            found.extend(sorted(f"hooks/{item.name}" for item in scan
                                if not item.name.endswith(".sample") and not item.is_dir(follow_symlinks=False)))
    except FileNotFoundError:
        pass
    except OSError as error:
        found.append(f"hooks (unreadable: {error})")
    return found
