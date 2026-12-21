from __future__ import annotations

import json
import time

import pytest

from kernel.sandbox.redaction import (
    REDACTED,
    GrowingTextRedaction,
    escape_terminal_controls,
    redact_text,
    redact_value,
    sanitize_display_text,
)


def test_redact_text_covers_quoted_cli_and_url_credentials():
    synthetic = "synthetic-secret-value"
    message = (
        f'password="{synthetic} with spaces" '
        f"--api-key {synthetic} "
        f"https://user:{synthetic}@example.test/path"
    )

    redacted = redact_text(message)

    assert synthetic not in redacted
    assert redacted.count(REDACTED) == 3


def test_display_sanitizer_redacts_and_makes_controls_visible():
    synthetic = "sk-proj-" + "x" * 24
    original = f"Bearer {synthetic}\x1b[2J\u202ehidden\x08"

    sanitized = sanitize_display_text(original)

    assert synthetic not in sanitized
    assert "\x1b" not in sanitized
    assert "\u202e" not in sanitized
    assert "\x08" not in sanitized
    assert "\\x1b" in sanitized
    assert "\\u202e" in sanitized
    assert "\\x08" in sanitized
    assert escape_terminal_controls("line\n\tvalue") == "line\n\tvalue"
    assert sanitize_display_text("family 👨‍👩‍👧") == "family 👨‍👩‍👧"


def test_redact_value_handles_sensitive_camelcase_keys_and_secret_keys():
    synthetic_token = "sk-proj-" + "a" * 24
    payload = {
        "apiKey": "arbitrary credential",
        "Authorization": "arbitrary authorization",
        synthetic_token: "mapped value",
        "nested": [{"clientSecret": "another credential"}],
    }

    redacted = redact_value(payload)
    serialized = repr(redacted)

    assert synthetic_token not in serialized
    assert "arbitrary credential" not in serialized
    assert "arbitrary authorization" not in serialized
    assert "another credential" not in serialized


def test_redact_value_preserves_non_secret_token_metrics():
    payload = {
        "token_budget": 4096,
        "max_tokens": 8192,
        "input_tokens": 128,
    }

    assert redact_value(payload) == payload


def test_redact_value_safely_stringifies_unknown_objects():
    class Diagnostic:
        def __str__(self) -> str:
            return "Authorization: Bearer synthetic-value-123456"

    assert redact_value(Diagnostic()) == "Authorization: [REDACTED]"


def test_redaction_is_idempotent():
    original = "Authorization: Bearer synthetic-value-123456"
    once = redact_text(original)

    assert redact_text(once) == once


def test_redaction_preserves_common_source_expressions():
    source = (
        'token = os.environ.get("TOKEN")\n'
        "api_key = settings.API_KEY\n"
        "credentials: dict[str, str]\n"
        "is_password=True\n"
        "max_tokens=8192\n"
    )

    assert redact_text(source) == source


def test_spaced_high_entropy_assignment_is_still_redacted():
    synthetic = "AbCdEf0123456789AbCdEf0123456789"

    redacted = redact_text(f"api_key = {synthetic}")

    assert synthetic not in redacted
    assert REDACTED in redacted


def test_long_prefixed_sensitive_key_is_not_a_redaction_bypass():
    synthetic = "AbCdEf0123456789AbCdEf0123456789"
    key = ("ordinaryprefix" * 100) + "_access_token"

    assignment = redact_text(f"{key}={synthetic}")
    unusual_cli = redact_text(f"----{key} {synthetic}")

    assert synthetic not in assignment
    assert assignment == f"{key}={REDACTED}"
    assert synthetic not in unusual_cli
    assert unusual_cli == f"----{key} {REDACTED}"


def test_megabyte_text_redaction_remains_bounded_and_finds_tail_secret():
    synthetic = "AbCdEf0123456789AbCdEf0123456789"
    message = ("ordinary multilingual text 🌲\n" * 35_000) + (
        f"api_key={synthetic}"
    )

    started = time.monotonic()
    redacted = redact_text(message)
    elapsed = time.monotonic() - started

    assert synthetic not in redacted
    assert redacted.endswith(f"api_key={REDACTED}")
    # The regression took multiple seconds per MiB. Keep a generous bound so
    # noisy CI hosts still distinguish the linear implementation.
    assert elapsed < 1.0


# Each form a credential takes across a line, wrapped in prose long enough for cuts to settle.
_SPANNING_SECRETS = (
    "Authorization:\n\n   Bearer abcdefgh1234567890",
    "bearer\n\nqwertyuiop0987654321",
    "Cookie: session=abcd1234\n\n ; other=efgh5678",
    'api_key\n\n=\n\n"synthetic-secret-value"',
    "password =\n\nhunter2hunter2",
    "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEowIBAAKCAQEA0123456789abcdef\n" * 20 + "-----END RSA PRIVATE KEY-----",
    "token: sk-proj-" + "A1b2C3d4" * 40,
)


def test_a_growing_text_is_redacted_as_the_whole_text_wherever_the_pieces_break():
    prose = "the model thinks about the next step in plain words. " * 6
    for secret in _SPANNING_SECRETS:
        text = prose + secret + " " + prose + secret + " " + prose
        for size in (1, 7, 64):
            redaction = GrowingTextRedaction()
            for end in range(size, len(text) + size, size):
                assert redaction.redact(text[:end]) == redact_text(text[:end]), (secret, size, end)


def test_a_rewritten_text_is_redacted_afresh():
    redaction = GrowingTextRedaction()
    redaction.redact("plain words " * 100)
    assert redaction.redact("bearer abcdefgh12345678") == f"Bearer {REDACTED}"


def test_a_growing_text_re_reads_only_its_unsettled_tail():
    redaction = GrowingTextRedaction()
    text = ""
    for _ in range(4000):
        text += "a few plain words of thought "
        redaction.redact(text)
    # Settled text is not read again: only the last stretch past the settle margin is.
    assert len(text) - len(redaction._raw) < 1000


def test_a_long_string_in_a_value_is_redacted_once(monkeypatch):
    from kernel.sandbox import redaction

    seen: list[str] = []
    real = redaction.redact_text
    monkeypatch.setattr(redaction, "redact_text", lambda text: seen.append(text) or real(text))
    long_text = "token = sk-proj-" + "a" * 40 + " " + "filler " * 60
    first = redaction.redact_value([{"content": long_text}])
    again = redaction.redact_value([{"content": long_text}])

    assert first == again
    assert "sk-proj-" not in first[0]["content"]
    assert seen.count(long_text) == 1


def test_the_item_after_a_sensitive_flag_in_an_argument_list_is_redacted():
    command = ["mysql", "--password", "madeUpValue-Qx9", "--api-key", "short", "--user", "ann", "--token"]

    assert redact_value({"command": command}) == {"command": [
        "mysql", "--password", "[REDACTED]", "--api-key", "[REDACTED]", "--user", "ann", "--token",
    ]}
    # Only what the joined command line hides too: a flag, not a word that names a secret.
    assert redact_value(["password", "policy", "-u", "ann:pw", "a --token", "b"]) == [
        "password", "policy", "-u", "ann:pw", "a --token", "b",
    ]


@pytest.mark.parametrize("command", [
    ["mysql", "--password", "madeUpValue-Qx9"], ["x", "--token", 'made"Up\\Value-Qx9'], ["x", "--api-key", "a b Qx9"],
])
def test_the_value_after_a_flag_is_redacted_in_arguments_stored_as_a_json_string(command):
    arguments = json.dumps({"command": command})
    for text in (arguments, json.dumps({"command": command}, indent=2), json.dumps({"arguments": arguments}),
                 json.dumps({"arguments": json.dumps({"command": command}, indent=1)})):
        redacted = redact_text(text)

        assert "Qx9" not in redacted, text
        json.loads(redacted)
    assert json.loads(redact_text(arguments))["command"] == [command[0], command[1], "[REDACTED]"]


@pytest.mark.parametrize("document", [
    {"command": ["curl", "-u", "ann:pw", "--user", "ann"]}, {"flag": "--token", "name": "x"},
    {"words": ["password", "policy", "--token", ""]}, {"flags": ["--token"], "next": ["value"]},
])
def test_other_json_is_left_as_it_is(document):
    for text in (json.dumps(document), json.dumps({"body": json.dumps(document)})):
        assert redact_text(text) == text


def test_a_neighbouring_flag_is_not_taken_for_the_value_in_json_text():
    code = 'parser.add_argument("--token", "-t", help="x")\n@click.option("--password", "-p")'
    assert redact_text(code) == code

    command = json.dumps(["pg_dump", "--no-password", "--api-key", "made-up-Qx9"])
    for text in (command, json.dumps({"arguments": command})):
        redacted = redact_text(text)
        assert "Qx9" not in redacted and "--api-key" in redacted
