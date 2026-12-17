# -*- coding: utf-8 -*-
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.agent.agent_runtime import execute_command
from kernel.sandbox.executor import SafeExecutor
from kernel.session.change_journal import content_digest, mark_request, record_baseline, revert_last_request
from kernel.session.change_ownership import caution, classify_status, describe
from kernel.tests.conftest import adopt_kvist, make_command


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", *args],
        cwd=root, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    git(tmp_path, "init", "-q")
    (tmp_path / "base").write_bytes(b"base\n")
    git(tmp_path, "add", "--", "base")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def writer(root, name="alpha"):
    executor = SafeExecutor(root)
    executor.set_active_session(name)
    return executor


def write(executor, run, path, text):
    mark_request(executor.workspace)
    executor.begin_action_transaction(run, "write")
    try:
        if text is None:
            assert executor._delete_file(path).ok
        else:
            assert executor._write_file(path, text).ok
    finally:
        executor.end_action_transaction()


def changes(executor, run=None):
    report = executor.change_ownership(run)
    assert report["complete"], report
    return {row["path"]: row for row in report["files"]}


def test_finished_task_and_commit_boundary(repo):
    write(writer(repo), "a", "base", "first\n")
    later = writer(repo)
    assert changes(later, "a")["base"]["state"] == "own"
    assert changes(later, "b")["base"]["state"] == "previous"
    assert changes(later)["base"]["state"] == "own"
    other = writer(repo, "beta")
    assert changes(other)["base"]["state"] == "other"
    git(repo, "add", "base")
    git(repo, "commit", "-qm", "first")
    assert changes(other) == {}
    write(other, "b", "base", "second\n")
    assert changes(other, "b")["base"]["state"] == "own"


def test_other_session_staged_under_current_edits(repo):
    write(writer(repo), "a", "base", "first\n")
    git(repo, "add", "base")
    other = writer(repo, "beta")
    write(other, "b", "base", "second\n")
    row = changes(other, "b")["base"]
    assert row["state"] == "mixed"
    assert row["sessions"] == ["alpha", "beta"]
    assert row["staged"] == {"state": "other", "sessions": ["alpha"]}
    assert "в индексе — другая сессия (alpha)" in describe(other.change_ownership(), True)
    revert_last_request(repo)
    assert changes(other)["base"]["state"] == "other"


def test_external_changes_and_unrecorded_index(repo):
    (repo / "base").write_bytes(b"user\n")
    git(repo, "add", "base")
    agent = writer(repo)
    write(agent, "a", "base", "user\nagent\n")
    row = changes(agent)["base"]
    assert row["state"] == "mixed"
    assert row["staged"]["state"] == "unknown"
    git(repo, "add", "base")
    (repo / "base").write_bytes(b"external\n")
    assert changes(agent)["base"]["staged"]["state"] == "mixed"
    git(repo, "commit", "-qm", "staged")
    assert changes(agent)["base"]["state"] == "unknown"


def test_new_empty_file_and_deletion(repo):
    agent = writer(repo)
    name = "два слова.md"
    write(agent, "a", name, "")
    write(agent, "a", "base", None)
    assert {path: row["state"] for path, row in changes(agent).items()} == {name: "own", "base": "own"}
    git(repo, "add", "--", name, "base")
    assert all(row["staged"]["state"] == "own" for row in changes(agent).values())


def test_unconfirmed_write(repo):
    agent = writer(repo)
    record_baseline(repo, relative_path="base", existed=True, content="base\n", session="alpha",
                    new_content="pending", pending_digest=content_digest("pending"), run_id="a", action_id="a")
    (repo / "base").write_bytes(b"pending")
    assert changes(agent)["base"]["state"] == "pending"


def test_trusted_nested_session_same_name(repo):
    child = repo / "cloud" / "api"
    child.mkdir(parents=True)
    adopt_kvist(child)
    write(writer(child), "inner", "data", "inner")
    outer = writer(repo)
    row = changes(outer)["cloud/api/data"]
    assert row["state"] == "other"
    assert row["sessions"] == [str(Path("cloud/api/alpha"))]
    write(outer, "outer", "cloud/api/data", "outer")
    assert changes(outer)["cloud/api/data"]["state"] == "mixed"


def test_explicit_tool_only(repo, monkeypatch):
    agent = writer(repo)
    write(agent, "a", "base", "alpha")
    owner = SimpleNamespace(executor=agent, _run_id="a")
    command = make_command("git_status", {})
    assert "ownership_warning" not in execute_command(owner, command)["data"]
    # "Now commit it" is a new run of the same session: still its own work.
    owner._run_id = "b"
    assert "ownership_warning" not in execute_command(owner, command)["data"]
    agent.set_active_session("beta")
    warning = execute_command(owner, command)["data"]["ownership_warning"]
    assert "other session" in warning and "base" in warning
    monkeypatch.setattr(agent, "change_ownership", lambda *args: pytest.fail("startup must not inspect ownership"))
    agent.git_context()


def test_protected_paths_incomplete_output_and_bounded_warning(tmp_path):
    status = "? .kvist/secret\0? .env\0? ../outside\0? visible\0? truncated"
    report = classify_status(tmp_path, status, "alpha", "a")
    assert report == {"complete": False, "files": [{"path": "visible", "state": "unknown"}]}
    assert "Partial list" in caution(report)
    report["files"] = [{"path": "a" * 1024, "state": "other"}] * 50
    assert len(caution(report)) < 1200


def test_different_tasks_same_session_and_noop(repo):
    agent = writer(repo)
    write(agent, "one", "base", "first\n")
    write(agent, "two", "base", "first\n")
    assert changes(agent, "two")["base"]["state"] == "previous"
    write(agent, "two", "base", "second\n")
    assert changes(agent, "two")["base"]["state"] == "mixed"
    assert changes(agent)["base"]["state"] == "own"


def test_unverified_nested_journal_is_not_read_or_repaired(repo):
    child = repo / "sub"
    child.mkdir()
    adopt_kvist(child)
    write(writer(child), "child", "data", "test")
    journal = child / ".kvist" / "change_journal.json"
    original = journal.read_bytes()
    journal.with_suffix(".json.bak").write_bytes(original)
    journal.write_bytes(b"invalid")
    outer = writer(repo)
    assert changes(outer)["sub/data"]["state"] == "unknown"
    assert journal.read_bytes() == b"invalid"
    journal.write_bytes(original)
    (child / ".kvist" / "owner").write_bytes(b"invalid")
    assert changes(outer)["sub/data"]["state"] == "unknown"


def test_unknown_staged_edit_and_new_file_at_same_path(repo):
    agent = writer(repo)
    write(agent, "one", "base", None)
    git(repo, "add", "--", "base")
    (repo / "base").write_bytes(b"external")
    rows = agent.change_ownership("one")["files"]
    assert rows == [{"path": "base", "state": "unknown", "staged": {"state": "unknown"}}]


def test_non_root_does_not_query_parent_git(repo, monkeypatch):
    nested = repo / "sub"
    nested.mkdir()
    adopt_kvist(nested)
    agent = writer(nested)
    monkeypatch.setattr(agent._terminal, "run", lambda *a, **kw: pytest.fail("must not query parent Git"))
    report = agent.change_ownership()
    assert report == {"complete": False, "files": []}
    assert "Не удалось" in describe(report, True)


def test_stdio_ownership_is_localized_and_does_not_replace_changes(repo):
    from kernel import main

    agent = SimpleNamespace(executor=writer(repo), _state=SimpleNamespace(response_language="ru"))
    write(agent.executor, "one", "base", "change\n")
    ctx = SimpleNamespace(session=SimpleNamespace(agent=agent), args=["ownership"])
    result = main.STDIO_COMMANDS["changes"](ctx)
    assert result.ok and "base — эта сессия (alpha)" in result.message
    ctx.args = []
    assert "+change" in main.STDIO_COMMANDS["changes"](ctx).message


def test_sha256_and_old_journal(repo):
    import json

    from kernel.session.change_journal import blob_ids, journal_path

    agent = writer(repo)
    write(agent, "one", "base", "change")
    oid = blob_ids(b"base\n")[1]
    status = f"1 .M N... 100644 100644 100644 {oid} {oid} base\0"
    assert classify_status(repo, status, "alpha", "one")["files"][0]["state"] == "own"
    path = journal_path(repo)
    document = json.loads(path.read_bytes())
    document["baseline"]["base"]["session_changes"] = [{"session": "alpha", "diff": "legacy"}]
    path.write_text(json.dumps(document), encoding="utf-8")
    assert changes(agent)["base"]["state"] == "unknown"


def test_fifty_sessions_share_one_journal_read_and_five_warning_slots(repo, monkeypatch):
    import json

    from kernel.session import change_ownership
    from kernel.session.change_journal import blob_ids, journal_path

    adopt_kvist(repo)
    agent = writer(repo)
    document = {"baseline": {}}
    for index in range(50):
        name = f"file-{index:02d}"
        (repo / name).write_bytes(b"new")
        change = {"session": f"session-{index}", "run": f"task-{index}", "written_ns": index + 1,
                  "before": [], "after": blob_ids(b"new")}
        document["baseline"][name] = {"session_changes": [change]}
    journal_path(repo).write_text(json.dumps(document), encoding="utf-8")
    reads = []
    read = change_ownership.read_private_bytes

    def count_reads(path, **kwargs):
        reads.append(path)
        return read(path, **kwargs)

    monkeypatch.setattr(change_ownership, "read_private_bytes", count_reads)
    report = agent.change_ownership("current")
    assert reads == [journal_path(repo)]
    assert report["complete"] and len(report["files"]) == 50
    assert all(row["state"] == "other" for row in report["files"])
    warning = caution(report)
    assert warning.count("other session") == 5 and "Partial list" in warning
