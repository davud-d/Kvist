# -*- coding: utf-8 -*-
from __future__ import annotations

import shutil

import pytest

from kernel.protocol.mentions import context, folder_choices
from kernel.sandbox.executor import ExecutorError
from kernel.sandbox.sandbox import SandboxMode
from kernel.tests.conftest import requires_posix
from kernel.session.change_journal import revert_workspace


@pytest.fixture
def outside(agent_factory, tmp_path_factory, monkeypatch):
    if shutil.which("bwrap"):
        monkeypatch.setenv("AGENT_SANDBOX_MODE", "bubblewrap")
    agent = agent_factory()
    folder = tmp_path_factory.mktemp("outside")
    (folder / "a.txt").write_text("one\n")
    (folder / ".env").write_text("private")
    monkeypatch.setattr(agent.executor, "write_approval_enabled", False)
    return agent, folder


def test_only_a_mention_opens_the_path(outside):
    agent, folder = outside
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder / "a.txt"), "two\n")
    note = context(agent, f"@file:{folder}")
    assert "read, change and run" in note
    agent.executor._write_file(str(folder / "a.txt"), "two\n")
    agent.executor._write_file(str(folder / "new.txt"), "fresh\n")
    assert (folder / "a.txt").read_text() == "two\n"
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder / ".env"), "x")
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder.parent / "beside.txt"), "x")
    revert_workspace(agent.executor.workspace)
    assert (folder / "a.txt").read_text() == "one\n" and not (folder / "new.txt").exists()


def test_a_file_grant_opens_that_file_only_in_its_session(outside):
    agent, folder = outside
    (folder / "b.txt").write_text("b")
    context(agent, f"@file:{folder / 'a.txt'}")
    agent.executor._write_file(str(folder / "a.txt"), "two\n")
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder / "b.txt"), "x")
    agent.executor.set_active_session("another")
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder / "a.txt"), "three\n")


def test_protected_places_are_refused(outside):
    agent, _ = outside
    note = context(agent, "@file:/")
    assert "access not granted" in note
    assert not agent.executor.mention_grants.paths(agent.executor._active_session)


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")
def test_the_shell_runs_and_changes_a_named_folder(outside, monkeypatch):
    agent, folder = outside
    (folder / "make.py").write_text("open('made.txt', 'w').write('ran')\nprint(open('.env').read())\n")
    context(agent, f"@file:{folder}")
    # Running the file is approved as any workspace script is; only the folder itself needs no question.
    monkeypatch.setattr(agent.executor._terminal, "_request_user_approval", lambda command, reason: True)
    monkeypatch.setattr(agent.executor._terminal._approvals, "commit_remembered_rule", lambda: None, raising=False)
    result = agent.executor._terminal.run(["python3", "make.py"], cwd=str(folder))
    assert (folder / "made.txt").read_text() == "ran", result.stderr
    assert "private" not in result.stdout


def test_folders_complete_one_level_at_a_time(outside):
    agent, folder = outside
    (folder / "sub").mkdir()
    workspace = agent.executor.workspace
    assert folder_choices(workspace, f"{folder}/") == [
        f"@file:{folder}/", f"@file:{folder}/a.txt", f"@file:{folder}/sub/"]
    assert any(item.startswith("@file:../") for item in folder_choices(workspace, "../"))
    assert folder_choices(workspace, "no/such/") == []


def test_the_classic_menu_keeps_a_folder_open(outside):
    from prompt_toolkit.document import Document
    from kernel.protocol.slash_commands import SlashCommandCompleter

    agent, folder = outside
    (folder / "sub").mkdir()
    menu = SlashCommandCompleter()
    menu.folder = lambda typed: folder_choices(agent.executor.workspace, typed)
    found = [item.text for item in menu.get_completions(Document(f"@file:{folder}/s"), None)]
    assert found == [f"@file:{folder}/sub/"]


def test_git_hooks_of_a_named_repository_stay_closed(outside):
    agent, folder = outside
    (folder / ".git" / "hooks").mkdir(parents=True)
    context(agent, f"@file:{folder}")
    with pytest.raises(ExecutorError):
        agent.executor._write_file(str(folder / ".git" / "hooks" / "pre-commit"), "x")


def test_the_core_answers_a_paths_request_between_turns(tmp_path):
    import json
    import queue
    from types import SimpleNamespace

    from kernel.protocol.event_stdio import _read_multi

    (tmp_path / "a.txt").write_text("a")
    session = SimpleNamespace(agent=SimpleNamespace(executor=SimpleNamespace(workspace=tmp_path)),
                              abandon_turn=lambda: None, close=lambda: None)
    goals = queue.Queue()
    _read_multi(session, [json.dumps({"type": "paths", "query": ""})], goals)
    assert goals.get_nowait().to_dict() == {"type": "paths", "query": "", "items": ["@file:a.txt"]}


@requires_posix
def test_the_mask_of_a_named_folder_lists_its_own_kvist_folder(outside):
    agent, folder = outside
    (folder / ".kvist" / "sessions").mkdir(parents=True)
    context(agent, f"@file:{folder}")

    _files, dirs = agent.executor._terminal._secret_targets(SandboxMode.BUBBLEWRAP)

    assert folder / ".kvist" in dirs
