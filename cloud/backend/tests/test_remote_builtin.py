# -*- coding: utf-8 -*-
"""Built-in models on the Remote plan: bought hour packs, a machine key, billed like an SDK key (cost x3)."""
from __future__ import annotations

import pytest
from conftest import make_machine, make_subscription, make_task, make_user
from sqlalchemy import select

from kvist_cloud import db as dbmod
from kvist_cloud import ledger, llm_auth
from kvist_cloud.gateway import start_message
from kvist_cloud.llm_billing import CallMeta, reserve, settle
from kvist_cloud.llm_catalog import Usage, catalog, cost_micros, seconds_for_micros
from kvist_cloud.llm_wire import Prepared
from kvist_cloud.machines import _revoke_ended_machine_keys
from kvist_cloud.models import ApiKey, LedgerEntry, LedgerKind, MachineStatus, SubscriptionStatus, VendorKey

SPEC = catalog().models["deepseek-flash"]
META = CallMeta(prefix_hash="", client_ip="203.0.113.7", duration_ms=5)
PREPARED = Prepared(body={}, model_id=SPEC.id, stream=True, max_tokens=1000, input_estimate=0, prefix_hash="")


@pytest.fixture
def world(db, settings):
    user = make_user(db)
    make_subscription(db, user, "remote")
    machine = make_machine(db, user)
    machine.provider = "remote"
    user.model_provider, user.model_name = "kvist", SPEC.id
    db.add(VendorKey(vendor=SPEC.vendor, key_enc="sealed"))
    db.commit()
    return user, machine


def buy_pack(db, user, hours=10):
    ledger.purchase(db, user.id, hours * 3600, "Hour pack (test)")
    db.commit()


def start(app, db, user, machine):
    task = make_task(db, user, machine, status="starting")
    db.commit()
    return task, start_message(app, db, task)


@pytest.fixture
def app(client_factory):
    return client_factory().app


def test_a_pack_lands_in_the_balance_of_a_remote_period(db, world):
    user, _ = world
    assert ledger.balance_seconds(db, user.id) == 0
    buy_pack(db, user)
    assert ledger.balance_seconds(db, user.id) == 36000
    sub = ledger.current_subscription(db, user.id)
    assert (sub.current_period_end - sub.current_period_start).days >= 30
    assert ledger.purchased_seconds(db, user.id, sub.current_period_start) == 36000


def test_the_machine_key_is_made_once_hidden_and_resolves_as_sdk(db, settings, world):
    user, machine = world
    buy_pack(db, user)
    raw = llm_auth.issue_machine_key(db, settings, machine)
    assert llm_auth.issue_machine_key(db, settings, machine) == raw
    db.commit()
    row = db.scalars(select(ApiKey)).one()
    assert (row.machine_id, row.name) == (machine.id, "Remote machine")
    assert row.key_hash == llm_auth.key_hash(raw) and raw not in (row.prefix, row.key_hash)
    caller = llm_auth.resolve(db, settings, raw, "8.8.8.8")
    assert caller is not None and caller.is_sdk and SPEC.id in caller.models


def test_the_machine_key_is_not_in_the_sdk_key_list_or_revocable_there(client_factory):
    from conftest import dev_login

    from kvist_cloud.db import session_scope
    from kvist_cloud.models import User

    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    settings = client.app.state.settings
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        make_subscription(db, user, "remote")
        machine = make_machine(db, user)
        machine.provider = "remote"
        llm_auth.issue_machine_key(db, settings, machine)
        key_id = db.scalars(select(ApiKey.id)).one()
    assert client.get("/api/sdk-keys").json()["keys"] == []
    assert client.delete(f"/api/sdk-keys/{key_id}").status_code == 404
    assert client.post("/api/sdk-keys", json={"name": "mine"}).status_code == 403  # a plain key is still not for Remote


def test_a_plain_key_on_remote_is_still_refused(db, settings, world):
    user, _ = world
    buy_pack(db, user)
    raw = "kvk_" + "b" * 44
    db.add(ApiKey(user_id=user.id, name="k", prefix=raw[:12], key_hash=llm_auth.key_hash(raw)))
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is None


def test_the_machine_key_dies_with_the_machine_the_plan_and_a_revoke(db, settings, world):
    user, machine = world
    raw = llm_auth.issue_machine_key(db, settings, machine)
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is not None
    machine.status = MachineStatus.DELETED
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is None
    machine.status = MachineStatus.ASLEEP
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is not None
    sub = ledger.current_subscription(db, user.id)
    sub.status = SubscriptionStatus.CANCELLED
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is None
    _revoke_ended_machine_keys(db)
    db.commit()
    assert db.scalars(select(ApiKey)).one().revoked_at is not None


def test_a_machine_key_of_another_users_machine_is_refused(db, settings, world):
    user, machine = world
    other = make_user(db, login="other", github_id=9)
    make_subscription(db, other, "remote")
    raw = llm_auth.issue_machine_key(db, settings, machine)
    key = db.scalars(select(ApiKey)).one()
    key.user_id = other.id
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is None


def test_a_remote_call_is_charged_cost_times_three_and_never_by_time(db, world):
    user, machine = world
    buy_pack(db, user)
    caller = llm_auth.Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset({SPEC.id}))
    rid = reserve(db, caller, SPEC, PREPARED, dbmod.utcnow())
    assert isinstance(rid, int)
    settle(db, rid, caller, SPEC, Usage(output_tokens=1000), "ok", META)
    (row,) = db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.SDK))
    assert -row.seconds == 3 * seconds_for_micros(cost_micros(SPEC, Usage(output_tokens=1000)),
                                                  catalog().anchor_usd_per_base_hour)
    # The machine's heartbeats cost nothing, however long the task runs.
    task = make_task(db, user, machine)
    db.flush()
    before = ledger.balance_seconds(db, user.id)
    ledger.record_heartbeat(db, machine, [task.id], 1_000_000, 60)
    ledger.record_heartbeat(db, machine, [task.id], 1_000_030, 60)
    assert ledger.balance_seconds(db, user.id) == before
    assert not db.scalars(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.USAGE)).all()


def test_a_remote_call_with_no_balance_is_refused(db, world):
    user, _ = world
    caller = llm_auth.Caller(user_id=user.id, task_id=None, api_key_id=1, models=frozenset({SPEC.id}))
    refusal = reserve(db, caller, SPEC, PREPARED, dbmod.utcnow())
    assert getattr(refusal, "code", None) == "hours_exhausted"


def test_start_gives_the_machine_key_never_a_task_token_or_a_vendor_key(app, db, settings, world):
    user, machine = world
    buy_pack(db, user)
    task, message = start(app, db, user, machine)
    assert message is not None
    env = message["env"]
    token = llm_auth.task_token(settings, task.id, machine.id)
    assert env["DEEPSEEK_API_KEY"].startswith("kvk_") and token not in str(env)
    assert env["DEEPSEEK_BASE_URL"].startswith(settings.public_url + "/gateway/llm/")
    assert (task.model_id, task.model_coef) == ("", 1)
    assert llm_auth.resolve(db, settings, token, "127.0.0.1") is None  # no model_id: a task token would not work
    assert "sealed" not in str(message)


def test_start_is_refused_with_no_balance_or_a_closed_vendor(app, db, world):
    user, machine = world
    _, message = start(app, db, user, machine)
    assert message is None
    buy_pack(db, user)
    db.query(VendorKey).delete()
    db.commit()
    _, message = start(app, db, user, machine)
    assert message is None


def test_connecting_again_revokes_the_machine_key(client_factory):
    from conftest import dev_login

    from kvist_cloud.db import session_scope
    from kvist_cloud.models import Machine, User

    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    with session_scope(client.app.state.session_factory) as db:
        make_subscription(db, db.get(User, 1), "remote")
    client.post("/api/machines/remote/connect")
    client.post("/api/machines/remote/connect")
    with session_scope(client.app.state.session_factory) as db:
        machine = db.scalars(select(Machine).where(Machine.provider == "remote")).one()
        llm_auth.issue_machine_key(db, client.app.state.settings, machine)
    client.post("/api/machines/remote/connect")
    with session_scope(client.app.state.session_factory) as db:
        assert all(key.revoked_at is not None for key in db.scalars(select(ApiKey)))


def _remote_client(client_factory, vendor_key: bool, pack: bool):
    from conftest import dev_login

    from kvist_cloud.db import session_scope
    from kvist_cloud.models import User

    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        make_subscription(db, user, "remote")
        user.model_provider, user.model_name = "kvist", SPEC.id
        if vendor_key:
            db.add(VendorKey(vendor=SPEC.vendor, key_enc="sealed"))
        if pack:
            ledger.purchase(db, user.id, 36000, "Hour pack (test)")
    assert client.post("/api/machines/remote/connect").status_code == 200
    return client


def test_a_remote_task_with_no_pack_answers_hours_exhausted_not_no_key(client_factory):
    client = _remote_client(client_factory, vendor_key=True, pack=False)
    answer = client.post("/api/tasks", json={"goal": "x"})
    assert (answer.status_code, answer.json()["error"]["code"]) == (402, "hours_exhausted")


def test_a_remote_task_on_a_model_its_key_does_not_reach_answers_no_model_for_remote(client_factory):
    client = _remote_client(client_factory, vendor_key=False, pack=True)
    answer = client.post("/api/tasks", json={"goal": "x"})
    assert (answer.status_code, answer.json()["error"]["code"]) == (400, "no_model_for_remote")


def test_remote_marks_unreachable_models_and_refuses_picking_them(client_factory):
    client = _remote_client(client_factory, vendor_key=False, pack=True)
    models = {m["id"]: m for m in client.get("/api/models").json()}
    assert models[SPEC.id]["available"] is False
    refused = client.put("/api/model", json={"builtin": SPEC.id})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "no_model_for_remote")


def test_a_remote_task_refused_at_start_pauses_with_the_clear_reason(app, db, world):
    from kvist_cloud.gateway import _start_refusal_reason

    user, machine = world
    task, message = start(app, db, user, machine)
    assert message is None
    assert _start_refusal_reason(db, task, app.state.settings) == "hours_exhausted"
    buy_pack(db, user)
    db.query(VendorKey).delete()
    db.commit()
    assert _start_refusal_reason(db, task, app.state.settings) == "no_model_for_remote"


def test_the_machine_key_stops_with_a_suspended_machine(db, settings, world):
    _user, machine = world
    raw = llm_auth.issue_machine_key(db, settings, machine)
    machine.suspended = True
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8") is None
    machine.suspended = False
    db.commit()
    assert llm_auth.resolve(db, settings, raw, "8.8.8.8").machine_id == machine.id


@pytest.mark.parametrize("pack", [False, True])
def test_a_remote_task_goes_on_only_once_there_are_bought_hours(client_factory, pack):
    """Remote always "has hours" of its own machine; a built-in model runs on the pack, so the pack decides."""
    from kvist_cloud import limits
    from kvist_cloud.db import session_scope, utcnow
    from kvist_cloud.models import Machine, Task, User

    client = _remote_client(client_factory, vendor_key=True, pack=pack)
    with session_scope(client.app.state.session_factory) as db:
        machine = db.scalars(select(Machine).where(Machine.provider == "remote")).one()
        task = make_task(db, db.get(User, 1), machine, status="paused")
        task.status_reason, task.paused_at = "hours_exhausted", utcnow()
        task_id = task.id
    client.portal.call(limits.resume_after_payment, client.app, 1)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(Task, task_id).status == ("starting" if pack else "paused")


def test_a_task_on_our_machine_does_not_go_on_under_remote(client_factory):
    """Paused on the preview, then Remote and a pack: Remote's time is not counted, so our machine would be free."""
    from kvist_cloud import limits
    from kvist_cloud.db import session_scope, utcnow
    from kvist_cloud.models import Task, User

    client = _remote_client(client_factory, vendor_key=True, pack=True)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        task = make_task(db, user, make_machine(db, user), status="paused")
        task.status_reason, task.paused_at = "hours_exhausted", utcnow()
        task_id = task.id
    client.portal.call(limits.resume_after_payment, client.app, 1)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(Task, task_id).status == "paused"
