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

from kernel.blender_mcp import KEY, SESSION, _detached, find_window, launch, live_server, server, windows_root


def load(path):
    spec = importlib.util.spec_from_file_location("bridge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bridge_module():
    # The script imports Blender's modules; outside the bridge fixture only its lock helper is used.
    with pytest.MonkeyPatch.context() as patch:
        for name in ("bpy", "gpu"):
            if name not in sys.modules:
                patch.setitem(sys.modules, name, SimpleNamespace())
        return load(Path(server.__file__).with_name("bridge.py"))


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(SESSION, str(tmp_path))
    monkeypatch.setenv(KEY, os.urandom(32).hex())
    push = SimpleNamespace(poll=lambda: False)
    view_layer = SimpleNamespace(update=lambda: None)
    manager = SimpleNamespace(is_interface_locked=False, windows=[])
    context = SimpleNamespace(window_manager=manager, view_layer=view_layer)
    data = SimpleNamespace(filepath="")
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(context=context, data=data,
                                                          ops=SimpleNamespace(ed=SimpleNamespace(undo_push=push))))
    monkeypatch.setitem(sys.modules, "gpu", SimpleNamespace())
    module = bridge_module()
    timer = module.Bridge(tmp_path, bytes.fromhex(os.environ[KEY]))
    timer.tick()
    yield timer
    timer.lock.close()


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
    dialogs = []
    agent._state.response_language = "ru"
    ui = SimpleNamespace(confirm=lambda title, body: dialogs.append(body) or len(dialogs) == 1)
    object.__setattr__(agent._ui, "_ui", ui)
    name = "mcp:blender_live"
    assert name in agent.skills.prompt_section("en")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(agent, "confirm_action", lambda *_: True)
            attached = agent.skills.attach(name)
        assert {t["name"] for t in attached["tools"] if t["readonly"]} == {
            "mcp__blender_live__face_info", "mcp__blender_live__scene", "mcp__blender_live__object_info", "mcp__blender_live__viewport"}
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

    def start(command, *, env, **kwargs):
        assert command[:3] == ["/path to/blender", "--disable-autoexec", str(source)]
        assert command[-2] == "--python" and Path(command[-1]).is_file()
        assert _detached().items() <= kwargs.items()
        Path(env[SESSION], "ready").touch()
        return SimpleNamespace(wait=lambda: None)

    monkeypatch.setattr("kernel.blender_mcp.subprocess.Popen", start)
    launch(str(source))
    config = live_server()
    assert config.review_changes and config.env[KEY] and config.env[SESSION]
    assert not (tmp_path / "plugins/mcp.json").exists()
    reply = server.call({"name": "scene"}, threading.Event())
    assert reply["isError"] and "closed" in str(reply)


@pytest.mark.parametrize("verdict", ["allow", "deny", "unsure"])
@pytest.mark.parametrize(("tool", "args"), [
    ("move_object", {"name": "Lamp", "location": [2, 0, 1]}),
    ("execute", {"steps": ["result = bpy.data.objects['Lamp'].name"]}),
])
def test_classifier_reviews_each_edit(bridge, agent_factory, monkeypatch, tool, args, verdict):
    from kernel.tests.test_auto_approval import gate_with, verdicts

    agent = agent_factory(interactive=True)
    gate, person, calls = gate_with(verdicts((verdict, "Lamp review")))
    monkeypatch.setattr(agent.executor, "_approvals", gate)
    sent = []

    def send(name, arguments, control):
        sent.append(name)
        return {"content": []}

    client = SimpleNamespace(tools_changed=False, call_tool=send)
    agent.skills.mcp_attached["blender_live"] = SimpleNamespace(config=live_server(), client=client)
    try:
        for n in range(2):
            reply = agent.skills.call("mcp:blender_live", tool, args, str(n))
            assert reply["ok"] == (verdict != "deny")
        assert len(calls) == 2 and "Lamp" in str(calls[0])
        assert len(person.asked) == (2 if verdict == "unsure" else 0)
        assert sent == ([] if verdict == "deny" else [tool, tool])
        agent.skills.call("mcp:blender_live", "scene", {}, "read")
        assert sent[-1] == "scene" and len(calls) == 2
    finally:
        agent.skills.mcp_attached.clear()


def test_direct_tools_validate_before_dispatch(bridge):
    from kernel.plugins.schema import check_schema

    for definition in server.TOOLS:
        check_schema(definition["inputSchema"])
    for name, args in [
        ("move_object", {"name": "Box", "scale": [1, 2]}),
        ("create_object", {"name": "Box", "kind": "SCRIPT"}),
        ("extrude_faces", {"name": "Box", "faces": [-1], "offset": [1, 0, 0]}),
        ("create_material", {"name": "Box", "material": "M", "color": [4, 0, 0]}),
        ("render_scene", {"filepath": "scene.png"}),
    ]:
        assert server.call({"name": name, "arguments": args}, threading.Event())["isError"]
    assert not list(bridge.folder.glob("*.request"))


@pytest.fixture
def lazy_agent(tmp_path, monkeypatch, agent_factory):
    from kernel.plugins.bundled import sync_bundled
    from kernel.plugins.skills import SkillManager

    for var in (SESSION, KEY, "KVIST_CLOUD_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    agent = agent_factory(interactive=True)
    agent.skills = SkillManager(agent)
    assert not sync_bundled(agent.skills.registry)
    agent._run_id = "live"
    agent._state.response_language = "en"
    yield agent
    agent.skills.finish_task("test_end")


def open_fake_window(name, opened="", key=None):
    """A window as the bridge announces it; closing the returned handle is closing the window."""
    folder = windows_root() / name
    folder.mkdir(parents=True)
    (folder / "key").write_text(key or os.urandom(32).hex(), encoding="ascii")
    (folder / "file").write_text(opened, encoding="utf-8")
    (folder / "ready").touch()
    return folder, bridge_module().hold(folder / "lock")


def test_attach_blender_opens_one_window_and_only_when_none_is_open(lazy_agent, monkeypatch):
    launches = []

    def open_window():
        launches.append(open_fake_window(f"launched-{len(launches)}"))
        folder = launches[-1][0]
        return {SESSION: str(folder), KEY: (folder / "key").read_text()}

    monkeypatch.setattr("kernel.blender_mcp.start_window", open_window)
    monkeypatch.setattr(lazy_agent, "confirm_action", lambda *_: True)
    manager = lazy_agent.skills
    assert "opens Blender + MCP" in manager.prompt_section("ru", "Открой Блендер")
    assert not launches
    result = manager.attach("blender")
    assert "mcp__blender_live__scene" in {tool["name"] for tool in result["tools"]}
    assert SESSION not in os.environ and KEY not in os.environ
    assert manager.attach("blender")["already"]
    manager.finish_task("completed")
    manager.attach("blender")
    assert len(launches) == 1
    launches[0][1].close()
    manager.attach("blender")
    assert len(launches) == 2
    manager.detach("blender")
    assert not manager.mcp_attached
    launches[1][1].close()


def test_attach_uses_the_window_the_person_already_has(lazy_agent, monkeypatch):
    asked = []
    folder, handle = open_fake_window("by-hand", "/art/studio.blend")
    monkeypatch.setattr("kernel.blender_mcp.start_window", lambda: pytest.fail("A second window"))
    monkeypatch.setattr(lazy_agent, "confirm_action", lambda *words: asked.append(words) or True)
    with handle:
        lazy_agent.skills.attach("blender")
        assert lazy_agent.skills._blender.env[SESSION] == str(folder)
        assert "/art/studio.blend" in asked[0][1]


def test_window_with_a_file_wins_and_closed_windows_are_removed():
    closed, handle = open_fake_window("closed", "/art/old.blend")
    handle.close()
    saved, first = open_fake_window("saved", "/art/studio.blend")
    empty, second = open_fake_window("empty")
    os.utime(saved / "ready", (1, 1))
    with first, second:
        assert find_window() == (saved, "/art/studio.blend")
    assert find_window() is None and not closed.exists()


def test_window_opened_by_hand_gets_its_own_session(bridge, tmp_path, monkeypatch):
    module = bridge_module()
    timers = []
    monkeypatch.delenv(SESSION)
    monkeypatch.delattr(sys, "kvist_bridge", raising=False)
    monkeypatch.setattr(sys.modules["bpy"], "app", SimpleNamespace(
        background=False, timers=SimpleNamespace(register=lambda tick, **_: timers.append(tick))), raising=False)
    startup = tmp_path / "startup"
    startup.mkdir()
    monkeypatch.setattr(sys.modules["bpy"], "utils",
                        SimpleNamespace(user_resource=lambda *_, **__: str(startup)), raising=False)
    module.install(tmp_path / "windows")
    # Blender keeps bpy.data closed while start-up scripts register.
    monkeypatch.setattr(sys.modules["bpy"], "data", object())
    installed = load(startup / "kvist_bridge.py")
    installed.register()
    installed.register()
    window = sys.kvist_bridge
    with window.lock:
        assert len(timers) == 1 and window.folder.parent == tmp_path / "windows"
        assert (window.folder / "key").read_text() == window.key.hex()
    monkeypatch.delattr(sys, "kvist_bridge")


def test_classifier_can_refuse_window_before_launch(lazy_agent, monkeypatch):
    from kernel.plugins.skills import SkillUseError
    from kernel.tests.test_auto_approval import gate_with, verdicts

    gate, person, calls = gate_with(verdicts(("deny", "Window not requested")))
    monkeypatch.setattr(lazy_agent.executor, "_approvals", gate)
    monkeypatch.setattr("kernel.blender_mcp.start_window", lambda: pytest.fail("Denied launch"))
    with pytest.raises(SkillUseError, match="Window not requested"):
        lazy_agent.skills.attach("blender")
    assert "Open Blender?" in str(calls) and not person.asked
    assert not lazy_agent.skills.attached and not lazy_agent.skills.mcp_attached


@pytest.mark.parametrize(("platform_name", "system_bin"), [
    ("linux", "/usr/bin"), ("freebsd15", "/usr/local/bin"), ("openbsd8", "/usr/local/bin"),
    ("netbsd11", "/usr/pkg/bin"), ("darwin", None), ("win32", None)])
def test_launch_on_each_system(tmp_path, monkeypatch, platform_name, system_bin):
    from kernel.blender_mcp import start_window

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("KVIST_BLENDER", "/test/blender")
    monkeypatch.setenv("PATH", "/home/x/.local/bin")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", os.pathsep.join(["/tmp/_MEI123", "/kvist/_internal", "/opt/graphics"]))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr("kernel.blender_mcp.subprocess.CREATE_NEW_PROCESS_GROUP", 512, raising=False)

    def start(argv, *, env, **kwargs):
        assert env["LD_LIBRARY_PATH"] == "/opt/graphics"
        expected = [system_bin, "/home/x/.local/bin"] if system_bin else ["/home/x/.local/bin"]
        assert env["PATH"].split(os.pathsep) == expected
        assert kwargs.get("creationflags") == (512 if platform_name == "win32" else None)
        assert kwargs.get("start_new_session", False) is (platform_name != "win32")
        Path(env[SESSION], "ready").touch()
        return SimpleNamespace(wait=lambda: None)

    monkeypatch.setattr("kernel.blender_mcp.subprocess.Popen", start)
    start_window()


def test_newest_windows_install_is_found_off_path(tmp_path, monkeypatch):
    from kernel.blender_mcp import find_blender

    for release in ("4.5", "5.2", "4.10", "Launcher"):
        folder = tmp_path / "Blender Foundation" / f"Blender {release}"
        folder.mkdir(parents=True)
        (folder / "blender.exe").touch()
    monkeypatch.delenv("KVIST_BLENDER", raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    monkeypatch.setattr("kernel.blender_mcp.shutil.which", lambda _: None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert Path(find_blender()).parent.name == "Blender 5.2"


@pytest.mark.parametrize("platform_name", ["linux", "darwin", "win32", "freebsd15", "openbsd8", "netbsd11"])
def test_bundled_skill_is_offered_on_every_system(monkeypatch, platform_name):
    from kernel.plugins.manifest import supports_platform

    manifest = Path(server.__file__).parents[1] / "skills_bundled" / "blender" / "manifest.json"
    platforms = tuple(json.loads(manifest.read_text(encoding="utf-8"))["platforms"])
    monkeypatch.setattr(sys, "platform", platform_name)
    assert supports_platform(platforms)


@pytest.mark.parametrize("status", [0, 1, None])
def test_launch_failure_reports_bounded_output_without_the_key(tmp_path, monkeypatch, status):
    from kernel.blender_mcp import _start_bridge

    ticks = iter([0, 50])
    monkeypatch.setattr("kernel.blender_mcp.time", SimpleNamespace(monotonic=lambda: next(ticks)))

    def start(argv, *, stdout, **kwargs):
        stdout.write(b"x" * 5000 + b"\nFailure while loading GPU test-secret")
        return SimpleNamespace(poll=lambda: status)

    monkeypatch.setattr("kernel.blender_mcp.subprocess.Popen", start)
    with pytest.raises(RuntimeError, match="Failure while loading GPU") as error:
        _start_bridge(["blender"], {KEY: "test-secret", SESSION: str(tmp_path)})
    assert "test-secret" not in str(error.value)
    assert len(str(error.value)) < 2000
