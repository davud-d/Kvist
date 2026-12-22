# -*- coding: utf-8 -*-
"""A skill and an MCP server keep their own files beside Kvist's settings and see nothing else there."""
from __future__ import annotations

import json
import subprocess

import pytest

from kernel.plugins.mcp import McpClient, McpError, ServerConfig, remove_server, save_server
from kernel.plugins.paths import private_data_dir
from kernel.plugins.sandbox import RunnerSpec, build_runner_argv
from kernel.sandbox.sandbox import resolve_bubblewrap_path
from kernel.tests.skill_fixtures import requires_runner

requires_bwrap = pytest.mark.skipif(resolve_bubblewrap_path() is None, reason="bubblewrap not installed")


@pytest.fixture
def config(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "config.json").write_text("CONFIG-MARKER", encoding="utf-8")
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(folder))
    return folder


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "ws"
    (folder / ".kvist").mkdir(parents=True)
    for name in (".env", "id_rsa", "closed.txt", "open.txt"):
        (folder / name).write_text(f"MARKER-{name}", encoding="utf-8")
    (folder / "KVIST-IGNORE.md").write_text("- closed.txt\n", encoding="utf-8")
    return folder


def _serve(name, workspace, script, mode="none"):
    client = McpClient.__new__(McpClient)
    client.server = ServerConfig(name, ["/bin/sh", "-c", script], {}, "bwrap", False, mode, frozenset(), "")
    client._workspace = workspace
    return subprocess.run(client._argv(), capture_output=True, text=True, timeout=20, check=False)


@requires_bwrap
def test_a_servers_token_lasts_and_nobody_else_sees_it(config, workspace):
    assert _serve("spotify", workspace, 'echo TOKEN > "$HOME/token"').returncode == 0

    assert _serve("spotify", workspace, 'cat "$HOME/token"').stdout == "TOKEN\n"
    assert _serve("other", workspace, 'ls -A "$HOME"').stdout == ""
    seen = _serve("other", workspace, f"cat {config}/config.json {private_data_dir('mcp', 'spotify')}/token")
    assert seen.returncode != 0 and seen.stdout == ""
    assert private_data_dir("mcp", "spotify").stat().st_mode & 0o777 == 0o700


@requires_bwrap
@pytest.mark.parametrize("mode", ["read", "write"])
def test_a_server_sees_the_project_without_its_secrets(config, workspace, mode):
    out = _serve("fs", workspace, "cat .env id_rsa closed.txt KVIST-IGNORE.md open.txt", mode).stdout

    assert "MARKER-open.txt" in out
    assert out.count("MARKER") == 1 and "- closed.txt" not in out


@requires_bwrap
def test_a_server_does_not_start_when_secrets_cannot_be_found(config, workspace, monkeypatch):
    from kernel.plugins import mcp

    def fail(_workspace):
        raise mcp.UnsafeSecretPathError("unreadable")

    monkeypatch.setattr(mcp, "enumerate_secret_targets", fail)
    with pytest.raises(McpError, match="was not started"):
        _serve("fs", workspace, "true", "read")


def test_removing_a_server_removes_its_files(config):
    save_server("spotify", {"command": ["x"]})
    folder = private_data_dir("mcp", "spotify")
    folder.mkdir(parents=True)
    (folder / "token").write_text("TOKEN", encoding="utf-8")

    assert remove_server("spotify")
    assert not folder.exists()


@requires_runner
def test_a_skill_gets_its_own_folder(config, tmp_path):
    data = private_data_dir("skill", "spotify")
    data.mkdir(parents=True)
    for name in ("skill", "exchange"):
        (tmp_path / name).mkdir()
    for name in ("passwd", "group"):
        (tmp_path / name).write_text("", encoding="utf-8")
    argv = build_runner_argv(RunnerSpec(
        skill_dir=tmp_path / "skill", entrypoint="plugin.py", exchange_dir=tmp_path / "exchange", rpc_fd=0,
        passwd_file=tmp_path / "passwd", group_file=tmp_path / "group", data_dir=data))
    script = f"""
import json, os
open(os.environ["KVIST_DATA_DIR"] + "/token", "w").write("TOKEN")
print(json.dumps(os.path.exists({str(config)!r})))
"""
    done = subprocess.run([*argv[: argv.index("--") + 1], "/usr/bin/python3", "-I", "-c", script],
                          capture_output=True, text=True, timeout=20, check=False)

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) is False
    assert (data / "token").read_text(encoding="utf-8") == "TOKEN"
