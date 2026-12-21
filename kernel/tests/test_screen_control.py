# -*- coding: utf-8 -*-
"""Handing the agent's browser to the person: the viewer takes input only while it is theirs, the network
widens only meanwhile, and the browser's profile is the project's own folder."""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.plugins.net_broker import NetPolicy
from kernel.plugins.screen import ScreenViewer, clean_input
from kernel.tests.skill_fixtures import requires_runner


def _post(url: str, body: object, *, content_type: str = "application/json", headers: dict | None = None) -> int:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": content_type, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code


@pytest.fixture
def viewer(tmp_path):
    screen = ScreenViewer(tmp_path, title="Test")
    screen.start()
    yield screen
    screen.close()


def test_input_is_refused_until_the_screen_is_handed_over_and_after_it_is_taken_back(viewer):
    click = {"events": [{"t": "down", "x": 0.5, "y": 0.5, "button": 1}]}
    assert _post(viewer.input_url, click) == 409
    assert viewer.take_input(0) == ([], False)

    viewer.hand_over()
    assert _post(viewer.input_url, click) == 200
    assert _post(viewer.done_url, {}) == 200
    assert viewer.take_input(0) == ([{"t": "down", "x": 0.5, "y": 0.5, "button": 1}], True)
    assert _post(viewer.input_url, click) == 409, "nothing is taken once the person said done"

    viewer.take_back()
    assert _post(viewer.input_url, click) == 409
    assert _post(viewer.done_url, {}) == 409
    state = json.loads(urllib.request.urlopen(f"{viewer.base}/state.json?t={viewer.token}", timeout=5).read())
    assert state["control"] == "agent"


def test_input_needs_the_token_the_host_name_and_a_json_body(viewer):
    viewer.hand_over()
    click = {"events": [{"t": "move", "x": 0.1, "y": 0.1}]}
    assert _post(f"{viewer.base}/input", click) == 401
    assert _post(viewer.input_url, click, headers={"Host": f"evil.example:{viewer.port}"}) == 403
    assert _post(viewer.input_url, click, headers={"Origin": "https://evil.example"}) == 403
    # A cross-site form can send text/plain without asking first; this server never takes it.
    assert _post(viewer.input_url, click, content_type="text/plain") == 415
    assert viewer.take_input(0) == ([], False)


def test_only_the_shapes_the_skill_plays_get_through():
    assert clean_input({"t": "wheel", "x": 0, "y": 1, "dx": 0, "dy": 500}) == {"t": "wheel", "x": 0.0, "y": 1.0, "dx": 0, "dy": 20}
    assert clean_input({"t": "key", "key": "Enter", "down": True}) == {"t": "key", "key": "Enter", "down": True}
    assert clean_input({"t": "text", "text": "привет"}) == {"t": "text", "text": "привет"}
    for bad in ({"t": "move", "x": 1.5, "y": 0}, {"t": "down", "x": 0, "y": 0, "button": 9}, {"t": "key", "key": "a"},
                {"t": "key", "key": "x" * 40, "down": True}, {"t": "exec", "cmd": "rm"}, {"t": "move", "x": True, "y": 0}, "move"):
        assert clean_input(bad) is None, bad


def test_handing_over_widens_the_network_only_until_it_is_taken_back(agent_factory, tmp_path):
    agent = agent_factory(interactive=True)
    shown: list[dict] = []
    object.__setattr__(agent._ui, "_ui", SimpleNamespace(print_screen=shown.append))
    screen = ScreenViewer(tmp_path, title="Browser")
    screen.start()
    try:
        policy = NetPolicy(allow_services=True, domains=["fiverr.com"])
        skill = SimpleNamespace(id="browser", manifest=SimpleNamespace(label=lambda _language: "Browser"),
                                host=SimpleNamespace(screen=screen, broker=SimpleNamespace(policy=policy)))
        manager = agent.skills

        manager.hand_over_screen(skill)
        assert screen.control == "person" and "*" in policy.domains
        assert shown[-1]["control"] == "person" and shown[-1]["input_url"] == screen.input_url

        manager.take_back_screen(skill)
        assert screen.control == "agent" and policy.domains == ["fiverr.com"]
        assert shown[-1]["control"] == "agent" and shown[-1]["input_url"] == "" and shown[-1]["done_url"] == ""
        count = len(shown)
        manager.take_back_screen(skill)
        assert len(shown) == count, "taking back a screen that is not handed over announces nothing"
    finally:
        screen.close()


def test_an_unattended_run_hands_nothing_over(agent_factory):
    agent = agent_factory(interactive=False)
    call = SimpleNamespace(skill=SimpleNamespace(id="browser", host=None))
    assert agent.skills.services._display_hand_over(call, {}) == {"handed_over": False, "reason": "no_interactive_user"}


def test_the_profile_is_the_projects_own_folder_bound_into_the_sandbox(tmp_path, monkeypatch):
    from kernel.plugins import sandbox
    from kernel.plugins.sandbox import RunnerSpec, build_runner_argv

    monkeypatch.setattr(sandbox, "resolve_bubblewrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(sandbox, "runner_python", lambda: "/usr/bin/python3")
    profile = tmp_path / ".kvist" / "skills" / "browser" / "profile"
    spec = RunnerSpec(skill_dir=tmp_path, entrypoint="plugin.py", exchange_dir=tmp_path, rpc_fd=3,
                      passwd_file=tmp_path / "p", group_file=tmp_path / "g", screen_dir=tmp_path / "screen",
                      screen_profile=profile)
    argv = build_runner_argv(spec)
    at = argv.index(str(profile))
    assert argv[at - 1:at + 2] == ["--bind", str(profile), "/kvist/profile"]


def _project_with_secrets(root):
    secrets = ["backend/.env", "deploy/server.pem", ".ssh/id_rsa", "private.txt"]
    for name in [*secrets, "main.py"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"marker:{name}\n", encoding="utf-8")
    (root / "KVIST-IGNORE.md").write_text("private.txt\n", encoding="utf-8")
    return secrets


@requires_runner
def test_a_program_on_the_screen_sees_the_project_without_what_the_shell_hides(tmp_path):
    from kernel.plugins import sandbox

    workspace = tmp_path / "project"
    secrets = _project_with_secrets(workspace)
    argv = [sandbox.resolve_bubblewrap_path(), "--unshare-all", "--ro-bind", "/", "/", "--dev", "/dev",
            *sandbox._workspace_mounts(workspace), "sh", "-c", f"cd {workspace} && cat main.py {' '.join(secrets)}"]

    seen = subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout

    assert "marker:main.py" in seen
    assert [name for name in secrets if f"marker:{name}" in seen] == []


@requires_runner
def test_a_project_whose_secrets_cannot_all_be_found_is_not_mounted_on_the_screen(tmp_path):
    from kernel.plugins import sandbox

    (tmp_path / ".env").symlink_to(".env")

    assert str(tmp_path) not in sandbox._workspace_mounts(tmp_path)


def test_a_manifest_may_ask_for_a_kept_profile_and_nothing_else_unknown():
    from kernel.plugins.manifest import ManifestError, _display_options

    assert _display_options({"profile": True}) == {"profile": True}
    with pytest.raises(ManifestError):
        _display_options({"profile": "yes"})
    with pytest.raises(ManifestError):
        _display_options({"cookies": True})


def test_browser_keys_map_to_x_keysyms():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "skills_bundled" / "browser" / "controls.py"
    spec = importlib.util.spec_from_file_location("browser_controls", path)
    controls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(controls)
    assert controls.char_keysym("a") == ord("a")
    assert controls.char_keysym("ж") == 0x01000000 + ord("ж")
    assert controls.is_character("ж") and not controls.is_character("Enter")


def test_a_relay_asks_the_stream_for_a_smaller_picture(tmp_path):
    import io
    import struct

    from PIL import Image

    width, height = 400, 200
    header = struct.pack(">25I", 100, 7, 2, 24, width, height, 0, 0, 32, 0, 32, 32, width * 4, 4,
                         0xFF0000, 0xFF00, 0xFF, 8, 256, 0, width, height, 0, 0, 0)
    (tmp_path / "Xvfb_screen0").write_bytes(header + b"\x10\x20\x30\x00" * width * height)
    screen = ScreenViewer(tmp_path, title="Test")
    screen.start()
    try:
        with urllib.request.urlopen(f"{screen.stream_url}&w=200&q=40&fps=5", timeout=5) as stream:
            assert stream.headers.get_content_type() == "multipart/x-mixed-replace"
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                head += stream.read(1)
            length = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            assert Image.open(io.BytesIO(stream.read(length))).size == (200, 100)
    finally:
        screen.close()
