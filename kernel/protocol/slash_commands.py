# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass
import os
from collections.abc import Callable

from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.completion import generate_completions
from prompt_toolkit.keys import Keys
from prompt_toolkit.lexers import Lexer
from prompt_toolkit.styles import Style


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
    SlashCommand("gmail", "Sign in to Gmail once and save the account token"),
    SlashCommand("telegram", "Sign in to your personal Telegram account once and save the session"),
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
    SlashCommand("council", "Ask four read-only members an architecture question: /council <question>"),
    SlashCommand("best-of", "Run 2-6 executors on one task and take the best result: /best-of [N] <task>; "
                            "/best-of status | diff [id] | accept [id] | discard for a run left waiting"),
)


def command_is_visible(name: str) -> bool:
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
        "/memory status|pause|resume, /memory inspect <words>, /memory why <id>, /memory forget <id>, "
        "/memory remember <text> (this project), /memory remember-global <text> (every project), "
        "/memory process (pick what is worth keeping from this session; asks consent once), "
        "/memory processing on|off, "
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


# The completion popup is intentionally styled like a compact command palette:
# command on the left, explanation on the right, with a quiet lavender accent.
# ``noreverse`` is required because prompt_toolkit's default selected-row style
# uses reverse video and would otherwise override the palette below.
SLASH_COMMAND_STYLE = Style.from_dict(
    {
        "slash-command.prompt": "fg:#cdd6f4 bold",
        "slash-command.prompt-continuation": "fg:#6c7086",
        "slash-command.input": "fg:#f9e2af bold",
        "slash-command.argument": "fg:#a6adc8",
        "completion-menu": "bg:default",
        "completion-menu.completion": "fg:#a6adc8 bg:default",
        "completion-menu.completion.current": (
            "fg:#f5e0dc bg:default bold noreverse"
        ),
        "completion-menu.meta.completion": "fg:#7f849c bg:default",
        "completion-menu.meta.completion.current": (
            "fg:#cdd6f4 bg:default noreverse"
        ),
        "auto-suggestion": "fg:#585b70 italic",
        # In-screen arrow-key question (step-budget prompt), styled like the
        # palette above so the two selection surfaces read as one thing.
        "choice.title": "fg:#f9e2af bold",
        "choice.option": "fg:#a6adc8",
        "choice.option.current": "fg:#f5e0dc bold noreverse",
        "choice.hint": "fg:#6c7086",
        # A closed session's notice in place of the input: muted, never red.
        "closed-bar": "fg:#7f849c",
        "scrollbar.background": "bg:default",
        "scrollbar.button": "bg:default",
    }
)

SLASH_COMMAND_PROMPT = FormattedText(
    [("class:slash-command.prompt", "\n❯ ")]
)
SLASH_COMMAND_PROMPT_CONTINUATION = FormattedText(
    [("class:slash-command.prompt-continuation", "  · ")]
)
# Cap the palette so a growing command list can never outgrow the terminal.
# Extra matches stay reachable by scrolling the selection with the arrow keys.
SLASH_COMMAND_MENU_MAX_ROWS = 6
SLASH_COMMAND_MENU_HEIGHT = min(len(SLASH_COMMANDS), SLASH_COMMAND_MENU_MAX_ROWS)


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


class SlashCommandAutoSuggest(AutoSuggest):
    """Inline argument suggestion for commands plus history fallback."""

    def __init__(
        self,
        verbose_enabled: bool = False,
        streaming_enabled: bool = False,
        streaming_available: bool = False,
        fallback: AutoSuggest | None = None,
    ) -> None:
        self.verbose_enabled = verbose_enabled
        self.streaming_enabled = streaming_enabled
        self.streaming_available = streaming_available
        self.fallback = fallback

    def set_verbose(self, enabled: bool) -> None:
        self.verbose_enabled = enabled

    def set_streaming(self, enabled: bool, *, available: bool) -> None:
        self.streaming_enabled = enabled
        self.streaming_available = available

    def get_suggestion(
        self,
        buffer: Buffer,
        document: Document,
    ) -> Suggestion | None:
        if document.is_cursor_at_the_end:
            value = "false" if self.verbose_enabled else "true"
            if document.text.casefold() == "/verbose":
                return Suggestion(f" <{value}>")
            if document.text.casefold() == "/verbose ":
                return Suggestion(f"<{value}>")

            if self.streaming_available:
                value = "false" if self.streaming_enabled else "true"
                if document.text.casefold() == "/strime":
                    return Suggestion(f" <{value}>")
                if document.text.casefold() == "/strime ":
                    return Suggestion(f"<{value}>")

        if self.fallback is not None:
            return self.fallback.get_suggestion(buffer, document)
        return None


class SlashCommandLexer(Lexer):
    """Highlight the command token and keep its arguments subdued."""

    def lex_document(self, document: Document):
        def get_line(lineno: int):
            line = document.lines[lineno]
            if lineno != 0 or not line.startswith("/"):
                return [("", line)]

            command, separator, arguments = line.partition(" ")
            known_names = {
                name.casefold()
                for item in SLASH_COMMANDS
                for name in (item.name, *item.aliases)
            }
            if command[1:].casefold() not in known_names:
                return [("", line)]

            fragments = [("class:slash-command.input", command)]
            if separator:
                fragments.append(
                    ("class:slash-command.argument", separator + arguments)
                )
            return fragments

        return get_line


SLASH_COMMAND_LEXER = SlashCommandLexer()


def move_cursor_left(buffer: Buffer) -> None:
    """Keep the cursor at the command input while its palette is open."""

    if _has_slash_command_prefix(buffer.text):
        buffer.cursor_position = len(buffer.text)
        return
    buffer.cursor_left(count=1)


SLASH_COMMAND_KEY_BINDINGS = KeyBindings()


@SLASH_COMMAND_KEY_BINDINGS.add(Keys.Left)
def _handle_left_arrow(event) -> None:
    move_cursor_left(event.current_buffer)


def accept_inline_suggestion(buffer: Buffer) -> bool:
    """Accept a dynamic toggle argument if it is currently visible."""

    if (
        buffer.document.is_cursor_at_the_end
        and buffer.text.casefold()
        in {"/verbose", "/verbose ", "/strime", "/strime "}
        and buffer.suggestion is not None
    ):
        buffer.insert_text(buffer.suggestion.text)
        return True
    return False


@SLASH_COMMAND_KEY_BINDINGS.add(Keys.ControlI)
def _handle_tab(event) -> None:
    if not accept_inline_suggestion(event.current_buffer):
        generate_completions(event)


class SlashCommandCompleter(Completer):
    def __init__(self, commands: tuple[SlashCommand, ...] = SLASH_COMMANDS) -> None:
        self._commands = commands
        self.mentions: list[str] = []
        self.folder: Callable[[str], list[str]] | None = None

    def _path_completions(self, text: str):
        typed = text[len("@file:"):].strip('"')
        folder = typed[:typed.rfind("/") + 1]
        partial = typed[len(folder):].casefold()
        for item in self.folder(folder):
            name = item[len("@file:"):].strip('"')[len(folder):]
            if not name.casefold().startswith(partial) or (name.startswith(".") and not partial.startswith(".")):
                continue
            # A folder stays open for the next level; picking it again (or a file) ends the mention.
            done = "" if item.endswith(('/', '/"')) and item != text else " "
            yield Completion(item + done, start_position=-len(text), display=item)

    def get_completions(self, document: Document, complete_event):
        text = document.text_before_cursor

        if text.startswith("@file:") and self.folder is not None:
            yield from self._path_completions(text)
            return

        if text.startswith("@"):
            for item in self.mentions:
                if item.casefold().startswith(text.casefold()):
                    yield Completion(item + " ", start_position=-len(text), display=item)
            return

        if not text.startswith("/"):
            return

        # Do not show the menu after arguments: "/new something"
        if any(character.isspace() for character in text):
            return

        if text.casefold() in {"/verbose", "/strime"}:
            return

        query = text[1:].casefold()

        for command in self._commands:
            if not command_is_visible(command.name):
                continue
            matched_name = _matching_name(command, query)
            if matched_name is None:
                continue

            yield Completion(
                text=f"/{matched_name}",
                start_position=-len(text),
                display=f"/{matched_name}",
                display_meta=command.description,
            )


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
