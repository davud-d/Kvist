# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kernel.protocol import frontends
from kernel import launcher, main
from kernel.agent.agent import LocalAgent
from kernel.agent.agent_state import AgentConfig
from kernel.protocol.event_session import EventSession
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.tests.conftest import FakeLLMClient


@pytest.fixture(autouse=True)
def _a_terminal(monkeypatch):
    # These tests drive main() in-process with scripted input in place of a terminal.
    monkeypatch.setattr(main, "_require_terminal", lambda: None)


def test_cli_parser_accepts_frontend_flag():
    args = main._build_cli_parser().parse_args(["--workspace", "x", "--frontend", "stdio"])
    assert args.frontend == "stdio"
    default = main._build_cli_parser().parse_args(["--workspace", "x"])
    assert default.frontend is None  # resolved from the saved UI preference
    assert main._build_cli_parser().parse_args(["--frontend", "tui"]).frontend == "tui"


def test_cli_parser_accepts_every_role_the_core_can_run():
    # The Node frontends pass the saved /role back as --role, so a role the
    # parser rejects would kill the core at startup.
    for role in ("auto", "coder", "reader", "devops", "chat", "universal"):
        assert main._build_cli_parser().parse_args(["--role", role]).role == role


def test_cli_parser_role_defaults_to_none_for_saved_preference_resolution():
    default = main._build_cli_parser().parse_args(["--workspace", "x"])
    assert default.role is None  # resolved from the saved /role preference in main()
    assert main._build_cli_parser().parse_args(["--role", "auto"]).role == "auto"
    assert main._build_cli_parser().parse_args(["--role", "coder"]).role == "coder"


def test_resolve_startup_role_falls_back_to_the_saved_preference_only_when_omitted(monkeypatch):
    monkeypatch.setattr(main, "get_saved_role", lambda: "coder")
    assert main.resolve_startup_role(None) == "coder"
    # An explicit --role always wins, even over a different saved role, and
    # "auto" typed explicitly (the GUI and VS Code extension always send an
    # explicit role) must pass through unchanged rather than being treated as
    # "nothing was specified".
    assert main.resolve_startup_role("reader") == "reader"
    assert main.resolve_startup_role("auto") == "auto"


def test_resolve_startup_role_defaults_to_auto_with_nothing_saved(monkeypatch):
    monkeypatch.setattr(main, "get_saved_role", lambda: None)
    assert main.resolve_startup_role(None) == "auto"


def test_resolve_startup_role_never_persists_an_explicit_override(monkeypatch):
    monkeypatch.setattr(main, "get_saved_role", lambda: "coder")
    saved = []
    monkeypatch.setattr(main, "save_role_selection", lambda *a, **k: saved.append((a, k)))
    assert main.resolve_startup_role("devops") == "devops"
    assert saved == []  # a one-run override is never written back to the saved preference


def test_main_resolves_role_from_the_saved_preference_before_launching_the_tui(monkeypatch, tmp_path):
    captured = {}

    def fake_launch_tui(args, quiet=False):
        captured["role"] = args.role
        return 0

    monkeypatch.setattr(main, "launch_tui", fake_launch_tui)
    monkeypatch.setattr(main, "get_saved_role", lambda: "devops")
    monkeypatch.setattr(main, "_DIRECT_CLI_ARGS", None)
    monkeypatch.setattr(
        main.sys,
        "argv",
        ["main.py", "--workspace", str(tmp_path), "--frontend", "tui"],
    )
    with pytest.raises(SystemExit) as excinfo:
        main.main()
    assert excinfo.value.code == 0
    assert captured["role"] == "devops"


def test_main_lets_an_explicit_role_override_the_saved_preference(monkeypatch, tmp_path):
    captured = {}

    def fake_launch_tui(args, quiet=False):
        captured["role"] = args.role
        return 0

    monkeypatch.setattr(main, "launch_tui", fake_launch_tui)
    monkeypatch.setattr(main, "get_saved_role", lambda: "devops")
    monkeypatch.setattr(main, "_DIRECT_CLI_ARGS", None)
    monkeypatch.setattr(
        main.sys,
        "argv",
        ["main.py", "--workspace", str(tmp_path), "--frontend", "tui", "--role", "reader"],
    )
    with pytest.raises(SystemExit) as excinfo:
        main.main()
    assert excinfo.value.code == 0
    assert captured["role"] == "reader"


def test_load_launcher_builtin_and_unknown():
    assert callable(frontends.load_launcher("stdio"))
    with pytest.raises(RuntimeError):
        frontends.load_launcher("definitely_not_a_frontend")


def test_make_session_injects_event_stream_ui(tmp_path, monkeypatch):
    captured = {}

    def fake_build_agent(executor, **kwargs):
        captured["ui"] = kwargs.get("ui")
        agent = LocalAgent(
            FakeLLMClient(),
            executor,
            AgentConfig(persist_logs=False, api_request_interval=0),
            ui=kwargs["ui"],
        )
        return agent, agent.config, []

    monkeypatch.setattr(main, "build_agent", fake_build_agent)

    session = frontends.make_session(str(tmp_path))

    assert isinstance(session, EventSession)
    assert isinstance(captured["ui"], EventStreamUI)


def test_cli_parser_accepts_session_lifecycle_flags():
    from kernel.main import _build_cli_parser

    parser = _build_cli_parser()
    args = parser.parse_args(
        [
            "--workspace",
            ".",
            "--session-op",
            "switch",
            "--session-name",
            "feature",
        ]
    )
    assert args.session_op == "switch"
    assert args.session_name == "feature"

    resumed = parser.parse_args(["--workspace", ".", "--frontend", "stdio", "--resume"])
    assert resumed.resume is True


def test_session_op_skips_provider_and_terminal_imports(tmp_path):
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "importtime",
            str(Path(main.__file__).with_name("__main__.py")),
            "--workspace",
            str(tmp_path),
            "--session-op",
            "status",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout.strip().splitlines()[-1])["ok"] is True
    imported = {line.rsplit("|", 1)[-1].strip() for line in completed.stderr.splitlines()}
    assert not {"openai", "prompt_toolkit", "agent", "banner"} & imported


def test_stdio_launcher_import_is_valid():
    from kernel.protocol.event_stdio import serve_stdio
    from kernel.protocol.frontends import load_launcher

    launcher = load_launcher("stdio")
    assert callable(launcher)
    assert callable(serve_stdio)


def _tui_args(**overrides):
    args = main._build_cli_parser().parse_args(["--workspace", "ws", "--frontend", "tui"])
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _core_argv(env):
    """The core's own command in ``KVIST_CORE_CMD``, whether or not the native gateway runs in front of it."""
    command = json.loads(env["KVIST_CORE_CMD"])
    return json.loads(command[3]) if command[1:3] == ["--gateway", "--core-cmd"] else command


def _make_tty(monkeypatch, entry):
    import subprocess

    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "_TUI_ENTRY", entry)
    # The command is faked below, so a machine without Node (the BSD CI images) must not change the outcome.
    monkeypatch.setattr(main, "find_node", lambda: "node")
    monkeypatch.setattr(main, "get_saved_provider_or_none", lambda: "openai")
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 7)
    return calls


def test_launch_tui_falls_back_without_a_tty(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: False)
    assert main.launch_tui(_tui_args()) is None
    assert calls == []


def test_launch_tui_falls_back_when_not_built(monkeypatch, tmp_path, capsys):
    calls = _make_tty(monkeypatch, tmp_path / "missing.js")
    assert main.launch_tui(_tui_args()) is None
    assert "npm install && npm run build" in capsys.readouterr().err
    assert main.launch_tui(_tui_args(), quiet=True) is None
    assert capsys.readouterr().err == ""
    assert calls == []


def test_launch_tui_opens_setup_when_no_provider_is_saved(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.delenv("AGENT_LLM_PROVIDER", raising=False)
    monkeypatch.setattr(main, "get_saved_provider_or_none", lambda: None)
    assert main.launch_tui(_tui_args()) == 7
    assert "--setup" in calls[-1][0]


def test_launch_tui_leaves_setup_out_once_a_provider_is_known(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    main.launch_tui(_tui_args())
    assert "--setup" not in calls[-1][0]
    main.launch_tui(_tui_args(setup=True))
    assert "--setup" in calls[-1][0]


def test_installer_opens_the_setup_screen_even_with_a_provider_saved(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.setenv("KVIST_INSTALL_SCRIPT", str(tmp_path / "install.sh"))
    assert main.launch_tui(_tui_args(installer=True)) == 7
    command, env = calls[-1]
    assert "--setup" in command
    assert env["KVIST_INSTALL_SCRIPT"] == str(tmp_path / "install.sh")


def test_find_node_prefers_the_installers_node_then_the_installed_one_then_path(monkeypatch, tmp_path):
    import shutil

    def executable(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        return str(path)

    on_path = executable(tmp_path / "path" / "node")
    monkeypatch.setattr(shutil, "which", lambda name: on_path if name == "node" else None)
    monkeypatch.delenv("KVIST_NODE", raising=False)
    assert main.find_node() == on_path

    # Node's Windows zip keeps node.exe at its root; the Unix tarballs keep it in bin/.
    installed = executable(tmp_path / "lib" / "node" / ("node.exe" if os.name == "nt" else "bin/node"))
    monkeypatch.setattr(main.sys, "frozen", True, raising=False)
    monkeypatch.setattr(main.sys, "executable", str(tmp_path / "lib" / "kvist-core"))
    assert main.find_node() == installed

    named = executable(tmp_path / "bootstrap" / "node")
    monkeypatch.setenv("KVIST_NODE", named)
    assert main.find_node() == named

    # A name that is not an executable file is ignored rather than trusted.
    monkeypatch.setenv("KVIST_NODE", str(tmp_path / "missing"))
    assert main.find_node() == installed


def test_find_node_prefers_the_node_packed_into_the_binary(monkeypatch, tmp_path):
    import shutil

    def node_at(path, mode):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(mode)
        return path

    on_path = node_at(tmp_path / "path" / "node", 0o755)
    beside = node_at(tmp_path / "lib" / "node" / ("node.exe" if os.name == "nt" else "bin/node"), 0o755)
    # The archive did not keep the executable bit; find_node restores it.
    packed = node_at(tmp_path / "unpacked" / "node" / ("node.exe" if os.name == "nt" else "node"), 0o644)
    monkeypatch.setattr(shutil, "which", lambda name: str(on_path) if name == "node" else None)
    monkeypatch.delenv("KVIST_NODE", raising=False)
    monkeypatch.setattr(main.sys, "frozen", True, raising=False)
    monkeypatch.setattr(main.sys, "executable", str(tmp_path / "lib" / "kvist-core"))
    monkeypatch.setattr(main.sys, "_MEIPASS", str(tmp_path / "unpacked"), raising=False)

    assert main.find_node() == str(packed)
    assert os.access(packed, os.X_OK)

    # No Node in the build: the installer's copy beside the binary is next.
    packed.unlink()
    assert main.find_node() == str(beside)


def test_installer_without_its_script_refuses_to_start(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("KVIST_INSTALL_SCRIPT", raising=False)
    monkeypatch.setattr(main, "_DIRECT_CLI_ARGS", None)
    monkeypatch.setattr(main.sys, "argv", ["main.py", "--workspace", str(tmp_path), "--installer"])
    with pytest.raises(SystemExit) as excinfo:
        main.main()
    assert excinfo.value.code == 2
    assert "install.sh" in capsys.readouterr().err


def test_setup_asking_for_the_classic_terminal_continues_there_unsaved(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    _make_tty(monkeypatch, entry)
    monkeypatch.setattr(subprocess, "call", lambda command, env: main._TUI_SETUP_CLASSIC_CODE)
    assert main.launch_tui(_tui_args(setup=True)) is None
    assert saved == []


def test_setup_choice_is_saved_and_the_agent_starts_without_setup(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    _make_tty(monkeypatch, entry)
    monkeypatch.delenv("AGENT_LLM_PROVIDER", raising=False)
    monkeypatch.setattr(main, "get_saved_provider_or_none", lambda: None)
    launches = []

    def finish_setup_then_quit(command, env):
        launches.append(command)
        if len(launches) == 1:
            Path(env["KVIST_SWITCH_FILE"]).write_text("claude\n", encoding="utf-8")
            # Setup has saved a provider by the time it asks for the switch.
            monkeypatch.setattr(main, "get_saved_provider_or_none", lambda: "anymodel")
            return main._TUI_SWITCH_CODE
        return 0

    monkeypatch.setattr(subprocess, "call", finish_setup_then_quit)
    assert main.launch_tui(_tui_args(setup=False)) == 0
    assert saved == ["claude"]
    assert ["--setup" in command for command in launches] == [True, False]
    assert launches[1][launches[1].index("--skin") + 1] == "claude"


def test_launch_tui_hands_node_the_core_command_and_returns_its_exit_code(monkeypatch, tmp_path):
    import json

    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    code = main.launch_tui(_tui_args(role="coder", provider="openai"))
    assert code == 7
    command, env = calls[0]
    assert command[1] == str(entry)
    assert command[command.index("--role") + 1] == "coder"
    assert command[command.index("--provider") + 1] == "openai"
    core = _core_argv(env)
    assert core[0] == main.sys.executable and core[-1].endswith("__main__.py")


def test_launch_tui_pins_the_saved_models_it_read_at_launch(monkeypatch, tmp_path):
    # A second Kvist that changes the model after this launch must not change this one's:
    # the core gets the choice on its command line instead of re-reading the config.
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.setattr(main, "get_saved_models", lambda provider: {"fast": "gpt-5.4-mini", "smart": "gpt-5.4"})
    monkeypatch.delenv("AGENT_FAST_MODEL", raising=False)
    monkeypatch.delenv("AGENT_SMART_MODEL", raising=False)
    monkeypatch.delenv("AGENT_LLM_PROVIDER", raising=False)

    main.launch_tui(_tui_args())

    command, _env = calls[0]
    assert command[command.index("--provider") + 1] == "openai"
    assert command[command.index("--fast-model") + 1] == "gpt-5.4-mini"
    assert command[command.index("--smart-model") + 1] == "gpt-5.4"


def test_tui_switch_reads_the_chosen_interface_and_hands_over(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    calls = _make_tty(monkeypatch, entry)

    def choose_classic(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("terminal\n", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_classic)
    assert main.launch_tui(_tui_args()) is None  # None = classic terminal starts
    assert saved == ["terminal"]
    assert calls == []


def test_launch_tui_passes_the_skin_of_the_chosen_frontend(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    main.launch_tui(_tui_args())
    assert calls[-1][0][calls[-1][0].index("--skin") + 1] == "ink"
    main.launch_tui(_tui_args(frontend="claude"))
    assert calls[-1][0][calls[-1][0].index("--skin") + 1] == "claude"
    assert "--fullscreen" not in calls[-1][0]
    main.launch_tui(_tui_args(frontend="claude-full"))
    assert calls[-1][0][calls[-1][0].index("--skin") + 1] == "claude"
    assert "--fullscreen" in calls[-1][0]


def test_tui_switch_between_node_interfaces_relaunches_with_the_new_skin(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    calls = _make_tty(monkeypatch, entry)
    launches = []

    def choose_claude_then_quit(command, env):
        launches.append(command)
        if len(launches) == 1:
            Path(env["KVIST_SWITCH_FILE"]).write_text("claude\n", encoding="utf-8")
            return main._TUI_SWITCH_CODE
        return 0

    monkeypatch.setattr(subprocess, "call", choose_claude_then_quit)
    assert main.launch_tui(_tui_args()) == 0
    assert saved == ["claude"]
    assert [command[command.index("--skin") + 1] for command in launches] == ["ink", "claude"]
    assert calls == []


def test_installer_switch_starts_the_agent_instead_of_reopening_setup(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    monkeypatch.setenv("KVIST_INSTALL_SCRIPT", str(tmp_path / "install.sh"))
    _make_tty(monkeypatch, entry)
    launches = []

    def choose_claude_then_quit(command, env):
        launches.append(command)
        if len(launches) == 1:
            Path(env["KVIST_SWITCH_FILE"]).write_text("claude\n", encoding="utf-8")
            return main._TUI_SWITCH_CODE
        return 0

    monkeypatch.setattr(subprocess, "call", choose_claude_then_quit)
    assert main.launch_tui(_tui_args(installer=True)) == 0
    assert "--setup" in launches[0]
    assert "--setup" not in launches[1]


@pytest.mark.parametrize(
    ("raw", "current", "expected"),
    [
        ("/tui", "terminal", "tui"),
        ("/tui", "tui", "terminal"),
        ("/tui", "claude", "terminal"),
        ("/tui on", "terminal", "tui"),
        ("/tui <claude>", "terminal", "claude"),
        ("/tui off", "claude", "terminal"),
        ("/tui glass", "terminal", "glass"),
        ("/tui voice", "terminal", "voice"),
        ("/tui opencode", "terminal", "opencode"),
        ("/tui codex", "terminal", "codex"),
        ("/tui codex-full", "terminal", "codex-full"),
        ("/tui space", "terminal", "space"),
        ("/tui", "opencode", "tui"),
        ("/tui", "voice", "tui"),
        ("/tui", "glass", "tui"),
        ("/tui hologram", "terminal", None),
        ("/tui on off", "terminal", None),
    ],
)
def test_classic_tui_command_picks_the_frontend_to_save(raw, current, expected):
    assert main.parse_tui_choice(raw, current) == expected


def test_tui_switch_without_a_usable_choice_still_falls_back(monkeypatch, tmp_path, capsys):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    _make_tty(monkeypatch, entry)
    monkeypatch.setattr(subprocess, "call", lambda command, env: main._TUI_SWITCH_CODE)
    assert main.launch_tui(_tui_args()) is None  # no file written

    def choose_unknown(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("hologram", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_unknown)
    assert main.launch_tui(_tui_args()) is None
    assert "Unknown interface" in capsys.readouterr().err


def test_launch_tui_says_what_is_missing_in_a_packaged_build(monkeypatch, tmp_path, capsys):
    calls = _make_tty(monkeypatch, tmp_path / "missing.mjs")
    monkeypatch.setattr(main.sys, "frozen", True, raising=False)
    assert main.launch_tui(_tui_args()) is None
    err = capsys.readouterr().err
    # A packaged build cannot be fixed with npm; it has to be rebuilt.
    assert "made without it" in err and "npm install" not in err
    assert calls == []


def test_launch_tui_needs_node_on_path(monkeypatch, tmp_path, capsys):
    entry = tmp_path / "kvist-tui.mjs"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.setattr(main, "find_node", lambda: None)
    assert main.launch_tui(_tui_args()) is None
    assert "Node.js 22" in capsys.readouterr().err
    assert calls == []


def test_the_ui_bundle_is_looked_up_under_the_packaged_data_dir(monkeypatch, tmp_path):
    import importlib

    monkeypatch.setattr(main.sys, "_MEIPASS", str(tmp_path), raising=False)
    try:
        # The data folder is worked out in kernel.launcher, which main takes it from.
        importlib.reload(launcher)
        reloaded = importlib.reload(main)
        assert reloaded._TUI_ENTRY == tmp_path / "frontends" / "tui" / "ink" / "dist-ui" / "kvist-tui.mjs"
    finally:
        monkeypatch.delattr(main.sys, "_MEIPASS", raising=False)
        importlib.reload(launcher)
        importlib.reload(main)


@pytest.mark.parametrize("resume", [True, "chat-requested"])
def test_launch_tui_forwards_resume(monkeypatch, tmp_path, resume):
    entry = tmp_path / "ui.mjs"
    entry.touch()
    calls = _make_tty(monkeypatch, entry)
    main.launch_tui(_tui_args(resume=resume))
    command = calls[0][0]
    assert command[command.index("--resume") + 1] == ("" if resume is True else resume)


def test_setup_folder_choice_becomes_the_workspace(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    chosen = tmp_path / "project"
    chosen.mkdir()
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    _make_tty(monkeypatch, entry)
    launches = []

    def finish_setup_in_a_folder(command, env):
        launches.append(command)
        if len(launches) == 1:
            Path(env["KVIST_SWITCH_FILE"]).write_text(f"claude\n{chosen}\n", encoding="utf-8")
            return main._TUI_SWITCH_CODE
        return 0

    monkeypatch.setattr(subprocess, "call", finish_setup_in_a_folder)
    assert main.launch_tui(_tui_args(setup=True)) == 0
    # The interface keeps its case-folded name and the folder keeps its own spelling.
    assert saved == ["claude"]
    assert launches[1][launches[1].index("--workspace") + 1] == str(chosen)


def test_setup_folder_that_is_gone_is_ignored(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    _make_tty(monkeypatch, entry)
    launches = []

    def choose(command, env):
        launches.append(command)
        if len(launches) == 1:
            Path(env["KVIST_SWITCH_FILE"]).write_text(f"claude\n{tmp_path / 'deleted'}\n", encoding="utf-8")
            return main._TUI_SWITCH_CODE
        return 0

    monkeypatch.setattr(subprocess, "call", choose)
    main.launch_tui(_tui_args(setup=True))
    assert launches[1][launches[1].index("--workspace") + 1] == "ws"


def test_classic_handover_keeps_the_chosen_folder(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    chosen = tmp_path / "project"
    chosen.mkdir()
    _make_tty(monkeypatch, entry)

    def classic(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text(f"\n{chosen}\n", encoding="utf-8")
        return main._TUI_SETUP_CLASSIC_CODE

    monkeypatch.setattr(subprocess, "call", classic)
    args = _tui_args(setup=True)
    assert main.launch_tui(args) is None
    assert args.workspace == str(chosen)


def test_provider_only_setup_resolves_no_workspace_and_asks_for_no_interface(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: pytest.fail("a workspace was resolved"))
    assert main.launch_tui(_tui_args(workspace=None), provider_only=True) == 7
    command = calls[-1][0]
    assert "--setup" in command and "--setup-provider-only" in command


def _acp_args():
    return main._build_cli_parser().parse_args(["--acp", "--login"])


def _fake_login(monkeypatch, result):
    import types

    monkeypatch.setitem(sys.modules, "acp_frontend", types.SimpleNamespace(run_login=lambda: result))


def test_acp_login_uses_the_plain_prompts_when_the_setup_screen_cannot_run(monkeypatch):
    _fake_login(monkeypatch, 5)
    monkeypatch.setattr(main, "launch_tui", lambda args, **kwargs: None)
    assert main._acp_login(_acp_args()) == 5


def test_acp_login_reports_what_the_setup_screen_did(monkeypatch, capsys):
    _fake_login(monkeypatch, 5)
    monkeypatch.setattr(main, "get_saved_provider_or_none", lambda: "deepseek")
    monkeypatch.setattr(main, "launch_tui", lambda args, **kwargs: main._TUI_SETUP_DONE_CODE)
    assert main._acp_login(_acp_args()) == 0
    assert "Provider saved: deepseek" in capsys.readouterr().err
    monkeypatch.setattr(main, "launch_tui", lambda args, **kwargs: 0)
    assert main._acp_login(_acp_args()) == 1
    assert "nothing was changed" in capsys.readouterr().err
    monkeypatch.setattr(main, "launch_tui", lambda args, **kwargs: 3)
    assert main._acp_login(_acp_args()) == 3


kitty_terminals_only = pytest.mark.skipif(
    os.name == "nt",
    reason="Glass and Voice need kitty graphics, which no Windows terminal has: the launcher refuses there "
    "before the build lookup, the --check and the run (test_glass_and_voice_refuse_windows_terminals)",
)


def _glass(monkeypatch, tmp_path, check_code=0, check_err=""):
    """A fake kvist-glass: ``--check`` answers with ``check_code``; the run is recorded."""
    glass = tmp_path / "kvist-glass"
    glass.write_text("")
    glass.chmod(0o755)
    monkeypatch.setenv("KVIST_GLASS", str(glass))
    # The fallback to Space is its own test; here a refusal leads to the Ink UI.
    monkeypatch.setattr(main, "find_space", lambda: None)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    def check(command, stderr, text):
        # The terminal check must see the real terminal: only stderr is captured.
        assert command[-1] == "--check" and stderr == subprocess.PIPE
        return subprocess.CompletedProcess(command, check_code, None, check_err)

    monkeypatch.setattr(subprocess, "run", check)
    return glass


@kitty_terminals_only
def test_glass_runs_with_this_program_as_its_core(monkeypatch, tmp_path):
    glass = _glass(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_glass(_tui_args(frontend="glass")) == 0

    command, env = calls[0]
    assert command == [str(glass), "--workspace", "ws"]
    assert _core_argv(env)[-1].endswith("__main__.py")
    assert "KVIST_SWITCH_FILE" in env


@kitty_terminals_only
def test_glass_on_a_terminal_it_refuses_falls_back_with_the_reason(monkeypatch, tmp_path, capsys):
    _glass(monkeypatch, tmp_path, check_code=3, check_err="no kitty graphics here")
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))

    assert main.launch_glass(_tui_args(frontend="glass")) is None
    assert "no kitty graphics here" in capsys.readouterr().err


@kitty_terminals_only
def test_glass_without_a_build_falls_back(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KVIST_GLASS", str(tmp_path / "missing"))
    monkeypatch.setattr(main, "_GLASS_BUILD", tmp_path / "missing")
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)

    assert main.launch_glass(_tui_args(frontend="glass")) is None
    assert "cargo build --release" in capsys.readouterr().err


@kitty_terminals_only
def test_tui_inside_glass_starts_the_chosen_interface(monkeypatch, tmp_path):
    _glass(monkeypatch, tmp_path)
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")

    def choose_ink(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("tui\n", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_ink)

    assert main.launch_glass(_tui_args(frontend="glass")) == "launched tui"
    assert saved == ["tui"]


def _voice(monkeypatch, tmp_path, check_code=0, check_err=""):
    screen = tmp_path / "kvist-voice-screen"
    screen.write_text("")
    screen.chmod(0o755)
    monkeypatch.setenv("KVIST_VOICE_SCREEN", str(screen))
    monkeypatch.setattr(main, "_VOICE_DIR", tmp_path / "no-launcher")
    monkeypatch.setattr(main, "find_space", lambda: None)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, check_code, None, check_err)
    )
    return screen


@kitty_terminals_only
def test_voice_runs_the_screen_with_this_program_as_its_core(monkeypatch, tmp_path):
    screen = _voice(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_voice(_tui_args(frontend="voice")) == 0

    command, env = calls[0]
    assert command == [str(screen), "--workspace", "ws"]
    assert _core_argv(env)[-1].endswith("__main__.py")
    assert "KVIST_SWITCH_FILE" in env


@kitty_terminals_only
def test_tui_inside_voice_starts_the_chosen_interface(monkeypatch, tmp_path):
    _voice(monkeypatch, tmp_path)
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")

    def choose_ink(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("tui\n", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_ink)

    assert main.launch_voice(_tui_args(frontend="voice")) == "launched tui"
    assert saved == ["tui"]


@kitty_terminals_only
def test_voice_starts_through_its_launcher_when_it_ships_beside_the_screen(monkeypatch, tmp_path):
    screen = _voice(monkeypatch, tmp_path)
    folder = tmp_path / "voice"
    folder.mkdir()
    launcher = folder / "kvist-voice"
    launcher.write_text("")
    launcher.chmod(0o755)
    monkeypatch.setattr(main, "_VOICE_DIR", folder)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_voice(_tui_args(frontend="voice")) == 0

    command, env = calls[0]
    assert command[0] == str(launcher)
    assert env["KVIST_VOICE_SCREEN"] == str(screen)


@kitty_terminals_only
def test_voice_on_a_terminal_it_refuses_falls_back_with_the_reason(monkeypatch, tmp_path, capsys):
    _voice(monkeypatch, tmp_path, check_code=3, check_err="no kitty graphics here")
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))

    assert main.launch_voice(_tui_args(frontend="voice")) is None
    assert "no kitty graphics here" in capsys.readouterr().err


@kitty_terminals_only
def test_voice_without_a_build_falls_back(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KVIST_VOICE_SCREEN", str(tmp_path / "missing"))
    monkeypatch.setattr(main, "_VOICE_SCREEN_BUILD", tmp_path / "missing")
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)

    assert main.launch_voice(_tui_args(frontend="voice")) is None
    assert "frontends/voice/screen" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("frontend", "launch", "name"), [("glass", "launch_glass", "Classic"), ("voice", "launch_voice", "Voice")]
)
def test_glass_and_voice_refuse_windows_terminals(monkeypatch, tmp_path, capsys, frontend, launch, name):
    _glass(monkeypatch, tmp_path)
    _voice(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("must not ask the terminal"))
    monkeypatch.setattr(subprocess, "call", lambda *args, **kwargs: pytest.fail("must not start"))

    # os.name is global (pathlib reads it too), so it is Windows only for the call itself.
    with monkeypatch.context() as windows:
        windows.setattr(main.os, "name", "nt")
        result = getattr(main, launch)(_tui_args(frontend=frontend))

    assert result is None
    assert capsys.readouterr().err == "it needs kitty graphics, which Windows terminals do not have.\nUsing the Ink UI.\n"


@kitty_terminals_only
@pytest.mark.parametrize(
    ("frontend", "launch", "name"), [("glass", "launch_glass", "Classic"), ("voice", "launch_voice", "Voice")]
)
def test_a_terminal_too_plain_for_glass_or_voice_gets_space_after_a_pause(monkeypatch, tmp_path, capsys, frontend, launch, name):
    _glass(monkeypatch, tmp_path, check_code=3, check_err="no kitty graphics here")
    _voice(monkeypatch, tmp_path, check_code=3, check_err="no kitty graphics here")
    monkeypatch.setattr(main, "find_space", lambda: "/opt/kvist-space")
    waited = []
    monkeypatch.setattr("time.sleep", waited.append)
    monkeypatch.setattr(main, "launch_space", lambda args: 5)
    monkeypatch.setattr(subprocess, "call", lambda *a, **kw: pytest.fail(f"{name} must not start"))

    assert getattr(main, launch)(_tui_args(frontend=frontend)) == 5

    said = capsys.readouterr().err
    assert said.startswith(f"Sorry, {name} can't run in this terminal.\nno kitty graphics here\n")
    assert "Space will open in 3 seconds" in said and "Ctrl+C to cancel" in said
    assert waited == [main._FALLBACK_SECONDS]



def test_tui_switch_to_voice_starts_it(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    monkeypatch.setattr(main, "launch_voice", lambda args: 7)
    switch = tmp_path / "frontend"
    switch.write_text("voice\n", encoding="utf-8")

    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == 7


def test_force_glass_skips_checks_and_propagates_exit(monkeypatch, tmp_path):
    glass = _glass(monkeypatch, tmp_path)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("must not probe"))
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append(command) or 3)
    args = _tui_args(frontend="glass")
    args.force_glass = True
    assert main.launch_glass(args) == 3
    assert calls == [[str(glass), "--workspace", "ws", "--force"]]


def test_force_glass_missing_binary_is_error(monkeypatch):
    monkeypatch.setattr(main, "find_glass", lambda: None)
    args = _tui_args(frontend="glass")
    args.force_glass = True
    assert main.launch_glass(args) == 1


def test_force_glass_cli_flag():
    assert main._build_cli_parser().parse_args(["--force-glass"]).force_glass


def _opencode(monkeypatch, tmp_path, *, packages=True, entry=True):
    """A folder that looks like frontends/tui/opencode, and a `bun` the launcher finds."""
    folder = tmp_path / "opencode"
    (folder / "src").mkdir(parents=True)
    if entry:
        (folder / "src" / "main.ts").write_text("")
    if packages:
        (folder / "node_modules" / "@opentui").mkdir(parents=True)
    bun = tmp_path / "bun"
    bun.write_text("")
    bun.chmod(0o755)
    monkeypatch.setenv("KVIST_BUN", str(bun))
    monkeypatch.setattr(main, "_OPENCODE_DIR", folder)
    monkeypatch.setattr(main, "_OPENCODE_ENTRY", folder / "src" / "main.ts")
    # A compiled build in the checkout would win over Bun on the sources.
    monkeypatch.setattr(main, "_OPENCODE_BUILD", folder / "dist" / "kvist-opencode")
    monkeypatch.delenv("KVIST_OPENCODE", raising=False)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    return bun, folder


def test_opencode_runs_bun_with_this_program_as_its_core(monkeypatch, tmp_path):
    bun, folder = _opencode(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_opencode(
        _tui_args(frontend="opencode", role="coder", provider="openai", fast_model="f", smart_model="s")
    ) == 0

    command, env = calls[0]
    assert command[:3] == [str(bun), str(folder / "src" / "main.ts"), "--workspace"]
    assert command[3:] == ["ws", "--role", "coder", "--approval-mode", "ask",
                          "--provider", "openai", "--fast-model", "f", "--smart-model", "s"]
    assert _core_argv(env)[-1].endswith("__main__.py")
    assert "KVIST_SWITCH_FILE" in env
    assert env["KVIST_COMMAND_FRONTEND"] == "ink"


def test_opencode_without_bun_falls_back_with_the_reason(monkeypatch, tmp_path, capsys):
    _opencode(monkeypatch, tmp_path)
    monkeypatch.setenv("KVIST_BUN", str(tmp_path / "missing"))
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(main.Path, "home", classmethod(lambda cls: tmp_path / "nobody"))
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))

    assert main.launch_opencode(_tui_args(frontend="opencode")) is None
    assert "needs Bun" in capsys.readouterr().err


def test_opencode_without_packages_says_how_to_install_them(monkeypatch, tmp_path, capsys):
    _opencode(monkeypatch, tmp_path, packages=False)
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))

    assert main.launch_opencode(_tui_args(frontend="opencode")) is None
    assert "bun install" in capsys.readouterr().err


def test_opencode_without_a_tty_falls_back(monkeypatch, tmp_path):
    _opencode(monkeypatch, tmp_path)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))

    assert main.launch_opencode(_tui_args(frontend="opencode")) is None


def test_tui_inside_opencode_starts_the_chosen_interface(monkeypatch, tmp_path):
    _opencode(monkeypatch, tmp_path)
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")

    def choose_ink(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("tui\n", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_ink)

    assert main.launch_opencode(_tui_args(frontend="opencode")) == "launched tui"
    assert saved == ["tui"]


def test_tui_switch_to_opencode_starts_it_and_falls_back_to_ink_when_it_cannot(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    switch = tmp_path / "frontend"
    switch.write_text("opencode\n", encoding="utf-8")
    monkeypatch.setattr(main, "launch_opencode", lambda args: 7)
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == 7

    monkeypatch.setattr(main, "launch_opencode", lambda args: None)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == "launched tui"


def _codex(monkeypatch, tmp_path):
    program = tmp_path / "kvist-codex"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("KVIST_CODEX", str(program))
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    return program


@pytest.mark.parametrize(("frontend", "mode"), [("codex", "--inline"), ("codex-full", "--full")])
def test_codex_runs_in_its_mode_with_this_program_as_its_core(monkeypatch, tmp_path, frontend, mode):
    program = _codex(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_codex(_tui_args(frontend=frontend), frontend) == 0

    command, env = calls[0]
    assert command == [str(program), mode, "--workspace", "ws"]
    assert _core_argv(env)[-1].endswith("__main__.py")
    assert "KVIST_SWITCH_FILE" in env


def test_codex_without_a_build_or_a_tty_falls_back(monkeypatch, tmp_path, capsys):
    _codex(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: False)
    assert main.launch_codex(_tui_args(frontend="codex"), "codex") is None

    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("KVIST_CODEX", str(tmp_path / "missing"))
    monkeypatch.setattr(main, "_CODEX_BUILD", tmp_path / "missing")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert main.launch_codex(_tui_args(frontend="codex"), "codex") is None
    assert "cargo build --release" in capsys.readouterr().err


def test_tui_inside_codex_starts_the_chosen_interface(monkeypatch, tmp_path):
    _codex(monkeypatch, tmp_path)
    saved = []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")

    def choose_ink(command, env):
        Path(env["KVIST_SWITCH_FILE"]).write_text("tui\n", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    monkeypatch.setattr(subprocess, "call", choose_ink)

    assert main.launch_codex(_tui_args(frontend="codex"), "codex") == "launched tui"
    assert saved == ["tui"]


def test_tui_switch_to_codex_starts_the_chosen_mode_and_falls_back_to_ink_when_it_cannot(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    switch = tmp_path / "frontend"
    switch.write_text("codex-full\n", encoding="utf-8")
    started = []
    monkeypatch.setattr(main, "launch_codex", lambda args, frontend: started.append(frontend) or 7)
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == 7
    assert started == ["codex-full"]

    monkeypatch.setattr(main, "launch_codex", lambda args, frontend: None)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == "launched tui"


def _space(monkeypatch, tmp_path):
    program = tmp_path / "kvist-space"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("KVIST_SPACE", str(program))
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main, "resolve_workspace_path", lambda raw: raw)
    return program


def test_space_runs_with_this_program_as_its_core(monkeypatch, tmp_path):
    program = _space(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)

    assert main.launch_space(_tui_args(frontend="space")) == 0

    command, env = calls[0]
    assert command == [str(program), "--workspace", "ws"]
    assert _core_argv(env)[-1].endswith("__main__.py")
    assert "KVIST_SWITCH_FILE" in env


def test_space_without_a_build_falls_back_and_says_why(monkeypatch, tmp_path, capsys):
    _space(monkeypatch, tmp_path)
    monkeypatch.setattr(subprocess, "call", lambda command, env: pytest.fail("must not start"))
    monkeypatch.setenv("KVIST_SPACE", str(tmp_path / "missing"))
    monkeypatch.setattr(launcher, "SPACE_BUILD", tmp_path / "missing")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert main.launch_space(_tui_args(frontend="space")) is None
    assert "frontends/tui/space" in capsys.readouterr().err


def test_tui_switch_to_space_starts_it_and_falls_back_to_ink_when_it_cannot(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "save_frontend", lambda value: None)
    switch = tmp_path / "frontend"
    switch.write_text("space\n", encoding="utf-8")
    monkeypatch.setattr(main, "launch_space", lambda args: 7)
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == 7

    monkeypatch.setattr(main, "launch_space", lambda args: None)
    monkeypatch.setattr(main, "launch_tui", lambda args: f"launched {args.frontend}")
    assert main._switch_frontend(switch, _tui_args(frontend="tui")) == "launched tui"


@pytest.mark.parametrize("interface", [
    "ink", *(pytest.param(name, marks=pytest.mark.skipif(os.name == "nt", reason="Windows has no kitty graphics"))
             for name in ("glass", "voice")), "opencode", "codex", "space",
])
def test_every_local_stdio_multi_interface_gets_its_core_behind_the_gateway(monkeypatch, tmp_path, interface):
    program = tmp_path / "kvist-session"
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("KVIST_SESSION_BIN", str(program))
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)
    if interface == "ink":
        entry = tmp_path / "cli.js"
        entry.write_text("")
        _make_tty(monkeypatch, entry)
        monkeypatch.setattr(subprocess, "call", lambda command, env: calls.append((command, env)) or 0)
        launch = main.launch_tui
    elif interface == "glass":
        _glass(monkeypatch, tmp_path)
        launch = main.launch_glass
    elif interface == "voice":
        _voice(monkeypatch, tmp_path)
        launch = main.launch_voice
    elif interface == "opencode":
        _opencode(monkeypatch, tmp_path)
        launch = main.launch_opencode
    elif interface == "codex":
        _codex(monkeypatch, tmp_path)
        launch = lambda args: main.launch_codex(args, "codex")
    else:
        _space(monkeypatch, tmp_path)
        launch = main.launch_space

    assert launch(_tui_args(frontend=interface)) == 0

    command, env = calls[-1]
    wrapped = json.loads(env["KVIST_CORE_CMD"])
    assert wrapped[:3] == [str(program), "--gateway", "--core-cmd"]
    assert json.loads(wrapped[3])[-1].endswith("__main__.py")
    assert json.loads(env["KVIST_SESSION_CMD"]) == [str(program)]
    # A server's sessions are the server's: no gateway there, whatever the interface.
    calls.clear()
    assert launch(_tui_args(frontend=interface, remote="user@host", remote_workspace="/srv")) == 0
    assert json.loads(calls[-1][1]["KVIST_CORE_CMD"])[1:3] != ["--gateway", "--core-cmd"]
