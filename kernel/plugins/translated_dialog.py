# -*- coding: utf-8 -*-
"""``/skills``: skills and MCP servers of other agents, from inside Kvist (``translated.py`` does the work)."""
from __future__ import annotations

from typing import Any

from kernel.plugins import translated
from kernel.plugins.manifest import ManifestError
from kernel.plugins.mcp import McpError
from kernel.plugins.registry import RegistryError, SkillRegistry

USAGE = "Usage: /skills, /skills follow|unfollow claude|codex|opencode, /skills install <path or claude:name>"


def run(ui: Any, args: list[str], russian: bool) -> tuple[bool, str] | None:
    """Ask or take the words after the command; ``(ok, message)``, None when the person closed the dialog."""
    try:
        chosen = _typed(args) if args else _ask(ui, russian)
        if chosen is None:
            return None
        return True, _carry_out(chosen, ui, russian)
    except (translated.TranslateError, RegistryError, ManifestError, McpError, OSError, RuntimeError, ValueError) as error:
        return False, str(error)


def _typed(args: list[str]) -> tuple[str, str]:
    op, value = args[0].casefold(), " ".join(args[1:])
    known = op == "install" and value or op in ("follow", "unfollow") and value in translated.AGENTS
    if not known:
        raise ValueError(USAGE)
    return op, value


def _ask(ui: Any, russian: bool) -> tuple[str, str] | None:
    found = translated.overview()
    options = [option for agent in translated.AGENTS if (option := _agent_option(found, agent, russian)) is not None]
    single = [row for row in found["skills"] if not row["installed_as"]]
    if single:
        options.append({"value": "one", "label": "Взять один скилл" if russian else "Take one skill",
                        "description": "Один раз, без слежения" if russian else "Once, without following"})
    if not options:
        raise ValueError("Скиллов и MCP-серверов Claude Code, Codex и OpenCode на этом компьютере нет." if russian else
                         "Claude Code, Codex and OpenCode have no skills or MCP servers on this computer.")
    note = _account_note(found["account_skipped"], russian)
    chosen = ui.choose_option("Скиллы и MCP других агентов" if russian else "Skills and MCP of other agents", options, help_text=note)
    if chosen != "one":
        op, _, agent = (chosen or "").partition(":")
        return (op, agent) if agent else None
    picked = ui.choose_option("Какой скилл взять?" if russian else "Which skill?", [
        {"value": f"{row['agent']}:{row['id']}", "label": row["id"], "description": f"{translated.AGENTS[row['agent']]}: {row['summary']}"}
        for row in single])
    return ("install", picked) if picked else None


def _agent_option(found: dict[str, Any], agent: str, russian: bool) -> dict[str, str] | None:
    skills = sum(row["agent"] == agent for row in found["skills"])
    servers = sum(row["agent"] == agent for row in found["servers"])
    followed = agent in found["following"]
    if not (skills or servers or followed):
        return None
    name = translated.AGENTS[agent]
    counts = f"{'скиллов' if russian else 'skills'}: {skills}, MCP: {servers}"
    if followed:
        return {"value": f"unfollow:{agent}", "label": f"Не следить за {name}" if russian else f"Stop following {name}",
                "description": f"{counts}; {'установленное останется' if russian else 'what is installed stays'}"}
    return {"value": f"follow:{agent}", "label": f"Взять всё из {name} и следить" if russian else f"Take all of {name} and follow",
            "description": counts}


def _account_note(skipped: int, russian: bool) -> str:
    if not skipped:
        return ""
    return (f"Скиллы самой Anthropic из аккаунта claude.ai ({skipped}) не берутся: их нельзя копировать за пределы её сервисов." if russian else
            f"Anthropic's own skills of the claude.ai account ({skipped}) are not taken: they may not be copied out of its services.")


def _carry_out(chosen: tuple[str, str], ui: Any, russian: bool) -> str:
    op, value = chosen
    language = "ru" if russian else "en"
    if op == "install":
        rows = translated.install_skills(SkillRegistry(), value)
        lines = [f"/{translated.command_name(row['id'])}: {'установлен' if russian else 'installed'}" for row in rows]
        return "\n".join(lines + [warning for row in rows for warning in row["warnings"]])
    done = translated.follow(SkillRegistry(), [value]) if op == "follow" else translated.unfollow([value])
    translated.start(ui.print_notice)
    if op == "unfollow":
        return "Больше не слежу. Установленное осталось." if russian else "Not following any more. What was installed stays."
    changes = translated.describe(done["changes"], language) or ("Всё уже на месте." if russian else "Everything is already here.")
    problems = [f"{row['source']}: {row['error']}" for row in done["problems"]]
    return "\n".join([changes, *problems])
