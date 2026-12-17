# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.agent import neighbors
from kernel.agent.agent_state import RunState
from kernel.agent.agent_tools import run_agent_tool
from kernel.protocol.parser import CommandValidationError, validate_action_args
from kernel.tests.conftest import make_command


@pytest.fixture(autouse=True)
def private_config(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir()
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(folder))
    return folder


def _agent(root, name):
    root.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(executor=SimpleNamespace(workspace=root), current_session="default", is_helper=False,
                           _run_id=name + "-id", _session_title=name, _state=RunState())


def _names(agent):
    return [row["title"] for row in neighbors.active(agent)]


def test_visibility_is_symmetric_but_not_transitive(tmp_path):
    root = tmp_path / "Kvist"
    parent = _agent(root, "parent")
    (root / ".git").mkdir()
    child = _agent(root / "cloud/backend/app", "child")
    peer = _agent(root / "cloud/backend/app", "peer")
    sibling = _agent(root / "kernel", "sibling")
    prefix = _agent(tmp_path / "Kvist2", "prefix")
    with ExitStack() as stack:
        for agent in (parent, child, peer, sibling, prefix):
            stack.enter_context(neighbors.registered(agent))
        assert _names(parent) == ["child", "peer", "sibling"]
        assert set(_names(child)) == {"parent", "peer"}
        assert _names(sibling) == ["parent"]
        assert not _names(prefix)
    assert not _names(parent)


def test_symlinks_follow_real_workspace(tmp_path):
    parent = _agent(tmp_path / "work", "parent")
    other = _agent(tmp_path / "other", "other")
    alias = tmp_path / "work/other"
    try:
        alias.symlink_to(tmp_path / "other", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with neighbors.registered(parent), neighbors.registered(other):
        assert _names(_agent(alias, "viewer")) == ["other"]


def test_snapshot_only_exposes_visible_changes_and_current_title(tmp_path):
    parent = _agent(tmp_path, "old")
    child = _agent(tmp_path / "nested", "other")
    with neighbors.registered(parent), neighbors.registered(child):
        parent._session_title = "Current\nname\x1b[32m"
        parent._state.files_changed = ["private.py", "nested/.env", "nested/code.py", "../escape", "nested/.kvist/x"]
        parent._state.presence.publish(parent, "write_file")
        child._state.files_changed = ["app.py"]
        child._state.presence.publish(child, "read_file")
        row, = neighbors.active(child)
        assert row["files"] == ["code.py"]
        assert row["action"] == "write_file"
        assert str(tmp_path) not in str(row)
        assert row["title"].startswith("Current name") and "\x1b" not in row["title"]
        assert neighbors.active(parent)[0]["files"] == ["nested/app.py"]
        assert "code.py" in neighbors.describe(child, True)[1]
    assert neighbors.describe(parent, False) == (True, "No active Kvist neighbors")


def test_50_live_runs_are_distinct_and_tool_is_bounded(tmp_path):
    agents = [_agent(tmp_path, f"job-{i}") for i in range(50)]
    with ExitStack() as stack:
        for agent in agents:
            stack.enter_context(neighbors.registered(agent))
        args = {"op": "active", "limit": 3}
        validate_action_args("sessions", args)
        result = run_agent_tool(agents[0], make_command("sessions", args))
        assert result["ok"]
        assert result["data"]["total"] == 49
        assert len(result["data"]["neighbors"]) == 3
        assert result["data"]["untrusted"]
        with pytest.raises(CommandValidationError):
            validate_action_args("sessions", {**args, "session": "another"})
        assert len({row["run"] for row in neighbors.active(agents[0])}) == 49
    assert not list(neighbors._directory().iterdir())


def test_helper_not_counted_and_failure_unwinds(tmp_path):
    agent = _agent(tmp_path, "writer")
    viewer = _agent(tmp_path, "reader")
    agent.is_helper = True
    with neighbors.registered(agent):
        assert not _names(viewer)
    agent.is_helper = False
    with pytest.raises(InterruptedError), neighbors.registered(agent):
        assert _names(viewer) == ["writer"]
        raise InterruptedError
    assert not _names(viewer)


def test_unsafe_registry_is_not_used(tmp_path, private_config):
    agent = _agent(tmp_path, "writer")
    registry = neighbors._directory()
    try:
        registry.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with neighbors.registered(agent):
        assert agent._state.presence is None
        assert not neighbors.describe(agent, False)[0]
        assert not run_agent_tool(agent, make_command("sessions", {"op": "active"}))["ok"]
    assert not list(tmp_path.glob("*.live"))


def test_process_exit_releases_presence_without_heartbeat(tmp_path):
    agent = _agent(tmp_path, "viewer")
    code = """
import os, sys
from pathlib import Path
from types import SimpleNamespace
from kernel.agent.agent_state import RunState
from kernel.agent import neighbors
writer = SimpleNamespace(executor=SimpleNamespace(workspace=Path(sys.argv[1])), _state=RunState(),
                         _session_title='other', current_session='default', is_helper=False, _run_id='id')
with neighbors.registered(writer):
    print('ready', flush=True)
    sys.stdin.readline()
    os._exit(0)
"""
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, cwd=Path(__file__).resolve().parents[2]) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            assert _names(agent) == ["other"]
        finally:
            process.communicate("\n", timeout=15)
        assert process.returncode == 0
    assert not _names(agent)
    assert not list(neighbors._directory().iterdir())


def test_real_loop_publishes_no_goal_or_extra_prompt(agent_factory, monkeypatch):
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    agent = agent_factory()
    viewer = _agent(agent.executor.workspace, "never-send-this-neighbor-title")
    agent._session_title = "Visible title"
    calls = []

    def answer(messages):
        calls.append((neighbors.active(viewer), json.dumps(messages)))
        return "Done"

    agent._call_action_model = answer
    with neighbors.registered(viewer):
        agent.run("never-publish-this-goal", routed_role="reader")
        assert not neighbors.active(viewer)
    (rows, prompt), = calls
    assert rows[0]["title"] == "Visible title"
    assert "never-publish-this-goal" not in str(rows)
    assert viewer._session_title not in prompt


def test_stdio_command_is_local_and_bilingual(agent_factory):
    from kernel.main import STDIO_COMMANDS

    agent = agent_factory()
    ctx = SimpleNamespace(session=SimpleNamespace(agent=agent))
    with neighbors.registered(_agent(agent.executor.workspace, "Task / Задача")):
        for lang, expected in (("ru", "Активные соседи"), ("en", "Active Kvist neighbors")):
            agent._state.response_language = lang
            result = STDIO_COMMANDS["neighbors"](ctx)
            assert result.ok and expected in result.message
            assert "Task / Задача" in result.message
    assert not agent.client.requests


def test_bad_card_does_not_hide_live_peers(tmp_path):
    viewer = _agent(tmp_path, "viewer")
    broken = _agent(tmp_path, "broken")
    with neighbors.registered(_agent(tmp_path, "valid")), neighbors.registered(broken):
        broken._state.presence.card.write_text("{")
        assert _names(viewer) == ["valid"]
