# -*- coding: utf-8 -*-
"""``/restart``: the command's answer, the command line of the next launch, and the launcher acting on it."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import kernel.main as main
from kernel import restart
from kernel.ssh.local_commands import LocalCommands
from kernel.tests.test_frontends import _make_tty, _tui_args
from kernel.tests.test_ssh_local_commands import Frontend


def _args(*argv: str):
    return main._build_cli_parser().parse_args(list(argv))


def test_the_command_answers_with_the_session_to_come_back_to(monkeypatch):
    monkeypatch.setattr(restart, "in_process", False)
    monkeypatch.setenv(restart.SWITCH_FILE_ENV, "/tmp/switch")

    ok, text, effects = restart.restart_outcome("chat-7", False)

    assert ok and text == "Restarting…"
    assert effects == {"restart": {"switch": "@restart\tchat-7"}}
    assert restart.session_of(effects["restart"]["switch"]) == "chat-7"


def test_an_interface_nothing_can_start_again_is_told_to_reopen(monkeypatch):
    monkeypatch.setattr(restart, "in_process", False)
    monkeypatch.delenv(restart.SWITCH_FILE_ENV, raising=False)

    ok, text, effects = restart.restart_outcome("chat-7", True)

    assert not ok and effects == {} and "закрой" in text
    assert "/restart" not in restart.restart_hint(False)


def test_only_a_restart_line_names_a_session():
    assert restart.session_of("@restart\t") == ""
    assert restart.session_of("@local") is None
    assert restart.session_of("@machine\twork\t/srv\tchat-1") is None
    assert restart.session_of("") is None


def test_the_next_launch_keeps_the_flags_and_names_what_changed_since():
    argv = ["--workspace", "/old", "--resume", "chat-1", "--approval-mode", "ask", "--setup", "--machines"]
    args = _args("--workspace", "/now")

    command = restart.restart_argv(argv, args, "space", "chat-7")

    assert command == [
        "--workspace", "/old", "--approval-mode", "ask",
        "--frontend", "space", "--workspace", "/now", "--local", "--open-session", "chat-7",
    ]
    again = _args(*command)
    assert (again.workspace, again.frontend, again.open_session, again.resume) == ("/now", "space", "chat-7", False)
    assert again.local and not again.setup and not again.machines


def test_a_bare_resume_takes_no_value_with_it_and_an_empty_session_starts_fresh():
    command = restart.restart_argv(["--resume", "--verbose", "--resume=chat-1"], _args(), "", "")
    assert command == ["--verbose", "--local"]


def test_a_session_on_a_saved_machine_comes_back_on_that_machine():
    args = _args("--workspace", "/w")
    args.remote, args.machine, args.remote_workspace, args.remote_key = "me@box", "work", "/srv/app", None

    command = restart.restart_argv(["--local"], args, "tui", "chat-7")

    assert command == ["--frontend", "tui", "--workspace", "/w", "--machine", "work", "--remote-workspace", "/srv/app", "--open-session", "chat-7"]


def test_a_server_named_by_hand_is_named_again_with_its_key():
    args = _args()
    args.remote, args.machine, args.remote_workspace, args.remote_key = "me@box", None, "/srv/app", "/keys/id"

    assert restart.restart_argv([], args, "tui", "") == [
        "--frontend", "tui", "--remote", "me@box", "--remote-workspace", "/srv/app", "--remote-key", "/keys/id",
    ]


def test_forced_glass_stays_forced_only_while_glass_is_the_interface():
    assert "--force-glass" in restart.restart_argv(["--force-glass"], _args(), "glass", "")
    assert "--force-glass" not in restart.restart_argv(["--force-glass"], _args(), "tui", "")


def test_a_checkout_starts_its_own_entry_point_again(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    interpreter, entry = restart.installed_command()
    assert interpreter == sys.executable and Path(entry) == Path(restart.__file__).with_name("__main__.py")


def test_an_unpacked_build_starts_the_newest_one_beside_it(monkeypatch, tmp_path):
    old, new = tmp_path / "unpacked-old", tmp_path / "unpacked-new"
    for folder in (old, new):
        (folder / "_internal").mkdir(parents=True)
        (folder / "kvist-core").write_text("")
    (tmp_path / "unpacked").symlink_to(new.name)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(old / "kvist-core"))

    assert restart.installed_command() == [str(tmp_path / "unpacked" / "kvist-core")]


def test_the_installed_single_file_is_started_by_its_own_path(monkeypatch, tmp_path):
    program = tmp_path / "kvist-core"
    program.write_text("")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(program))

    assert restart.installed_command() == [str(program)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows runs the new program as a child")
def test_starting_again_replaces_the_process_with_files_of_its_own(monkeypatch):
    seen = {}

    def execve(program, command, env):
        seen.update(program=program, command=command, env=env)
        raise SystemExit(0)

    monkeypatch.setattr(restart, "installed_command", lambda: ["/lib/kvist-core"])
    monkeypatch.setattr(restart.os, "execve", execve)

    with pytest.raises(SystemExit):
        restart.start_again(["--frontend", "tui"])

    assert seen["program"] == "/lib/kvist-core" and seen["command"] == ["/lib/kvist-core", "--frontend", "tui"]
    # Without it a one-file build reuses the files this (old) process unpacked.
    assert seen["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_the_launcher_starts_kvist_again_instead_of_switching(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    _make_tty(monkeypatch, entry)
    saved, started, scratch = [], [], []
    monkeypatch.setattr(main, "save_frontend", saved.append)
    monkeypatch.setattr(main.sys, "argv", ["kvist-core", "--workspace", "ws", "--frontend", "tui"])

    def ask_for_restart(command, env):
        scratch.append(Path(env["KVIST_SWITCH_FILE"]).parent)
        Path(env["KVIST_SWITCH_FILE"]).write_text("claude\n\n@restart\tchat-7", encoding="utf-8")
        return main._TUI_SWITCH_CODE

    def start_again(argv):
        started.append(argv)
        raise SystemExit(0)

    monkeypatch.setattr(subprocess, "call", ask_for_restart)
    monkeypatch.setattr(restart, "start_again", start_again)

    with pytest.raises(SystemExit):
        main.launch_tui(_tui_args())

    assert started == [[
        "--workspace", "ws", "--frontend", "tui",
        "--frontend", "claude", "--workspace", "ws", "--local", "--open-session", "chat-7",
    ]]
    assert saved == [], "a restart is not a choice of interface"
    assert not scratch[0].exists()


def test_the_session_to_open_goes_to_the_first_interface_only(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    args = _tui_args(open_session="chat-7")

    main.launch_tui(args)
    main.launch_tui(args)

    first, second = (command for command, _env in calls)
    assert first[first.index("--session") + 1] == "chat-7"
    assert "--session" not in second


def test_a_core_on_a_server_is_told_by_its_proxy_not_by_the_interface(monkeypatch, tmp_path):
    entry = tmp_path / "cli.js"
    entry.write_text("")
    calls = _make_tty(monkeypatch, entry)
    args = _tui_args(open_session="chat-7", remote="me@box", remote_workspace="/srv/app", machine=None, remote_key=None)

    assert main._take_session_args(args) == []
    assert args.open_session == "chat-7"
    assert calls == []


def test_local_keeps_the_session_a_restart_named():
    from kernel.ssh.entry import resolve_machine

    args = _args("--local", "--open-session", "chat-7")
    resolve_machine(args)
    assert args.open_session == "chat-7" and not args.remote


def test_the_proxy_answers_restart_with_the_session_on_screen(monkeypatch):
    monkeypatch.setenv(restart.SWITCH_FILE_ENV, "/tmp/switch")
    frontend = Frontend()
    local = LocalCommands(frontend.write, lambda: "chat-7")

    assert local.take({"type": "command", "name": "restart", "args": []}) is True
    result = frontend.wait_for("command_result")

    assert result["name"] == "restart" and result["ok"] is True
    assert result["effects"] == {"restart": {"switch": "@restart\tchat-7"}}
