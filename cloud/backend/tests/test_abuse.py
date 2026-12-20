# -*- coding: utf-8 -*-
from __future__ import annotations

import dataclasses
import logging
from datetime import UTC, datetime, timedelta

import pytest
from conftest import make_machine, make_subscription, make_task, make_user

from kvist_cloud import abuse
from kvist_cloud.llm_auth import Caller
from kvist_cloud.llm_catalog import catalog
from kvist_cloud.models import ApiKey, ModelCall

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_state():
    abuse._in_flight.clear()
    abuse._vendor_warned.clear()
    abuse._kill_logged_at = None
    abuse._flagged_tasks.clear()
    abuse._held_micros.clear()
    yield
    abuse._in_flight.clear()


@pytest.fixture
def spec():
    return next(m for m in catalog().models.values() if m.vendor == "anthropic")


@pytest.fixture
def other_spec(spec):
    return next(m for m in catalog().models.values() if m.vendor != spec.vendor)


@pytest.fixture
def user(db):
    return make_user(db)


@pytest.fixture
def task(db, user):
    return make_task(db, user, make_machine(db, user))


def task_caller(user, task) -> Caller:
    return Caller(user_id=user.id, task_id=task.id, api_key_id=None, models=frozenset())


def make_key(db, user, name="k") -> ApiKey:
    key = ApiKey(user_id=user.id, name=name, prefix="kvk_abcd", key_hash=name * 64)
    db.add(key)
    db.flush()
    return key


def sdk_caller(user, key) -> Caller:
    return Caller(user_id=user.id, task_id=None, api_key_id=key.id, models=frozenset())


def add_call(db, user, *, task=None, key=None, at=NOW, cost=0, vendor="anthropic", prefix="", ip=""):
    db.add(ModelCall(user_id=user.id, task_id=task.id if task else None, api_key_id=key.id if key else None,
                     model_id="m", vendor=vendor, cost_micros=cost, prefix_hash=prefix, client_ip=ip,
                     created_at=at))
    db.flush()


def run(db, settings, caller, spec, prefix="p", ip="1.1.1.1", now=NOW):
    return abuse.admit(db, settings, caller, spec, prefix, ip, now)


def with_settings(settings, **changes):
    return dataclasses.replace(settings, **changes)


# --- 1. kill switch ---------------------------------------------------------------------------------------

def test_kill_switch_boundary(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=10.0)
    add_call(db, user, cost=9_999_999, at=NOW - timedelta(minutes=5))
    assert run(db, s, task_caller(user, task), spec) is None
    add_call(db, user, cost=1, at=NOW - timedelta(minutes=5))
    error = run(db, s, task_caller(user, task), spec)
    assert (error.status, error.code) == (503, "llm_paused")


def test_kill_switch_ignores_spend_older_than_an_hour(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1.0)
    add_call(db, user, cost=5_000_000, at=NOW - timedelta(minutes=61))
    assert run(db, s, task_caller(user, task), spec) is None


def test_kill_switch_counts_everyones_spend_and_hits_any_caller(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1.0)
    stranger = make_user(db, "other", 2)
    add_call(db, stranger, cost=1_000_000, at=NOW - timedelta(minutes=1))
    key = make_key(db, user)
    assert run(db, s, task_caller(user, task), spec).code == "llm_paused"
    assert run(db, s, sdk_caller(user, key), spec).code == "llm_paused"


def test_kill_switch_logs_once_per_ten_minutes(db, settings, spec, user, task, caplog):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1.0)
    add_call(db, user, cost=2_000_000, at=NOW - timedelta(minutes=1))
    caller = task_caller(user, task)
    with caplog.at_level(logging.ERROR, logger="kvist_cloud"):
        run(db, s, caller, spec)
        run(db, s, caller, spec, now=NOW + timedelta(minutes=9))
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
        run(db, s, caller, spec, now=NOW + timedelta(minutes=10))
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2


# --- 2. vendor monthly cap --------------------------------------------------------------------------------

def vendor_settings(settings, spec, usd=100.0):
    return with_settings(settings, llm_vendor_monthly_caps_usd={spec.vendor: usd}, llm_hourly_spend_cap_usd=1e9)


def test_vendor_cap_boundary_and_resume_date(db, settings, spec, user, task):
    s = vendor_settings(settings, spec)
    add_call(db, user, cost=99_999_999, vendor=spec.vendor, at=NOW - timedelta(days=5))
    assert run(db, s, task_caller(user, task), spec) is None
    add_call(db, user, cost=1, vendor=spec.vendor, at=NOW - timedelta(days=5))
    error = run(db, s, task_caller(user, task), spec)
    assert (error.status, error.code) == (503, "vendor_paused")
    assert error.extra["resumes_on"] == "2027-01-01"
    assert "2027-01-01" in error.message


def test_vendor_cap_resumes_in_february_after_december_year_end(db, settings, spec, user, task):
    s = vendor_settings(settings, spec, 1.0)
    add_call(db, user, cost=1_000_000, vendor=spec.vendor, at=datetime(2026, 1, 15, tzinfo=UTC))
    jan = datetime(2026, 1, 20, tzinfo=UTC)
    assert run(db, s, task_caller(user, task), spec, now=jan).extra["resumes_on"] == "2026-02-01"


def test_vendor_cap_is_per_calendar_month_and_per_vendor(db, settings, spec, other_spec, user, task):
    s = vendor_settings(settings, spec, 1.0)
    add_call(db, user, cost=5_000_000, vendor=spec.vendor, at=datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
    assert run(db, s, task_caller(user, task), spec) is None  # last month does not count
    add_call(db, user, cost=5_000_000, vendor=spec.vendor, at=NOW - timedelta(days=1))
    assert run(db, s, task_caller(user, task), other_spec) is None  # another vendor is unaffected
    assert run(db, s, task_caller(user, task), spec).code == "vendor_paused"


def test_vendor_cap_independent_of_caller_kind(db, settings, spec, user, task):
    s = vendor_settings(settings, spec, 1.0)
    add_call(db, user, cost=1_000_000, vendor=spec.vendor, at=NOW - timedelta(days=1))
    key = make_key(db, user)
    assert run(db, s, sdk_caller(user, key), spec).code == "vendor_paused"
    assert run(db, s, task_caller(user, task), spec).code == "vendor_paused"


def test_vendor_cap_unset_means_no_cap(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1e9)
    add_call(db, user, cost=10**12, vendor=spec.vendor, at=NOW - timedelta(days=1))
    assert run(db, s, task_caller(user, task), spec) is None


def test_vendor_cap_warns_once_at_70_and_90(db, settings, spec, user, task, caplog):
    s = vendor_settings(settings, spec, 100.0)
    caller = task_caller(user, task)
    with caplog.at_level(logging.WARNING, logger="kvist_cloud"):
        add_call(db, user, cost=69_000_000, vendor=spec.vendor, at=NOW - timedelta(days=1))
        run(db, s, caller, spec)
        assert not [r for r in caplog.records if "monthly cap" in r.getMessage()]
        add_call(db, user, cost=1_000_000, vendor=spec.vendor, at=NOW - timedelta(days=1))
        run(db, s, caller, spec)
        run(db, s, caller, spec)
        assert len([r for r in caplog.records if "70%" in r.getMessage()]) == 1
        add_call(db, user, cost=20_000_000, vendor=spec.vendor, at=NOW - timedelta(days=1))
        run(db, s, caller, spec)
        assert len([r for r in caplog.records if "90%" in r.getMessage()]) == 1
        assert len([r for r in caplog.records if "70%" in r.getMessage()]) == 1


# --- 3. frozen ---------------------------------------------------------------------------------------------

def test_frozen_key_boundary(db, settings, spec, user):
    key = make_key(db, user)
    key.frozen_until = NOW + timedelta(seconds=1)
    error = run(db, settings, sdk_caller(user, key), spec)
    assert (error.status, error.code) == (403, "key_frozen")
    key.frozen_until = NOW
    assert run(db, settings, sdk_caller(user, key), spec) is None


def test_frozen_task(db, settings, spec, user, task):
    task.llm_frozen = True
    error = run(db, settings, task_caller(user, task), spec)
    assert (error.status, error.code) == (403, "task_frozen")


# --- 4. resale ---------------------------------------------------------------------------------------------

def test_many_conversation_starts_flag_a_task_in_the_log_but_never_freeze_it(db, settings, spec, user, task, caplog):
    caller = task_caller(user, task)
    for i in range(abuse.TASK_MAX_PREFIXES):
        add_call(db, user, task=task, prefix=f"p{i}", at=NOW - timedelta(minutes=10))
    with caplog.at_level(logging.WARNING, logger="kvist_cloud"):
        assert run(db, settings, caller, spec, prefix="new1") is None
        assert run(db, settings, caller, spec, prefix="new2") is None  # still allowed, and the log line is once
    flagged = [r for r in caplog.records if "flagged" in r.getMessage()]
    assert len(flagged) == 1 and str(task.id) in flagged[0].getMessage() and str(user.id) in flagged[0].getMessage()
    db.refresh(task)
    assert task.llm_frozen is False


def test_a_busy_honest_task_with_a_dozen_helper_conversations_is_not_flagged(db, settings, spec, user, task, caplog):
    for i in range(12):
        add_call(db, user, task=task, prefix=f"p{i}", at=NOW - timedelta(minutes=10))
    with caplog.at_level(logging.WARNING, logger="kvist_cloud"):
        assert run(db, settings, task_caller(user, task), spec, prefix="p12") is None
    assert not [r for r in caplog.records if "flagged" in r.getMessage()]


def test_a_frozen_task_is_paused_so_it_stops_paying(db, settings, spec, user, task):
    from kvist_cloud.models import TaskStatus

    task.llm_frozen = True
    assert task.status == TaskStatus.RUNNING
    assert run(db, settings, task_caller(user, task), spec).code == "task_frozen"
    db.refresh(task)
    assert task.status == TaskStatus.PAUSED and task.status_reason == "task_frozen"


def test_task_prefixes_outside_the_hour_or_other_tasks_do_not_count(db, settings, spec, user, task):
    other = make_task(db, user, make_machine(db, user))
    for i in range(20):
        add_call(db, user, task=task, prefix=f"old{i}", at=NOW - timedelta(minutes=61))
        add_call(db, user, task=other, prefix=f"o{i}", at=NOW - timedelta(minutes=1))
    assert run(db, settings, task_caller(user, task), spec) is None
    db.refresh(task)
    assert task.llm_frozen is False


def test_key_ip_boundary_freeze_for_24h_then_expires(db, settings, spec, user):
    key = make_key(db, user)
    caller = sdk_caller(user, key)
    start = NOW - timedelta(hours=2)
    for i in range(abuse.KEY_MAX_IPS - 1):
        add_call(db, user, key=key, ip=f"10.0.{i // 200}.{i % 200}", at=start)
    assert run(db, settings, caller, spec, ip="9.9.9.9") is None  # the limit with the current one
    assert run(db, settings, caller, spec, ip="10.0.0.1") is None
    add_call(db, user, key=key, ip="9.9.9.9", at=NOW - timedelta(minutes=1))  # the gateway records the call
    error = run(db, settings, caller, spec, ip="9.9.9.10")  # the 11th
    assert (error.status, error.code) == (403, "key_frozen")
    db.refresh(key)
    assert key.frozen_until == NOW + timedelta(hours=24)
    assert key.frozen_reason
    # still frozen just before it ends, even from a known address
    assert run(db, settings, caller, spec, ip="10.0.0.1", now=NOW + timedelta(hours=23)).code == "key_frozen"
    # after 24 h the freeze is over and the old addresses have left the window
    assert run(db, settings, caller, spec, ip="10.0.0.1", now=NOW + timedelta(hours=24, seconds=1)) is None


def test_ipv6_privacy_addresses_of_one_subscriber_count_as_one_address(db, settings, spec, user):
    key = make_key(db, user)
    for i in range(abuse.KEY_MAX_IPS * 2):
        add_call(db, user, key=key, ip=f"2001:db8:1:2:{i:x}::1", at=NOW - timedelta(hours=1))
    assert run(db, settings, sdk_caller(user, key), spec, ip="2001:db8:1:2:ffff::9") is None
    # different /64s do count
    for i in range(abuse.KEY_MAX_IPS + 1):
        add_call(db, user, key=key, ip=f"2001:db8:{i + 10:x}::1", at=NOW - timedelta(hours=1))
    assert run(db, settings, sdk_caller(user, key), spec, ip="2001:db8:1:2:ffff::9").code == "key_frozen"


def test_key_ips_of_other_keys_do_not_count(db, settings, spec, user):
    key, other = make_key(db, user), make_key(db, user, "o")
    for i in range(30):
        add_call(db, user, key=other, ip=f"10.0.1.{i}", at=NOW - timedelta(hours=1))
    assert run(db, settings, sdk_caller(user, key), spec) is None


# --- 5. rate -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("plan", "limit"), [("start", 60), ("pro", 60), ("max", 240)])
def test_sdk_rate_by_plan(db, settings, spec, user, plan, limit):
    make_subscription(db, user, plan)
    key = make_key(db, user)
    for _ in range(limit - 1):
        add_call(db, user, key=key, at=NOW - timedelta(seconds=30))
    assert run(db, settings, sdk_caller(user, key), spec) is None  # this call is the last allowed
    add_call(db, user, key=key, at=NOW - timedelta(seconds=30))
    error = run(db, settings, sdk_caller(user, key), spec)
    assert (error.status, error.code) == (429, "rate_limited")


def test_sdk_rate_is_per_account_across_keys_and_ignores_older_calls(db, settings, spec, user):
    make_subscription(db, user, "start")
    first, second = make_key(db, user), make_key(db, user, "s")
    for _ in range(40):
        add_call(db, user, key=first, at=NOW - timedelta(seconds=10))
    for _ in range(20):
        add_call(db, user, key=second, at=NOW - timedelta(seconds=10))
    assert run(db, settings, sdk_caller(user, first), spec).code == "rate_limited"
    # older than 60 s does not count
    later = NOW + timedelta(seconds=51)
    assert run(db, settings, sdk_caller(user, first), spec, now=later) is None


def test_task_rate_boundary_and_tasks_do_not_share(db, settings, spec, user, task):
    other = make_task(db, user, make_machine(db, user))
    for _ in range(299):
        add_call(db, user, task=task, at=NOW - timedelta(seconds=5))
    assert run(db, settings, task_caller(user, task), spec) is None
    add_call(db, user, task=task, at=NOW - timedelta(seconds=5))
    assert run(db, settings, task_caller(user, task), spec).code == "rate_limited"
    assert run(db, settings, task_caller(user, other), spec) is None


# --- order -------------------------------------------------------------------------------------------------

def test_order_of_checks(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1.0, llm_vendor_monthly_caps_usd={spec.vendor: 1.0})
    task.llm_frozen = True
    for _ in range(400):
        add_call(db, user, task=task, cost=10, at=NOW - timedelta(seconds=5))
    caller = task_caller(user, task)
    # nothing is over yet: frozen wins over rate
    assert run(db, s, caller, spec).code == "task_frozen"
    add_call(db, user, cost=1_000_000, vendor=spec.vendor, at=NOW - timedelta(seconds=5))
    assert run(db, s, caller, spec).code == "llm_paused"  # kill switch beats vendor cap and frozen
    s2 = with_settings(s, llm_hourly_spend_cap_usd=1e9)
    assert run(db, s2, caller, spec).code == "vendor_paused"  # vendor cap beats frozen
    s3 = with_settings(s2, llm_vendor_monthly_caps_usd={})
    assert run(db, s3, caller, spec).code == "task_frozen"  # frozen beats rate
    task.llm_frozen = False
    assert run(db, s3, caller, spec).code == "rate_limited"


def test_key_resale_is_checked_before_rate(db, settings, spec, user):
    key = make_key(db, user)
    for i in range(abuse.KEY_MAX_IPS + 1):
        add_call(db, user, key=key, ip=f"10.1.0.{i}", at=NOW - timedelta(seconds=5))
    assert run(db, settings, sdk_caller(user, key), spec, ip="10.1.0.1").code == "key_frozen"


# --- concurrency -------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("plan", "limit"), [("start", 4), ("pro", 4), ("max", 16)])
def test_sdk_concurrency_per_plan(user, plan, limit):
    caller = Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset())
    assert all(abuse.enter(caller, plan) for _ in range(limit))
    assert abuse.enter(caller, plan) is False
    abuse.leave(caller)
    assert abuse.enter(caller, plan) is True


def test_sdk_concurrency_is_per_account_across_keys(user):
    one = Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset())
    two = Caller(user_id=user.id, task_id=None, api_key_id=2, models=frozenset())
    assert all(abuse.enter(one, "start") for _ in range(4))
    assert abuse.enter(two, "start") is False


def test_task_concurrency_is_per_task_and_ignores_plan(user, task, db):
    other = make_task(db, user, make_machine(db, user))
    caller = task_caller(user, task)
    assert all(abuse.enter(caller, "start") for _ in range(8))
    assert abuse.enter(caller, "max") is False
    assert abuse.enter(task_caller(user, other), "start") is True


def test_task_and_sdk_slots_are_separate(user, task):
    caller = task_caller(user, task)
    sdk = Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset())
    assert all(abuse.enter(caller, "start") for _ in range(8))
    assert abuse.enter(sdk, "start") is True


def test_unmatched_leave_cannot_go_negative(user):
    caller = Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset())
    abuse.leave(caller)
    abuse.leave(caller)
    assert all(abuse.enter(caller, "start") for _ in range(4))
    assert abuse.enter(caller, "start") is False  # limit still 4, not 6


# --- calls in flight count towards the spend caps ------------------------------------------------------------------

def test_the_kill_switch_counts_calls_in_flight(db, settings, spec, user, task):
    s = with_settings(settings, llm_hourly_spend_cap_usd=1.0)
    caller = task_caller(user, task)
    abuse.hold(spec.vendor, 600_000)
    assert run(db, s, caller, spec) is None
    abuse.hold("deepseek", 400_000)  # any vendor counts for the hourly switch
    assert run(db, s, caller, spec).code == "llm_paused"
    abuse.release("deepseek", 400_000)
    assert run(db, s, caller, spec) is None
    add_call(db, user, cost=400_000, at=NOW - timedelta(minutes=5))  # settled spend adds to the held one
    assert run(db, s, caller, spec).code == "llm_paused"


def test_the_vendor_cap_counts_only_that_vendors_calls_in_flight(db, settings, spec, other_spec, user, task):
    s = with_settings(settings, llm_vendor_monthly_caps_usd={spec.vendor: 1.0}, llm_hourly_spend_cap_usd=1e9)
    caller = task_caller(user, task)
    abuse.hold(other_spec.vendor, 5_000_000)
    assert run(db, s, caller, spec) is None
    abuse.hold(spec.vendor, 1_000_000)
    assert run(db, s, caller, spec).code == "vendor_paused"
    abuse.release(spec.vendor, 1_000_000)
    assert run(db, s, caller, spec) is None


def test_release_cannot_go_negative_and_clears_the_entry():
    abuse.release("anthropic", 5)
    abuse.hold("anthropic", 10)
    abuse.release("anthropic", 10)
    assert abuse._held() == 0 and "anthropic" not in abuse._held_micros


# --- failed token attempts -----------------------------------------------------------------------------------------

def test_failed_tokens_block_the_address_for_a_minute_and_ipv6_counts_by_64(monkeypatch):
    abuse._failed_tokens.clear()
    now = [1000.0]
    monkeypatch.setattr(abuse, "_clock", lambda: now[0])
    for i in range(abuse.FAILED_TOKENS_PER_MINUTE):
        assert not abuse.token_attempts_blocked("2001:db8::1")
        abuse.note_failed_token(f"2001:db8::{i + 1:x}")  # every one a different address of one /64
    assert abuse.token_attempts_blocked("2001:db8::ffff")
    assert not abuse.token_attempts_blocked("2001:db8:1::1")
    now[0] += abuse.FAILED_TOKEN_WINDOW + 1
    assert not abuse.token_attempts_blocked("2001:db8::1")
    abuse._failed_tokens.clear()
