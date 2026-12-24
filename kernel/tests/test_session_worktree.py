# -*- coding: utf-8 -*-
"""``/worktree``: a session works in a copy of the project, and the person takes its changes or drops it.

The core is the real program in a process of its own, on a real repository. No model is asked: the tests change the
copy's files themselves, as the session would.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from kernel.bestof import worktrees
from kernel.config.user_config import save_custom_provider
from kernel.sandbox.permission_policy import append_allow_rule
from kernel.session import agent_logging, session_worktree
from kernel.session.session_store import SessionStore

ROOT = Path(__file__).resolve().parents[2]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


class Core:
    def __init__(self, project: Path, session: str, env: dict[str, str]) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "kernel", "--workspace", str(project), "--frontend", "stdio-multi",
             "--wake", "--provider", "custom:fake", "--open-session", session],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.events: queue.Queue[dict] = queue.Queue()
        self.seen: list[dict] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.events.put(json.loads(line))

    def send(self, **message) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def until(self, kind: str, seconds: float = 30.0) -> dict:
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self.events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"no {kind}; seen {self.seen[-5:]}") from None
            self.seen.append(event)
            if event["type"] == kind:
                return event

    def command(self, *args: str, name: str = "worktree") -> dict:
        self.send(type="command", name=name, args=list(args))
        return self.until("command_result")

    def answered(self, approved: bool, *args: str) -> dict:
        self.send(type="command", name="worktree", args=list(args))
        self.question = self.until("input_request")
        self.send(request_id=self.question["request_id"], approved=approved)
        return self.until("command_result")

    def close(self) -> None:
        if not self.process.stdin.closed:
            self.process.stdin.close()
        self.process.wait(20)


@pytest.fixture
def place(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(config))
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    save_custom_provider("fake", {"label": "Fake", "base_url": "http://127.0.0.1:9/v1", "api_key": "x",
                                  "models": {"fast": "m-fast", "smart": "m-smart"}, "streaming": False})
    project = tmp_path / "shop"
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.name", "Ann")
    git(project, "config", "user.email", "ann@example.test")
    (project / "app.py").write_text("price = 1\n", encoding="utf-8")
    (project / ".gitignore").write_text(".kvist/\nKVIST*.md\n", encoding="utf-8")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "initial")
    (project / "draft.py").write_text("mine = True\n", encoding="utf-8")
    from kernel.sandbox import workspace_state

    workspace_state.ensure(project)
    store = SessionStore(project)
    agent_logging.create_session(store, "work", {"title": "Fix the price"})
    env = {**os.environ, "KVIST_PHONE": "0", "AGENT_SANDBOX_NET": "allow", "KVIST_CONFIG_DIR": str(config)}
    cores: list[Core] = []

    def open_core(session: str = "work") -> Core:
        cores.append(Core(project, session, env))
        cores[-1].hello = cores[-1].until("hello")
        return cores[-1]

    yield project, store, open_core
    for core in cores:
        core.close()


def copy_of(project: Path) -> Path:
    return project / ".kvist" / "worktrees" / "work" / "copy"


def test_changes_are_made_in_the_copy_and_taken_as_one_commit(place):
    project, store, open_core = place
    core = open_core()
    assert "worktree" not in core.hello
    made = core.command()
    assert made["ok"], made
    copy = copy_of(project)
    assert made["effects"]["worktree"] == {"path": str(copy), "branch": "kvist/worktrees/work/copy"}
    # What the person had not committed is in the copy too.
    assert (copy / "draft.py").read_text(encoding="utf-8") == "mine = True\n"
    (copy / "app.py").write_text("price = 2\n", encoding="utf-8")
    assert (project / "app.py").read_text(encoding="utf-8") == "price = 1\n"
    shown = core.command("diff")["message"]
    assert "+price = 2" in shown and "draft.py" not in shown

    head = git(project, "rev-parse", "HEAD")
    assert core.answered(False, "take")["effects"] == {"cancelled": True}
    assert "Fix the price" in core.question["body"] and "app.py" in core.question["body"]
    assert git(project, "rev-parse", "HEAD") == head

    taken = core.answered(True, "take")
    assert taken["ok"], taken
    assert (project / "app.py").read_text(encoding="utf-8") == "price = 2\n"
    assert git(project, "log", "-1", "--format=%s|%an").strip() == "Fix the price|Ann"
    # Only the session's work was committed; the person's draft is theirs.
    assert git(project, "status", "--porcelain").split() == ["??", "draft.py"]
    assert not copy.exists() and "kvist/" not in git(project, "branch", "--list")
    assert "worktree" not in agent_logging.read_session_document(store, "work")
    # And the session may have a new one afterwards.
    assert core.command("on")["ok"] and copy.is_dir()


def test_the_session_opens_in_its_copy_again_and_says_so(place):
    project, store, open_core = place
    core = open_core()
    core.command("on")
    core.close()
    (copy_of(project) / "app.py").write_text("price = 3\n", encoding="utf-8")
    again = open_core()
    assert again.hello["workspace"] == str(project)
    assert again.hello["worktree"]["path"] == str(copy_of(project))
    assert "+price = 3" in again.command("diff")["message"]
    # The models are picked anew by a rebuild of the agent, which must not leave the copy.
    assert again.command("m-fast", "m-smart", name="models")["ok"]
    assert "+price = 3" in again.command("diff")["message"]


def test_another_session_of_the_same_core_is_in_the_project(place):
    project, store, open_core = place
    core = open_core()
    core.command("on")
    assert core.command(name="new")["effects"]["worktree"] is None
    assert not core.command("diff")["ok"]
    back = core.command("switch", "work", name="session")
    assert back["effects"]["worktree"]["path"] == str(copy_of(project))


def test_a_file_both_changed_stops_the_take_and_nothing_moves(place):
    project, _store, open_core = place
    core = open_core()
    core.command("on")
    (copy_of(project) / "app.py").write_text("price = 2\n", encoding="utf-8")
    (project / "app.py").write_text("price = 9\n", encoding="utf-8")
    head = git(project, "rev-parse", "HEAD")
    refused = core.answered(True, "take")
    assert not refused["ok"] and "app.py" in refused["message"]
    assert (project / "app.py").read_text(encoding="utf-8") == "price = 9\n"
    assert git(project, "rev-parse", "HEAD") == head and copy_of(project).is_dir()


def test_dropping_asks_first_and_leaves_nothing_behind(place):
    project, _store, open_core = place
    core = open_core()
    core.command("on")
    (copy_of(project) / "app.py").write_text("price = 2\n", encoding="utf-8")
    assert core.answered(False, "drop")["effects"] == {"cancelled": True} and copy_of(project).is_dir()
    assert core.answered(True, "drop")["effects"] == {"worktree": None}
    assert not copy_of(project).parent.exists() and "kvist/" not in git(project, "branch", "--list")
    assert (project / "app.py").read_text(encoding="utf-8") == "price = 1\n"


def test_a_copy_removed_by_hand_is_told_and_the_session_goes_on_in_the_project(place):
    import shutil

    project, store, open_core = place
    core = open_core()
    core.command("on")
    core.close()
    shutil.rmtree(copy_of(project))
    again = open_core()
    assert "worktree" not in again.hello
    assert "no longer there" in again.until("notice")["text"]
    assert "worktree" not in agent_logging.read_session_document(store, "work")
    # The old branch may still hold work: a new copy does not take its place.
    made = again.command("on")
    assert made["ok"] and made["effects"]["worktree"]["branch"] == "kvist/worktrees/work-2/copy"
    assert "kvist/worktrees/work/copy" in git(project, "branch", "--list")


def test_a_session_with_a_copy_is_not_deleted(place):
    project, store, open_core = place
    core = open_core()
    core.command("on")
    core.command(name="new")
    refused = core.command("delete", "work", name="session")
    assert not refused["ok"] and "worktree" in refused["message"]
    with pytest.raises(ValueError, match="worktree"):
        agent_logging.delete_session(store, "work")


def test_a_folder_without_git_is_refused_in_words(place, tmp_path):
    _project, _store, open_core = place
    import shutil

    shutil.rmtree(_project / ".git")
    refused = open_core().command()
    assert not refused["ok"] and "git" in refused["message"] and "best-of" not in refused["message"].casefold()


def test_the_projects_rules_hold_in_the_copy_in_full(place):
    project, _store, _open_core = place
    append_allow_rule(project, "make *")
    _run, folder = session_worktree.create(project, "work")
    executor, gone = session_worktree.open_executor(project, None, {"worktree": str(folder)})
    assert not gone and executor.copy_of == project and executor.workspace == folder
    assert "make *" in executor._terminal._load_rules()[0].allow
    # Best-of never sees it: the two kinds of copies are kept apart.
    assert worktrees.recover(project) == []


@pytest.mark.parametrize("named", ["/etc", "relative", "", 5, "{project}/src", "{project}/.kvist/worktrees/../../src"])
def test_only_a_folder_kvist_makes_is_ever_worked_in(tmp_path, named):
    named = named.replace("{project}", str(tmp_path)) if isinstance(named, str) else named
    assert session_worktree.folder_of({"worktree": named}, tmp_path) is None
