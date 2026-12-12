# -*- coding: utf-8 -*-
"""Real stdio server and Blender timer, with a tiny stand-in for Blender's UI."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.blender_mcp import KEY, SESSION, launch, live_server, server


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(SESSION, str(tmp_path))
    monkeypatch.setenv(KEY, os.urandom(32).hex())
    push = SimpleNamespace(poll=lambda: False)
    view_layer = SimpleNamespace(update=lambda: None)
    manager = SimpleNamespace(is_interface_locked=False, windows=[])
    context = SimpleNamespace(window_manager=manager, view_layer=view_layer)
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(context=context, ops=SimpleNamespace(ed=SimpleNamespace(undo_push=push))))
    monkeypatch.setitem(sys.modules, "gpu", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("bridge", Path(server.__file__).with_name("bridge.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    timer = module.Bridge(tmp_path, bytes.fromhex(os.environ[KEY]))
    timer.tick()
    return timer


def pump(timer, done):
    deadline = time.monotonic() + 5
    while not done.wait(0.01):
        if time.monotonic() > deadline:
            raise TimeoutError("No answer from Blender")
        timer.tick()


def test_stdio_attaches_only_for_live_terminal_and_confirms_python(bridge, agent_factory, monkeypatch, tmp_path):
    from kernel.plugins.grants import GrantStore

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    agent = agent_factory(interactive=True)
    agent.skills.grants = GrantStore(tmp_path / "grants.json")
    agent._run_id = "blender"
    monkeypatch.setattr(agent, "confirm_action", lambda *_: True)
    dialogs = []
    agent._state.response_language = "ru"
    ui = SimpleNamespace(confirm=lambda title, body: dialogs.append(body) or len(dialogs) == 1)
    object.__setattr__(agent._ui, "_ui", ui)
    name = "mcp:blender_live"
    assert name in agent.skills.prompt_section("en")
    try:
        attached = agent.skills.attach(name)
        assert {t["name"] for t in attached["tools"] if t["readonly"]} == {
            "mcp__blender_live__scene", "mcp__blender_live__object_info", "mcp__blender_live__viewport"}
        params = {"steps": ["x = 40", "result = x + 2"]}
        done = threading.Event()
        worker = threading.Thread(target=pump, args=(bridge, done))
        worker.start()
        try:
            reply = agent.skills.call(name, "execute", params, "c1")
        finally:
            done.set()
            worker.join()
        assert reply["ok"] and json.loads(reply["data"]["text"])["result"] == 42
        assert "Шаг 2/2\nresult = x + 2" in dialogs[0]
        assert os.environ[KEY] not in str(dialogs)
        assert not agent.skills.call(name, "execute", params, "c2")["ok"]
        assert len(dialogs) == 2
    finally:
        agent.skills.finish_task("test_end")
    monkeypatch.delenv(SESSION)
    assert name not in agent.skills.prompt_section("en")


def test_cancel_between_timer_ticks(bridge, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    stop = threading.Event()
    params = {"name": "execute", "arguments": {"steps": [
        "(workspace / 'first').touch()", "(workspace / 'second').touch()"]}}
    thread = threading.Thread(target=server.call, args=(params, stop))
    thread.start()
    try:
        deadline = time.monotonic() + 3
        while not (tmp_path / "first").exists():
            assert time.monotonic() < deadline
            bridge.tick()
            time.sleep(0.01)
    finally:
        stop.set()
        thread.join(2)
    assert not thread.is_alive()
    bridge.tick()
    assert not (tmp_path / "second").exists()


def test_unsigned_request_refused_and_timer_survives(bridge, tmp_path):
    path = tmp_path / "bad.request"
    path.write_bytes(b"bad\n{}")
    bridge.tick()
    reply = json.loads(path.with_suffix(".reply").read_text())
    assert reply["isError"] and "signature" in str(reply)
    assert bridge.tick() == 0.1


@pytest.mark.parametrize("steps", [[], ["x"] * 33, "x", [1]])
def test_malformed_batch_never_dispatched(bridge, steps):
    reply = server.call({"name": "execute", "arguments": {"steps": steps}}, threading.Event())
    assert reply["isError"]
    assert not list(bridge.folder.glob("*.request"))


def test_launch_private_window(tmp_path, monkeypatch):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("KVIST_BLENDER", "/path to/blender")
    monkeypatch.setenv(SESSION, "")
    monkeypatch.setenv(KEY, "")
    source = tmp_path / "my scene.blend"
    source.touch()

    def start(command, *, env, start_new_session, **kwargs):
        assert command[:3] == ["/path to/blender", "--disable-autoexec", str(source)]
        assert command[-2] == "--python" and Path(command[-1]).is_file()
        assert start_new_session
        Path(env[SESSION], "ready").touch()
        return SimpleNamespace(wait=lambda: None)

    monkeypatch.setattr("kernel.blender_mcp.subprocess.Popen", start)
    monkeypatch.setattr("kernel.blender_mcp.atexit.register", lambda *_: None)
    launch(str(source))
    config = live_server()
    assert config.confirm_tools == {"execute"} and config.env[KEY] and config.env[SESSION]
    assert not (tmp_path / "plugins/mcp.json").exists()
    reply = server.call({"name": "scene"}, threading.Event())
    assert reply["isError"] and "closed" in str(reply)
