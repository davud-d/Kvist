# -*- coding: utf-8 -*-
"""Centralised manifest of UI-facing metadata.

This module does not own any data.  It queries the authoritative source modules
(``role_router``, ``reasoning_effort``, ``llm_clients``, ``protocol``,
``slash_commands``, ``api_settings``, ``user_config``, ``theme``) and assembles
a single dict that a frontend can consume at startup instead of hardcoding its
own copies.

Mention completions use the serving agent's skill catalogue and a bounded
snapshot of workspace paths. They contain no file contents or MCP settings.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def build_manifest(
    *,
    workspace: str | None = None,
    include_themes: bool = False,
    commands: Iterable[str] = (),
    agent=None,
) -> dict[str, Any]:
    """Assemble the full frontend manifest.

    Parameters
    ----------
    agent:
        The running agent whose skills are available for this session.
    workspace:
        Workspace path, forwarded to theme discovery so workspace-local
        themes appear in the listing.
    include_themes:
        If *True*, embed the full theme colour maps (50 slots × 2 modes per
        theme).  Defaults to *False* because themes are large and a frontend
        that only needs names can call ``build_theme_manifest`` separately.
    commands:
        The names the serving core carries out (``stdio-multi``'s command table).
        A slash command among them is marked ``via: "core"``, so a frontend lists
        what this core can really do instead of keeping its own list.
    """
    from kernel.protocol.mentions import choices

    return {
        "mentions": choices(agent, workspace),
        # This core answers {"type": "paths"}: folder-by-folder completion after @file:.
        "path_mentions": True,
        # This core answers {"type": "compaction_context", "id": "c3"}: what the context held after that compaction.
        "compaction_context": True,
        # This core takes {"type": "interrupt"} (Esc) and, during a turn, {"type": "steer", "id", "text"}.
        "interrupt": True,
        "steer": True,
        "roles": _roles(),
        "effort_levels": _effort_levels(),
        "providers": _providers(),
        "model_roles": _model_roles(),
        "default_models": _default_models(),
        "action_types": _action_types(),
        "slash_commands": _slash_commands(frozenset(commands)),
        **_plugin_commands(workspace),
        "api_settings": _api_settings(),
        "styles": _styles(),
        "themes": _themes(workspace, include_full=include_themes),
    }


# -- Section builders (each queries exactly one source module) -----------------


def _roles() -> list[dict[str, str]]:
    from kernel.agent.role_router import _VALID_ROLES, ROLE_DESCRIPTIONS

    # \"auto\" is a UI-level alias handled by main.py / the CLI, not a real role.
    # It goes first so pickers default to it.
    entries: list[dict[str, str]] = [
        {"value": "auto", "description": "Auto-detect role based on the task"},
    ]
    # Iterate over ROLE_DESCRIPTIONS (ordered dict) rather than _VALID_ROLES
    # (frozenset) so the manifest order is deterministic.
    for role, description in ROLE_DESCRIPTIONS.items():
        entries.append({
            "value": role,
            "description": description,
        })
    return entries


def _effort_levels() -> list[dict[str, str]]:
    from kernel.llm.reasoning_effort import EFFORT_LEVELS, EFFORT_DESCRIPTIONS, DEFAULT_EFFORT

    return [
        {
            "value": level,
            "description": EFFORT_DESCRIPTIONS.get(level, ""),
            "default": "true" if level == DEFAULT_EFFORT else "",
        }
        for level in EFFORT_LEVELS
    ]


def _providers() -> list[dict[str, str]]:
    from kernel.llm.llm_clients import (
        SUPPORTED_LLM_PROVIDERS,
        provider_label,
    )

    return [
        {"value": p, "label": provider_label(p)}
        for p in SUPPORTED_LLM_PROVIDERS
    ]


def _model_roles() -> list[str]:
    from kernel.llm.llm_clients import MODEL_ROLES

    return list(MODEL_ROLES)


def _default_models() -> dict[str, dict[str, str]]:
    from kernel.llm.llm_clients import _MODEL_DEFAULTS

    return dict(_MODEL_DEFAULTS)


def _action_types() -> list[str]:
    from typing import get_args

    from kernel.protocol.protocol import ActionType

    return list(get_args(ActionType))


def _slash_commands(served: frozenset[str]) -> list[dict[str, Any]]:
    """Every command a person can type, and how this core serves it.

    ``via`` is ``"core"`` (send a ``command`` message, which the frontend's own dialogs then follow), ``"goal"`` (send the
    typed line as an ordinary request, with or without words after the name) or absent (only the Classic Legacy terminal
    has it, so a frontend does not offer it). ``live`` marks what is taken during a turn too.
    """
    from kernel.agent.prompt_commands import PROMPT_COMMANDS
    from kernel.protocol.slash_command_table import (
        LIVE_COMMANDS,
        SLASH_COMMANDS,
        STDIO_ONLY_COMMANDS,
        command_is_visible,
    )

    result: list[dict[str, Any]] = []
    for cmd in (*SLASH_COMMANDS, *STDIO_ONLY_COMMANDS):
        if not command_is_visible(cmd.name):
            continue
        entry: dict[str, Any] = {
            "name": cmd.name,
            "description": cmd.description,
        }
        if cmd.aliases:
            entry["aliases"] = list(cmd.aliases)
        if cmd.name in PROMPT_COMMANDS:
            entry["via"] = "goal"
        elif cmd.name in served:
            entry["via"] = "core"
            if cmd.name in LIVE_COMMANDS or cmd.name in ("compact", "btw"):
                entry["live"] = True
        result.append(entry)
    return result


def _plugin_commands(workspace: str | None) -> dict[str, list[Any]]:
    """The plain plugins of the global and the project ``plugins`` folders (docs/PLUGINS.md).

    A frontend offers each next to its own commands and sends it as an ordinary request, which the core expands;
    ``plugin_problems`` are the files that declare no usable command, shown so their author learns why.
    """
    if workspace is None:
        return {"plugin_commands": [], "plugin_problems": []}
    from pathlib import Path

    from kernel.plugins import translated
    from kernel.plugins.plain_plugins import builtin_names, discover

    found = discover(Path(workspace))
    commands = [{"name": c.name, "description": c.description, "path": str(c.path)} for c in found.commands.values()]
    skills = translated.commands(builtin_names() | set(found.commands))
    commands += [{"name": name, "description": summary} for name, (_skill, summary) in sorted(skills.items())]
    return {"plugin_commands": commands, "plugin_problems": found.problems}


def _api_settings() -> list[dict[str, Any]]:
    from kernel.llm.api_settings import API_SETTINGS

    result: list[dict[str, Any]] = []
    for setting in API_SETTINGS:
        entry: dict[str, Any] = {
            "key": setting.key,
            "label": setting.label,
            "description": setting.description,
            "type": setting.kind,
            "default": setting.default,
        }
        if setting.minimum:
            entry["min"] = setting.minimum
        if setting.maximum:
            entry["max"] = setting.maximum
        if setting.unit:
            entry["unit"] = setting.unit
        if setting.zero_label:
            entry["zero_label"] = setting.zero_label
        if setting.env_var:
            entry["env_var"] = setting.env_var
        result.append(entry)
    return result


def _styles() -> list[dict[str, str]]:
    from kernel.config.user_config import get_style_options

    return [{"value": name, "description": desc} for name, desc in get_style_options().items()]


def _themes(
    workspace: str | None,
    *,
    include_full: bool = False,
) -> dict[str, Any]:
    from kernel.config.theme import discover_themes, load_theme, SLOT_NAMES, ThemeError

    available = discover_themes(workspace=workspace)
    listing: list[dict[str, Any]] = []
    for name in sorted(available):
        entry: dict[str, Any] = {"name": name}
        if include_full:
            try:
                theme = load_theme(name, workspace=workspace)
                entry["dark"] = dict(theme.dark)
                entry["light"] = dict(theme.light)
            except ThemeError:
                entry["error"] = True
        listing.append(entry)
    result: dict[str, Any] = {
        "available": listing,
        "slots": list(SLOT_NAMES),
    }
    return result
