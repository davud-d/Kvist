# -*- coding: utf-8 -*-
"""Headless inline-completion generation for IDE frontends.

Mirrors commit_message.py deliberately: no ``LocalAgent`` is built, one
direct fast-model call, no ``.kvist/`` writes. Unlike the action loop or
native tool calling, this path has no ``ActionType`` and no executor — the
model can only return a text continuation, never run a command or write a
file. That absence of capability is this feature's actual defense against
prompt injection hidden in the code being completed: even a successful
injection can only change what text comes back, and that text is inserted
into the editor as an ordinary suggestion the developer still has to accept.

Only imports that resolve to files inside the workspace are ever read or
sent to the model (see ``import_resolver.py``); third-party and stdlib
imports are named but never opened, which keeps their content off the wire
and out of the model's context.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterator

import openai

from kernel.agent.agent_model import _format_llm_error, safe_extract_completion_content, safe_extract_stream_delta
from kernel.agent.system_prompt import _load_role_prompt
from kernel.agent.agent_state import AgentConfig
from kernel.llm.api_settings import apply_api_settings
from kernel.llm import streaming_check
from kernel.llm.catalog import CATALOG
from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored
from kernel.session.change_journal import journal_path_violation
from kernel.context.import_resolver import ResolvedImport, extract_raw_imports, resolve_project_imports
from kernel.llm.llm_clients import (
    FREEFLOW_PROVIDER,
    create_llm_client,
    extract_custom_provider_name,
    is_custom_provider,
    normalize_provider,
    provider_supports_streaming,
    required_secret_keys_for_provider,
    resolve_models_for_provider,
)
from kernel.plugins.plain_plugins import plugin_folders
from kernel.llm.reasoning_effort import is_reasoning_error, merge_reasoning_kwargs, strip_reasoning_kwargs
from kernel.llm.tool_markup import TOOL_MARKUP_PATTERN
from kernel.sandbox.redaction import DEFANGED_TAG, defang_prompt_boundary_tags, redact_text, redact_value
from kernel.config.user_config import (
    ensure_provider_credentials,
    get_custom_provider_by_name,
    get_saved_models,
    get_saved_provider_or_none,
    load_available_credentials,
)

# A completion is a short continuation, not a file: past this the model has
# almost certainly lost the plot rather than produced a legitimately long edit.
MAX_COMPLETION_CHARS = 2_000
# Imports live at the top of a file; scanning further only costs time on a
# file that will not benefit from the enrichment anyway.
IMPORT_SCAN_CHARS = 4_000
MAX_PREFIX_CHARS = 8_000
MAX_SUFFIX_CHARS = 4_000
# Defensive ceiling on the raw payload, independent of whatever cap the
# client already applied — the client's cap is never trusted on its own.
MAX_RAW_FIELD_CHARS = 200_000

# The reply that means "nothing sensible continues here". A bare empty message is
# not usable: models narrate instead ("I'm returning an empty continuation").
NO_COMPLETION = "NO_COMPLETION"
# Models also spell it with a space or in another case.
_NO_COMPLETION_RE = re.compile(r"NO[_ ]?COMPLETION", re.IGNORECASE)
# The plain-plugin API, given to the model for a plugin file so it completes against the real API.
PLUGIN_API_FILE = Path(__file__).resolve().parents[1] / "prompts" / "plugin_api.md"
# Tool-call markup (see kernel.llm.tool_markup), and the prompt's own wrapper names and cursor
# mark, which come back too, with or without the angle brackets; a model closes the cursor it
# was shown with a made-up ``</cursor>`` tag.
_TOOL_MARKUP_RE = re.compile(
    TOOL_MARKUP_PATTERN + r"|(?:</?)?(?i:UNTRUSTED_TOOL_OUTPUT|PROJECT_INSTRUCTIONS)"
    r"|</?cursor>|⟦cursor"
)
# A fill-in-the-middle model answers with code alone, so a short budget is a whole block.
FIM_MAX_TOKENS = 256
# A chat model is shown the file with a hole where the cursor is and answers with what fills it
# (the "hole filler" shape): the join with the code on both sides is then in plain sight, instead
# of having to be worked out from a prefix and a suffix given apart.
HOLE = "{{FILL_HERE}}"
_COMPLETION_OPEN = "<COMPLETION>"
_COMPLETION_CLOSE = "</COMPLETION>"
_PROMPT_TAG_RE = re.compile(r"</?\s*(?:QUERY|COMPLETION|CONTEXT)\b[^>\n]*>?", re.IGNORECASE)
_WORD_AT_END_RE = re.compile(r"[A-Za-z_]\w*$")
_WORD_AT_START_RE = re.compile(r"[A-Za-z_]\w*")
_MIN_REWRITE_WORD_CHARS = 4
_REWRITE_SIMILARITY = 0.8
# A replacement reply: the old text, then the new text (see complete_replace_prompt.txt).
_REPLACE_OPEN = "<<<REPLACE"
_REPLACE_WITH = "\n>>>WITH\n"
_REPLACE_END = "\n>>>END"
# The base prompt's rule against touching the code around the hole, which a replacement lifts.
_INSERT_ONLY_RULE = "- the code before and after the hole stays as it is"


class CompletionError(ValueError):
    pass


@dataclass(slots=True)
class CompletionRequest:
    file_path: str
    language: str
    prefix: str
    suffix: str
    # Only a client that can draw a deletion asks for replacements; the others
    # would paste the new text next to the old.
    edits: bool = False


@dataclass(slots=True)
class Replacement:
    """New text for the span from ``before`` units left of the cursor to ``after`` units right of it.

    Either may be negative: a span on the cursor's line that lies wholly to one side of it.
    Units are UTF-16 code units: the editors the offsets go to count that way.
    """

    before: int
    after: int
    text: str


class _StderrUI:
    """Receives the completion helper's warnings; stdout carries the JSON reply."""

    verbose = False

    def print_error(self, message: str) -> None:
        print(message, file=sys.stderr)

    def debug_print(self, message: str) -> None:
        return None


@dataclass(slots=True)
class _ModelCaller:
    """Minimal configuration for the standalone completion request."""

    client: Any
    config: AgentConfig
    _ui: _StderrUI
    llm_session_id: str = field(default_factory=lambda: str(uuid.uuid4()))


def parse_payload(raw_text: str) -> CompletionRequest:
    try:
        payload = json.loads(raw_text or "null")
    except json.JSONDecodeError as error:
        raise CompletionError(f"Payload is not valid JSON: {error.msg}.") from error
    return request_from_payload(payload)


def request_from_payload(payload: object) -> CompletionRequest:
    if not isinstance(payload, dict):
        raise CompletionError("Payload must be a JSON object.")

    file_path = payload.get("file_path")
    language = payload.get("language")
    prefix = payload.get("prefix")
    suffix = payload.get("suffix")
    if not isinstance(file_path, str) or not file_path.strip():
        raise CompletionError("Payload field 'file_path' must be a non-empty string.")
    if not isinstance(language, str):
        raise CompletionError("Payload field 'language' must be a string.")
    if not isinstance(prefix, str) or not isinstance(suffix, str):
        raise CompletionError("Payload fields 'prefix' and 'suffix' must be strings.")

    return CompletionRequest(
        file_path=file_path.replace("\\", "/"),
        language=language.strip().lower(),
        prefix=prefix[-MAX_RAW_FIELD_CHARS:],
        suffix=suffix[:MAX_RAW_FIELD_CHARS],
        edits=payload.get("edits") is True,
    )


def resolve_workspace_for_completion(raw_path: str | None) -> Path:
    """Narrower than ``main.resolve_workspace_path``: a completion request
    always names an existing project directory. It must never default to
    the "Documents/Kvist Workspace" fallback or create a directory as a
    side effect of a keystroke."""
    if not raw_path or not raw_path.strip():
        raise CompletionError("A workspace path is required for --complete.")
    candidate = Path(raw_path).expanduser().resolve()
    if not candidate.is_dir():
        raise CompletionError("Workspace path must be an existing directory.")
    return candidate


def _resolve_target_file(workspace: Path, file_path: str) -> Path:
    if journal_path_violation(workspace, file_path) is not None:
        raise CompletionError("Refusing to complete inside a protected or invalid path.")
    resolved = (workspace / file_path).resolve()
    if not resolved.is_relative_to(workspace):
        raise CompletionError("Refusing to complete outside the workspace.")
    if journal_path_violation(workspace, resolved.relative_to(workspace).as_posix()) is not None:
        raise CompletionError("Refusing to complete inside a protected or invalid path.")
    path_parts = Path(file_path.replace("\\", "/")).parts + resolved.parts
    if any(part.casefold().startswith(".env") for part in path_parts):
        raise CompletionError("Refusing to complete environment files.")
    try:
        closed = is_ignored(workspace, file_path) or is_ignored(workspace, resolved)
    except IgnoreFileError as error:
        raise CompletionError(str(error)) from error
    if closed:
        raise CompletionError("Refusing to complete in a file closed by KVIST-IGNORE.md.")
    return resolved


def _defang(text: str) -> str:
    """Keep the file's own text from closing the query or forging a hole or an answer."""
    return defang_prompt_boundary_tags(_PROMPT_TAG_RE.sub(DEFANGED_TAG, text).replace(HOLE, DEFANGED_TAG))


def _render_imports(resolved: list[ResolvedImport]) -> str:
    return "\n\n".join(
        f"# {item.module} ({item.relative_path})\n" + "\n".join(item.signatures) for item in resolved
    )


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


_LINE_COMMENT = {
    **dict.fromkeys(("python", "py", "shellscript", "sh", "bash", "ruby", "rb", "yaml", "yml", "toml", "perl", "r",
                     "makefile", "dockerfile", "powershell", "ps1"), "#"),
    **dict.fromkeys(("javascript", "js", "typescript", "ts", "javascriptreact", "jsx", "typescriptreact", "tsx",
                     "java", "kotlin", "kt", "c", "cpp", "cc", "h", "csharp", "cs", "go", "rust", "rs", "swift",
                     "scala", "dart", "php"), "//"),
    **dict.fromkeys(("sql", "lua", "haskell", "hs"), "--"),
}


def is_plain_plugin(request: CompletionRequest, target_file: Path, workspace: Path, raw_imports: list[str]) -> bool:
    """A file the plain-plugin API applies to: Python inside a plugin's folder, or one that imports ``kvist``."""
    if request.language != "python":
        return False
    if any(_inside_a_plugin(target_file, root) for root in plugin_folders(workspace)):
        return True
    return any(re.match(r"(import|from)\s+kvist\b", line) for line in raw_imports)


def _inside_a_plugin(target_file: Path, root: Path) -> bool:
    """``<root>/<plugin>/...``: a plugin's folder, never a file lying loose in ``root``."""
    try:
        return len(target_file.resolve().relative_to(root.resolve()).parts) >= 2
    except ValueError:
        return False


def plugin_api_reference() -> str:
    return PLUGIN_API_FILE.read_text(encoding="utf-8").strip()


def _query(path: str, prefix: str, suffix: str) -> str:
    return f'<QUERY path="{_defang(path)}">\n{_defang(prefix)}{HOLE}{_defang(suffix)}\n</QUERY>'


def build_user_prompt(
    request: CompletionRequest, resolved_imports: list[ResolvedImport], plugin_api: bool = False
) -> str:
    sections = []
    if plugin_api:
        sections.append(f"<CONTEXT>\nthe Kvist plugin API this file is written against:\n{plugin_api_reference()}\n</CONTEXT>")
    if resolved_imports:
        signatures = _defang(_render_imports(resolved_imports))
        sections.append(f"<CONTEXT>\nsignatures in the project files this file imports:\n{signatures}\n</CONTEXT>")
    sections.append(_query(request.file_path, request.prefix[-MAX_PREFIX_CHARS:], request.suffix[:MAX_SUFFIX_CHARS]))
    return "\n\n".join(sections)


# Worked examples sent ahead of the real query as earlier turns: a chat model takes the exact shape
# of an answer (where the hole sits in its line, when to begin with a newline and indentation, an
# empty answer) from examples far more reliably than from rules.
_EXAMPLES = (
    ("geometry.py", "def area(width, height):\n    return ", "\n\nprint(area(2, 3))\n", "width * height"),
    ("even.js", "function isEven(n) {", "\n}\n", "\n  return n % 2 === 0;"),
    ("files.py", "import os\n\nnames = os.listd", "\nprint(names)\n", 'ir(".")'),
    ("loop.py", "def first(items):\n    for item in items:\n        if", "\n    return None\n",
     " item is not None:\n            return item"),
    ("settings.py", "# read the settings, falling back to", "\nsettings = load()\n", " the defaults when the file is missing"),
    ("colors.py", 'COLORS = {\n    "red": "#ff0000",\n    "green": "#00ff00",\n    ', "\n}\n", '"blue": "#0000ff",'),
    ("main.py", 'def main():\n    run()\n\n\nif __name__ == "__main__":\n    main()\n', "", ""),
)


def _example_turns() -> list[dict]:
    turns = []
    for path, prefix, suffix, answer in _EXAMPLES:
        turns.append({"role": "user", "content": _query(path, prefix, suffix)})
        turns.append({"role": "assistant", "content": f"{_COMPLETION_OPEN}{answer}{_COMPLETION_CLOSE}"})
    return turns


def _echo_candidates(prefix: str) -> tuple[tuple[str, bool], ...]:
    """Text a model may restate before its continuation, as ``(text, whole_line_above)``."""
    last_line = prefix.rsplit("\n", 1)[-1]
    candidates = [(prefix[-80:], False), (last_line, False)]
    if not last_line.strip():
        # Cursor on a fresh line: the model may repeat the whole line above it.
        above = next((line for line in reversed(prefix.splitlines()) if line.strip()), "")
        candidates.append((above, True))
    return tuple(candidate for candidate in candidates if candidate[0])


def _strip_echo(text: str, prefix: str) -> str:
    """Drop a leading echo of the prompt's own prefix, its last line, or the
    non-blank line above a cursor on a new line.

    Some models restate a chunk of what they were given before continuing;
    without this the IDE would insert a visible duplicate of code already
    on screen. A line above is only dropped when it is repeated whole, alone or
    followed by the lines that go at the cursor: a longer line that merely starts
    like it is new code.
    """
    for candidate, whole_line_above in _echo_candidates(prefix):
        if not text.startswith(candidate):
            continue
        rest = text[len(candidate):]
        if whole_line_above and rest.startswith("\n"):
            return rest[1:]
        if whole_line_above and rest.strip():
            continue
        return rest
    return text


def _cut_tool_markup(text: str) -> str:
    match = _TOOL_MARKUP_RE.search(text)
    return text[:match.start()] if match else text


def _unfence(text: str) -> str:
    """Take the code out of a markdown fence the model added around it.

    The fence may be left open or followed by junk, so only the text up to the
    closing fence is kept.
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    if "\n" not in stripped:
        return stripped.strip("`")
    body = stripped.partition("\n")[2]
    if body.startswith("```"):
        return ""
    closing = body.find("\n```")
    if closing != -1:
        return body[:closing]
    return body[:-3].rstrip("\n") if body.endswith("```") else body


def _unquote_inline(text: str) -> str:
    """A reply wrapped in single backticks, as chat models like to write code."""
    if text.count("`") == 2 and text.startswith("`") and text.endswith("`") and "\n" not in text:
        return text[1:-1]
    return text


def _unwrap_completion(raw: str) -> str:
    """The answer inside ``<COMPLETION>`` tags; a reply that forgot them is taken whole."""
    start = raw.find(_COMPLETION_OPEN)
    body = raw[start + len(_COMPLETION_OPEN):] if start != -1 else raw
    return body.split(_COMPLETION_CLOSE, 1)[0]


def _strip_markup(raw: str, prefix: str) -> str:
    text = _strip_echo(_unfence(_cut_tool_markup(_unwrap_completion(raw))), prefix)
    return _unquote_inline(text)[:MAX_COMPLETION_CHARS]


_OPENERS = {")": "(", "]": "[", "}": "{"}
_QUOTES = "\"'`"


def _unclosed_brackets(text: str) -> list[str]:
    stack: list[str] = []
    for char in text:
        if char in "([{":
            stack.append(char)
        elif char in _OPENERS and stack and stack[-1] == _OPENERS[char]:
            stack.pop()
    return stack


def _closes_what_text_opened(closers: str, text: str) -> bool:
    stack = _unclosed_brackets(text)
    for char in closers:
        if char in _OPENERS and stack and stack[-1] == _OPENERS[char]:
            return True
        if char in _QUOTES and text.count(char) % 2 == 1:
            return True
    return False


def rest_of_line(suffix: str) -> str:
    return suffix.split("\n", 1)[0]


def _trim_suffix_overlap(text: str, suffix: str) -> str:
    """Drop the end of the reply that the file already has right after the cursor.

    A model that cannot tell a bracket, or the argument after the cursor, is already there writes
    it a second time. One closing character is enough to recognise; any other text needs two, so a
    chance match of one letter is left alone. A closer the reply opened itself is its own and stays.
    """
    rest = rest_of_line(suffix)
    for length in range(min(len(rest), len(text)), 0, -1):
        piece = rest[:length]
        if length == 1 and piece not in ")]}" + _QUOTES:
            continue
        if text.endswith(piece) and not _closes_what_text_opened(piece, text[:-length]):
            return text[:-length]
    return text


def _rewrites_word_before_cursor(text: str, prefix: str) -> bool:
    """True when the reply restates the word being typed in a corrected form.

    A completion can only insert after the cursor; a reply such as
    ``connection_method`` after ``connecthion_method`` would be pasted as a
    second, unrelated word.
    """
    before = _WORD_AT_END_RE.search(prefix)
    after = _WORD_AT_START_RE.match(text)
    if not before or not after:
        return False
    typed, replied = before.group(), after.group()
    if min(len(typed), len(replied)) < _MIN_REWRITE_WORD_CHARS:
        return False
    return SequenceMatcher(None, typed, replied).ratio() >= _REWRITE_SIMILARITY


def _repeats_what_is_typed(text: str, prefix: str) -> bool:
    """True when the reply is only the end of the line again, e.g. the last word of a comment just typed.

    One character is left alone: ``fo`` + ``o`` is a word being finished, not an echo. Closing brackets
    and quotes are left out too: a second ``)`` can close an outer call.
    """
    reply = text.strip()
    if len(reply) < 2 or "\n" in text or all(char in ")]}" + _QUOTES for char in reply):
        return False
    return prefix.rsplit("\n", 1)[-1].rstrip().endswith(reply)


# How far around the cursor a line written again counts as a copy rather than new code.
_NEARBY_LINES_ABOVE = 10
_NEARBY_LINES_BELOW = 3
# Shorter code lines (``pass``, ``return None``, ``}``) legitimately recur.
_MIN_COPIED_CODE_CHARS = 12
_COPIED_COMMENT_SIMILARITY = 0.8
_COMMENT_LEADER_RE = re.compile(r"^[\s#/*;!-]+")


@dataclass(slots=True)
class _Fitted:
    text: str
    # A rule cut the reply: nothing the model writes after this point can be used.
    ended: bool


def _is_comment(line: str, language: str) -> bool:
    leader = _LINE_COMMENT.get(language)
    return line.lstrip().startswith((leader,) if leader else ("#", "//"))


def _comment_words(line: str) -> str:
    return _COMMENT_LEADER_RE.sub("", line).casefold()


def _copies_nearby(line: str, above: list[str], below: list[str], language: str) -> bool:
    """True when a line of the reply is one already next to the cursor, written again.

    Models fill a pause with the comment or code just above (often reworded a little), or with
    the code that already follows. A comment is compared by its words, since a reworded copy
    is still a copy; code only when equal, since the next member of a pattern looks alike.
    """
    if line.rstrip() in below:
        return True
    words = line.strip()
    if _is_comment(words, language):
        return any(
            _is_comment(other, language)
            and SequenceMatcher(None, _comment_words(words), _comment_words(other)).ratio() >= _COPIED_COMMENT_SIMILARITY
            for other in above
        )
    # Commented-out code just above, written again without its comment marks, is a copy too.
    commented_out = {_comment_words(other) for other in above if _is_comment(other, language)}
    return len(words) >= _MIN_COPIED_CODE_CHARS and (words in above or words.casefold() in commented_out)


def fit_to_cursor(text: str, prefix: str, suffix: str, language: str, final: bool = True) -> _Fitted:
    """Cut a continuation down to what belongs at this cursor, the way code completions behave.

    Text after the cursor on its line, or a comment being written, keeps the reply to that one
    line. Otherwise it may run on, and ends before the first line that copies one already next to
    the cursor, or that, after a blank line, starts left of where the reply began: code after the
    block the cursor is in. Lines lose trailing blanks. While streaming (``final`` false) the last
    line is still being written and is not judged, so what is released never has to be taken back.
    """
    typed = prefix.rsplit("\n", 1)[-1]
    if rest_of_line(suffix).strip() or (_is_comment(typed, language) and not text.startswith("\n")):
        line, newline, _ = text.partition("\n")
        return _Fitted(line.rstrip(), bool(newline))
    lines = [line.rstrip() for line in text.split("\n")]
    *above_lines, _ = prefix.split("\n")
    above = [line.strip() for line in above_lines if line.strip()][-_NEARBY_LINES_ABOVE:]
    below = [line.rstrip() for line in suffix.split("\n")[1:] if line.strip()][:_NEARBY_LINES_BELOW]
    # The first line of the reply goes on the cursor's line, after what is typed there.
    whole = [typed + lines[0], *lines[1:]]
    floor: int | None = None
    opener: str | None = None
    for index in range(len(lines) if final else len(lines) - 1):
        line = whole[index]
        if not line.strip():
            continue
        indent = len(_indent_of(line))
        floor = indent if floor is None else floor
        # A Python block header must be followed by a deeper line; one that is not has lost the indentation.
        if opener is not None and indent <= len(_indent_of(opener)):
            return _Fitted("\n".join(lines[:index]).rstrip(), True)
        opener = line if language == "python" and line.rstrip().endswith(":") else None
        # The cursor's own line counts as nearby for the lines after it, never for itself.
        nearby = above if index == 0 else [*above, typed.strip()]
        written = lines[index].strip()
        after_blank = index > 0 and not whole[index - 1].strip()
        if (written and _copies_nearby(line, nearby, below, language)) or (after_blank and indent < floor):
            return _Fitted("\n".join(lines[:index]).rstrip(), True)
    text = "\n".join(lines)
    return _Fitted(text.rstrip() if final else text, False)


def _finish(text: str, prefix: str, suffix: str, language: str, final: bool) -> _Fitted:
    fitted = fit_to_cursor(text, prefix, suffix, language, final)
    fitted.text = _trim_suffix_overlap(fitted.text, suffix)
    # Only blanks is no suggestion: it would show as an empty ghost that Tab accepts.
    if not fitted.text.strip() or _repeats_what_is_typed(fitted.text, prefix):
        fitted.text = ""
    return fitted


def _starts_a_line_of_its_own(text: str, prefix: str) -> bool:
    """True when a reply to a cursor after typed text opens with that line's whole indentation.

    A chat model that loses track of what is typed writes a fresh line, indentation and all, with
    no newline before it; inserted after the typed text it lands in the middle of the line.
    """
    typed = prefix.rsplit("\n", 1)[-1]
    indent = _indent_of(typed)
    return bool(typed.strip()) and len(indent) >= 2 and text.startswith(indent)


def _clean_chat(raw: str, prefix: str, suffix: str, language: str, final: bool) -> _Fitted:
    if _NO_COMPLETION_RE.search(raw):
        return _Fitted("", True)
    if _replacement_body(raw) is not None:
        return _Fitted("", False)
    text = _strip_markup(raw, prefix)
    if _rewrites_word_before_cursor(text, prefix) or _starts_a_line_of_its_own(text, prefix):
        return _Fitted("", False)
    # A closed answer is a whole one, even while the model goes on writing after it.
    closed = _COMPLETION_CLOSE in raw
    fitted = _finish(text, prefix, suffix, language, final or closed)
    fitted.ended = fitted.ended or closed
    return fitted


def _clean_fim(raw: str, prefix: str, suffix: str, language: str, final: bool) -> _Fitted:
    return _finish(_cut_tool_markup(raw)[:MAX_COMPLETION_CHARS], prefix, suffix, language, final)


def clean_model_output(raw: str, prefix: str, suffix: str = "", language: str = "") -> str:
    """The text a whole chat reply inserts at the cursor."""
    return _clean_chat(raw, prefix, suffix, language, final=True).text


def clean_fim_output(raw: str, prefix: str, suffix: str = "", language: str = "") -> str:
    """The text a whole fill-in-the-middle reply inserts at the cursor."""
    return _clean_fim(raw, prefix, suffix, language, final=True).text


def _replacement_body(raw: str) -> str | None:
    body = _unfence(_cut_tool_markup(_unwrap_completion(raw))).lstrip()
    return body if body.startswith(_REPLACE_OPEN) else None


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def parse_replacement(raw: str, request: CompletionRequest) -> Replacement | str | None:
    """The replacement a reply asks for, or None when it is not one.

    The old text is the model's quotation; it is only believed where it really
    stands on the cursor's line (the nearest place, when it occurs twice), which
    also fixes how far it reaches to each side of the cursor.

    A reply that keeps everything left of the cursor does not delete it: the model has
    retyped the line to add to it, which is a continuation, or a replacement of the
    right side only.
    """
    body = _replacement_body(raw)
    if body is None or _NO_COMPLETION_RE.search(raw):
        return None
    old, with_marker, rest = body[len(_REPLACE_OPEN):].removeprefix("\n").partition(_REPLACE_WITH)
    if not with_marker:
        return None
    new = _cut_tool_markup(rest.partition(_REPLACE_END)[0])
    # Editors take a replaced range on one line; the new text may have many.
    if not old or "\n" in old or old == new or len(new) > MAX_COMPLETION_CHARS:
        return None
    left = request.prefix.rsplit("\n", 1)[-1]
    line = left + request.suffix.split("\n", 1)[0]
    start = _nearest_occurrence(line, old, len(left))
    if start is None:
        return None
    end = start + len(old)
    if start <= len(left) <= end:
        return _keep_typed_text(old, new, len(left) - start)
    return Replacement(_signed_utf16(line, start, len(left)), _signed_utf16(line, len(left), end), new)


def _nearest_occurrence(line: str, old: str, cursor: int) -> int | None:
    best: tuple[int, int] | None = None
    start = line.find(old)
    while start != -1:
        distance = max(start - cursor, cursor - (start + len(old)), 0)
        if best is None or distance < best[0]:
            best = (distance, start)
        start = line.find(old, start + 1)
    return None if best is None else best[1]


def _signed_utf16(text: str, a: int, b: int) -> int:
    """UTF-16 units from ``a`` to ``b``, negative when ``b`` lies before ``a``."""
    return _utf16_len(text[a:b]) if a <= b else -_utf16_len(text[b:a])


def _keep_typed_text(old: str, new: str, split: int) -> Replacement | str:
    typed, rest = old[:split], old[split:]
    if not typed or not new.startswith(typed):
        return Replacement(_utf16_len(typed), _utf16_len(rest), new)
    if not rest:
        return new[split:]
    return Replacement(0, _utf16_len(rest), new[split:])


def _resolve_provider() -> str:
    provider = os.getenv("AGENT_LLM_PROVIDER") or get_saved_provider_or_none()
    if not provider:
        raise CompletionError(
            "No provider is configured. Run Kvist once in a terminal to choose one."
        )
    return normalize_provider(provider)


def _saved_models(provider: str) -> dict[str, str]:
    if not is_custom_provider(provider):
        return get_saved_models(provider)
    info = get_custom_provider_by_name(extract_custom_provider_name(provider)) or {}
    models = info.get("models")
    return models if isinstance(models, dict) else {}


def _no_interactive_secret(_label: str) -> str:
    # Nobody can answer a prompt here; an empty answer makes
    # ensure_provider_credentials raise its "X is required" error.
    return ""


def completion_target() -> tuple[str, str]:
    """Provider and fast model that a completion request would use right now."""
    provider = _resolve_provider()
    models, _warnings = resolve_models_for_provider(provider, _saved_models(provider))
    model = models.get("fast", "")
    if not model:
        raise CompletionError(
            "No fast model is configured for this provider. Set one with /models."
        )
    return provider, model


def _build_caller() -> tuple[_ModelCaller, str]:
    provider, model = completion_target()

    credentials = ensure_provider_credentials(
        provider=provider,
        validation_model=model,
        required_keys=required_secret_keys_for_provider(provider, [model]),
        skip_validation=True,
        prompt_secret_fn=_no_interactive_secret,
    )
    if provider == FREEFLOW_PROVIDER:
        credentials.update(load_available_credentials(("gemini_api_key", "groq_api_key")))

    config = AgentConfig(
        provider=provider,
        fast_model=model,
        smart_model=model,
        persist_logs=False,
        stream=False,
        reasoning_effort="false",
    )
    apply_api_settings(config)
    client = create_llm_client(provider=provider, credentials=credentials)
    return _ModelCaller(client=client, config=config, _ui=_StderrUI()), model


# Names for "as little reasoning as the model allows", lowest first, tried in turn on a rejection.
# "instant" is how Inception's Mercury spells what OpenAI calls "none".
_EFFORT_LADDER = ("none", "minimal", "instant", "low")


def _request_completion(caller: _ModelCaller, model: str, messages: list[dict], stream: bool) -> Any:
    # Completion has its own latency policy, independent of chat's /effort or env.
    kwargs: dict[str, Any] = {
        "model": model, "messages": redact_value(messages),
        "timeout": min(caller.config.api_timeout, 4.0),
    }
    if stream:
        kwargs["stream"] = True
    merge_reasoning_kwargs(kwargs, caller.config.provider, "false")
    if kwargs.get("reasoning_effort") == "minimal":
        kwargs["reasoning_effort"] = "none"
    while True:
        try:
            return caller.client.chat.completions.create(**kwargs)
        except Exception as error:
            if not is_reasoning_error(error):
                raise
            # A model may require reasoning. Try its lowest supported effort,
            # and only omit the control if the endpoint rejects it altogether.
            effort = kwargs.get("reasoning_effort")
            if effort in _EFFORT_LADDER[:-1]:
                kwargs["reasoning_effort"] = _EFFORT_LADDER[_EFFORT_LADDER.index(effort) + 1]
                continue
            stripped = strip_reasoning_kwargs(kwargs)
            if stripped == kwargs:
                raise
            kwargs = stripped


class CompletionStreamCleaner:
    """Applies ``clean_model_output`` (or, for a fill-in-the-middle reply, ``clean_fim_output``)
    to a reply that arrives in pieces.

    Cleaning is a function of the whole reply, so only whole lines are released: the line still
    being written may yet turn out to be leaked markup, the no-completion marker, a copy of the
    line above, or end with text the file already has after the cursor. A chat reply is also held
    while it could still be an echo of the prefix, an opening code fence, a replacement or a first
    word that rewrites the one before the cursor.
    """

    def __init__(self, prefix: str, suffix: str = "", language: str = "", fim: bool = False) -> None:
        self._prefix = prefix
        self._suffix = suffix
        self._language = language
        self._fim = fim
        self._echo_starts = tuple(text for text, _ in _echo_candidates(prefix))
        self._raw = ""
        self.emitted = 0
        # Nothing the model still writes can be used: its stream may be closed.
        self.ended = False

    @property
    def raw(self) -> str:
        return self._raw

    def feed(self, piece: str) -> str:
        self._raw += piece
        if not self._fim and self._is_undecided():
            return ""
        return self._new_text(final=False)

    def finish(self) -> str:
        return self._new_text(final=True)

    def _is_undecided(self) -> bool:
        if _COMPLETION_CLOSE in self._raw:
            return False
        if _COMPLETION_OPEN.startswith(self._raw.lstrip()):
            return True
        body = _unwrap_completion(self._raw)
        stripped = body.lstrip()
        if stripped.startswith("```") or "```".startswith(stripped):
            return True
        if _REPLACE_OPEN.startswith(stripped) or _replacement_body(self._raw) is not None:
            return True
        if any(start.startswith(body) for start in self._echo_starts):
            return True
        # The first word is not known until a character that ends it arrives.
        return self.emitted == 0 and _WORD_AT_START_RE.fullmatch(_strip_markup(self._raw, self._prefix)) is not None

    def _new_text(self, final: bool) -> str:
        clean = _clean_fim if self._fim else _clean_chat
        fitted = clean(self._raw, self._prefix, self._suffix, self._language, final)
        self.ended = fitted.ended
        text = fitted.text
        if not (final or fitted.ended):
            text = text[: max(text.rfind("\n"), 0)].rstrip()
        fresh = text[self.emitted:]
        self.emitted = max(self.emitted, len(text))
        return fresh


@dataclass(slots=True, frozen=True)
class FimEndpoint:
    url: str
    model: str


def fim_endpoint(client: Any) -> FimEndpoint | None:
    """The fill-in-the-middle endpoint of the API ``client`` talks to, when the catalog names one."""
    if not isinstance(client, openai.OpenAI):
        return None
    entry = CATALOG["fim_endpoints"].get(client.base_url.host)
    return FimEndpoint(entry["url"], entry["model"]) if isinstance(entry, dict) else None


def _chat_delta(chunk: Any) -> str | None:
    delta = safe_extract_stream_delta(chunk)
    return getattr(delta, "content", None) if delta is not None else None


def _fim_text(chunk: Any) -> str | None:
    choices = chunk.get("choices") if isinstance(chunk, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    text = first.get("text") if isinstance(first, dict) else None
    return text if isinstance(text, str) else None


def _stream_pieces(stream: Any, text_of: Callable[[Any], str | None]) -> Iterator[str]:
    try:
        for chunk in stream:
            piece = text_of(chunk)
            if piece:
                yield piece
    finally:
        close = getattr(stream, "close", None)
        if close is not None:
            close()


_streaming_asked: set[str] = set()


def _learn_streaming_in_background(caller: _ModelCaller, model: str) -> None:
    """The person is typing: a provider nobody has asked is checked beside them, once per process."""
    provider = caller.config.provider
    if provider in _streaming_asked or streaming_check.verdict(provider) is not None:
        return
    _streaming_asked.add(provider)

    def learn() -> None:
        try:
            streaming_check.learn(
                provider, lambda stream: _request_completion(caller, model, streaming_check.QUESTION, stream=stream)
            )
        except Exception as error:
            caller._ui.debug_print(f"[streaming] no answer to the check: {redact_text(str(error))}")

    threading.Thread(target=learn, name="kvist-streaming-check", daemon=True).start()


def _chat_pieces(caller: _ModelCaller, model: str, messages: list[dict]) -> Iterator[str]:
    provider = caller.config.provider
    if not provider_supports_streaming(provider):
        response = _request_completion(caller, model, messages, stream=False)
        yield safe_extract_completion_content(response, provider, model) or ""
        _learn_streaming_in_background(caller, model)
        return
    yield from _stream_pieces(_request_completion(caller, model, messages, stream=True), _chat_delta)


def _fim_pieces(caller: _ModelCaller, endpoint: FimEndpoint, prefix: str, suffix: str) -> Iterator[str]:
    body = {
        "model": endpoint.model,
        "prompt": redact_text(prefix),
        "suffix": redact_text(suffix),
        "max_tokens": FIM_MAX_TOKENS,
        "stream": True,
    }
    stream = caller.client.post(
        endpoint.url,
        body=body,
        cast_to=object,
        stream=True,
        stream_cls=openai.Stream[object],
        options={"timeout": min(caller.config.api_timeout, 4.0)},
    )
    yield from _stream_pieces(stream, _fim_text)


def _system_prompt(request: CompletionRequest) -> str:
    base = _load_role_prompt("complete")
    if not request.edits:
        return base
    # The base rule forbids touching the word before the cursor; the replacement section lifts it,
    # and a model shown both follows the stricter one.
    kept = [line for line in base.splitlines() if not line.startswith(_INSERT_ONLY_RULE)]
    return "\n".join(kept) + "\n\n" + _load_role_prompt("complete_replace")


def prepare_completion(request: CompletionRequest, workspace: Path) -> list[dict]:
    target_file = _resolve_target_file(workspace, request.file_path)
    raw_imports = extract_raw_imports(request.prefix[:IMPORT_SCAN_CHARS], request.language)
    resolved_imports = resolve_project_imports(workspace, target_file, raw_imports, request.language)
    plugin_api = is_plain_plugin(request, target_file, workspace, raw_imports)
    return [
        {"role": "system", "content": _system_prompt(request)},
        *_example_turns(),
        {"role": "user", "content": build_user_prompt(request, resolved_imports, plugin_api)},
    ]


def iter_completion(
    caller: _ModelCaller,
    model: str,
    request: CompletionRequest,
    messages: list[dict],
    should_stop: Callable[[], bool] = lambda: False,
) -> Iterator[str | Replacement]:
    """Yield the completion text in pieces as the model produces it.

    Where the provider's API has a fill-in-the-middle endpoint (``fim_endpoints`` in the
    catalog), the code around the cursor goes there and ``messages`` is not used; otherwise
    ``messages`` goes to the chat endpoint. Providers without verified chat streaming answer
    with one piece. Stops early, closing the provider stream, once ``should_stop`` is true,
    nothing more the model writes could be used, or the reply reaches ``MAX_COMPLETION_CHARS``.
    A replacement is only known once the whole reply is in, so it comes as a single last item.
    """
    provider = caller.config.provider
    fim = fim_endpoint(caller.client)
    prefix, suffix = request.prefix[-MAX_PREFIX_CHARS:], request.suffix[:MAX_SUFFIX_CHARS]
    cleaner = CompletionStreamCleaner(prefix, suffix, request.language, fim=fim is not None)
    try:
        if should_stop():
            return
        pieces = _fim_pieces(caller, fim, prefix, suffix) if fim else _chat_pieces(caller, model, messages)
        with closing(pieces):
            for piece in pieces:
                fresh = cleaner.feed(piece)
                if fresh:
                    yield fresh
                if should_stop():
                    return
                if cleaner.ended or cleaner.emitted >= MAX_COMPLETION_CHARS or len(cleaner.raw) >= 2 * MAX_COMPLETION_CHARS:
                    break
        replacement = parse_replacement(cleaner.raw, request) if request.edits and not fim else None
        if replacement:
            yield replacement
            return
        tail = cleaner.finish()
        if tail:
            yield tail
    # Provider SDKs share no exception base class; this is the same boundary
    # call_model draws, and the error is reported, not swallowed.
    except Exception as error:
        raise CompletionError(_format_llm_error(error, provider)) from error


def generate_completion(payload_text: str, workspace: Path) -> str:
    request = parse_payload(payload_text)
    messages = prepare_completion(request, workspace)
    caller, model = _build_caller()
    return "".join(piece for piece in iter_completion(caller, model, request, messages) if isinstance(piece, str))
