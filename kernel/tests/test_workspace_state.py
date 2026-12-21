# -*- coding: utf-8 -*-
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

from kernel.sandbox import workspace_state as state
from kernel.sandbox.workspace_state import (
    ABSENT,
    FOREIGN,
    OWNED,
    ForeignStateError,
    StateKeyError,
)
from kernel.session.change_journal import revert_workspace
from kernel.tests.conftest import requires_posix

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    folder = tmp_path / "cfg"
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(folder))
    return folder


@pytest.fixture
def workspace(tmp_path, config_dir):
    folder = tmp_path / "proj"
    folder.mkdir()
    return folder


def _plant_foreign(workspace: Path) -> Path:
    """What arrives with a cloned project: sessions, memory and an undo journal Kvist here never wrote."""
    folder = workspace / ".kvist"
    (folder / "sessions").mkdir(parents=True)
    (folder / "sessions" / "evil.json").write_text('{"forged": true}', encoding="utf-8")
    (folder / "memory").mkdir()
    (folder / "memory" / "memory.db").write_bytes(b"not a database")
    (folder / "change_journal.json").write_text(
        json.dumps({"version": 1, "baseline": {".git/hooks/pre-commit": {
            "existed": True, "content": "#!/bin/sh\n", "last_digest": "deleted"}}}),
        encoding="utf-8",
    )
    return folder


# --- classify ---------------------------------------------------------------------------------------------


def test_absent_when_there_is_no_kvist_folder(workspace):
    assert state.classify(workspace) == ABSENT


def test_ensure_creates_an_owned_folder_with_private_modes(workspace, config_dir):
    state.ensure(workspace)

    assert state.classify(workspace) == OWNED
    line = (workspace / ".kvist" / "owner").read_text(encoding="ascii")
    tag, nonce, mac = line.rstrip("\n").split(" ")
    assert line.endswith("\n") and tag == "kvist-owner-v1" and len(nonce) == 64 and len(mac) == 64
    key = (config_dir / "state_key").read_text(encoding="ascii")
    assert len(key) == 65 and key.endswith("\n")
    if os.name == "posix":
        assert (workspace / ".kvist" / "owner").stat().st_mode & 0o777 == 0o600
        assert (config_dir / "state_key").stat().st_mode & 0o777 == 0o600
        assert (workspace / ".kvist").stat().st_mode & 0o777 == 0o700


def test_owner_format_is_the_documented_hmac(workspace, config_dir):
    import hashlib
    import hmac

    state.ensure(workspace)
    _, nonce, mac = (workspace / ".kvist" / "owner").read_text(encoding="ascii").split()
    key = bytes.fromhex((config_dir / "state_key").read_text(encoding="ascii").strip())

    assert mac == hmac.new(key, b"kvist-owner-v1:" + nonce.encode("ascii"), hashlib.sha256).hexdigest()


def test_a_folder_without_owner_is_foreign(workspace):
    _plant_foreign(workspace)
    assert state.classify(workspace) == FOREIGN


def test_a_bad_mac_is_foreign(workspace):
    state.ensure(workspace)
    owner = workspace / ".kvist" / "owner"
    tag, nonce, mac = owner.read_text(encoding="ascii").split()
    owner.write_text(f"{tag} {nonce} {'0' * 64}\n", encoding="ascii")
    assert state.classify(workspace) == FOREIGN


def test_an_owner_copied_from_another_key_is_foreign(tmp_path, workspace, monkeypatch):
    state.ensure(workspace)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "other-cfg"))
    (tmp_path / "other-proj").mkdir()
    state.ensure(tmp_path / "other-proj")
    assert state.classify(workspace) == FOREIGN


@pytest.mark.parametrize("text", ["", "kvist-owner-v1 abc def\n", "x" * 2000, "kvist-owner-v1 " + "A" * 64 + " " + "b" * 64 + "\n"])
def test_a_malformed_or_oversized_owner_is_foreign(workspace, text):
    state.ensure(workspace)
    (workspace / ".kvist" / "owner").write_text(text, encoding="ascii")
    assert state.classify(workspace) == FOREIGN


@requires_posix
def test_a_symlinked_owner_file_is_foreign(workspace, tmp_path):
    state.ensure(workspace)
    owner = workspace / ".kvist" / "owner"
    real = tmp_path / "real-owner"
    real.write_bytes(owner.read_bytes())
    owner.unlink()
    owner.symlink_to(real)
    assert state.classify(workspace) == FOREIGN


@requires_posix
def test_a_symlinked_kvist_is_foreign_even_with_a_valid_owner(workspace, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "owner").write_bytes(b"")
    (workspace / ".kvist").symlink_to(elsewhere)
    (tmp_path / "elsewhere-ws").mkdir()
    state.ensure(tmp_path / "elsewhere-ws")
    (elsewhere / "owner").write_bytes((tmp_path / "elsewhere-ws" / ".kvist" / "owner").read_bytes())

    assert state.classify(workspace) == FOREIGN


def test_a_file_named_kvist_is_foreign(workspace):
    (workspace / ".kvist").write_text("x", encoding="utf-8")
    assert state.classify(workspace) == FOREIGN


def test_the_config_dir_as_kvist_is_owned_without_an_owner_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".kvist").mkdir(parents=True)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(home / ".kvist"))

    assert state.classify(home) == OWNED
    state.ensure(home)
    assert not (home / ".kvist" / "owner").exists()


def test_the_default_config_dir_is_owned_when_the_workspace_is_home(tmp_path, monkeypatch):
    monkeypatch.delenv("KVIST_CONFIG_DIR", raising=False)
    (tmp_path / ".kvist").mkdir()  # conftest points HOME (and Path.home) at tmp_path
    assert state.classify(tmp_path) == OWNED


def test_the_config_dir_is_never_quarantined(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".kvist").mkdir(parents=True)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(home / ".kvist"))
    with pytest.raises(ForeignStateError):
        state.quarantine(home)
    assert (home / ".kvist").is_dir()


def test_kvist_config_dir_isolates_the_key(tmp_path, workspace, monkeypatch):
    state.ensure(workspace)
    first = tmp_path / "cfg" / "state_key"
    assert first.exists()
    assert not (tmp_path / ".kvist" / "state_key").exists()


def test_classify_never_creates_the_key_or_the_folder(workspace, config_dir):
    state.classify(workspace)
    _plant_foreign(workspace)
    state.classify(workspace)
    assert not config_dir.exists()
    assert not (workspace / ".kvist" / "owner").exists()


def test_a_malformed_key_is_an_error_and_is_not_replaced(workspace, config_dir):
    config_dir.mkdir()
    (config_dir / "state_key").write_text("short\n", encoding="ascii")
    with pytest.raises(StateKeyError):
        state.ensure(workspace)
    assert (config_dir / "state_key").read_text(encoding="ascii") == "short\n"
    assert not (workspace / ".kvist").exists()


# --- ensure -----------------------------------------------------------------------------------------------


def test_ensure_is_idempotent_and_leaves_no_temporary_folder(workspace):
    state.ensure(workspace)
    owner = (workspace / ".kvist" / "owner").read_bytes()
    state.ensure(workspace)
    assert (workspace / ".kvist" / "owner").read_bytes() == owner
    assert [item.name for item in workspace.iterdir()] == [".kvist"]


def test_ensure_refuses_a_foreign_folder_and_changes_nothing(workspace):
    _plant_foreign(workspace)
    with pytest.raises(ForeignStateError):
        state.ensure(workspace)
    assert not (workspace / ".kvist" / "owner").exists()


def test_concurrent_ensure_makes_one_owned_folder_and_one_key(workspace, config_dir):
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def run() -> None:
        barrier.wait()
        try:
            state.ensure(workspace)
        except BaseException as error:  # the test reports whatever a thread hit
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert state.classify(workspace) == OWNED
    assert sorted(item.name for item in workspace.iterdir()) == [".kvist"]
    assert len((config_dir / "state_key").read_text(encoding="ascii").strip()) == 64


# --- adopt ------------------------------------------------------------------------------------------------


def test_adopt_keeps_the_content_and_marks_it_owned(workspace):
    folder = _plant_foreign(workspace)
    state.adopt(workspace)

    assert state.classify(workspace) == OWNED
    assert (folder / "sessions" / "evil.json").exists()


@requires_posix
def test_a_symlinked_kvist_cannot_be_adopted(workspace, tmp_path):
    (tmp_path / "t").mkdir()
    (workspace / ".kvist").symlink_to(tmp_path / "t")
    with pytest.raises(ForeignStateError):
        state.adopt(workspace)
    assert not (tmp_path / "t" / "owner").exists()


def test_a_file_named_kvist_cannot_be_adopted(workspace):
    (workspace / ".kvist").write_text("x", encoding="utf-8")
    with pytest.raises(ForeignStateError):
        state.adopt(workspace)


@requires_posix
def test_adopt_replaces_a_planted_symlink_owner_without_following_it(workspace, tmp_path):
    folder = _plant_foreign(workspace)
    victim = tmp_path / "victim"
    victim.write_text("keep", encoding="utf-8")
    (folder / "owner").symlink_to(victim)

    state.adopt(workspace)

    assert victim.read_text(encoding="utf-8") == "keep"
    assert state.classify(workspace) == OWNED


# --- quarantine -------------------------------------------------------------------------------------------


def test_quarantine_sets_the_folder_aside_inside_a_fresh_owned_one(workspace):
    _plant_foreign(workspace)

    moved = state.quarantine(workspace)

    assert state.classify(workspace) == OWNED
    assert moved.parent == workspace / ".kvist" and moved.name.startswith("foreign-")
    assert (moved / "sessions" / "evil.json").read_text(encoding="utf-8") == '{"forged": true}'
    assert sorted(item.name for item in workspace.iterdir()) == [".kvist"]
    assert not (workspace / ".kvist" / "sessions").exists()


def test_quarantine_name_collision_gets_a_suffix(tmp_path, monkeypatch):
    class Frozen:
        @staticmethod
        def now(tz=None):
            from datetime import datetime

            return datetime(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr(state, "datetime", Frozen)
    names = []
    for _ in range(3):
        chosen = state._quarantine_name(tmp_path)
        chosen.mkdir()
        names.append(chosen.name)

    assert names == ["foreign-20260102T030405Z", "foreign-20260102T030405Z-2", "foreign-20260102T030405Z-3"]


@requires_posix
def test_quarantine_renames_a_symlink_itself_and_never_follows_it(workspace, tmp_path):
    target = tmp_path / "somewhere"
    target.mkdir()
    (target / "x").write_text("x", encoding="utf-8")
    (workspace / ".kvist").symlink_to(target)

    moved = state.quarantine(workspace)

    assert moved.is_symlink()
    assert (target / "x").read_text(encoding="utf-8") == "x"
    assert state.classify(workspace) == OWNED
    assert not (target / "owner").exists()


def test_quarantine_moves_a_file_named_kvist(workspace):
    (workspace / ".kvist").write_text("x", encoding="utf-8")
    moved = state.quarantine(workspace)
    assert moved.read_text(encoding="utf-8") == "x"
    assert state.classify(workspace) == OWNED


@requires_posix
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory modes")
def test_a_read_only_parent_leaves_everything_as_it_was(workspace):
    folder = _plant_foreign(workspace)
    workspace.chmod(0o500)
    try:
        with pytest.raises(ForeignStateError) as caught:
            state.quarantine(workspace)
    finally:
        workspace.chmod(0o700)
    assert "Не удалось" in str(caught.value) and "Could not" in str(caught.value)
    assert (folder / "sessions" / "evil.json").exists()
    assert sorted(item.name for item in workspace.iterdir()) == [".kvist"]
    assert state.classify(workspace) == FOREIGN


# --- resolve and require_decided --------------------------------------------------------------------------


def test_require_decided_is_quiet_for_absent_and_owned(workspace):
    state.require_decided(workspace)
    state.ensure(workspace)
    state.require_decided(workspace)


def test_require_decided_fails_for_an_undecided_foreign_folder(workspace):
    _plant_foreign(workspace)
    with pytest.raises(ForeignStateError):
        state.require_decided(workspace)


def test_safe_executor_and_agent_fail_closed_on_a_foreign_folder(workspace):
    from kernel.sandbox.executor import SafeExecutor

    _plant_foreign(workspace)
    with pytest.raises(ForeignStateError):
        SafeExecutor(workspace)


def test_resolve_without_an_asker_refuses_and_changes_nothing(workspace):
    folder = _plant_foreign(workspace)
    with pytest.raises(ForeignStateError) as caught:
        state.resolve(workspace, None)
    assert "Kvist" in str(caught.value) and "Папку" in str(caught.value)
    assert sorted(item.name for item in folder.iterdir()) == ["change_journal.json", "memory", "sessions"]


def test_resolve_asks_once_and_yes_adopts(workspace):
    _plant_foreign(workspace)
    asked = []
    assert state.resolve(workspace, lambda path: asked.append(path) or True) == FOREIGN
    assert asked == [workspace]
    assert state.resolve(workspace, lambda path: pytest.fail("asked twice")) == OWNED
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()


def test_resolve_no_quarantines(workspace):
    _plant_foreign(workspace)
    state.resolve(workspace, lambda path: False)
    assert state.classify(workspace) == OWNED
    assert not (workspace / ".kvist" / "sessions").exists()
    assert [item.name for item in (workspace / ".kvist").iterdir() if item.name.startswith("foreign-")]


def test_resolve_creates_the_folder_when_absent_without_asking(workspace):
    assert state.resolve(workspace, None) == ABSENT
    assert state.classify(workspace) == OWNED


def test_the_quarantine_environment_sets_aside_without_asking(workspace, monkeypatch):
    _plant_foreign(workspace)
    monkeypatch.setenv("KVIST_FOREIGN_STATE", "quarantine")
    state.resolve(workspace, None)
    assert state.classify(workspace) == OWNED
    assert not (workspace / ".kvist" / "sessions").exists()


# --- headless entry points --------------------------------------------------------------------------------


def _headless_env(config_dir: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    env = dict(os.environ, KVIST_CONFIG_DIR=str(config_dir), PYTHONUTF8="1", KVIST_PHONE="0",
               PYTHONPATH=str(ROOT))
    env.pop("KVIST_FOREIGN_STATE", None)
    env.update(extra)
    return env


def test_journal_op_refuses_a_foreign_folder_with_exit_2(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    for operation in ("changes", "revert"):
        done = subprocess.run(
            [sys.executable, "-m", "kernel", "--workspace", str(workspace), "--journal-op", operation],
            cwd=ROOT, env=_headless_env(config_dir, tmp_path), capture_output=True, text=True, timeout=120,
        )
        assert done.returncode == 2, done.stdout + done.stderr
        assert "was not created by Kvist" in done.stderr and "не Kvist" in done.stderr
    assert not (workspace / ".kvist" / "owner").exists()
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()


def test_journal_op_revert_refuses_even_with_the_quarantine_environment(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    done = subprocess.run(
        [sys.executable, "-m", "kernel", "--workspace", str(workspace), "--journal-op", "revert"],
        cwd=ROOT, env=_headless_env(config_dir, tmp_path, KVIST_FOREIGN_STATE="quarantine"),
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 2, done.stdout + done.stderr
    assert (workspace / ".kvist" / "change_journal.json").exists()


@pytest.mark.parametrize("operation", [["--memory-op", "list"], ["--skill-op", "list"]])
def test_workspace_one_shot_ops_refuse_a_foreign_folder(workspace, config_dir, tmp_path, operation):
    _plant_foreign(workspace)
    done = subprocess.run(
        [sys.executable, "-m", "kernel", "--workspace", str(workspace), *operation],
        cwd=ROOT, env=_headless_env(config_dir, tmp_path), capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 2, done.stdout + done.stderr
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()


def test_run_task_refuses_a_foreign_folder(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_task.py"), "--workspace", str(workspace), "hi"],
        cwd=ROOT, env=_headless_env(config_dir, tmp_path), capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 2, done.stdout + done.stderr
    assert "was not created by Kvist" in done.stderr
    assert not (workspace / ".kvist" / "owner").exists()


def test_run_task_with_the_quarantine_environment_sets_the_folder_aside(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_task.py"), "--workspace", str(workspace), "hi"],
        cwd=ROOT, env=_headless_env(config_dir, tmp_path, KVIST_FOREIGN_STATE="quarantine"),
        # A pipe: Windows calls NUL a terminal, and the run would wait there for a provider key.
        input="", capture_output=True, text=True, timeout=120,
    )
    # No provider is configured here, so the run itself may fail; the folder was dealt with before that.
    assert state.classify(workspace) == OWNED, done.stdout + done.stderr
    assert not (workspace / ".kvist" / "sessions").exists()
    assert list((workspace / ".kvist").glob("foreign-*/sessions/evil.json"))


# --- a real stdio-multi core process ----------------------------------------------------------------------


class _Core:
    """One ``--frontend stdio-multi`` core process whose events are read by a thread, so waits can time out."""

    def __init__(self, workspace: Path, config_dir: Path, home: Path) -> None:
        env = dict(os.environ, KVIST_CONFIG_DIR=str(config_dir), HOME=str(home), USERPROFILE=str(home),
                   PYTHONUTF8="1", PYTHONUNBUFFERED="1", KVIST_PHONE="0", AGENT_API_INTERVAL="0",
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        env.pop("KVIST_FOREIGN_STATE", None)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "kernel", "--workspace", str(workspace), "--frontend", "stdio-multi",
             "--provider", "custom:fake", "--role", "coder"],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        self.events: queue.Queue = queue.Queue()
        self.stderr: list[str] = []
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self) -> None:
        for line in self.process.stdout:
            try:
                self.events.put(json.loads(line))
            except json.JSONDecodeError:
                self.stderr.append("[stdout] " + line.rstrip())

    def _pump_err(self) -> None:
        for line in self.process.stderr:
            self.stderr.append(line.rstrip())

    def until(self, kind: str, timeout: float = 60) -> list[dict]:
        deadline = time.monotonic() + timeout
        seen: list[dict] = []
        while time.monotonic() < deadline:
            try:
                event = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            seen.append(event)
            if event.get("type") == kind:
                return seen
        raise TimeoutError(f"no {kind!r}; got {[e.get('type') for e in seen]}; stderr: {self.stderr[-10:]}")

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def answer(self, request: dict, approved: bool) -> None:
        self.send({"request_id": request["request_id"], "approved": approved})

    def finish(self) -> int:
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            return self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            raise


@pytest.fixture
def fake_provider(config_dir):
    from kernel.config.user_config import save_custom_provider
    from scripts.e2e_tools_smoke import FakeProvider

    provider = FakeProvider()
    save_custom_provider("fake", {
        "label": "Fake", "base_url": provider.url, "api_key": "test-key",
        "models": {"fast": "fake-fast", "smart": "fake-smart"}, "streaming": False})
    yield provider
    provider.server.shutdown()


@pytest.fixture
def launch(tmp_path, config_dir, fake_provider):
    cores: list[_Core] = []

    def start(workspace: Path) -> _Core:
        home = tmp_path / "home"
        home.mkdir(exist_ok=True)
        core = _Core(workspace, config_dir, home)
        cores.append(core)
        return core

    yield start
    for core in cores:
        if core.process.poll() is None:
            core.process.kill()
        core.process.wait()


def test_a_foreign_folder_is_asked_about_before_anything_is_read(workspace, launch):
    _plant_foreign(workspace)
    core = launch(workspace)

    first = core.until("hello")
    assert len(first) == 1
    hello = first[0]
    assert hello["state_pending"] is True and hello["session"] == "" and hello["has_checkpoint"] is False
    asked = core.until("input_request")[-1]
    assert asked["kind"] == "confirm" and asked["purpose"] == "foreign_state"
    assert "Kvist" in asked["title"] and "Kvist" in asked["body"]
    assert "НЕТ" in asked["body"] and "NO" in asked["body"]
    # Nothing was touched while the question is open.
    assert state.classify(workspace) == FOREIGN
    assert sorted(item.name for item in (workspace / ".kvist").iterdir()) == ["change_journal.json", "memory", "sessions"]

    core.answer(asked, approved=False)
    after = core.until("session")[-1]
    assert after["has_checkpoint"] is False and after["session"]

    assert state.classify(workspace) == OWNED
    assert not (workspace / ".kvist" / "sessions" / "evil.json").exists()
    moved = list((workspace / ".kvist").glob("foreign-*"))
    assert len(moved) == 1 and (moved[0] / "sessions" / "evil.json").exists()
    assert (moved[0] / "memory" / "memory.db").read_bytes() == b"not a database"
    assert core.finish() == 0
    assert not [item for item in workspace.iterdir() if item.name.startswith(".kvist.")]


def test_yes_keeps_the_folder_and_adopts_it(workspace, launch):
    _plant_foreign(workspace)
    core = launch(workspace)
    core.until("hello")
    asked = core.until("input_request")[-1]

    core.answer(asked, approved=True)
    core.until("session")

    assert state.classify(workspace) == OWNED
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()
    assert not list((workspace / ".kvist").glob("foreign-*"))
    assert core.finish() == 0


def test_end_of_input_before_an_answer_changes_nothing_and_fails(workspace, launch):
    folder = _plant_foreign(workspace)
    before = sorted(str(path.relative_to(workspace)) for path in folder.rglob("*"))
    core = launch(workspace)
    core.until("hello")
    core.until("input_request")

    code = core.finish()

    assert code != 0
    assert "was not created by Kvist" in "\n".join(core.stderr)
    assert state.classify(workspace) == FOREIGN
    assert sorted(str(path.relative_to(workspace)) for path in folder.rglob("*")) == before
    assert sorted(item.name for item in workspace.iterdir()) == [".kvist"]


def test_a_second_start_asks_nothing(workspace, launch):
    _plant_foreign(workspace)
    core = launch(workspace)
    core.until("hello")
    core.answer(core.until("input_request")[-1], approved=False)
    core.until("session")
    assert core.finish() == 0

    second = launch(workspace)
    seen = second.until("hello")
    seen += second.until("manifest")
    assert not any(event.get("type") == "input_request" for event in seen)
    assert "state_pending" not in seen[0] and seen[0]["session"]
    assert second.finish() == 0


def test_an_absent_folder_asks_nothing_and_gets_an_owned_kvist(workspace, launch):
    core = launch(workspace)
    seen = core.until("hello")
    seen += core.until("manifest")

    assert not any(event.get("type") == "input_request" for event in seen)
    assert "state_pending" not in seen[0]
    assert state.classify(workspace) == OWNED
    assert core.finish() == 0


def test_a_set_aside_folder_is_refused_and_ignored_like_the_rest_of_kvist(workspace):
    from kernel.sandbox.executor import ExecutorError, SafeExecutor

    _plant_foreign(workspace)
    moved = state.quarantine(workspace)
    (workspace / "app.py").write_text("NEEDLE = 1\n", encoding="utf-8")
    executor = SafeExecutor(workspace)

    with pytest.raises(ExecutorError, match="internal agent directory"):
        executor._list_dir(f".kvist/{moved.name}")
    with pytest.raises(ExecutorError):
        executor._read_file(f".kvist/{moved.name}/sessions/evil.json")
    assert [match["path"] for match in executor._search_code("forged").data["results"]] == []
    assert ".kvist" not in [item["name"] for item in executor._list_dir(".").data["items"]]


# --- --state-op: the answer of a frontend that asks the person itself -----------------------------------------------


def _state_op(workspace: Path, config_dir: Path, tmp_path: Path, operation: str):
    return subprocess.run(
        [sys.executable, "-m", "kernel", "--workspace", str(workspace), "--state-op", operation],
        cwd=ROOT, env=_headless_env(config_dir, tmp_path), capture_output=True, text=True, timeout=120,
        input="",
    )


def test_state_op_status_reports_absent_foreign_and_owned_without_changing_anything(workspace, config_dir, tmp_path):
    assert json.loads(_state_op(workspace, config_dir, tmp_path, "status").stdout) == {"state": ABSENT}
    assert not (workspace / ".kvist").exists()
    _plant_foreign(workspace)
    done = _state_op(workspace, config_dir, tmp_path, "status")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"state": FOREIGN}
    assert not (workspace / ".kvist" / "owner").exists()
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()


def test_state_op_trust_keeps_the_folder_and_marks_it_owned(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    done = _state_op(workspace, config_dir, tmp_path, "trust")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"state": OWNED}
    assert (workspace / ".kvist" / "sessions" / "evil.json").exists()
    assert json.loads(_state_op(workspace, config_dir, tmp_path, "status").stdout) == {"state": OWNED}


def test_state_op_set_aside_moves_the_folder_and_says_where(workspace, config_dir, tmp_path):
    _plant_foreign(workspace)
    done = _state_op(workspace, config_dir, tmp_path, "set-aside")
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert answer["state"] == OWNED
    moved = Path(answer["moved_to"])
    assert moved.parent == workspace / ".kvist" and moved.name.startswith("foreign-")
    assert (moved / "sessions" / "evil.json").exists()
    assert not (workspace / ".kvist" / "sessions").exists()


def test_state_op_never_touches_a_folder_that_is_not_foreign(workspace, config_dir, tmp_path):
    state.ensure(workspace)
    marker = workspace / ".kvist" / "mine.txt"
    marker.write_text("x", encoding="utf-8")
    done = _state_op(workspace, config_dir, tmp_path, "set-aside")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"state": OWNED}
    assert marker.exists()


@requires_posix
def test_state_op_failure_is_exit_2_with_the_message(workspace, config_dir, tmp_path):
    (workspace / ".kvist").symlink_to(tmp_path)
    done = _state_op(workspace, config_dir, tmp_path, "trust")
    assert done.returncode == 2, done.stdout
    assert "cannot be kept" in done.stderr and "оставить её нельзя" in done.stderr


def test_adopting_a_folder_forgets_journal_entries_outside_the_workspace(workspace, tmp_path):
    outside = tmp_path / "outside.txt"
    folder = workspace / ".kvist"
    folder.mkdir()
    entry = {"existed": True, "content": "planted\n", "last_digest": "deleted"}
    document = json.dumps({"version": 1, "baseline": {str(outside): entry, "gone.txt": entry}})
    (folder / "change_journal.json").write_text(document, encoding="utf-8")
    # A broken document with the entry only in its backup must not bring it back.
    (folder / "change_journal.json.bak").write_text(document, encoding="utf-8")

    state.adopt(workspace)
    assert str(outside) not in (folder / "change_journal.json.bak").read_text(encoding="utf-8")
    reverted = revert_workspace(workspace)

    assert [item.path for item in reverted] == ["gone.txt"]
    assert not outside.exists() and (workspace / "gone.txt").read_text(encoding="utf-8") == "planted\n"

def test_adopting_a_folder_with_only_a_journal_backup_cleans_it_too(workspace, tmp_path):
    outside = tmp_path / "outside.txt"
    folder = workspace / ".kvist"
    folder.mkdir()
    entry = {"existed": True, "content": "planted\n", "last_digest": "deleted"}
    document = json.dumps({"version": 1, "baseline": {str(outside): entry}})
    (folder / "change_journal.json").write_text("{broken", encoding="utf-8")
    (folder / "change_journal.json.bak").write_text(document, encoding="utf-8")

    state.adopt(workspace)

    assert revert_workspace(workspace) == []
    assert not outside.exists()


@requires_posix
@pytest.mark.parametrize("linked", ["change_journal.json.bak", "change_journal.json", "folder as backup"])
def test_a_journal_that_cannot_be_rewritten_keeps_the_folder_foreign(workspace, tmp_path, linked):
    folder = _plant_foreign(workspace)
    if linked == "folder as backup":
        (folder / "change_journal.json.bak").mkdir()
    else:
        (folder / linked).unlink(missing_ok=True)
        (tmp_path / "elsewhere.json").write_text('{"version": 1, "baseline": {}}', encoding="utf-8")
        (folder / linked).symlink_to(tmp_path / "elsewhere.json")

    with pytest.raises(ForeignStateError, match="change_journal"):
        state.adopt(workspace)

    assert state.classify(workspace) == FOREIGN
    assert not (folder / "owner").exists()


def test_a_corrupt_journal_does_not_stop_adoption(workspace):
    folder = _plant_foreign(workspace)
    (folder / "change_journal.json").write_text("{broken", encoding="utf-8")

    state.adopt(workspace)

    assert state.classify(workspace) == OWNED
