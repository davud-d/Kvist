# -*- coding: utf-8 -*-
"""Config operations served by the native program before the core is imported.

``kvist-session`` (``kernel/session-rs``) also answers ``--config-op`` and
``--config-info`` (``config_ops.rs``): the saved provider, models, role, effort,
custom providers and API settings, and a provider's live model list. A frontend
asks for these on its settings page and first-run screen, where importing the
core only to read or change one key cost half a second to several seconds. When
the program is installed, ``kernel/__main__.py`` hands such a request over here;
the program answers exactly as ``kernel/main.py`` does, and
``kernel/tests/test_config_native.py`` holds the two together.

The program hands a request back (exit code 3, nothing printed) when only the
core can serve it: a ChatGPT sign-in opens a browser and runs an OAuth exchange,
and an operation the program does not list is the core's. Frontends that find the
program themselves ask it first and follow the same rule (docs/UI_API.md, 8i).
"""
from __future__ import annotations

import subprocess
import sys

from kernel.session.native import find_session_binary

# The operations the program serves; main.py's parser names them too.
NATIVE_CONFIG_OPS = frozenset(
    {
        "claude-agent-login", "claude-agent-logout",
        "get-config", "set-provider", "list-models", "add-custom-provider", "delete-custom-provider",
        "get-api-settings", "update-api-settings", "set-effort", "set-role", "set-models", "full-reset",
    }
)
SERVED_BY_PYTHON = 3
# What a program built before it served config operations answers: a checkout or an
# installed copy that was not rebuilt. The frontends test the same text.
OUTDATED_PROGRAM = b'"error": "unrecognized arguments: --config-'
_VALUE_OPTIONS = frozenset({"--config-op", "--config-payload", "--workspace"})


def _plain_request(arguments: list[str]) -> dict[str, str] | None:
    """The options of a config request the program reads exactly as main.py's parser does, or None."""
    given: dict[str, str] = {}
    rest = list(arguments)
    while rest:
        flag = rest.pop(0)
        if flag == "--config-info":
            given[flag] = ""
            continue
        if flag not in _VALUE_OPTIONS or not rest or rest[0].startswith("-"):
            return None
        given[flag] = rest.pop(0)
    if "--config-info" in given:
        return given
    return given if given.get("--config-op") in NATIVE_CONFIG_OPS else None


def hand_over_config_request(arguments: list[str]) -> None:
    """Answer a plain config request with the native program and exit; return when Python serves it.

    The payload is read here, not by the program, so that a request the program hands
    back still has it: it is then put back into ``sys.argv`` (this process only, never a
    new command line) for main.py's parser to find.
    """
    given = _plain_request(arguments)
    if given is None:
        return
    binary = find_session_binary(given.get("--workspace"))
    if binary is None:
        return
    payload = given.get("--config-payload")
    if payload is None and "--config-info" not in given:
        payload = sys.stdin.read()
    command = [binary, *(item for flag, value in given.items() if flag != "--config-payload" for item in (flag, value) if item)]
    try:
        completed = subprocess.run(command, input=(payload or "").encode("utf-8"), stdout=subprocess.PIPE)
    except OSError:
        # The file is there but cannot run on this machine (another architecture, a broken build).
        completed = None
    if completed is None or completed.returncode == SERVED_BY_PYTHON or OUTDATED_PROGRAM in completed.stdout:
        if payload is not None and "--config-payload" not in given:
            sys.argv += ["--config-payload", payload]
        return
    sys.stdout.buffer.write(completed.stdout)
    sys.stdout.flush()
    raise SystemExit(completed.returncode)
