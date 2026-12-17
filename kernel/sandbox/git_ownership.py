# -*- coding: utf-8 -*-
"""Check which uncommitted work a Git command takes or discards before an agent runs it.

Three kinds of change, three answers. This session's own edits (any of its
messages, its helpers) pass. Edits nobody recorded (the person, another tool, a
formatter) pass once the command names them, so a broad ``add .`` cannot sweep
them in. Edits of another Kvist session need the person.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kernel.sandbox.command_policy import GIT_INDEX_QUERY, canonical_executable_name, unwrap_command
from kernel.sandbox.redaction import sanitize_display_text
from kernel.sandbox.terminal_rules import split_chain
from kernel.sandbox.terminal_types import TerminalError, TerminalResult
from kernel.session.change_ownership import classify_status, describe


_NARROW = (
    "Name this task's files: git add -- <files>, then git commit --only -m <message> -- <files>. "
    "Leave unrelated staged changes intact. / "
    "Назови файлы задачи: git add -- <файлы>, затем git commit --only -m <сообщение> -- <файлы>. "
    "Сохрани чужие правки в индексе."
)
_SEPARATE = (
    "Run git add and git commit as their own command, after the other steps. / "
    "Запусти git add и git commit отдельной командой, после остальных шагов."
)
_UNVERIFIED = "Cannot verify the full Git selection. / Не удалось проверить весь набор изменений Git. "
_STALE = (
    "Git selection changed during approval. Check git_status again. / "
    "Пока ожидалось разрешение, изменения Git поменялись. Проверь git_status заново."
)

_READS = {"status", "diff", "log", "show", "rev-parse", "ls-files"}
_MOVES = {"rm", "mv"}
_DISCARDS = {"stash", "reset", "restore", "checkout", "switch", "clean", "rm"}
_GUARDED = {"add", "commit"} | _MOVES | _DISCARDS
# Git finishes these with a commit whose index holds changes brought by Git itself.
_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "MERGE_MSG", "SQUASH_MSG", "rebase-merge", "rebase-apply")
_COMMIT_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit")

_VALUED = {"--message", "--file", "--author", "--date", "--cleanup", "--trailer", "--reuse-message", "--fixup", "--squash"}
_COMMIT_FLAGS = {"--only", "--signoff", "--no-verify", "--no-edit", "--no-gpg-sign", "--allow-empty",
                 "--allow-empty-message", "--amend", "--reset-author"}
_ADD_FLAGS = {"--update", "--ignore-removal", "--no-all", "--force", "--chmod=+x", "--chmod=-x"}


def _inner(segment: list[str]) -> list[str]:
    if segment and canonical_executable_name(segment[0]) == "sudo":
        segment = segment[1:]
    while inner := unwrap_command(segment):
        segment = inner
    return segment


def _subcommand(segment: list[str]) -> str:
    if len(segment) < 2 or canonical_executable_name(segment[0]) != "git":
        return ""
    return segment[1].casefold()


def writes_git(command: list[str]) -> bool:
    return any(_subcommand(_inner(part)) in _GUARDED for part in split_chain(command)[0])


@dataclass(frozen=True, slots=True)
class _Scope:
    """What one command takes: ``paths`` empty means everything it can reach."""

    command: str
    paths: tuple[str, ...]
    index_only: bool = False
    tracked: bool = False
    forced: bool = False

    @property
    def takes_index(self) -> bool:
        return self.command == "commit" and not self.paths

    @property
    def discards(self) -> bool:
        return self.command in _DISCARDS


def _scope(segment: list[str]) -> _Scope | None:
    """An add or commit, read only through options whose effect on the selection is known."""
    commit = segment[1].casefold() == "commit"
    paths: list[str] = []
    flags: set[str] = set()
    args = iter(segment[2:])
    for token in args:
        if token == "--":
            paths.extend(args)
            break
        if not token.startswith("-"):
            paths.append(token)
            continue
        short_value = re.match(r"^-([aqvsneo]*)[mFC]", token)
        if commit and short_value:
            flags.update(short_value[1])
            if short_value.end() == len(token) and next(args, None) is None:
                raise TerminalError(_NARROW)
            continue
        if commit and token.partition("=")[0] in _VALUED:
            if "=" not in token and next(args, None) is None:
                raise TerminalError(_NARROW)
            continue
        if token in {"--verbose", "--quiet", "--dry-run", "--all"} or token in (_COMMIT_FLAGS if commit else _ADD_FLAGS):
            flags.add({"--all": "a", "--only": "o", "--update": "u", "--force": "f"}.get(token, token))
        elif re.fullmatch(r"-[aqvsneo]+" if commit else r"-[Auvnf]+", token):
            flags.update(token[1:])
        else:
            raise TerminalError(_UNVERIFIED + _NARROW)
    # -n is --no-verify for commit, and --dry-run only for add.
    if "--dry-run" in flags or (not commit and "n" in flags):
        return None
    if commit and ("o" in flags and not paths and "--amend" not in flags or "a" in flags and paths):
        raise TerminalError(_NARROW)
    if commit and "o" in flags and not paths:
        return None  # commit --amend --only rewrites the message and takes nothing
    takes_index = commit and not paths
    return _Scope(segment[1].casefold(), tuple(paths), index_only=takes_index and "a" not in flags,
                  tracked=takes_index or "u" in flags, forced="f" in flags)


def _discard_scope(segment: list[str], cwd: Path) -> _Scope | None:
    """The files a command throws away or hides; anything but plain file names counts as the whole tree."""
    name = segment[1].casefold()
    args = segment[2:]
    if name == "stash":
        if args and not args[0].startswith("-") and args[0] not in {"push", "save"}:
            return None
        args = args[1:] if args and not args[0].startswith("-") else args
    if name in {"clean", "rm"} and any(re.fullmatch(r"--dry-run|-[a-zA-Z]*n[a-zA-Z]*", arg) for arg in args):
        return None
    if "--" in args:
        paths = args[args.index("--") + 1:]
    else:
        paths = [arg for arg in args if not arg.startswith("-")]
        if not all(os.path.lexists(cwd / path) for path in paths):
            paths = []
    return _Scope(name, tuple(paths))


def _scopes(command: list[str], cwd: Path) -> list[_Scope]:
    parts, operators = split_chain(command)
    names = [_subcommand(_inner(part)) for part in parts]
    writes = [index for index, name in enumerate(names) if name in {"add", "commit"}]
    if writes:
        # An earlier program could change the index, the folder or the files after this check.
        before = range(writes[-1] + 1)
        known = _READS | _MOVES | {"add", "commit"}
        if (any(names[index] not in known or _subcommand(parts[index]) != names[index] for index in before)
                or any(operator != "&&" for operator in operators[:writes[-1]])):
            raise TerminalError(_SEPARATE)
        if "commit" in names[:writes[-1]]:
            raise TerminalError(_SEPARATE)
    found = []
    for part, name in zip(parts, names):
        if name in {"add", "commit"}:
            found.append(_scope(part))
        elif name in _DISCARDS:
            found.append(_discard_scope(_inner(part), cwd))
    return [scope for scope in found if scope is not None]


def _staged_by_name(command: list[str], cwd: Path) -> set[Path]:
    """Paths that ``git rm`` and ``git mv`` put into the index: the command named them itself."""
    found = set()
    for part in split_chain(command)[0]:
        segment = _inner(part)
        if _subcommand(segment) not in _MOVES:
            continue
        names = [cwd / arg for arg in segment[2:] if not arg.startswith("-")]
        found.update(names)
        if _subcommand(segment) == "mv" and names:
            found.update(names[-1] / source.name for source in names[:-1])
    return {Path(os.path.normpath(path)) for path in found}


def _repository(root: Path, cwd: Path) -> Path | None:
    if not cwd.is_relative_to(root):
        return None
    folder = cwd
    while not (folder / ".git").exists():
        if folder == root:
            return None
        folder = folder.parent
    return folder


def _git_dir(repo: Path) -> Path:
    marker = repo / ".git"
    if marker.is_file():
        return repo / marker.read_text(encoding="utf-8").partition(":")[2].strip()
    return marker


def _runs_hooks(git_dir: Path) -> bool:
    config = git_dir / "config"
    return (any((git_dir / "hooks" / name).exists() for name in _COMMIT_HOOKS)
            or not config.is_file() or "hookspath" in config.read_text(encoding="utf-8", errors="replace").casefold())


def _status(read: Callable, scope: _Scope, cwd: str) -> tuple[list[str], list[str]]:
    untracked = "no" if scope.tracked else "all"
    command = ["git", "status", "--porcelain=v2", "--branch", "-z", "--no-renames",
               f"--untracked-files={untracked}", "--", *scope.paths]
    result: TerminalResult = read(command, cwd=cwd, ask_user=False)
    if result.returncode or not result.stdout.endswith("\0"):
        raise TerminalError(_UNVERIFIED + _NARROW)
    headers, records = [], []
    for record in result.stdout.split("\0")[:-1]:
        if record.startswith("# "):
            headers.append(record)
        elif not (scope.index_only and record.startswith("1 .")):
            records.append(record)
    if not any(line.startswith("# branch.oid ") for line in headers):
        raise TerminalError(_UNVERIFIED)
    return headers, records


def _stamp(path: Path) -> tuple:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ()
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unborn(headers: list[str]) -> bool:
    return "# branch.oid (initial)" in headers


def _staged_submodules(read: Callable, cwd: str, headers: list[str], records: list[str]) -> list[str]:
    """Submodule commits in the index, which the sandbox hides from status.

    Every other staged path, mode and object id must match what status reported.
    """
    unborn = _unborn(headers)
    command = ["git", "ls-files", "--stage", "-z"] if unborn else ["git", *GIT_INDEX_QUERY]
    result = read(command, cwd=cwd, ask_user=False)
    if result.returncode or (result.stdout and not result.stdout.endswith("\0")):
        raise TerminalError(_UNVERIFIED + _NARROW)
    raw = result.stdout.split("\0")[:-1]
    submodules = []
    try:
        if unborn:
            actual = [(item.partition("\t")[2], *item.split(" ", 2)[:2]) for item in raw]
        else:
            actual = []
            for meta, path in zip(raw[::2], raw[1::2], strict=True):
                old_mode, mode, _, oid, _ = meta.lstrip(":").split()
                actual.append((path, old_mode if mode == "000000" and old_mode == "160000" else mode, oid))
        submodules = [path for path, mode, _ in actual if mode == "160000"]
        actual = [item for item in actual if item[1] != "160000"]
        staged = [item.split(" ", 8) for item in records if item.startswith("1 ") and item[2] != "."]
        expected = [(fields[8], fields[4], fields[7]) for fields in staged if fields[8] not in submodules]
    except (IndexError, ValueError) as error:
        raise TerminalError(_UNVERIFIED) from error
    conflicted = {item.split(" ", 10)[-1] for item in records if item.startswith("u ")}
    if sorted(expected) != sorted(item for item in actual if item[0] not in conflicted):
        raise TerminalError(_UNVERIFIED + _NARROW)
    return submodules


def _foreign(delta: dict, session: str) -> tuple[str, ...] | None:
    """The other sessions in a change; empty when nobody recorded it, None when it is this session's own."""
    if delta["state"] == "own":
        return None
    others = {name for part in (delta, delta.get("staged", {})) for name in part.get("sessions", [])} - {session}
    if delta["state"] == "pending":
        others.add("?")
    return tuple(sorted(others))


def _is_named(path: Path, cwd: Path, scope: _Scope, *, exactly: bool) -> bool:
    """A named folder covers what is in it, unless it is the current folder or one above."""
    for name in scope.paths:
        target = Path(os.path.normpath(cwd / name))
        if path == target or (not exactly and path.is_relative_to(target) and not cwd.is_relative_to(target)):
            return True
    return False


def _refuse(row: dict) -> TerminalError:
    name = sanitize_display_text(repr(row["path"]))[:200]
    others = sanitize_display_text(", ".join(row.get("sessions", [])))[:200]
    owner = f" (sessions / сессии: {others})" if others else ""
    return TerminalError(
        f"Not verified as this task's change / Правка не подтверждена для этой задачи — {name}{owner}. {_NARROW}"
    )


@dataclass(slots=True)
class _Snapshot:
    """One look at the selection; two equal looks mean nothing moved in between."""

    selection: list = field(default_factory=list)
    files: set[Path] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    # What this command stages after being named or confirmed, and what it commits.
    staged: dict[Path, tuple[str, ...]] = field(default_factory=dict)
    committed: set[Path] = field(default_factory=set)


@dataclass(slots=True)
class _Inspector:
    root: Path
    cwd: Path
    repo: Path
    scopes: list[_Scope]
    terminal: Any  # a TerminalExecutor of its own, which imports this module
    session: str
    # (session, path) -> the other sessions in it, for files already named or confirmed in a git add.
    accepted: dict[tuple[str, Path], tuple[str, ...]]

    def look(self) -> _Snapshot:
        # The reads follow each other at once, so one walk of the tree for secrets serves them all.
        with self.terminal.one_secret_walk():
            return self._look()

    def _look(self) -> _Snapshot:
        result = _Snapshot(files={self.repo / ".git" / "index"})
        risks: list[dict] = []
        for scope in self.scopes:
            if scope.discards:
                risks += self._discarded(result, scope)
            else:
                risks += self._taken(result, scope)
        if risks:
            report = {"files": list({row["path"]: row for row in risks}.values()), "complete": True}
            result.warnings = [describe(report, ru) for ru in (False, True)]
        return result

    def _rows(self, scope: _Scope) -> tuple[list[str], list[dict]]:
        headers, records = _status(self.terminal.run, scope, str(self.cwd.relative_to(self.root)))
        prefix = self.repo.relative_to(self.root)
        # The whole session is one author here: a commit usually comes a message after the edit.
        report = classify_status(self.root, "".join(record + "\0" for record in records), self.session, None, prefix=prefix)
        # A masked path, an ambiguous duplicate, a malformed record or a clipped list
        # must never be mistaken for an empty or completely owned selection.
        if not report["complete"] or len(report["files"]) != len(records):
            raise TerminalError(_UNVERIFIED + _NARROW)
        submodules = []
        if scope.takes_index:
            submodules = _staged_submodules(self.terminal.run, str(prefix), headers, records)
        elif not scope.discards:
            submodules = self._named_submodules(scope)
        unseen = {row["path"] for row in report["files"]}
        for name in submodules:
            path = (prefix / name).as_posix()
            if path not in unseen:
                report["files"].append({"path": path, "state": "unknown", "staged": {"state": "unknown"}})
        return [*headers, *records, *submodules], report["files"]

    def _named_submodules(self, scope: _Scope) -> list[str]:
        """Status cannot show a submodule, so one has to be named itself, never reached through a folder."""
        if not ((self.repo / ".gitmodules").exists() or (_git_dir(self.repo) / "modules").exists()):
            return []
        found = []
        for name in scope.paths:
            path = Path(os.path.normpath(self.cwd / name))
            if (path / ".git").exists() and path != self.repo and path.is_relative_to(self.repo):
                found.append(path.relative_to(self.repo).as_posix())
            elif path.is_dir() or re.search(r"[*?\[]|^:", name):
                raise TerminalError(_UNVERIFIED + _NARROW)
        if not scope.paths:
            raise TerminalError(_UNVERIFIED + _NARROW)
        return found

    def _taken(self, result: _Snapshot, scope: _Scope) -> list[dict]:
        if scope.forced and not all((self.cwd / name).is_file() for name in scope.paths):
            raise TerminalError(_UNVERIFIED + _NARROW)
        records, rows = self._rows(scope)
        result.selection.append(records)
        # Everything is new before the first commit, and a merge brings changes of its own.
        unrecorded_fits = _unborn(records) or (
            scope.command == "commit" and any((_git_dir(self.repo) / name).exists() for name in _IN_PROGRESS))
        risks = []
        for row in rows:
            path = self.root / row["path"]
            result.files.add(path)
            if not scope.index_only:
                result.selection.append(_stamp(path))
            if scope.command == "commit":
                result.committed.add(path)
            delta = row.get("staged", {"state": "unknown"}) if scope.index_only else row
            others = _foreign(delta, self.session)
            if others is None:
                continue
            if scope.command == "add":
                result.staged[path] = others
            if scope.index_only and self._was_accepted(path, others):
                continue
            if others:
                if not _is_named(path, self.cwd, scope, exactly=True):
                    raise _refuse(row)
                risks.append(row)
            elif scope.index_only and not unrecorded_fits:
                # Somebody prepared this index by hand, maybe only parts of a file. Naming the
                # files would commit them whole, so the person says whether to take it as it is.
                risks.append(row)
            elif not unrecorded_fits and not _is_named(path, self.cwd, scope, exactly=False):
                raise _refuse(row)
        if scope.forced:
            result.staged.update({Path(os.path.normpath(self.cwd / name)): () for name in scope.paths
                                  if Path(os.path.normpath(self.cwd / name)) not in result.staged})
        return risks

    def _was_accepted(self, path: Path, others: tuple[str, ...]) -> bool:
        return any(self.accepted.get((self.session, item)) == others for item in (path, *path.parents))

    def _discarded(self, result: _Snapshot, scope: _Scope) -> list[dict]:
        try:
            records, rows = self._rows(scope)
        except TerminalError:
            # Only the other sessions' edits are guarded here. A tree too large to list
            # keeps the approval such a command always had.
            return []
        result.selection.append(records)
        result.files.update(self.root / row["path"] for row in rows)
        return [row for row in rows if _foreign(row, self.session)]


@dataclass(slots=True)
class GitReview:
    initial: _Snapshot
    inspector: _Inspector
    lock: Callable[[set[Path]], AbstractContextManager]
    moved: set[Path]
    # False when the command runs programs of unknown length (hooks, later steps of a chain):
    # nobody else's file writes should wait for those.
    holds_lock: bool

    @contextmanager
    def checked(self) -> Iterator[None]:
        # No lock is held over a dialog. The last comparison is serialized with
        # other guarded commands and Kvist's own file writes, and so is Git itself.
        with self.lock(self.initial.files):
            try:
                current = self.inspector.look()
            except OSError as error:
                raise TerminalError(_UNVERIFIED) from error
            if current != self.initial:
                raise TerminalError(_STALE)
            if self.holds_lock:
                yield
        if not self.holds_lock:
            yield
        self._remember()

    def _remember(self) -> None:
        session, accepted = self.inspector.session, self.inspector.accepted
        for path in self.initial.committed:
            accepted.pop((session, path), None)
        if not self.initial.committed:
            accepted.update({(session, path): others for path, others in self.initial.staged.items()})
            accepted.update({(session, path): () for path in self.moved})


def review_git_write(root: Path, cwd: Path, command: list[str], terminal: Any, session: str, lock: Callable,
                     accepted: dict[tuple[str, Path], tuple[str, ...]]) -> GitReview | None:
    repo = _repository(root, cwd)
    if repo is None:
        return None  # Git reports the missing repository itself
    scopes = _scopes(command, cwd)
    moved = _staged_by_name(command, cwd)
    if not scopes and not moved:
        return None
    inspector = _Inspector(root, cwd, repo, scopes, terminal, session, accepted)
    parts = [_subcommand(_inner(part)) for part in split_chain(command)[0]]
    try:
        holds_lock = all(name in _READS | _GUARDED for name in parts) and not (
            "commit" in parts and _runs_hooks(_git_dir(repo)))
        return GitReview(inspector.look(), inspector, lock, moved, holds_lock)
    except (OSError, UnicodeError) as error:
        raise TerminalError(_UNVERIFIED) from error
