# -*- coding: utf-8 -*-
"""Deleting one's own account: asked for, cancelled by signing in again, erased after the grace period."""
from __future__ import annotations

from datetime import timedelta

from conftest import dev_login, settle
from sqlalchemy import func, select

from kvist_cloud import account, exports
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.models import (
    ApiKey,
    Export,
    LedgerEntry,
    Machine,
    MachineStatus,
    ModelCall,
    Notification,
    Project,
    RegionSignal,
    Subscription,
    Task,
    TaskEvent,
    Upload,
    User,
)


def _with_work(client) -> None:
    """A trial, a machine, a project and a session with an event, as a real account has."""
    assert client.post("/api/billing/dev/skip-checkout").status_code == 200
    settle(client)
    with session_scope(client.app.state.session_factory) as db:
        machine = db.scalar(select(Machine))
        machine.status = MachineStatus.AWAKE
        db.add(Project(user_id=1, name="site", folder="site", folder_key="site"))
        task = Task(user_id=1, machine_id=machine.id, goal="secret plans", final_message="done: secret")
        db.add(task)
        db.flush()
        db.add(TaskEvent(task_id=task.id, seq=1, type="text", payload={"text": "secret"}))
        db.add(ApiKey(user_id=1, prefix="kvk_abcd", key_hash="h" * 64))
        db.add(RegionSignal(user_id=1, kind="ip", country="KZ", source="login"))
        db.add(ModelCall(user_id=1, model_id="m", vendor="deepseek", client_ip="8.8.8.8", prefix_hash="abc123"))


def _ask(client):
    return client.post("/api/me/delete", json={"confirm": True})


def test_asking_signs_out_puts_the_machine_to_sleep_and_stops_renewal(client_factory, fake_provider):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    response = _ask(client)
    assert response.status_code == 200
    assert response.json()["erase_after"] > utcnow().isoformat()
    settle(client)
    assert client.get("/api/me").status_code == 401
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        assert user.delete_requested_at is not None and user.deleted_at is None
        assert db.scalar(select(Subscription)).cancel_at_period_end
        assert db.scalar(select(Machine)).status == MachineStatus.ASLEEP
        assert db.scalar(select(Task)).goal == "secret plans"
    assert ("sleep", "m1") in fake_provider.calls


def test_the_body_must_say_yes(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    assert client.post("/api/me/delete", json={"confirm": False}).status_code == 422
    assert client.post("/api/me/delete", json={}).status_code == 422
    assert client.get("/api/me").status_code == 200


def test_signing_in_again_within_the_grace_period_cancels_it(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    _ask(client)
    settle(client)
    dev_login(client)
    assert client.get("/api/me").json()["login"] == "dev"
    kinds = [item["kind"] for item in client.get("/api/notifications").json()["items"]]
    assert "deletion_cancelled" in kinds
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(User, 1).delete_requested_at is None
        assert db.scalar(select(func.count()).select_from(User)) == 1
        assert db.scalar(select(Task)).goal == "secret plans"


def _past_grace(client) -> None:
    with session_scope(client.app.state.session_factory) as db:
        db.get(User, 1).delete_requested_at = utcnow() - account.GRACE - timedelta(minutes=1)


def test_after_the_grace_period_the_account_is_erased_but_payments_stay(client_factory, fake_provider):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    _ask(client)
    settle(client)
    _past_grace(client)
    client.portal.call(account.purge_due, client.app)
    assert ("delete", "m1") in fake_provider.calls
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        assert user.deleted_at is not None and user.github_id is None
        assert (user.github_login, user.name, user.github_token_enc) == ("deleted", "", "")
        assert user.trial_github_id == 1  # the dev profile's GitHub id; the trial was used
        task = db.scalar(select(Task))
        assert (task.goal, task.final_message) == ("", "")
        assert db.scalar(select(func.count()).select_from(TaskEvent)) == 0
        assert db.scalar(select(func.count()).select_from(Project)) == 0
        assert db.scalar(select(func.count()).select_from(Notification)) == 0
        assert db.scalar(select(func.count()).select_from(ApiKey)) == 0
        assert db.scalar(select(func.count()).select_from(RegionSignal)) == 0
        call = db.scalar(select(ModelCall))
        assert (call.client_ip, call.prefix_hash, call.vendor) == ("", "", "deepseek")
        assert db.scalar(select(Machine)).status == MachineStatus.DELETED
        assert db.scalar(select(func.count()).select_from(LedgerEntry)) > 0


def test_signing_up_again_after_erasure_is_a_new_account_without_a_second_trial(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    _ask(client)
    settle(client)
    _past_grace(client)
    client.portal.call(account.purge_due, client.app)
    dev_login(client)
    assert client.get("/api/me").json()["id"] == 2
    assert client.get("/api/billing/eligibility").json()["trial_used"] is True
    assert client.post("/api/billing/dev/skip-checkout").status_code == 403


def test_a_machine_that_will_not_go_keeps_the_account_for_the_next_pass(client_factory, fake_provider):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    _ask(client)
    settle(client)
    _past_grace(client)

    async def refuse(ref: str) -> None:
        raise OSError("provider down")

    fake_provider.delete = refuse
    client.portal.call(account.purge_due, client.app)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        assert user.deleted_at is None and user.github_login == "dev"
        assert db.scalar(select(Task)).goal == "secret plans"


def test_erasure_removes_the_exports_and_their_files(client_factory, fake_provider):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    with session_scope(client.app.state.session_factory) as db:
        machine_id = db.scalar(select(Machine.id))
        for paths in ("", '["a.txt"]'):
            db.add(Export(user_id=1, machine_id=machine_id, status="ready", paths=paths))
        db.flush()
        files = [exports.archive_path(client.app, export) for export in db.scalars(select(Export))]
    files[0].parent.mkdir(parents=True, exist_ok=True)
    for path in files:
        path.write_bytes(b"work")
    _ask(client)
    settle(client)
    _past_grace(client)
    client.portal.call(account.purge_due, client.app)
    assert not any(path.exists() for path in files)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(User, 1).deleted_at is not None
        assert db.scalar(select(func.count()).select_from(Export)) == 0


def test_erasure_removes_the_names_of_uploaded_files(client_factory, fake_provider):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    _with_work(client)
    with session_scope(client.app.state.session_factory) as db:
        db.add(Upload(user_id=1, project_id=1, path="Diagnosis Ivanova.pdf", size=5))
    _ask(client)
    settle(client)
    _past_grace(client)
    client.portal.call(account.purge_due, client.app)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(User, 1).deleted_at is not None
        assert db.scalar(select(func.count()).select_from(Upload)) == 0


def test_an_account_that_cannot_be_erased_does_not_stop_the_others(client_factory, monkeypatch, caplog):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    with session_scope(client.app.state.session_factory) as db:
        db.add(User(github_login="other", email="other@example.org"))
        db.flush()
        for user in db.scalars(select(User)):
            user.delete_requested_at = utcnow() - account.GRACE - timedelta(minutes=1)
    erase = account._erase_work

    def fail_for_the_first(app, db, user_id):
        if user_id == 1:
            raise OSError("other@example.org")
        erase(app, db, user_id)

    monkeypatch.setattr(account, "_erase_work", fail_for_the_first)
    client.portal.call(account.purge_due, client.app)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(User, 1).deleted_at is None
        assert db.get(User, 2).deleted_at is not None
    assert "account 1 could not be erased: OSError" in caplog.text
    assert "other@example.org" not in caplog.text
