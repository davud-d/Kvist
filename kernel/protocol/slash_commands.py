# -*- coding: utf-8 -*-
from __future__ import annotations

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

from kernel.protocol.slash_command_table import (  # noqa: F401 -- re-exported: the table lives apart
    SLASH_COMMANDS,
    STDIO_ONLY_COMMANDS,
    SlashCommand,
    _has_slash_command_prefix,
    _matching_name,
    command_is_visible,
    has_slash_command_completion,
    normalize_slash_command,
    slash_commands_context,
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
