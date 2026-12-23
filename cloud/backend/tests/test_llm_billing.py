# -*- coding: utf-8 -*-
"""Reservations, settlement and overage of built-in model calls."""
from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest
from conftest import make_machine, make_subscription, make_task, make_user
from sqlalchemy import select

from kvist_cloud import db as dbmod
from kvist_cloud import ledger
from kvist_cloud.errors import ApiError
from kvist_cloud.llm_auth import Caller
from kvist_cloud.llm_billing import (
    MIN_OUTPUT_TOKENS,
    MIN_THINKING_OUTPUT_TOKENS,
    CallMeta,
    apply_overage,
    drop_dead_reservations,
    fit_output,
    reserve,
    reserved_seconds,
    settle,
)
from kvist_cloud.llm_catalog import Usage, catalog, micros_for_seconds
from kvist_cloud.llm_wire import Prepared
from kvist_cloud.models import LedgerEntry, LedgerKind, LlmReservation, ModelCall, Subscription

SPEC = catalog().models["claude-sonnet-5-5"]  # k = 40, output 10 micro-USD per token
ANCHOR = catalog().anchor_usd_per_base_hour
META = CallMeta(prefix_hash="abc", client_ip="203.0.113.7", duration_ms=5)


def prepared(max_tokens: int) -> Prepared:
    # 10 micro-USD a token: 4861 tokens = 48 610 micro-USD = 1000 base seconds.
    return Prepared(body={}, model_id=SPEC.id, stream=True, max_tokens=max_tokens, input_estimate=0, prefix_hash="")


ONE_KILO = prepared(4861)


@pytest.fixture
def world(db):
    user = make_user(db)
    sub = make_subscription(db, user, "trial")
    machine = make_machine(db, user)
    task = make_task(db, user, machine)
    task.model_id, task.model_coef = SPEC.id, SPEC.coef
    db.flush()
    return user, sub, machine, task


def task_caller(user, task) -> Caller:
    return Caller(user_id=user.id, task_id=task.id, api_key_id=None, models=frozenset({SPEC.id}))


def sdk_caller(user) -> Caller:
    return Caller(user_id=user.id, task_id=None, api_key_id=7, models=frozenset({SPEC.id}))


def spend(db, user, sub, kind, seconds, at):
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=kind, seconds=-seconds,
                       created_at=at))
    db.flush()


# -- reserve ---------------------------------------------------------------------------------


def test_reserve_holds_seconds_and_returns_id(db, world):
    user, _, _, task = world
    now = dbmod.utcnow()
    rid = reserve(db, task_caller(user, task), SPEC, ONE_KILO, now)
    assert isinstance(rid, int)
    assert db.get(LlmReservation, rid).seconds == 1000
    assert reserved_seconds(db, user.id, now) == 1000


def test_sdk_reservation_is_times_the_penalty(db, world):
    user, *_ = world
    rid = reserve(db, sdk_caller(user), SPEC, ONE_KILO, dbmod.utcnow())
    assert db.get(LlmReservation, rid).seconds == 3000


def test_refused_when_balance_is_short(db, world):
    user, _, _, task = world
    result = reserve(db, task_caller(user, task), SPEC, prepared(48611 * 2), dbmod.utcnow())  # 20 000 s > 18 000
    assert isinstance(result, ApiError) and (result.status, result.code) == (402, "hours_exhausted")


def test_two_parallel_reservations_may_not_sum_past_the_balance(db, world):
    user, _, _, task = world
    now = dbmod.utcnow()
    big = prepared(48611)  # 10 000 s of 18 000
    assert isinstance(reserve(db, task_caller(user, task), SPEC, big, now), int)
    second = reserve(db, task_caller(user, task), SPEC, big, now)
    assert isinstance(second, ApiError) and second.code == "hours_exhausted"
    assert reserved_seconds(db, user.id, now) == 10000


def test_a_reservation_is_never_aged_out(db, world):
    """O1: a call may run for an hour; its row keeps holding the hours and is never deleted by a later reserve."""
    user, _, _, task = world
    now = dbmod.utcnow()
    old = LlmReservation(user_id=user.id, seconds=10000, created_at=now - timedelta(minutes=20))
    db.add(old)
    db.flush()
    assert reserved_seconds(db, user.id, now) == 10000
    assert isinstance(reserve(db, task_caller(user, task), SPEC, ONE_KILO, now), int)
    assert sorted(row.seconds for row in db.scalars(select(LlmReservation))) == [1000, 10000]


def test_a_twenty_minute_call_is_charged_in_full(db, world):
    user, _, _, task = world
    caller = task_caller(user, task)
    start = dbmod.utcnow() - timedelta(minutes=20)
    first = reserve(db, caller, SPEC, ONE_KILO, start)
    second = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())  # a later call must not delete the first's row
    assert db.get(LlmReservation, first) is not None
    settle(db, first, caller, SPEC, Usage(output_tokens=1000), "ok", META)
    assert len(calls(db)) == 1 and calls(db)[0].cost_micros == 10_000
    assert db.get(task.__class__, task.id).llm_cost_micros == 10_000
    assert db.get(LlmReservation, second) is not None


def test_drop_dead_reservations_clears_the_table(db, world):
    user, *_ = world
    db.add(LlmReservation(user_id=user.id, seconds=5, created_at=dbmod.utcnow()))
    db.flush()
    assert drop_dead_reservations(db) == 1
    assert reserved_seconds(db, user.id, dbmod.utcnow()) == 0


def test_no_subscription_is_refused(db):
    user = make_user(db)
    result = reserve(db, sdk_caller(user), SPEC, ONE_KILO, dbmod.utcnow())
    assert isinstance(result, ApiError) and result.code == "hours_exhausted"


def test_another_persons_reservations_do_not_count(db, world):
    user, _, _, task = world
    other = make_user(db, "other", 2)
    make_subscription(db, other, "trial")
    now = dbmod.utcnow()
    db.add(LlmReservation(user_id=other.id, seconds=17000, created_at=now))
    db.flush()
    assert isinstance(reserve(db, task_caller(user, task), SPEC, ONE_KILO, now), int)


# -- the new payer's daily cap ---------------------------------------------------------------


@pytest.fixture
def payer(db):
    user = make_user(db, "payer", 5)
    sub = make_subscription(db, user, "pro")  # 540 000 s; a third = 180 000 s
    return user, sub


def test_new_payer_is_capped_at_a_third_per_day(db, payer):
    user, sub = payer
    now = dbmod.utcnow()
    spend(db, user, sub, LedgerKind.SDK, 179_500, now - timedelta(hours=1))
    result = reserve(db, sdk_caller(user), SPEC, ONE_KILO, now)  # + 3000 s
    assert isinstance(result, ApiError) and (result.status, result.code) == (402, "new_account_daily_limit")


def test_the_cap_counts_calls_in_flight(db, payer):
    """O7: three reservations of about 80 000 s must not all fit under a 180 000 s cap."""
    user, _ = payer
    now = dbmod.utcnow()
    big = prepared(129_627)  # about 80 000 s with the SDK penalty
    results = [reserve(db, sdk_caller(user), SPEC, big, now) for _ in range(3)]
    assert [isinstance(r, int) for r in results] == [True, True, False]
    assert results[2].code == "new_account_daily_limit"


def test_new_payer_inside_the_cap_is_served(db, payer):
    user, sub = payer
    now = dbmod.utcnow()
    spend(db, user, sub, LedgerKind.MODEL_OVERAGE, 100_000, now - timedelta(hours=1))
    assert isinstance(reserve(db, sdk_caller(user), SPEC, ONE_KILO, now), int)


def test_spending_older_than_a_day_is_not_counted(db, payer):
    user, sub = payer
    now = dbmod.utcnow()
    spend(db, user, sub, LedgerKind.SDK, 179_500, now - timedelta(hours=25))
    assert isinstance(reserve(db, sdk_caller(user), SPEC, ONE_KILO, now), int)


def test_task_clock_time_counts_only_for_built_in_models(db, payer):
    user, sub = payer
    machine = make_machine(db, user)
    own = make_task(db, user, machine)
    built = make_task(db, user, machine)
    built.model_id = SPEC.id
    db.flush()
    now = dbmod.utcnow()
    for task in (own, built):
        db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.USAGE,
                           seconds=-179_500, task_id=task.id, created_at=now - timedelta(hours=1)))
    db.flush()
    # Only the built-in task's 179 500 s count: 179 500 + 3000 > 180 000.
    assert reserve(db, sdk_caller(user), SPEC, ONE_KILO, now).code == "new_account_daily_limit"
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.USAGE,
                       seconds=-1, task_id=own.id, created_at=now))
    db.flush()


def test_cap_lifts_after_three_days(db):
    now = dbmod.utcnow()
    user = make_user(db, "old", 8)
    sub = Subscription(user_id=user.id, plan="pro", status="active", current_period_start=now - timedelta(hours=1),
                       current_period_end=now + timedelta(days=30))
    db.add(sub)
    db.flush()
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.GRANT, seconds=540_000,
                       reason="pro plan hours", created_at=now - timedelta(days=3, minutes=1)))
    db.flush()
    spend(db, user, sub, LedgerKind.SDK, 179_500, now - timedelta(hours=1))
    assert isinstance(reserve(db, sdk_caller(user), SPEC, ONE_KILO, now), int)


def test_a_renewal_does_not_reopen_the_cap(db):
    now = dbmod.utcnow()
    user = make_user(db, "renewed", 9)
    old = Subscription(user_id=user.id, plan="pro", status="active", current_period_start=now - timedelta(days=40),
                       current_period_end=now - timedelta(days=10))
    db.add(old)
    db.flush()
    db.add(LedgerEntry(user_id=user.id, period_start=old.current_period_start, kind=LedgerKind.GRANT, seconds=540_000,
                       reason="pro plan hours", created_at=now - timedelta(days=40)))
    sub = make_subscription(db, user, "pro")  # this month's grant, created now
    spend(db, user, sub, LedgerKind.SDK, 179_500, now - timedelta(hours=1))
    assert isinstance(reserve(db, sdk_caller(user), SPEC, ONE_KILO, now), int)


def test_a_trial_is_not_a_payment(db):
    user = make_user(db, "trialist", 6)
    sub = make_subscription(db, user, "trial")  # wallet 18 000 s, a third = 6000 s
    now = dbmod.utcnow()
    spend(db, user, sub, LedgerKind.SDK, 5900, now - timedelta(hours=1))
    assert isinstance(reserve(db, sdk_caller(user), SPEC, ONE_KILO, now), int)  # would be refused if counted


# -- settle ----------------------------------------------------------------------------------


def calls(db):
    return list(db.scalars(select(ModelCall)))


def test_settle_task_call_adds_cost_and_closes_reservation(db, world):
    user, _, _, task = world
    caller = task_caller(user, task)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, Usage(output_tokens=1000), "ok", META)
    assert db.get(LlmReservation, rid) is None
    assert task.llm_cost_micros == 10_000
    (call,) = calls(db)
    assert (call.task_id, call.cost_micros, call.charged_seconds, call.client_ip) == (task.id, 10_000, 0, "")
    assert not list(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.SDK)))


def test_settle_twice_charges_once(db, world):
    user, _, _, task = world
    caller = task_caller(user, task)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, Usage(output_tokens=1000), "ok", META)
    settle(db, rid, caller, SPEC, Usage(output_tokens=1000), "ok", META)
    assert task.llm_cost_micros == 10_000 and len(calls(db)) == 1


def test_settle_without_usage_charges_the_whole_reservation(db, world):
    user, _, _, task = world
    caller = task_caller(user, task)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, None, "cut", META)
    assert task.llm_cost_micros == micros_for_seconds(1000, ANCHOR) == 48_611
    assert calls(db)[0].status == "cut"


def test_settle_sdk_call_takes_cost_times_penalty(db, world):
    user, sub, *_ = world
    caller = sdk_caller(user)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, Usage(output_tokens=4861), "ok", META)  # 48 610 micro-USD = 1000 s, x3
    (row,) = db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.SDK))
    assert row.seconds == -3000 and row.task_id is None
    (call,) = calls(db)
    assert (call.charged_seconds, call.cost_micros, call.client_ip) == (3000, 48_610, "203.0.113.7")
    assert ledger.balance_seconds(db, user.id) == 18000 - 3000


def test_settle_sdk_without_usage_charges_the_whole_reservation(db, world):
    user, *_ = world
    caller = sdk_caller(user)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, None, "cut", META)
    assert ledger.balance_seconds(db, user.id) == 18000 - 3000


def test_sdk_charge_never_goes_below_zero(db):
    user = make_user(db, "poor", 9)
    make_subscription(db, user, "trial", hours=0.5)  # 1800 s
    caller = sdk_caller(user)
    rid = reserve(db, caller, SPEC, prepared(1000), dbmod.utcnow())  # 10 000 micros -> 206 s x3 = 618
    assert isinstance(rid, int)
    settle(db, rid, caller, SPEC, Usage(output_tokens=100_000), "ok", META)  # far more than reserved
    assert ledger.balance_seconds(db, user.id) == 0


# -- overage ---------------------------------------------------------------------------------
# k = 40: allowance with nothing charged = micros_for_seconds(40 x 300 = 12 000 s) = 583 333 micro-USD.

ALLOWANCE = micros_for_seconds(12_000, ANCHOR)


def overage_rows(db):
    return list(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.MODEL_OVERAGE)))


def test_cost_inside_the_headroom_pays_nothing(db, world):
    _, _, _, task = world
    task.llm_cost_micros = ALLOWANCE
    apply_overage(db, task, dbmod.utcnow())
    assert ALLOWANCE == 583_333 and not overage_rows(db) and task.llm_overage_seconds == 0


def test_excess_up_to_one_and_a_half_is_charged_at_cost(db, world):
    _, _, _, task = world
    task.llm_cost_micros = ALLOWANCE + 4861  # 100 s of cost
    apply_overage(db, task, dbmod.utcnow())
    (row,) = overage_rows(db)
    assert row.seconds == -100 and row.task_id == task.id and task.llm_overage_seconds == 100


def test_the_one_and_a_half_boundary(db, world):
    _, _, _, task = world
    task.llm_cost_micros = ALLOWANCE + 291_666  # exactly 0.5 x allowance of excess: all at cost
    apply_overage(db, task, dbmod.utcnow())
    assert task.llm_overage_seconds == 6000  # ceil(291 666 / 48.61)
    task.llm_cost_micros += 1  # one micro-USD past it is x3 (ceil to 1 s)
    apply_overage(db, task, dbmod.utcnow())
    assert task.llm_overage_seconds == 6000 + 3


def test_above_the_boundary_is_times_three(db, world):
    _, _, _, task = world
    task.llm_cost_micros = ALLOWANCE + 291_666 + 97_222  # penal 97 222 micro-USD = 2000 s
    apply_overage(db, task, dbmod.utcnow())
    assert task.llm_overage_seconds == 6000 + 3 * 2000


def test_time_already_charged_raises_the_allowance(db, world):
    user, sub, machine, task = world
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.USAGE,
                       seconds=-12_000, task_id=task.id))
    db.flush()
    task.llm_cost_micros = 2 * ALLOWANCE - 1  # allowance is now 24 000 s worth = 1 166 666
    apply_overage(db, task, dbmod.utcnow())
    assert not overage_rows(db)


def test_overage_is_charged_as_a_delta(db, world):
    _, _, _, task = world
    now = dbmod.utcnow()
    task.llm_cost_micros = ALLOWANCE + 4861
    apply_overage(db, task, now)
    apply_overage(db, task, now)  # nothing new
    task.llm_cost_micros = ALLOWANCE + 9722  # 200 s in all
    apply_overage(db, task, now)
    assert [row.seconds for row in overage_rows(db)] == [-100, -100]


def refund_rows(db):
    return list(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.REFUND)))


def test_overage_is_given_back_when_the_allowance_catches_up(db, world):
    """O12: an early burst (cost 1000 s above the allowance) is repaid by the time charged afterwards."""
    user, sub, _, task = world
    now = dbmod.utcnow()
    task.llm_cost_micros = ALLOWANCE + 48_610  # 1000 s of cost above the allowance
    apply_overage(db, task, now)
    assert task.llm_overage_seconds == 1000 and ledger.balance_seconds(db, user.id) == 17000
    # 1000 s charged raise the allowance by 1000 s of cost: the whole excess is covered again.
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.USAGE,
                       seconds=-1000, task_id=task.id))
    db.flush()
    apply_overage(db, task, now)
    (row,) = refund_rows(db)
    assert row.seconds == 1000 and row.task_id == task.id and task.llm_overage_seconds == 0
    assert ledger.balance_seconds(db, user.id) == 18000 - 1000
    apply_overage(db, task, now)  # idempotent
    assert len(refund_rows(db)) == 1


def test_a_partial_catch_up_gives_back_only_the_difference(db, world):
    user, sub, _, task = world
    now = dbmod.utcnow()
    task.llm_cost_micros = ALLOWANCE + 48_610
    apply_overage(db, task, now)
    db.add(LedgerEntry(user_id=user.id, period_start=sub.current_period_start, kind=LedgerKind.USAGE,
                       seconds=-400, task_id=task.id))
    db.flush()
    apply_overage(db, task, now)
    assert [r.seconds for r in refund_rows(db)] == [400] and task.llm_overage_seconds == 600


def test_the_heartbeat_gives_overage_back(db, world):
    """The time charged by a heartbeat is what catches the allowance up, so the give-back runs there too."""
    user, sub, machine, task = world
    task.llm_cost_micros = ALLOWANCE + 48_610
    apply_overage(db, task, dbmod.utcnow())
    machine.last_beat_second, machine.last_beat_running = 1000, [task.id]
    db.flush()
    result = ledger.record_heartbeat(db, machine, [task.id], 1020, 60)  # 20 s x 40 = 800 s charged -> allowance +800 s
    assert result.billed_seconds == 800 and [r.seconds for r in refund_rows(db)] == [800]
    assert result.balance_seconds == ledger.balance_seconds(db, user.id) == 18000 - 1000 - 800 + 800


def test_overage_is_capped_at_the_balance(db, world):
    user, sub, _, task = world
    task.llm_cost_micros = ALLOWANCE + 48_610 * 100  # 100 000 s of cost above the allowance
    apply_overage(db, task, dbmod.utcnow())
    assert ledger.balance_seconds(db, user.id) == 0 and task.llm_overage_seconds == 18000
    assert not ledger.has_hours(db, user.id)  # the existing exhausted flow takes it from here


def test_settle_applies_overage_and_task_time_stays_usage_only(db, world):
    user, _, _, task = world
    caller = task_caller(user, task)
    rid = reserve(db, caller, SPEC, ONE_KILO, dbmod.utcnow())
    settle(db, rid, caller, SPEC, Usage(output_tokens=60_000), "ok", META)  # 600 000 micro-USD
    assert task.llm_overage_seconds > 0
    assert ledger.task_used_seconds(db, task.id) == 0
    assert ledger.balance_seconds(db, user.id) == 18000 - task.llm_overage_seconds


def test_startup_drops_reservations_left_by_a_dead_process(app_factory, engine):
    from fastapi.testclient import TestClient

    from kvist_cloud.db import make_session_factory, session_scope

    factory = make_session_factory(engine)
    with session_scope(factory) as db:
        user = make_user(db)
        db.add(LlmReservation(user_id=user.id, seconds=5, created_at=dbmod.utcnow()))
    with TestClient(app_factory()):  # entering runs the lifespan
        pass
    with session_scope(factory) as db:
        assert db.scalar(select(LlmReservation)) is None


# -- fit_output: a call asks for no longer an answer than the hours pay ------------------------------------------

FLASH = catalog().models["deepseek-flash"]


def core_call(spec=FLASH, input_estimate=72_000, **body) -> Prepared:
    """What Kvist's core sends first (measured): no limit of its own, so the model's whole ceiling, and 72 000 tokens
    of prompt and tools by the gateway's estimate."""
    return Prepared(body={"max_tokens": spec.max_output, **body}, model_id=spec.id, stream=True,
                    max_tokens=spec.max_output, input_estimate=input_estimate, prefix_hash="")


def ask(db, caller, spec=FLASH, call=None):
    call, now = call or core_call(spec), dbmod.utcnow()
    fit_output(db, caller, spec, call, now)
    return reserve(db, caller, spec, call, now), call


def flash_world(db, plan="trial", hours=None):
    user = make_user(db)
    make_subscription(db, user, plan, hours=hours)
    task = make_task(db, user, make_machine(db, user))
    task.model_id, task.model_coef = FLASH.id, FLASH.coef
    db.flush()
    return user, task


def test_a_preview_pays_for_calls_side_by_side(db):
    """75 minutes of wallet: the model's whole ceiling would hold 55 of them for one call and refuse the second."""
    user, task = flash_world(db, hours=1.25)
    for _ in range(3):
        held, call = ask(db, task_caller(user, task))
        assert isinstance(held, int) and call.max_tokens >= MIN_OUTPUT_TOKENS
        assert call.body["max_tokens"] == call.max_tokens  # the vendor is given the limit that was held for
    assert reserved_seconds(db, user.id, dbmod.utcnow()) <= 4500


def test_the_hours_left_are_usable_almost_to_the_end(db):
    user, task = flash_world(db, hours=700 / 3600)
    held, call = ask(db, task_caller(user, task))
    assert isinstance(held, int) and call.max_tokens == MIN_OUTPUT_TOKENS


def test_too_little_for_a_useful_answer_is_still_a_refusal(db):
    user, task = flash_world(db, hours=600 / 3600)
    refused, _ = ask(db, task_caller(user, task))
    assert isinstance(refused, ApiError) and refused.code == "hours_exhausted"


def test_an_expensive_model_works_on_the_trial_and_on_a_new_payers_first_day(db):
    user, task = flash_world(db)
    assert isinstance(ask(db, task_caller(user, task), SPEC)[0], int)
    payer = make_user(db, "payer", 2)
    make_subscription(db, payer, "start")  # its first grant is a moment old: a third of the hours a day
    fable = catalog().models["claude-fable-5-2"]
    caller = task_caller(payer, make_task(db, payer, make_machine(db, payer)))
    assert isinstance(ask(db, caller, fable, core_call(fable, thinking={"type": "adaptive"}))[0], int)


def test_a_thinking_budget_keeps_room_for_the_answer(db):
    user, task = flash_world(db, hours=3)
    call = core_call(SPEC, thinking={"type": "enabled", "budget_tokens": 10_000})
    held, call = ask(db, task_caller(user, task), SPEC, call)
    assert isinstance(held, int) and call.max_tokens == 10_000 + MIN_OUTPUT_TOKENS


def test_a_remote_machines_key_is_fitted_and_a_persons_own_tool_is_not(db):
    user = make_user(db)
    make_subscription(db, user, "remote")
    ledger.purchase(db, user.id, 8000, "Hour pack (test)")
    tool = sdk_caller(user)
    refused, call = ask(db, tool)
    assert isinstance(refused, ApiError) and call.max_tokens == FLASH.max_output
    machine = Caller(user_id=user.id, task_id=None, api_key_id=7, models=tool.models, machine_id=1)
    held, call = ask(db, machine)
    assert isinstance(held, int) and call.max_tokens < FLASH.max_output


@pytest.mark.parametrize(("body", "least"), [
    ({"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}}, MIN_THINKING_OUTPUT_TOKENS),
    ({"thinking": {"type": "enabled"}, "reasoning_effort": "high"}, MIN_THINKING_OUTPUT_TOKENS),  # what DeepSeek gets
    ({"reasoning_effort": "low"}, MIN_THINKING_OUTPUT_TOKENS),
    ({"thinking": {"type": "disabled"}}, MIN_OUTPUT_TOKENS),
    ({"reasoning_effort": "none"}, MIN_OUTPUT_TOKENS),
    ({}, MIN_OUTPUT_TOKENS),
])
def test_a_thought_without_a_budget_does_not_take_the_answers_room(db, body, least):
    """With 8192 for both, a thought can fill the limit: the core asks again and the person pays twice."""
    user, task = flash_world(db, hours=1000 / 3600)
    held, call = ask(db, task_caller(user, task), call=core_call(**body))
    assert isinstance(held, int) and call.max_tokens == least


def test_the_same_code_says_whether_the_refusal_passes_by_itself(db):
    user, task = flash_world(db, hours=1.25)
    caller = task_caller(user, task)
    while isinstance(refusal := ask(db, caller)[0], int):
        pass
    assert (refusal.status, refusal.code) == (429, "hours_exhausted")
    spend(db, user, ledger.current_subscription(db, user.id), LedgerKind.USAGE, 4000, dbmod.utcnow())
    refusal, _ = ask(db, caller)
    assert (refusal.status, refusal.code) == (402, "hours_exhausted")


def test_the_daily_limit_says_so_too(db, payer):
    user, sub = payer
    now = dbmod.utcnow()
    big = prepared(129_627)  # about 80 000 s with the SDK penalty, of 180 000 s a day
    for _ in range(2):
        reserve(db, sdk_caller(user), SPEC, big, now)
    refusal = reserve(db, sdk_caller(user), SPEC, big, now)
    assert (refusal.status, refusal.code) == (429, "new_account_daily_limit")
    spend(db, user, sub, LedgerKind.SDK, 110_000, now)
    refusal = reserve(db, sdk_caller(user), SPEC, big, now)
    assert (refusal.status, refusal.code) == (402, "new_account_daily_limit")


def test_a_model_whose_answers_cost_nothing_is_left_alone(db):
    user, task = flash_world(db)
    free = dataclasses.replace(FLASH, prices=dataclasses.replace(FLASH.prices, output=0))
    held, call = ask(db, task_caller(user, task), free)
    assert isinstance(held, int) and call.max_tokens == FLASH.max_output
