# -*- coding: utf-8 -*-
"""A session that works in a git worktree of its own, made only when the person asks for it.

The copy lies in ``<repository>/.kvist/worktrees/<session>/copy`` on the branch ``kvist/worktrees/<session>/copy`` and
starts from everything the project folder holds, uncommitted work included. Only the files are apart: the session, its
memory, the rules for commands and the schedules stay the project's. The git side (the snapshot, taking the result as
one commit, refusing a conflict without touching anything) is that of best-of, ``kernel/bestof/worktrees.py``.

The session document names the copy under ``worktree``; whoever opens the session works there or not at all.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from kernel.bestof import worktrees
from kernel.bestof.worktrees import AcceptResult, DiffSummary, RunInfo
from kernel.sandbox import workspace_state
from kernel.sandbox.executor import SafeExecutor
from kernel.session import agent_logging
from kernel.session.durable_json import update_json_object

KIND = "worktrees"
_COPY = "copy"
_KEY = agent_logging.WORKTREE_KEY


def folder_of(document: dict[str, Any], project: Path) -> Path | None:
    """The folder of the session's copy as its document names it, whether or not it is still there; None: no copy."""
    named = document.get(_KEY)
    if not isinstance(named, str) or not named:
        return None
    folder, root = Path(named), Path(project).resolve()
    # The document names a folder an agent will write to: only one that Kvist makes for this project counts.
    homes = [ancestor / ".kvist" / KIND for ancestor in (root, *root.parents)]
    inside = folder.is_absolute() and ".." not in folder.parts and any(home in folder.parents for home in homes)
    return folder if inside else None


def works_in_place(agent: Any) -> bool:
    """Whether the agent's files are where its session keeps them: its copy, or else the project."""
    if getattr(agent, "service_session", None):
        return True
    project = agent_logging.session_root(agent)
    expected = folder_of({_KEY: getattr(agent, "worktree", None)}, project) or project
    return Path(expected).resolve() == Path(agent.executor.workspace).resolve()


def open_executor(project: Path, approvals: Any, document: dict[str, Any]) -> tuple[SafeExecutor, bool]:
    """The executor of a session: in its copy, or in the project. The flag says that the copy it had is gone."""
    project = Path(project).expanduser().resolve()
    copy = folder_of(document, project)
    if copy is None:
        return SafeExecutor(project, approvals=approvals), False
    if not copy.is_dir():
        return SafeExecutor(project, approvals=approvals), True
    return SafeExecutor(copy, approvals=approvals, copy_of=project), False


def remember(agent: Any, folder: Path | None) -> None:
    """Write down where the session works from now on."""
    agent.worktree = str(folder) if folder else None

    def update(document: dict[str, Any]) -> dict[str, Any]:
        kept = {key: value for key, value in document.items() if key != _KEY}
        return {**kept, _KEY: str(folder)} if folder else kept

    agent_logging.create_session(agent, agent.current_session)
    path = agent_logging.get_state_path(agent, agent.current_session)
    update_json_object(path, update, boundary=agent_logging.session_root(agent))


def create(project: Path, session: str) -> tuple[RunInfo, Path]:
    """A copy of the project as it stands now, and the folder in it that matches the project's."""
    run = worktrees.create_run(project, _free_name(Path(project), session), [_COPY], kind=KIND)
    folder = worktrees.executor_workspace(run, _COPY).resolve()
    try:
        workspace_state.ensure(folder)
        _carry_archives(Path(project), folder, session)
    except (OSError, RuntimeError):
        worktrees.discard(run)
        raise
    return run, folder


def _free_name(project: Path, session: str) -> str:
    """The session's name, or the next one: a copy removed by hand leaves a branch that may still hold work."""
    base = session[:60]
    homes = [folder / ".kvist" / KIND for folder in (project.resolve(), *project.resolve().parents)]
    names = [base, *(f"{base}-{number}" for number in range(2, 1000))]
    return next(name for name in names if not any((home / name).exists() for home in homes))


def _name_of(folder: Path) -> str:
    """The copy's own name in ``…/.kvist/worktrees/<name>/copy/…``."""
    parts = folder.parts
    at = max(index for index in range(1, len(parts)) if parts[index - 1:index + 1] == (".kvist", KIND))
    return parts[at + 1]


def load(project: Path, folder: str) -> RunInfo:
    return worktrees.load_run(project, _name_of(Path(folder)), kind=KIND)


def changes(run: RunInfo) -> DiffSummary:
    """What the copy holds beyond the snapshot it began from."""
    worktrees.record_result(run, _COPY)
    return worktrees.summary(run, _COPY)


def diff(run: RunInfo) -> str:
    return worktrees.full_diff(run, _COPY)


def branch_name(folder: str) -> str:
    return f"{worktrees.BRANCH_ROOT}/{KIND}/{_name_of(Path(folder))}/{_COPY}"


def keep_archives(run: RunInfo, project: Path, session: str) -> None:
    """The originals of a compacted conversation were written into the copy; the session outlives it."""
    _carry_archives(worktrees.executor_workspace(run, _COPY), Path(project), session)


def take(run: RunInfo, message: str) -> AcceptResult:
    """The copy's changes as one commit on the person's current branch; on a conflict nothing changes anywhere."""
    return worktrees.accept(run, _COPY, message)


def discard(run: RunInfo) -> None:
    worktrees.discard(run)


def _carry_archives(source: Path, target: Path, session: str) -> None:
    archives = source / ".kvist" / "compact" / session
    if archives.is_dir() and not archives.is_symlink():
        shutil.copytree(archives, target / ".kvist" / "compact" / session, dirs_exist_ok=True, symlinks=True)
