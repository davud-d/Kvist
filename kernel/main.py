# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path

from kernel.config.version import kvist_version


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local AI agent",
        epilog=(
            "Web client: run `kvist-web` to open Kvist in the browser "
            "(http://127.0.0.1:9671). The directory you start it from becomes its "
            "working folder; `kvist-web --workspace PATH` picks another."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=kvist_version(),
        help="Print the version and exit.",
    )
    parser.add_argument(
        "--workspace",
        help=(
            "Path to the project workspace directory. Defaults to the "
            "directory Kvist was started from (~/.kvist/workspace, the system "
            "folder for requests about this computer, when that is the home "
            "directory or a filesystem root)."
        ),
    )
    parser.add_argument(
        "--allow-read",
        action="append",
        default=[],
        metavar="DIR",
        dest="allow_read",
        help=(
            "Extra directory the read-only actions may read outside the "
            "workspace. Repeatable. Writes and shell stay workspace-only."
        ),
    )
    parser.add_argument(
        "--no-banner",
        action="store_true",
        help="Disable the live banner and use the plain terminal interface.",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help=(
            "Open the first-run setup screen (frontends/tui/ink/setup) even when a "
            "provider is already saved. It opens by itself when none is."
        ),
    )
    parser.add_argument(
        "--installer",
        action="store_true",
        help=(
            "Open the installer screen, then the first-run setup. Started by the release "
            "installer (scripts/release/install.sh), which names itself in KVIST_INSTALL_SCRIPT."
        ),
    )
    parser.add_argument(
        "--frontend",
        choices=(
            "terminal", "tui", "claude", "claude-full", "glass", "voice", "opencode", "codex", "codex-full", "space", "stdio",
            "stdio-multi",
        ),
        default=None,
        help=(
            "Frontend (defaults to the saved /tui preference). Use 'tui' for "
            "the Node/Ink terminal UI (frontends/tui/ink), 'claude' for the same app drawn "
            "like Claude Code, 'claude-full' for it full screen with the mouse, 'glass' for Classic, the Rust interface over a photograph "
            "(frontends/tui/glass; kitty graphics only), 'voice' for the voice screen "
            "(frontends/voice; kitty graphics only), 'opencode' for the OpenCode-style "
            "terminal UI (frontends/tui/opencode; runs on Bun), 'codex' for Codex CLI "
            "terminal UI (frontends/tui/codex; any terminal, the conversation stays in the "
            "scrollback), 'codex-full' for the same full screen (best in kitty and Ghostty), "
            "'space' for Space, a full-screen chat over moving stars with a side panel "
            "(frontends/tui/space; any terminal and the Linux console), "
            "'terminal' for the Classic Legacy UI, "
            "'stdio' for the single-turn NDJSON event "
            "protocol, 'stdio-multi' for a long-lived process serving one goal "
            "per stdin line."
        ),
    )
    parser.add_argument(
        "--force-glass",
        action="store_true",
        help="Force Glass, bypass terminal capability checks and never fall back to Ink.",
    )
    parser.add_argument("--provider", help="Provider override for the stdio frontend.")
    parser.add_argument("--fast-model", help="Fast model override for the stdio frontend.")
    parser.add_argument("--smart-model", help="Smart model override for the stdio frontend.")
    parser.add_argument(
        "--role",
        choices=("auto", "coder", "reader", "devops", "chat", "universal"),
        default=None,
        help=(
            "Agent role override for the stdio frontend. Defaults to the "
            "saved /role preference (see _resolve_startup_role)."
        ),
    )
    parser.add_argument(
        "--approval-mode",
        choices=("ask", "deny"),
        default="ask",
        help="Dangerous-command approval mode for the stdio frontend.",
    )
    parser.add_argument(
        "--wake",
        action="store_true",
        help=(
            "stdio-multi only: the frontend handles turns it did not start. Helpers and "
            "background jobs outlive a final answer, and when one ends the core runs a "
            "turn about it, opened by a `wake` event."
        ),
    )
    parser.add_argument(
        "--commands-off",
        metavar="NAMES",
        default="",
        help=(
            "stdio-multi only: comma-separated slash commands this core neither offers nor carries out "
            "(a host that manages them itself, such as Kvist Cloud, turns them off). The manifest then "
            "lists them without `via: core`, and a `command` for one answers \"Unknown command\"."
        ),
    )
    parser.add_argument(
        "--remote",
        metavar="HOST",
        help=(
            "Work on a server over ssh (user@host or user@host:port): the core runs there as a daemon "
            "that outlives this frontend. Needs --remote-workspace. See docs/remote.md."
        ),
    )
    parser.add_argument(
        "--remote-workspace",
        metavar="PATH",
        help="The folder on the server that --remote works in.",
    )
    parser.add_argument(
        "--remote-key",
        metavar="FILE",
        help="The private key file --remote signs in with (a saved machine remembers its own).",
    )
    parser.add_argument(
        "--machine",
        metavar="NAME",
        help="Work on a machine saved with --machines; its folder is used unless --remote-workspace names another.",
    )
    parser.add_argument(
        "--machines",
        action="store_true",
        help="Open the dialog that saves, changes and chooses machines, then start where it says.",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Work on this computer even when a main machine is saved.",
    )
    parser.add_argument(
        "--open-session",
        metavar="NAME",
        help="Work in this session. With --remote or --machine: that machine's, once connected.",
    )
    parser.add_argument(
        "--remote-op",
        choices=("probe", "status", "start", "stop", "install-service", "uninstall-service", "mkdir", "lanes", "new-lane"),
        help=(
            "Look at, start, stop or install the daemon of --workspace (on the server; with --remote, "
            "over ssh), print JSON, exit."
        ),
    )
    parser.add_argument(
        "--remote-lane",
        default="",
        metavar="LANE",
        help="Internal: which of the sessions working in --workspace at the same time (empty: the first).",
    )
    parser.add_argument(
        "--remote-attach",
        action="store_true",
        help="Internal: the server end of the ssh pipe a --remote frontend uses.",
    )
    parser.add_argument(
        "--remote-serve",
        action="store_true",
        help="Internal: run the daemon in the foreground (started by --remote-op start or the service).",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const=True,
        default=False,
        metavar="SESSION_ID",
        help="Resume a checkpoint, optionally selecting a session by id (not title).",
    )
    parser.add_argument(
        "--session-op",
        choices=(
            "status",
            "list",
            "history",
            "create",
            "new",
            "launch",
            "switch",
            "delete",
            "reset",
            "input-history",
            "input-history-add",
        ),
        help="Run one headless session operation, print JSON, exit "
        "(input-history-add reads the input from stdin as UTF-8).",
    )
    parser.add_argument(
        "--skill-op",
        choices=("list", "mentions", "show", "install", "approve", "revoke", "install-deps", "rollback", "uninstall",
                 "remove-version", "reset-data", "check"),
        help="Manage installed skills (see docs/SKILLS.md), print JSON, exit. approve and install-deps "
        "ask on the terminal unless --yes is given.",
    )
    parser.add_argument("--skill", help="Skill id for --skill-op.")
    parser.add_argument("--skill-path", help="Package folder for --skill-op install; a skill of Claude Code, Codex or OpenCode is translated.")
    parser.add_argument("--skill-version", help="Version for --skill-op remove-version.")
    parser.add_argument("--yes", action="store_true", help="Confirm --skill-op approve/install-deps without asking.")
    parser.add_argument("--language", choices=("en", "ru"), help="Language of --skill-op texts.")
    parser.add_argument("--json", action="store_true", help="Print the --skill-op result as JSON even on a terminal.")
    parser.add_argument(
        "--memory-op",
        choices=("status", "list", "search", "get", "explain", "remember", "update", "forget", "link", "pause", "resume"),
        help="Manage memory as the person (payload JSON on stdin or --memory-payload), print JSON, exit.",
    )
    parser.add_argument("--memory-payload", help="JSON payload for --memory-op.")
    parser.add_argument(
        "--mcp-op",
        choices=("list", "add", "remove"),
        help="Manage MCP servers; add reads JSON on stdin or --mcp-payload. Print JSON, exit.",
    )
    parser.add_argument("--blender", nargs="?", const="", metavar="FILE.blend",
                        help="Open a live Blender window with this terminal. / Открыть Blender вместе с терминалом.")
    parser.add_argument("--mcp-name", help="Server name for --mcp-op add/remove.")
    parser.add_argument("--mcp-payload", help="JSON server definition for --mcp-op add; one written for Claude Code or OpenCode works too.")
    parser.add_argument(
        "--agents-op",
        choices=("list", "follow", "unfollow"),
        help="Skills and MCP servers of Claude Code, Codex and OpenCode on this computer: list them, or follow an agent "
        "(--from) so that Kvist has them too, translated, and keeps up with every change.",
    )
    parser.add_argument("--from", dest="agents_from", metavar="AGENTS", help="claude, codex, opencode (comma-separated) for --agents-op.")
    parser.add_argument(
        "--connection-op",
        choices=("list", "add", "remove"),
        help="Manage service connections skills may use by name (payload JSON with base_url and secret headers "
        "on stdin, never in argv), print JSON, exit.",
    )
    parser.add_argument("--connection-name", help="Connection name for --connection-op add/remove.")
    parser.add_argument("--connection-payload", help="JSON connection for --connection-op add (prefer stdin).")
    parser.add_argument(
        "--tray-op",
        choices=("enable", "disable", "status", "bar-stream", "toggle", "install-bar"),
        help="Switch the tray icon on or off (saved in ~/.kvist/config.json, and its status-bar "
        "module added or removed), print {\"ok\", \"enabled\", \"bars\"} JSON, exit. "
        "bar-stream and toggle are what the bar module itself runs. install-bar adds the module when the icon is on "
        "(the native launcher runs it after Space has started); it prints only an error, to stderr.",
    )
    parser.add_argument(
        "--bar",
        choices=("waybar", "polybar"),
        default="waybar",
        help="Output format for --tray-op bar-stream.",
    )
    parser.add_argument(
        "--session-name",
        help="Session name for --session-op create/switch/delete/history.",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        help="Most events --session-op history returns (default 500, max 5000).",
    )
    parser.add_argument(
        "--history-before",
        type=int,
        help="Only events with a smaller seq than this (pages back through history).",
    )
    parser.add_argument(
        "--history-after",
        type=int,
        help="Only events with a larger seq than this (reconnect recovery).",
    )
    parser.add_argument(
        "--config-info",
        action="store_true",
        help="Print the saved run configuration as JSON and exit (no LLM call).",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Check the modules, frontends, provider, API keys and settings, print "
        "the report and exit. Asks before sending the model a test request "
        "(--yes answers it).",
    )
    parser.add_argument(
        "--journal-op",
        choices=("changes", "revert"),
        help="Run one headless change-journal operation, print JSON, exit.",
    )
    parser.add_argument(
        "--state-op",
        choices=("status", "trust", "set-aside"),
        help="Ask about or settle the workspace's .kvist folder (made by Kvist on this computer or not), print "
        "JSON, exit. For a frontend that asks the person itself; never asks anything (see docs/UI_API.md).",
    )
    parser.add_argument(
        "--commit-message",
        action="store_true",
        help="Generate a commit message from a JSON change payload on stdin, "
        "print JSON, exit.",
    )
    parser.add_argument(
        "--complete",
        action="store_true",
        help="Generate an inline code completion from a JSON payload on stdin "
        "(requires --workspace), print JSON, exit.",
    )
    parser.add_argument(
        "--complete-server",
        action="store_true",
        help="Serve inline code completions over stdin/stdout JSON lines until "
        "stdin closes (requires --workspace); see kernel/ide/completion_server.py.",
    )
    parser.add_argument(
        "--selection-task",
        action="store_true",
        help="Run one model call for an IDE editor action on a selection, from a "
        "JSON {system, user} payload on stdin, print JSON, exit.",
    )
    parser.add_argument(
        "--config-op",
        choices=(
            "add-custom-provider",
            "delete-custom-provider",
            "get-config",
            "set-provider",
            "list-models",
            "list-imports",
            "import-sessions",
            "claude-agent-login",
            "claude-agent-logout",
            "chatgpt-login",
            "chatgpt-logout",
            "chatgpt-accounts",
            "get-api-settings",
            "update-api-settings",
            "set-effort",
            "set-role",
            "set-models",
            "full-reset",
        ),
        help="Run one headless config operation, print JSON, exit (no LLM call).",
    )
    parser.add_argument(
        "--config-payload",
        help="JSON payload for --config-op. Omit to read it from stdin (used so "
        "an API key never lands in argv).",
    )
    parser.add_argument(
        "--acp",
        action="store_true",
        help="Serve the Agent Client Protocol over stdio (for Zed and other "
        "ACP hosts). The working directory comes from session/new; "
        "--workspace is not used.",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="With --acp: configure provider credentials from the terminal and "
        "exit. This is the ACP terminal-auth flow; secrets never travel over "
        "the ACP connection.",
    )
    return parser


# Reject invalid invocations and serve --help before constructing terminal UI
# objects or importing provider SDKs. Imported callers (including tests and the
# credential-free PTY fixture) still parse their current argv inside main().
_DIRECT_CLI_ARGS = (
    _build_cli_parser().parse_args()
    if __name__ == "__main__"
    else None
)


def _run_native_session_op(args: argparse.Namespace) -> int | None:
    """Hand the operation to the native session program; None when Python has to serve it."""
    import subprocess

    from kernel.session.native import find_session_binary, native_command

    binary = find_session_binary()
    if binary is None or not args.workspace:
        return None
    command = native_command(
        binary,
        args.workspace,
        args.session_op,
        args.session_name,
        limit=args.history_limit,
        before=args.history_before,
        after=args.history_after,
    )
    try:
        # stdin and stdout are inherited: the program reads the input of
        # input-history-add and prints the answer itself.
        return subprocess.call(command)
    except OSError:
        # The file is there but cannot run on this machine (another
        # architecture, a broken build); nothing has been done yet.
        return None


def _run_state_op(workspace: str, operation: str) -> None:
    """``--state-op``: the frontend asked the person; this only reports or carries out the answer.

    ``trust`` and ``set-aside`` touch a folder only while it is foreign: an owned or absent one is left alone, so a
    late or repeated answer can never move Kvist's own history.
    """
    import json

    from kernel.sandbox import workspace_state

    try:
        state = workspace_state.classify(workspace)
        payload: dict[str, str | None] = {"state": state}
        if operation != "status" and state == workspace_state.FOREIGN:
            if operation == "trust":
                workspace_state.adopt(workspace)
            else:
                payload["moved_to"] = str(workspace_state.quarantine(workspace))
            payload["state"] = workspace_state.classify(workspace)
    except (workspace_state.ForeignStateError, workspace_state.StateKeyError, OSError) as error:
        print(str(error).strip() or type(error).__name__, file=sys.stderr)
        raise SystemExit(2) from error
    print(json.dumps(payload, ensure_ascii=False))


def _run_session_op(args: argparse.Namespace) -> None:
    import json

    native_exit = _run_native_session_op(args)
    if native_exit is not None:
        raise SystemExit(native_exit)

    from kernel.session.durable_json import JsonStorageError
    from kernel.sandbox.redaction import sanitize_display_text
    from kernel.sandbox import workspace_state
    from kernel.session.session_store import run_session_op

    text = (
        sys.stdin.buffer.read().decode("utf-8", errors="replace")
        if args.session_op == "input-history-add"
        else None
    )
    try:
        # A folder created here is owned. A foreign one is only displayed by these ops (the core asks about it
        # before it trusts anything), so it is not refused.
        if args.workspace and workspace_state.classify(args.workspace) == workspace_state.ABSENT:
            workspace_state.ensure(args.workspace)
        payload = run_session_op(
            args.workspace,
            args.session_op,
            args.session_name,
            limit=args.history_limit,
            before=args.history_before,
            after=args.history_after,
            text=text,
        )
    except (ValueError, JsonStorageError, OSError, workspace_state.StateKeyError) as error:
        failure = {
            "ok": False,
            "error": sanitize_display_text(str(error).strip() or type(error).__name__),
        }
        print(json.dumps(failure, ensure_ascii=False))
        raise SystemExit(1) from error
    print(json.dumps(payload, ensure_ascii=False))


def _run_tray_op(args: argparse.Namespace) -> None:
    import json

    from kernel.tray import tray_bar
    from kernel.config.user_config import get_tray_enabled, save_tray_enabled

    if args.tray_op == "bar-stream":
        from kernel.tray.tray_bar_client import run_stream

        run_stream(args.bar)
        return
    if args.tray_op == "toggle":
        from kernel.tray.tray_bar_client import send_toggle

        raise SystemExit(0 if send_toggle() else 1)
    if args.tray_op == "install-bar":
        try:
            if get_tray_enabled():
                # Idempotent: a config that already has the module is not touched again.
                tray_bar.install()
        except (RuntimeError, OSError, ValueError) as error:
            print(error, file=sys.stderr)
            raise SystemExit(1) from error
        return
    try:
        if args.tray_op != "status":
            enabled = args.tray_op == "enable"
            save_tray_enabled(enabled)
            if enabled:
                tray_bar.install()
            else:
                tray_bar.uninstall()
        payload = {"ok": True, "enabled": get_tray_enabled(), "bars": tray_bar.running_integrated_bars()}
    except (RuntimeError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        raise SystemExit(1) from error
    print(json.dumps(payload))


def _terminal_yes_no(title: str, body: str) -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    print(f"\n{title}\n{body}")
    try:
        answer = input("[y/N] ").strip().casefold()
    except EOFError:
        return False
    return answer in ("y", "yes", "д", "да")


def _run_doctor(args: argparse.Namespace) -> int:
    from kernel.config import doctor
    from kernel.ide.commit_message import _build_caller

    ru = os.environ.get("LANG", "").lower().startswith("ru")
    checks = doctor.diagnose(resolve_workspace_path(args.workspace), ru)
    if doctor.provider_ready(checks, ru):
        ask = (lambda _title, _body: True) if args.yes else _terminal_yes_no
        checks.append(doctor.probe_model(_build_caller, ask, ru))
    print(doctor.render(checks, ru))
    return 1 if doctor.has_failures(checks) else 0


def _run_commit_message_op() -> None:
    import json
    from contextlib import redirect_stdout

    from kernel.ide.commit_message import CommitMessageError, generate_commit_message
    from kernel.sandbox.redaction import sanitize_display_text

    # The IDE writes UTF-8 whatever the console code page is (a Windows build
    # would otherwise decode stdin as cp1252), and the ASCII-escaped reply is
    # immune to the same mismatch on the way back.
    payload_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        # stdout is the JSON reply the IDE parses; anything a provider SDK
        # prints on the way must not corrupt it.
        with redirect_stdout(sys.stderr):
            message = generate_commit_message(payload_text)
    except (CommitMessageError, RuntimeError, OSError) as error:
        failure = {
            "ok": False,
            "error": sanitize_display_text(str(error).strip() or type(error).__name__),
        }
        print(json.dumps(failure))
        raise SystemExit(1) from error
    print(json.dumps({"ok": True, "message": message}))


def _run_complete_op(args: argparse.Namespace) -> None:
    import json
    from contextlib import redirect_stdout

    from kernel.ide.completion import CompletionError, generate_completion, resolve_workspace_for_completion
    from kernel.sandbox.redaction import sanitize_display_text

    payload_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        with redirect_stdout(sys.stderr):
            workspace = resolve_workspace_for_completion(args.workspace)
            completion = generate_completion(payload_text, workspace)
    except (CompletionError, RuntimeError, OSError) as error:
        failure = {
            "ok": False,
            "error": sanitize_display_text(str(error).strip() or type(error).__name__),
        }
        print(json.dumps(failure))
        raise SystemExit(1) from error
    print(json.dumps({"ok": True, "completion": completion}))


def _run_complete_server_op(args: argparse.Namespace) -> None:
    import json

    from kernel.ide.completion import CompletionError, resolve_workspace_for_completion
    from kernel.ide.completion_server import serve
    from kernel.sandbox.redaction import sanitize_display_text

    try:
        workspace = resolve_workspace_for_completion(args.workspace)
    except CompletionError as error:
        print(json.dumps({"ok": False, "error": sanitize_display_text(str(error))}))
        raise SystemExit(1) from error
    serve(workspace)


def _run_selection_task_op() -> None:
    import json
    from contextlib import redirect_stdout

    from kernel.ide.completion import CompletionError
    from kernel.sandbox.redaction import sanitize_display_text
    from kernel.agent.selection_task import generate_selection_reply

    payload_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        with redirect_stdout(sys.stderr):
            reply = generate_selection_reply(payload_text)
    except (CompletionError, RuntimeError, OSError) as error:
        failure = {
            "ok": False,
            "error": sanitize_display_text(str(error).strip() or type(error).__name__),
        }
        print(json.dumps(failure))
        raise SystemExit(1) from error
    print(json.dumps({"ok": True, "text": reply}))


def _run_set_provider_op(raw: object) -> dict:
    """Save a provider and its API key non-interactively (a frontend's first-run setup).

    Reuses ``ensure_provider_credentials`` — the same persistence and OpenAI-key
    validation the interactive terminal wizard uses — with the secret supplied
    up front instead of prompted, so an event-driven frontend can offer its own
    setup screen without the core ever needing a TTY or an extra dialog round trip.
    """
    from kernel.config.config_info import build_config_info

    provider = str(raw.get("provider", "")).strip() if isinstance(raw, dict) else ""
    api_key = str(raw.get("api_key", "")).strip() if isinstance(raw, dict) else ""
    # Only asked for a router/gateway provider (OpenRouter, OmniRoute, the
    # manual tier) that has no default model list — the same one id is used for all
    # three roles, matching the simplest choice a person would make by hand anyway.
    model = str(raw.get("model", "")).strip() if isinstance(raw, dict) else ""
    if not provider:
        raise CustomProviderError("A provider id is required.")

    normalized = normalize_provider(provider)
    if is_custom_provider(normalized):
        raise CustomProviderError("Use --config-op add-custom-provider for a custom provider.")

    models, warnings = resolve_models_for_provider(normalized, {})
    missing_roles = [role for role in MODEL_ROLES if not models.get(role)]
    if missing_roles:
        if not model:
            raise CustomProviderError(
                f"{provider_label(normalized)} has no default models; a model id is required."
            )
        models = {role: model for role in MODEL_ROLES}

    required = required_secret_keys_for_provider(normalized, list(models.values()))
    ensure_provider_credentials(
        normalized,
        models.get("fast", ""),
        required_keys=required,
        prompt_secret_fn=lambda _label: api_key,
        save_selection=True,
    )
    if missing_roles:
        save_models_for_provider(normalized, models)
    return {
        "ok": True,
        "provider": normalized,
        "models": models,
        "warnings": warnings,
        "info": build_config_info(),
    }


def _run_list_models_op(raw: object) -> dict:
    """List a provider's live models using a key that has not been saved yet.

    Mirrors what the terminal's own live model picker does
    (``_model_picker_options`` -> ``fetch_available_models``), but that helper
    reads the key from disk via ``load_available_credentials`` — no use here,
    since a first-run frontend is asking about a key the person just typed and
    has not saved. The key is used for this one discovery request and nothing
    is written to ``~/.kvist/config.json``.
    """
    provider = str(raw.get("provider", "")).strip() if isinstance(raw, dict) else ""
    api_key = str(raw.get("api_key", "")).strip() if isinstance(raw, dict) else ""
    if not provider:
        raise CustomProviderError("A provider id is required.")
    if not api_key and normalize_provider(provider) not in ("chatgpt", "claude-agent"):
        raise CustomProviderError("An API key is required.")

    normalized = normalize_provider(provider)
    if is_custom_provider(normalized):
        raise CustomProviderError("Live model listing is not available for custom providers.")

    required = required_secret_keys_for_provider(normalized, [])
    credentials = {key: api_key for key in required}
    models, error = fetch_available_models(normalized, credentials, force_refresh=True)
    return {"ok": True, "provider": normalized, "models": sorted(models), "model_names": model_names(sorted(models), normalized),
            "error": error}


def _setup_workspace(raw: object) -> Path:
    if not isinstance(raw, dict) or not str(raw.get("workspace", "")).strip():
        raise ValueError("Expected a JSON object with a workspace.")
    return Path(str(raw["workspace"])).expanduser().resolve(strict=True)


def _run_list_imports_op(raw: object) -> dict:
    """Other agents' sessions in the folder the first-run screen is about to open."""
    from kernel.session_import.wizard import setup_listing

    return {"ok": True, "agents": setup_listing(_setup_workspace(raw))}


def _run_import_sessions_op(raw: object) -> dict:
    from kernel.session_import.wizard import setup_import

    keys = raw.get("agents") if isinstance(raw, dict) else None
    if not isinstance(keys, list):
        raise ValueError("Expected a list of agents.")
    outcome = setup_import(_setup_workspace(raw), [str(key) for key in keys])
    if not outcome.ok:
        return {"ok": False, "error": outcome.message}
    return {"ok": True, "imported": len(outcome.effects.get("imported", [])), "message": outcome.message}


if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.commit_message:
    _run_commit_message_op()
    raise SystemExit(0)


if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.complete:
    _run_complete_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)


if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.complete_server:
    _run_complete_server_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)


if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.selection_task:
    _run_selection_task_op()
    raise SystemExit(0)


# The GUI spawns a session op per switch and per sidebar project. Importing the
# provider SDKs and terminal UI below first made each one ~1 s instead of ~50 ms.
# With --remote/--machine the sessions are the server's: main() forwards the request there
# (kernel/ssh/entry.py), and serving it here would answer for the local stand-in folder.
if (
    _DIRECT_CLI_ARGS is not None
    and _DIRECT_CLI_ARGS.session_op
    and not _DIRECT_CLI_ARGS.remote
    and not _DIRECT_CLI_ARGS.machine
):
    _run_session_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.skill_op:
    from kernel.plugins.skill_ops import main_skill_op

    main_skill_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.connection_op:
    from kernel.plugins.skill_ops import main_connection_op

    main_connection_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.agents_op:
    from kernel.plugins.skill_ops import main_agents_op

    main_agents_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.mcp_op:
    from kernel.plugins.skill_ops import main_mcp_op

    main_mcp_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.memory_op:
    from kernel.plugins.skill_ops import main_memory_op

    main_memory_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)

if _DIRECT_CLI_ARGS is not None and _DIRECT_CLI_ARGS.tray_op:
    _run_tray_op(_DIRECT_CLI_ARGS)
    raise SystemExit(0)


from typing import TYPE_CHECKING

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from kernel.agent.agent import AgentConfig, LocalAgent
from kernel.agent.agent_state import DEFAULT_MAX_STEPS
from kernel.agent import lite_mode, model_switch
from kernel.protocol.event_stdio import CommandContext, CommandHandler, CommandResult
from kernel.sandbox.executor import SafeExecutor
from kernel.context.language_utils import choose_localized_text, detect_request_language
from kernel import restart
from kernel.launcher import (
    APP_ROOT as _APP_ROOT,
    SWITCH_CODE as _TUI_SWITCH_CODE,
    core_command as _core_command,
    find_space,
    frontend_environment as _frontend_environment,
    gateway_core_command,
    installed_executable,
    take_pending_switch,
)
from kernel.llm.catalog import CATALOG
from kernel.llm.provider_headers import headers_command
from kernel.llm.llm_clients import (
    create_llm_client,
    request_session_headers,
    configured_freeflow_backends,
    ANTHROPIC_PROVIDER,
    CUSTOM_PROVIDER_PREFIX,
    CUSTOM_PROVIDER_PLACEHOLDER,
    FREEFLOW_PROVIDER,
    get_model_options,
    is_custom_provider,
    extract_custom_provider_name,
    MANUAL_OPENAI_PROVIDERS,
    REGIONAL_BASE_URL_CANDIDATES,
    race_base_urls,
    MODEL_ROLES,
    OPENAI_API_KEY_KEY,
    OPENAI_PROVIDER,
    OPENCODE_GO_PROVIDER,
    OPENCODE_ZEN_PROVIDER,
    OLLAMA_PROVIDER,
    OMNIROUTE_PROVIDER,
    OPENROUTER_PROVIDER,
    RELAY_PROVIDER,
    provider_supports_streaming,
    SUPPORTED_LLM_PROVIDERS,
    fetch_available_models,
    normalize_provider,
    provider_label,
    required_secret_keys_for_provider,
    resolve_accessible_models,
    resolve_models_for_provider,
    validate_model_selection,
    validate_omniroute_model_id,
)
from kernel.sandbox.redaction import sanitize_display_text
from kernel.sandbox import workspace_state
from kernel.sandbox.sandbox import NETWORK_UNENFORCED_NOTE, SandboxMode, network_isolation_available
from kernel.llm.model_names import model_name, model_names, name_with_id
from kernel.llm.custom_provider import (
    CustomProviderError,
    normalize_custom_provider_payload,
    validate_provider_name,
)
from kernel.context.system_context import ensure_workspace_instructions
from kernel.config.system_workspace import system_workspace_path
from kernel.plugins.bundled import sync_bundled
from kernel.plugins.registry import SkillRegistry
from kernel.protocol import leave_signals, worktree_command
from kernel.protocol.ui import AgentUI
from bestof_turns import run_follow_up_turn, run_turn_goal
from window_title import pop_window_title, push_window_title, set_window_title
from terminal_image import print_exit_logo
from kernel.config.performance_logger import PerfLogger
from kernel.session.agent_logging import (
    delete_session as delete_agent_session,
    is_valid_session_name,
    list_sessions,
)
from kernel.session.session_titler import session_display_title
from kernel import phone_link
from kernel.tray import tray_bar
from kernel.tray.tray_link import mark_terminal_host
from kernel.sandbox.permission_command import AUTO_MODE_STARTUP_WARNING
from kernel.config.user_config import (
    ensure_provider_credentials,
    get_auto_approval,
    get_custom_providers,
    get_custom_provider_by_name,
    save_custom_provider,
    delete_custom_provider,
    clear_saved_provider,
    reset_user_config,
    get_saved_models,
    get_saved_provider,
    get_saved_provider_or_none,
    load_available_credentials,
    prompt_provider_choice,
    prompt_secret,
    save_models_for_provider,
    get_saved_role,
    get_saved_frontend,
    get_tray_enabled,
    save_frontend,
    save_role_selection,
    get_saved_reasoning_effort,
    save_edit_mode,
    save_reasoning_effort,
    get_saved_compact_model,
    get_saved_title_model,
    save_compact_model,
    save_title_model,
    get_saved_style,
    get_style_options,
    save_style_configuration,
    secret_label_for_key,
    set_provider_secret,
    BRAVE_API_KEY_KEY,
    EXA_API_KEY_KEY,
    GEMINI_SEARCH_API_KEY_KEY,
    SEARXNG_BASE_URL_KEY,
    TAVILY_API_KEY_KEY,
    WEB_SEARCH_PROVIDERS,
    get_web_search_settings,
    save_web_search_settings,
)

from kernel.llm.api_settings import (
    API_SETTINGS,
    ApiSetting,
    active_env_override,
    apply_api_settings,
    coerce_value,
    default_api_settings,
    dynamic_model_loading_enabled,
    format_value,
    load_api_settings,
    parse_number,
    range_hint,
    setting_for,
    store_api_settings,
)
from kernel.context.context_budget import derived_prompt_budget
from kernel.llm.reasoning_effort import (
    DEFAULT_EFFORT,
    EFFORT_DESCRIPTIONS,
    EFFORT_LEVELS,
    effort_advisories,
    normalize_effort,
)
from kernel.protocol.slash_command_table import has_slash_command_completion, normalize_slash_command

console = Console()
# The prompt_toolkit side of the slash commands is built when the classic terminal first needs it:
# the stdio frontends never draw a prompt and would pay ~75 ms to import it.
_slash_completer: SlashCommandCompleter | None = None
_slash_auto_suggest: SlashCommandAutoSuggest | None = None


def _slash_command_completer() -> SlashCommandCompleter:
    global _slash_completer
    if _slash_completer is None:
        from kernel.protocol.slash_commands import SlashCommandCompleter

        _slash_completer = SlashCommandCompleter()
    return _slash_completer


def _slash_command_auto_suggest() -> SlashCommandAutoSuggest:
    global _slash_auto_suggest
    if _slash_auto_suggest is None:
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        from kernel.protocol.slash_commands import SlashCommandAutoSuggest

        _slash_auto_suggest = SlashCommandAutoSuggest(fallback=AutoSuggestFromHistory())
    return _slash_auto_suggest

_ROLE_HINTS = {
    "fast": "Used for routing, chat, and simple steps — pick something quick and cheap.",
    "smart": "Used for complex coder/devops steps and error recovery — pick your most capable model.",
}


def _display_text(value: object, style: str = "") -> Text:
    return Text(sanitize_display_text(str(value)), style=style)


def _print_model_row(label: str, model: str, provider: str = "") -> None:
    line = Text("  ")
    line.append(f"{sanitize_display_text(label):8s}", style="cyan")
    line.append(" ")
    if model:
        line.append(sanitize_display_text(name_with_id(model, provider)))
    else:
        line.append("not set", style="red")
    console.print(line)


def slash_completion_is_active() -> bool:
    return has_slash_command_completion(_get_session().default_buffer.text)


if TYPE_CHECKING:
    from prompt_toolkit import PromptSession
    from kernel.protocol.slash_commands import SlashCommandAutoSuggest, SlashCommandCompleter

_session: PromptSession | None = None


def TerminalBannerUI(*args, **kwargs):  # noqa: N802 -- stands in for the class
    """The classic terminal's UI, imported when something is first drawn: the stdio frontends never draw it."""
    from terminal_banner import TerminalBannerUI as terminal_banner_ui

    return terminal_banner_ui(*args, **kwargs)


def InteractiveScreen(*args, **kwargs):  # noqa: N802 -- stands in for the class
    from interactive_screen import InteractiveScreen as interactive_screen

    return interactive_screen(*args, **kwargs)


def _get_session() -> PromptSession:
    """Build the interactive PromptSession lazily.

    Constructing it at import time calls prompt_toolkit's console detection,
    which raises on hosts with no attached console (e.g. headless CI runners
    importing this module for its other symbols) — so it's built on first
    real use instead.
    """
    global _session
    if _session is None:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.history import InMemoryHistory
        from prompt_toolkit.output import ColorDepth
        from prompt_toolkit.shortcuts import CompleteStyle
        from kernel.protocol.slash_commands import (
            SLASH_COMMAND_KEY_BINDINGS,
            SLASH_COMMAND_LEXER,
            SLASH_COMMAND_MENU_HEIGHT,
            SLASH_COMMAND_STYLE,
        )

        _session = PromptSession(
            history=InMemoryHistory(),
            completer=_slash_command_completer(),
            complete_while_typing=Condition(slash_completion_is_active),
            complete_style=CompleteStyle.COLUMN,
            # One row for the raised input plus one row per command below it.
            reserve_space_for_menu=SLASH_COMMAND_MENU_HEIGHT + 1,
            auto_suggest=_slash_command_auto_suggest(),
            key_bindings=SLASH_COMMAND_KEY_BINDINGS,
            lexer=SLASH_COMMAND_LEXER,
            style=SLASH_COMMAND_STYLE,
            color_depth=ColorDepth.TRUE_COLOR,
        )
    return _session


def default_workspace_path() -> Path:
    return system_workspace_path()


def default_workspace_for_launch() -> Path:
    """The folder Kvist was started from, or the fallback when that is too broad.

    A home directory or a filesystem root as the workspace would give the agent
    the person's whole account, which usually means a desktop launcher's cwd,
    not a project the person chose: such a launch opens the system folder.
    """
    try:
        launch_dir = Path.cwd().resolve()
    except OSError:
        # The launch directory was deleted under the process: there is no cwd to use.
        return default_workspace_path().expanduser().resolve()
    if launch_dir == Path.home().resolve() or launch_dir == Path(launch_dir.anchor):
        return default_workspace_path().expanduser().resolve()
    return launch_dir


def resolve_workspace_path(raw_path: str | None = None) -> Path:
    candidate = (
        Path(raw_path).expanduser().resolve()
        if raw_path and raw_path.strip()
        else default_workspace_for_launch()
    )
    if not candidate.exists():
        candidate.mkdir(parents=True, exist_ok=True)
    if not candidate.exists():
        raise RuntimeError("Workspace path does not exist.")
    if not candidate.is_dir():
        raise RuntimeError("Workspace path must be a directory.")
    return candidate


def _ask_foreign_state_in_terminal(workspace: Path) -> bool:
    """The yes/no question about a foreign .kvist, on the console; the end of input is no answer, never a "no"."""
    print(workspace_state.QUESTION_TITLE)
    print(workspace_state.QUESTION_BODY)
    while True:
        try:
            reply = input("[y/n, д/н] > ").strip().casefold()
        except EOFError as error:
            raise workspace_state.ForeignStateError(workspace_state.refusal_message(workspace)) from error
        if reply in ("y", "yes", "д", "да"):
            return True
        if reply in ("n", "no", "н", "нет"):
            return False


def multiline_input() -> str:
    """Read user input using prompt_toolkit for a better multiline experience."""
    # Use a condition to enable multiline mode only when there's a newline in the input
    from prompt_toolkit.filters import Condition
    from kernel.protocol.slash_commands import SLASH_COMMAND_PROMPT, SLASH_COMMAND_PROMPT_CONTINUATION

    is_multiline = Condition(lambda: "\n" in _get_session().default_buffer.text)
    return _get_session().prompt(
        SLASH_COMMAND_PROMPT,
        multiline=is_multiline,
        prompt_continuation=SLASH_COMMAND_PROMPT_CONTINUATION,
    ).strip()


def restore_input_draft(interactive_screen, text: str) -> None:
    """Put a rejected or cancelled prompt back into the input field.

    The user typed it once; losing it to a length rejection or a cancelled
    turn means retyping. Only the live screen can hold a draft, so the plain
    fallback interface silently skips it.
    """
    if interactive_screen is None or not text or text.startswith("/"):
        return
    try:
        interactive_screen.set_input_text(text)
    except Exception:
        # A draft is a convenience; never let restoring one break the loop.
        pass


def sleep(seconds: int):
    time.sleep(seconds)


# Minimum prompt length before the conversation has real turns behind it, and
# after. The gate answers one question: is there anything for the agent to
# answer at all? On a cold conversation a one-character prompt is a typo or a
# liveness check. Once turns exist, a short reply ("зачем?", "why?") is a
# follow-up on them and its length says nothing about its worth.
_MIN_PROMPT_LENGTH = 8
_MIN_FOLLOWUP_PROMPT_LENGTH = 4
_FOLLOWUP_TURN_THRESHOLD = 2


def minimum_prompt_length(completed_turns: int) -> int:
    if completed_turns >= _FOLLOWUP_TURN_THRESHOLD:
        return _MIN_FOLLOWUP_PROMPT_LENGTH
    return _MIN_PROMPT_LENGTH


def validate_user_goal(
    user_goal: str,
    language_hint: str = "en",
    completed_turns: int = 0,
) -> str | None:
    """Return an error message if the prompt is invalid, or None if acceptable.

    ``completed_turns`` counts agent runs finished in *this process*. It must
    not be derived from the persisted session history: that history is restored
    from disk during ``LocalAgent.__init__``, so any workspace used once would
    disable the gate permanently and a bare "." would reach the model on a
    conversation that has no context to answer it from.
    """
    stripped = user_goal.strip()

    if not stripped:
        return choose_localized_text(
            ru_text='Опиши задачу подробнее. Например: "Исправь ошибку в main.py" или "Создай parser.py для CSV".',
            en_text='Please describe the task more specifically. Example: "Fix the bug in main.py" or "Create parser.py for CSV".',
            language_hint=language_hint,
        )

    # Slash commands are always valid — they are dispatched before the agent runs.
    if stripped.startswith("/"):
        return None

    if len(stripped) < minimum_prompt_length(completed_turns):
        return choose_localized_text(
            ru_text='Опиши задачу подробнее. Например: "Исправь ошибку в main.py" или "Создай parser.py для CSV".',
            en_text='Please describe the task more specifically. Example: "Fix the bug in main.py" or "Create parser.py for CSV".',
            language_hint=language_hint,
        )

    return None


def parse_verbose_value(raw: str, current: bool) -> bool | None:
    """Parse /verbose, accepting true/false with optional angle brackets."""

    parts = raw.strip().split(maxsplit=1)
    if not parts or parts[0].casefold() != "/verbose":
        return None
    if len(parts) == 1:
        return not current

    value = parts[1].strip().casefold()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    if value == "true":
        return True
    if value == "false":
        return False
    return None


def parse_tui_choice(raw: str, current: str) -> str | None:
    """Parse the classic terminal's ``/tui`` into the frontend to save, or None for bad usage.

    A bare ``/tui`` toggles between the classic terminal and the Ink one
    (``current`` when that is already an Ink interface).
    """
    parts = raw.split()
    if not parts or parts[0].casefold() != "/tui" or len(parts) > 2:
        return None
    if len(parts) == 1:
        return "terminal" if current in TUI_FRONTENDS else "tui"
    value = parts[1].strip("<>").casefold()
    if value in {"true", "on", "1", "tui"}:
        return "tui"
    if value in {"claude", "claude-full", "glass", "voice", "opencode", "codex", "codex-full", "space"}:
        return value
    if value in {"false", "off", "0", "terminal"}:
        return "terminal"
    return None


# PyInstaller unpacks bundled data under sys._MEIPASS at the same relative paths
# as the repository (and a wheel installs them so too). Either way the Ink UI is
# the single file `npm run build` makes in frontends/tui/ink.
_TUI_ENTRY = _APP_ROOT / "frontends" / "tui" / "ink" / "dist-ui" / "kvist-tui.mjs"
# Exit code of the setup screen's "More providers": the classic terminal has the whole catalog,
# so the launcher carries on there without saving an interface.
_TUI_SETUP_CLASSIC_CODE = 65
# Exit code of a provider-only setup that saved a provider (the ACP login).
_TUI_SETUP_DONE_CODE = 66
# The saved/--frontend values that run the Node app; the value picks its skin.
TUI_FRONTENDS = ("tui", "claude", "claude-full")
_TUI_SAVED_NOTICE = {
    "tui": "The Ink terminal UI will open on the next launch.",
    "claude": "The Claude-style terminal UI will open on the next launch.",
    "claude-full": "The Claude-style terminal UI will open full screen on the next launch.",
    "glass": "Classic will open on the next launch (kitty or Ghostty).",
    "voice": "Voice will open on the next launch (kitty or Ghostty).",
    "opencode": "The OpenCode-style terminal UI will open on the next launch (needs Bun).",
    "codex": "Codex CLI will open on the next launch.",
    "codex-full": "Codex CLI full screen will open on the next launch (best in kitty or Ghostty).",
    "space": "Space will open on the next launch.",
    "terminal": "Classic Legacy will open on the next launch.",
}
# Kvist Glass (frontends/tui/glass): a Rust program, built with `cargo build --release`.
_GLASS_BUILD = _APP_ROOT / "frontends" / "tui" / "glass" / "target" / "release" / "kvist-glass"
# kvist-glass --check: the terminal cannot show it (no kitty graphics, a multiplexer, …).
_GLASS_REFUSED_CODE = 3


def find_glass() -> str | None:
    """The Kvist Glass program: ``KVIST_GLASS``, then ``kvist-glass`` on PATH, then a checkout's build."""
    from kernel.sandbox.host_programs import host_program

    for candidate in (os.environ.get("KVIST_GLASS"), host_program("kvist-glass"), str(_GLASS_BUILD)):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


# How long the note about a terminal too plain for the chosen interface stays before Space opens.
_FALLBACK_SECONDS = 3


def _fall_back_to_space(args: argparse.Namespace, interface: str, reason: str) -> int | None:
    """The terminal cannot draw ``interface`` (Classic, Voice): say so, wait a moment, open Space.

    Space is plain text cells and runs in any terminal, so the person gets something a little simpler
    instead of nothing. None when Space is not here either: the caller then opens the Ink UI.
    """
    import time

    if find_space() is None:
        print(f"{reason}\nUsing the Ink UI.", file=sys.stderr)
        return None
    print(
        f"Sorry, {interface} can't run in this terminal.\n{reason}\n\n"
        f"Space will open in {_FALLBACK_SECONDS} seconds instead: a simpler interface that works in any terminal.\n"
        "Press Ctrl+C to cancel.",
        file=sys.stderr,
    )
    try:
        time.sleep(_FALLBACK_SECONDS)
    except KeyboardInterrupt:
        return 130
    return launch_space(args)


def launch_glass(args: argparse.Namespace) -> int | None:
    """Run Kvist Glass with this program as its core; None when it cannot run here.

    Glass draws with the kitty graphics protocol and refuses any other terminal itself
    (``--check``): the reason is printed and Space opens after a few seconds (the Ink UI
    when Space is not built either).
    Exit code 64 means the person picked another interface with ``/tui``.
    """
    import json
    import subprocess
    import tempfile

    force = getattr(args, "force_glass", False)
    if not force and not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    if not force and os.name == "nt":
        return _fall_back_to_space(args, "Classic", "it needs kitty graphics, which Windows terminals do not have.")
    glass = find_glass()
    if glass is None:
        if force:
            print("Glass is not built; build frontends/tui/glass or set KVIST_GLASS.", file=sys.stderr)
            return 1
        print(
            "Classic is not built: run `cargo build --release` in frontends/tui/glass "
            "(or set KVIST_GLASS). Using the Ink UI.",
            file=sys.stderr,
        )
        return None
    # The check asks the terminal itself, so only its reason (stderr) is captured.
    if not force:
        check = subprocess.run([glass, "--check"], stderr=subprocess.PIPE, text=True)
        if check.returncode != 0:
            reason = check.stderr.strip() or f"kvist-glass --check exited with {check.returncode}"
            return _fall_back_to_space(args, "Classic", reason)
    core = gateway_core_command(args, _core_command(args))
    command = [glass, "--workspace", str(_launch_workspace(args)), *_take_session_args(args)]
    if force:
        command.append("--force")
    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, core, KVIST_SWITCH_FILE=str(switch_file))
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


# Kvist Codex (frontends/tui/codex): a Rust program, built with `cargo build --release`.
# One program draws both interfaces: `codex` inline over the scrollback, `codex-full` full screen.
_CODEX_BUILD = (
    _APP_ROOT / "frontends" / "tui" / "codex" / "target" / "release"
    / ("kvist-codex.exe" if os.name == "nt" else "kvist-codex")
)
CODEX_FRONTENDS = ("codex", "codex-full")


def find_codex() -> str | None:
    """Codex CLI's program: ``KVIST_CODEX``, then ``kvist-codex`` on PATH, then a checkout's build."""
    from kernel.sandbox.host_programs import host_program

    for candidate in (os.environ.get("KVIST_CODEX"), host_program("kvist-codex"), str(_CODEX_BUILD)):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def launch_codex(args: argparse.Namespace, frontend: str) -> int | None:
    """Run the Codex-style interface (``codex`` or ``codex-full``) with this program as its core.

    None when it cannot run here: the reason is printed and the caller falls back to the Ink UI.
    Exit code 64 means the person picked another interface with ``/tui``.
    """
    import subprocess
    import tempfile

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    program = find_codex()
    if program is None:
        print(
            "Codex CLI is not built: run `cargo build --release` in frontends/tui/codex "
            "(or set KVIST_CODEX). Using the Ink UI.",
            file=sys.stderr,
        )
        return None
    mode = "--full" if frontend == "codex-full" else "--inline"
    command = [program, mode, "--workspace", str(_launch_workspace(args)), *_take_session_args(args)]
    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, gateway_core_command(args, _core_command(args)), KVIST_SWITCH_FILE=str(switch_file))
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


def launch_space(args: argparse.Namespace) -> int | None:
    """Run Space with this program as its core.

    None when it cannot run here: the reason is printed and the caller falls back to the Ink UI.
    Exit code 64 means the person picked another interface with ``/tui``.
    """
    import subprocess
    import tempfile

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    program = find_space()
    if program is None:
        print(
            "Space is not built: run `cargo build --release` in frontends/tui/space "
            "(or set KVIST_SPACE). Using the Ink UI.",
            file=sys.stderr,
        )
        return None
    command = [program, "--workspace", str(_launch_workspace(args)), *_take_session_args(args)]
    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, gateway_core_command(args, _core_command(args)), KVIST_SWITCH_FILE=str(switch_file))
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


# The voice screen (frontends/voice/screen): a Rust program, built with `cargo build --release`.
# frontends/voice/kvist-voice starts it together with the ears and the voice when it is present.
_VOICE_DIR = _APP_ROOT / "frontends" / "voice"
_VOICE_SCREEN_BUILD = _VOICE_DIR / "screen" / "target" / "release" / "kvist-voice-screen"


def find_voice_screen() -> str | None:
    """The voice screen: ``KVIST_VOICE_SCREEN``, then ``kvist-voice-screen`` on PATH, then a checkout's build."""
    from kernel.sandbox.host_programs import host_program

    for candidate in (
        os.environ.get("KVIST_VOICE_SCREEN"),
        host_program("kvist-voice-screen"),
        str(_VOICE_SCREEN_BUILD),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def launch_voice(args: argparse.Namespace) -> int | None:
    """Run the voice screen with this program as its core; None when it cannot run here.

    The screen draws with the kitty graphics protocol and refuses any other terminal itself
    (``--check``): the reason is printed and Space opens after a few seconds (the Ink UI
    when Space is not built either). The
    ``kvist-voice`` launcher, when it ships beside the screen, adds the ears and the voice.
    Exit code 64 means the person picked another interface with ``/tui``.
    """
    import json
    import subprocess
    import tempfile

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    if os.name == "nt":
        return _fall_back_to_space(args, "Voice", "it needs kitty graphics, which Windows terminals do not have.")
    screen = find_voice_screen()
    if screen is None:
        print(
            "Voice is not built: run `cargo build --release` in frontends/voice/screen "
            "(or set KVIST_VOICE_SCREEN). Using the Ink UI.",
            file=sys.stderr,
        )
        return None
    check = subprocess.run([screen, "--check"], stderr=subprocess.PIPE, text=True)
    if check.returncode != 0:
        reason = check.stderr.strip() or f"kvist-voice-screen --check exited with {check.returncode}"
        return _fall_back_to_space(args, "Voice", reason)
    core = gateway_core_command(args, _core_command(args))
    launcher = _VOICE_DIR / "kvist-voice"
    program = str(launcher) if launcher.is_file() and os.access(launcher, os.X_OK) else screen
    command = [program, "--workspace", str(_launch_workspace(args)), *_take_session_args(args)]
    if args.remote:
        # The session on the server is the one in progress; a launch must not start another over it.
        command.append("--continue")
    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, core, KVIST_VOICE_SCREEN=screen, KVIST_SWITCH_FILE=str(switch_file))
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


# The OpenCode-style interface (frontends/tui/opencode): TypeScript on OpenTUI + SolidJS, run by Bun
# straight from source (Bun compiles it on the fly; there is no build step).
_OPENCODE_DIR = _APP_ROOT / "frontends" / "tui" / "opencode"
_OPENCODE_ENTRY = _OPENCODE_DIR / "src" / "main.ts"
# `bun build --compile` output (frontends/tui/opencode/build.ts); it carries Bun, so it needs nothing else.
_OPENCODE_BUILD = _OPENCODE_DIR / "dist" / ("kvist-opencode.exe" if os.name == "nt" else "kvist-opencode")


def find_bun() -> str | None:
    """The Bun runtime the OpenCode-style interface runs on: ``KVIST_BUN``, the installer's private copy, ``bun`` on PATH, then ``~/.bun``."""
    from kernel.sandbox.host_programs import host_program

    for candidate in (
        os.environ.get("KVIST_BUN"),
        str(Path.home() / ".local" / "share" / "kvist" / "bun" / "bun"),
        host_program("bun"),
        str(Path.home() / ".bun" / "bin" / "bun"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_opencode_binary() -> str | None:
    """The compiled OpenCode-style interface: ``KVIST_OPENCODE``, then the one packed with or built beside this program."""
    for candidate in (os.environ.get("KVIST_OPENCODE"), str(_OPENCODE_BUILD)):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _opencode_command() -> list[str] | None:
    """What starts the interface: the compiled program, else Bun on the sources; None (reason printed) when neither can."""
    compiled = find_opencode_binary()
    if compiled is not None:
        return [compiled]
    bun = find_bun()
    if bun is None:
        print(
            "The OpenCode-style UI needs Bun 1.3.14 or newer (https://bun.sh); using the Ink UI.",
            file=sys.stderr,
        )
        return None
    if not _OPENCODE_ENTRY.is_file():
        print("The OpenCode-style UI is not part of this build of Kvist; using the Ink UI.", file=sys.stderr)
        return None
    if not (_OPENCODE_DIR / "node_modules" / "@opentui").is_dir():
        print(
            "The OpenCode-style UI has no packages yet: run `bun install` in frontends/tui/opencode. "
            "Using the Ink UI.",
            file=sys.stderr,
        )
        return None
    return [bun, str(_OPENCODE_ENTRY)]


def _take_session_args(args: argparse.Namespace) -> list[str]:
    """``--session NAME`` for the interface about to start, when this launch continues a session (``/restart``).

    Only the first interface gets it: one the person switches to afterwards opens its own session, as a
    launch does. A core on a server is told by its proxy instead (``--open-session`` in the core command).
    """
    if args.remote or not args.open_session or args.resume:
        return []
    session, args.open_session = args.open_session, None
    return ["--session", session]


def _frontend_selection_args(args: argparse.Namespace) -> list[str]:
    """``--provider/--fast-model/--smart-model`` for the interface's core, read from the config once, now.

    The core starts seconds after the launcher and builds its agent from whatever the config holds
    by then; another Kvist that changed the model in between would change this one's too. Naming
    the choice here fixes it for the life of this launch (it is an override, never saved back).
    Nothing is pinned when the provider or a model is unknown yet: the core's own first-run
    path asks for it.
    """
    if args.remote:
        # The server's core reads the server's config.
        return []
    provider = args.provider or os.getenv("AGENT_LLM_PROVIDER") or get_saved_provider_or_none()
    if not provider:
        return []
    provider = normalize_provider(provider)
    selection = ["--provider", provider]
    if args.fast_model and args.smart_model:
        return selection + ["--fast-model", args.fast_model, "--smart-model", args.smart_model]
    if is_custom_provider(provider):
        info = get_custom_provider_by_name(extract_custom_provider_name(provider))
        saved = info.get("models", {}) if info else {}
    else:
        saved = get_saved_models(provider)
    models, _warnings = resolve_models_for_provider(provider, saved)
    if not all(models.get(role) for role in MODEL_ROLES):
        return selection
    return selection + ["--fast-model", models["fast"], "--smart-model", models["smart"]]


def launch_opencode(args: argparse.Namespace) -> int | None:
    """Run the OpenCode-style interface with this program as its core; None when it cannot run here.

    The reason is printed and the caller falls back to the Ink UI. Exit code 64 means the person
    picked another interface with ``/tui``.
    """
    import json
    import subprocess
    import tempfile

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    start = _opencode_command()
    if start is None:
        return None
    workspace = _launch_workspace(args)
    core = gateway_core_command(args, _core_command(args))
    command = [
        *start,
        "--workspace", str(workspace),
        "--role", args.role,
        "--approval-mode", args.approval_mode,
    ]
    if args.resume:
        command += ["--resume", str(args.resume) if isinstance(args.resume, str) else ""]
    command += _take_session_args(args)
    command += _frontend_selection_args(args)
    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, core, KVIST_SWITCH_FILE=str(switch_file), KVIST_COMMAND_FRONTEND="ink")
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


def needs_setup(args: argparse.Namespace) -> bool:
    """True when the first-run setup screen should open: asked for, or no provider is known yet."""
    if args.setup or args.installer:
        return True
    if args.remote:
        # The provider is the server's business.
        return False
    return not (args.provider or os.getenv("AGENT_LLM_PROVIDER") or get_saved_provider_or_none())


def _launch_workspace(args: argparse.Namespace) -> Path:
    """The folder a frontend is started in; for a server, an empty stand-in the core never writes to."""
    if args.remote:
        from kernel.ssh.paths import local_placeholder

        return local_placeholder(args.remote, args.remote_workspace)
    return resolve_workspace_path(args.workspace)


def _packed_node() -> str | None:
    """The Node.js packed into this frozen binary, or None when the build carries none."""
    unpacked = getattr(sys, "_MEIPASS", None)
    if not unpacked:
        return None
    packed = Path(unpacked) / "node" / ("node.exe" if os.name == "nt" else "node")
    if not packed.is_file():
        return None
    if not os.access(packed, os.X_OK):
        # The unpack folder is ours, but the archive may not have kept the executable bit.
        try:
            packed.chmod(packed.stat().st_mode | 0o111)
        except OSError:
            return None
    return str(packed)


def find_node() -> str | None:
    """The Node.js the terminal interface runs on.

    ``KVIST_NODE`` (the release installer's bootstrap names the one it downloaded) wins, then the
    Node packed into this frozen binary (the single-binary release), then the ``node`` folder the
    installer put beside it, then ``node`` on PATH.
    """
    from kernel.sandbox.host_programs import host_program

    explicit = os.environ.get("KVIST_NODE")
    if explicit and os.access(explicit, os.X_OK):
        return explicit
    if getattr(sys, "frozen", False):
        packed = _packed_node()
        if packed is not None:
            return packed
        # Node's Windows zip has node.exe at its root; the Unix tarballs keep it in bin/.
        node_home = Path(installed_executable()).resolve().parent / "node"
        installed = node_home / "node.exe" if os.name == "nt" else node_home / "bin" / "node"
        if installed.is_file() and os.access(installed, os.X_OK):
            return str(installed)
    return host_program("node")


def launch_tui(args: argparse.Namespace, *, quiet: bool = False, provider_only: bool = False) -> int | None:
    """Run the Ink frontend (``frontends/tui/ink``, bundled to ``dist-ui/kvist-tui.mjs``) with this program as its core.

    With no provider yet it runs the first-run setup screen instead of the agent. Returns the
    frontend's exit code, or None when it cannot run here so the caller falls back to the
    classic terminal; ``quiet`` drops the explanation, for a launch that only became a TUI
    launch because setup was due. ``provider_only`` runs the setup screen for a provider and
    nothing else (the ACP login): no workspace is resolved and no interface is offered.
    """
    import json
    import subprocess

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    node = find_node()
    if node is None:
        if not quiet:
            print(
                "The Ink UI needs Node.js 22 or newer on PATH; using Classic Legacy.",
                file=sys.stderr,
            )
        return None
    if not _TUI_ENTRY.is_file():
        rebuild = (
            "this build of Kvist was made without it (Node.js was missing at build "
            "time); reinstall with Node.js available"
            if getattr(sys, "frozen", False)
            else "build it with `npm install && npm run build` in frontends/tui/ink"
        )
        if not quiet:
            print(f"The Ink UI is not built: {rebuild}. Using Classic Legacy.", file=sys.stderr)
        return None

    # A provider-only setup has no workspace: resolving one would create the default folder.
    workspace = Path.cwd() if provider_only else _launch_workspace(args)
    core = gateway_core_command(args, _core_command(args))
    chosen = args.frontend or get_saved_frontend()
    command = [
        node, str(_TUI_ENTRY),
        "--workspace", str(workspace),
        "--role", args.role,
        "--approval-mode", args.approval_mode,
        "--skin", "claude" if chosen in ("claude", "claude-full") else "ink",
    ]
    if chosen == "claude-full":
        command.append("--fullscreen")
    if provider_only:
        command += ["--setup", "--setup-provider-only"]
    elif needs_setup(args):
        command.append("--setup")
    else:
        command += _frontend_selection_args(args)
    if args.resume:
        command += ["--resume", str(args.resume) if isinstance(args.resume, str) else ""]
    command += _take_session_args(args)
    import tempfile

    with tempfile.TemporaryDirectory(prefix="kvist-switch-") as scratch:
        switch_file = Path(scratch) / "frontend"
        env = _frontend_environment(args, core, KVIST_SWITCH_FILE=str(switch_file), KVIST_COMMAND_FRONTEND="ink")
        try:
            code = subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        if code == _TUI_SETUP_CLASSIC_CODE:
            # The classic terminal works in the folder chosen on the way, if one was.
            try:
                folder_lines = switch_file.read_text(encoding="utf-8").split("\n")
            except OSError:
                folder_lines = []
            if len(folder_lines) > 1:
                _use_setup_folder(folder_lines[1], args)
            return None
        if code != _TUI_SWITCH_CODE:
            return code
        return _switch_frontend(switch_file, args)


def _acp_login(args: argparse.Namespace) -> int:
    """``--acp --login``: the setup screen where the terminal can show it, else the plain prompts."""
    from acp_frontend import run_login

    code = launch_tui(args, quiet=True, provider_only=True)
    if code is None:
        return run_login()
    if code == _TUI_SETUP_DONE_CODE:
        print(f"Provider saved: {get_saved_provider_or_none() or '(unknown)'}", file=sys.stderr)
        return 0
    if code == 0:
        print("No provider selected; nothing was changed.", file=sys.stderr)
        return 1
    return code


def _use_setup_folder(raw: str, args: argparse.Namespace) -> None:
    """Make the folder the setup screen's person chose the workspace, if it still is a folder."""
    folder = raw.strip()
    if folder and Path(folder).is_dir():
        args.workspace = folder


def _use_remote_choice(raw: str, args: argparse.Namespace) -> None:
    """Apply the third line of the switch file, which a frontend writes when the core asked it to start again elsewhere
    (``effects.relaunch``): ``@local``, ``@machine<TAB>name<TAB>folder<TAB>session``, or ``host<TAB>folder``.

    Whether the machine can be used is found out by the interface that opens on it, which asks in its own dialogs.
    """
    from kernel.ssh import machines as saved_machines
    from kernel.ssh.entry import apply_choice
    from kernel.ssh.paths import RemoteError

    word, *rest = raw.rstrip("\r\n").split("\t")
    try:
        if word == "@local":
            apply_choice(args, None)
        elif word == "@machine":
            name, folder, session = (rest + ["", "", ""])[:3]
            machine = saved_machines.get_machine(name)
            if machine is None:
                raise RemoteError(f"No machine is saved as {name!r}.")
            apply_choice(args, machine, folder or None, session or None)
        else:
            apply_choice(args, None)
            args.local, args.remote, args.remote_workspace = False, word, (rest[0] if rest else "")
    except RemoteError as error:
        print(str(error), file=sys.stderr)
        apply_choice(args, None)


def _switch_frontend(switch_file: Path, args: argparse.Namespace) -> int | None:
    """Apply the interface the Node app asked for and start it; None hands over to the classic terminal.

    The file holds the interface on its first line and, from the setup screen, the folder to work
    in on the second. A third line, which a frontend writes when the core asked it to start again elsewhere,
    says where (see ``_use_remote_choice``), or asks for ``/restart``: then this process becomes the installed
    Kvist, in the session the line names, and the call does not return.
    """
    try:
        lines = switch_file.read_text(encoding="utf-8").split("\n")
    except OSError:
        return None
    chosen = lines[0].strip().casefold()
    if len(lines) > 1:
        _use_setup_folder(lines[1], args)
    session = restart.session_of(lines[2]) if len(lines) > 2 else None
    if session is not None:
        import shutil

        # The folder would outlive this process, which is replaced before its owner can remove it.
        shutil.rmtree(switch_file.parent, ignore_errors=True)
        restart.start_again(restart.restart_argv(sys.argv[1:], args, chosen, session))
    if len(lines) > 2 and lines[2].strip():
        _use_remote_choice(lines[2], args)
    try:
        save_frontend(chosen)
    except ValueError:
        print(f"Unknown interface '{chosen}'; using Classic Legacy.", file=sys.stderr)
        return None
    if chosen not in TUI_FRONTENDS + ("glass", "voice", "opencode", "space") + CODEX_FRONTENDS:
        return None
    args.frontend = chosen
    # Setup has just saved a provider; the interface it chose is the agent itself.
    # needs_setup() also reads args.installer, so leaving it set reopened the setup screen forever.
    args.setup = False
    args.installer = False
    if chosen == "glass":
        code = launch_glass(args)
        if code is not None:
            return code
        args.frontend = "tui"
    if chosen == "voice":
        code = launch_voice(args)
        if code is not None:
            return code
        args.frontend = "tui"
    if chosen == "opencode":
        code = launch_opencode(args)
        if code is not None:
            return code
        args.frontend = "tui"
    if chosen == "space":
        code = launch_space(args)
        if code is not None:
            return code
        args.frontend = "tui"
    if chosen in CODEX_FRONTENDS:
        code = launch_codex(args, chosen)
        if code is not None:
            return code
        args.frontend = "tui"
    return launch_tui(args)


def parse_strime_value(raw: str, current: bool) -> bool | None:
    """Parse /strime, accepting true/false with optional angle brackets."""

    parts = raw.strip().split(maxsplit=1)
    if not parts or parts[0].casefold() != "/strime":
        return None
    if len(parts) == 1:
        return not current

    value = parts[1].strip().casefold()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    if value == "true":
        return True
    if value == "false":
        return False
    return None


def resolve_startup_role(explicit_role: str | None) -> str:
    """Startup role: an explicit --role always wins and is never written back
    to the saved preference (it is a one-run override, like
    AGENT_REASONING_EFFORT is for --reasoning-effort). Omitting --role falls
    back to the saved /role preference, defaulting to 'auto' when nothing was
    ever saved. Every frontend that launches a Kvist core process (the TUI's
    launch_tui, and the stdio/stdio-multi frontends main() serves directly)
    reads the resolved value from args.role instead of re-deriving it, so a
    role saved through /role survives a relaunch instead of resetting to the
    CLI parser's default."""
    if explicit_role is not None:
        return explicit_role
    return get_saved_role() or "auto"


def apply_verbose_mode(agent, enabled: bool) -> None:
    """Apply a verbose-mode change to the active runtime objects."""

    agent.config.verbose = enabled
    agent._ui.verbose = enabled
    if hasattr(agent.client, "_verbose"):
        agent.client._verbose = enabled
    if _slash_auto_suggest is not None:
        _slash_auto_suggest.set_verbose(enabled)


def resolve_reasoning_effort() -> str:
    """Startup reasoning-effort level: AGENT_REASONING_EFFORT overrides the
    persisted preference, which defaults to 'medium'."""
    override = os.getenv("AGENT_REASONING_EFFORT")
    if override and override.strip():
        return normalize_effort(override)
    return normalize_effort(get_saved_reasoning_effort())


def apply_reasoning_effort(agent, config: AgentConfig, level: str) -> None:
    """Apply a reasoning-effort change to the live runtime objects."""
    normalized = normalize_effort(level)
    agent.config.reasoning_effort = normalized
    config.reasoning_effort = normalized


def sync_strime_suggestion(provider: str, enabled: bool) -> None:
    if _slash_auto_suggest is not None:
        _slash_auto_suggest.set_streaming(
            enabled,
            available=is_custom_provider(provider),
        )


def apply_strime_mode(agent, enabled: bool) -> bool:
    """Persist and apply streaming mode for the active custom provider."""

    provider = normalize_provider(agent.config.provider)
    if not is_custom_provider(provider):
        return False

    name = extract_custom_provider_name(provider)
    info = get_custom_provider_by_name(name)
    if info is None:
        return False

    info["streaming"] = enabled
    save_custom_provider(name, info)
    agent.config.stream = enabled
    sync_strime_suggestion(provider, enabled)
    return True


@contextmanager
def wizard_screen():
    """Run a whole provider/model wizard inside the alternate screen buffer.

    The alternate buffer captures every line the wizard prints (menus, plain
    input()/getpass() prompts, errors). Leaving it restores the previous
    screen — banner and prompt history — exactly as they were, so the wizard
    leaves no trace. Outside a TTY it is a no-op.
    """
    use_alt = sys.stdin.isatty() and console.is_terminal and not console.is_alt_screen
    if use_alt:
        console.set_alt_screen(True)
        console.clear()
    try:
        yield
    finally:
        if use_alt:
            console.set_alt_screen(False)


def request_cancelled_text(language: str) -> str:
    return "Запрос отменён." if language == "ru" else "Request cancelled."


def run_stopped_text(language: str) -> str:
    return (
        "Работа Kvist остановлена вами."
        if language == "ru"
        else "Agent run stopped by you."
    )


def setup_cancelled_text(language: str) -> str:
    return (
        "Настройка отменена. Запустите kvist снова, чтобы продолжить."
        if language == "ru"
        else "Setup cancelled. Run kvist again to continue."
    )


def release_terminal(
    screen: InteractiveScreen | None,
    use_session_screen: bool,
) -> None:
    """Hand the terminal back, absorbing one late Ctrl+C.

    Teardown is the last chance to leave the alternate screen and restore the
    process streams.  An interrupt arriving here must not abandon that work,
    or the user is returned to a shell drawing on the alternate buffer.
    """
    try:
        _restore_terminal(screen, use_session_screen)
    except KeyboardInterrupt:
        _restore_terminal(screen, use_session_screen)


def _restore_terminal(
    screen: InteractiveScreen | None,
    use_session_screen: bool,
) -> None:
    if screen is not None:
        screen.stop()
    elif use_session_screen:
        console.set_alt_screen(False)


def save_session_for_shutdown(agent: LocalAgent) -> None:
    """Persist the session on the way out without derailing shutdown.

    Both ``/bye`` and Ctrl+C at the prompt end here, so the session is saved
    the same way on either route.  A second Ctrl+C can land inside the durable
    write; that write stays atomic and the previously saved generation remains
    readable, so shutdown reports the interruption and continues rather than
    printing a traceback over a terminal that is already being torn down.
    """
    try:
        agent.save_session()
    except KeyboardInterrupt:
        console.print(
            _display_text(
                "Session save was interrupted; the last saved session is kept.",
                "yellow",
            )
        )
    except Exception as error:
        safe_error = sanitize_display_text(
            str(error).strip() or type(error).__name__
        )
        console.print(
            _display_text(
                f"Session save failed safely: {safe_error}. "
                "The last saved session is kept.",
                "yellow",
            )
        )


@contextmanager
def paused_interactive_screen(screen: InteractiveScreen | None):
    """Temporarily return terminal ownership to an existing Rich/input UI."""
    if screen is not None:
        screen.suspend()
    try:
        yield
    finally:
        if screen is not None:
            screen.resume()


@contextmanager
def stoppable_on_screen(screen: InteractiveScreen | None, agent: LocalAgent):
    """``agent.stoppable`` for work a dialog starts: the screen put away for the dialog is back, as only it hears Esc."""
    if screen is None:
        with agent.stoppable() as stopped:
            yield stopped
        return
    screen.resume()
    handler, screen.pause_handler = screen.pause_handler, agent.request_pause
    try:
        with agent.stoppable() as stopped:
            yield stopped
    finally:
        screen.pause_handler = handler
        screen.suspend()


def resolve_startup_provider(
    provider_override: str | None = None,
    interactive_ui: AgentUI | None = None,
) -> str:
    if provider_override:
        return normalize_provider(provider_override)

    env_provider = os.getenv("AGENT_LLM_PROVIDER")
    if env_provider:
        return normalize_provider(env_provider)

    saved_provider = get_saved_provider_or_none()
    if saved_provider:
        return saved_provider

    # Blank start: nothing saved yet, so the person picks. An event frontend
    # answers through its own picker; a terminal gets the generic one.
    if interactive_ui is not None:
        selected = choose_provider("openai", False, ui=interactive_ui)
        if selected:
            return selected
        raise RuntimeError("No provider was selected.")

    if sys.stdin.isatty():
        selected = choose_provider("openai", False)
        if selected:
            return selected
    return prompt_provider_choice()


def _retired_model_notice(provider: str, models: dict[str, str], ui: AgentUI | None, language_hint: str | None):
    """Say so when a background refresh finds a model in use gone from the catalog.

    The start or switch has already gone ahead on the kept list; the next one
    substitutes a successor (``resolve_accessible_models``).
    """
    notify = getattr(ui, "print_notice", None)
    if notify is None:
        return None
    in_use = dict(models)
    locale = "ru" if os.environ.get("LANG", "").lower().startswith("ru") else "en"

    def heard(old: list[str], new: list[str]) -> None:
        gone = sorted({model for model in in_use.values() if model in old and model not in new})
        for model in gone:
            notify(
                choose_localized_text(
                    f"Модели '{model}' больше нет в каталоге {provider_label(provider)}. Выбери другую в /models.",
                    f"Model '{model}' is gone from the {provider_label(provider)} catalog. Pick another with /models.",
                    language_hint,
                    fallback=locale,
                ),
                "warn",
            )

    return heard


def build_agent(
    executor: SafeExecutor,
    max_steps: int,
    persist_logs: bool,
    verbose: bool,
    provider_override: str | None = None,
    models_override: dict[str, str] | None = None,
    language_hint: str | None = None,
    ui: AgentUI | None = None,
    interactive_ui: AgentUI | None = None,
    end_session: bool = False,
    persist_selection: bool = True,
    session: str | None = None,
    effort: str | None = None,
) -> tuple[LocalAgent, AgentConfig, list[str]]:
    # ``persist_selection`` is False when the provider is not a new pick by the
    # person: a rebuild of the current provider. A provider from AGENT_LLM_PROVIDER
    # at launch is never saved either, so an override does not become the main one.
    # ``interactive_ui`` is how an event frontend answers what the terminal
    # answers through a TTY (provider, models, base URL, secrets). Without a
    # TTY and without it, those questions fail instead of hanging.
    # ``end_session`` offers that tool; only a frontend with a person reading
    # the conversation passes it.
    # ``session`` opens that session instead of the folder's active one, with the models and the effort it keeps.
    can_ask = interactive_ui is not None or sys.stdin.isatty()
    # Captured before the missing-models wizard may rebind the local ``ui``.
    provided_ui = ui
    provider = resolve_startup_provider(provider_override, interactive_ui)

    # For custom providers, load models from the custom provider config
    if is_custom_provider(provider):
        if models_override:
            saved_models = models_override
        else:
            name = extract_custom_provider_name(provider)
            info = get_custom_provider_by_name(name)
            saved_models = info.get("models", {}) if info else {}
    else:
        saved_models = models_override or get_saved_models(provider)

    models, warnings = resolve_models_for_provider(
        provider,
        saved_models,
        language_hint=language_hint,
    )

    # For OmniRoute, OpenRouter, manual-tier and custom providers, check if models are missing
    if (
        provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
        or provider in MANUAL_OPENAI_PROVIDERS
        or is_custom_provider(provider)
    ):
        missing_roles = [role for role in MODEL_ROLES if role not in models or not models[role]]
        if missing_roles:
            provider_display = provider_label(provider)
            if provider == OPENROUTER_PROVIDER:
                example_model = "openai/gpt-5.4-mini"
            elif provider in MANUAL_OPENAI_PROVIDERS:
                example_model = "the exact model id from the provider's documentation"
            else:
                example_model = "kr/claude-sonnet-4.5"
            if not can_ask:
                raise RuntimeError(
                    f"{provider_display} models are not configured. Run Kvist in an interactive "
                    f"terminal and set exact model ids with /models, for example {example_model}."
                )
            # Interactive setup if models are missing
            ui = interactive_ui or TerminalBannerUI(console=console, verbose=verbose)
            console.print(
                _display_text(
                    f"{provider_display} models are not configured.",
                    "yellow",
                )
            )
            if provider == OPENROUTER_PROVIDER:
                selected_models = configure_openrouter_models_interactively(ui, models)
            elif is_custom_provider(provider):
                selected_models = configure_custom_provider_models_interactively(ui, models)
            elif provider in MANUAL_OPENAI_PROVIDERS:
                selected_models = configure_manual_provider_models_interactively(
                    ui, models, provider
                )
            else:
                selected_models = configure_omniroute_models_interactively(ui, models)
            if selected_models is None:
                raise RuntimeError(f"{provider_display} model configuration was cancelled.")
            still_missing = [role for role in MODEL_ROLES if not selected_models.get(role)]
            if still_missing:
                raise RuntimeError(
                    f"{provider_display} has no model configured for: "
                    f"{', '.join(still_missing)}. Set exact model ids with /models, "
                    f"for example {example_model}."
                )
            if is_custom_provider(provider):
                # Save models back to custom provider config
                name = extract_custom_provider_name(provider)
                info = get_custom_provider_by_name(name) or {}
                info["models"] = selected_models
                save_custom_provider(name, info)
            else:
                save_models_for_provider(provider, selected_models)
            models = selected_models
            console.print(
                _display_text(f"{provider_display} models saved.", "green")
            )

    if provider in MANUAL_OPENAI_PROVIDERS and provider != OLLAMA_PROVIDER and can_ask:
        manual_config = MANUAL_OPENAI_PROVIDERS[provider]
        api_key_key = manual_config["api_key_key"]
        base_url_key = manual_config["base_url_key"]
        existing = load_available_credentials((api_key_key, base_url_key))
        regional_candidates = REGIONAL_BASE_URL_CANDIDATES.get(provider)

        if not existing.get(api_key_key) and regional_candidates and not existing.get(base_url_key):
            # Several of these vendors are region-sharded (Xiaomi Token
            # Plan: cn/sgp/ams; Qwen: intl/mainland; Moonshot/MiniMax/
            # SiliconFlow: .com/.cn) and a key issued for one region gets a
            # plain 401 on another region's endpoint — indistinguishable
            # from a wrong key (a real case reported in Sep 2026). Racing on
            # raw reachability alone doesn't fix that: a fast-but-wrong
            # region is usually still up and answers something. So the key
            # is collected up front and the race is authenticated — a
            # 401/403 excludes that region outright regardless of speed;
            # see race_base_urls in llm_clients.py.
            secret_ui = interactive_ui or TerminalBannerUI(console=console, verbose=verbose)
            api_key_label = secret_label_for_key(api_key_key)
            entered_key = secret_ui.prompt_secret(
                title=api_key_label,
                help_text="Paste or type the value, then press Enter.",
            )
            if not entered_key:
                raise RuntimeError(f"{api_key_label} is required for {provider_label(provider)}.")

            console.print(
                _display_text(
                    f"Testing {len(regional_candidates)} {provider_label(provider)} "
                    "regions with this key...",
                    "dim",
                )
            )
            winner, race_results = race_base_urls(regional_candidates, entered_key)
            if winner is None:
                if all(item["status"] == "unauthorized" for item in race_results.values()):
                    raise RuntimeError(
                        f"{provider_label(provider)} rejected this API key in every known "
                        "region. Double-check it was copied correctly."
                    )
                console.print(
                    _display_text(
                        f"No {provider_label(provider)} endpoint responded within a few "
                        "seconds — check your internet connection, or run /provider "
                        "again to pick a different provider.",
                        "red",
                    )
                )
                raise RuntimeError(
                    f"Could not reach any {provider_label(provider)} regional endpoint "
                    f"(tried: {', '.join(regional_candidates)})."
                )
            console.print(
                _display_text(
                    f"Fastest region that accepted this key: {winner} "
                    f"({race_results[winner]['elapsed'] * 1000:.0f} ms).",
                    "green",
                )
            )
            set_provider_secret(api_key_key, entered_key)
            set_provider_secret(base_url_key, winner)
        elif not existing.get(api_key_key):
            # Single-endpoint provider (or a base URL override is already
            # saved): plain confirm/edit, no race needed. The key itself is
            # still collected afterward by ensure_provider_credentials.
            base_url_ui = interactive_ui or TerminalBannerUI(console=console, verbose=verbose)
            chosen_base_url = base_url_ui.prompt_text(
                title=f"Base URL for {provider_label(provider)}",
                current_value=existing.get(base_url_key) or manual_config["default_base_url"],
                help_text=(
                    "Confirm, or edit if your account/key uses a different "
                    "region or endpoint. Press Enter to accept."
                ),
            )
            if chosen_base_url and chosen_base_url.strip():
                set_provider_secret(base_url_key, chosen_base_url.strip())

    required_keys = required_secret_keys_for_provider(
        provider,
        [models["fast"], models["smart"]],
    )

    def _prompt_secret_via_ui(label: str) -> str:
        # ensure_provider_credentials otherwise falls back to a bare
        # getpass() call with no visible feedback at all (not even
        # asterisks) — this gives first-time key entry the same masked
        # Rich/prompt_toolkit field that /change-api already uses. Without a
        # real TTY, keep the original stdin-pipe fallback (run_task.py /
        # scripted use can still pipe a secret in) rather than the UI, which
        # would just return nothing.
        if interactive_ui is None and not sys.stdin.isatty():
            return prompt_secret(label)
        secret_ui = interactive_ui or TerminalBannerUI(console=console, verbose=verbose)
        return secret_ui.prompt_secret(
            title=label,
            help_text="Paste or type the value, then press Enter.",
        ) or ""

    env_only_provider = provider_override is None and bool(os.getenv("AGENT_LLM_PROVIDER"))
    credentials = ensure_provider_credentials(
        provider=provider,
        validation_model=models["fast"],
        required_keys=required_keys,
        language_hint=language_hint,
        skip_validation=(provider == OPENAI_PROVIDER),
        prompt_secret_fn=_prompt_secret_via_ui,
        save_selection=persist_selection and not env_only_provider,
    )
    if provider == FREEFLOW_PROVIDER:
        credentials.update(
            load_available_credentials(("gemini_api_key", "groq_api_key"))
        )
    # Reconcile configured models against the provider's /v1/models catalog: the
    # kept one at once, refreshed in the background. Discovery is best-effort:
    # on failure we keep configured/static models and warn.
    # /settings-api can turn it off entirely, for a gateway that has no
    # catalog endpoint or a user who does not want the extra launch call.
    if not dynamic_model_loading_enabled():
        warnings.append(
            "Dynamic model loading is off: using the configured models without "
            "asking the provider. Re-enable it with /settings-api."
        )
    else:
        live_models, discovery_error = fetch_available_models(
            provider, credentials, on_change=_retired_model_notice(provider, models, ui, language_hint)
        )
        if discovery_error:
            warnings.append(discovery_error)
        else:
            models, access_warnings = resolve_accessible_models(
                provider,
                models,
                live_models,
                language_hint=language_hint,
            )
            warnings.extend(access_warnings)
    if provider == FREEFLOW_PROVIDER:
        warnings.append(
            "For FreeFlow LLM, streaming is disabled: the library handles stream responses unstably."
        )
        freeflow_backends = configured_freeflow_backends(credentials)
        if len(freeflow_backends) <= 1:
            warnings.append(
                "FreeFlow fallback across providers is unavailable: configure both Gemini and Groq keys."
            )
    elif is_custom_provider(provider) and not provider_supports_streaming(provider):
        warnings.append(
            "Streaming is disabled for this custom provider. Use /strime to enable it."
        )
    # The SDK is loaded at the first request (or just after hello), not before the person sees anything.
    client = create_llm_client(provider=provider, credentials=credentials, verbose=verbose, defer_sdk=True)
    lite = os.getenv(lite_mode.ENV) == "1"
    if lite:
        warnings.append(lite_mode.STARTUP_WARNING)
    config = AgentConfig(
        provider=provider,
        fast_model=models["fast"],
        smart_model=models["smart"],
        max_steps=max_steps,
        persist_logs=persist_logs,
        stream=provider_supports_streaming(provider),
        verbose=verbose,
        reasoning_effort=normalize_effort(effort) if effort else resolve_reasoning_effort(),
        title_model=get_saved_title_model() or "",
        compact_model=get_saved_compact_model() or "",
        end_session_enabled=end_session and not lite,
        # The frontends that offer end_session have a person answering dialogs.
        interactive=end_session,
        memory_auto_processing=end_session and not lite,
        voice_mode=os.getenv("AGENT_VOICE_MODE", "").strip() == "1",
        dive_mode=os.getenv("KVIST_DIVE_MODE") == "1",
        lite_mode=lite,
    )
    apply_api_settings(config)
    agent_console = Console()
    # A session's own copy holds only files; what Kvist keeps about the project stays with the project.
    project = getattr(executor, "copy_of", None) or executor.workspace
    perf_logger = PerfLogger(project)
    agent_ui = (
        provided_ui
        if provided_ui is not None
        else TerminalBannerUI(console=agent_console, verbose=verbose, perf_logger=perf_logger)
    )
    warnings.extend(sync_bundled(SkillRegistry()))
    # A benchmark task's container: its network is the container's to decide, and its
    # workspace is the task, which a stray KVIST.md or .gitignore line would change.
    in_container = executor.sandbox_mode == SandboxMode.CONTAINER.value
    if not in_container and not network_isolation_available():
        warnings.append(f"{NETWORK_UNENFORCED_NOTE}.")
    agent = LocalAgent(
        client=client,
        executor=executor,
        config=config,
        ui=agent_ui,
        console=agent_console,
        perf_logger=perf_logger,
        session=session,
        session_workspace=project,
    )
    warnings.extend(getattr(agent, "_storage_warnings", []))
    # The env switch lets a host that owns the config (the cloud runner) start in auto mode without saving it.
    if get_auto_approval() or os.getenv("AGENT_AUTO_APPROVAL") == "1":
        agent.set_auto_approval(True)
        warnings.append(AUTO_MODE_STARTUP_WARNING)
    effort_note = effort_advisories(config.provider, config.reasoning_effort, (config.smart_model, config.fast_model))
    if effort_note and config.reasoning_effort != DEFAULT_EFFORT:
        warnings.append(f"Reasoning effort '{config.reasoning_effort}': {effort_note}")
    if in_container:
        return agent, config, warnings
    try:
        ensure_workspace_instructions(project)
    except OSError as error:
        warnings.append(
            f"Could not prepare KVIST.md / KVIST-CHAT.md in the workspace: {error}"
        )
    if config.interactive:
        agent.prefetch_git_facts()
    return agent, config, warnings


def print_runtime_banner(config: AgentConfig, max_steps: int, verbose: bool, warnings: list[str]) -> None:
    line = Text()
    line.append(
        f"Provider: {sanitize_display_text(provider_label(config.provider))}",
        style="magenta",
    )
    line.append(" | ")
    line.append(
        f"Fast model: {sanitize_display_text(model_name(config.fast_model, config.provider))}",
        style="green",
    )
    line.append(" | ")
    line.append(
        f"Smart model: {sanitize_display_text(model_name(config.smart_model, config.provider))}",
        style="bold yellow",
    )
    line.append(
        f" | Max steps: {max_steps} | Effort: {config.reasoning_effort}"
        f" | Verbose: {verbose}"
    )
    console.print(line)
    for warning in warnings:
        console.print(_display_text(warning, "yellow"))


def render_exit_message(agent: LocalAgent) -> None:
    """Print a short stop banner. Called after leaving the session's alt screen.

    The whole interactive session runs on the terminal's alternate screen
    buffer (see `main()`), so leaving it already restores whatever was on the
    real screen before the agent started — this just appends a brief note
    below that restored content instead of leaving the full chat transcript.
    """
    session_name = getattr(agent, "current_session", "default")
    console.file.flush()
    print_exit_logo()
    console.print("[dim]Kvist agent[/dim] [red]stopped.[/red]")
    message = Text(
        "To continue, start the agent and resume session ",
        style="dim",
    )
    message.append(sanitize_display_text(str(session_name)), style="bold dim")
    message.append(".", style="dim")
    console.print(message)


def render_new_session_notice(name: str) -> None:
    """Mark the start of a new session right above the input field."""
    line = Text("── New session: ", style="green")
    line.append(sanitize_display_text(name), style="bold green")
    line.append(" — the previous one is kept in /session ──", style="green")
    console.print(line)


def render_startup_banner(
    agent: LocalAgent,
    config: AgentConfig,
    max_steps: int,
    verbose: bool,
    warnings: list[str],
) -> None:
    """Clear the session's alternate screen and draw the agent banner."""
    console.clear()

    console.print("[dim]Local AI agent [/dim]Kvist [dim]started. [/dim]")
    console.print(
        _display_text(f"Workspace: {agent.executor.workspace}", "dim")
    )
    print_runtime_banner(config, max_steps, verbose, warnings)
    console.print("[red]Type '/bye' to exit. For multiline input, use Alt+Enter or Esc+Enter.[/red]")
    console.print("[dim]Command '/resume' — resume an interrupted task.[/dim]")
    console.print("[dim]Command '/provider' — switch the LLM provider.[/dim]")
    console.print("[dim]Command '/change-api' — update the current provider's API key.[/dim]")
    console.print("[dim]Command '/models' — switch models for the current provider.[/dim]")
    console.print("[dim]Command '/role' — select agent role (auto/coder/reader/devops/chat).[/dim]")
    console.print("[dim]Command '/effort' — set reasoning effort (false/low/medium/high/xhigh/max/persistent).[/dim]")
    console.print("[dim]Command '/tui' — choose the Ink terminal UI or Classic Legacy for the next launch.[/dim]")
    console.print("[dim]Command '/session' — manage and switch sessions.[/dim]")
    console.print("[dim]Command '/rename NAME' — set the active session's title by hand.[/dim]")
    console.print("[dim]Command '/new' — start a new session (the current one is kept).[/dim]")
    console.print("[dim]Command '/verbose' — enable or disable verbose output.[/dim]")
    console.print("[dim]Command '/strime' — toggle custom-provider streaming.[/dim]")
    console.print("[dim]Command '/headers' — extra HTTP headers the provider's gateway requires.[/dim]")
    console.print("[dim]Command /about — to get more info about agent.[/dim]")
    console.print("[dim]Enter your task.[/dim]")

    session_name = getattr(agent, "current_session", "default")
    sessions = agent._list_sessions()
    session_line = Text("Session: ", style="dim")
    session_line.append(sanitize_display_text(str(session_name)), style="bold dim")
    session_line.append(f" ({len(sessions)} saved)", style="dim")
    console.print(session_line)
    history = getattr(agent, "_session_history", [])
    if history:
        console.print("[dim]── Previous in this session ──[/dim]")
        for entry in history[-3:]:
            role_color = {"coder": "green", "reader": "yellow", "devops": "magenta", "chat": "cyan", "universal": "blue"}.get(entry.get("role", ""), "white")
            history_line = Text("  ")
            history_line.append(
                sanitize_display_text(str(entry.get("role", "?"))),
                style=role_color,
            )
            history_line.append(
                " " + sanitize_display_text(str(entry.get("goal", ""))[:100])
            )
            console.print(history_line)

    saved_role = get_saved_role()
    if saved_role and saved_role != "auto":
        role_colors = {"coder": "green", "reader": "yellow", "devops": "magenta", "chat": "cyan", "universal": "blue"}
        role_color = role_colors.get(saved_role, "white")
        console.print(
            _display_text(
                f"Current role: {saved_role} "
                "(manual — auto-detection disabled)",
                role_color,
            )
        )
    else:
        console.print("[dim]Current role: auto (automatic detection enabled)[/dim]")


def choose_provider(
    current_provider: str,
    verbose: bool,
    ui: AgentUI | None = None,
) -> str | None:
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)

    # Built-in providers in order: OpenAI, Anthropic, DeepSeek, Codex Relay, the
    # two OpenCode gateways, OpenRouter, OmniRoute.
    options: list[dict[str, str]] = [
        {
            "value": "openai",
            "label": "OpenAI",
            "description": "Strict JSON mode with GPT models",
        },
        {
            "value": "anthropic",
            "label": "Anthropic",
            "description": "Native Claude models (Opus, Sonnet, Haiku)",
        },
        {
            "value": "deepseek",
            "label": "DeepSeek",
            "description": "Native DeepSeek models (V4 Pro, V4 Flash)",
        },
        {
            "value": RELAY_PROVIDER,
            "label": MANUAL_OPENAI_PROVIDERS[RELAY_PROVIDER]["label"],
            "description": f"OpenAI-compatible — {MANUAL_OPENAI_PROVIDERS[RELAY_PROVIDER]['default_base_url']}",
        },
        {
            "value": OPENCODE_GO_PROVIDER,
            "label": "OpenCode Go",
            "description": "OpenCode's coding subscription — opencode.ai/inference/go/openai/v1",
        },
        {
            "value": OPENCODE_ZEN_PROVIDER,
            "label": "OpenCode Zen",
            "description": "OpenCode's pay-as-you-go models — opencode.ai/zen/v1",
        },
        {
            "value": "openrouter",
            "label": "OpenRouter",
            "description": "Public multi-provider gateway (OpenAI, Anthropic, Google, etc.)",
        },
        {
            "value": "omniroute",
            "label": "OmniRoute",
            "description": "Local OpenAI-compatible gateway",
        },
    ]

    options.append({"value": "chatgpt", "label": "ChatGPT Plus/Pro",
                    "description": "Continue with ChatGPT / Войти через ChatGPT"})

    options.append({"value": "claude-agent", "label": "Claude Agent",
                    "description": "Continue with Claude / Войти через Claude"})

    # FreeFlow (beta)
    options.append({
        "value": "freeflow",
        "label": "FreeFlow LLM",
        "description": "Gemini/Groq via FreeFlow, JSON — best effort",
    })

    # Third-party OpenAI-compatible providers — one API key, manual model entry
    # (same tier as OmniRoute above; see MANUAL_OPENAI_PROVIDERS in llm_clients.py).
    for slug, config in MANUAL_OPENAI_PROVIDERS.items():
        if slug in (RELAY_PROVIDER, OPENCODE_GO_PROVIDER, OPENCODE_ZEN_PROVIDER):
            # Already listed above; skip them so none is offered twice.
            continue
        options.append({
            "value": slug,
            "label": config["label"],
            "description": f"OpenAI-compatible — {config['default_base_url']}",
        })

    # Add saved custom providers with protocol tags
    custom_providers = get_custom_providers()
    for name, info in custom_providers.items():
        provider_id = f"{CUSTOM_PROVIDER_PREFIX}{name}"
        label = info.get("label", name)
        protocol = info.get("protocol", "openai")
        proto_label = "Anthropic" if protocol == "anthropic" else "OpenAI"
        url = info.get("base_url", "")
        if len(url) > 40:
            url = url[:37] + "..."
        options.append({
            "value": provider_id,
            "label": f"{label} ({proto_label})",
            "description": f"Custom — {url}",
        })

    # Add "create new" option
    options.append({
        "value": CUSTOM_PROVIDER_PLACEHOLDER,
        "label": "+ Create custom provider...",
        "description": "Add a new OpenAI- or Anthropic-compatible endpoint",
    })


    selected = ui.choose_option(
        title="Select LLM Provider",
        current_value=current_provider,
        options=options,
    )

    if selected == CUSTOM_PROVIDER_PLACEHOLDER:
        new_provider = configure_custom_provider_interactively(ui, verbose)
        if new_provider:
            return new_provider
        return None

    return selected


def change_provider_api_key(
    config: AgentConfig, verbose: bool, ui: AgentUI | None = None
) -> bool:
    """Prompt for and save new API key(s) for the currently active provider.

    Returns True if at least one key was updated, False if the user left every
    prompt empty (kept the current key) or cancelled.
    """
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    provider = config.provider
    if provider == "claude-agent":
        from kernel.providers.claude_agent import login
        login(reauthenticate=True)
        return True
    if provider == "chatgpt":
        from kernel.providers.chatgpt_auth import account_status, login
        login(account_id=account_status()["active"] or None)
        return True

    if is_custom_provider(provider):
        name = extract_custom_provider_name(provider)
        info = get_custom_provider_by_name(name) or {}
        new_key = ui.prompt_secret(
            title=f"New API key for {provider_label(provider)}",
            current_value=info.get("api_key", ""),
            help_text="Leave empty and press Enter to keep the current key.",
        )
        if not new_key:
            return False
        info["api_key"] = new_key
        save_custom_provider(name, info)
        return True

    keys_to_update = required_secret_keys_for_provider(
        provider, [config.fast_model, config.smart_model]
    )
    if not keys_to_update:
        return False

    updated_any = False
    for key_name in keys_to_update:
        label = secret_label_for_key(key_name)
        existing = load_available_credentials((key_name,)).get(key_name, "")
        new_value = ui.prompt_secret(
            title=f"New {label}",
            current_value=existing,
            help_text="Leave empty and press Enter to keep the current key.",
        )
        if not new_value:
            continue
        set_provider_secret(key_name, new_value)
        updated_any = True
    return updated_any


def choose_session(agent, verbose: bool, ui: AgentUI | None = None) -> str | None:
    """Select or manage sessions via Rich UI."""
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    sessions = agent._list_sessions()
    current = getattr(agent, "current_session", "default")

    options: list[dict[str, str]] = []
    for name in sessions:
        prefix = "● " if name == current else "  "
        title = session_display_title(agent._read_session_document(name))
        label = f"{prefix}{name} — {title}"
        options.append({
            "value": name,
            "label": label,
            "description": "current session" if name == current else "",
        })
    # Always show current session even if no file exists yet
    if current not in sessions and current != "default":
        options.append({
            "value": current,
            "label": f"● {current}",
            "description": "current session",
        })

    options.append({
        "value": "__new__",
        "label": "+ Create new session...",
        "description": "Start a fresh named session",
    })

    if len(sessions) > 1:
        options.append({
            "value": "__delete__",
            "label": "✕ Delete a session...",
            "description": "Remove a saved session",
        })

    selected = ui.choose_option(
        title=f"Manage Sessions (current: {current})",
        current_value=current,
        options=options,
        help_text="↑/↓ — select, Enter — switch, Esc — cancel",
    )

    if selected is None:
        return None

    if selected == "__new__":
        name = ui.prompt_text(
            title="New session name:",
            current_value="",
            help_text="Only lowercase letters, digits, hyphens, underscores.",
        )
        if name is None or not name.strip():
            return None
        name = name.strip().lower()
        if not is_valid_session_name(name):
            console.print(
                "[yellow]Invalid session name. Use 1-64 lowercase letters, "
                "digits, hyphens, or underscores; start with a letter or digit.[/yellow]"
            )
            return None
        try:
            agent.new_session(name)
        except ValueError as error:
            console.print(_display_text(error, "yellow"))
            return None
        console.print(_display_text(f"Session {name} created.", "green"))
        return name

    if selected == "__delete__":
        delete_options = [{"value": n, "label": n} for n in sessions if n != current]
        if not delete_options:
            return None
        to_delete = ui.choose_option(
            title="Delete session:",
            current_value="",
            options=delete_options,
            help_text="Cannot delete the active session",
        )
        if to_delete is None:
            return None
        agent._delete_session(to_delete)
        console.print(
            _display_text(f"Session {to_delete} deleted.", "green")
        )
        return current

    if selected != current:
        agent.switch_session(selected)
        history_count = len(getattr(agent, "_session_history", []))
        chat_count = len(getattr(agent, "_chat_history", [])) - 1 if hasattr(agent, "_chat_history") else 0
        console.print(
            _display_text(
                f"Switched to session {selected} "
                f"({history_count} tasks, {chat_count} chat msgs)",
                "green",
            )
        )
        # Display session context summary
        history = getattr(agent, "_session_history", [])
        if history:
            console.print("[dim]── Session context ──[/dim]")
            for entry in history[-3:]:
                role_color = {"coder": "green", "reader": "yellow", "devops": "magenta", "chat": "cyan", "universal": "blue"}.get(entry.get("role", ""), "white")
                history_line = Text("  ")
                history_line.append(
                    sanitize_display_text(str(entry.get("role", "?"))),
                    style=role_color,
                )
                history_line.append(
                    " "
                    + sanitize_display_text(
                        str(entry.get("goal", ""))[:100]
                    )
                )
                console.print(history_line)
        return selected
    return None


def choose_role(
    current_role: str | None, verbose: bool, ui: AgentUI | None = None
) -> str | None:
    """Select agent role via Rich UI. Returns role string or None if cancelled."""
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)

    options: list[dict[str, str]] = [
        {
            "value": "auto",
            "label": "Auto (automatic role detection)",
            "description": "Agent automatically detects role from your request (coder/reader/devops/chat)",
        },
        {
            "value": "coder",
            "label": "Coder",
            "description": "Code generation, editing, debugging, refactoring, testing",
        },
        {
            "value": "reader",
            "label": "Reader",
            "description": "Read-only: inspect/analyze files and report; writes are disabled",
        },
        {
            "value": "devops",
            "label": "DevOps",
            "description": "Infrastructure, deployment, server management, CI/CD, Docker",
        },
        {
            "value": "chat",
            "label": "Chat",
            "description": "Questions, explanations, advice, brainstorming, discussions",
        },
        {
            "value": "universal",
            "label": "Universal",
            "description": "Chat with the full tool set: answers, or reads/edits/runs as the request needs",
        },
    ]

    # Display current as "auto" if not set
    current_display = current_role if current_role else "auto"

    selected = ui.choose_option(
        title="Select Agent Role",
        current_value=current_display,
        options=options,
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )

    return selected


def choose_effort(
    current_level: str, verbose: bool, ui: AgentUI | None = None
) -> str | None:
    """Select the global reasoning-effort level. Returns the level or None."""
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)

    options = [
        {"value": level, "label": level, "description": EFFORT_DESCRIPTIONS[level]}
        for level in EFFORT_LEVELS
    ]

    return ui.choose_option(
        title="Reasoning effort (applies to every provider)",
        current_value=normalize_effort(current_level),
        options=options,
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )


_EDIT_MODE_OPTIONS = (
    ("manual", "Manual mode", "Every overwrite of an existing file asks you first, with a diff"),
    ("accept_edits", "Accept edits mode", "File changes go through without a question; only commands still ask"),
)


def choose_edit_mode(current: str, verbose: bool, ui: AgentUI | None = None) -> str | None:
    """Pick whether file edits need a confirmation. Returns the mode or None."""
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    return ui.choose_option(
        title="Edit approval mode",
        current_value=current,
        options=[
            {"value": value, "label": label, "description": description}
            for value, label, description in _EDIT_MODE_OPTIONS
        ],
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )


def apply_edit_mode(agent, mode: str) -> None:
    """Switch the live executor between asking about file edits and accepting them."""
    agent.executor.write_approval_enabled = mode == "manual"


def choose_style(verbose: bool, ui: AgentUI | None = None) -> str | None:
    """Pick the working style; the chat style follows from it.

    Returns the agent style name or None if the user cancelled.
    """
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)

    options = [
        {"value": name, "label": name, "description": description}
        for name, description in get_style_options().items()
    ]
    return ui.choose_option(
        title="Select style",
        current_value=get_saved_style("agents"),
        options=options,
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )


_WEB_SEARCH_PROVIDER_DESCRIPTIONS = {
    "auto": "First configured one: SearXNG, Tavily, Brave, Exa, then Gemini",
    "tavily": "Tavily Search API (needs an API key)",
    "brave": "Brave Search API (needs an API key)",
    "exa": "Exa neural search (needs an API key)",
    "gemini": "Google Search through Gemini (needs a Google AI Studio key)",
    "searxng": "Your own SearXNG instance (needs its base URL)",
}


def choose_web_search_provider(
    verbose: bool, ui: AgentUI | None = None
) -> tuple[bool, str] | None:
    """Pick the web search provider and enter its API key (or SearXNG URL).

    Returns None when the person cancelled, otherwise ``(saved, message)``.
    Nothing is written unless the chosen provider ends up with a credential.
    """
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)

    current = get_web_search_settings()
    provider = ui.choose_option(
        title="Web search provider",
        current_value=current.provider,
        options=[
            {"value": name, "label": name, "description": _WEB_SEARCH_PROVIDER_DESCRIPTIONS[name]}
            for name in WEB_SEARCH_PROVIDERS
        ],
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )
    if provider is None:
        return None

    secrets: dict[str, str] = {}
    keyed_providers = {
        "tavily": (TAVILY_API_KEY_KEY, current.tavily_api_key),
        "brave": (BRAVE_API_KEY_KEY, current.brave_api_key),
        "exa": (EXA_API_KEY_KEY, current.exa_api_key),
        "gemini": (GEMINI_SEARCH_API_KEY_KEY, current.gemini_api_key),
    }
    if provider in keyed_providers:
        key_name, existing = keyed_providers[provider]
        label = secret_label_for_key(key_name)
        entered = ui.prompt_secret(
            title=label,
            current_value=existing,
            help_text="Leave empty and press Enter to keep the current key.",
        )
        key = (entered or existing).strip()
        if not key:
            return False, _bi(
                f"No {label} entered; the provider was not changed.",
                f"{label} не введён; провайдер не изменён.",
            )
        secrets[key_name] = key
    elif provider == "searxng":
        entered = ui.prompt_text(
            title="SearXNG base URL",
            current_value=current.searxng_base_url,
            help_text="For example http://localhost:8080 — Enter keeps the current value.",
        )
        url = (entered or current.searxng_base_url).strip().rstrip("/")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False, _bi(
                "The SearXNG address must start with http:// or https://; nothing was changed.",
                "Адрес SearXNG должен начинаться с http:// или https://; ничего не изменено.",
            )
        secrets[SEARXNG_BASE_URL_KEY] = url

    save_web_search_settings(provider, secrets)
    return True, _bi(
        f"Web search provider set to: {provider}",
        f"Провайдер веб-поиска: {provider}",
    )


# ── /settings-api ════════════════════════════════════════════════════════════
# Menu rows carry the current value only; the long explanation belongs to the
# edit panel, where there is room for it and where the user is about to need it.

_API_SETTINGS_RESET = "__reset__"
_API_SETTINGS_DONE = "__done__"

# Knobs the running agent reads per call, so an edit lands on the next step.
# Everything else here is consumed once, at launch.
_LIVE_API_SETTING_KEYS = frozenset(
    {
        "request_interval",
        "request_timeout",
        "max_retries",
        "retry_base_delay",
        "context_tokens",
        "response_cache",
        "model_fallbacks",
    }
)


def _api_setting_status(
    setting: ApiSetting,
    value: bool | int | float,
    config: AgentConfig,
) -> str:
    """The value column of one settings row, saying what actually applies."""
    rendered = format_value(setting, value)
    if setting.key == "context_tokens" and not value:
        derived = derived_prompt_budget(config.provider, config.fast_model)
        grouped = f"{derived:,}".replace(",", " ")
        rendered = f"{rendered} — {grouped} for {config.fast_model}"
    env_var = active_env_override(setting)
    if env_var:
        rendered = f"{rendered} (ignored: {env_var} is set)"
    return rendered


def _api_settings_menu_options(
    values: dict[str, bool | int | float],
    config: AgentConfig,
) -> list[dict[str, str]]:
    rows = [
        {
            "value": setting.key,
            "label": setting.label,
            "description": _api_setting_status(setting, values[setting.key], config),
        }
        for setting in API_SETTINGS
    ]
    rows.append(
        {
            "value": _API_SETTINGS_RESET,
            "label": "Reset all",
            "description": "Back to Kvist's shipped defaults",
        }
    )
    rows.append({"value": _API_SETTINGS_DONE, "label": "Done", "description": ""})
    return rows


def _edit_api_toggle(ui: AgentUI, setting: ApiSetting, value: bool) -> bool | None:
    selected = ui.choose_option(
        title=setting.label,
        options=[
            {"value": "on", "label": "On"},
            {"value": "off", "label": "Off"},
        ],
        current_value="on" if value else "off",
        help_text=setting.description,
    )
    if selected is None:
        return None
    return selected == "on"


def _edit_api_number(
    ui: AgentUI,
    setting: ApiSetting,
    value: int | float,
) -> int | float | None:
    """Ask for a number until it is one this setting accepts, or cancelled."""
    notice = ""
    while True:
        typed = ui.prompt_text(
            title=setting.label,
            current_value=format_value(setting, value),
            help_text=f"{setting.description}\n{range_hint(setting)}{notice}",
        )
        if typed is None:
            return None
        try:
            return parse_number(setting, typed)
        except ValueError as error:
            notice = f"\n\n{error}"


def _edit_api_setting(
    ui: AgentUI,
    setting: ApiSetting,
    value: bool | int | float,
) -> bool | int | float | None:
    if setting.kind == "bool":
        return _edit_api_toggle(ui, setting, bool(value))
    return _edit_api_number(ui, setting, value)


def _commit_api_settings(
    config: AgentConfig,
    values: dict[str, bool | int | float],
) -> None:
    store_api_settings(values)
    apply_api_settings(config)


def configure_api_settings(
    config: AgentConfig, verbose: bool, ui: AgentUI | None = None
) -> set[str]:
    """Run the API settings dialog. Returns the keys the user changed.

    Every edit is persisted and applied to *config* as it is made, so closing
    the dialog is not a commit step and cancelling one field never discards
    another.
    """
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    values = load_api_settings()
    changed: set[str] = set()
    # The menu reopens after every edit, so it reopens on the row just edited
    # instead of sending the user back to the top of the list each time.
    cursor = API_SETTINGS[0].key

    while True:
        chosen = ui.choose_option(
            title=f"API settings — {provider_label(config.provider)}",
            options=_api_settings_menu_options(values, config),
            current_value=cursor,
            help_text="↑/↓ — select, Enter — edit, Esc — close",
        )
        if chosen is None or chosen == _API_SETTINGS_DONE:
            return changed
        cursor = chosen

        if chosen == _API_SETTINGS_RESET:
            if confirm_api_settings_reset(ui):
                defaults = default_api_settings()
                changed.update(
                    key for key, value in values.items() if value != defaults[key]
                )
                values = defaults
                _commit_api_settings(config, values)
            continue

        setting = setting_for(chosen)
        updated = _edit_api_setting(ui, setting, values[setting.key])
        if updated is None or updated == values[setting.key]:
            continue
        values[setting.key] = updated
        _commit_api_settings(config, values)
        changed.add(setting.key)


def confirm_api_settings_reset(ui: AgentUI) -> bool:
    return (
        ui.choose_option(
            title="Reset every API setting to its default?",
            options=[
                {"value": "no", "label": "No, keep them"},
                {"value": "yes", "label": "Yes, reset"},
            ],
            current_value="no",
            help_text="Enter — confirm, Esc — cancel",
        )
        == "yes"
    )


def confirm_revert(file_count: int, verbose: bool) -> bool:
    """Ask the user to confirm a workspace revert. Returns True if confirmed."""
    ui = TerminalBannerUI(console=console, verbose=verbose)
    confirmed = ui.choose_option(
        title=f"Revert {file_count} agent-changed file(s)?",
        options=[
            {"value": "no", "label": "No, cancel"},
            {"value": "yes", "label": "Yes, revert"},
        ],
        current_value="no",
        help_text="Enter — confirm, Esc — cancel",
    )
    return confirmed == "yes"


def _terminal_supports_mouse_clicks() -> bool:
    """Best-effort check for xterm-style mouse click reporting.

    The Linux virtual console (``TERM=linux``) and non-terminal streams never
    forward mouse events to the process; anything else that identifies a real
    terminal type is assumed capable — prompt_toolkit's own mouse protocol
    degrades to an inert click rather than corrupting input if this guess is
    wrong, so the cost of a false positive is just "the button did nothing."
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    if os.name == "nt":
        return True
    return os.environ.get("TERM", "").strip().lower() not in ("", "dumb", "linux")


def confirm_with_mouse_checkbox(title: str, checkbox_text: str) -> bool | None:
    """Mouse-click checkbox + OK/Cancel confirmation for a destructive action.

    Returns ``True`` if the box was checked and OK was activated, ``False`` if
    cancelled, or ``None`` if this terminal cannot be trusted to report mouse
    clicks — the caller falls back to a keyboard-only confirmation in that case.
    """
    if not _terminal_supports_mouse_clicks():
        return None

    from prompt_toolkit.application import Application, get_app
    from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
    from prompt_toolkit.key_binding.bindings.focus import focus_next, focus_previous
    from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
    from prompt_toolkit.widgets import Button, Checkbox, Frame, Label

    checkbox = Checkbox(text=checkbox_text)
    result = {"value": False}

    def submit() -> None:
        result["value"] = checkbox.checked
        get_app().exit()

    def cancel() -> None:
        result["value"] = False
        get_app().exit()

    ok_button = Button(text="OK", handler=submit)
    cancel_button = Button(text="Cancel", handler=cancel)

    root = Frame(
        HSplit(
            [
                Label(text=title),
                Window(height=1),
                checkbox,
                Window(height=1),
                VSplit([ok_button, Window(width=2), cancel_button]),
            ]
        ),
        title="Confirm",
    )

    nav_bindings = KeyBindings()
    nav_bindings.add("tab")(focus_next)
    nav_bindings.add("s-tab")(focus_previous)

    escape_bindings = KeyBindings()

    @escape_bindings.add("escape")
    @escape_bindings.add("c-c")
    def _cancel(event) -> None:
        result["value"] = False
        event.app.exit()

    app = Application(
        layout=Layout(root, focused_element=checkbox),
        key_bindings=merge_key_bindings([nav_bindings, escape_bindings]),
        mouse_support=True,
        full_screen=True,
    )
    app.run()
    return result["value"]


def _model_picker_options(provider: str) -> tuple[list[dict[str, str]], bool]:
    """Return model picker options for a provider, preferring the live catalog.

    Queries the provider's /v1/models endpoint using stored credentials and
    falls back to the static curated hints when discovery fails, returns
    nothing, or when /settings-api has turned dynamic model loading off. The
    second element marks whether the options are live.
    """
    if not dynamic_model_loading_enabled():
        return get_model_options(provider), False
    try:
        required_keys = required_secret_keys_for_provider(provider, [])
        credentials = load_available_credentials(required_keys)
        available_models, _error = fetch_available_models(provider, credentials)
        options = get_model_options(provider, available_models)
        if options:
            return options, True
    except Exception:
        pass
    return get_model_options(provider), False


def choose_models(
    provider: str,
    current_models: dict[str, str],
    verbose: bool,
    ui: AgentUI | None = None,
) -> dict[str, str] | None:
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    options, _is_live = _model_picker_options(provider)
    if not options:
        return None

    role_labels = {
        "fast": "Fast model",
        "smart": "Smart model",
    }
    selected = dict(current_models)
    original = dict(current_models)

    for role in MODEL_ROLES:
        chosen = ui.choose_option(
            title=f"Select model for {role_labels[role]}",
            current_value=selected.get(role, options[0]["value"]),
            options=options,
            help_text="↑/↓ — select model, Enter — confirm, Esc — cancel all",
        )
        if chosen is None:
            return None
        selected[role] = chosen

    if selected == original:
        return selected
    return selected


def select_models_interactively(
    config: AgentConfig, verbose: bool, ui: AgentUI | None = None
) -> dict[str, str] | None:
    """Route the /models wizard to the picker matching the active provider."""
    current_models = {
        "fast": config.fast_model,
        "smart": config.smart_model,
    }
    if ui is None:
        ui = TerminalBannerUI(console=console, verbose=verbose)
    if config.provider == OMNIROUTE_PROVIDER:
        return configure_omniroute_models_interactively(ui, current_models=current_models)
    if config.provider == OPENROUTER_PROVIDER:
        return configure_openrouter_models_interactively(ui, current_models=current_models)
    if config.provider in MANUAL_OPENAI_PROVIDERS:
        return configure_manual_provider_models_interactively(
            ui, current_models=current_models, provider=config.provider
        )
    if is_custom_provider(config.provider):
        return configure_custom_provider_models_interactively(ui, current_models=current_models)
    return choose_models(
        provider=config.provider,
        current_models=current_models,
        verbose=verbose,
        ui=ui,
    )


# ── Custom Provider Wizard ═══════════════════════════════════════════════════


def configure_custom_provider_interactively(ui: AgentUI, verbose: bool) -> str | None:
    """RichUI wizard to create a new custom OpenAI- or Anthropic-compatible provider.

    Walks the user through: name, protocol, base URL, API key (optional), display
    label, and models. Returns ``\"custom:<name>\"`` on success or ``None`` if cancelled.
    """
    console.print()
    console.print(Panel(
        "[bold bright_cyan]Create Custom Provider[/bold bright_cyan]\n"
        "[dim]Configure an OpenAI- or Anthropic-compatible endpoint as a custom provider.[/dim]",
        border_style="bright_cyan",
    ))

    # ── Step 1: Provider name ──────────────────────────────────────────
    existing_names = set(get_custom_providers().keys())
    while True:
        name = ui.prompt_text(
            title="Enter a short provider ID:",
            current_value="",
            help_text=(
                "Only lowercase letters, digits, hyphens and underscores.\n"
                "Example: my-llama, local-vllm, company-gateway"
            ),
        )
        if name is None:
            console.print("[yellow]Provider creation cancelled.[/yellow]")
            return None
        try:
            name = validate_provider_name(name)
        except CustomProviderError as error:
            console.print(_display_text(str(error), "red"))
            continue
        if name in existing_names:
            console.print(
                _display_text(
                    f"Provider {name!r} already exists. "
                    "Choose a different name.",
                    "red",
                )
            )
            continue
        break

    # ── Step 2: Protocol ──────────────────────────────────────────────
    protocol = ui.choose_option(
        title="Select protocol:",
        options=[
            {
                "value": "openai",
                "label": "OpenAI-compatible",
                "description": "Uses OpenAI API format (most common)",
            },
            {
                "value": "anthropic",
                "label": "Anthropic-compatible",
                "description": "Uses Anthropic Messages API format",
            },
        ],
        current_value="openai",
        help_text="↑/↓ — select, Enter — confirm",
    )
    if protocol is None:
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None

    # ── Step 3: Base URL ──────────────────────────────────────────────
    if protocol == "anthropic":
        url_help = (
            "Anthropic-compatible endpoint URL.\n"
            "Example: https://api.anthropic.com or https://gateway.example.com"
        )
    else:
        url_help = (
            "OpenAI-compatible endpoint URL.\n"
            "Example: http://localhost:8080/v1 or https://api.example.com/v1"
        )

    while True:
        base_url = ui.prompt_text(
            title="Enter base URL:",
            current_value="",
            help_text=url_help,
        )
        if base_url is None:
            console.print("[yellow]Provider creation cancelled.[/yellow]")
            return None
        base_url = base_url.strip()
        if not base_url:
            console.print("[red]Base URL cannot be empty.[/red]")
            continue
        if not base_url.startswith(("http://", "https://")):
            choice = ui.choose_option(
                title="base URL must start with https://.",
                options=[
                    {"value": "add_https", "label": "Add https:// automatically"},
                    {"value": "retry", "label": "Enter again"},
                ],
                current_value="add_https",
                help_text="Enter — confirm, Esc — cancel",
            )
            if choice is None:
                console.print("[yellow]Provider creation cancelled.[/yellow]")
                return None
            if choice == "add_https":
                base_url = "https://" + base_url
                break
            else:
                continue
        break

    if protocol == "openai":
        url_stripped = base_url.strip()
        while url_stripped.endswith("/"):
            url_stripped = url_stripped[:-1]

        from urllib.parse import urlparse
        parsed = urlparse(url_stripped)
        path = parsed.path.strip("/")

        if not path:
            choice = ui.choose_option(
                title=(
                    "base URL has no path suffix; most OpenAI-compatible endpoints "
                    "require /v1, and requests will 404 without it."
                ),
                options=[
                    {"value": "add", "label": "Add /v1 (recommended)"},
                    {"value": "keep", "label": "Keep as is"},
                ],
                current_value="add",
                help_text="Enter — confirm, Esc — cancel",
            )
            if choice is None:
                console.print("[yellow]Provider creation cancelled.[/yellow]")
                return None
            if choice == "add":
                base_url = url_stripped + "/v1"
            else:
                base_url = url_stripped
        else:
            base_url = url_stripped

    # ── Step 3b: Streaming support ──────────────────────────────────────
    streaming_choice = ui.choose_option(
        title="Does this endpoint support streaming responses?",
        options=[
            {
                "value": "no",
                "label": "No / not sure (recommended)",
                "description": (
                    "Many third-party OpenAI-compatible gateways handle plain "
                    "requests correctly but break on stream=true. If in doubt, "
                    "keep this off."
                ),
            },
            {
                "value": "yes",
                "label": "Yes, streaming is verified to work",
                "description": "Enable stream=true requests for this provider.",
            },
        ],
        current_value="no",
        help_text="↑/↓ — select, Enter — confirm",
    )
    if streaming_choice is None:
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None
    streaming = streaming_choice == "yes"

    # ── Step 4: API key (optional, masked) ─────────────────────────────
    api_key = ui.prompt_secret(
        title="Enter API key (optional, press Enter to skip):",
        current_value="",
        help_text="Leave empty if the endpoint does not require authentication.",
    )
    if api_key is None:
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None
    api_key = api_key.strip()

    # ── Step 5: Display label ─────────────────────────────────────────
    default_label = name.replace("-", " ").replace("_", " ").title()
    label = ui.prompt_text(
        title="Enter display name:",
        current_value=default_label,
        help_text="Human-readable name shown in the provider list.",
    )
    if label is None:
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None
    label = label.strip() or default_label

    # ── Step 6: Models ────────────────────────────────────────────────
    role_labels = {"fast": "Fast", "smart": "Smart"}
    console.print()
    action = ui.choose_option(
        title="Model configuration:",
        options=[
            {
                "value": "one",
                "label": "Enter one model ID for all roles",
            },
            {
                "value": "each",
                "label": "Enter separate model IDs for each role",
            },
        ],
        current_value="one",
        help_text="↑/↓ — select, Enter — confirm, Esc — cancel",
    )
    if action is None:
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None

    models: dict[str, str] = {}
    if action == "one":
        model_id = ui.prompt_text(
            title="Enter model ID for all roles:",
            current_value="",
            help_text="The model identifier used by the endpoint (e.g. gpt-4, llama-4, my-model).",
        )
        if model_id is None:
            console.print("[yellow]Provider creation cancelled.[/yellow]")
            return None
        model_id = model_id.strip()
        if not model_id:
            console.print("[red]Model ID cannot be empty.[/red]")
            return None
        for role in MODEL_ROLES:
            models[role] = model_id
    else:
        for role in MODEL_ROLES:
            model_id = ui.prompt_text(
                title=f"Enter model ID for {role_labels[role]} role:",
                current_value="",
                help_text=f"Model identifier for the {role} role.",
            )
            if model_id is None:
                console.print("[yellow]Provider creation cancelled.[/yellow]")
                return None
            model_id = model_id.strip()
            if not model_id:
                console.print(
                    _display_text(
                        f"Model ID for {role} cannot be empty.",
                        "red",
                    )
                )
                return None
            models[role] = model_id

    # ── Step 7: Confirm ───────────────────────────────────────────────
    console.print()
    proto_display = "Anthropic-compatible" if protocol == "anthropic" else "OpenAI-compatible"
    summary = Text()

    def append_summary(label_text: str, value: str, style: str = "") -> None:
        summary.append(f"{label_text}: ", style="bold")
        summary.append(sanitize_display_text(value), style=style)
        summary.append("\n")

    append_summary("Provider ID", name)
    append_summary("Display name", label)
    append_summary("Protocol", proto_display)
    append_summary("Base URL", base_url)
    append_summary(
        "API key",
        "configured" if api_key else "none",
        "green" if api_key else "dim",
    )
    append_summary("Streaming", "enabled" if streaming else "disabled")
    summary.append("Models:\n", style="bold")
    for role in MODEL_ROLES:
        summary.append(f"  {role_labels[role]:8s} ")
        summary.append(sanitize_display_text(models[role]))
        summary.append("\n")

    console.print(Panel(
        summary,
        title="Provider Summary",
        border_style="bright_cyan",
    ))

    confirmed = ui.choose_option(
        title="Create this provider?",
        options=[
            {"value": "yes", "label": "Yes, create provider"},
            {"value": "no", "label": "No, cancel"},
        ],
        current_value="yes",
        help_text="Enter — confirm, Esc — cancel",
    )
    if confirmed != "yes":
        console.print("[yellow]Provider creation cancelled.[/yellow]")
        return None

    # ── Save ──────────────────────────────────────────────────────────
    # Route through the same normaliser the GUI uses so the persisted shape is
    # defined in exactly one place. The wizard already applied these rules
    # interactively, so this pass is idempotent.
    name, provider_config = normalize_custom_provider_payload({
        "name": name,
        "label": label,
        "protocol": protocol,
        "base_url": base_url,
        "api_key": api_key,
        "models": models,
        "streaming": streaming,
    })
    save_custom_provider(name, provider_config)
    provider_id = f"{CUSTOM_PROVIDER_PREFIX}{name}"
    console.print(
        _display_text(
            f"Custom provider {label} created successfully!",
            "green",
        )
    )
    console.print(_display_text(f"Provider ID: {provider_id}", "dim"))
    return provider_id


def configure_custom_provider_models_interactively(
    ui: AgentUI,
    current_models: dict[str, str],
) -> dict[str, str] | None:
    """Interactive model configuration for an existing custom provider."""
    role_labels = {"fast": "Fast", "smart": "Smart"}

    console.print()
    console.print("[bold cyan]Custom Provider — Model Configuration[/bold cyan]")
    console.print("[dim]Enter model IDs for each role.[/dim]")

    console.print()
    console.print("[bold]Current models:[/bold]")
    for role in MODEL_ROLES:
        model = current_models.get(role, "")
        label = role_labels.get(role, role)
        _print_model_row(label, model)

    console.print()
    action = ui.choose_option(
        title="Select action:",
        options=[
            {
                "value": "one",
                "label": "Enter one model id for all roles",
            },
            {
                "value": "each",
                "label": "Enter a separate model id per role",
            },
            {
                "value": "keep",
                "label": "Keep current models (unchanged)",
            },
        ],
        current_value="",
        help_text="Enter — cancel and keep current models",
    )

    if action is None or action == "keep":
        return dict(current_models) if action == "keep" else None

    if action == "one":
        first_model = current_models.get("fast", "")
        model_id = ui.prompt_text(
            title="Enter model ID for all roles:",
            current_value=first_model,
            help_text="Model identifier for this provider's endpoint.",
        )
        if model_id is None or not model_id.strip():
            return None

        selected: dict[str, str] = {}
        for role in MODEL_ROLES:
            selected[role] = model_id.strip()

        console.print(
            _display_text(
                f"Model set to {model_id} for all roles.",
                "green",
            )
        )
        return selected

    if action == "each":
        selected = {}
        for role in MODEL_ROLES:
            model_id = ui.prompt_text(
                title=f"Enter model ID for {role_labels[role]} role:",
                current_value=current_models.get(role, ""),
                help_text=f"{_ROLE_HINTS[role]} Model identifier for this provider's endpoint.",
            )
            if model_id is None or not model_id.strip():
                return None
            selected[role] = model_id.strip()

        console.print(_display_text("Models set per role.", "green"))
        return selected

    return None


def configure_openrouter_models_interactively(
    ui: AgentUI,
    current_models: dict[str, str],
) -> dict[str, str] | None:
    """Interactively configure OpenRouter models via a menu.

    OpenRouter has a curated model list but also supports custom model ids
    in provider/model format (e.g. openai/gpt-5.4-mini, anthropic/claude-sonnet-4-6).
    """
    # ── Header: explain OpenRouter ═══════════════════════════════════════
    console.print()
    console.print(
        "[bold cyan]OpenRouter Model Configuration[/bold cyan]"
    )
    console.print(
        "[dim]OpenRouter provides access to models from OpenAI, Anthropic, Google, Meta, and more.[/dim]"
    )
    console.print(
        "[dim]Select from popular models below or choose custom input for other models.[/dim]"
    )

    # ── Show current models ════════════════════════════════════════════
    role_labels = {
        "fast": "Fast",
        "smart": "Smart",
    }
    console.print()
    console.print("[bold]Current models:[/bold]")
    for role in MODEL_ROLES:
        model = current_models.get(role, "")
        label = role_labels.get(role, role)
        _print_model_row(label, model, OPENROUTER_PROVIDER)

    # ── Menu ════════════════════════════════════════════════════════════
    picker_options, picker_is_live = _model_picker_options(OPENROUTER_PROVIDER)
    console.print()
    action = ui.choose_option(
        title="Select action:",
        options=[
            {
                "value": "pick",
                "label": (
                    "Choose from the live OpenRouter model catalog"
                    if picker_is_live
                    else "Choose from popular OpenRouter models"
                ),
            },
            {
                "value": "custom",
                "label": "Enter custom model id for all roles",
            },
            {
                "value": "keep",
                "label": "Keep current models (unchanged)",
            },
        ],
        current_value="",
        help_text="Enter — cancel and keep current models",
    )

    if action is None:
        return None

    if action == "keep":
        console.print("[green]Current models kept.[/green]")
        return dict(current_models)

    # ── Pick from predefined options ═════════════════════════════════════
    if action == "pick":
        options = picker_options
        selected = dict(current_models)
        original = dict(current_models)

        for role in MODEL_ROLES:
            chosen = ui.choose_option(
                title=f"Select model for {role_labels[role]}",
                current_value=selected.get(role, options[0]["value"]),
                options=options,
                help_text="↑/↓ — select model, Enter — confirm, Esc — cancel all",
            )
            if chosen is None:
                return None
            selected[role] = chosen

        console.print("[green]Models selected from OpenRouter catalog.[/green]")
        return selected

    # ── Custom model id input ═══════════════════════════════════════════
    if action == "custom":
        first_model = current_models.get("fast", "")
        model_id = ui.prompt_text(
            title="Enter OpenRouter model id for all roles:",
            current_value=first_model,
            help_text=(
                "Format: provider/model (e.g. openai/gpt-5.4-mini)\n"
                "See https://openrouter.ai/models for full list."
            ),
        )

        if model_id is None:
            return None

        if not model_id:
            console.print("[yellow]Model id cannot be empty.[/yellow]")
            return None

        # Validate using the same OmniRoute validator (provider/model format)
        validation_error = validate_omniroute_model_id(model_id)
        if validation_error:
            console.print(
                _display_text(
                    f"Invalid model id: {validation_error}",
                    "red",
                )
            )
            return None

        selected: dict[str, str] = {}
        for role in MODEL_ROLES:
            selected[role] = model_id

        console.print(
            _display_text(
                f"Model set to {model_id} for all roles.",
                "green",
            )
        )
        return selected

    return None


def configure_omniroute_models_interactively(
    ui: AgentUI,
    current_models: dict[str, str],
) -> dict[str, str] | None:
    """Interactively configure OmniRoute models via a menu.

    OmniRoute has no static model list — models are dynamic and depend on
    connected providers. Users enter model ids manually in provider/model
    format (e.g. kr/claude-sonnet-4.5, ds-web/deepseek-v4-pro).
    """
    # ── Header: explain OmniRoute ══════════════════════════════════════
    console.print()
    console.print(
        "[bold cyan]OmniRoute Model Configuration[/bold cyan]"
    )
    console.print(
        "[dim]OmniRoute uses dynamic model ids — no static model list.[/dim]"
    )
    console.print(
        "[dim]Enter model ids manually in provider/model format "
        "(e.g. [bold]kr/claude-sonnet-4.5[/bold], [bold]ds-web/deepseek-v4-pro[/bold]).[/dim]"
    )

    # ── Show current models ════════════════════════════════════════════
    role_labels = {
        "fast": "Fast",
        "smart": "Smart",
    }
    console.print()
    console.print("[bold]Current models:[/bold]")
    for role in MODEL_ROLES:
        model = current_models.get(role, "")
        label = role_labels.get(role, role)
        _print_model_row(label, model)

    # ── Menu ════════════════════════════════════════════════════════════
    console.print()
    action = ui.choose_option(
        title="Select action:",
        options=[
            {
                "value": "one",
                "label": "Enter one model id for all roles",
            },
            {
                "value": "each",
                "label": "Enter a separate model id per role",
            },
            {
                "value": "keep",
                "label": "Keep current models (unchanged)",
            },
        ],
        current_value="",
        help_text="Enter — cancel and keep current models",
    )

    if action is None:
        return None

    if action == "keep":
        console.print("[green]Current models kept.[/green]")
        return dict(current_models)

    # ── One model id for all roles ═══════════════════════════════════════
    if action == "one":
        first_model = current_models.get("fast", "")
        model_id = ui.prompt_text(
            title="Enter OmniRoute model id for all roles:",
            current_value=first_model,
            help_text=(
                "Format: provider/model (e.g. ds-web/deepseek-v4-pro)\n"
                "Type 'auto' for OmniRoute auto-routing."
            ),
        )

        if model_id is None:
            # User cancelled text input
            return None

        if not model_id:
            console.print("[yellow]Model id cannot be empty.[/yellow]")
            return None

        validation_error = validate_omniroute_model_id(model_id)
        if validation_error:
            console.print(
                _display_text(
                    f"Invalid model id: {validation_error}",
                    "red",
                )
            )
            return None

        selected: dict[str, str] = {}
        for role in MODEL_ROLES:
            selected[role] = model_id

        console.print(
            _display_text(
                f"Model set to {model_id} for all roles.",
                "green",
            )
        )
        return selected

    # ── Separate model id per role ═══════════════════════════════════════
    if action == "each":
        selected = {}
        for role in MODEL_ROLES:
            model_id = ui.prompt_text(
                title=f"Enter OmniRoute model id for {role_labels[role]} role:",
                current_value=current_models.get(role, ""),
                help_text=(
                    f"{_ROLE_HINTS[role]}\n"
                    "Format: provider/model (e.g. ds-web/deepseek-v4-pro). "
                    "Type 'auto' for OmniRoute auto-routing."
                ),
            )
            if model_id is None:
                return None
            if not model_id:
                console.print(
                    _display_text(f"Model id for {role} cannot be empty.", "yellow")
                )
                return None

            validation_error = validate_omniroute_model_id(model_id)
            if validation_error:
                console.print(
                    _display_text(
                        f"Invalid model id for {role}: {validation_error}",
                        "red",
                    )
                )
                return None
            selected[role] = model_id

        console.print(_display_text("Models set per role.", "green"))
        return selected

    # Unknown action (shouldn't happen with choose_option, but defensive)
    return None


def configure_manual_provider_models_interactively(
    ui: AgentUI,
    current_models: dict[str, str],
    provider: str,
) -> dict[str, str] | None:
    """Interactively configure models for a manual-tier provider (see
    ``MANUAL_OPENAI_PROVIDERS`` in llm_clients.py). Kvist ships no static
    model list for these vendors, but they are plain OpenAI-compatible
    endpoints, so ``_model_picker_options`` can usually populate a live
    ``/v1/models`` catalog once an API key is configured — offered as a
    picker the same way ``configure_openrouter_models_interactively`` does.
    Text entry (single id, or one per role) remains the fallback for a first
    run with no key yet, or when the endpoint has no ``/v1/models``."""
    provider_display = provider_label(provider)
    console.print()
    console.print(f"[bold cyan]{provider_display} Model Configuration[/bold cyan]")
    console.print(
        f"[dim]Enter the exact model id from {provider_display}'s documentation.[/dim]"
    )

    role_labels = {"fast": "Fast", "smart": "Smart"}
    console.print()
    console.print("[bold]Current models:[/bold]")
    for role in MODEL_ROLES:
        _print_model_row(role_labels.get(role, role), current_models.get(role, ""), provider)

    picker_options, picker_is_live = _model_picker_options(provider)

    console.print()
    menu_options = []
    if picker_is_live:
        menu_options.append({
            "value": "pick",
            "label": f"Choose from the live {provider_display} model catalog",
        })
    menu_options.append({"value": "one", "label": "Enter one model id for all roles"})
    menu_options.append({"value": "each", "label": "Enter a separate model id per role"})
    menu_options.append({"value": "keep", "label": "Keep current models (unchanged)"})

    action = ui.choose_option(
        title="Select action:",
        options=menu_options,
        current_value="",
        help_text="Enter — cancel and keep current models",
    )
    if action is None:
        return None
    if action == "keep":
        console.print("[green]Current models kept.[/green]")
        return dict(current_models)

    if action == "pick":
        selected = dict(current_models)
        for role in MODEL_ROLES:
            chosen = ui.choose_option(
                title=f"Select model for {role_labels[role]}",
                current_value=selected.get(role, picker_options[0]["value"]),
                options=picker_options,
                help_text="↑/↓ — select model, Enter — confirm, Esc — cancel all",
            )
            if chosen is None:
                return None
            selected[role] = chosen
        console.print(
            _display_text(f"Models selected from the {provider_display} catalog.", "green")
        )
        return selected

    if action == "one":
        model_id = ui.prompt_text(
            title=f"Enter {provider_display} model id for all roles:",
            current_value=current_models.get("fast", ""),
            help_text="The exact model id, e.g. as shown in the provider's docs.",
        )
        if model_id is None:
            return None
        model_id = model_id.strip()
        if not model_id:
            console.print("[yellow]Model id cannot be empty.[/yellow]")
            return None
        console.print(_display_text(f"Model set to {model_id} for all roles.", "green"))
        return {role: model_id for role in MODEL_ROLES}

    if action == "each":
        selected: dict[str, str] = {}
        for role in MODEL_ROLES:
            model_id = ui.prompt_text(
                title=f"Enter {provider_display} model id for {role_labels[role]} role:",
                current_value=current_models.get(role, ""),
                help_text=_ROLE_HINTS[role],
            )
            if model_id is None:
                return None
            model_id = model_id.strip()
            if not model_id:
                console.print(_display_text(f"Model id for {role} cannot be empty.", "yellow"))
                return None
            selected[role] = model_id
        console.print(_display_text("Models set per role.", "green"))
        return selected

    return None


# ── Event-frontend commands (--frontend stdio-multi) ═════════════════════════
# The same wizards as the classic REPL, run inside the stdio process with the
# EventStreamUI so every dialog becomes an input_request. A handler reports what
# changed through CommandResult.effects; it never prints to the frontend.

_ROLE_CHOICES: tuple[str, ...] = tuple(CATALOG["agent_roles"])


def _bi(en: str, ru: str) -> str:
    return f"{en} / {ru}"


def _command_cancelled() -> CommandResult:
    return CommandResult(True, "Cancelled.", {"cancelled": True})


def _save_failure_note(error: RuntimeError) -> str:
    detail = sanitize_display_text(str(error))
    return f" (not saved: {detail})"


def _stdio_role(ctx: CommandContext) -> CommandResult:
    if ctx.args:
        selected = ctx.args[0].casefold()
        if selected not in _ROLE_CHOICES:
            return CommandResult(
                False,
                "Role must be one of: " + ", ".join(_ROLE_CHOICES),
            )
    else:
        selected = choose_role(
            get_saved_role(), ctx.session.agent.config.verbose, ui=ctx.ui
        )
    if selected is None:
        return _command_cancelled()
    try:
        save_role_selection(selected)
    except RuntimeError as error:
        return CommandResult(
            False, "Role not saved" + _save_failure_note(error)
        )
    ctx.routed_role = None if selected == "auto" else selected
    return CommandResult(
        True,
        f"Role set to: {selected}",
        {"role": selected},
    )


def _remember_choice(agent, config: AgentConfig) -> str:
    """Keep the model and the effort with the session too; returns a note when that failed."""
    from kernel.session import model_choice
    from kernel.session.durable_json import JsonStorageError

    try:
        model_choice.remember(agent, config)
    except (JsonStorageError, OSError) as error:
        return "\n" + _bi("Not kept for this session", "Для этой сессии не сохранено") + f": {_failure_detail(error)}"
    return ""


def _stdio_effort(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    if ctx.args:
        selected = ctx.args[0].casefold()
        if selected not in EFFORT_LEVELS:
            return CommandResult(
                False,
                "Effort must be one of: " + ", ".join(EFFORT_LEVELS),
            )
    else:
        selected = choose_effort(
            agent.config.reasoning_effort, agent.config.verbose, ui=ctx.ui
        )
    if selected is None:
        return _command_cancelled()
    selected = normalize_effort(selected)
    if ctx.live:
        model_switch.change_effort(agent, selected)
    else:
        apply_reasoning_effort(agent, agent.config, selected)
    note = ""
    try:
        save_reasoning_effort(selected)
    except RuntimeError as error:
        note = _save_failure_note(error)
    note += _remember_choice(agent, agent.config)
    advisory = effort_advisories(
        agent.config.provider, selected, (agent.config.smart_model, agent.config.fast_model)
    )
    return CommandResult(
        True,
        f"Reasoning effort set to: {selected}"
        + note,
        {"effort": selected, "advisory": advisory or ""},
    )


def _stdio_web_search_provider(ctx: CommandContext) -> CommandResult:
    try:
        chosen = choose_web_search_provider(ctx.session.agent.config.verbose, ui=ctx.ui)
    except RuntimeError as error:
        return CommandResult(False, "Web search settings not saved" + _save_failure_note(error))
    if chosen is None:
        return _command_cancelled()
    saved, message = chosen
    return CommandResult(saved, message, {"web_search_provider": get_web_search_settings().provider})


def _stdio_verbose(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    enabled = parse_verbose_value("/verbose " + " ".join(ctx.args), agent.config.verbose)
    if enabled is None:
        return CommandResult(False, "Usage: verbose [true|false]")
    apply_verbose_mode(agent, enabled)
    return CommandResult(
        True,
        (
            "Verbose mode enabled."
            if enabled
            else "Verbose mode disabled."
        ),
        {"verbose": enabled},
    )


def _stdio_mode(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    modes = [value for value, _label, _description in _EDIT_MODE_OPTIONS]
    if len(ctx.args) == 1:
        selected = ctx.args[0].casefold().replace("-", "_")
        if selected not in modes:
            return CommandResult(False, "Mode must be one of: " + ", ".join(modes))
    elif ctx.args:
        return CommandResult(False, "Usage: mode [manual|accept_edits]")
    else:
        current = "manual" if agent.executor.write_approval_enabled else "accept_edits"
        selected = choose_edit_mode(current, agent.config.verbose, ui=ctx.ui)
    if selected is None:
        return _command_cancelled()
    apply_edit_mode(agent, selected)
    note = ""
    try:
        save_edit_mode(selected)
    except RuntimeError as error:
        note = _save_failure_note(error)
    return CommandResult(True, f"Edit approval mode set to: {selected}" + note, {"mode": selected})


def _stdio_style(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    if len(ctx.args) == 1:
        style_name = ctx.args[0]
    elif ctx.args:
        return CommandResult(False, "Usage: style [NAME]")
    else:
        style_name = choose_style(agent.config.verbose, ui=ctx.ui)
    if style_name is None:
        return _command_cancelled()
    if not save_style_configuration(style_name):
        return CommandResult(False, f"Unknown style: {style_name}")
    adopted = agent.adopt_session_style(style_name)
    message = f"Style set to: {style_name}"
    if not adopted:
        message += f". This session keeps {agent.session_style('agents')}; the new style starts with the next session."
    return CommandResult(
        True,
        message,
        {"style": {"name": style_name, "applied_to_session": adopted}},
    )


def _stdio_image_model(ctx: CommandContext) -> CommandResult:
    from kernel.agent import image_model_choice

    if ctx.args:
        return CommandResult(False, "Usage: image-model")
    ok, message = image_model_choice.run(ctx.session.agent, ctx.ui)
    return CommandResult(ok, message)


def _stdio_name(ctx: CommandContext) -> CommandResult:
    from kernel.agent import person_name

    ok, message = person_name.run(ctx.ui, " ".join(ctx.args))
    return CommandResult(ok, message, {"person": person_name.current()})


def _stdio_skills(ctx: CommandContext) -> CommandResult:
    from kernel.plugins import translated_dialog

    answer = translated_dialog.run(ctx.ui, ctx.args, _speaks_russian(ctx.session.agent))
    if answer is None:
        return _command_cancelled()
    ok, message = answer
    return CommandResult(ok, sanitize_display_text(message), {"commands_changed": True} if ok else {})


def _session_effects(agent) -> dict:
    return {
        "session": agent.current_session,
        "sessions": agent._list_sessions(),
        "has_checkpoint": agent._peek_checkpoint() is not None,
    }


def _stdio_session_op(agent, args: list[str]) -> str:
    """Apply ``switch|new|delete [NAME]`` and return the confirmation text."""
    op, name = args[0].casefold(), (args[1].strip().lower() if len(args) > 1 else None)
    if op == "new":
        created = agent.new_session(name)
        return f"Session {created} created."
    if name is None or op not in ("switch", "delete"):
        raise ValueError("Usage: session [switch|new|delete] [NAME]")
    if op == "switch":
        agent.switch_session(name)
        return f"Switched to session {name}."
    if not agent._delete_session(name):
        raise ValueError(f"Unknown session: {name!r}")
    return f"Session {name} deleted."


def _stdio_session(ctx: CommandContext) -> CommandResult:
    from kernel.session.durable_json import JsonStorageError

    agent = ctx.session.agent
    before = agent.current_session
    agent.follows_worktrees = True
    try:
        if ctx.args:
            message = _stdio_session_op(agent, ctx.args)
        elif choose_session(agent, agent.config.verbose, ui=ctx.ui) is None:
            return _command_cancelled()
        else:
            message = f"Active session: {agent.current_session}"
        worktree_command.follow(ctx)
    except (JsonStorageError, OSError, RuntimeError, ValueError) as error:
        return CommandResult(False, sanitize_display_text(str(error).strip() or type(error).__name__))
    finally:
        agent.follows_worktrees = False
    agent = ctx.session.agent
    effects = _session_effects(agent)
    effects["worktree"] = worktree_command.facts(agent)
    effects["changed"] = agent.current_session != before
    if effects["changed"]:
        ctx.session.emit(_session_event(agent))
    return CommandResult(True, message, effects)


def _session_event(agent):
    """The session a switch moved to, with the closed notice when end_session closed it."""
    from kernel.protocol.frontend_protocol import SessionEvent

    return SessionEvent(
        agent.current_session,
        agent._peek_checkpoint() is not None,
        _closed_notice(agent),
        session_display_title(agent._read_session_document(agent.current_session)),
    )


def _closed_notice(agent) -> str | None:
    """The core's notice for the input's place when end_session closed the active session."""
    from kernel.plan.end_session import closed_notice, closure_language

    return closed_notice(closure_language(agent)) if agent.is_session_closed() else None


def _stdio_machines(ctx: CommandContext) -> CommandResult:
    from kernel.ssh.commands import machines_command

    outcome = machines_command(ctx.ui, ctx.args)
    return _command_cancelled() if outcome is None else CommandResult(outcome.ok, outcome.message, outcome.effects)


def _stdio_remote(ctx: CommandContext) -> CommandResult:
    from kernel.ssh.commands import remote_command

    outcome = remote_command(ctx.ui, ctx.args)
    return CommandResult(outcome.ok, outcome.message, outcome.effects)


def _stdio_export(ctx: CommandContext) -> CommandResult:
    from kernel.session_import.wizard import run_export

    outcome = run_export(ctx.session.agent, ctx.ui, ctx.args)
    if outcome is None:
        return _command_cancelled()
    return CommandResult(outcome.ok, sanitize_display_text(outcome.message), outcome.effects)


def _stdio_new(ctx: CommandContext) -> CommandResult:
    ctx.args = ["new", *ctx.args[:1]]
    return _stdio_session(ctx)


def _stdio_rename(ctx: CommandContext) -> CommandResult:
    title = " ".join(ctx.args).strip()
    if not title:
        return CommandResult(False, "Usage: rename NAME")
    agent = ctx.session.agent
    agent.rename_session(title)
    return CommandResult(
        True,
        f"Session renamed to: {title}",
        {"session": agent.current_session, "title": title},
    )


def _provider_offers_model_list(provider: str) -> bool:
    return bool(
        provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
        or provider in MANUAL_OPENAI_PROVIDERS
        or is_custom_provider(provider)
        or get_model_options(provider)
    )


def _stdio_models(ctx: CommandContext) -> CommandResult:
    """``models``: the picker; ``models FAST SMART``; ``models PROVIDER FAST SMART``.

    The three-argument form switches provider and models in one rebuild, for a
    picker that lists every connected provider's models (``catalog``). During a
    turn the running agent goes over to them before its next request.
    """
    agent = ctx.session.agent
    config = agent.config
    provider = config.provider
    args = list(ctx.args)
    if len(args) == len(MODEL_ROLES) + 1:
        provider = _known_provider(args.pop(0))
        if provider is None:
            return CommandResult(False, f"Unknown provider: {ctx.args[0]}")
    if not _provider_offers_model_list(provider):
        return CommandResult(
            False,
            f"No models available for {provider_label(provider)}.",
        )
    if len(args) == len(MODEL_ROLES):
        selected = dict(zip(MODEL_ROLES, args))
    elif args:
        return CommandResult(False, "Usage: models [[PROVIDER] FAST SMART]")
    else:
        selected = select_models_interactively(config, config.verbose, ui=ctx.ui)
    if selected is None:
        return _command_cancelled()

    credentials = load_available_credentials(
        (OPENAI_API_KEY_KEY, "gemini_api_key", "groq_api_key", "omniroute_api_key", "openrouter_api_key")
    )
    issues = validate_model_selection(provider, selected, credentials)
    if issues:
        return CommandResult(False, "\n".join(sanitize_display_text(issue) for issue in issues))
    try:
        if ctx.live:
            new_config, warnings = _switch_running_model(ctx, provider, selected), []
        else:
            new_agent, new_config, warnings = ctx.rebuild(
                provider_override=provider, models_override=selected
            )
            ctx.session.replace_agent(new_agent)
    except RuntimeError as error:
        return CommandResult(False, sanitize_display_text(str(error)))

    note = ""
    try:
        if is_custom_provider(new_config.provider):
            name = extract_custom_provider_name(new_config.provider)
            info = get_custom_provider_by_name(name) or {}
            info["models"] = selected
            save_custom_provider(name, info)
        else:
            save_models_for_provider(new_config.provider, selected)
    except RuntimeError as error:
        note = _save_failure_note(error)
    note += _remember_choice(ctx.session.agent, new_config)
    return CommandResult(
        True,
        ("The next model request goes to the new model." if ctx.live else "Models updated.") + note,
        _provider_effects(new_config, warnings),
    )


def _switch_running_model(ctx: CommandContext, provider: str, models: dict[str, str]) -> AgentConfig:
    """Hand the running agent its next models; returns the config as it will be then.

    Everything that can fail or ask (a missing key, a sign-in) happens here, while the turn goes on.
    """
    agent = ctx.session.agent
    config = agent.config
    waiting = agent.pending_model_switch
    if waiting is not None and waiting.provider == provider:
        client = waiting.client
    elif waiting is None and config.provider == provider:
        client = agent.client
    else:
        client = _client_for(ctx, provider, models)
    stream = provider_supports_streaming(provider)
    model_switch.request(agent, model_switch.ModelSwitch(provider, models["fast"], models["smart"], client, stream))
    return dataclasses.replace(
        config, provider=provider, fast_model=models["fast"], smart_model=models["smart"], stream=stream
    )


def _client_for(ctx: CommandContext, provider: str, models: dict[str, str]):
    """A client for another provider, its missing key asked for in a dialog."""

    def ask(label: str) -> str:
        return ctx.ui.prompt_secret(title=label, help_text="Paste or type the value, then press Enter.") or ""

    credentials = ensure_provider_credentials(
        provider=provider,
        validation_model=models["fast"],
        required_keys=required_secret_keys_for_provider(provider, [models["fast"], models["smart"]]),
        skip_validation=True,
        prompt_secret_fn=ask,
    )
    if provider == FREEFLOW_PROVIDER:
        credentials.update(load_available_credentials(("gemini_api_key", "groq_api_key")))
    return create_llm_client(provider=provider, credentials=credentials, verbose=ctx.session.agent.config.verbose, defer_sdk=True)


def _stdio_catalog(ctx: CommandContext) -> CommandResult:
    """Every connected provider with its models, for a picker across providers.

    A provider is connected when its key or sign-in is saved (``build_config_info``).
    Each list is the provider's live catalog when it answers, else the curated
    one, plus the models chosen for it; the lists are fetched in parallel, as
    each is one ``/v1/models`` request. Nothing is changed; ``models PROVIDER
    FAST SMART`` applies a choice.
    """
    from concurrent.futures import ThreadPoolExecutor

    from kernel.config.config_info import build_config_info

    config = ctx.session.agent.config
    info = build_config_info()
    connected = [entry for entry in info["providers"] + info["custom_providers"] if entry["has_credentials"]]
    connected.sort(key=lambda entry: entry["id"] != config.provider)
    with ThreadPoolExecutor(max_workers=8) as pool:
        catalogs = list(pool.map(_catalog_options, connected))
    providers = []
    for entry, options in zip(connected, catalogs):
        current = entry["id"] == config.provider
        if current:
            chosen = {"fast": config.fast_model, "smart": config.smart_model}
        else:
            chosen = {role: entry["saved_models"][role] or entry["defaults"][role] for role in MODEL_ROLES}
        models = sorted(set(options) | {model for model in chosen.values() if model})
        providers.append({"provider": entry["id"], "label": entry["label"], "current": current,
                          "chosen": chosen, "models": models, "model_names": model_names(models, entry["id"])})
    return CommandResult(True, "", {"providers": providers})


def _catalog_options(entry: dict) -> list[str]:
    if entry["custom"]:
        return []
    options, _live = _model_picker_options(entry["id"])
    return [option["value"] for option in options]


def _stdio_changes(ctx: CommandContext) -> CommandResult:
    from kernel.session.change_journal import JournalUnavailableError, build_diff_report

    if ctx.args == ["ownership"]:
        from kernel.session.change_ownership import describe

        agent = ctx.session.agent
        return CommandResult(True, describe(agent.executor.change_ownership(), _speaks_russian(agent)))

    try:
        report = build_diff_report(ctx.session.agent.executor.workspace)
    except JournalUnavailableError as error:
        return CommandResult(False, sanitize_display_text(str(error)))
    return CommandResult(True, report)


def _stdio_memory(ctx: CommandContext) -> CommandResult:
    from kernel.agent.agent_tools import memory_model
    from kernel.memory import MemoryStoreError
    from kernel.memory.commands import nothing_to_undo_text, run_slash

    agent = ctx.session.agent
    confirm = lambda title, details: bool(ctx.ui.confirm(title, details))  # noqa: E731
    try:
        if not ctx.args:
            from kernel.memory.dialog import run_dialog

            text = run_dialog(agent.executor.workspace, ctx.ui, confirm, _speaks_russian(agent),
                              model=memory_model(agent), session=agent.current_session, stoppable=agent.stoppable)
            return CommandResult(True, sanitize_display_text(text)) if text else _command_cancelled()
        if ctx.args[0].lower() == "meet":
            from kernel.memory.meet import run_dialog as get_acquainted

            text = get_acquainted(agent.executor.workspace, ctx.ui, confirm, _speaks_russian(agent),
                                  model=memory_model(agent), stoppable=agent.stoppable)
            return CommandResult(True, sanitize_display_text(text)) if text else _command_cancelled()
        if ctx.args[0].lower() == "undo":
            # Through the agent: its `remembered` event rewrites the line that told of the change, and is the answer.
            undone = agent.undo_remembered(ctx.args[1] if len(ctx.args) > 1 else "")
            return CommandResult(True, "" if undone else nothing_to_undo_text(_speaks_russian(agent)))
        ok, text = run_slash(agent.executor.workspace, ctx.args, confirm, _speaks_russian(agent),
                             model=memory_model(agent), session=agent.current_session)
    except MemoryStoreError as error:
        return CommandResult(False, sanitize_display_text(str(error)), {"code": error.code})
    return CommandResult(ok, sanitize_display_text(text))


def _stdio_feedback(ctx: CommandContext) -> CommandResult:
    from kernel.agent.feedback import run_dialog

    agent = ctx.session.agent
    ok, text = run_dialog(agent.executor.workspace, ctx.ui, _speaks_russian(agent))
    return CommandResult(ok, sanitize_display_text(text))


def _stdio_rate(ctx: CommandContext) -> CommandResult:
    from kernel.agent.trajectory import rate_dialog

    agent = ctx.session.agent
    ok, text = rate_dialog(agent, ctx.ui, _speaks_russian(agent))
    return CommandResult(ok, sanitize_display_text(text)) if text else _command_cancelled()


def _speaks_russian(agent) -> bool:
    """The language of the person's last request, else the system locale."""
    language = getattr(agent._state, "response_language", "") or ""
    if language:
        return language == "ru"
    return os.environ.get("LANG", "").lower().startswith("ru")


def _stdio_neighbors(ctx: CommandContext) -> CommandResult:
    from kernel.agent.neighbors import describe

    agent = ctx.session.agent
    return CommandResult(*describe(agent, _speaks_russian(agent)))


def _stdio_context(ctx: CommandContext) -> CommandResult:
    from kernel.context.context_meter import context_usage, describe

    usage = context_usage(ctx.session.agent)
    return CommandResult(
        True,
        describe(usage),
        {"context": {"used": usage.used, "limit": usage.limit, "free": usage.free}},
    )


def _ask_on_the_side(agent: LocalAgent, question: str) -> dict:
    """One /btw for a caller that waits for it; the ``command_result`` it ended in."""
    from kernel.protocol.side_question import SideQuestions

    answered: list[dict] = []
    side = SideQuestions(lambda: agent, lambda event: answered.append(event.to_dict()))
    try:
        side.ask(question).join()
    finally:
        side.close()
    return answered[-1]


def _stdio_btw(ctx: CommandContext) -> CommandResult:
    """For a transport that waits for a command (ACP); ``stdio-multi`` answers beside whatever runs."""
    result = _ask_on_the_side(ctx.session.agent, " ".join(ctx.args))
    return CommandResult(result["ok"], result["message"], result["effects"])


def _stdio_compact(ctx: CommandContext) -> CommandResult:
    """Between turns, at once; during a turn the transport queues it (``request_compaction``) and never gets here."""
    from kernel.agent.compaction_command import compact_between_turns

    return CommandResult(True, compact_between_turns(ctx.session.agent))


def _stdio_doctor(ctx: CommandContext) -> CommandResult:
    from kernel.config import doctor

    agent = ctx.session.agent
    ru = _speaks_russian(agent)
    checks = doctor.diagnose(agent.executor.workspace, ru, agent.config.provider)
    if doctor.provider_ready(checks, ru):
        checks.append(doctor.probe_model(
            lambda: doctor.caller_for_agent(agent),
            lambda title, body: bool(ctx.ui.confirm(title, body)),
            ru,
        ))
    return CommandResult(not doctor.has_failures(checks), doctor.render(checks, ru))


def _stdio_update(ctx: CommandContext) -> CommandResult:
    from kernel.config import self_update

    ok, text = self_update.run_update(_speaks_russian(ctx.session.agent))
    return CommandResult(ok, sanitize_display_text(text))


def _stdio_restart(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    ok, text, effects = restart.restart_outcome(str(getattr(agent, "current_session", "") or ""), _speaks_russian(agent))
    return CommandResult(ok, text, effects)


def _stdio_permissions(ctx: CommandContext) -> CommandResult:
    from kernel.sandbox import permission_command

    agent = ctx.session.agent
    ok, text = permission_command.run(
        agent, ctx.args, lambda title, body: bool(ctx.ui.confirm(title, body)), _speaks_russian(agent),
        ui=ctx.ui,
    )
    if not text:
        return _command_cancelled()
    # Auto mode may have been switched (or refused) by this line or by the menu: say where it stands.
    return CommandResult(ok, sanitize_display_text(text), {"auto_approval": bool(agent.auto_approval)})


def _stdio_bug(ctx: CommandContext) -> CommandResult:
    from kernel.config.bug_report import save_bug_report
    from kernel.session.durable_json import JsonStorageError

    user_text = " ".join(ctx.args)
    try:
        path = save_bug_report(
            ctx.session.agent,
            frontend="stdio",
            routed_role=ctx.routed_role,
            user_text=user_text,
        )
    except (JsonStorageError, OSError, ValueError) as error:
        return CommandResult(False, _failure_detail(error))
    return CommandResult(
        True,
        _bi(f"Bug report saved to {path}", f"Отчёт об ошибке сохранён: {path}"),
        {"path": str(path)},
    )


def _adopt_rebuilt_agent(ctx: CommandContext, **rebuild_kwargs) -> tuple[AgentConfig, list[str]]:
    """Rebuild through the event stream, so a missing secret becomes a dialog."""
    new_agent, new_config, warnings = ctx.rebuild(interactive=True, **rebuild_kwargs)
    ctx.session.replace_agent(new_agent)
    sync_strime_suggestion(new_config.provider, new_config.stream)
    return new_config, warnings


def _provider_effects(config: AgentConfig, warnings: list[str]) -> dict:
    return {
        "provider": config.provider,
        "models": {
            "fast": config.fast_model,
            "smart": config.smart_model,
        },
        "model_names": model_names((config.fast_model, config.smart_model), config.provider),
        "warnings": warnings,
    }


def _failure_detail(error: Exception) -> str:
    return sanitize_display_text(str(error).strip() or type(error).__name__)


def _known_provider(raw: str) -> str | None:
    candidate = raw.strip().lower()
    # An alias is a name the person may still type or a saved config may carry
    # (the old id of Codex Relay, "ds", "claude"): it resolves like the real id.
    candidate = CATALOG["provider_aliases"].get(candidate, candidate)
    if candidate in SUPPORTED_LLM_PROVIDERS:
        return candidate
    if is_custom_provider(candidate) and get_custom_provider_by_name(
        extract_custom_provider_name(candidate)
    ):
        return candidate
    return None


def _stdio_provider(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    previous = agent.config.provider
    if ctx.args:
        selected = _known_provider(ctx.args[0])
        if selected is None:
            return CommandResult(
                False,
                f"Unknown provider: {ctx.args[0]}",
            )
    else:
        selected = choose_provider(previous, agent.config.verbose, ui=ctx.ui)
    if selected is None:
        return _command_cancelled()
    if selected == previous:
        return CommandResult(
            True,
            "Provider unchanged.",
            {"provider": previous, "changed": False},
        )
    try:
        config, warnings = _adopt_rebuilt_agent(ctx, provider_override=selected, persist_selection=True)
    except (RuntimeError, ValueError, OSError) as error:
        return CommandResult(False, _failure_detail(error))
    return CommandResult(
        True,
        f"Provider changed to {provider_label(config.provider)}." + _remember_choice(ctx.session.agent, config),
        {**_provider_effects(config, warnings), "changed": True},
    )


def _stdio_change_api(ctx: CommandContext) -> CommandResult:
    config = ctx.session.agent.config
    try:
        changed = change_provider_api_key(config, config.verbose, ui=ctx.ui)
    except RuntimeError as error:
        return CommandResult(
            False, "API key not saved" + _save_failure_note(error)
        )
    if not changed:
        return _command_cancelled()
    try:
        new_config, warnings = _adopt_rebuilt_agent(ctx, provider_override=config.provider)
    except (RuntimeError, ValueError, OSError) as error:
        detail = _failure_detail(error)
        return CommandResult(
            False,
            f"The key was saved, but applying it failed: {detail}",
            {"key_saved": True, "restart_required": True},
        )
    label = provider_label(new_config.provider)
    return CommandResult(
        True,
        f"API key updated for {label}.",
        {**_provider_effects(new_config, warnings), "key_saved": True},
    )


def _stdio_del_provider(ctx: CommandContext) -> CommandResult:
    config = ctx.session.agent.config
    if not is_custom_provider(config.provider):
        return CommandResult(
            False,
            _bi(
                "del-provider works only for a custom provider.",
                "del-provider работает только для кастомного провайдера.",
            ),
        )
    name = extract_custom_provider_name(config.provider)
    label = provider_label(config.provider)
    confirmed = ctx.ui.confirm(
        f"Delete custom provider '{label}'? / Удалить кастомный провайдер '{label}'?",
        _bi("This cannot be undone.", "Отменить нельзя."),
    )
    if not confirmed:
        return _command_cancelled()
    if not delete_custom_provider(name):
        return CommandResult(
            False,
            _bi(f"Custom provider '{name}' was already gone.", f"Кастомный провайдер '{name}' уже удалён."),
        )
    clear_saved_provider()
    try:
        new_config, warnings = _adopt_rebuilt_agent(ctx, persist_selection=True)
    except (RuntimeError, ValueError, OSError) as error:
        detail = _failure_detail(error)
        return CommandResult(
            False,
            _bi(
                f"Provider deleted, but selecting a replacement failed: {detail}. "
                "Restart Kvist or run provider.",
                f"Провайдер удалён, но выбрать замену не удалось: {detail}. "
                "Перезапустите Kvist или выполните provider.",
            ),
            {"deleted": name, "restart_required": True},
        )
    new_label = provider_label(new_config.provider)
    return CommandResult(
        True,
        _bi(
            f"Custom provider '{name}' deleted. Now using {new_label}.",
            f"Кастомный провайдер '{name}' удалён. Сейчас: {new_label}.",
        ),
        {**_provider_effects(new_config, warnings), "deleted": name},
    )


def _stdio_full_reset(ctx: CommandContext) -> CommandResult:
    # Two explicit yeses instead of the classic mouse checkbox, which needs a
    # fullscreen terminal. Any other answer, including EOF, leaves the config alone.
    warning = _bi(
        "This wipes ~/.kvist/config.json entirely: every saved API key, custom "
        "provider, model selection and preference. It cannot be undone.",
        "Это полностью очистит ~/.kvist/config.json: все сохранённые API-ключи, "
        "кастомные провайдеры, выбор моделей и настройки. Отменить нельзя.",
    )
    if not ctx.ui.confirm(
        "Continue toward a full provider/config reset? / Продолжить полный сброс?",
        warning,
    ):
        return _command_cancelled()
    if not ctx.ui.confirm(
        "Final confirmation: wipe all provider settings now? / "
        "Последнее подтверждение: стереть все настройки провайдеров сейчас?",
        warning,
    ):
        return _command_cancelled()
    try:
        reset_user_config()
    except RuntimeError as error:
        return CommandResult(
            False, _bi("Config was not wiped", "Конфиг не очищен") + _save_failure_note(error)
        )
    ctx.routed_role = None
    try:
        config, warnings = _adopt_rebuilt_agent(ctx, persist_selection=True)
    except (RuntimeError, ValueError, OSError) as error:
        detail = _failure_detail(error)
        return CommandResult(
            False,
            _bi(
                f"Config wiped, but no provider was configured: {detail}. "
                "Restart Kvist or run provider.",
                f"Конфиг очищен, но провайдер не настроен: {detail}. "
                "Перезапустите Kvist или выполните provider.",
            ),
            {"reset": True, "restart_required": True},
        )
    label = provider_label(config.provider)
    return CommandResult(
        True,
        _bi(
            f"Full reset complete. Now using {label}.",
            f"Полный сброс выполнен. Сейчас: {label}.",
        ),
        {**_provider_effects(config, warnings), "reset": True},
    )


def _stdio_settings_api(ctx: CommandContext) -> CommandResult:
    config = ctx.session.agent.config
    try:
        changed = configure_api_settings(config, config.verbose, ui=ctx.ui)
    except RuntimeError as error:
        return CommandResult(
            False,
            "API settings not saved" + _save_failure_note(error),
        )
    if not changed:
        return CommandResult(
            True,
            "API settings unchanged.",
            {"changed_keys": []},
        )
    saved = load_api_settings()
    lines = [
        f"{setting.label}: {format_value(setting, saved[setting.key])}"
        for setting in API_SETTINGS
        if setting.key in changed
    ]
    restart_required = not changed <= _LIVE_API_SETTING_KEYS
    if restart_required:
        lines.append("Dynamic model loading applies at the next launch.")
    return CommandResult(
        True,
        "\n".join(lines),
        {
            "changed_keys": sorted(changed),
            "values": {key: saved[key] for key in sorted(changed)},
            "restart_required": restart_required,
        },
    )


def _stdio_headers(ctx: CommandContext) -> CommandResult:
    ok, message = headers_command(ctx.session.agent.config.provider, ctx.args)
    return CommandResult(ok, message)


def _stdio_strime(ctx: CommandContext) -> CommandResult:
    agent = ctx.session.agent
    if not is_custom_provider(agent.config.provider):
        return CommandResult(
            False,
            "strime is available only for custom providers.",
        )
    enabled = parse_strime_value("/strime " + " ".join(ctx.args), agent.config.stream)
    if enabled is None:
        return CommandResult(False, "Usage: strime [true|false]")
    try:
        applied = apply_strime_mode(agent, enabled)
    except RuntimeError as error:
        return CommandResult(
            False, "Streaming mode not saved" + _save_failure_note(error)
        )
    if not applied:
        return CommandResult(
            False,
            "The active custom provider could not be updated.",
        )
    return CommandResult(
        True,
        (
            "Streaming mode enabled."
            if enabled
            else "Streaming mode disabled."
        ),
        {"stream": enabled},
    )


_REVERT_LISTED_FILES = 50


def _revert_file_list(paths: list[str]) -> str:
    lines = [sanitize_display_text(path) for path in paths[:_REVERT_LISTED_FILES]]
    if len(paths) > _REVERT_LISTED_FILES:
        lines.append(f"... +{len(paths) - _REVERT_LISTED_FILES}")
    return "\n".join(lines)


def _revert_confirmation_body(paths: list[str], scope: str) -> str:
    if scope == "last":
        summary = _bi(
            f"This puts {len(paths)} file(s) back as they were before the last request that changed files; "
            "earlier changes stay. Files changed outside the agent's writes are kept.",
            f"Будет восстановлено файлов: {len(paths)} — как они были до последнего запроса, менявшего файлы; "
            "более ранние изменения останутся. Файлы, изменённые вне записей Kvist, сохраняются.",
        )
    else:
        summary = _bi(
            f"This restores {len(paths)} file(s) tracked by the workspace change journal "
            "(all sessions) to their state before the agent's first change and cannot be "
            "undone. Files changed outside the agent's writes are kept.",
            f"Будет восстановлено файлов: {len(paths)} (журнал изменений рабочей папки, все "
            "сессии) — до первого изменения Kvist; отменить нельзя. Файлы, изменённые "
            "вне записей Kvist, сохраняются.",
        )
    return summary + "\n\n" + _revert_file_list(paths)


def _revert_scope(ui, baseline: dict, russian: bool) -> str | None:
    """"last" or "all"; None when the person backs out. Asked only when the two would differ."""
    from kernel.session.change_journal import last_request_differs, last_request_paths

    if not last_request_differs(baseline):
        return "all"
    last = last_request_paths(baseline)
    return ui.choose_option(
        title="Что откатить?" if russian else "Revert what?",
        options=[
            {"value": "last", "label": f"Только последний запрос (файлов: {len(last)})" if russian
             else f"The last request only ({len(last)} file(s))"},
            {"value": "all", "label": f"Всё с первого изменения Kvist (файлов: {len(baseline)})" if russian
             else f"Everything since Kvist's first change ({len(baseline)} file(s))"},
        ],
        current_value="last",
        help_text=_revert_file_list(last),
    )


def _stdio_revert(ctx: CommandContext) -> CommandResult:
    from kernel.session.change_journal import (
        JournalUnavailableError,
        last_request_paths,
        load_baseline,
        revert_last_request,
        revert_workspace,
    )

    workspace = ctx.session.agent.executor.workspace
    try:
        baseline = load_baseline(workspace)
    except JournalUnavailableError:
        return CommandResult(
            False,
            _bi(
                "The change journal is corrupt; revert is unavailable until it is reset "
                "(remove .kvist/change_journal.json). No files were touched.",
                "Журнал изменений повреждён; revert недоступен, пока его не сбросить "
                "(удалите .kvist/change_journal.json). Файлы не тронуты.",
            ),
        )
    if not baseline:
        return CommandResult(
            True,
            _bi("Nothing to revert: no tracked changes.", "Откатывать нечего: нет отслеживаемых изменений."),
            {"reverted": []},
        )
    scope = _revert_scope(ctx.ui, baseline, _speaks_russian(ctx.session.agent))
    if scope is None:
        return _command_cancelled()
    paths = last_request_paths(baseline) if scope == "last" else sorted(baseline)
    confirmed = ctx.ui.confirm(
        f"Revert {len(paths)} agent-changed file(s)? / Откатить файлов, изменённых Kvist: {len(paths)}?",
        _revert_confirmation_body(paths, scope),
    )
    if not confirmed:
        return _command_cancelled()
    try:
        reverted = revert_last_request(workspace) if scope == "last" else revert_workspace(workspace)
    except (JournalUnavailableError, OSError) as error:
        return CommandResult(False, _failure_detail(error))
    applied = [item for item in reverted if item.action != "skipped"]
    skipped = [item for item in reverted if item.action == "skipped"]
    message = _bi(f"Reverted {len(applied)} file(s).", f"Откачено файлов: {len(applied)}.")
    if skipped:
        message += "\n" + _bi(
            f"Kept {len(skipped)} file(s) that changed outside the agent's tracked writes.",
            f"Оставлено файлов, изменённых вне записей Kvist: {len(skipped)}.",
        )
    return CommandResult(
        True,
        message,
        {
            "reverted": [
                {"path": item.path, "action": item.action, "reason": item.reason}
                for item in reverted
            ]
        },
    )


def _stdio_commit_message(ctx: CommandContext) -> CommandResult:
    """Draft a commit message from the workspace's tracked changes.

    Describes what would be committed; it never stages, commits, or pushes.
    Untracked files are outside a ``git diff`` and are not described.
    """
    import json as _json

    from kernel.ide.commit_message import (
        CommitMessageError,
        drop_protected_files,
        generate_commit_message,
        split_unified_diff,
    )
    from kernel.protocol.protocol import Action, AgentCommand

    executor = ctx.session.agent.executor
    result = executor.execute(
        AgentCommand(
            plan_step="inspect",
            action=Action(type="git_diff", args={"ref": "HEAD"}),
        )
    )
    data = result.data or {}
    if not result.ok or not data.get("git_available", False):
        detail = str(data.get("stderr") or "").strip()
        return CommandResult(
            False,
            _bi(
                "Cannot read the workspace diff" + (f": {detail}" if detail else "."),
                "Не удалось получить diff рабочей области"
                + (f": {detail}" if detail else "."),
            ),
        )

    try:
        files = drop_protected_files(split_unified_diff(str(data.get("stdout") or "")), executor.workspace)
    except CommitMessageError as error:
        return CommandResult(False, sanitize_display_text(str(error)))
    if not files:
        return CommandResult(
            False,
            _bi(
                "Nothing to describe: no changed tracked files.",
                "Описывать нечего: нет изменённых отслеживаемых файлов.",
            ),
        )
    try:
        message = generate_commit_message(
            _json.dumps(
                {"files": [{"path": f.path, "patch": f.patch} for f in files]},
                ensure_ascii=False,
            )
        )
    except CommitMessageError as error:
        return CommandResult(False, sanitize_display_text(str(error)))
    return CommandResult(True, message, {"files": [f.path for f in files]})


def _stdio_service_login(ctx: CommandContext, name: str) -> CommandResult:
    from kernel.plugins.service_connect import connect_service, connected_services

    if ctx.args:
        return CommandResult(False, f"/{name} is only for account login. Describe tasks in ordinary language.")
    try:
        result = connect_service(name, ui=ctx.ui)
    except (ValueError, OSError, RuntimeError, EOFError) as error:
        return CommandResult(False, sanitize_display_text(str(error)))
    return CommandResult(True, result["note"], {"connected_services": sorted(connected_services())})


def _stdio_food(ctx: CommandContext) -> CommandResult:
    """The sign-in for food orders. The order itself is an ordinary request: "order me a cola"."""
    return CommandResult(True, ctx.session.agent.skills.sign_in_for_food(" ".join(ctx.args)))


def _stdio_wildberries(ctx: CommandContext) -> CommandResult:
    """The sign-in to the shop from the settings page of Kvist Cloud, which names the language."""
    return CommandResult(True, ctx.session.agent.skills.sign_in_to_shop("wb", ctx.args[0] if ctx.args else ""))


STDIO_COMMANDS: dict[str, CommandHandler] = {
    "food": _stdio_food,
    "wildberries": _stdio_wildberries,
    "gmail": lambda ctx: _stdio_service_login(ctx, "gmail"),
    "telegram": lambda ctx: _stdio_service_login(ctx, "telegram"),
    "commit-message": _stdio_commit_message,
    "btw": _stdio_btw,
    "role": _stdio_role,
    "effort": _stdio_effort,
    "mode": _stdio_mode,
    "web-search-provider": _stdio_web_search_provider,
    "verbose": _stdio_verbose,
    "style": _stdio_style,
    "image-model": _stdio_image_model,
    "name": _stdio_name,
    "skills": _stdio_skills,
    "session": _stdio_session,
    "machines": _stdio_machines,
    "remote": _stdio_remote,
    "export": _stdio_export,
    "new": _stdio_new,
    "rename": _stdio_rename,
    "models": _stdio_models,
    "catalog": _stdio_catalog,
    "changes": _stdio_changes,
    "neighbors": _stdio_neighbors,
    "context": _stdio_context,
    "compact": _stdio_compact,
    "memory": _stdio_memory,
    "provider": _stdio_provider,
    "change-api": _stdio_change_api,
    "del-provider": _stdio_del_provider,
    "full-reset": _stdio_full_reset,
    "settings-api": _stdio_settings_api,
    "strime": _stdio_strime,
    "headers": _stdio_headers,
    "revert": _stdio_revert,
    "bug": _stdio_bug,
    "feedback": _stdio_feedback,
    "rate": _stdio_rate,
    "doctor": _stdio_doctor,
    "update": _stdio_update,
    "restart": _stdio_restart,
    "worktree": worktree_command.run,
    "permissions": _stdio_permissions,
}


def served_commands(off: str) -> dict[str, CommandHandler]:
    """The command table without the names in ``--commands-off`` (comma-separated)."""
    names = {name.strip().lstrip("/") for name in off.split(",") if name.strip()}
    return {name: handler for name, handler in STDIO_COMMANDS.items() if name not in names}


NO_TERMINAL_MESSAGE = (
    "Kvist needs a terminal (a PTY): stdin or stdout here is not one, so there is nothing to draw on or type into. "
    "Run it in a terminal; for a program, use --frontend stdio or stdio-multi. / "
    "Kvist нужен терминал (PTY): stdin или stdout здесь не терминал, рисовать и вводить некуда. "
    "Запусти его в терминале; для программы есть --frontend stdio или stdio-multi."
)


def _require_terminal() -> None:
    """Stop at once with the reason when an interactive interface has no terminal to run in.

    Every interface past this point reads keys from a terminal and draws on one. Started with
    stdin or stdout piped (from a script, or as a "!" command inside Kvist itself), the
    classic loop used to print its banner and die in prompt_toolkit with a traceback.
    """
    if sys.stdin.isatty() and sys.stdout.isatty():
        return
    print(NO_TERMINAL_MESSAGE, file=sys.stderr)
    raise SystemExit(2)


def _choose_machine(args: argparse.Namespace) -> None:
    """``--machines`` opens the dialog; then ``--machine``, ``--local`` and the main machine decide where this launch works."""
    from kernel.ssh.entry import apply_choice, resolve_machine
    from kernel.ssh.paths import RemoteError

    try:
        if args.machines:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                raise RemoteError("--machines needs a terminal.")
            from kernel.ssh.machines_wizard import run_menu

            choice = run_menu(TerminalBannerUI(console=console, verbose=False))
            if choice is None:
                raise SystemExit(0)
            apply_choice(args, choice.machine, choice.folder, choice.session)
        resolve_machine(args)
    except RemoteError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error


def main() -> None:
    args = (
        _DIRECT_CLI_ARGS
        if _DIRECT_CLI_ARGS is not None
        else _build_cli_parser().parse_args()
    )
    if args.force_glass:
        args.frontend = "glass"
        args.no_banner = False
    args.role = resolve_startup_role(args.role)

    _choose_machine(args)
    if args.remote or args.remote_op or args.remote_attach or args.remote_serve:
        from kernel.ssh.entry import dispatch, refuse_unsupported_frontend
        from kernel.ssh.paths import RemoteError

        remote_exit = dispatch(args, sys.argv[1:])
        if remote_exit is not None:
            raise SystemExit(remote_exit)
        try:
            refuse_unsupported_frontend(args.frontend or get_saved_frontend())
        except RemoteError as error:
            print(str(error), file=sys.stderr)
            raise SystemExit(2) from error

    if args.login and not args.acp:
        print("--login only makes sense with --acp.", file=sys.stderr)
        raise SystemExit(2)

    if args.acp:
        # ACP owns the working directory (it arrives with session/new), so this
        # path must not resolve or create a default workspace. stdout from here
        # on is the JSON-RPC stream; nothing may print to it.
        from acp_frontend import run_acp

        if args.login:
            raise SystemExit(_acp_login(args))
        raise SystemExit(run_acp())

    if args.config_info:
        import json as _json

        from kernel.config.config_info import build_config_info

        try:
            payload = build_config_info()
        except (OSError, ValueError) as error:
            failure = {
                "ok": False,
                "error": sanitize_display_text(str(error).strip() or type(error).__name__),
            }
            print(_json.dumps(failure, ensure_ascii=False))
            raise SystemExit(1) from error
        print(_json.dumps(payload, ensure_ascii=False))
        return

    if args.doctor:
        raise SystemExit(_run_doctor(args))

    if args.commit_message:
        _run_commit_message_op()
        return

    if args.complete:
        _run_complete_op(args)
        return

    if args.complete_server:
        _run_complete_server_op(args)
        return

    if args.selection_task:
        _run_selection_task_op()
        return

    if args.config_op:
        import json as _json

        from kernel.config.config_info import build_config_info

        try:
            # The payload can carry an API key, so the frontend pipes it on
            # stdin rather than argv (argv is visible in `ps` / `/proc`).
            payload_text = args.config_payload
            if payload_text is None:
                payload_text = sys.stdin.read()
            raw = _json.loads(payload_text or "null")
            if args.config_op == "get-config":
                payload = build_config_info()
            elif args.config_op == "set-provider":
                payload = _run_set_provider_op(raw)
            elif args.config_op == "list-models":
                payload = _run_list_models_op(raw)
            elif args.config_op in ("set-effort", "set-role", "set-models"):
                from kernel.config import config_ops

                handler = {
                    "set-effort": config_ops.set_effort,
                    "set-role": config_ops.set_role,
                    "set-models": config_ops.set_models,
                }[args.config_op]
                payload = handler(raw)
            elif args.config_op in ("claude-agent-login", "claude-agent-logout"):
                from kernel.providers.claude_agent import login, disconnect
                if args.config_op == "claude-agent-login":
                    login()
                else:
                    disconnect()
                payload = {"ok": True}
            elif args.config_op == "chatgpt-login":
                from kernel.providers.chatgpt_auth import login, account_status
                request = raw if isinstance(raw, dict) else {}
                account = request.get("account") or (None if request.get("new") else account_status()["active"])
                login(account_id=account or None)
                payload = {"ok": True, **account_status()}
            elif args.config_op == "chatgpt-logout":
                from kernel.providers.chatgpt_auth import sign_out
                payload = sign_out()
            elif args.config_op == "chatgpt-accounts":
                from kernel.providers.chatgpt_auth import account_status, select_account
                if (raw or {}).get("account"):
                    select_account(raw["account"])
                payload = {"ok": True, **account_status()}
            elif args.config_op == "list-imports":
                payload = _run_list_imports_op(raw)
            elif args.config_op == "import-sessions":
                payload = _run_import_sessions_op(raw)
            elif args.config_op == "get-api-settings":
                values = load_api_settings()
                settings_list = []
                for setting in API_SETTINGS:
                    entry = {
                        "key": setting.key,
                        "label": setting.label,
                        "description": setting.description,
                        "kind": setting.kind,
                        "default": setting.default,
                        "value": values[setting.key],
                        "unit": setting.unit,
                    }
                    if setting.minimum:
                        entry["minimum"] = setting.minimum
                    if setting.maximum:
                        entry["maximum"] = setting.maximum
                    if setting.zero_label:
                        entry["zero_label"] = setting.zero_label
                    if setting.env_var:
                        entry["env_var"] = setting.env_var
                        env_val = os.environ.get(setting.env_var)
                        if env_val is not None:
                            entry["env_override"] = env_val
                    settings_list.append(entry)
                payload = {"ok": True, "settings": settings_list}
            elif args.config_op == "update-api-settings":
                if not isinstance(raw, dict):
                    raise ValueError("Expected a JSON object with setting keys and values.")
                values = load_api_settings()
                for setting in API_SETTINGS:
                    if setting.key in raw:
                        values[setting.key] = coerce_value(setting, raw[setting.key])
                store_api_settings(values)
                payload = {"ok": True}
            elif args.config_op == "full-reset":
                from kernel.config.user_config import reset_user_config
                reset_user_config()
                payload = {"ok": True}
            else:
                if args.config_op == "add-custom-provider":
                    name, provider_config = normalize_custom_provider_payload(raw)
                    save_custom_provider(name, provider_config)
                else:
                    name = str(raw.get("name", "")).strip() if isinstance(raw, dict) else ""
                    if not name or not delete_custom_provider(name):
                        raise CustomProviderError(f"Custom provider {name!r} not found.")
                payload = {
                    "ok": True,
                    "provider_id": f"{CUSTOM_PROVIDER_PREFIX}{name}",
                    "info": build_config_info(),
                }
        except (CustomProviderError, ValueError, OSError, RuntimeError) as error:
            failure = {
                "ok": False,
                "error": sanitize_display_text(str(error).strip() or type(error).__name__),
            }
            print(_json.dumps(failure, ensure_ascii=False))
            raise SystemExit(1) from error
        print(_json.dumps(payload, ensure_ascii=False))
        return

    # All execution frontends share the same safe default workspace.
    try:
        args.workspace = str(resolve_workspace_path(args.workspace))
    except (RuntimeError, OSError, ValueError) as error:
        print(sanitize_display_text(str(error)), file=sys.stderr)
        raise SystemExit(2) from error
    from kernel.sandbox.host_programs import protect_workspace

    protect_workspace(args.workspace)

    if args.state_op:
        _run_state_op(args.workspace, args.state_op)
        return

    if args.journal_op:
        import json as _json

        from kernel.session.change_journal import (
            JournalUnavailableError,
            build_diff_report,
            revert_workspace,
        )

        try:
            workspace = resolve_workspace_path(args.workspace)
            # revert writes on the host from the journal: a journal this computer's Kvist did not write never runs.
            workspace_state.resolve_headless(workspace, quarantine_allowed=args.journal_op != "revert")
            if args.journal_op == "changes":
                payload = {"ok": True, "report": build_diff_report(workspace)}
            else:
                reverted = revert_workspace(workspace)
                payload = {
                    "ok": True,
                    "reverted": [
                        {"path": item.path, "action": item.action, "reason": item.reason}
                        for item in reverted
                    ],
                }
        except (JournalUnavailableError, RuntimeError, OSError, ValueError) as error:
            failure = {
                "ok": False,
                "error": sanitize_display_text(str(error).strip() or type(error).__name__),
            }
            print(_json.dumps(failure, ensure_ascii=False))
            raise SystemExit(1) from error
        print(_json.dumps(payload, ensure_ascii=False))
        return

    if args.session_op:
        _run_session_op(args)
        return

    if args.skill_op:
        from kernel.plugins.skill_ops import main_skill_op

        main_skill_op(args)
        return

    if args.memory_op:
        from kernel.plugins.skill_ops import main_memory_op

        main_memory_op(args)
        return

    if args.agents_op:
        from kernel.plugins.skill_ops import main_agents_op

        main_agents_op(args)
        return

    if args.mcp_op:
        from kernel.plugins.skill_ops import main_mcp_op

        main_mcp_op(args)
        return

    if args.connection_op:
        from kernel.plugins.skill_ops import main_connection_op

        main_connection_op(args)
        return

    if args.frontend == "stdio-multi":
        from kernel.protocol.event_stdio import launch_multi

        model_values = (args.fast_model, args.smart_model)
        if any(model_values) and not all(model_values):
            print(
                "Model overrides require --fast-model and --smart-model together.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        models_override = (
            {
                "fast": args.fast_model,
                "smart": args.smart_model,
            }
            if all(model_values)
            else None
        )
        def announce_phone_access(session) -> None:
            from kernel.protocol.frontend_protocol import NoticeEvent

            # Only once the core has settled a foreign .kvist: the phone controller lists the workspace's sessions.
            phone_link.start(args.workspace)

            note = phone_link.first_start_notice(os.environ.get("LANG", "").lower().startswith("ru"))
            if note:
                session.emit(NoticeEvent(note))

        try:
            launch_multi(
                args.workspace,
                build_agent,
                on_ready=announce_phone_access,
                provider_override=args.provider,
                models_override=models_override,
                routed_role=None if args.role == "auto" else args.role,
                approval_mode=args.approval_mode,
                commands=served_commands(args.commands_off),
                wake=args.wake,
                **({"resume": args.resume} if args.resume else {}),
                **({"open_session": args.open_session} if args.open_session else {}),
            )
        except (RuntimeError, ValueError) as error:
            print(sanitize_display_text(str(error)), file=sys.stderr)
            raise SystemExit(2) from error
        return

    if args.frontend == "stdio":
        from kernel.protocol.event_stdio import launch

        goal = "" if args.resume else sys.stdin.readline().strip()
        model_values = (args.fast_model, args.smart_model)
        if any(model_values) and not all(model_values):
            print(
                "Model overrides require --fast-model and --smart-model together.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        models_override = (
            {
                "fast": args.fast_model,
                "smart": args.smart_model,
            }
            if all(model_values)
            else None
        )
        try:
            launch(
                args.workspace,
                goal,
                build_agent,
                provider_override=args.provider,
                models_override=models_override,
                routed_role=None if args.role == "auto" else args.role,
                approval_mode=args.approval_mode,
                resume=args.resume,
            )
        except (RuntimeError, ValueError) as error:
            print(sanitize_display_text(str(error)), file=sys.stderr)
            raise SystemExit(2) from error
        return

    _require_terminal()
    if args.blender is not None:
        from kernel.blender_mcp import launch as launch_blender

        if args.remote:
            raise SystemExit("Use --local with --blender. / Для Blender укажи --local.")
        try:
            launch_blender(args.blender)
        except (OSError, ValueError, RuntimeError) as error:
            raise SystemExit(str(error)) from error
    # Set before launch_tui so the Ink app's core inherits it through the environment.
    mark_terminal_host()
    if get_tray_enabled():
        # Idempotent: a config that already has the module is not touched again.
        try:
            tray_bar.install()
        except (OSError, ValueError) as error:
            print(f"Could not add the Kvist icon to the status bar: {error}", file=sys.stderr)
    # Space opened without the core (kernel/launcher.py) and the person picked another interface in it.
    switched = take_pending_switch()
    if switched is not None:
        import shutil

        try:
            exit_code = _switch_frontend(switched, args)
        finally:
            shutil.rmtree(switched.parent, ignore_errors=True)
        if exit_code is not None:
            raise SystemExit(exit_code)
        args.frontend = "terminal"
    # An explicit --frontend terminal is respected unless setup itself was asked for.
    first_run = args.setup or args.installer or (needs_setup(args) and args.frontend != "terminal")
    if args.installer and not os.environ.get("KVIST_INSTALL_SCRIPT"):
        print("--installer is started by scripts/release/install.sh, which sets KVIST_INSTALL_SCRIPT.", file=sys.stderr)
        raise SystemExit(2)
    if not first_run and (args.frontend or get_saved_frontend()) == "glass" and not args.no_banner:
        exit_code = launch_glass(args)
        if exit_code is not None:
            raise SystemExit(exit_code)
        # Glass cannot run here and said why; the Ink UI is the nearest interface.
        args.frontend = "tui"
    if not first_run and (args.frontend or get_saved_frontend()) == "voice" and not args.no_banner:
        exit_code = launch_voice(args)
        if exit_code is not None:
            raise SystemExit(exit_code)
        args.frontend = "tui"
    if not first_run and (args.frontend or get_saved_frontend()) == "opencode" and not args.no_banner:
        exit_code = launch_opencode(args)
        if exit_code is not None:
            raise SystemExit(exit_code)
        # Bun or its packages are missing and the reason is printed; the Ink UI is the nearest interface.
        args.frontend = "tui"
    if not first_run and (args.frontend or get_saved_frontend()) == "space" and not args.no_banner:
        exit_code = launch_space(args)
        if exit_code is not None:
            raise SystemExit(exit_code)
        # Not built here, and the reason is printed; the Ink UI is the nearest interface.
        args.frontend = "tui"
    codex_frontend = args.frontend or get_saved_frontend()
    if not first_run and codex_frontend in CODEX_FRONTENDS and not args.no_banner:
        exit_code = launch_codex(args, codex_frontend)
        if exit_code is not None:
            raise SystemExit(exit_code)
        # Not built here, and the reason is printed; the Ink UI is the nearest interface.
        args.frontend = "tui"
    if (first_run or (args.frontend or get_saved_frontend()) in TUI_FRONTENDS) and not args.no_banner:
        # The reason for falling back to the classic terminal is always printed: a machine
        # without Node.js otherwise opens the old wizard with no hint why.
        exit_code = launch_tui(args)
        if exit_code is not None:
            raise SystemExit(exit_code)

    max_steps = int(os.getenv("AGENT_MAX_STEPS", str(DEFAULT_MAX_STEPS)))
    persist_logs = os.getenv("AGENT_PERSIST_LOGS", "1") not in {"0", "false", "False"}
    verbose = os.getenv("AGENT_VERBOSE", "0") in {"1", "true", "True", "yes", "on"}
    _slash_command_auto_suggest().set_verbose(verbose)
    session_language = detect_request_language(os.getenv("LANG", ""), fallback="en")

    from terminal_banner import SetupCancelled, ctrl_c_stops_setup

    try:
        workspace_path = resolve_workspace_path(args.workspace)
        # Before anything reads .kvist, SafeExecutor included (it loads the project's permissions).
        workspace_state.resolve(workspace_path, _ask_foreign_state_in_terminal)
        executor = SafeExecutor(
            workspace=workspace_path,
            read_roots=tuple(args.allow_read),
        )
        # Ctrl+C in a first-run dialog (provider, key, models) stops the program;
        # Esc keeps going back.
        with ctrl_c_stops_setup():
            agent, config, model_warnings = build_agent(
                executor=executor,
                max_steps=max_steps,
                persist_logs=persist_logs,
                verbose=verbose,
                language_hint=session_language,
                end_session=True,
            )
    except SetupCancelled:
        print(setup_cancelled_text(session_language), file=sys.stderr)
        sys.exit(130)
    except (RuntimeError, ValueError) as error:
        print(sanitize_display_text(str(error)), file=sys.stderr)
        sys.exit(2)

    sync_strime_suggestion(config.provider, config.stream)
    phone_link.start(str(workspace_path))
    phone_note = phone_link.first_start_notice(os.environ.get("LANG", "").lower().startswith("ru"))
    if phone_note:
        console.print(_display_text(phone_note, "yellow"))

    # Only an explicit resume continues a previous launch's conversation.
    from kernel.session.durable_json import JsonStorageError

    try:
        if isinstance(args.resume, str):
            agent.select_resume_session(args.resume)
            resumable_session = None
        elif args.resume:
            resumable_session = None
        elif args.open_session:
            # After /restart: the same conversation, and nothing runs until the person asks.
            agent.switch_session(args.open_session)
            resumable_session = None
        else:
            _, resumable_session = agent.start_fresh_session()
    except (JsonStorageError, OSError, ValueError) as error:
        if args.resume:
            print(sanitize_display_text(str(error)), file=sys.stderr)
            raise SystemExit(2) from error
        resumable_session = None
        model_warnings.append(
            "Could not start a fresh session "
            f"({sanitize_display_text(str(error).strip() or type(error).__name__)}); "
            f"continuing in {agent.current_session}."
        )

    from kernel.protocol.mentions import choices, folder_choices

    completer = _slash_command_completer()
    completer.mentions = choices(agent)
    completer.folder = lambda folder: folder_choices(agent.executor.workspace, folder)
    interactive_screen: InteractiveScreen | None = None
    interactive_screen_error: str | None = None
    import banner

    if (
        not args.no_banner
        and banner.banner_available(console.width, console.height)
    ):
        prompt_session = _get_session()
        from prompt_history import WorkspaceInputHistory

        input_history = WorkspaceInputHistory(agent.executor.workspace)
        prompt_session.history = input_history
        prompt_session.default_buffer.history = input_history
        candidate_screen = InteractiveScreen(prompt_session, config)
        try:
            candidate_screen.start()
        except Exception as error:
            candidate_screen.stop()
            interactive_screen_error = sanitize_display_text(str(error))
        else:
            interactive_screen = candidate_screen
            agent._ui.attach_screen(interactive_screen)

    if interactive_screen is not None:
        executor.set_hitl_callbacks(
            suspend_fn=interactive_screen.suspend,
            resume_fn=interactive_screen.resume,
        )
    else:
        executor.set_hitl_callbacks(
            suspend_fn=agent._ui.stop_live,
            resume_fn=agent._ui.start_live,
        )

    # The whole interactive session runs on the alternate screen buffer, so
    # whatever was on the real terminal before startup (shell prompt, prior
    # scrollback) is left untouched and reappears exactly as it was once the
    # session ends — no destructive clearing of the user's own terminal.
    use_session_screen = (
        interactive_screen is None
        and sys.stdin.isatty()
        and console.is_terminal
    )
    if use_session_screen:
        console.set_alt_screen(True)

    if interactive_screen is None:
        render_startup_banner(agent, config, max_steps, verbose, model_warnings)
        if interactive_screen_error is not None:
            console.print(
                _display_text(
                    "Live banner unavailable; using the plain interface: "
                    f"{interactive_screen_error}",
                    "yellow",
                )
            )
    else:
        for warning in model_warnings:
            console.print(_display_text(warning, "yellow"))

    if resumable_session is not None:
        console.print(
            _display_text(
                f"An interrupted task is waiting in session {resumable_session} — "
                "'/resume' continues it there.",
                "yellow",
            )
        )

    interrupted = False
    # The classic terminal is its own launcher: /restart leaves the loop and this process starts Kvist again.
    restart.in_process = True
    restart_session: str | None = None
    # Turns finished in this process. Drives the prompt-length gate; the
    # persisted session history must not be used for it.
    completed_turns = 0
    # This loop starts the best-of turn the person agreed to right after the turn that offered it
    # (run_follow_up_turn below), so the model may offer it here.
    agent.bestof_follow_up = True
    leaving = leave_signals.leaving
    leaving.clear()

    def leave(_number: int, _frame: object) -> None:
        # Ctrl+C that also ends this loop; what follows a closed window (a second SIGHUP) finds it on its way out.
        if not leaving.is_set():
            leaving.set()
            # Whoever takes the Ctrl+C for their own, the turn ends at its next safe point. Not on this thread: it may
            # hold the locks that needs.
            threading.Thread(target=agent.control.abandon, daemon=True).start()
            raise KeyboardInterrupt

    give_back_signals = leave_signals.take(leave)
    try:
        startup_resume = bool(args.resume)
        push_window_title()
        while not leaving.is_set():
            # /new, /session, /rename and a resume all land on the right title here.
            set_window_title(getattr(agent, "_session_title", None))
            if startup_resume:
                startup_resume = False
                user_goal = "/resume"
            elif interactive_screen is None:
                user_goal = multiline_input()
            else:
                # The stored lock decides, so /session, /new and a live close
                # all land on the right input row.
                interactive_screen.set_closed(_closed_notice(agent))
                user_goal = interactive_screen.read_input()
            user_goal = normalize_slash_command(user_goal)
            # A bare Enter is a no-op in every shell. Re-prompt silently instead
            # of answering it with a "describe the task" lecture.
            if not user_goal:
                continue
            if user_goal.split(maxsplit=1)[0].lower() == "/food":
                with paused_interactive_screen(interactive_screen):
                    said = agent.skills.sign_in_for_food(user_goal[len("/food"):].strip())
                console.print(_display_text(said, "green"))
                continue
            if user_goal.split(maxsplit=1)[0].lower() in ("/gmail", "/telegram"):
                from kernel.plugins.service_connect import connect_service

                name = user_goal.split(maxsplit=1)[0][1:].lower()
                if len(user_goal.split(maxsplit=1)) > 1:
                    console.print(f"/{name} is only for account login. Describe tasks in ordinary language.")
                    continue
                try:
                    with paused_interactive_screen(interactive_screen):
                        result = connect_service(name, ui=agent._ui)
                    console.print(_display_text(result["note"], "green"))
                except (ValueError, OSError, RuntimeError, EOFError) as error:
                    console.print(_display_text(sanitize_display_text(str(error)), "yellow"))
                continue
            if not user_goal.startswith("/"):
                session_language = detect_request_language(user_goal, fallback=session_language)
            if user_goal.lower() == "/bye":
                save_session_for_shutdown(agent)
                break
            if user_goal.lower() == "/restart":
                save_session_for_shutdown(agent)
                restart_session = str(agent.current_session)
                break

            if user_goal.split(maxsplit=1)[0].casefold() == "/tui":
                selected_tui = parse_tui_choice(user_goal, get_saved_frontend())
                if selected_tui is None:
                    console.print("[yellow]Usage: /tui [on|off|claude|glass|voice][/yellow]")
                    continue
                try:
                    save_frontend(selected_tui)
                except RuntimeError as error:
                    console.print(_display_text(f"Could not save the UI preference: {error}", "yellow"))
                    continue
                console.print(_display_text(_TUI_SAVED_NOTICE[selected_tui], "green"))
                continue

            if user_goal.lower() == "/resume":
                try:
                    result = agent.resume()
                except Exception as error:
                    safe_error = sanitize_display_text(
                        str(error).strip() or type(error).__name__
                    )
                    console.print(
                        Text(
                            "Resume failed safely: "
                            f"{safe_error}. The current session remains available.",
                            style="red",
                        )
                    )
                    continue
                if result is None:
                    console.print("[yellow]No saved checkpoint to resume.[/yellow]")
                elif verbose:
                    print(f"\n[Final Answer]\n{sanitize_display_text(result)}")
                continue

            # `/council` and `/best-of` are turns of the agent, run here like any other request.
            if run_turn_goal(agent, user_goal, console, interactive_screen):
                continue

            if (
                user_goal
                and user_goal.split(maxsplit=1)[0].casefold() == "/verbose"
            ):
                selected_verbose = parse_verbose_value(user_goal, verbose)
                if selected_verbose is None:
                    console.print(
                        "[yellow]Usage: /verbose <true> or /verbose <false>[/yellow]"
                    )
                    continue

                verbose = selected_verbose
                apply_verbose_mode(agent, verbose)
                state = "enabled" if verbose else "disabled"
                console.print(
                    _display_text(f"Verbose mode {state}.", "green")
                )
                continue

            if user_goal and user_goal.split(maxsplit=1)[0].casefold() == "/headers":
                ok, message = headers_command(config.provider, user_goal.split()[1:])
                console.print(_display_text(message, "green" if ok else "yellow"))
                continue

            if (
                user_goal
                and user_goal.split(maxsplit=1)[0].casefold() == "/strime"
            ):
                if not is_custom_provider(config.provider):
                    console.print(
                        "[yellow]/strime is available only for custom providers.[/yellow]"
                    )
                    continue

                selected_streaming = parse_strime_value(
                    user_goal,
                    agent.config.stream,
                )
                if selected_streaming is None:
                    console.print(
                        "[yellow]Usage: /strime <true> or /strime <false>[/yellow]"
                    )
                    continue

                if not apply_strime_mode(agent, selected_streaming):
                    console.print(
                        "[yellow]The active custom provider could not be updated.[/yellow]"
                    )
                    continue

                state = "enabled" if selected_streaming else "disabled"
                console.print(
                    _display_text(f"Streaming mode {state}.", "green")
                )
                continue

            if user_goal.lower() == "/del-provider":
                if not is_custom_provider(config.provider):
                    console.print(
                        _display_text(
                            "/del-provider works only for a custom provider. / "
                            "/del-provider работает только для кастомного провайдера.",
                            "yellow",
                        )
                    )
                    continue

                provider_name = extract_custom_provider_name(config.provider)
                with paused_interactive_screen(interactive_screen):
                    confirmed = (
                        TerminalBannerUI(console=console, verbose=verbose).choose_option(
                            title=(
                                f"Delete custom provider '{provider_label(config.provider)}'? "
                                "This cannot be undone."
                            ),
                            options=[
                                {"value": "no", "label": "No, cancel"},
                                {"value": "yes", "label": "Yes, delete"},
                            ],
                            current_value="no",
                            help_text="Enter — confirm, Esc — cancel",
                        )
                        == "yes"
                    )
                if not confirmed:
                    console.print("[yellow]Provider deletion cancelled.[/yellow]")
                    continue

                if not delete_custom_provider(provider_name):
                    console.print(
                        _display_text(
                            f"Custom provider '{provider_name}' was already gone.",
                            "yellow",
                        )
                    )
                    continue
                clear_saved_provider()

                build_error: str | None = None
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    try:
                        agent, config, model_warnings = build_agent(
                            executor=executor,
                            max_steps=max_steps,
                            persist_logs=persist_logs,
                            verbose=verbose,
                            language_hint=session_language,
                            end_session=True,
                        )
                    except Exception as error:
                        build_error = sanitize_display_text(
                            str(error).strip() or type(error).__name__
                        )

                if build_error is not None:
                    console.print(
                        _display_text(
                            "Provider deleted, but selecting a replacement failed: "
                            f"{build_error}. Run /provider to choose one.",
                            "red",
                        )
                    )
                    continue

                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                    agent._ui.attach_screen(interactive_screen)
                    executor.set_hitl_callbacks(
                        suspend_fn=interactive_screen.suspend,
                        resume_fn=interactive_screen.resume,
                    )
                else:
                    executor.set_hitl_callbacks(
                        suspend_fn=agent._ui.stop_live,
                        resume_fn=agent._ui.start_live,
                    )
                sync_strime_suggestion(config.provider, config.stream)

                console.print(
                    _display_text(
                        f"Custom provider '{provider_name}' deleted. Now using "
                        f"{provider_label(config.provider)}.",
                        "green",
                    )
                )
                if interactive_screen is None:
                    print_runtime_banner(config, max_steps, verbose, model_warnings)
                else:
                    for warning in model_warnings:
                        console.print(_display_text(warning, "yellow"))
                continue

            if user_goal.lower() == "/provider":
                previous_provider = config.provider
                build_error: str | None = None
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    selected_provider = choose_provider(previous_provider, verbose)
                    if selected_provider is not None and selected_provider != previous_provider:
                        try:
                            agent, config, model_warnings = build_agent(
                                executor=executor,
                                max_steps=max_steps,
                                persist_logs=persist_logs,
                                verbose=verbose,
                                provider_override=selected_provider,
                                language_hint=session_language,
                                end_session=True,
                            )
                        except RuntimeError as error:
                            build_error = sanitize_display_text(str(error))

                if selected_provider is None:
                    console.print("[yellow]Provider switch cancelled.[/yellow]")
                    continue
                if selected_provider == previous_provider:
                    console.print("[dim]Provider unchanged.[/dim]")
                    continue
                if build_error is not None:
                    console.print(_display_text(build_error, "red"))
                    continue

                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                    agent._ui.attach_screen(interactive_screen)
                    executor.set_hitl_callbacks(
                        suspend_fn=interactive_screen.suspend,
                        resume_fn=interactive_screen.resume,
                    )
                else:
                    executor.set_hitl_callbacks(
                        suspend_fn=agent._ui.stop_live,
                        resume_fn=agent._ui.start_live,
                    )
                sync_strime_suggestion(config.provider, config.stream)

                console.print(
                    _display_text(
                        "Provider changed to "
                        f"{provider_label(config.provider)}.",
                        "green",
                    )
                )
                if interactive_screen is None:
                    print_runtime_banner(config, max_steps, verbose, model_warnings)
                else:
                    for warning in model_warnings:
                        console.print(_display_text(warning, "yellow"))
                continue

            if user_goal.lower() == "/change-api":
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    changed = change_provider_api_key(config, verbose)

                if not changed:
                    console.print("[yellow]API key change cancelled.[/yellow]")
                    continue

                build_error: str | None = None
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    try:
                        agent, config, model_warnings = build_agent(
                            executor=executor,
                            max_steps=max_steps,
                            persist_logs=persist_logs,
                            verbose=verbose,
                            provider_override=config.provider,
                            persist_selection=False,
                            language_hint=session_language,
                            end_session=True,
                        )
                    except Exception as error:
                        build_error = sanitize_display_text(
                            str(error).strip() or type(error).__name__
                        )

                if build_error is not None:
                    console.print(
                        _display_text(
                            f"Failed to apply new API key: {build_error}",
                            "red",
                        )
                    )
                    continue

                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                    agent._ui.attach_screen(interactive_screen)
                    executor.set_hitl_callbacks(
                        suspend_fn=interactive_screen.suspend,
                        resume_fn=interactive_screen.resume,
                    )
                else:
                    executor.set_hitl_callbacks(
                        suspend_fn=agent._ui.stop_live,
                        resume_fn=agent._ui.start_live,
                    )

                console.print(
                    _display_text(
                        f"API key updated for {provider_label(config.provider)}.",
                        "green",
                    )
                )
                if interactive_screen is None:
                    print_runtime_banner(config, max_steps, verbose, model_warnings)
                else:
                    for warning in model_warnings:
                        console.print(_display_text(warning, "yellow"))
                continue

            if user_goal.lower() == "/models":
                uses_manual_model_ids = (
                    config.provider in (OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER)
                    or config.provider in MANUAL_OPENAI_PROVIDERS
                    or is_custom_provider(config.provider)
                )
                if not uses_manual_model_ids and not get_model_options(config.provider):
                    console.print(
                        _display_text(
                            "No models available for current provider "
                            f"({provider_label(config.provider)}). "
                            "Use /provider to switch.",
                            "yellow",
                        )
                    )
                    continue

                build_error: str | None = None
                validation_issues: list[str] = []
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    selected_models = select_models_interactively(config, verbose)
                    if selected_models is not None:
                        available_credentials = load_available_credentials(
                            (
                                OPENAI_API_KEY_KEY,
                                "gemini_api_key",
                                "groq_api_key",
                                "omniroute_api_key",
                                "openrouter_api_key",
                            )
                        )
                        validation_issues = validate_model_selection(
                            config.provider,
                            selected_models,
                            available_credentials,
                            language_hint=session_language,
                        )
                        if not validation_issues:
                            try:
                                agent, config, model_warnings = build_agent(
                                    executor=executor,
                                    max_steps=max_steps,
                                    persist_logs=persist_logs,
                                    verbose=verbose,
                                    provider_override=config.provider,
                                    persist_selection=False,
                                    models_override=selected_models,
                                    language_hint=session_language,
                                    end_session=True,
                                )
                            except RuntimeError as error:
                                build_error = sanitize_display_text(str(error))

                if selected_models is None:
                    console.print("[yellow]Model switch cancelled.[/yellow]")
                    continue
                if validation_issues:
                    for issue in validation_issues:
                        console.print(_display_text(issue, "red"))
                    continue
                if build_error is not None:
                    console.print(_display_text(build_error, "red"))
                    continue

                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                    agent._ui.attach_screen(interactive_screen)
                    executor.set_hitl_callbacks(
                        suspend_fn=interactive_screen.suspend,
                        resume_fn=interactive_screen.resume,
                    )
                else:
                    executor.set_hitl_callbacks(
                        suspend_fn=agent._ui.stop_live,
                        resume_fn=agent._ui.start_live,
                    )

                if is_custom_provider(config.provider):
                    name = extract_custom_provider_name(config.provider)
                    info = get_custom_provider_by_name(name) or {}
                    info["models"] = selected_models
                    save_custom_provider(name, info)
                else:
                    save_models_for_provider(config.provider, selected_models)
                console.print("[green]Models updated.[/green]")
                if interactive_screen is None:
                    print_runtime_banner(config, max_steps, verbose, model_warnings)
                else:
                    for warning in model_warnings:
                        console.print(_display_text(warning, "yellow"))
                continue

            if user_goal.lower() == "/style":
                with paused_interactive_screen(interactive_screen):
                    style_name = choose_style(verbose)
                if style_name is None:
                    console.print("[yellow]Style selection cancelled.[/yellow]")
                    continue
                save_style_configuration(style_name)
                # One session, one style: this session takes the new choice only
                # while nothing has been produced under the old one.
                adopted = agent.adopt_session_style(style_name)
                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                console.print(_display_text(f"Style set to: {style_name}", "green"))
                if not adopted:
                    console.print(
                        _display_text(
                            f"This session keeps {agent.session_style('agents')}. "
                            "The new style starts with the next session (/new).",
                            "yellow",
                        )
                    )
                continue

            if user_goal.lower() == "/image-model":
                from kernel.agent import image_model_choice

                with paused_interactive_screen(interactive_screen):
                    ok, text = image_model_choice.run(agent, TerminalBannerUI(console=console, verbose=verbose))
                console.print(_display_text(text, "green" if ok else "yellow"))
                continue

            if user_goal.split(maxsplit=1)[0].lower() == "/name":
                from kernel.agent import person_name

                with paused_interactive_screen(interactive_screen):
                    ok, text = person_name.run(
                        TerminalBannerUI(console=console, verbose=verbose), user_goal[len("/name"):]
                    )
                console.print(_display_text(text, "green" if ok else "yellow"))
                continue

            if user_goal.lower() == "/new":
                try:
                    started = agent.new_session()
                except (JsonStorageError, OSError, ValueError) as error:
                    safe_error = sanitize_display_text(
                        str(error).strip() or type(error).__name__
                    )
                    console.print(
                        _display_text(
                            f"New session failed safely: {safe_error}. "
                            "The current session is unchanged.",
                            "red",
                        )
                    )
                    continue
                if interactive_screen is not None:
                    interactive_screen.clear_transcript()
                else:
                    console.clear()
                render_new_session_notice(started)
                continue

            if user_goal.lower() == "/rate":
                from kernel.agent.trajectory import rate_dialog

                with paused_interactive_screen(interactive_screen):
                    ok, text = rate_dialog(agent, TerminalBannerUI(console=console, verbose=verbose), _speaks_russian(agent))
                if text:
                    console.print(Panel(Text(sanitize_display_text(text)), title="/rate",
                                        border_style="bright_cyan" if ok else "yellow"))
                continue

            if user_goal.lower() == "/feedback":
                from kernel.agent.feedback import run_dialog

                with paused_interactive_screen(interactive_screen):
                    ok, text = run_dialog(agent.executor.workspace,
                                          TerminalBannerUI(console=console, verbose=verbose), _speaks_russian(agent))
                console.print(Panel(Text(sanitize_display_text(text)), title="/feedback",
                                    border_style="bright_cyan" if ok else "red"))
                continue

            if user_goal.lower() == "/bug" or user_goal.lower().startswith("/bug "):
                from kernel.config.bug_report import save_bug_report
                from kernel.session.durable_json import JsonStorageError

                user_text = user_goal[len("/bug"):].strip()
                try:
                    report_path = save_bug_report(
                        agent, frontend="terminal", user_text=user_text
                    )
                except (JsonStorageError, OSError, ValueError) as error:
                    console.print(
                        _display_text(
                            f"Bug report failed safely: {sanitize_display_text(str(error))}",
                            "red",
                        )
                    )
                    continue
                console.print(_display_text(f"Bug report saved to {report_path}", "green"))
                continue

            if user_goal.lower() == "/doctor":
                from kernel.config import doctor

                ru = _speaks_russian(agent)

                def confirm_ping(title: str, details: str) -> bool:
                    with paused_interactive_screen(interactive_screen):
                        return bool(agent._ui.confirm(title, details))

                checks = doctor.diagnose(agent.executor.workspace, ru, agent.config.provider)
                if doctor.provider_ready(checks, ru):
                    checks.append(doctor.probe_model(
                        lambda: doctor.caller_for_agent(agent), confirm_ping, ru
                    ))
                console.print(Panel(
                    Text(sanitize_display_text(doctor.render(checks, ru))),
                    title="/doctor",
                    border_style="red" if doctor.has_failures(checks) else "bright_cyan",
                ))
                continue

            if user_goal.lower() == "/update":
                from kernel.config import self_update

                updated, update_text = self_update.run_update(_speaks_russian(agent))
                console.print(_display_text(sanitize_display_text(update_text), "green" if updated else "red"))
                continue

            if user_goal.lower() == "/changes ownership":
                from kernel.session.change_ownership import describe

                console.print(Text(describe(agent.executor.change_ownership(), _speaks_russian(agent))))
                continue

            if user_goal.lower() == "/changes":
                from kernel.session.change_journal import build_diff_report

                report = build_diff_report(agent.executor.workspace)
                console.print(Panel(
                    Text(report),
                    title="Agent changes in this workspace (all sessions)",
                    border_style="bright_cyan",
                ))
                continue

            if user_goal.lower() == "/memory" or user_goal.lower().startswith("/memory "):
                from kernel.agent.agent_tools import memory_model
                from kernel.memory import MemoryStoreError
                from kernel.memory.commands import nothing_to_undo_text, run_slash

                def confirm_memory(title: str, details: str) -> bool:
                    with paused_interactive_screen(interactive_screen):
                        return bool(agent._ui.confirm(title, details))

                memory_args = user_goal.split()[1:]
                try:
                    if memory_args and memory_args[0].lower() == "meet":
                        from kernel.memory.meet import run_dialog as get_acquainted

                        with paused_interactive_screen(interactive_screen):
                            text = get_acquainted(agent.executor.workspace,
                                                  TerminalBannerUI(console=console, verbose=verbose),
                                                  lambda title, details: bool(agent._ui.confirm(title, details)),
                                                  _speaks_russian(agent), model=memory_model(agent),
                                                  stoppable=lambda: stoppable_on_screen(interactive_screen, agent))
                        ok = True
                    elif memory_args and memory_args[0].lower() == "undo":
                        # What was taken back is a line of its own on the screen already.
                        undone = agent.undo_remembered(memory_args[1] if len(memory_args) > 1 else "")
                        ok, text = True, "" if undone else nothing_to_undo_text(_speaks_russian(agent))
                    elif memory_args:
                        ok, text = run_slash(agent.executor.workspace, memory_args, confirm_memory,
                                             _speaks_russian(agent), model=memory_model(agent),
                                             session=agent.current_session)
                    else:
                        from kernel.memory.dialog import run_dialog

                        with paused_interactive_screen(interactive_screen):
                            text = run_dialog(agent.executor.workspace,
                                              TerminalBannerUI(console=console, verbose=verbose),
                                              lambda title, details: bool(agent._ui.confirm(title, details)),
                                              _speaks_russian(agent), model=memory_model(agent),
                                              session=agent.current_session,
                                              stoppable=lambda: stoppable_on_screen(interactive_screen, agent))
                        ok = True
                except MemoryStoreError as error:
                    ok, text = False, str(error)
                except KeyboardInterrupt:
                    # Ctrl+C while the model reads ends the command, not Kvist.
                    ok, text = False, request_cancelled_text(session_language)
                if text:
                    console.print(Panel(Text(sanitize_display_text(text)), title="/memory",
                                        border_style="bright_cyan" if ok else "red"))
                continue

            if user_goal.lower() == "/compact" or user_goal.lower().startswith("/compact "):
                from compaction_view import context_text, items_text
                from kernel.agent.compaction_command import compact_between_turns

                compact_args = user_goal.split()[1:]
                if not compact_args:
                    interactive_screen_pause = interactive_screen.pause_handler if interactive_screen is not None else None
                    if interactive_screen is not None:
                        # Esc stops the compaction: the REPL is away running it as it is for a turn.
                        interactive_screen.pause_handler = agent.request_pause
                    try:
                        compact_between_turns(agent)
                    finally:
                        if interactive_screen is not None:
                            interactive_screen.pause_handler = interactive_screen_pause
                    continue
                last = getattr(agent._ui, "last_compaction", None)
                wanted = compact_args[1] if compact_args[0] == "context" and len(compact_args) == 2 else (last or {}).get("id", "")
                if compact_args not in (["list"], ["context"]) and not (compact_args[0] == "context" and len(compact_args) == 2):
                    console.print(_display_text(
                        "Usage: /compact, /compact list, /compact context [id]. / "
                        "Использование: /compact, /compact list, /compact context [id].",
                        "yellow",
                    ))
                elif compact_args[0] == "list" and last is None or not wanted:
                    console.print(_display_text(
                        "Nothing to show: no compaction has finished in this window. / "
                        "Показать нечего: в этом окне сжатие ещё не завершалось.",
                        "yellow",
                    ))
                elif compact_args[0] == "list":
                    console.print(Panel(Text(items_text(last)), title=f"/compact list {last['id']}", border_style="bright_cyan"))
                else:
                    shown, text = context_text(agent, wanted)
                    console.print(Panel(Text(text), title=f"/compact context {wanted}", border_style="bright_cyan" if shown else "red"))
                continue

            if user_goal.lower() == "/btw" or user_goal.lower().startswith("/btw "):
                try:
                    answer = _ask_on_the_side(agent, user_goal[len("/btw"):].strip())
                except KeyboardInterrupt:
                    continue
                body = Markdown(answer["message"]) if answer["ok"] else _display_text(answer["message"], "yellow")
                console.print(Panel(body, title="/btw", border_style="bright_cyan"))
                continue

            if user_goal.lower() == "/context":
                from kernel.context.context_meter import context_usage, describe

                console.print(Panel(
                    Text(describe(context_usage(agent))),
                    title="/context",
                    border_style="bright_cyan",
                ))
                continue

            if user_goal.lower() == "/diff":
                from kernel.session.change_journal import build_session_diff_report

                session_name = getattr(agent, "current_session", "default")
                report = build_session_diff_report(agent.executor.workspace, session_name)
                console.print(Panel(
                    Text(report),
                    title=f"Agent changes in this session ({session_name})",
                    border_style="bright_cyan",
                ))
                continue

            if user_goal.split(maxsplit=1)[0].lower() == "/skills":
                from kernel.plugins import translated_dialog

                with paused_interactive_screen(interactive_screen):
                    answer = translated_dialog.run(TerminalBannerUI(console=console, verbose=verbose), user_goal.split()[1:], _speaks_russian(agent))
                if answer is not None:
                    console.print(_display_text(answer[1], "green" if answer[0] else "yellow"))
                continue

            if user_goal.lower() == "/neighbors":
                from kernel.agent.neighbors import describe

                ok, report = describe(agent, _speaks_russian(agent))
                console.print(_display_text(report, "cyan" if ok else "yellow"))
                continue

            if user_goal.lower() == "/status":
                from kernel.sandbox.sandbox import sandbox_network_allowed

                session_name = getattr(agent, "current_session", "default")
                saved_role = get_saved_role() or "auto"
                find_resumable = getattr(agent, "_find_resumable_session", None)
                resumable = None
                if callable(find_resumable):
                    try:
                        resumable = find_resumable()
                    except Exception:
                        resumable = None
                sandbox_mode = getattr(agent.executor, "sandbox_mode", "unknown")
                net_state = (
                    "allowed" if sandbox_network_allowed() else "denied"
                ) if sandbox_mode == "bubblewrap" else "host (unisolated)"
                stream_state = "on" if config.stream else "off"

                rows = [
                    ("Session", session_name),
                    ("Role", saved_role),
                    ("Provider", provider_label(config.provider)),
                    ("Fast model", name_with_id(config.fast_model, config.provider)),
                    ("Smart model", name_with_id(config.smart_model, config.provider)),
                    (
                        "Execution",
                        f"{sandbox_mode}, net {net_state}, streaming {stream_state}",
                    ),
                    (
                        "Interrupted task",
                        f"{resumable} (use /resume)" if resumable else "none",
                    ),
                ]
                body = Text()
                for label, value in rows:
                    body.append(f"  {label}: ", style="bold")
                    body.append(sanitize_display_text(str(value)))
                    body.append("\n")
                console.print(Panel(body, title="/status", border_style="bright_cyan"))
                continue

            permissions_head = user_goal.split(maxsplit=1)[0].lower() if user_goal.strip() else ""
            if permissions_head in ("/permissions", "/permission"):
                import shlex

                from kernel.sandbox import permission_command

                try:
                    permission_args = shlex.split(user_goal.split(maxsplit=1)[1]) if " " in user_goal.strip() else []
                except ValueError as error:
                    console.print(_display_text(
                        f"Could not parse the line: {sanitize_display_text(str(error))}", "yellow"
                    ))
                    continue

                def confirm_permission(title: str, details: str) -> bool:
                    return bool(agent._ui.confirm(title, details))

                with paused_interactive_screen(interactive_screen):
                    ok, text = permission_command.run(
                        agent, permission_args, confirm_permission, _speaks_russian(agent),
                        ui=TerminalBannerUI(console=console, verbose=verbose),
                    )
                if not text:
                    continue
                console.print(Panel(
                    Text(sanitize_display_text(text)),
                    title="/permissions",
                    border_style="bright_cyan" if ok else "yellow",
                ))
                continue

            if user_goal.lower() == "/revert":
                from kernel.session.change_journal import (
                    JournalUnavailableError,
                    last_request_paths,
                    load_baseline,
                    revert_last_request,
                    revert_workspace,
                )

                try:
                    baseline = load_baseline(agent.executor.workspace)
                except JournalUnavailableError:
                    console.print(
                        _display_text(
                            "The change journal is corrupt; revert is unavailable "
                            "until it is reset (remove .kvist/change_journal.json). "
                            "No files were touched.",
                            "red",
                        )
                    )
                    continue
                if not baseline:
                    console.print("[yellow]Nothing to revert — no tracked changes.[/yellow]")
                    continue

                with paused_interactive_screen(interactive_screen):
                    scope = _revert_scope(
                        TerminalBannerUI(console=console, verbose=verbose), baseline, _speaks_russian(agent)
                    )
                if scope is None:
                    console.print("[yellow]Revert cancelled.[/yellow]")
                    continue
                paths = last_request_paths(baseline) if scope == "last" else sorted(baseline)
                console.print(_display_text(_revert_confirmation_body(paths, scope), "yellow"))
                with paused_interactive_screen(interactive_screen):
                    confirmed = confirm_revert(len(paths), verbose)
                if not confirmed:
                    console.print("[yellow]Revert cancelled.[/yellow]")
                    continue

                if scope == "last":
                    reverted = revert_last_request(agent.executor.workspace)
                else:
                    reverted = revert_workspace(agent.executor.workspace)
                applied = [item for item in reverted if item.action != "skipped"]
                skipped = [item for item in reverted if item.action == "skipped"]
                for item in applied:
                    console.print(f"  [dim]{item.action}:[/dim] {item.path}")
                for item in skipped:
                    console.print(
                        f"  [yellow]skipped:[/yellow] {item.path} [dim]({item.reason})[/dim]"
                    )
                console.print(_display_text(f"Reverted {len(applied)} file(s).", "green"))
                if skipped:
                    console.print(
                        _display_text(
                            f"Kept {len(skipped)} file(s) that changed outside the "
                            "agent's tracked writes; their baselines stay in the journal.",
                            "yellow",
                        )
                    )
                continue

            if user_goal.lower() == "/full-reset":
                console.print(
                    Panel(
                        "[bold red]This wipes ~/.kvist/config.json entirely: every saved "
                        "API key, custom provider, model selection, and role/style/effort "
                        "preference. It cannot be undone.[/bold red]\n"
                        "[bold red]Это полностью очистит ~/.kvist/config.json: все "
                        "сохранённые API-ключи, кастомные провайдеры, выбор моделей и "
                        "настройки роли/стиля/effort. Отменить нельзя.[/bold red]",
                        title="/full-reset",
                        border_style="red",
                    )
                )

                with paused_interactive_screen(interactive_screen):
                    first_confirm = (
                        TerminalBannerUI(console=console, verbose=verbose).choose_option(
                            title="Continue toward a full provider/config reset?",
                            options=[
                                {"value": "no", "label": "No, cancel / Нет, отмена"},
                                {"value": "yes", "label": "Yes, continue / Да, продолжить"},
                            ],
                            current_value="no",
                            help_text="Enter — confirm, Esc — cancel",
                        )
                        == "yes"
                    )
                if not first_confirm:
                    console.print("[yellow]Full reset cancelled.[/yellow]")
                    continue

                with paused_interactive_screen(interactive_screen):
                    mouse_result = confirm_with_mouse_checkbox(
                        title=(
                            "Check the box to confirm the full reset, then click OK.\n"
                            "Поставьте галочку, чтобы подтвердить полный сброс, затем "
                            "нажмите OK."
                        ),
                        checkbox_text=(
                            "I understand this is irreversible / "
                            "Я понимаю, что это необратимо"
                        ),
                    )
                    if mouse_result is None:
                        # Terminal cannot report mouse clicks: skip the mouse-only
                        # gate and fall back to one more keyboard confirmation.
                        final_confirm = (
                            TerminalBannerUI(console=console, verbose=verbose).choose_option(
                                title="Final confirmation: wipe all provider settings now?",
                                options=[
                                    {"value": "no", "label": "No, cancel / Нет, отмена"},
                                    {"value": "yes", "label": "Yes, wipe / Да, стереть"},
                                ],
                                current_value="no",
                                help_text="Enter — confirm, Esc — cancel",
                            )
                            == "yes"
                        )
                    else:
                        final_confirm = mouse_result
                if not final_confirm:
                    console.print("[yellow]Full reset cancelled.[/yellow]")
                    continue

                reset_user_config()

                build_error: str | None = None
                with paused_interactive_screen(interactive_screen), wizard_screen():
                    try:
                        agent, config, model_warnings = build_agent(
                            executor=executor,
                            max_steps=max_steps,
                            persist_logs=persist_logs,
                            verbose=verbose,
                            language_hint=session_language,
                            end_session=True,
                        )
                    except Exception as error:
                        build_error = sanitize_display_text(
                            str(error).strip() or type(error).__name__
                        )

                if build_error is not None:
                    console.print(
                        _display_text(
                            "Config wiped, but no provider was configured: "
                            f"{build_error}. Run /provider when ready.",
                            "red",
                        )
                    )
                    continue

                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                    agent._ui.attach_screen(interactive_screen)
                    executor.set_hitl_callbacks(
                        suspend_fn=interactive_screen.suspend,
                        resume_fn=interactive_screen.resume,
                    )
                else:
                    executor.set_hitl_callbacks(
                        suspend_fn=agent._ui.stop_live,
                        resume_fn=agent._ui.start_live,
                    )
                sync_strime_suggestion(config.provider, config.stream)

                console.print(
                    _display_text(
                        "Full reset complete. Now using "
                        f"{provider_label(config.provider)}. / Полный сброс выполнен.",
                        "green",
                    )
                )
                if interactive_screen is None:
                    print_runtime_banner(config, max_steps, verbose, model_warnings)
                else:
                    for warning in model_warnings:
                        console.print(_display_text(warning, "yellow"))
                continue

            if user_goal.lower() == "/session":
                if not hasattr(agent, "_list_sessions"):
                    console.print("[yellow]/session not available — restart the agent to load the latest code.[/yellow]")
                    continue
                with paused_interactive_screen(interactive_screen):
                    result = choose_session(agent, verbose)
                if result is None:
                    console.print("[yellow]Session switch cancelled.[/yellow]")
                else:
                    console.print(
                        _display_text(
                            f"Active session: {agent.current_session}",
                            "dim",
                        )
                    )
                continue

            if (user_goal.lower().split() or [""])[0] in ("/export", "/import"):
                from kernel.session_import.wizard import run_export

                with paused_interactive_screen(interactive_screen):
                    outcome = run_export(agent, TerminalBannerUI(console=console, verbose=verbose), user_goal.split()[1:])
                if outcome is None:
                    console.print("[yellow]Export cancelled.[/yellow]")
                else:
                    console.print(_display_text(outcome.message, "green" if outcome.ok else "yellow"))
                continue

            if user_goal.strip().lower().startswith("/rename"):
                title = user_goal.strip()[len("/rename"):].strip()
                if not title:
                    console.print("[yellow]Usage: /rename NAME[/yellow]")
                else:
                    agent.rename_session(title)
                    console.print(
                        _display_text(f"Session renamed to: {title}", "green")
                    )
                continue

            if user_goal.lower() == "/role":
                saved_role = get_saved_role()
                with paused_interactive_screen(interactive_screen):
                    selected_role = choose_role(saved_role, verbose)
                if selected_role is None:
                    console.print("[yellow]Role selection cancelled.[/yellow]")
                    continue
                save_role_selection(selected_role)
                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                display_role = selected_role if selected_role != "auto" else "auto (automatic detection)"
                console.print(
                    _display_text(f"Role set to: {display_role}", "green")
                )
                continue

            if user_goal.lower() == "/settings-api":
                try:
                    with paused_interactive_screen(interactive_screen):
                        changed_settings = configure_api_settings(config, verbose)
                except RuntimeError as error:
                    console.print(
                        _display_text(
                            "API settings not saved: "
                            f"{sanitize_display_text(str(error))}",
                            "yellow",
                        )
                    )
                    continue
                if not changed_settings:
                    console.print("[yellow]API settings unchanged.[/yellow]")
                    continue
                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                saved_settings = load_api_settings()
                for setting in API_SETTINGS:
                    if setting.key not in changed_settings:
                        continue
                    console.print(
                        _display_text(
                            f"{setting.label}: "
                            f"{format_value(setting, saved_settings[setting.key])}",
                            "green",
                        )
                    )
                if not changed_settings <= _LIVE_API_SETTING_KEYS:
                    console.print(
                        _display_text(
                            "Dynamic model loading applies at the next launch.",
                            "yellow",
                        )
                    )
                continue

            if user_goal.lower() == "/mode":
                current_mode = "manual" if agent.executor.write_approval_enabled else "accept_edits"
                with paused_interactive_screen(interactive_screen):
                    selected_mode = choose_edit_mode(current_mode, verbose)
                if selected_mode is None:
                    console.print("[yellow]Edit approval mode unchanged.[/yellow]")
                    continue
                apply_edit_mode(agent, selected_mode)
                try:
                    save_edit_mode(selected_mode)
                except RuntimeError as error:
                    console.print(
                        _display_text(
                            f"Edit approval mode not saved: {sanitize_display_text(str(error))}",
                            "yellow",
                        )
                    )
                console.print(_display_text(f"Edit approval mode set to: {selected_mode}", "green"))
                continue

            if user_goal.lower() == "/effort":
                with paused_interactive_screen(interactive_screen):
                    selected_effort = choose_effort(
                        agent.config.reasoning_effort, verbose
                    )
                if selected_effort is None:
                    console.print(
                        "[yellow]Reasoning effort unchanged.[/yellow]"
                    )
                    continue
                selected_effort = normalize_effort(selected_effort)
                apply_reasoning_effort(agent, config, selected_effort)
                try:
                    save_reasoning_effort(selected_effort)
                except RuntimeError as error:
                    console.print(
                        _display_text(
                            "Reasoning-effort preference not saved: "
                            f"{sanitize_display_text(str(error))}",
                            "yellow",
                        )
                    )
                if interactive_screen is not None:
                    interactive_screen.set_config(config)
                console.print(
                    _display_text(
                        f"Reasoning effort set to: {selected_effort}", "green"
                    )
                )
                advisory = effort_advisories(
                    config.provider, selected_effort, (config.smart_model, config.fast_model)
                )
                if advisory:
                    console.print(_display_text(advisory, "yellow"))
                continue

            if user_goal.lower() in ("/web-search-provider", "/web_search_provider", "/websearch"):
                with paused_interactive_screen(interactive_screen):
                    try:
                        chosen = choose_web_search_provider(verbose)
                    except RuntimeError as error:
                        chosen = (False, "Web search settings not saved: " + sanitize_display_text(str(error)))
                if chosen is None:
                    console.print("[yellow]Web search provider unchanged.[/yellow]")
                    continue
                saved, message = chosen
                console.print(_display_text(message, "green" if saved else "yellow"))
                continue

            validation_error = validate_user_goal(
                user_goal,
                language_hint=session_language,
                completed_turns=completed_turns,
            )
            if validation_error:
                console.print(_display_text(validation_error, "yellow"))
                restore_input_draft(interactive_screen, user_goal)
                continue

            if user_goal.lower() == "/commands":
                from kernel.protocol.slash_commands import SLASH_COMMANDS

                console.print("[bold]Available commands:[/bold]")
                for command in SLASH_COMMANDS:
                    from kernel.protocol.slash_commands import command_is_visible
                    if not command_is_visible(command.name):
                        continue
                    aliases = (
                        f" [dim](aliases: {', '.join('/' + a for a in command.aliases)})[/dim]"
                        if command.aliases
                        else ""
                    )
                    console.print(
                        f"  [cyan]/{command.name}[/cyan] — {command.description}{aliases}"
                    )
                continue

            if user_goal.lower() == "/about" or user_goal.lower() == "/info" or user_goal.lower() == "/help":
                console.print("[green]This is Kvist: open-source AI agent for Windows/Linux. [/green]")
                console.print('''[red] 
Support: 
  [green]Linux: Yes
  Windows: Yes [/green]
  [dim]macOS: best-effort, no guarantees[/dim]
                [/red]''')
                console.print("[dim]\nKvist by Davud, © 2026 [/dim]")
                console.print("[dim] Author: Davud [/dim]")
                console.print("[dim] LICENCE: MIT [/dim]")
                console.print("[dim] Repository: [blue]https://github.com/davud-d/Kvist[/blue] [/dim]")
                console.print("[dim] Release Version: 1.0 [/dim]")
                console.print("[orange]\nThank you for using Kvist [/orange]")
                continue

            if agent.is_session_closed():
                # run() answers with the closed-session reply and calls no
                # model; routing first would spend one on a closed session.
                agent.run(user_goal)
                continue

            saved_role = get_saved_role()
            # If user selected a specific role, skip role detection and use it directly
            if saved_role and saved_role != "auto":
                detected_role = saved_role
                decision = None
            else:
                try:
                    decision = agent._route_decision(user_goal)
                except KeyboardInterrupt:
                    # Routing is a provider request made on the user's behalf
                    # before the turn starts; interrupting it cancels that
                    # turn, not the session.
                    console.print(
                        _display_text(
                            request_cancelled_text(session_language),
                            "yellow",
                        )
                    )
                    # Cancelled before the action model saw the goal: nothing
                    # ran, so handing the text back is honest. Later stages
                    # have already spent tokens or touched files and must not
                    # pretend the turn never happened.
                    restore_input_draft(interactive_screen, user_goal)
                    continue
                else:
                    detected_role = decision.role
            role_colors = {"coder": "green", "reader": "yellow", "devops": "magenta", "chat": "cyan", "universal": "blue"}
            role_color = role_colors.get(detected_role, "white")
            source_tag = f" ({decision.source})" if decision else ""
            # Show "(manual)" when user has overridden automatic detection
            if saved_role and saved_role != "auto":
                source_tag = " (manual)"
            console.print(
                _display_text(
                    f"⚡ Role: {detected_role}{source_tag}",
                    role_color,
                )
            )

            turn_language = detect_request_language(user_goal, fallback=session_language)
            if interactive_screen is not None:
                interactive_screen.set_language(turn_language)
                interactive_screen.pause_handler = agent.request_pause
                interactive_screen.compact_handler = agent.request_compaction
            try:
                result = agent.run(user_goal, routed_role=detected_role)
            except KeyboardInterrupt:
                # A stop that lands before run() owns the turn: it ends, the
                # session stays open. Stops during planning, the loop or a chat
                # reply never reach here — run() reports and records them.
                console.print(_display_text(run_stopped_text(turn_language), "yellow"))
                continue
            except Exception as error:
                safe_error = sanitize_display_text(
                    str(error).strip() or type(error).__name__
                )
                console.print(
                    Text(
                        "Task failed safely: "
                        f"{safe_error}. You can retry or switch provider.",
                        style="red",
                    )
                )
                continue
            completed_turns += 1
            if verbose:
                print(f"\n[Final Answer]\n{sanitize_display_text(result)}")
            run_follow_up_turn(agent, console, interactive_screen)
    except KeyboardInterrupt:
        save_session_for_shutdown(agent)
        interrupted = True
    finally:
        try:
            release_terminal(interactive_screen, use_session_screen)
            pop_window_title()
        finally:
            # Leaving Kvist ends what its tasks still own (a paused task's server,
            # browser or helper), a terminal that is gone already or not; a checkpoint
            # stays for /resume. Test doubles of the agent have no shutdown.
            shutdown = getattr(agent, "shutdown", None)
            if shutdown is not None:
                shutdown("app_closed")
            give_back_signals()

    if restart_session is not None:
        # No goodbye: the person is not leaving. The interface is chosen again as this launch chose it.
        restart.start_again(restart.restart_argv(sys.argv[1:], args, args.frontend or "", restart_session))
    render_exit_message(agent)
    if interrupted:
        sys.exit(130)


if __name__ == "__main__":
    main()
