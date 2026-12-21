# -*- coding: utf-8 -*-
"""Programs Kvist starts on the host itself are not taken from a folder a sandboxed command can write."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from kernel.agent import feedback
from kernel.bestof import worktrees
from kernel.config import bug_report
from kernel.context import system_context
from kernel.plugins import service_connect
from kernel.sandbox import approvals, git_guard, host_programs, terminal_env, terminal_git
from kernel.session import native
from kernel.tests.conftest import requires_posix
from kernel.vision import image_input, media

pytestmark = requires_posix

_NAMES = (
    "git", "node", "npm", "gh", "ffmpeg", "ffprobe", "notify-send", "dbus-send", "xclip", "wl-paste",
    "kvist-session", "python3",
)


def _program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A workspace whose activated venv holds every program, ahead of a folder outside that does too."""
    workspace = tmp_path / "ws"
    venv_bin = workspace / ".venv" / "bin"
    outside = tmp_path / "bin"
    for name in _NAMES:
        _program(venv_bin / name)
        _program(outside / name)
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv_bin), str(outside)]))
    monkeypatch.delenv(native.SESSION_BIN_ENV, raising=False)
    monkeypatch.setattr(host_programs, "_workspaces", set())
    host_programs.protect_workspace(workspace)
    return workspace, outside


def test_a_workspace_program_is_passed_over(planted):
    _workspace, outside = planted
    assert host_programs.host_program("git") == str(outside / "git")


def test_links_do_not_lead_back_into_the_workspace(planted, tmp_path, monkeypatch):
    workspace, outside = planted
    linked_file = tmp_path / "links"
    linked_file.mkdir()
    (linked_file / "git").symlink_to(workspace / ".venv" / "bin" / "git")
    linked_folder = tmp_path / "linked-bin"
    linked_folder.symlink_to(workspace / ".venv" / "bin")
    inner = workspace / "out"
    inner.symlink_to(outside)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [linked_file, linked_folder, inner, ".", outside])))

    assert host_programs.host_program("git") == str(outside / "git")
    assert host_programs.host_search_path().split(os.pathsep) == [str(linked_file), str(outside)]


def test_without_a_known_workspace_the_current_folder_counts(planted, monkeypatch):
    workspace, outside = planted
    monkeypatch.setattr(host_programs, "_workspaces", set())
    monkeypatch.chdir(workspace)
    assert host_programs.host_program("git") == str(outside / "git")


def test_a_workspace_that_holds_the_home_folder_is_not_filtered(planted, monkeypatch):
    workspace, _outside = planted
    monkeypatch.setattr(host_programs, "user_home", lambda: workspace / "home")
    assert host_programs.host_program("git") == str(workspace / ".venv" / "bin" / "git")


class _Spawned(Exception):
    pass


def _spawned(monkeypatch, call) -> tuple[list[str], dict | None]:
    seen: list = []

    def record(argv, *args, **kwargs):
        seen.append((list(argv), kwargs.get("env")))
        raise _Spawned

    monkeypatch.setattr(subprocess, "run", record)
    monkeypatch.setattr(subprocess, "Popen", record)
    monkeypatch.setattr(terminal_git, "_PARSER_SPAWN", record)
    with pytest.raises(_Spawned):
        call()
    return seen[0]


class _ImmediateTimer:
    def __init__(self, _delay, function):
        self.function = function

    def start(self):
        self.function()


def _remind(monkeypatch):
    monkeypatch.setattr(approvals.threading, "Timer", _ImmediateTimer)
    approvals.start_approval_reminder()


def _clipboard(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    image_input.clipboard_image()


@pytest.mark.parametrize("name, call", [
    ("git", lambda ws, mp: terminal_git.git_config_keys("")),
    ("git", lambda ws, mp: git_guard._fsmonitor_runs_program("")),
    ("git", lambda ws, mp: system_context._git_exclude_file(ws)),
    ("git", lambda ws, mp: worktrees._git(ws, "rev-parse")),
    ("git", lambda ws, mp: terminal_env.git_identity_env(["git", "commit"], ws, ws)),
    ("node", lambda ws, mp: bug_report._node_version()),
    ("gh", lambda ws, mp: feedback._create_with_gh("t", "b")),
    ("ffmpeg", lambda ws, mp: media._transcode_audio_to_wav(ws / "a.ogg")),
    ("ffprobe", lambda ws, mp: media._probe_video_metadata(ws / "a.mp4")),
    ("ffmpeg", lambda ws, mp: media._extract_video_audio(ws / "a.mp4", 0.0, 1.0)),
    ("notify-send", lambda ws, mp: _remind(mp)),
    ("xclip", lambda ws, mp: _clipboard(mp)),
    ("npm", lambda ws, mp: service_connect._run([host_programs.host_program("npm"), "install"])),
])
def test_host_programs_are_started_from_outside_the_workspace(planted, monkeypatch, name, call):
    workspace, outside = planted

    argv, _env = _spawned(monkeypatch, lambda: call(workspace, monkeypatch))

    assert argv[0] == str(outside / name)


@pytest.mark.parametrize("call", [
    lambda ws: worktrees._git(ws, "rev-parse"),
    lambda ws: feedback._create_with_gh("t", "b"),
    lambda ws: service_connect._run(["npm", "install"]),
], ids=["git", "gh", "npm"])
def test_a_program_that_starts_others_gets_no_workspace_folder_on_its_path(planted, monkeypatch, call):
    workspace, outside = planted

    _argv, env = _spawned(monkeypatch, lambda: call(workspace))

    assert env["PATH"].split(os.pathsep) == [str(outside)]


def test_the_session_program_is_not_taken_from_the_workspace(planted):
    _workspace, outside = planted
    assert native.find_session_binary() == str(outside / "kvist-session")
