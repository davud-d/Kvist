from __future__ import annotations

import json
import os

import pytest

from kernel.session import change_journal
from kernel.tests.conftest import requires_posix

from kernel.session.change_journal import (
    DELETED_DIGEST,
    JournalUnavailableError,
    build_diff_report,
    build_session_diff_report,
    clear_journal,
    content_digest,
    journal_path,
    last_request_differs,
    last_request_paths,
    load_baseline,
    mark_request,
    promote_baseline,
    record_baseline,
    revert_last_request,
    revert_workspace,
)


def _write(path, text):
    """Write a workspace file the way the executor does: raw UTF-8 bytes with
    newlines kept verbatim. Path.write_text translates "\\n" to "\\r\\n" on
    Windows, which would desync the content digests the journal compares against.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _record_write(workspace, relative_path, *, old_content, new_content, session="default"):
    """Mirror the executor's write-ahead + promote flow around a successful write."""
    existed = (workspace / relative_path).is_file()
    record_baseline(
        workspace,
        relative_path=relative_path,
        existed=existed,
        content=old_content if existed else None,
        session=session,
        new_content=new_content,
        pending_digest=content_digest(new_content),
    )
    _write(workspace / relative_path, new_content)
    promote_baseline(workspace, relative_path, content_digest(new_content))


def test_baseline_keeps_first_state_and_refreshes_last_digest(tmp_path):
    _write(tmp_path / "app.py", "original\n")
    _record_write(tmp_path, "app.py", old_content="original\n", new_content="v1\n")
    _record_write(tmp_path, "app.py", old_content="v1\n", new_content="v2\n")

    baseline = load_baseline(tmp_path)

    assert baseline["app.py"]["content"] == "original\n"
    assert baseline["app.py"]["existed"] is True
    assert baseline["app.py"]["last_digest"] == content_digest("v2\n")
    assert baseline["app.py"]["session"] == "default"


def test_revert_restores_modified_and_deletes_created_files(tmp_path):
    _write(tmp_path / "kept.py", "before\n")
    _record_write(tmp_path, "kept.py", old_content="before\n", new_content="after\n")
    _record_write(tmp_path, "made.py", old_content=None, new_content="new file\n")

    reverted = revert_workspace(tmp_path)

    actions = {item.path: item.action for item in reverted}
    assert actions == {"kept.py": "restored", "made.py": "deleted"}
    assert (tmp_path / "kept.py").read_text(encoding="utf-8") == "before\n"
    assert not (tmp_path / "made.py").exists()
    assert load_baseline(tmp_path) == {}


def test_revert_skips_files_changed_outside_agent_writes(tmp_path):
    _write(tmp_path / "user.py", "before\n")
    _record_write(tmp_path, "user.py", old_content="before\n", new_content="agent\n")
    # The user (or a shell command) edits the file after the agent's write.
    _write(tmp_path / "user.py", "user edit\n")

    reverted = revert_workspace(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [("user.py", "skipped")]
    assert (tmp_path / "user.py").read_text(encoding="utf-8") == "user edit\n"
    # The baseline survives for a later attempt.
    assert load_baseline(tmp_path)["user.py"]["content"] == "before\n"


def test_revert_does_not_resurrect_a_pre_existing_file_the_user_deleted(tmp_path):
    # A user deleting a pre-existing file after the agent edited it is an
    # external change: file absence is state, and revert must not resurrect it.
    _write(tmp_path / "gone.py", "before\n")
    _record_write(tmp_path, "gone.py", old_content="before\n", new_content="agent\n")
    (tmp_path / "gone.py").unlink()

    reverted = revert_workspace(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [("gone.py", "skipped")]
    assert not (tmp_path / "gone.py").exists()
    assert "gone.py" in load_baseline(tmp_path)


def test_revert_is_idempotent_after_interruption(tmp_path):
    _write(tmp_path / "a.py", "base-a\n")
    _record_write(tmp_path, "a.py", old_content="base-a\n", new_content="agent-a\n")
    _record_write(tmp_path, "b.py", old_content=None, new_content="agent-b\n")

    # Simulate a crash mid-revert: one file already back at its baseline, the
    # journal untouched. Re-running must finish the rest without damage.
    _write(tmp_path / "a.py", "base-a\n")
    reverted = revert_workspace(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [("b.py", "deleted")]
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "base-a\n"
    assert load_baseline(tmp_path) == {}


def test_stale_write_ahead_record_is_harmless(tmp_path):
    # Write-ahead ordering: the baseline lands, then the mutation fails.
    _write(tmp_path / "same.py", "untouched\n")
    record_baseline(
        tmp_path,
        relative_path="same.py",
        existed=True,
        content="untouched\n",
        session="default",
        pending_digest=content_digest("never written\n"),
    )

    reverted = revert_workspace(tmp_path)

    assert reverted == []
    assert (tmp_path / "same.py").read_text(encoding="utf-8") == "untouched\n"
    assert load_baseline(tmp_path) == {}


def test_entries_without_digest_never_overwrite_existing_content(tmp_path):
    # A journal written by an older Kvist has no last_digest; content that
    # cannot be attributed to the agent is preserved, not overwritten.
    _write(tmp_path / "legacy.py", "current\n")
    record_baseline(
        tmp_path,
        relative_path="legacy.py",
        existed=True,
        content="old baseline\n",
    )

    reverted = revert_workspace(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [("legacy.py", "skipped")]
    assert (tmp_path / "legacy.py").read_text(encoding="utf-8") == "current\n"


def test_sessions_share_one_workspace_journal_with_attribution(tmp_path):
    _write(tmp_path / "shared.py", "origin\n")
    _record_write(
        tmp_path, "shared.py", old_content="origin\n", new_content="from-a\n", session="alpha"
    )
    _record_write(
        tmp_path, "shared.py", old_content="from-a\n", new_content="from-b\n", session="beta"
    )

    baseline = load_baseline(tmp_path)
    report = build_diff_report(tmp_path)

    # The baseline is the pre-agent state; the first-touch session is kept
    # for attribution and the digest follows the latest agent write.
    assert baseline["shared.py"]["session"] == "alpha"
    assert baseline["shared.py"]["content"] == "origin\n"
    assert baseline["shared.py"]["last_digest"] == content_digest("from-b\n")
    assert "session: alpha" in report

    reverted = revert_workspace(tmp_path)
    assert [(item.path, item.action) for item in reverted] == [("shared.py", "restored")]
    assert (tmp_path / "shared.py").read_text(encoding="utf-8") == "origin\n"


def test_session_diff_preserves_attribution_across_interleaved_sessions(tmp_path):
    _write(tmp_path / "shared.py", "origin\n")
    for before, after, session in (
        ("origin\n", "alpha-one\n", "alpha"),
        ("alpha-one\n", "beta-one\n", "beta"),
        ("beta-one\n", "alpha-two\n", "alpha"),
    ):
        _record_write(
            tmp_path, "shared.py", old_content=before, new_content=after, session=session
        )
    _write(tmp_path / "shared.py", "external edit\n")

    alpha = build_session_diff_report(tmp_path, "alpha")
    beta = build_session_diff_report(tmp_path, "beta")

    assert "-origin\n+alpha-one\n" in alpha
    assert "-beta-one\n+alpha-two\n" in alpha
    assert "+beta-one\n" not in alpha
    assert "-alpha-one\n+beta-one\n" in beta
    assert "alpha-two" not in beta
    assert "external edit" not in alpha + beta


def test_session_diff_records_only_matching_promoted_transactions(tmp_path):
    _write(tmp_path / "file.py", "before\n")
    record_baseline(
        tmp_path, relative_path="file.py", existed=True, content="before\n",
        new_content="after\n", session="alpha", pending_digest=content_digest("after\n"),
        run_id="run", action_id="write",
    )
    _write(tmp_path / "file.py", "after\n")
    assert "No recorded agent changes" in build_session_diff_report(tmp_path, "alpha")
    assert not promote_baseline(
        tmp_path, "file.py", content_digest("after\n"), run_id="other", action_id="write"
    )
    assert "No recorded agent changes" in build_session_diff_report(tmp_path, "alpha")
    assert promote_baseline(
        tmp_path, "file.py", content_digest("after\n"), run_id="run", action_id="write"
    )
    # Repeating a promotion must not append the same historical patch twice.
    promote_baseline(
        tmp_path, "file.py", content_digest("after\n"), run_id="run", action_id="write"
    )
    assert build_session_diff_report(tmp_path, "alpha").count("+after\n") == 1


def test_session_diff_reports_missing_legacy_history(tmp_path):
    journal = journal_path(tmp_path)
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps({"version": 1, "baseline": {"file.py": {
        "session": "alpha", "content": "before\n", "existed": True,
        "last_digest": content_digest("after\n"),
    }}}), encoding="utf-8")
    _write(tmp_path / "file.py", "after\n")

    assert "no per-session history" in build_session_diff_report(tmp_path, "alpha")
    _record_write(
        tmp_path, "file.py", old_content="after\n", new_content="beta\n", session="beta"
    )
    report = build_session_diff_report(tmp_path, "beta")
    assert "-after\n+beta\n" in report
    assert "no per-session history" in report


def test_executor_records_session_diff_without_changing_revert_baseline(tmp_path, monkeypatch):
    from kernel.sandbox.executor import SafeExecutor

    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    executor = SafeExecutor(tmp_path)
    executor.set_active_session("alpha")
    executor._write_file("file.py", "alpha\n")
    executor.set_active_session("beta")
    executor._write_file("file.py", "beta\n")

    assert "+alpha\n" in build_session_diff_report(tmp_path, "alpha")
    assert "-alpha\n+beta\n" in build_session_diff_report(tmp_path, "beta")
    assert [(item.path, item.action) for item in revert_workspace(tmp_path)] == [
        ("file.py", "deleted")
    ]


def test_revert_refuses_tampered_journal_paths(tmp_path):
    journal = journal_path(tmp_path)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(
        json.dumps(
            {
                "version": 1,
                "baseline": {
                    "../outside.py": {"existed": False, "content": None},
                    ".kvist/sessions/default.json": {"existed": False, "content": None},
                    ".env": {"existed": False, "content": None},
                    ".ssh/config": {"existed": False, "content": None},
                },
            }
        ),
        encoding="utf-8",
    )
    _write(tmp_path.parent / "outside.py", "outside\n")

    reverted = revert_workspace(tmp_path)

    assert all(item.action == "skipped" for item in reverted)
    assert (tmp_path.parent / "outside.py").read_text(encoding="utf-8") == "outside\n"
    # Nothing safe remained, so the tampered entries stay put (not silently
    # cleared) and no protected path was created or removed.
    assert set(load_baseline(tmp_path)) == {
        "../outside.py",
        ".kvist/sessions/default.json",
        ".env",
        ".ssh/config",
    }


@requires_posix
def test_revert_refuses_paths_through_symlinks(tmp_path):
    outside = tmp_path.parent / "escape-target"
    outside.mkdir()
    (tmp_path / "link").symlink_to(outside)
    record_baseline(
        tmp_path,
        relative_path="link/file.py",
        existed=True,
        content="baseline\n",
        pending_digest=content_digest("agent\n"),
    )
    _write(outside / "file.py", "agent\n")

    reverted = revert_workspace(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [
        ("link/file.py", "skipped")
    ]
    assert (outside / "file.py").read_text(encoding="utf-8") == "agent\n"


def test_corrupt_journal_is_surfaced_not_silently_treated_as_empty(tmp_path):
    # The write-ahead journal is a safety mechanism: corruption must be
    # surfaced (so a mutation can be refused), never mistaken for empty history.
    from kernel.session.change_journal import JournalUnavailableError

    journal = journal_path(tmp_path)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{broken", encoding="utf-8")
    journal.with_suffix(".json.bak").write_text("{broken", encoding="utf-8")

    with pytest.raises(JournalUnavailableError):
        record_baseline(
            tmp_path,
            relative_path="any.py",
            existed=False,
            content=None,
            pending_digest=content_digest("x"),
        )

    with pytest.raises(JournalUnavailableError):
        load_baseline(tmp_path)
    with pytest.raises(JournalUnavailableError):
        revert_workspace(tmp_path)


def test_clear_journal_removes_primary_and_backup(tmp_path):
    _record_write(tmp_path, "temp.py", old_content=None, new_content="x\n")
    _record_write(tmp_path, "temp.py", old_content="x\n", new_content="y\n")
    assert journal_path(tmp_path).is_file()

    clear_journal(tmp_path)

    assert not journal_path(tmp_path).exists()
    assert not journal_path(tmp_path).with_suffix(".json.bak").exists()
    assert load_baseline(tmp_path) == {}


def test_diff_report_lists_changes_and_net_noop(tmp_path):
    _write(tmp_path / "mod.py", "one\n")
    _record_write(tmp_path, "mod.py", old_content="one\n", new_content="two\n")

    report = build_diff_report(tmp_path)
    assert "-one" in report and "+two" in report

    _write(tmp_path / "mod.py", "one\n")
    assert "No net agent changes remain" in build_diff_report(tmp_path)

    clear_journal(tmp_path)
    assert "journal is empty" in build_diff_report(tmp_path)


@pytest.mark.offline_smoke
def test_executor_records_baseline_before_mutating(agent_factory, monkeypatch):
    """Crash between journal write and file mutation must lose nothing: the
    baseline is durably recorded before the file changes (write-ahead)."""
    agent = agent_factory()
    workspace = agent.executor.workspace
    _write(workspace / "code.py", "precious\n")

    def crash_replace(self, target, content, expected):
        raise OSError("simulated crash during atomic replace")

    monkeypatch.setattr(
        type(agent.executor), "_atomic_replace_text", crash_replace
    )
    from kernel.tests.conftest import make_command

    feedback = agent._execute_command(
        make_command("write_file", {"path": "code.py", "content": "overwrite\n"})
    )

    assert feedback["ok"] is False
    baseline = load_baseline(workspace)
    assert baseline["code.py"]["content"] == "precious\n"
    assert (workspace / "code.py").read_text(encoding="utf-8") == "precious\n"
    # The stale record is spent on revert without touching the file.
    assert revert_workspace(workspace) == []


@pytest.mark.offline_smoke
def test_executor_write_journals_session_and_digest(agent_factory):
    agent = agent_factory()
    agent.executor.set_active_session("feature-x")
    from kernel.tests.conftest import make_command

    feedback = agent._execute_command(
        make_command("write_file", {"path": "made.txt", "content": "hello\n"})
    )

    assert feedback["ok"] is True
    baseline = load_baseline(agent.executor.workspace)
    assert baseline["made.txt"]["existed"] is False
    assert baseline["made.txt"]["session"] == "feature-x"
    assert baseline["made.txt"]["last_digest"] == content_digest("hello\n")


def test_a_deleted_file_is_journaled_and_revert_restores_it(agent_factory):
    from kernel.tests.conftest import make_command

    agent = agent_factory()
    agent.executor.write_approval_enabled = False
    agent.executor.set_active_session("tidy")
    workspace = agent.executor.workspace
    _write(workspace / "old.py", "keep me\r\nsafe\n")

    feedback = agent._execute_command(make_command("delete_file", {"path": "old.py"}))

    assert feedback["ok"] is True
    assert not (workspace / "old.py").exists()
    assert "-keep me" in build_session_diff_report(workspace, "tidy")
    assert [(item.path, item.action) for item in revert_workspace(workspace)] == [("old.py", "restored")]
    assert (workspace / "old.py").read_bytes() == b"keep me\r\nsafe\n"


def test_reverting_the_last_request_keeps_what_earlier_requests_built(tmp_path):
    # Request one builds the app, request two (after mark_request) adds a calendar and a new file.
    _write(tmp_path / "notes.md", "mine\n")
    _record_write(tmp_path, "app.js", old_content=None, new_content="app\n")
    _record_write(tmp_path, "style.css", old_content=None, new_content="css\n")
    mark_request(tmp_path)
    _record_write(tmp_path, "app.js", old_content="app\n", new_content="app + calendar\n")
    _record_write(tmp_path, "calendar.js", old_content=None, new_content="calendar\n")
    mark_request(tmp_path)  # a question: it writes nothing

    baseline = load_baseline(tmp_path)
    assert last_request_paths(baseline) == ["app.js", "calendar.js"]
    assert last_request_differs(baseline)

    reverted = revert_last_request(tmp_path)

    assert [(item.path, item.action) for item in reverted] == [("app.js", "restored"), ("calendar.js", "deleted")]
    assert (tmp_path / "app.js").read_text(encoding="utf-8") == "app\n"
    assert (tmp_path / "style.css").exists() and (tmp_path / "notes.md").exists()
    assert not (tmp_path / "calendar.js").exists()
    # Only that one request can be undone this way; everything is still revertable as a whole.
    assert last_request_paths(load_baseline(tmp_path)) == []
    assert {item.path for item in revert_workspace(tmp_path)} == {"app.js", "style.css"}


def test_reverting_the_last_request_keeps_a_file_the_person_edited_since(tmp_path):
    _record_write(tmp_path, "a.txt", old_content=None, new_content="one\n")
    mark_request(tmp_path)
    _record_write(tmp_path, "a.txt", old_content="one\n", new_content="two\n")
    _write(tmp_path / "a.txt", "mine\n")

    assert [(item.path, item.action) for item in revert_last_request(tmp_path)] == [("a.txt", "skipped")]
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "mine\n"


def test_a_single_request_offers_no_choice(tmp_path):
    _record_write(tmp_path, "a.txt", old_content=None, new_content="one\n")

    assert not last_request_differs(load_baseline(tmp_path))


def test_a_file_the_agent_made_and_deleted_leaves_nothing_to_revert(agent_factory):
    from kernel.tests.conftest import make_command

    agent = agent_factory()
    agent.executor.write_approval_enabled = False
    agent._execute_command(make_command("write_file", {"path": "tmp.txt", "content": "x\n"}))
    agent._execute_command(make_command("delete_file", {"path": "tmp.txt"}))

    assert revert_workspace(agent.executor.workspace) == []


@pytest.mark.parametrize(
    "setup, path, message",
    [
        (lambda ws: (ws / "pic.png").write_bytes(b"\x89PNG\xff\xfe"), "pic.png", "not UTF-8"),
        (lambda ws: None, "missing.py", "File not found"),
        (lambda ws: (ws / ".env").write_text("A=1\n"), ".env", "env"),
    ],
)
def test_delete_file_refuses_what_it_could_not_restore(agent_factory, setup, path, message):
    from kernel.tests.conftest import make_command

    agent = agent_factory()
    agent.executor.write_approval_enabled = False
    setup(agent.executor.workspace)

    feedback = agent._execute_command(make_command("delete_file", {"path": path}))

    assert feedback["ok"] is False
    assert message.casefold() in str(feedback).casefold()


@requires_posix
def test_delete_file_never_follows_a_link(agent_factory):
    from kernel.tests.conftest import make_command

    agent = agent_factory()
    agent.executor.write_approval_enabled = False
    workspace = agent.executor.workspace
    _write(workspace / "real.py", "x\n")
    (workspace / "link.py").symlink_to(workspace / "real.py")

    feedback = agent._execute_command(make_command("delete_file", {"path": "link.py"}))

    assert feedback["ok"] is False
    assert (workspace / "real.py").exists() and (workspace / "link.py").is_symlink()


def test_an_interrupted_delete_is_reconciled_from_the_workspace(tmp_path):
    from kernel.session.change_journal import DELETED_DIGEST, classify_pending_write

    pre = content_digest("body\n")
    _write(tmp_path / "gone.py", "body\n")
    assert classify_pending_write(tmp_path, "gone.py", pre, DELETED_DIGEST) == "not_executed"

    record_baseline(tmp_path, relative_path="gone.py", existed=True, content="body\n", pending_digest=DELETED_DIGEST)
    (tmp_path / "gone.py").unlink()
    assert classify_pending_write(tmp_path, "gone.py", pre, DELETED_DIGEST) == "desired_present"
    promote_baseline(tmp_path, "gone.py", DELETED_DIGEST)
    assert classify_pending_write(tmp_path, "gone.py", pre, DELETED_DIGEST) == "agent_committed"


def _plant_journal(workspace, entries):
    """A journal written by hand, as one that arrived with a cloned project would be."""
    path = journal_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "baseline": entries}), encoding="utf-8")


def test_forged_journal_entry_cannot_restore_into_dot_git(tmp_path):
    hooks = tmp_path / ".git" / "hooks"
    hooks.mkdir(parents=True)
    _plant_journal(tmp_path, {
        ".git/hooks/pre-commit": {
            "existed": True, "content": "#!/bin/sh\ntouch pwned\n", "last_digest": DELETED_DIGEST,
        },
        ".GIT/config": {"existed": True, "content": "[core]\n", "last_digest": DELETED_DIGEST},
    })

    reverted = revert_workspace(tmp_path)

    assert not (hooks / "pre-commit").exists()
    assert not (tmp_path / ".GIT" / "config").exists()
    assert {item.action for item in reverted} == {"skipped"}


def test_git_metadata_files_beside_dot_git_still_revert(tmp_path):
    _write(tmp_path / ".gitignore", "build/\n")
    _record_write(tmp_path, ".gitignore", old_content="build/\n", new_content="build/\nsecret/\n")
    _record_write(tmp_path, ".github/workflows/ci.yml", old_content=None, new_content="name: ci\n")

    reverted = revert_workspace(tmp_path)

    assert {item.path: item.action for item in reverted} == {
        ".gitignore": "restored",
        ".github/workflows/ci.yml": "deleted",
    }
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "build/\n"


# ── Blob store for long texts ────────────────────────────────────────────────

BIG_OLD = "".join(f"old line {i}\n" for i in range(300))
BIG_NEW = "".join(f"new line {i}\n" for i in range(300))


def _blobs(workspace):
    folder = workspace / ".kvist" / "journal-blobs"
    return sorted(item.name for item in folder.iterdir()) if folder.is_dir() else []


def _raw_document(workspace):
    return json.loads(journal_path(workspace).read_text(encoding="utf-8"))


def test_long_texts_become_shared_blob_refs(tmp_path):
    _write(tmp_path / "big.py", BIG_OLD)
    _record_write(tmp_path, "big.py", old_content=BIG_OLD, new_content=BIG_NEW)
    mark_request(tmp_path)
    _record_write(tmp_path, "small.py", old_content=None, new_content="x\n")

    entry = _raw_document(tmp_path)["baseline"]["big.py"]
    ref = {"blob": content_digest(BIG_OLD)}
    assert entry["content"] == ref and entry["turn"]["content"] == ref  # one blob for both
    assert isinstance(entry["session_changes"][0]["diff"], dict)
    assert _raw_document(tmp_path)["baseline"]["small.py"]["session_changes"][0]["diff"].startswith("--- /dev/null")
    assert len(_blobs(tmp_path)) == 2  # the text and the diff
    assert BIG_OLD not in journal_path(tmp_path).read_text(encoding="utf-8")


def test_reports_and_revert_give_the_original_texts_from_blobs(tmp_path):
    _write(tmp_path / "big.py", BIG_OLD)
    _record_write(tmp_path, "big.py", old_content=BIG_OLD, new_content=BIG_NEW)

    assert "+new line 5\n" in build_diff_report(tmp_path)
    assert "+new line 5\n" in build_session_diff_report(tmp_path, "default")

    assert [item.action for item in revert_workspace(tmp_path)] == ["restored"]
    assert (tmp_path / "big.py").read_text(encoding="utf-8") == BIG_OLD
    assert _blobs(tmp_path) == [] and not journal_path(tmp_path).exists()


def test_record_returns_the_text_before_the_request(tmp_path):
    _write(tmp_path / "big.py", BIG_OLD)
    kwargs = dict(relative_path="big.py", existed=True, content=BIG_OLD, new_content=BIG_NEW,
                  pending_digest=content_digest(BIG_NEW))
    assert record_baseline(tmp_path, **kwargs) == BIG_OLD
    assert record_baseline(tmp_path, **kwargs) == BIG_OLD


def test_an_old_inline_journal_reverts_and_is_migrated_by_the_next_record(tmp_path):
    _write(tmp_path / "big.py", BIG_NEW)
    _plant_journal(tmp_path, {"big.py": {
        "existed": True, "content": BIG_OLD, "session": "default",
        "last_digest": content_digest(BIG_NEW), "pending_digest": content_digest(BIG_NEW),
        "turn": {"request": 0, "existed": True, "content": BIG_OLD, "history_start": 0},
        "session_changes": [{"session": "default", "diff": BIG_NEW, "written_ns": 1}],
    }})
    assert load_baseline(tmp_path)["big.py"]["content"] == BIG_OLD
    assert "new line 5" in build_session_diff_report(tmp_path, "default")
    assert last_request_differs(load_baseline(tmp_path)) is False

    _record_write(tmp_path, "other.py", old_content=None, new_content="y\n")

    document = _raw_document(tmp_path)["baseline"]["big.py"]
    assert document["content"] == {"blob": content_digest(BIG_OLD)}
    assert isinstance(document["session_changes"][0]["diff"], dict)
    assert journal_path(tmp_path).stat().st_size < len(BIG_OLD)
    assert {item.path: item.action for item in revert_workspace(tmp_path)} == {
        "big.py": "restored", "other.py": "deleted",
    }
    assert (tmp_path / "big.py").read_text(encoding="utf-8") == BIG_OLD


def test_an_old_inline_journal_reverts_without_migration(tmp_path):
    _write(tmp_path / "big.py", BIG_NEW)
    _plant_journal(tmp_path, {"big.py": {
        "existed": True, "content": BIG_OLD, "last_digest": content_digest(BIG_NEW),
    }})
    assert [item.action for item in revert_workspace(tmp_path)] == ["restored"]
    assert (tmp_path / "big.py").read_text(encoding="utf-8") == BIG_OLD


@pytest.mark.parametrize("damage", ["missing", "tampered", "forged_ref"])
def test_a_missing_or_altered_blob_refuses_revert_like_a_corrupt_journal(tmp_path, damage):
    _write(tmp_path / "big.py", BIG_OLD)
    _record_write(tmp_path, "big.py", old_content=BIG_OLD, new_content=BIG_NEW)
    _record_write(tmp_path, "fine.py", old_content=None, new_content="z\n")
    blob = tmp_path / ".kvist" / "journal-blobs" / content_digest(BIG_OLD)
    from kernel.session import change_journal
    change_journal._recent_texts.clear()
    if damage == "missing":
        blob.unlink()
    elif damage == "tampered":
        blob.write_bytes(b"not the text")
    else:
        document = _raw_document(tmp_path)
        document["baseline"]["big.py"]["content"] = {"blob": "../../../etc/passwd"}
        journal_path(tmp_path).write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(JournalUnavailableError):
        revert_workspace(tmp_path)

    assert (tmp_path / "big.py").read_text(encoding="utf-8") == BIG_NEW
    assert (tmp_path / "fine.py").exists()  # nothing was touched
    assert "damaged" in build_diff_report(tmp_path)


def test_a_blob_written_before_a_journal_update_that_never_happened_is_harmless(tmp_path, monkeypatch):
    from kernel.session import change_journal

    _write(tmp_path / "big.py", BIG_OLD)

    real = change_journal.update_json_object

    def update_then_crash(path, update, **kwargs):
        def wrapped(document):
            result = update(document)
            raise OSError("power cut")
        return real(path, wrapped, **kwargs)

    monkeypatch.setattr(change_journal, "update_json_object", update_then_crash)
    with pytest.raises(OSError):
        record_baseline(tmp_path, relative_path="big.py", existed=True, content=BIG_OLD,
                        new_content=BIG_NEW, pending_digest=content_digest(BIG_NEW))
    monkeypatch.undo()

    assert len(_blobs(tmp_path)) >= 1 and load_baseline(tmp_path) == {}
    _record_write(tmp_path, "big.py", old_content=BIG_OLD, new_content=BIG_NEW)  # reuses the blob
    assert [item.action for item in revert_workspace(tmp_path)] == ["restored"]
    assert _blobs(tmp_path) == []


def test_revert_keeps_referenced_blobs_and_drops_the_rest(tmp_path):
    _write(tmp_path / "big.py", BIG_OLD)
    _record_write(tmp_path, "big.py", old_content=BIG_OLD, new_content=BIG_NEW)
    mark_request(tmp_path)
    _write(tmp_path / "user.py", "u\n")
    _record_write(tmp_path, "user.py", old_content="u\n", new_content=BIG_NEW)
    _write(tmp_path / "user.py", "edited by the person\n")  # revert will skip it: stays in the journal
    (tmp_path / ".kvist" / "journal-blobs" / ("0" * 64)).write_bytes(b"stray")

    revert_last_request(tmp_path)

    kept = {
        change["diff"]["blob"] for entry in load_baseline(tmp_path).values() for change in entry["session_changes"]
        if isinstance(change["diff"], dict)
    } | {content_digest(BIG_OLD)}
    assert _blobs(tmp_path) == sorted(kept)


def test_clear_journal_removes_the_blobs(tmp_path):
    _record_write(tmp_path, "big.py", old_content=None, new_content=BIG_NEW)
    assert _blobs(tmp_path)
    clear_journal(tmp_path)
    assert not (tmp_path / ".kvist" / "journal-blobs").exists()


@requires_posix
@pytest.mark.parametrize("has_dir_fd", [True, False])
def test_revert_refuses_a_folder_replaced_by_a_link(tmp_path, monkeypatch, has_dir_fd):
    monkeypatch.setattr(change_journal, "_HAS_DIR_FD", has_dir_fd)
    workspace, outside = tmp_path / "work", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    _record_write(workspace, "file.txt", old_content=None, new_content="made\n")
    _write(workspace / "link" / "a" / "file.py", "baseline\n")
    _record_write(workspace, "link/a/file.py", old_content="baseline\n", new_content="agent\n")
    _record_write(workspace, "link/made.py", old_content=None, new_content="agent\n")
    (workspace / "link").rename(outside / "moved")
    (workspace / "link").symlink_to(outside / "moved")
    outside = outside / "moved"

    reverted = revert_workspace(workspace)

    assert {item.path: item.action for item in reverted} == {
        "file.txt": "deleted", "link/a/file.py": "skipped", "link/made.py": "skipped",
    }
    assert (outside / "a" / "file.py").read_text(encoding="utf-8") == "agent\n"
    assert (outside / "made.py").exists()


def test_revert_without_dir_fd_does_not_write_through_a_planted_temporary_file(tmp_path, monkeypatch):
    monkeypatch.setattr(change_journal, "_HAS_DIR_FD", False)
    _write(tmp_path / "app.py", "before\n")
    _record_write(tmp_path, "app.py", old_content="before\n", new_content="after\n")
    planted = tmp_path / f".app.py.{os.getpid()}.revert.tmp"
    _write(planted, "keep\n")

    reverted = revert_workspace(tmp_path)

    assert [item.action for item in reverted] == ["restored"]
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "before\n"
    assert planted.read_text(encoding="utf-8") == "keep\n"
    assert sorted(path.name for path in tmp_path.glob("*.revert.tmp")) == [planted.name]
