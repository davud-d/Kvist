# -*- coding: utf-8 -*-
"""Workspace secret classification and enumeration.

The execution boundary protects secret material two ways: hard-denying argv
tokens that name secret paths (defence in depth in ``terminal_validation.py``) and — the
real boundary — masking those files inside the OS sandbox so arbitrary child
code cannot read them through runtime-constructed paths.  Both consumers share
the classification here so the argv check and the filesystem mask never drift.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path

from kernel.sandbox.ignore_file import IgnoreFileError, fold_path, has_ignore_file, load_ignore_list
from kernel.session.native import bundled_session_binary

# Basenames whose whole name marks a secret regardless of extension.
_SECRET_BASENAMES: frozenset[str] = frozenset({
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "credentials",
    ".netrc", ".npmrc", ".pypirc", ".git-credentials",
})

# Directories whose entire contents are secret.
_SECRET_DIR_NAMES: frozenset[str] = frozenset({
    ".ssh", ".aws", ".gnupg", ".kube", ".azure",
})

# Extensions that mark private key / certificate material.
_SECRET_SUFFIXES: tuple[str, ...] = (
    ".pem", ".key", ".p12", ".pfx", ".crt",
)

# ``.env`` and any dotted variant (``.env.local`` …).  Existing Kvist policy
# intentionally treats templates such as ``.env.example`` as secret too, so we
# do not carve them out here.
_ENV_RE = re.compile(r"^\.env(?:\..*)?$", re.IGNORECASE)

# The workspace's own ``.kvist`` is masked wholesale (tmpfs) by the sandbox; a ``.kvist`` further down
# (a project opened separately) is returned here as a directory to mask.  Neither is descended into.  Dependency
# trees (node_modules, venv, .venv, .git) are also skipped: they contain
# thousands of files whose extensions happen to match secret patterns (.pem CA
# bundles, .key type definitions) but hold no actual user secrets, and
# enumerating them all would exceed the bwrap argument limit.
_MASKED_DIR_NAMES: frozenset[str] = frozenset({".kvist"})
_SKIPPED_DEPENDENCY_DIRS: frozenset[str] = frozenset({
    "node_modules", ".venv", "venv", ".git",
    ".venv-build",  # Kvist's own multi-Python build venv
})

# A secret-named symlink must never be skipped: its lexical name is what makes
# it protected, regardless of what it resolves to.  Chains are bounded so a
# malicious or accidental loop cannot hang enumeration.
_MAX_SYMLINK_DEPTH = 40


class UnsafeSecretPathError(ValueError):
    """A protected-named path cannot be safely classified.

    Raised for symlink loops or chains exceeding the depth bound on a
    lexically secret path.  Callers must fail closed — never construct a
    sandbox with an incomplete secret mask.  Subclasses ``ValueError`` so it
    is caught by the same hard-deny translation as other sandbox setup
    failures.
    """


def _is_relative_to(path: Path, boundary: Path) -> bool:
    try:
        path.relative_to(boundary)
    except ValueError:
        return False
    return True


def _resolve_symlink_chain(entry: Path) -> tuple[Path | None, bool]:
    """Follow ``entry``'s symlink chain lexically, without racing readlink/stat.

    Returns ``(final_path, dangling)``.  ``final_path`` is ``None`` only when
    the chain is unsafe (a loop or too many hops) — the caller must fail
    closed in that case.  Hops are resolved textually (no ``os.path.realpath``)
    so a target that does not yet exist is reported as dangling rather than
    raising, and an absolute escape outside the workspace is preserved as-is
    for the caller's own containment check.
    """
    current = entry
    visited: set[Path] = set()
    for _ in range(_MAX_SYMLINK_DEPTH):
        try:
            info = current.lstat()
        except FileNotFoundError:
            return current, True
        except OSError as error:
            raise UnsafeSecretPathError(
                "Cannot build a complete secret mask because a protected "
                "symlink target cannot be inspected"
            ) from error
        if not stat.S_ISLNK(info.st_mode):
            return current, False
        if current in visited:
            return None, False
        visited.add(current)
        try:
            target_text = os.readlink(current)
        except OSError as error:
            raise UnsafeSecretPathError(
                "Cannot build a complete secret mask because a protected "
                "symlink cannot be read"
            ) from error
        target = Path(target_text)
        current = target if target.is_absolute() else (current.parent / target)
        current = Path(os.path.normpath(current))
    return None, False


def _unreachable_for_sandbox(directory: str, info: os.stat_result) -> bool:
    """True when nothing inside ``directory`` can be opened by a sandboxed child.

    The child runs as this same user without capabilities, so a directory this
    user cannot traverse stays closed to it — unless the user owns it, because
    then the child could chmod it open. Rootless container storage under a home
    directory is full of such foreign-owned, closed directories.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or info.st_uid == geteuid():
        return False
    return not os.access(directory, os.X_OK)


_SECRET_BASENAMES_FOLDED = frozenset(name.casefold() for name in _SECRET_BASENAMES)
_SECRET_DIR_NAMES_FOLDED = frozenset(name.casefold() for name in _SECRET_DIR_NAMES)


def is_env_name(name: str) -> bool:
    """``.env`` and every dotted variant of it, whatever follows the dot."""
    return _ENV_RE.match(name) is not None


def is_secret_basename(name: str) -> bool:
    if is_env_name(name):
        return True
    lowered = name.casefold()
    return lowered in _SECRET_BASENAMES_FOLDED or lowered.endswith(_SECRET_SUFFIXES)


def secret_name_globs() -> tuple[list[str], list[str], list[str]]:
    """The secret basenames, suffixes and folder names, for Git's attribute patterns."""
    return sorted(_SECRET_BASENAMES | {".env"}), list(_SECRET_SUFFIXES), sorted(_SECRET_DIR_NAMES)


def is_secret_dir_name(name: str) -> bool:
    return name.casefold() in _SECRET_DIR_NAMES_FOLDED


def is_secret_path(path: Path) -> bool:
    """Lexical secret classification for a path outside the sandbox mask.

    Bubblewrap masking only covers the workspace.  Extra read-only roots are
    plain host paths read by the Python layer, so they need the same
    classification applied by name before any content is opened.
    """
    if any(is_secret_dir_name(part) for part in path.parts):
        return True
    return is_secret_basename(path.name)


def is_project_secret(relative: Path) -> bool:
    """``is_secret_path`` for a workspace-relative path, sparing the dependency folders the mask spares too."""
    return is_secret_path(relative) and not any(part in _SKIPPED_DEPENDENCY_DIRS for part in relative.parts[:-1])


def enumerate_secret_targets(workspace: Path) -> tuple[list[Path], list[Path]]:
    """Return (secret_files, secret_dirs) that must be masked under ``workspace``.

    Masking shadows a *path*, but a secret's protection must follow its *inode*:
    a hardlink is a second directory entry — with an attacker-chosen innocuous
    name — pointing at the same content.  So the whole tree is walked, every
    secret's inode is recorded, and any other path that shares a secret inode
    (a hardlink) is masked too.  Secret directories are masked wholesale but
    still descended into, so hardlinks to files inside them (e.g.
    ``.ssh/id_rsa``) are also covered.

    Classification is lexical-first: a symlink whose own name (or an
    ancestor's name) marks it as secret is never skipped just because it is a
    symlink.  Bubblewrap cannot bind a mask directly onto a symlink node (that
    fails at spawn), so the chain is resolved to its real target and the
    *target* is masked instead — following the lexical name through the
    symlink still lands on the masked target, so no content escapes.  A
    symlink chain that loops or exceeds the depth bound raises
    ``UnsafeSecretPathError``: the caller must fail closed rather than run
    with an incomplete mask.
    """
    try:
        workspace = workspace.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise UnsafeSecretPathError(
            "Cannot build a complete secret mask because the workspace "
            "cannot be resolved"
        ) from error
    # The native walk knows nothing of the person's KVIST-IGNORE.md, so a workspace with one is walked here.
    native = None if has_ignore_file(workspace) else _native_targets(workspace)
    return native if native is not None else _walk_secret_targets(workspace)


def _native_targets(workspace: Path) -> tuple[list[Path], list[Path]] | None:
    """The same walk by ``kvist-session`` (``secret_walk.rs``), or None for Python to make it.

    The program answers only for a tree it can classify exactly as the walk below does; a
    symlink with a protected name, a closed folder or anything it cannot read is Python's.
    """
    binary = bundled_session_binary()
    # A program inside the workspace could be rewritten by the very commands the mask is for.
    if binary is None or _is_relative_to(Path(binary).resolve(), workspace):
        return None
    try:
        done = subprocess.run(
            [binary, "--secret-targets", str(workspace)],
            stdin=subprocess.DEVNULL, capture_output=True, check=False,
        )
        if done.returncode != 0:
            return None
        found = json.loads(done.stdout)
        files, dirs = found["files"], found["dirs"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return sorted(map(Path, files)), sorted(map(Path, dirs))


def _closed_by_person(workspace: Path) -> frozenset[str]:
    """The folded workspace-relative paths KVIST-IGNORE.md closes; empty when the workspace has none."""
    if not has_ignore_file(workspace):
        return frozenset()
    try:
        return load_ignore_list(workspace).folded()
    except IgnoreFileError as error:
        raise UnsafeSecretPathError(str(error)) from error


def _add_unreached_closed(
    workspace: Path, secret_files: list[Path], secret_dirs: list[Path]
) -> None:
    """Mask a listed path the walk did not reach (it lies inside a skipped dependency folder)."""
    if not has_ignore_file(workspace):
        return
    try:
        listed = load_ignore_list(workspace).paths
    except IgnoreFileError as error:
        raise UnsafeSecretPathError(str(error)) from error
    # Sets, because both the list and what the walk found can hold thousands of paths.
    files, folders = set(secret_files), set(secret_dirs)
    for rel in listed:
        path = workspace / rel
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode):
            continue
        if path in files or not folders.isdisjoint((path, *path.parents)):
            continue
        if stat.S_ISDIR(info.st_mode):
            secret_dirs.append(path)
            folders.add(path)
        elif stat.S_ISREG(info.st_mode):
            secret_files.append(path)


def _walk_secret_targets(workspace: Path) -> tuple[list[Path], list[Path]]:
    # The walk runs on plain strings and makes a Path only for what it
    # returns: it visits every file of the workspace before each sandboxed
    # command, and a Path per entry cost seconds on a large tree.
    root = str(workspace)
    closed = _closed_by_person(workspace)

    def _is_closed(entry: str) -> bool:
        return bool(closed) and fold_path(entry[len(root) + 1:].replace(os.sep, "/")) in closed

    secret_files: list[Path] = []
    secret_dirs: list[Path] = []
    secret_inodes: set[tuple[int, int]] = set()
    linked_paths: dict[tuple[int, int], list[str]] = {}
    link_counts: dict[tuple[int, int], int] = {}
    visited_dir_inodes: set[tuple[int, int]] = set()
    try:
        root_info = os.lstat(root)
    except OSError as error:
        raise UnsafeSecretPathError(
            "Cannot build a complete secret mask because the workspace "
            "cannot be inspected"
        ) from error
    # Each directory is queued with the inode it had when its parent listed
    # it. Every queued path is the resolved root joined with names of real,
    # non-symlink directories, so an ancestor swapped for a symlink in the
    # meantime lands on another inode and is caught by the identity check
    # below, without re-resolving every component of every directory.
    stack: list[tuple[str, bool, tuple[int, int]]] = [
        (root, False, (root_info.st_dev, root_info.st_ino))
    ]
    while stack:
        current, in_secret, expected_key = stack.pop()
        try:
            current_info = os.lstat(current)
            if (
                (current_info.st_dev, current_info.st_ino) != expected_key
                or not stat.S_ISDIR(current_info.st_mode)
                or stat.S_ISLNK(current_info.st_mode)
            ):
                raise UnsafeSecretPathError(
                    "Cannot build a complete secret mask because a scanned "
                    "directory changed identity or escaped the workspace"
                )
            if _unreachable_for_sandbox(current, current_info):
                continue
            if not os.access(current, os.X_OK):
                # The user's own closed directory: the child could chmod it open.
                secret_dirs.append(Path(current))
                continue
            with os.scandir(current) as listing:
                names = [entry.name for entry in listing]
        except UnsafeSecretPathError:
            raise
        except PermissionError:
            # Traversable but not listable: a guessed name inside could still
            # be opened, so the whole directory is hidden instead of scanned.
            secret_dirs.append(Path(current))
            continue
        except (OSError, RuntimeError) as error:
            raise UnsafeSecretPathError(
                "Cannot build a complete secret mask because a workspace "
                "directory cannot be scanned"
            ) from error
        for name in names:
            entry = os.path.join(current, name)
            try:
                # os.lstat, not DirEntry.stat: on Windows the latter reports
                # zero inode and link count, which would hide hardlinks.
                info = os.lstat(entry)
            except OSError as error:
                raise UnsafeSecretPathError(
                    "Cannot build a complete secret mask because a workspace "
                    "entry cannot be inspected"
                ) from error
            if stat.S_ISLNK(info.st_mode):
                lexically_secret = (
                    in_secret or is_secret_basename(name) or is_secret_dir_name(name) or _is_closed(entry)
                )
                if not lexically_secret:
                    # A non-secret-named symlink holds no secret bytes; its
                    # target, if a real secret, is masked when the walk
                    # reaches the target's own real path.
                    continue
                final, dangling = _resolve_symlink_chain(Path(entry))
                if final is None:
                    raise UnsafeSecretPathError(
                        f"Protected path '{entry}' is a symlink loop or exceeds the "
                        "maximum resolution depth; refusing to build an incomplete "
                        "secret mask"
                    )
                if dangling:
                    # Nothing exists to leak yet; if it is created later the
                    # mask digest changes and final re-validation catches it.
                    continue
                try:
                    final_real = final.resolve(strict=True)
                except (OSError, RuntimeError) as error:
                    raise UnsafeSecretPathError(
                        "Cannot build a complete secret mask because a "
                        "protected symlink target cannot be resolved"
                    ) from error
                if not _is_relative_to(final_real, workspace):
                    # Nothing outside the workspace is bound into the
                    # sandbox, so the target is already inaccessible; do not
                    # broaden sandbox visibility trying to mask it.
                    continue
                try:
                    target_info = final_real.stat()
                except OSError as error:
                    raise UnsafeSecretPathError(
                        "Cannot build a complete secret mask because a "
                        "protected symlink target cannot be inspected"
                    ) from error
                key = (target_info.st_dev, target_info.st_ino)
                if stat.S_ISDIR(target_info.st_mode):
                    if key in visited_dir_inodes:
                        continue
                    visited_dir_inodes.add(key)
                    if final_real not in secret_dirs:
                        secret_dirs.append(final_real)
                    stack.append((str(final_real), True, key))
                elif stat.S_ISREG(target_info.st_mode):
                    secret_inodes.add(key)
                    if final_real not in secret_files:
                        secret_files.append(final_real)
                continue
            if stat.S_ISDIR(info.st_mode):
                hidden = not in_secret and (is_secret_dir_name(name) or _is_closed(entry))
                if not in_secret and name.casefold() in _MASKED_DIR_NAMES:
                    if current != root or name not in _MASKED_DIR_NAMES:
                        secret_dirs.append(Path(entry))
                    continue
                if not hidden and not in_secret and name in _SKIPPED_DEPENDENCY_DIRS:
                    continue
                if hidden:
                    secret_dirs.append(Path(entry))
                    visited_dir_inodes.add((info.st_dev, info.st_ino))
                    stack.append((entry, True, (info.st_dev, info.st_ino)))
                    continue
                stack.append((entry, in_secret, (info.st_dev, info.st_ino)))
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            key = (info.st_dev, info.st_ino)
            is_secret = in_secret or is_secret_basename(name) or _is_closed(entry)
            if is_secret:
                secret_inodes.add(key)
                if not in_secret:
                    secret_files.append(Path(entry))
            if info.st_nlink > 1:
                linked_paths.setdefault(key, []).append(entry)
                link_counts[key] = max(link_counts.get(key, 0), info.st_nlink)

    masked = {p.resolve() for p in secret_files}
    protected_inodes = set(secret_inodes)
    for key, paths in linked_paths.items():
        # A regular inode reporting more links than were found during the
        # complete workspace walk has at least one alias outside the mounted
        # workspace (or in masked internal state). Binding any visible alias
        # would otherwise import out-of-workspace bytes into Bubblewrap.
        if link_counts[key] > len(paths):
            protected_inodes.add(key)
    for key in protected_inodes:
        for linked in linked_paths.get(key, ()):
            path = Path(linked)
            resolved = path.resolve()
            if resolved not in masked:
                masked.add(resolved)
                secret_files.append(path)

    _add_unreached_closed(workspace, secret_files, secret_dirs)
    secret_files.sort()
    secret_dirs.sort()
    return secret_files, secret_dirs


def count_workspace_inode_aliases(workspace: Path, key: tuple[int, int]) -> int:
    """How many names ``workspace_inode_names`` finds."""
    return len(workspace_inode_names(workspace, key))


def workspace_inode_names(workspace: Path, key: tuple[int, int]) -> list[Path]:
    """The workspace names that share one ``(st_dev, st_ino)`` regular inode, below the resolved root.

    A caller compares their number with ``st_nlink`` to prove that every name of
    a multiply-linked file lives inside the workspace.  The whole workspace tree
    is descended into, dependency directories (``.git``, ``node_modules``,
    ``.venv``) included: a name there is still a workspace name the sandbox
    already binds, so it proves containment instead of importing foreign bytes.
    Only ``.kvist`` is skipped -- it is masked with a tmpfs, so an alias hidden
    there is not counted and containment stays unproven.  Symlinks are skipped
    (they hold no inode alias) which also bounds the walk.
    """
    try:
        root = workspace.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise UnsafeSecretPathError(
            "Cannot prove hardlink containment because the workspace cannot "
            "be resolved"
        ) from error
    names: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            if not os.access(current, os.X_OK):
                continue
            entries = list(current.iterdir())
        except PermissionError:
            # A name there (or in an untraversable one above) goes uncounted, so the file stays unproven: an
            # undercount refuses that one file instead of the whole workspace.
            continue
        except (OSError, RuntimeError) as error:
            raise UnsafeSecretPathError(
                "Cannot prove hardlink containment because a workspace "
                "directory cannot be scanned"
            ) from error
        for entry in entries:
            try:
                info = entry.lstat()
            except OSError as error:
                raise UnsafeSecretPathError(
                    "Cannot prove hardlink containment because a workspace "
                    "entry cannot be inspected"
                ) from error
            if stat.S_ISLNK(info.st_mode):
                continue
            if stat.S_ISDIR(info.st_mode):
                if entry.name not in _MASKED_DIR_NAMES:
                    stack.append(entry)
                continue
            if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == key:
                names.append(entry)
    return names


def secret_mask_digest(
    workspace: Path, targets: tuple[list[Path], list[Path]] | None = None
) -> str:
    """Stable digest of the protected-path set for approval binding.

    ``targets`` is an enumeration the caller already made at this instant, so
    the spawn-time digest and the mask it goes with come from one walk.
    """
    files, dirs = targets if targets is not None else enumerate_secret_targets(workspace)
    payload_lines: list[str] = []
    for kind, paths in (("f", files), ("d", dirs)):
        for path in paths:
            try:
                rel = path.resolve().relative_to(workspace).as_posix()
            except (ValueError, OSError):
                # A mask in a folder granted outside the workspace.
                rel = path.as_posix()
            payload_lines.append(f"{kind}:{rel}")
    payload = "\n".join(sorted(payload_lines))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
