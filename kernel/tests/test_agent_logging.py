from __future__ import annotations

import concurrent.futures
import json
import os
import threading
from pathlib import Path

import pytest

from kernel.session import agent_logging
from kernel.session.agent_logging import get_state_path


def test_sanitize_for_log_redacts_secrets_and_truncates(agent_factory):
    agent = agent_factory()
    data = {
        "token": "sk-proj-" + "a" * 24,
        "nested": ["ghp_" + "b" * 40],
        "credentials": {"custom": "not-pattern-shaped"},
        "header": "Authorization: Bearer synthetic-value-123456",
        "long": "x" * 400,
    }

    sanitized = agent._sanitize_for_log(data, max_str_len=20)

    assert sanitized["token"] == "[REDACTED]"
    assert sanitized["nested"] == ["[REDACTED]"]
    assert sanitized["credentials"] == "[REDACTED]"
    assert "synthetic-value" not in sanitized["header"]
    assert sanitized["long"].endswith("[TRUNCATED]")


def test_session_path_rejects_path_traversal(agent_factory):
    agent = agent_factory()

    with pytest.raises(ValueError, match="Invalid session name"):
        get_state_path(agent, "../outside")


@pytest.mark.offline_smoke
def test_checkpoint_roundtrip_and_clear(agent_factory):
    agent = agent_factory(persist_logs=True)
    agent._state.progress = 42
    agent._state.files_read = ["ui.py"]
    agent._state.recent_result_details = ["read ui.py: 120 lines", "ran pytest: ok"]
    agent._state.pending_verification_paths = ["ui.py", "parser.py"]
    agent._state.destructive_diff = "Mass deletion detected in ui.py."
    agent._state.corrective_read_budget = 2
    agent._state.stalled_reasons = ["no progress"]
    agent._state.last_progress = 40
    agent._state.last_web_query = "python fsync durability"
    agent._state.last_web_thought = "check durable write"
    agent._state.plan_phase = "approved"
    agent._state.approved_plan = "Goal: fix the parser"
    agent._state.tasks = [{"title": "Fix the parser", "status": "in_progress"}]
    agent._session_history = [{"goal": "earlier", "role": "chat", "result": "done"}]
    agent._chat_history = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "hello"},
    ]

    agent._save_checkpoint("goal", 3)
    agent._state.progress = 0
    agent._state.tasks = []
    result = agent._load_checkpoint()

    assert result == ("goal", 3)
    assert agent._state.progress == 42
    assert agent._state.tasks == [{"title": "Fix the parser", "status": "in_progress"}]
    assert agent._state.plan_phase == "approved"
    assert agent._state.approved_plan == "Goal: fix the parser"
    assert agent._state.recent_result_details == [
        "read ui.py: 120 lines",
        "ran pytest: ok",
    ]
    assert agent._state.pending_verification_paths == ["ui.py", "parser.py"]
    assert agent._state.destructive_diff == ""
    assert agent._state.corrective_read_budget == 0
    assert agent._state.stalled_reasons == ["no progress"]
    assert agent._state.last_progress == 40
    assert agent._state.last_web_query == "python fsync durability"
    assert agent._state.last_web_thought == "check durable write"
    agent._clear_checkpoint()

    state_path = agent.executor.workspace / ".kvist" / "sessions" / "default.json"
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["checkpoint"] is None
    assert "session_history" not in payload and payload["history_file"].startswith("default.history.")
    document = agent._read_session_document()
    assert document["session_history"] == agent._session_history
    assert document["chat_history"] == agent._chat_history
    assert agent._load_checkpoint() is None


def test_checkpoint_restores_rolling_summaries_with_int_keys(agent_factory):
    agent = agent_factory(persist_logs=True)
    agent._state.rolling_summaries = {5: "explored", 10: "edited files"}

    agent._save_checkpoint("goal", 10)
    agent._state.rolling_summaries = {}
    result = agent._load_checkpoint()

    assert result == ("goal", 10)
    # JSON stringifies dict keys; load must cast them back so numeric
    # sorted()/max() in the prompt builder keep working.
    assert agent._state.rolling_summaries == {5: "explored", 10: "edited files"}
    assert max(agent._state.rolling_summaries) == 10


def test_chat_history_round_trip_preserves_reasoning_content(agent_factory):
    agent = agent_factory()
    agent.current_session = "deepseek-thinking"
    agent._chat_history = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "question"},
        {
            "role": "assistant",
            "content": "answer",
            "reasoning_content": "step-by-step rationale",
        },
    ]
    agent.save_session()

    restored = agent_factory()

    assert restored.current_session == "deepseek-thinking"
    assert restored._chat_history[-1]["reasoning_content"] == "step-by-step rationale"


def test_serializable_chat_history_drops_unknown_keys_but_keeps_reasoning(agent_factory):
    agent = agent_factory()
    agent._chat_history = [
        {
            "role": "assistant",
            "content": "a",
            "reasoning_content": "r",
            "internal_note": "should not persist",
        }
    ]

    serialized = agent_logging._serializable_chat_history(agent)

    assert serialized == [{"role": "assistant", "content": "a", "reasoning_content": "r"}]


def test_save_session_restores_active_session_and_full_chat_history(agent_factory):
    agent = agent_factory()
    agent.current_session = "feature-work"
    agent._session_history = [
        {"goal": "implement feature", "role": "coder", "result": "complete"}
    ]
    agent._chat_history = [
        {"role": "system", "content": "prompt"},
        *[
            {"role": "user" if index % 2 == 0 else "assistant", "content": f"message-{index}"}
            for index in range(14)
        ],
    ]
    agent.save_session()

    restored = agent_factory()

    assert restored.current_session == "feature-work"
    assert restored._session_history == agent._session_history
    assert restored._chat_history == agent._chat_history
    assert len(restored._chat_history) == 15


def test_interrupted_save_keeps_the_last_valid_session_readable(
    agent_factory,
    monkeypatch,
):
    agent = agent_factory()
    agent.current_session = "feature-work"
    agent._session_history = [
        {"goal": "first task", "role": "coder", "result": "saved"}
    ]
    agent.save_session()

    # A second Ctrl+C lands inside the durable write's fsync.
    agent._session_history = [
        {"goal": "second task", "role": "coder", "result": "interrupted"}
    ]
    real_fsync = os.fsync

    def interrupt_fsync(descriptor):
        _ = descriptor
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupt_fsync)
    with pytest.raises(KeyboardInterrupt):
        agent.save_session()
    monkeypatch.setattr(os, "fsync", real_fsync)

    restored = agent_factory()

    assert restored.current_session == "feature-work"
    assert restored._session_history == [
        {"goal": "first task", "role": "coder", "result": "saved"}
    ]


def test_load_checkpoint_supports_legacy_flat_session_file(agent_factory):
    agent = agent_factory()
    agent.current_session = "legacy"
    state_path = agent.executor.workspace / ".kvist" / "sessions" / "legacy.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "goal": "legacy goal",
                "step": 4,
                "progress": 25,
                "session_history": [
                    {"goal": "older", "role": "chat", "result": "ok"}
                ],
                "chat_history": [{"role": "system", "content": "legacy prompt"}],
            }
        ),
        encoding="utf-8",
    )

    assert agent._load_checkpoint() == ("legacy goal", 4)
    assert agent._state.progress == 25
    assert agent._session_history[0]["goal"] == "older"
    assert agent._chat_history[0]["content"] == "legacy prompt"


def test_persist_logs_writes_sanitized_run_payload(agent_factory):
    agent = agent_factory(persist_logs=True)
    synthetic = "sk-proj-" + "a" * 24
    agent._state.step_logs = [{"secret": synthetic}]
    agent._state.error_history = [f"Authorization: Bearer {synthetic}"]
    agent._state.user_messages = [f"password={synthetic}"]

    agent._persist_logs(f"goal api_key={synthetic}")
    log_path = next((agent.executor.workspace / agent.config.logs_dirname).glob("run_*.json"))
    payload = json.loads(log_path.read_text(encoding="utf-8"))
    serialized = log_path.read_text(encoding="utf-8")

    assert synthetic not in serialized
    assert "[REDACTED]" in payload["goal"]
    assert "[REDACTED]" in payload["errors"][0]
    assert "[REDACTED]" in payload["user_messages"][0]
    assert payload["steps"][0]["secret"] == "[REDACTED]"


def test_session_persistence_redacts_credentials_before_disk(agent_factory):
    agent = agent_factory()
    synthetic = "sk-proj-" + "s" * 24
    agent._session_history = [
        {"goal": f"use token={synthetic}", "result": "fixture"}
    ]
    agent._chat_history = [
        {"role": "user", "content": f"Authorization: Bearer {synthetic}"}
    ]

    agent.save_session()

    state_path = get_state_path(agent)
    serialized = state_path.read_text(encoding="utf-8")
    restored = agent_logging.read_session_document(agent)
    assert synthetic not in serialized
    assert synthetic not in state_path.with_suffix(".json.bak").read_text(
        encoding="utf-8"
    )
    assert "[REDACTED]" in restored["session_history"][0]["goal"]
    assert "[REDACTED]" in restored["chat_history"][0]["content"]


def test_reading_legacy_session_scrubs_primary_and_recovery_copy(agent_factory):
    agent = agent_factory()
    synthetic = "sk-proj-" + "l" * 24
    state_path = get_state_path(agent)
    legacy = {
        "version": 1,
        "session": "default",
        "session_history": [{"goal": f"token={synthetic}"}],
        "chat_history": [],
    }
    agent_logging._write_json_object(
        state_path,
        legacy,
        boundary=agent.executor.workspace,
    )

    restored = agent_logging.read_session_document(agent)

    assert synthetic not in state_path.read_text(encoding="utf-8")
    assert synthetic not in state_path.with_suffix(".json.bak").read_text(
        encoding="utf-8"
    )
    assert "[REDACTED]" in restored["session_history"][0]["goal"]


def test_concurrent_run_log_allocation_never_overwrites(agent_factory):
    agent = agent_factory(persist_logs=True)
    start = threading.Barrier(8)
    errors: list[BaseException] = []

    def persist() -> None:
        try:
            start.wait()
            agent._persist_logs("concurrent goal")
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=persist) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    paths = sorted(
        (agent.executor.workspace / agent.config.logs_dirname).glob(
            "run_*.json"
        )
    )
    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    assert len(paths) == 8
    assert len({path.name for path in paths}) == 8


def test_concurrent_session_writes_do_not_share_a_temp_file(tmp_path, monkeypatch):
    state_path = tmp_path / "session.json"
    replace_barrier = threading.Barrier(2)
    original_replace = Path.replace

    def synchronized_replace(source, target):
        if source.name == "session.json.tmp":
            replace_barrier.wait(timeout=5)
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", synchronized_replace)

    def write(writer):
        try:
            agent_logging._write_json_object(
                state_path,
                {"writer": writer, "payload": "x" * 1_000},
            )
        except Exception as error:
            return error
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        errors = list(pool.map(write, range(2)))

    assert errors == [None, None]
    assert json.loads(state_path.read_text(encoding="utf-8"))["writer"] in {0, 1}
    assert list(tmp_path.glob("*.tmp")) == []


def test_session_reader_rejects_symlink_escape(agent_factory):
    agent = agent_factory()
    state_path = get_state_path(agent)
    state_path.parent.mkdir(parents=True)
    outside = agent.executor.workspace.parent / "outside-session.json"
    outside.write_text(
        json.dumps(
            {
                "version": 1,
                "session_history": [{"result": "outside-marker"}],
            }
        ),
        encoding="utf-8",
    )
    state_path.symlink_to(outside)

    with pytest.raises(RuntimeError, match="symbolic link"):
        agent._load_session()


def test_corrupt_session_is_not_silently_treated_as_empty(agent_factory):
    agent = agent_factory()
    state_path = get_state_path(agent)
    state_path.parent.mkdir(parents=True)
    state_path.write_text("{broken", encoding="utf-8")

    with pytest.raises(RuntimeError, match="corrupt"):
        agent._load_session()


def test_corrupt_session_recovers_previous_valid_backup(agent_factory):
    agent = agent_factory()
    state_path = get_state_path(agent)
    state_path.parent.mkdir(parents=True)
    state_path.write_text("{broken", encoding="utf-8")
    state_path.with_suffix(".json.bak").write_text(
        json.dumps(
            {
                "version": 1,
                "session": "default",
                "session_history": [{"goal": "recovered"}],
                "chat_history": [],
                "checkpoint": None,
            }
        ),
        encoding="utf-8",
    )

    assert agent._load_session() is True
    assert agent._session_history == [{"goal": "recovered"}]
    assert json.loads(state_path.read_text(encoding="utf-8"))["version"] == 1


def test_future_session_version_fails_with_actionable_error(agent_factory):
    agent = agent_factory()
    state_path = get_state_path(agent)
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 999,
                "session": "default",
                "session_history": [],
                "chat_history": [],
                "checkpoint": None,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="(?i)unsupported session version 999"):
        agent._load_session()


def _agent_with_session_root(root: Path, work: Path, **extra):
    from kernel.agent.agent import LocalAgent
    from kernel.agent.agent_state import AgentConfig
    from kernel.sandbox.executor import SafeExecutor
    from kernel.tests.conftest import FakeLLMClient, NullPerfLogger, NullUI

    agent = LocalAgent(
        client=FakeLLMClient(),
        executor=SafeExecutor(work),
        config=AgentConfig(persist_logs=False, api_request_interval=0, retry_base_delay=0),
        ui=NullUI(),
        session_workspace=root,
        **extra,
    )
    agent._perf_logger = NullPerfLogger()
    return agent


@pytest.fixture
def split_roots(tmp_path):
    """A session root and, apart from it, the worktree an executor works in."""
    root, work = tmp_path / "root", tmp_path / "worktree"
    root.mkdir()
    work.mkdir()
    return root, work


def test_session_files_go_to_the_session_root_and_nothing_appears_in_the_executors_worktree(split_roots):
    root, work = split_roots
    agent = _agent_with_session_root(root, work)

    agent.new_session("task")
    agent._session_history = [{"goal": "implement", "role": "coder", "result": "ok"}]
    agent.save_session()
    agent._save_checkpoint("implement", 2)

    assert agent.session_workspace == root.resolve() and agent.executor.workspace == work.resolve()
    assert get_state_path(agent, "task") == root.resolve() / ".kvist" / "sessions" / "task.json"
    assert json.loads((root / ".kvist" / "sessions" / "task.json").read_text(encoding="utf-8"))["checkpoint"]["step"] == 2
    assert json.loads((root / ".kvist" / "active_session.json").read_text(encoding="utf-8"))["session"] == "task"
    assert not (work / ".kvist" / "sessions").exists()
    assert not (work / ".kvist" / "active_session.json").exists()


def test_the_journal_is_written_in_the_session_root(split_roots):
    from kernel.session.session_events import read_history

    root, work = split_roots
    agent = _agent_with_session_root(root, work)
    agent.new_session("task")

    agent._journal.begin_turn("implement")
    agent._ui.print_error("the build failed")
    agent._journal.end_turn()

    journal = root / ".kvist" / "sessions" / "task.events.jsonl"
    assert [entry["event"]["type"] for entry in read_history(journal, root)["events"]] == ["user", "error", "turn_end"]
    assert not (work / ".kvist" / "sessions").exists()


@pytest.mark.parametrize(
    ("service", "stamped"),
    [
        ({"kind": "executor", "parent_session": "lead", "executor_id": "e2"}, "e2"),
        ({"kind": "helper", "parent_session": "lead", "agent_id": "h1"}, None),
        ({"kind": "executor", "parent_session": "lead", "executor_id": ""}, None),
        (None, None),
    ],
)
def test_an_executors_journal_events_carry_its_executor_id(split_roots, service, stamped):
    from kernel.session.session_events import read_history

    root, work = split_roots
    agent = _agent_with_session_root(root, work, session="child", service_session=service)

    agent._journal.begin_turn("implement")
    agent._ui.print_error("the build failed")
    agent._journal.end_turn()

    journal = root / ".kvist" / "sessions" / "child.events.jsonl"
    events = [entry["event"] for entry in read_history(journal, root)["events"]]
    assert [event["type"] for event in events] == ["user", "error", "turn_end"]
    assert [event.get("executor_id") for event in events] == [stamped] * 3


def test_deleting_a_session_removes_its_attachments_from_the_session_root(split_roots):
    import io

    from PIL import Image

    from kernel.context.attachments import AttachmentStore

    root, work = split_roots
    agent = _agent_with_session_root(root, work)
    agent.new_session("old")
    picture = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(picture, "PNG")
    AttachmentStore(root).add_bytes(picture.getvalue(), "shot.png", origin={"kind": "user_message"}, session="old")
    agent.new_session("current")

    assert agent_logging.delete_session(agent, "old") is True

    assert [attachment.deleted for attachment in AttachmentStore(root).list("old")] == [True]


def test_without_a_session_root_the_workspace_is_the_root(agent_factory):
    agent = agent_factory()

    assert agent.session_workspace == agent.executor.workspace
    assert get_state_path(agent).parent == agent.executor.workspace / ".kvist" / "sessions"
