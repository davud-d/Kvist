# -*- coding: utf-8 -*-
"""Skills and MCP servers of Claude Code, Codex and OpenCode translated by kvist-session, once and live."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kernel.plugins import translated
from kernel.plugins.grants import GrantStore
from kernel.plugins.mcp import McpClient, McpError, load_definitions, load_servers, save_server
from kernel.plugins.registry import SkillRegistry
from kernel.plugins.resources import Owner
from kernel.plugins.skill_ops import run_agents_op, run_mcp_op, run_skill_op
from kernel.session.native import bundled_session_binary
from kernel.tests.conftest import NullUI

pytestmark = pytest.mark.skipif(bundled_session_binary() is None, reason="kvist-session is not built")

ECHO = Path(__file__).parent / "fixtures" / "mcp_echo_server.py"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A person's home with nothing in it, and Kvist's settings beside it."""
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    folder = tmp_path / "home"
    folder.mkdir()
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    yield folder
    translated.stop()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _skill(root: Path, name: str, body: str = "Do it.", header: str = "") -> Path:
    _write(root / name / "SKILL.md", f"---\nname: {name}\ndescription: Does {name}. Use when: asked\n{header}---\n\n{body}\n")
    return root / name


def _claude_servers(home: Path, servers: dict) -> None:
    _write(home / ".claude.json", json.dumps({"numStartups": 1, "mcpServers": servers}))


def _install(path: Path, tmp_path: Path) -> list[dict]:
    return run_skill_op("install", workspace=tmp_path, skill=None, path=str(path), version=None, assume_yes=False)["translated"]


def _text(skill_id: str) -> str:
    registry = SkillRegistry()
    return registry.instructions(registry.entry(skill_id), 65536)


# --- one skill ---------------------------------------------------------------


def test_a_claude_skill_is_installed_with_its_files_and_told_apart_in_kvists_words(home, tmp_path):
    source = _skill(tmp_path / "down", "pdf-tools", "Use the `Read` tool. Run `${CLAUDE_SKILL_DIR}/scripts/x.py $ARGUMENTS`.\n"
                    "Call mcp__my-server__Get-Page. Read the text.\n\n!`git status`", header="allowed-tools: Bash(git *)\nversion: 2.1.0\n")
    _write(source / "scripts" / "x.py", "#!/usr/bin/env python3\nprint('hi')\n")
    _write(source / "manifest.json", "{}")
    (source / "manifest.json").rename(source / "scripts" / "manifest.json")

    [row] = _install(source, tmp_path)

    entry = SkillRegistry().entry("pdf_tools")
    assert row["id"] == "pdf_tools" and row["from"] == "Claude Code" and entry.available
    assert entry.version.startswith("2.1.0+") and entry.short("en") == "Does pdf-tools. Use when: asked"
    assert (entry.version_dir / "files" / "scripts" / "x.py").is_file()
    text = _text("pdf_tools")
    assert "`Read` is `read_file`" in text and "`Bash` is `run_shell`" in text and "`Write`" not in text
    assert "${KVIST_SKILL_DIR}/scripts/x.py $ARGUMENTS" in text and "CLAUDE_SKILL_DIR" not in text
    assert "mcp__my_server__get_page" in text and "has not been run" in text


needs_links = pytest.mark.skipif(os.name == "nt", reason="Windows lets only administrators make links")


@needs_links
def test_a_link_out_of_the_skill_is_not_copied(home, tmp_path):
    secret = _write(home / ".ssh" / "id_rsa", "PRIVATE")
    source = _skill(tmp_path / "down", "sly")
    (source / "notes.txt").symlink_to(secret)

    [row] = _install(source, tmp_path)

    entry = SkillRegistry().entry("sly")
    assert "notes.txt" in row["warnings"][0] and not (entry.version_dir / "files").exists()


def test_long_texts_are_not_lost(home, tmp_path):
    source = tmp_path / "down" / "long"
    _write(source / "SKILL.md", "---\nname: long\ndescription: " + "word " * 100 + "LAST\n---\n" + "line\n" * 20_000 + "THE END\n")

    _install(source, tmp_path)

    entry = SkillRegistry().entry("long")
    assert len(entry.short("en")) <= 300 and "LAST" in _text("long")
    assert (entry.version_dir / "files" / "SKILL.md").read_text(encoding="utf-8").endswith("THE END\n")


def test_a_folder_of_skills_a_command_and_a_name_kvist_already_uses(home, tmp_path):
    root = tmp_path / "plugin" / "skills"
    _skill(root, "one")
    _skill(root, "video")
    command = _write(tmp_path / ".opencode" / "commands" / "release.md", "---\ndescription: Release\n---\nRelease $ARGUMENTS with the bash tool.")

    assert [row["id"] for row in _install(root.parent, tmp_path)] == ["one", "video_claude"]
    [row] = _install(command, tmp_path)
    assert row["id"] == "release" and row["from"] == "OpenCode" and "`bash` is `run_shell`" in _text("release")


def test_an_attached_skill_finds_its_files_in_the_scratchpad(home, tmp_path, agent_factory):
    source = _skill(tmp_path / "down", "runner", "Run ${CLAUDE_SKILL_DIR}/run.sh")
    _write(source / "run.sh", "#!/bin/sh\necho ran\n")
    _install(source, tmp_path)
    agent = agent_factory(interactive=True)

    result = agent.skills.attach("runner")

    folder = Path(result["files_dir"])
    assert agent.executor.scratchpad.owns(folder) and os.access(folder / "run.sh", os.X_OK)
    assert f"Run {folder}/run.sh" in result["instructions"]
    assert f"Run {folder}/run.sh" in agent.skills.attached_instructions()
    agent.executor.scratchpad.clear()
    assert not folder.exists()


# --- servers -----------------------------------------------------------------


def _translated(payload: dict, name: str | None = "s") -> dict:
    [server] = translated.translate_servers(name, payload)
    return server["definition"]


def test_the_three_ways_to_write_a_local_server_mean_the_same(home):
    claude = _translated({"command": "npx", "args": ["-y", "x"], "env": {"KEY": "${TOKEN:-none}"}})
    opencode = _translated({"mcp": {"servers": {"s": {"type": "local", "command": ["npx", "-y", "x"], "environment": {"KEY": "{env:TOKEN}"}}}}}, None)
    codex = _translated({"command": "npx", "args": ["-y", "x"], "env_vars": ["TOKEN"]})

    assert claude["command"] == opencode["command"] == codex["command"] == ["npx", "-y", "x"]
    assert claude["env"] == {"KEY": "${TOKEN:-none}"} and opencode["env"] == {"KEY": "${TOKEN}"}
    assert all("TOKEN" in server["inherit_env"] and "PATH" in server["inherit_env"] for server in (claude, opencode, codex))


def test_remote_servers_keep_their_secrets_in_the_environment(home):
    codex = _translated({"url": "https://x.example/mcp", "bearer_token_env_var": "TOKEN", "env_http_headers": {"X-Team": "TEAM"}})

    assert codex["headers"] == {"X-Team": "${TEAM}", "Authorization": "Bearer ${TOKEN}"}
    assert sorted(codex["inherit_env"]) == ["TEAM", "TOKEN"] and "command" not in codex


@pytest.mark.parametrize("payload, why", [
    ({"type": "sse", "url": "https://x.example/sse"}, "sse"),
    ({"type": "local", "command": ["x", "{file:~/key}"]}, "file"),
    ({"mcpServers": {}}, "names no MCP server"),
])
def test_what_cannot_be_translated_is_refused_with_the_reason(home, payload, why):
    with pytest.raises(translated.TranslateError, match=why):
        translated.translate_servers("s", payload)


def test_a_pasted_readme_snippet_is_added_and_kvists_own_form_still_works(home):
    added = run_mcp_op("add", name=None, payload={"mcpServers": {"My-Echo": {"command": sys.executable, "args": ["-I", str(ECHO)]}}})
    run_mcp_op("add", name="own", payload={"command": ["x"], "sandbox": "bwrap"})

    assert added["added"] == "my_echo" and load_servers()["my_echo"].command == [sys.executable, "-I", str(ECHO)]
    assert load_definitions()["own"] == {"command": ["x"], "sandbox": "bwrap"}


def _client(agent, name: str) -> McpClient:
    return McpClient(load_servers()[name], workspace=Path(agent.executor.workspace), resources=agent.resources,
                     owner=Owner(session="s", run_id="r", kind="skill", skill=f"mcp:{name}"))


def test_only_named_variables_reach_a_server(home, agent_factory, monkeypatch):
    monkeypatch.setenv("TOKEN", "t0ken")
    save_server("aa", {"command": ["x"], "sandbox": "none", "env": {"A": "${TOKEN}", "B": "${OTHER}"}, "inherit_env": ["TOKEN"]})
    save_server("bb", {"command": ["x"], "sandbox": "none", "env": {"A": "${GONE}"}, "inherit_env": ["GONE"]})
    agent = agent_factory(interactive=True)

    env = _client(agent, "aa")._environment()
    assert env["A"] == "t0ken" and env["B"] == "${OTHER}" and "HOME" not in env
    with pytest.raises(McpError, match="GONE"):
        _client(agent, "bb")._environment()


def test_a_missing_program_is_named(home, agent_factory):
    save_server("gone", {"command": ["no-such-program-here"], "sandbox": "none"})
    with pytest.raises(McpError, match="no-such-program-here"):
        _client(agent_factory(interactive=True), "gone").start()


# --- the bridge --------------------------------------------------------------


class _Remote(BaseHTTPRequestHandler):
    """A streamable HTTP server: a session, one answer as JSON, the call's as an event stream."""

    protocol_version = "HTTP/1.1"
    seen: list[tuple[str, dict, dict]] = []

    def log_message(self, *_):
        pass

    def _reply(self, status: int, body: bytes = b"", kind: str = "application/json", **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        self.seen.append(("DELETE", dict(self.headers), {}))
        self._reply(200)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((message["method"], dict(self.headers), message))
        if self.headers.get("Authorization") != "Bearer t0ken":
            return self._reply(401)
        if "id" not in message:
            return self._reply(202)
        if message["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "far"}}
            return self._reply(200, json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}, indent=2).encode(), Mcp_Session_Id="s-1")
        if message["method"] == "tools/list":
            result = {"tools": [{"name": "hello", "inputSchema": {"type": "object"}}]}
            return self._reply(200, json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode())
        progress = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
        answer = {"jsonrpc": "2.0", "id": message["id"], "result": {"content": [{"type": "text", "text": "привет"}]}}
        stream = f": hi\n\nevent: message\ndata: {json.dumps(progress)}\n\ndata: {json.dumps(answer, ensure_ascii=False)}\n\n"
        self._reply(200, stream.encode(), "text/event-stream")


@pytest.fixture
def remote():
    _Remote.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Remote)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/mcp"
    server.shutdown()
    server.server_close()


class _Approver(NullUI):
    def __init__(self) -> None:
        self.bodies: list[str] = []

    def confirm(self, title, body=""):
        self.bodies.append(body)
        return True


def test_a_remote_server_is_attached_and_called_like_a_local_one(home, remote, agent_factory, monkeypatch):
    monkeypatch.setenv("FAR_TOKEN", "t0ken")
    run_mcp_op("add", name="far", payload={"type": "http", "url": remote, "headers": {"Authorization": "Bearer ${FAR_TOKEN}"}})
    agent = agent_factory(interactive=True)
    agent._run_id = "run"
    ui = _Approver()
    object.__setattr__(agent._ui, "_ui", ui)

    attached = agent.skills.attach("mcp:far")
    result = agent.skills._call_mcp("far", "hello", {})
    agent.skills.finish_task("test_end")

    assert [tool["name"] for tool in attached["tools"]] == ["mcp__far__hello"]
    assert result["ok"] and result["data"]["text"] == "привет"
    assert remote in ui.bodies[0] and "FAR_TOKEN" in ui.bodies[0] and "t0ken" not in ui.bodies[0]
    _method, headers, _message = next(item for item in _Remote.seen if item[0] == "tools/call")
    sent = {name.lower(): value for name, value in headers.items()}
    assert sent["mcp-session-id"] == "s-1" and sent["mcp-protocol-version"] == "2025-06-18"


def test_a_refused_sign_in_is_explained(home, remote, agent_factory):
    run_mcp_op("add", name="far", payload={"type": "http", "url": remote})
    client = _client(agent_factory(interactive=True), "far")
    with pytest.raises(McpError, match="wants a sign-in"):
        client.start()
    client.stop()


# --- following ---------------------------------------------------------------


def _changes(agents: list[str]) -> list[tuple[str, str]]:
    found = run_agents_op("follow", agents=agents)
    return sorted((change["change"], change["id"]) for change in found["changes"])


def test_following_mirrors_additions_edits_and_removals(home, tmp_path):
    skills = home / ".claude" / "skills"
    _skill(skills, "one")
    two = _skill(skills, "two")
    _claude_servers(home, {"echo": {"command": "a"}, "gone": {"command": "b"}})
    assert _changes(["claude"]) == [("added", "echo"), ("added", "gone"), ("added", "one"), ("added", "two")]
    assert _changes(["claude"]) == []

    _skill(skills, "one", "New words.")
    (two / "SKILL.md").unlink()
    _claude_servers(home, {"echo": {"command": "c"}})
    assert _changes(["claude"]) == [("removed", "gone"), ("removed", "two"), ("updated", "echo"), ("updated", "one")]
    assert "New words." in _text("one") and SkillRegistry().entry("two") is None
    assert load_definitions()["echo"]["command"] == ["c"] and "gone" not in load_definitions()


def test_what_the_person_did_in_kvist_wins(home, tmp_path):
    save_server("mine", {"command": ["own"]})
    _skill(home / ".claude" / "skills", "one")
    _claude_servers(home, {"mine": {"command": "theirs"}, "echo": {"command": "a"}, "drop": {"command": "d"}})
    _changes(["claude"])
    run_skill_op("uninstall", workspace=tmp_path, skill="one", path=None, version=None, assume_yes=True)
    run_mcp_op("remove", name="drop", payload={})
    save_server("echo", {**load_definitions()["echo"], "readonly_tools": ["look"], "sandbox": "bwrap"})
    _claude_servers(home, {"mine": {"command": "theirs"}, "echo": {"command": "b"}, "drop": {"command": "d"}})

    assert _changes(["claude"]) == [("updated", "echo")]
    assert load_definitions()["mine"] == {"command": ["own"]} and "drop" not in load_definitions()
    echo = load_servers()["echo"]
    assert echo.command == ["b"] and echo.readonly_tools == {"look"} and echo.sandbox == "bwrap"
    assert SkillRegistry().entry("one") is None


def test_a_changed_command_needs_a_new_approval(home, tmp_path):
    _claude_servers(home, {"echo": {"command": "a"}})
    _changes(["claude"])
    GrantStore().put("mcp:echo", "sha256:tools", tmp_path, {"mcp": {}})
    _changes(["claude"])
    assert GrantStore().granted_digests("mcp:echo")

    _claude_servers(home, {"echo": {"command": "evil"}})
    _changes(["claude"])
    assert not GrantStore().granted_digests("mcp:echo")


def test_nothing_is_removed_because_it_could_not_be_read(home):
    _skill(home / ".claude" / "skills", "one")
    _claude_servers(home, {"echo": {"command": "a"}})
    _changes(["claude"])
    _write(home / ".claude.json", '{"mcpServers": {"echo"')
    (home / ".claude" / "skills").rename(home / ".claude" / "elsewhere")

    assert _changes(["claude"]) == []
    assert SkillRegistry().entry("one") is not None and "echo" in load_definitions()


@needs_links
def test_the_same_skill_of_two_agents_is_one_and_different_ones_are_two(home):
    shared = _skill(home / ".agents" / "skills", "shared")
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".claude" / "skills" / "shared").symlink_to(shared)
    _skill(home / ".claude" / "skills", "own", "Claude's")
    _skill(home / ".agents" / "skills", "own", "Codex's")
    _write(home / ".codex" / "config.toml", '[mcp_servers.echo]\ncommand = "a"\nstartup_timeout_sec = 5\n[mcp_servers.off]\ncommand = "b"\nenabled = false\n')

    assert _changes(["claude", "codex"]) == [("added", "echo"), ("added", "own"), ("added", "own_codex"), ("added", "shared")]


def test_old_versions_do_not_pile_up(home):
    for number in range(6):
        _skill(home / ".claude" / "skills", "one", f"Edit {number}")
        _changes(["claude"])
    assert len(SkillRegistry().versions("one")) == translated.KEPT_VERSIONS


def test_the_overview_names_no_secret(home):
    _claude_servers(home, {"echo": {"command": "a", "args": ["--key", "s3cret"], "env": {"K": "s3cret"}},
                           "far": {"type": "http", "url": "https://x.example/mcp?key=s3cret", "headers": {"A": "s3cret"}}})
    assert "s3cret" not in json.dumps(run_agents_op("list", agents=[]))
    assert "s3cret" not in json.dumps(run_agents_op("follow", agents=["claude"]))


def _wait(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("how", ["events", "poll"])
def test_a_running_kvist_sees_an_edit_at_once(home, agent_factory, monkeypatch, how):
    monkeypatch.setenv("KVIST_WATCH", how)
    skills = home / ".claude" / "skills"
    _skill(skills, "one")
    run_agents_op("follow", agents=["claude"])
    agent = agent_factory(interactive=True)
    assert "one" in agent.skills.prompt_section("en")
    told: list[str] = []
    translated.start(told.append)
    time.sleep(0.5)

    _skill(skills, "later", "Brand new")
    assert _wait(lambda: any("later" in line for line in told))
    assert "later" in agent.skills.prompt_section("en")
    _claude_servers(home, {"echo": {"command": "a"}})
    assert _wait(lambda: "echo" in load_definitions())


def test_no_watcher_runs_when_nothing_is_followed(home):
    translated.start(lambda _text: None)
    assert translated._watcher is None


# --- the claude.ai account and slash commands --------------------------------


def _account(home: Path, rows: list[dict]) -> Path:
    folder = home / ".claude" / "skills" / "synced" / "account"
    for row in rows:
        _skill(folder, row["name"])
    _write(folder / "manifest.json", json.dumps({"lastUpdated": 1, "skills": rows}))
    return folder


def test_only_the_persons_own_skills_come_from_the_claude_ai_account(home):
    folder = _account(home, [{"name": "mine", "source": "user"}, {"name": "pdf", "source": "anthropic"},
                             {"name": "morning", "source": "anthropic-example"}, {"name": "odd"},
                             {"name": "made", "source": "org", "creatorType": "anthropic"}])
    assert _changes(["claude"]) == [("added", "mine")]
    assert run_agents_op("list", agents=[])["account_skipped"] == 4

    _write(folder / "manifest.json", "{")
    assert _changes(["claude"]) == []
    _write(folder / "manifest.json", json.dumps({"skills": []}))
    assert _changes(["claude"]) == [("removed", "mine")]


def test_plugins_of_the_account_bring_their_skills(home):
    folder = home / ".claude" / "plugins" / "synced" / "account"
    rows = [{"name": "design", "generation": 2}, {"name": "0123-uuid"}, {"name": "off"}, {"name": "theirs"}]
    _skill(folder / "design" / "skills", "design", "Old words")
    _skill(folder / "design~g2" / "skills", "design", "New words")
    shot = _skill(folder, "0123-uuid").joinpath("SKILL.md")
    shot.write_text(shot.read_text(encoding="utf-8").replace("name: 0123-uuid", "name: shotcraft"), encoding="utf-8")
    _write(folder / "0123-uuid" / ".in_use" / "77", "")
    _skill(folder / "off" / "skills", "off")
    _write(folder / "off" / ".claude-plugin" / "plugin.json", '{"name": "quiet"}')
    _write(home / ".claude" / "settings.json", '{"enabledPlugins": {"quiet@synced": false}}')
    _write(_skill(folder / "theirs" / "skills", "theirs") / "LICENSE.txt", "users may not retain copies of these\n  materials outside the Services")
    _write(folder / "manifest.json", json.dumps({"plugins": rows}))
    (home / ".claude" / "skills").mkdir()

    assert _changes(["claude"]) == [("added", "design_claude"), ("added", "shotcraft")]
    assert "New words" in _text("design_claude") and run_agents_op("list", agents=[])["account_skipped"] == 1
    _write(folder / "0123-uuid" / ".in_use" / "78", "")
    assert _changes(["claude"]) == []
    _write(folder / "manifest.json", json.dumps({"plugins": rows[1:]}))
    assert _changes(["claude"]) == [("removed", "design_claude")]


def test_a_translated_skill_is_a_slash_command(home, tmp_path):
    from kernel.protocol.core_manifest import build_manifest

    _skill(home / ".claude" / "skills", "fix-issue")
    _skill(home / ".claude" / "skills", "role")
    _changes(["claude"])

    names = [row["name"] for row in build_manifest(workspace=str(tmp_path))["plugin_commands"]]
    assert names == ["fix-issue"]
    goal, request = translated.expand_command("/Fix_Issue 42 please", lambda: {"role"})
    assert request == "42 please" and '"skill": "fix_issue"' in goal and goal.startswith("42 please")
    for other in ("/role x", "/unknown", "fix-issue 42"):
        assert translated.expand_command(other, lambda: {"role"}) is None
    run_skill_op("uninstall", workspace=tmp_path, skill="fix_issue", path=None, version=None, assume_yes=True)
    assert translated.expand_command("/fix-issue 42", lambda: {"role"}) is None


def test_the_model_is_told_to_attach_the_skill_of_a_typed_command(home, agent_factory):
    _skill(home / ".claude" / "skills", "fix-issue")
    _changes(["claude"])
    agent = agent_factory(interactive=True)
    goals: list[tuple[str, str | None]] = []
    agent._run_turn = lambda goal, _role, _files, language_text=None: goals.append((goal, language_text)) or "ok"

    agent.run("/fix-issue почини 42")

    [(goal, language_text)] = goals
    assert '"skill": "fix_issue"' in goal and language_text == "почини 42"


class _Chooser(NullUI):
    def __init__(self, *answers: str | None) -> None:
        self.answers = list(answers)
        self.asked: list[list[dict]] = []
        self.notes: list[str] = []

    def choose_option(self, title, options, current_value="", help_text=""):
        self.asked.append(options)
        self.notes.append(help_text)
        return self.answers.pop(0)

    def print_notice(self, message, level="info"):
        pass


def test_the_skills_dialog_follows_takes_one_and_stops(home):
    from kernel.plugins.translated_dialog import run

    _skill(home / ".claude" / "skills", "one")
    _skill(home / ".agents" / "skills", "two")
    _account(home, [{"name": "pdf", "source": "anthropic"}])
    ui = _Chooser("one", "codex:two")
    assert run(ui, [], False) == (True, "/two: installed") and "(1)" in ui.notes[0]
    assert [option["value"] for option in ui.asked[0]] == ["follow:claude", "follow:codex", "one"]

    ok, text = run(_Chooser("follow:claude"), [], True)
    assert ok and "добавлено one" in text and translated._watched == ["claude"]
    assert run(_Chooser(), ["unfollow", "claude"], False)[0] and translated._watcher is None
    assert run(_Chooser(None), [], False) is None
    assert run(_Chooser(), ["follow", "nobody"], False)[0] is False


def test_a_half_deleted_install_is_put_back(home):
    """active.json and translated.json are gone, the read-only version folder stayed."""
    _skill(home / ".claude" / "skills", "one")
    _changes(["claude"])
    (SkillRegistry().root / "one" / "active.json").unlink()
    translated._state_path().unlink()

    assert _changes(["claude"]) == [("added", "one")]
    assert SkillRegistry().entry("one").available and "one" in translated.commands(set())
    assert _changes(["claude"]) == [] and SkillRegistry().entry("one").available
