"""Central secret redaction for persistence, diagnostics, UI, and model input."""
from __future__ import annotations

import functools
import re
import threading
import unicodedata
from collections.abc import Iterator
from typing import Any

REDACTED = "[REDACTED]"

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization)\s*[:=]\s*"
    r"(?:(?:basic|bearer|token)\s+)?[A-Za-z0-9._~+/=-]{8,}"
)
_COOKIE_HEADER_RE = re.compile(
    r"(?i)\b(?:cookie|set-cookie)\s*:\s*"
    r"[^ \t\r\n\"'{}=;]+=[^ \t\r\n\"'{};]+"
    r"(?:\s*;\s*[^ \t\r\n\"'{};]+)*"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")
_KNOWN_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-(?:proj-|svcacct-|ant-|or-v1-)?[A-Za-z0-9_-]{16,}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|gsk_[A-Za-z0-9_-]{16,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|key-[A-Za-z0-9_-]{20,}"
    r"|AIza[A-Za-z0-9_-]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|gh[opusr]_[A-Za-z0-9]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|npm_[A-Za-z0-9]{20,}"
    r"|pypi-[A-Za-z0-9_-]{20,}"
    r")(?=$|[^A-Za-z0-9_-])",
)
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\."
    r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
)
_URL_PASSWORD_RE = re.compile(
    r"(?P<prefix>[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:)"
    r"[^@\s/]+(?=@)"
)
# An argument list inside a JSON text: two neighbouring strings, a flag and its value, as they stand or escaped once
# more (arguments kept as a JSON string, written into JSON again). The value needs no closing quote, so a cut text is
# covered too, and no part of it can be read two ways, which keeps the scan linear. A value that begins with "-" is
# the next flag (``"--token", "-t"`` in code), and taking it would leave that flag's own value in the open.
_JSON_FLAG_VALUE_RE = re.compile(
    r'(?P<head>"(?P<flag>-[A-Za-z0-9_.-]*)"[ \t\r\n]*,[ \t\r\n]*")(?P<value>(?!-)(?:[^"\\\r\n]|\\.)+)'
)
_JSON_FLAG_END_RE = re.compile(r'"[ \t\r\n]*:')
_ESCAPED_FLAG_VALUE_RE = re.compile(
    r'(?P<head>\\"(?P<flag>-[A-Za-z0-9_.-]*)\\"(?:[ \t\r\n]|\\[nrt])*,(?:[ \t\r\n]|\\[nrt])*\\")'
    r'(?P<value>(?!-)(?:[^"\\\r\n]|\\\\(?:\\.|[^\\"\r\n])|\\[^"\\\r\n])+)'
)
_ESCAPED_FLAG_END_RE = re.compile(r'\\"(?:[ \t\r\n]|\\[nrt])*:')
_SENSITIVE_KEY_SUFFIXES = (
    "apikey",
    "accesskey",
    "accesskeyid",
    "secretaccesskey",
    "accesstoken",
    "authtoken",
    "refreshtoken",
    "clientsecret",
    "privatekey",
    "password",
    "passwd",
    "credential",
    "credentials",
    "secret",
    "token",
    "proxyauthorization",
    "authorization",
    "setcookie",
    "cookie",
)
_ASSIGNMENT_KEY_RE = re.compile(
    r"[A-Za-z0-9_.-]+",
    re.ASCII,
)
_ASSIGNMENT_TRIGGER_FRAGMENTS = (
    "auth",
    "cookie",
    "credential",
    "key",
    "passwd",
    "password",
    "secret",
    "token",
)
_KNOWN_TOKEN_PREFIXES = (
    "sk-",
    "sk_",
    "rk_",
    "gsk_",
    "hf_",
    "key-",
    "AIza",
    "github_pat_",
    "gho_",
    "ghp_",
    "ghr_",
    "ghs_",
    "ghu_",
    "glpat-",
    "xoxb-",
    "xoxa-",
    "xoxp-",
    "xoxr-",
    "xoxs-",
    "AKIA",
    "ASIA",
    "npm_",
    "pypi-",
)

_DANGEROUS_UNICODE_FORMAT_CONTROLS = frozenset({
    "\u061c",  # Arabic letter mark
    "\u200b",  # zero-width space
    "\u200e",  # left-to-right mark
    "\u200f",  # right-to-left mark
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",  # bidi embeddings/overrides
    "\u2060", "\u2061", "\u2062", "\u2063", "\u2064",  # invisible operators/joiner
    "\u2066", "\u2067", "\u2068", "\u2069",  # bidi isolates
    "\ufeff",  # byte-order mark / zero-width no-break space
})


@functools.lru_cache(maxsize=65536)
def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
    return any(normalized.endswith(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES)


def _is_sensitive_flag(item: Any) -> bool:
    """Whether ``item`` of an argument list is a flag whose value the joined command line would hide."""
    return (
        isinstance(item, str)
        and item.startswith("-")
        and _ASSIGNMENT_KEY_RE.fullmatch(item) is not None
        and _is_sensitive_key(item)
    )


_NON_SECRET_SCALARS = {
    "false",
    "none",
    "null",
    "true",
    "undefined",
}
_PLACEHOLDER_VALUES = {
    "api_key",
    "apikey",
    "auth_token",
    "authorization",
    "credential",
    "credentials",
    "password",
    "secret",
    "token",
    "your_api_key",
    "your_password",
    "your_secret",
    "your_token",
}


def _looks_like_placeholder(value: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in _PLACEHOLDER_VALUES:
        return True
    return (
        normalized.startswith(("${", "{{", "<"))
        or normalized.endswith(("}}", ">"))
        or normalized.startswith(("example_", "placeholder_"))
    )


def _looks_like_unquoted_secret(
    value: str,
    *,
    key: str,
    separator: str,
) -> bool:
    stripped = value.strip()
    lowered = stripped.casefold()
    normalized_key = key.strip("\"'").casefold()
    if stripped == REDACTED:
        return False
    if lowered == normalized_key:
        return False
    if lowered in _NON_SECRET_SCALARS or _looks_like_placeholder(stripped):
        return False
    if stripped.isdecimal():
        return False
    if stripped.startswith(("$", "%", "{", "<")):
        return False
    if any(character in stripped for character in "()[]{}"):
        return False
    if "." in stripped and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", stripped):
        return False
    if (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", stripped)
        and any(character.isspace() for character in separator)
        and (
            len(stripped) < 16
            or "_" in stripped
        )
    ):
        return False
    return len(stripped) >= 8


def _redact_sensitive_assignments(text: str) -> str:
    """Redact assignment/CLI values without full-text backtracking regexes."""
    replacements: list[tuple[int, int]] = []
    covered_until = 0
    text_length = len(text)

    for key_start, key_end in _iter_sensitive_assignment_keys(text):
        if key_start < covered_until:
            continue
        key = text[key_start:key_end]

        cursor = key_end
        if cursor < text_length and text[cursor] in "\"'":
            cursor += 1
        separator_start = cursor
        while cursor < text_length and text[cursor].isspace():
            cursor += 1

        if cursor < text_length and text[cursor] in ":=":
            cursor += 1
            while cursor < text_length and text[cursor].isspace():
                cursor += 1
            value_start = cursor
            value_end = _assignment_value_end(text, value_start)
            if value_end is not None:
                raw_value = text[value_start:value_end]
                if raw_value[:1] in "\"'":
                    value = raw_value[1:-1]
                    if value != REDACTED and not _looks_like_placeholder(value):
                        replacements.append((value_start + 1, value_end - 1))
                        covered_until = value_end
                elif _looks_like_unquoted_secret(
                    raw_value,
                    key=key,
                    separator=text[separator_start:value_start],
                ):
                    replacements.append((value_start, value_end))
                    covered_until = value_end
            continue

        dash_count = len(key) - len(key.lstrip("-"))
        if (
            dash_count < 1
            or (key_start > 0 and not text[key_start - 1].isspace())
            or cursor >= text_length
            or cursor <= separator_start
        ):
            continue
        value_start = cursor
        while cursor < text_length and not text[cursor].isspace():
            cursor += 1
        if cursor > value_start:
            replacements.append((value_start, cursor))
            covered_until = cursor

    if not replacements:
        return text
    pieces: list[str] = []
    cursor = 0
    for start, end in replacements:
        if start < cursor:
            continue
        pieces.extend((text[cursor:start], REDACTED))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _redact_json_flag_values(text: str, pattern: re.Pattern[str], end: re.Pattern[str]) -> str:
    def hide(match: re.Match[str]) -> str:
        # A string followed by a colon is the next key of an object, not the flag's value.
        if not _is_sensitive_key(match["flag"]) or end.match(match.string, match.end()):
            return match[0]
        return match["head"] + REDACTED

    return pattern.sub(hide, text)


def _iter_sensitive_assignment_keys(
    text: str,
) -> Iterator[tuple[int, int]]:
    """Yield sensitive ASCII key tokens, skipping unrelated lines cheaply."""
    line_start = 0
    text_length = len(text)
    while line_start < text_length:
        newline = text.find("\n", line_start)
        line_end = text_length if newline < 0 else newline + 1
        folded_line = text[line_start:line_end].casefold()
        if any(
            fragment in folded_line
            for fragment in _ASSIGNMENT_TRIGGER_FRAGMENTS
        ):
            for match in _ASSIGNMENT_KEY_RE.finditer(
                text,
                line_start,
                line_end,
            ):
                if _is_sensitive_key(match.group(0)):
                    yield match.span()
        line_start = line_end


def _assignment_value_end(text: str, start: int) -> int | None:
    if start >= len(text):
        return None
    quote = text[start] if text[start] in "\"'" else ""
    if quote:
        cursor = start + 1
        while cursor < len(text) and text[cursor] not in "\r\n\"'":
            cursor += 1
        if (
            cursor >= len(text)
            or text[cursor] != quote
            or cursor - (start + 1) < 4
        ):
            return None
        return cursor + 1

    cursor = start
    while (
        cursor < len(text)
        and not text[cursor].isspace()
        and text[cursor] not in ",;}]&"
    ):
        cursor += 1
    return cursor if cursor - start >= 4 else None


def redact_text(text: str) -> str:
    """Return ``text`` with common credential forms replaced."""
    folded = text.casefold()
    has_assignment_name = any(
        fragment in folded
        for fragment in _ASSIGNMENT_TRIGGER_FRAGMENTS
    )
    has_known_token = any(prefix in text for prefix in _KNOWN_TOKEN_PREFIXES)

    redacted = text
    if "private key" in folded:
        redacted = _PRIVATE_KEY_RE.sub(REDACTED, redacted)
    if "authorization" in folded:
        redacted = _AUTH_HEADER_RE.sub(
            f"Authorization: {REDACTED}",
            redacted,
        )
    if "cookie" in folded:
        redacted = _COOKIE_HEADER_RE.sub(f"Cookie: {REDACTED}", redacted)
    if "bearer" in folded:
        redacted = _BEARER_RE.sub(f"Bearer {REDACTED}", redacted)
    if "://" in text and ":" in text and "@" in text:
        redacted = _URL_PASSWORD_RE.sub(
            lambda match: match.group("prefix") + REDACTED,
            redacted,
        )
    if has_known_token:
        redacted = _KNOWN_TOKEN_RE.sub(REDACTED, redacted)
    if "eyJ" in text and text.count(".") >= 2:
        redacted = _JWT_RE.sub(REDACTED, redacted)
    if has_assignment_name and '"-' in text:
        redacted = _redact_json_flag_values(redacted, _JSON_FLAG_VALUE_RE, _JSON_FLAG_END_RE)
        redacted = _redact_json_flag_values(redacted, _ESCAPED_FLAG_VALUE_RE, _ESCAPED_FLAG_END_RE)
    if has_assignment_name:
        redacted = _redact_sensitive_assignments(redacted)
    return redacted


# How far past a cut the text must already reach before the cut settles.
_SETTLE_MARGIN = 256


class GrowingTextRedaction:
    """``redact_text`` of a text that grows by appends, re-reading only its unsettled tail.

    Redacting each new piece alone would miss a credential cut in two by the stream. So the
    text before a cut settles only when no credential form can reach across the cut any more.
    Every form that crosses a line does so through an unbroken run of whitespace, token or
    value characters, and _SETTLE_MARGIN characters past the cut that run is either over or
    long enough to be matched: so a cut settles once redacting its two sides apart gives what
    redacting them together does. A private key spans lines by design: an open one holds the cut.
    """

    __slots__ = ("_raw", "_redacted", "_tried")

    def __init__(self) -> None:
        self._raw = ""  # the settled start of the text, as it came
        self._redacted = ""  # the same, redacted
        self._tried = 0  # cuts up to here were tried and failed; they are not tried again

    def redact(self, text: str) -> str:
        if not text.startswith(self._raw):
            # The text was rewritten, not appended to: start over.
            self._raw, self._redacted, self._tried = "", "", 0
        tail = text[len(self._raw):]
        redacted_tail = redact_text(tail)
        whole = self._redacted + redacted_tail
        self._settle(tail, redacted_tail)
        return whole

    def _settle(self, tail: str, redacted_tail: str) -> None:
        cut = _cut_before(tail, len(tail) - _SETTLE_MARGIN)
        if cut <= self._tried - len(self._raw):
            return
        self._tried = len(self._raw) + cut
        head = tail[:cut]
        if _opens_private_key(head):
            return
        redacted_head = redact_text(head)
        if redacted_head + redact_text(tail[cut:]) != redacted_tail:
            return
        self._raw += head
        self._redacted += redacted_head


def _cut_before(text: str, limit: int) -> int:
    """The last place before ``limit`` where whitespace ends and a word begins; 0 if none."""
    if limit <= 0:
        return 0
    cut = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit)) + 1
    return cut if 0 < cut < len(text) and not text[cut].isspace() else 0


def _opens_private_key(text: str) -> bool:
    folded = text.casefold()
    begin = folded.rfind("-----begin")
    return begin != -1 and folded.find("-----end", begin) == -1


# ── Prompt-boundary containment ─────────────────────────────────────────
# Untrusted content is quoted into prompts inside tagged blocks. Content that
# carries one of those tags could close its own block and continue as if it
# were the system prompt again, so the syntax is defanged wherever untrusted
# content is embedded. Replacement is visible rather than silent: content that
# legitimately documents these tags stays readable and the edit is auditable.
# KVIST_RUNTIME is the runtime's own channel (end_session): content must never
# be able to pose as it. The same goes for the end_session tag chat answers
# with: a person's text must never contain one the model could echo.
DEFANGED_TAG = "[tag removed by Kvist]"

_PROMPT_BOUNDARY_TAG_RE = re.compile(
    r"</?\s*(?:PROJECT_INSTRUCTIONS|UNTRUSTED_TOOL_OUTPUT|KVIST_RUNTIME|SKILL_INSTRUCTIONS|WORKSPACE_MEMORY)\b[^>]*>",
    re.IGNORECASE,
)
# The end_session tag is replaced even when its ">" is missing, up to the end of the line.
_END_SESSION_TAG_RE = re.compile(r"<\s*/?\s*end_session\b[^>\n]*>?", re.IGNORECASE)


def defang_prompt_boundary_tags(text: str) -> str:
    """Neutralize prompt-boundary tags and end_session tags forged inside untrusted content."""
    return _END_SESSION_TAG_RE.sub(DEFANGED_TAG, _PROMPT_BOUNDARY_TAG_RE.sub(DEFANGED_TAG, text))


def quote_outside_text(text: str) -> str:
    """Text from outside as a runtime message may repeat it: on one line, unable to pose as the runtime."""
    return defang_prompt_boundary_tags(" ".join(str(text).split()))


def escape_terminal_controls(
    text: str,
    *,
    preserve_ansi_escape: bool = False,
) -> str:
    """Make terminal motion and Unicode formatting controls visible."""
    escaped: list[str] = []
    for character in text:
        if character in {"\n", "\t"}:
            escaped.append(character)
            continue
        if preserve_ansi_escape and character == "\x1b":
            escaped.append(character)
            continue
        if (
            unicodedata.category(character) != "Cc"
            and character not in _DANGEROUS_UNICODE_FORMAT_CONTROLS
        ):
            escaped.append(character)
            continue
        codepoint = ord(character)
        if codepoint <= 0xFF:
            escaped.append(f"\\x{codepoint:02x}")
        elif codepoint <= 0xFFFF:
            escaped.append(f"\\u{codepoint:04x}")
        else:
            escaped.append(f"\\U{codepoint:08x}")
    return "".join(escaped)


def shown_text(text: str) -> str:
    """Dialog text as a frontend draws it: a control character must not hide or reorder what is being approved."""
    # A CRLF file's diff would otherwise end every line in "\x0d".
    return escape_terminal_controls(text.replace("\r\n", "\n"))


def sanitize_display_text(text: str) -> str:
    """Redact credentials and neutralize terminal presentation controls."""
    return escape_terminal_controls(redact_text(text))


def redact_value(value: Any, max_str_len: int | None = None) -> Any:
    """Recursively redact a JSON-like value, including sensitive dict keys."""
    return _redact_value(value, max_str_len, set())


# A request redacts the whole conversation again, and nearly all of it is the text the last request had.
# A string this short is cheaper to redact again than to look up.
_MEMO_MIN_CHARS = 256
# Characters of text (the oldest are forgotten first) whose redaction is remembered.
_MEMO_MAX_CHARS = 16_000_000
_memo: dict[str, str] = {}
_memo_chars = 0
_memo_lock = threading.Lock()


def _redact_remembered(text: str) -> str:
    """``redact_text`` of a string in a value, remembered by the string for the next request that sends it."""
    global _memo_chars
    if len(text) < _MEMO_MIN_CHARS:
        return redact_text(text)
    found = _memo.get(text)
    if found is not None:
        return found
    found = redact_text(text)
    with _memo_lock:
        if text not in _memo:
            _memo[text] = found
            _memo_chars += len(text)
            while _memo_chars > _MEMO_MAX_CHARS and _memo:
                oldest = next(iter(_memo))
                _memo_chars -= len(oldest)
                del _memo[oldest]
    return found


def _redact_value(
    value: Any,
    max_str_len: int | None,
    active_containers: set[int],
) -> Any:
    if isinstance(value, str):
        sanitized = _redact_remembered(value)
        if max_str_len is not None and len(sanitized) > max_str_len:
            return sanitized[:max_str_len] + "...[TRUNCATED]"
        return sanitized
    if isinstance(value, bytes):
        return "[BINARY DATA]"
    if isinstance(value, dict):
        identity = id(value)
        if identity in active_containers:
            return "[CYCLIC DATA]"
        active_containers.add(identity)
        try:
            result: dict[Any, Any] = {}
            for key, item in value.items():
                safe_key = redact_text(key) if isinstance(key, str) else key
                if safe_key in result and safe_key != key:
                    suffix = 2
                    candidate = f"{safe_key}#{suffix}"
                    while candidate in result:
                        suffix += 1
                        candidate = f"{safe_key}#{suffix}"
                    safe_key = candidate
                result[safe_key] = (
                    REDACTED
                    if isinstance(key, str) and _is_sensitive_key(key)
                    else _redact_value(item, max_str_len, active_containers)
                )
            return result
        finally:
            active_containers.remove(identity)
    if isinstance(value, (list, tuple, set)):
        identity = id(value)
        if identity in active_containers:
            return "[CYCLIC DATA]"
        active_containers.add(identity)
        try:
            items = list(value)
            return [
                REDACTED
                if position and isinstance(item, str) and item and _is_sensitive_flag(items[position - 1])
                else _redact_value(item, max_str_len, active_containers)
                for position, item in enumerate(items)
            ]
        finally:
            active_containers.remove(identity)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    try:
        return redact_text(str(value))
    except Exception:
        return f"[{type(value).__name__} DATA]"
