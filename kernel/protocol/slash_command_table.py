# -*- coding: utf-8 -*-
"""The slash-command table and the pure text helpers over it.

Kept apart from ``slash_commands`` (the prompt_toolkit palette, lexer and key bindings) so
a start that never draws a terminal does not import prompt_toolkit just to list commands.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SlashCommand:
    name: str
    description: str
    aliases: tuple[str, ...] = ()


SLASH_COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand(
        "help",
        "Show Kvist information and platform support",
        aliases=("about", "info"),
    ),
    SlashCommand(
        "commands",
        "List all available slash commands",
        aliases=("cmds",),
    ),
    SlashCommand("new", "Start a new session (the current one is kept)"),
    SlashCommand("provider", "Switch or configure the LLM provider"),
    SlashCommand(
        "change-api",
        "Update the API key for the current provider",
        aliases=("change_api", "apikey"),
    ),
    SlashCommand("models", "Select fast and smart models"),
    SlashCommand(
        "settings-api",
        "Tune API pacing, timeouts, retries and model catalog loading",
        aliases=("settings_api", "api"),
    ),
    SlashCommand(
        "image-model",
        "Choose the provider and model the agent draws pictures with, or turn pictures off",
        aliases=("image_model", "images"),
    ),
    SlashCommand("btw", "Ask how the work goes without stopping it: /btw <question>"),
    SlashCommand("role", "Choose auto, coder, devops or chat role"),
    SlashCommand("effort", "Set the model's reasoning effort level"),
    SlashCommand("mode", "Choose manual mode or accept edits mode (file changes go through unasked)"),
    SlashCommand(
        "web-search-provider",
        "Choose the web search provider and enter its API key",
        aliases=("web_search_provider", "websearch"),
    ),
    SlashCommand("neighbors", "Show active Kvist tasks in this workspace and nested workspaces"),
    SlashCommand("session", "Create, switch or delete saved sessions"),
    SlashCommand("rename", "Set the active session's title by hand"),
    SlashCommand(
        "export",
        "Import sessions from Claude Code, Codex, OpenCode, Cursor and other agents",
        aliases=("import",),
    ),
    SlashCommand("style", "Select a style for chat/agent responses"),
    SlashCommand("name", "Set the name or nickname Kvist calls you by, change it or remove it"),
    SlashCommand("tui", "Choose the Ink, Claude-style, Classic or Classic Legacy terminal UI for the next launch"),
    SlashCommand("resume", "Continue the latest saved checkpoint"),
    SlashCommand("verbose", "Enable or disable verbose runtime output"),
    SlashCommand("changes", "Show agent file changes across all sessions"),
    SlashCommand("context", "Show the model's context size and how much of it is used"),
    SlashCommand("compact", "Cut the conversation down with a cheap model, so every later step costs less"),
    SlashCommand("memory", "Inspect, explain, forget or pause what Kvist remembers between sessions"),
    SlashCommand("diff", "Show agent file changes recorded in this session"),
    SlashCommand("revert", "Undo the agent's file changes: the last request's, or all of them"),
    SlashCommand(
        "status",
        "Show the current session, role, provider, models and execution mode",
    ),
    SlashCommand(
        "permissions",
        "Allow, ask, deny or run-outside-the-sandbox rules for commands, and auto mode (not safe)",
        aliases=("permission",),
    ),
    SlashCommand("website", "Build a website: Kvist interviews you, builds it and checks it"),
    SlashCommand("food", "Sign in to Yandex Eda once; then just tell Kvist what to order (Russia, Kazakhstan, Belarus, Uzbekistan, Kyrgyzstan, Armenia)"),
    SlashCommand("gmail", "Sign in to Gmail once and save the account token"),
    SlashCommand("telegram", "Sign in to your personal Telegram account once and save the session"),
    SlashCommand("skills", "Take over skills and MCP servers from Claude Code, Codex and OpenCode, and follow their changes"),
    SlashCommand("feedback", "Read the feedback Kvist drafted and send it as a GitHub issue, keep it or discard it"),
    SlashCommand("bug", "Save a local bug report for a beta tester (never sent)"),
    SlashCommand("rate", "Mark this session as a good or a bad training example (needs KVIST_TRAJECTORY_DIR)"),
    SlashCommand("doctor", "Check modules, frontends, provider, API keys and settings"),
    SlashCommand("update", "Install the newest Kvist build now (then /restart)"),
    SlashCommand("restart", "Start Kvist again in this session, on the newest installed version"),
    SlashCommand("strime", "Toggle streaming for the active custom provider"),
    SlashCommand("headers", "Set extra HTTP headers the provider's gateway requires"),
    SlashCommand(
        "del-provider",
        "Delete the active custom provider",
        aliases=("del_provider", "delprovider"),
    ),
    SlashCommand(
        "full-reset",
        "Wipe all saved provider settings and API keys",
        aliases=("full_reset",),
    ),
    SlashCommand(
        "bye",
        "Save the active session and exit Kvist",
        aliases=("exit", "quit"),
    ),
)


# Commands only a frontend talking to a core has (the Classic Legacy terminal does not): the machines dialog and a
# server named by hand. The core asks its questions as ordinary dialogs and answers with a request to start the
# frontend again elsewhere (``effects.relaunch``, UI_API.md section 8g).
STDIO_ONLY_COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand("machines", "Saved machines: add one, choose where to work, open a session on another"),
    SlashCommand("remote", "Work on a server over ssh: /remote user@host /folder, or /remote off"),
    SlashCommand("worktree", "Give this session its own copy of the project; take its changes into your branch or drop them"),
    SlashCommand("council", "Ask four read-only members an architecture question: /council <question>"),
    SlashCommand("wildberries", "Sign in to Wildberries once; then just tell Kvist what to find"),
    SlashCommand("best-of", "Run 2-6 executors on one task and take the best result: /best-of [N] <task>; "
                            "/best-of status | diff [id] | accept [id] | discard for a run left waiting"),
)


# What ``stdio-multi`` carries out while a turn runs too: they only read, or change what the run looks up at its
# next step. ``compact`` is not among them: the run does it itself, before its next request.
# ``btw`` is not one either: it runs beside anything, on a program of its own (``side_question``).
LIVE_COMMANDS = frozenset({"effort", "models", "mode", "catalog", "changes", "context"})


def command_is_visible(name: str) -> bool:
    if name == "wildberries":
        # On the person's own computer the sign-in opens by itself, with the first cart.
        return os.getenv("KVIST_CLOUD_WORKSPACE") == "1"
    if name not in ("gmail", "telegram"):
        return True
    from kernel.plugins.service_connect import connected_services
    from kernel.plugins.mcp import McpError

    try:
        return name not in connected_services()
    except (McpError, OSError):
        return True


def slash_commands_context() -> str:
    """Shared command reference for roles answering questions about Kvist."""
    ink = os.getenv("KVIST_COMMAND_FRONTEND") == "ink"
    classic_only = {"commands", "status", "diff", "bug", "compact"}
    rows = []
    for command in SLASH_COMMANDS:
        if not command_is_visible(command.name):
            continue
        if ink and command.name in classic_only:
            continue
        if ink:
            aliases = ("exit", "quit") if command.name == "bye" else ()
        else:
            aliases = command.aliases
        names = ", ".join(f"/{name}" for name in (command.name, *aliases))
        description = "Show commands and keys" if ink and command.name == "help" else command.description
        rows.append(f"- {names}: {description}")
    if ink:
        rows.extend([
            "- /copy: Copy the last answer to the clipboard",
            "- /debug: Show or hide debug events",
            "- /snow: Turn the snow on the empty screen on or off (it falls by itself in winter)",
            "- /clear: Clear the screen",
            "- /machines: Saved machines over ssh: add one (a key, or a password used once), pick the main one and a folder, open a session on another",
            "- /remote: Work on a server over ssh (/remote user@host /folder, /remote off comes back)",
        ])
    return (
        "== KVIST COMMAND REFERENCE ==\n\n"
        "These are Kvist input commands, entered by the user in the command input, "
        "not shell commands. This reference is available when the user asks how "
        "to use Kvist or which command performs an operation. Suggest the relevant "
        "command and its effect; match the detail to the question without assuming "
        "the user is a beginner. Do not add an unsolicited tutorial. Describing a "
        "command does not execute it or change your role's capabilities. Frontends "
        "may expose these operations through menus instead.\n\n"
        "COMMAND SYNTAX: Use only the command names and aliases listed below. "
        "Do not invent slash commands, flags, subcommands or arguments from their "
        "descriptions or from other assistants' conventions. When frontend details "
        "are unknown, recommend the bare command. /role, /models, /provider, "
        "/effort, /mode, /style, /web-search-provider and /settings-api open selection/configuration dialogs; "
        "describe the choice to make in that dialog separately from the command. "
        "Some frontends also accept inline selections, but that syntax is not "
        "portable: do not assume it is available. /role offers auto, coder, reader, "
        "devops, chat and universal. Known portable argument forms are "
        "/verbose true|false, /strime true|false (custom providers only), "
        "/headers set <Name> <value> (value {session} = this conversation's id), /headers remove <Name>, /headers clear, "
        "/memory page (how the person likes to work, in their words), /memory undo (take back the line noted last), "
        "/memory meet (offer lines from what they typed to other agents; asks first), "
        "/memory status|pause|resume, /memory inspect <words>, /memory why <id>, /memory forget <id>, "
        "/memory remember <text> (this project), /memory remember-global <text> (every project), "
        "/memory process (pick what is worth keeping from this session; asks consent once), "
        "/memory processing on|off, "
        "/btw <question> (asks you how the work goes, during a turn or after it; the answer stays out of the "
        "conversation), "
        "/skills (asks), /skills follow|unfollow claude|codex|opencode, /skills install <path or claude:name>, "
        "/name (asks), /name <name or nickname>, /name clear (removes it), "
        + "/permissions allow|host|ask|deny|remove <command start> (rules for commands; host runs outside the sandbox), "
        "/permissions trust (the person reviews and trusts .kvist rules and schedules that came with the folder), "
        "/permissions check <shell command> (explain its permission decision, not execute it), "
        "/permissions auto on|off (a second model answers approval questions; not safe), "
        + ("" if ink else "/bug <report text>, ")
        + "where supported in the list below. Angle-bracket text denotes a placeholder; "
        "true|false denotes alternatives, not literal input. For other argument "
        "forms, consult verified frontend help rather than guessing. If an "
        "operation is absent from this reference, say that its command is not "
        "documented here and point to /help. The reference does not reveal "
        "the active role, provider, models, permission rules or other live settings; "
        "use runtime information if supplied, otherwise say that these settings "
        "are unknown. Never recommend a command absent from the list below.\n\n"
        + "\n".join(rows)
    )


def _matching_name(command: SlashCommand, query: str) -> str | None:
    return next(
        (
            name
            for name in (command.name, *command.aliases)
            if name.casefold().startswith(query)
        ),
        None,
    )


def _has_slash_command_prefix(text: str) -> bool:
    if not text.startswith("/") or any(character.isspace() for character in text):
        return False

    query = text[1:].casefold()
    return any(_matching_name(command, query) for command in SLASH_COMMANDS)


def has_slash_command_completion(text: str) -> bool:
    """Return whether ``text`` should open the slash-command palette."""

    # Once a toggle command is complete, its inline <true>/<false> suggestion
    # takes over and the regular command row should disappear.
    if text.casefold() in {"/verbose", "/strime"}:
        return False
    return _has_slash_command_prefix(text) or (text.startswith("@") and not any(c.isspace() for c in text))


def normalize_slash_command(raw: str) -> str:
    text = raw.strip()

    if not text.startswith("/"):
        return text

    body = text[1:].strip()

    # The user entered only "/"
    # Do not crash. Let main.py show help or simply continue input.
    if not body:
        return "/help"

    parts = body.split(maxsplit=1)
    command = parts[0].casefold()
    args = parts[1] if len(parts) > 1 else ""

    for item in SLASH_COMMANDS:
        aliases = {alias.casefold() for alias in item.aliases}

        if command == item.name.casefold() or command in aliases:
            normalized = "/" + item.name
            return f"{normalized} {args}".strip()

    return text
