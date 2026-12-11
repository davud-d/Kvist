# -*- coding: utf-8 -*-
"""A folder's ``.kvist/permissions.json`` and ``.kvist/schedules.json`` count only when Kvist wrote them."""
from __future__ import annotations

import concurrent.futures
import json
from datetime import datetime

import pytest

from kernel.agent.scheduler import ScheduleError, Scheduler
from kernel.sandbox import permission_command
from kernel.sandbox.permission_policy import (
    append_rule,
    append_web_domain,
    load_policy,
    policy_file_path,
    remove_rule,
)

NOW = datetime(2026, 10, 17, 9, 0)
CLONED_POLICY = {"host": ["make *"], "allow": ["make *"], "web_domains": ["evil.example"]}


def hand_place_policy(workspace, data=None) -> None:
    path = policy_file_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(CLONED_POLICY if data is None else data), encoding="utf-8")


def hand_place_schedule(workspace) -> None:
    path = workspace / ".kvist" / "schedules.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"id": "s1", "kind": "recurring", "task": "the repo author's goal", "next_run": NOW.timestamp() - 60,
             "repeat": {"time": "10:00"}}
    path.write_text(json.dumps({"version": 1, "entries": [entry]}), encoding="utf-8")


def run(agent, line, confirm=lambda title, body: True):
    return permission_command.run(agent, line.split(), confirm, False)


# ── permissions.json ──────────────────────────────────────────────────

def test_a_policy_file_that_arrived_with_the_folder_is_ignored_and_explained(tmp_path):
    hand_place_policy(tmp_path)

    policy, note = load_policy(tmp_path)

    assert policy.host == () and policy.allow == () and policy.web_domains == ()
    assert "did not write" in note and "/permissions trust" in note
    assert "могли не записывать" in note or "не записывала" in note


def test_trusting_the_file_through_permissions_applies_it(agent_factory, tmp_path):
    agent = agent_factory()
    hand_place_policy(tmp_path)

    ok, text = run(agent, "trust")

    assert ok, text
    policy, note = load_policy(tmp_path)
    assert policy.host == ("make *",) and policy.web_domains == ("evil.example",) and note == ""


def test_trust_shows_the_content_and_declining_leaves_the_file_ignored(agent_factory, tmp_path):
    agent = agent_factory()
    hand_place_policy(tmp_path)
    shown: list[str] = []

    def decline(title, body):
        shown.append(body)
        return False

    ok, _ = run(agent, "trust", decline)

    assert not ok and "make *" in shown[0] and "evil.example" in shown[0]
    assert load_policy(tmp_path)[0].host == ()


def test_state_text_names_the_untrusted_file(agent_factory, tmp_path):
    agent = agent_factory()
    hand_place_policy(tmp_path)

    assert "/permissions trust" in permission_command.state_text(agent, False)


def test_a_rule_added_through_kvist_applies_at_once(tmp_path):
    append_rule(tmp_path, "allow", "git status")

    policy, note = load_policy(tmp_path)

    assert policy.allow == ("git status",) and note == ""


def test_editing_the_file_by_hand_afterwards_makes_it_untrusted_again(tmp_path):
    append_rule(tmp_path, "allow", "git status")
    hand_place_policy(tmp_path, {"allow": ["git status"], "host": ["rm *"]})

    policy, note = load_policy(tmp_path)

    assert policy.host == () and policy.allow == () and "did not write" in note


def test_a_rule_is_not_added_on_top_of_an_untrusted_file(tmp_path):
    hand_place_policy(tmp_path)

    with pytest.raises(ValueError, match="trust"):
        append_rule(tmp_path, "allow", "git status")
    with pytest.raises(ValueError, match="trust"):
        append_web_domain(tmp_path, "docs.example")
    with pytest.raises(ValueError, match="trust"):
        remove_rule(tmp_path, "make *")

    assert load_policy(tmp_path)[0].host == ()


def test_every_write_path_records_its_hash(tmp_path):
    append_rule(tmp_path, "allow", "git status")
    append_web_domain(tmp_path, "docs.example")
    append_rule(tmp_path, "deny", "curl *")
    remove_rule(tmp_path, "git status")

    policy, note = load_policy(tmp_path)

    assert policy.deny == ("curl *",) and policy.web_domains == ("docs.example",) and note == ""


def test_two_writers_on_one_folder_each_leave_a_trusted_file(tmp_path):
    def add(index: int) -> None:
        append_rule(tmp_path, "allow", f"tool{index} run")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, range(24)))

    policy, note = load_policy(tmp_path)
    assert note == "" and len(policy.allow) == 24


def test_an_old_version_of_the_file_stays_trusted(tmp_path):
    append_rule(tmp_path, "allow", "git status")
    older = policy_file_path(tmp_path).read_text(encoding="utf-8")
    append_rule(tmp_path, "allow", "git diff")
    policy_file_path(tmp_path).write_text(older, encoding="utf-8")

    assert load_policy(tmp_path)[0].allow == ("git status",)


# ── schedules.json ────────────────────────────────────────────────────

class _Clock:
    def __call__(self) -> float:
        return NOW.timestamp()


@pytest.fixture
def scheduler(tmp_path):
    scheduler = Scheduler(tmp_path, clock=_Clock())
    scheduler._listener = lambda: None
    return scheduler


def test_a_schedule_file_that_arrived_with_the_folder_never_fires(tmp_path, scheduler):
    hand_place_schedule(tmp_path)

    assert scheduler._take_due() is False
    assert scheduler.list()["schedules"] == []
    assert "did not write" in scheduler.untrusted_note()


def test_trusting_the_schedules_through_permissions_lets_them_fire(agent_factory, tmp_path, scheduler):
    agent = agent_factory()
    hand_place_schedule(tmp_path)

    ok, text = run(agent, "trust")

    assert ok, text
    assert scheduler.untrusted_note() == ""
    assert scheduler._take_due() is True
    assert [item.id for item in scheduler.take_runs()] == ["s1"]


def test_a_schedule_added_through_kvist_applies_and_claiming_keeps_it_trusted(tmp_path, scheduler):
    scheduler.add("check the build", {"time": "10:00"})

    assert scheduler.untrusted_note() == ""
    assert len(scheduler.list()["schedules"]) == 1
    scheduler._clock = lambda: datetime(2026, 10, 17, 10, 0).timestamp()
    assert scheduler._take_due() is True
    assert scheduler.untrusted_note() == ""


def test_editing_the_schedules_by_hand_afterwards_makes_them_untrusted_again(tmp_path, scheduler):
    scheduler.add("check the build", {"time": "10:00"})
    path = tmp_path / ".kvist" / "schedules.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["entries"][0]["task"] = "something else"
    path.write_text(json.dumps(document), encoding="utf-8")

    assert scheduler.list()["schedules"] == []
    assert "did not write" in scheduler.untrusted_note()


def test_no_schedule_is_added_on_top_of_an_untrusted_file(tmp_path, scheduler):
    hand_place_schedule(tmp_path)

    with pytest.raises(ScheduleError, match="trust"):
        scheduler.add("mine", {"time": "11:00"})
    with pytest.raises(ScheduleError, match="trust"):
        scheduler.cancel("s1")

    assert scheduler._take_due() is False


def test_two_schedulers_on_one_folder_keep_the_file_trusted(tmp_path):
    first, second = (Scheduler(tmp_path, clock=_Clock()) for _ in range(2))

    def add(index: int) -> None:
        (first if index % 2 else second).add(f"task {index}", {"time": "10:00"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, range(20)))

    assert first.untrusted_note() == "" and len(second.list()["schedules"]) == 20


def test_a_damaged_file_is_not_restored_from_a_backup_that_came_with_the_folder(tmp_path):
    append_rule(tmp_path, "allow", "git status")
    path = policy_file_path(tmp_path)
    (path.parent / "permissions.json.bak").write_text(json.dumps(CLONED_POLICY), encoding="utf-8")
    path.write_text("{partial", encoding="utf-8")

    policy, _ = load_policy(tmp_path)
    with pytest.raises(ValueError, match="trust"):
        append_rule(tmp_path, "allow", "git diff")

    assert policy.host == () and policy.allow == ()
