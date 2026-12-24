# -*- coding: utf-8 -*-
"""``/worktree``: the session gets a copy of the project to work in, and the person takes its changes or drops it.

``/worktree`` alone makes the copy, or asks what to do with the one there is; ``on``, ``diff``, ``take`` and ``drop``
say it at once. Nothing reaches the person's branch and nothing is thrown away without a yes in a dialog.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from kernel.bestof.worktrees import BestOfRefused, DiffSummary, GitError, RunInfo
from kernel.sandbox.redaction import redact_text, sanitize_display_text
from kernel.session import agent_logging, session_worktree
from kernel.session.durable_json import JsonStorageError

if TYPE_CHECKING:
    from kernel.protocol.event_stdio import CommandContext, CommandResult

_ACTIONS = ("on", "diff", "take", "drop")
_FAILURES = (BestOfRefused, GitError, JsonStorageError, OSError, RuntimeError, ValueError)
_FILES_SHOWN = 30


def _both(english: str, russian: str) -> str:
    return f"{english} / {russian}"


def run(ctx: CommandContext) -> CommandResult:
    from kernel.protocol.event_stdio import CommandResult

    agent = ctx.session.agent
    action = ctx.args[0].strip().casefold() if ctx.args else ""
    if len(ctx.args) > 1 or action and action not in _ACTIONS:
        return CommandResult(False, "Usage: worktree [on|diff|take|drop]")
    project = Path(agent_logging.session_root(agent))
    if agent.executor.jobs.running():
        return CommandResult(False, _both(
            "A background job of this session still runs; wait for it or stop it first.",
            "Фоновое задание этой сессии ещё идёт; дождись его или останови.",
        ))
    try:
        if agent.worktree is None:
            return _begin(ctx, project, action)
        if action == "on":
            return CommandResult(True, _both("The session already works in its worktree.", "Сессия уже работает в своём worktree."))
        copy = session_worktree.load(project, agent.worktree)
        summary = session_worktree.changes(copy)
        action = action or _choose(ctx, copy, summary)
        if action == "diff":
            return CommandResult(True, _shown_diff(copy, summary))
        if action == "take":
            return _take(ctx, project, copy, summary)
        if action == "drop":
            return _drop(ctx, project, copy, summary)
        return CommandResult(True, "", {"cancelled": True})
    except _FAILURES as error:
        return CommandResult(False, sanitize_display_text(redact_text(str(error).strip() or type(error).__name__)))


def follow(ctx: CommandContext) -> None:
    """Build the agent anew where its session keeps its files, when it is somewhere else now."""
    agent = ctx.session.agent
    if session_worktree.works_in_place(agent):
        return
    config = agent.config
    moved, _config, _warnings = ctx.rebuild(
        provider_override=config.provider, models_override={"fast": config.fast_model, "smart": config.smart_model},
    )
    ctx.session.replace_agent(moved)


def facts(agent: Any) -> dict[str, str] | None:
    """What a frontend shows about the copy the session works in (``hello.worktree``)."""
    folder = getattr(agent, "worktree", None)
    if not folder or not session_worktree.works_in_place(agent):
        return None
    return {"path": folder, "branch": session_worktree.branch_name(folder)}


def _begin(ctx: CommandContext, project: Path, action: str) -> CommandResult:
    from kernel.protocol.event_stdio import CommandResult

    if action not in ("", "on"):
        return CommandResult(False, _both("This session has no worktree. /worktree makes one.",
                                          "У этой сессии нет worktree. Его создаёт /worktree."))
    agent = ctx.session.agent
    agent.save_session()
    copy, folder = session_worktree.create(project, agent.current_session)
    try:
        session_worktree.remember(agent, folder)
        follow(ctx)
    except _FAILURES:
        session_worktree.remember(agent, None)
        session_worktree.discard(copy)
        raise
    return CommandResult(True, _both(
        "This session now works in a copy of its own, with your uncommitted changes in it. Your folder stays as it is. "
        "Files git ignores (node_modules, .venv…) are not in the copy. "
        "/worktree shows the changes, brings them into your branch or drops them.",
        "Теперь эта сессия работает в своей копии, твои незакоммиченные правки в ней есть. Твоя папка не меняется. "
        "Файлов, которые git игнорирует (node_modules, .venv…), в копии нет. "
        "/worktree покажет изменения, перенесёт их в твою ветку или выбросит.",
    ), {"worktree": facts(ctx.session.agent)})


def _choose(ctx: CommandContext, copy: RunInfo, summary: DiffSummary) -> str | None:
    options = [
        {"value": "take", "label": _both("Take the changes into my branch", "Забрать изменения в мою ветку"),
         "description": _both("one commit; you confirm it next", "одним коммитом; дальше спрошу подтверждение")},
        {"value": "diff", "label": _both("Show the changes", "Показать изменения"), "description": ""},
        {"value": "drop", "label": _both("Drop the copy and its changes", "Выбросить копию вместе с изменениями"),
         "description": _both("you confirm it next", "дальше спрошу подтверждение")},
    ]
    return ctx.ui.choose_option(
        "Worktree", options if not summary.empty else options[2:], "take" if not summary.empty else "drop",
        help_text=f"{session_worktree.branch_name(ctx.session.agent.worktree)} · {_counts(summary)}",
    )


def _counts(summary: DiffSummary) -> str:
    if summary.empty:
        return _both("no changes", "изменений нет")
    return _both(f"{len(summary.files)} file(s)", f"файлов: {len(summary.files)}") + f" · +{summary.added} −{summary.removed}"


def _file_list(summary: DiffSummary) -> str:
    lines = [f"{change.path}  +{change.added} −{change.removed}" for change in summary.files[:_FILES_SHOWN]]
    rest = len(summary.files) - _FILES_SHOWN
    if rest > 0:
        lines.append(_both(f"… and {rest} more", f"… и ещё {rest}"))
    return "\n".join(lines)


def _shown_diff(copy: RunInfo, summary: DiffSummary) -> str:
    if summary.empty:
        return _both("The copy has no changes yet.", "В копии пока нет изменений.")
    return f"{_counts(summary)}\n\n```diff\n{redact_text(session_worktree.diff(copy)).rstrip()}\n```"


def _take(ctx: CommandContext, project: Path, copy: RunInfo, summary: DiffSummary) -> CommandResult:
    from kernel.protocol.event_stdio import CommandResult

    agent = ctx.session.agent
    if summary.empty:
        return CommandResult(False, _both("The copy has no changes to take.", "В копии нет изменений, забирать нечего."))
    message = _commit_message(agent)
    agreed = ctx.ui.confirm(
        _both("Commit these changes to your current branch?", "Закоммитить эти изменения в твою текущую ветку?"),
        f"{message}\n\n{_counts(summary)}\n{_file_list(summary)}",
    )
    if not agreed:
        return CommandResult(True, "", {"cancelled": True})
    # Before the copy goes: the session outlives it.
    session_worktree.keep_archives(copy, project, agent.current_session)
    result = session_worktree.take(copy, message)
    if not result.accepted:
        return CommandResult(False, _both("Nothing was changed.", "Ничего не изменено.") + f"\n{result.conflict_text}")
    _leave(ctx, copy)
    return CommandResult(True, _both(
        f"The changes are in your branch as commit {result.commit[:9]}; the session works in your folder again.",
        f"Изменения в твоей ветке, коммит {result.commit[:9]}; сессия снова работает в твоей папке.",
    ), {"worktree": None, "commit": result.commit})


def _drop(ctx: CommandContext, project: Path, copy: RunInfo, summary: DiffSummary) -> CommandResult:
    from kernel.protocol.event_stdio import CommandResult

    agreed = summary.empty or ctx.ui.confirm(
        _both("Drop the copy? Its changes will be lost.", "Выбросить копию? Изменения в ней пропадут."),
        f"{_counts(summary)}\n{_file_list(summary)}",
    )
    if not agreed:
        return CommandResult(True, "", {"cancelled": True})
    session_worktree.keep_archives(copy, project, ctx.session.agent.current_session)
    _leave(ctx, copy)
    return CommandResult(True, _both(
        "The copy is gone; the session works in your folder again.", "Копии больше нет; сессия снова работает в твоей папке.",
    ), {"worktree": None})


def _leave(ctx: CommandContext, copy: RunInfo) -> None:
    session_worktree.remember(ctx.session.agent, None)
    follow(ctx)
    session_worktree.discard(copy)


def _commit_message(agent: Any) -> str:
    history = getattr(agent, "_session_history", None) or []
    goal = str(history[-1].get("goal", "")) if history and isinstance(history[-1], dict) else ""
    words = getattr(agent, "_session_title", None) or goal or agent.current_session
    return redact_text(next((line.strip() for line in words.splitlines() if line.strip()), agent.current_session))
