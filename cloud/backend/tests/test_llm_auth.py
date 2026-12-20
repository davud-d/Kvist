# -*- coding: utf-8 -*-
"""Who may call the model gateway: forged task tokens, task state, network, SDK keys and their plans."""
from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import make_machine, make_subscription, make_task, make_user

from kvist_cloud import llm_auth, search
from kvist_cloud.db import utcnow
from kvist_cloud.llm_catalog import catalog
from kvist_cloud.models import ApiKey, Subscription, SubscriptionStatus, TaskStatus, VendorKey

LOOPBACK = "127.0.0.1"
MODEL = "deepseek-flash"


@pytest.fixture
def world(db):
    user = make_user(db)
    machine = make_machine(db, user)
    task = make_task(db, user, machine)
    task.model_id = MODEL
    db.commit()
    return user, machine, task


def _token(settings, task) -> str:
    return llm_auth.task_token(settings, task.id, task.machine_id)


def test_task_token_format_and_roundtrip(db, settings, world):
    _, machine, task = world
    token = _token(settings, task)
    assert token.startswith(f"{task.id}.{machine.id}.") and len(token.split(".")) == 3
    caller = llm_auth.resolve(db, settings, token, LOOPBACK)
    assert caller is not None and caller.task_id == task.id and not caller.is_sdk
    assert caller.models == catalog().task_models(MODEL)


def test_search_token_is_not_a_llm_token_and_back(db, settings, world):
    _, machine, task = world
    assert llm_auth.resolve(db, settings, search.search_token(settings, machine.id), LOOPBACK) is None
    llm_signature = _token(settings, task).split(".")[2]
    assert search._user_for_token(db, settings, f"{machine.id}.{llm_signature}") is None


def test_forged_task_tokens_are_refused(db, settings, world):
    user, machine, task = world
    other_machine = make_machine(db, user)
    other_task = make_task(db, user, other_machine)
    other_task.model_id = MODEL
    db.commit()
    good = _token(settings, task)
    sig = good.split(".")[2]
    forged = [
        "", ".", "..", "nonsense", f"{task.id}.{machine.id}", f"{task.id}.{machine.id}.",
        f"{task.id}.{machine.id}.{sig}.x", f"{task.id}.{machine.id}.0000",
        f"{task.id}.{machine.id}.{sig[:-1]}", f"{task.id}.{machine.id}.{sig.upper()}",
        # another task's / another machine's id with this signature
        f"{other_task.id}.{other_machine.id}.{sig}", f"{task.id}.{other_machine.id}.{sig}",
        f"{task.id}.{machine.id}.{_token(settings, other_task).split('.')[2]}",
        # unicode digits (isdigit() is true for them, int() may raise or accept)
        f"{task.id}².{machine.id}.{sig}", f"٣.{machine.id}.{sig}", f"{task.id}.{machine.id}٣.{sig}",
        f"-{task.id}.{machine.id}.{sig}", f"+{task.id}.{machine.id}.{sig}", f" {task.id}.{machine.id}.{sig}",
        f"{task.id}.{machine.id}.{sig}\n", f"99999999999999999999.{machine.id}.{sig}",
        f"{task.id}.{machine.id}.é{sig}", "kvk", "kvk_",
    ]
    for token in forged:
        assert llm_auth.resolve(db, settings, token, LOOPBACK) is None, token


def test_a_token_signed_with_another_secret_is_refused(db, settings, world):
    from dataclasses import replace

    _, _, task = world
    other = replace(settings, session_secret=settings.session_secret + "x")
    assert llm_auth.resolve(db, settings, _token(other, task), LOOPBACK) is None


@pytest.mark.parametrize("status", [TaskStatus.QUEUED, TaskStatus.DONE, TaskStatus.CANCELLED, TaskStatus.FAILED,
                                    TaskStatus.PAUSED, TaskStatus.WAITING_FOR_USER])
def test_only_starting_or_running_tasks_are_served(db, settings, world, status):
    _, _, task = world
    task.status = status
    db.commit()
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is None


@pytest.mark.parametrize("status", [TaskStatus.STARTING, TaskStatus.RUNNING])
def test_starting_and_running_are_served(db, settings, world, status):
    _, _, task = world
    task.status = status
    db.commit()
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is not None


def test_a_frozen_task_still_resolves_so_the_gateway_can_say_why(db, settings, world):
    _, _, task = world
    task.llm_frozen = True
    db.commit()
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is not None


def _punish(db, user, how):
    if how == "ban_permanent":
        user.ban_permanent = True
    elif how == "ban_until":
        user.ban_until = utcnow() + timedelta(hours=1)
    elif how == "delete_requested":
        user.delete_requested_at = utcnow()
    else:
        user.deleted_at = utcnow()
    db.commit()


@pytest.mark.parametrize("how", ["ban_permanent", "ban_until", "delete_requested", "deleted"])
def test_a_banned_or_deleting_account_has_no_task_access(db, settings, world, how):
    user, _, task = world
    _punish(db, user, how)
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is None


def test_an_expired_ban_does_not_block(db, settings, world):
    user, _, task = world
    user.ban_until = utcnow() - timedelta(seconds=1)
    db.commit()
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is not None


@pytest.mark.parametrize("model_id", ["", "no-such-model"])
def test_a_task_without_a_served_model_is_refused(db, settings, world, model_id):
    _, _, task = world
    task.model_id = model_id
    db.commit()
    assert llm_auth.resolve(db, settings, _token(settings, task), LOOPBACK) is None


@pytest.mark.parametrize("peer", ["8.8.8.8", "2001:db8::1", "", "garbage", "999.1.1.1", "127.0.0.1/8", "10.0.0.1%eth0",
                                  "::ffff:8.8.8.8", None])
def test_a_peer_outside_the_networks_or_unparsable_is_refused(db, settings, world, peer):
    _, _, task = world
    assert llm_auth.resolve(db, settings, _token(settings, task), peer) is None


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "10.1.2.3", "192.168.0.9", "172.20.0.1", "::ffff:10.0.0.5"])
def test_a_peer_inside_the_networks_is_served(db, settings, world, peer):
    _, _, task = world
    assert llm_auth.resolve(db, settings, _token(settings, task), peer) is not None


def _sdk_user(db, plan="start"):
    user = make_user(db, login="sdk", github_id=2)
    make_subscription(db, user, plan)
    return user


def _key(db, user, **fields) -> str:
    raw = "kvk_" + "a" * 43 + str(len(fields)) + user.github_login
    db.add(ApiKey(user_id=user.id, name="k", prefix=raw[:12], key_hash=llm_auth.key_hash(raw), **fields))
    db.commit()
    return raw


@pytest.mark.parametrize("plan", ["start", "pro", "max"])
def test_an_sdk_key_on_a_paid_plan_gets_the_models_of_vendors_with_a_key(db, settings, plan):
    user = _sdk_user(db, plan)
    raw = _key(db, user)
    db.add(VendorKey(vendor="deepseek", key_enc="sealed"))
    db.commit()
    caller = llm_auth.resolve(db, settings, raw, "8.8.8.8")  # SDK keys come from anywhere
    assert caller is not None and caller.is_sdk and caller.user_id == user.id and caller.task_id is None
    assert caller.models == frozenset(s.id for s in catalog().models.values() if s.vendor == "deepseek")


def test_no_model_is_open_to_personal_keys_before_the_operator_pastes_a_vendor_key(db, settings):
    user = _sdk_user(db)
    caller = llm_auth.resolve(db, settings, _key(db, user), "8.8.8.8")
    assert caller is not None and caller.models == frozenset()


def test_a_vendor_key_from_the_server_env_also_opens_its_models(db, settings):
    import dataclasses

    user = _sdk_user(db)
    with_env = dataclasses.replace(settings, anthropic_api_key="sk-ant-env")
    caller = llm_auth.resolve(db, with_env, _key(db, user), "8.8.8.8")
    assert caller.models == frozenset(s.id for s in catalog().models.values() if s.vendor == "anthropic")


def test_the_key_is_looked_up_by_hash_only(db, settings):
    user = _sdk_user(db)
    raw = _key(db, user)
    stored = db.query(ApiKey).one()
    assert raw not in (stored.prefix, stored.key_hash) and stored.key_hash == llm_auth.key_hash(raw)
    assert llm_auth.resolve(db, settings, raw + "x", LOOPBACK) is None
    assert llm_auth.resolve(db, settings, stored.key_hash, LOOPBACK) is None
    assert llm_auth.resolve(db, settings, "kvk_", LOOPBACK) is None


def test_revoked_keys_are_refused_and_frozen_ones_resolve(db, settings):
    user = _sdk_user(db)
    raw = _key(db, user)
    key = db.query(ApiKey).one()
    key.revoked_at = utcnow()
    db.commit()
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is None
    key.revoked_at = None
    key.frozen_until = utcnow() + timedelta(hours=1)
    db.commit()
    # Frozen keys resolve: abuse.admit answers 403 "key_frozen"; a 401 would read as a wrong key.
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is not None
    key.frozen_until = utcnow() - timedelta(seconds=1)
    db.commit()
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is not None


@pytest.mark.parametrize("how", ["ban_permanent", "ban_until", "delete_requested", "deleted"])
def test_a_banned_or_deleting_account_keeps_no_sdk_access(db, settings, how):
    user = _sdk_user(db)
    raw = _key(db, user)
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is not None
    _punish(db, user, how)
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is None


@pytest.mark.parametrize("plan", ["trial", "remote"])
def test_trial_and_remote_accounts_cannot_use_a_key(db, settings, plan):
    user = _sdk_user(db, plan)
    assert llm_auth.resolve(db, settings, _key(db, user), LOOPBACK) is None


def test_no_plan_expired_or_cancelled_plan_cannot_use_a_key(db, settings):
    user = make_user(db, login="nobody", github_id=3)
    raw = _key(db, user)
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is None
    subscription = make_subscription(db, user, "start")
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is not None
    subscription.current_period_end = utcnow() - timedelta(days=1)
    db.commit()
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is None
    subscription.current_period_end = utcnow() + timedelta(days=1)
    subscription.status = SubscriptionStatus.CANCELLED
    db.commit()
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is None
    assert db.query(Subscription).count() == 1


def test_last_used_is_written_at_most_once_a_minute(db, settings):
    user = _sdk_user(db)
    raw = _key(db, user)
    assert llm_auth.resolve(db, settings, raw, LOOPBACK) is not None
    first = db.query(ApiKey).one().last_used_at
    assert first is not None
    llm_auth.resolve(db, settings, raw, LOOPBACK)
    assert db.query(ApiKey).one().last_used_at == first
    key = db.query(ApiKey).one()
    key.last_used_at = first - timedelta(minutes=2)
    db.commit()
    llm_auth.resolve(db, settings, raw, LOOPBACK)
    assert db.query(ApiKey).one().last_used_at > first - timedelta(minutes=1)


def test_a_task_token_is_not_taken_for_a_key_and_a_key_is_not_a_task_token(db, settings, world):
    _, _, task = world
    assert llm_auth.resolve(db, settings, "kvk_" + _token(settings, task), LOOPBACK) is None
