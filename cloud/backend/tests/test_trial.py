# -*- coding: utf-8 -*-
"""The first path: the preview that starts with the consent boxes, one per Google or Apple account, the work-time
fields of the subscription, the tasks that resume by themselves after a payment, and the funnel steps around it."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from apple_fake import FakeApple
from conftest import dev_login, make_machine, make_task, settle
from freedompay_fake import callback as freedom_callback
from freedompay_fake import freedom_client
from freedompay_fake import open_checkout as freedom_checkout
from platega_fake import callback as platega_callback
from platega_fake import open_checkout as platega_checkout
from platega_fake import paid_client
from sqlalchemy import select
from stripe_fake import open_checkout as wallet_checkout
from stripe_fake import pay as wallet_pay
from stripe_fake import wallet_client
from test_apple import apple_env, native  # noqa: F401
from test_auth import GITHUB
from test_finik import payment, send  # noqa: F401

from kvist_cloud import billing, google, ledger, limits, plans
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.keys import DEFAULT_BUILTIN_MODEL
from kvist_cloud.llm_catalog import catalog
from kvist_cloud.models import FunnelEvent, Machine, RegionSignal, Subscription, Task, TaskEvent, TaskStatus, User
from kvist_cloud.tasks import HOURS_PAID

TERMS = {"terms": True, "privacy": True}
PREVIEW = 75 * 60


# -- sign-in helpers --------------------------------------------------------------------------------


def google_client(client_factory, sub="g-1"):
    def handler(request):
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "a", "refresh_token": "r",
                                             "scope": f"{google.SEND} {google.READ}"})
        if request.url.path == "/v1/userinfo":
            return httpx.Response(200, json={"email": f"{sub}@example.org", "email_verified": True, "sub": sub})
        return httpx.Response(404)

    client = client_factory(handler, **GITHUB, GOOGLE_CLIENT_ID="google", GOOGLE_CLIENT_SECRET="secret")
    sign_in_google(client)
    return client


def sign_in_google(client):
    start = client.get("/auth/google/login", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    assert client.get("/auth/google/callback?code=x&state=" + state, follow_redirects=False).status_code == 302


def terms(client):
    return client.post("/api/me/terms", json=TERMS)


def subscription(client) -> dict:
    return client.get("/api/billing/subscription").json()


def steps(client) -> list[tuple[str, str]]:
    with session_scope(client.app.state.session_factory) as db:
        return [(row.step, row.detail) for row in db.scalars(select(FunnelEvent).order_by(FunnelEvent.id))]


# -- B5, B14: the preview starts with the boxes -----------------------------------------------------


def test_google_gets_75_wallet_minutes_when_the_boxes_are_ticked(client_factory):
    client = google_client(client_factory)
    assert client.get("/api/billing/subscription").status_code == 403  # the boxes come first
    answer = terms(client)
    assert answer.status_code == 200
    assert answer.json()["ok"] is True and answer.json()["trial_started"] is True
    assert answer.json()["terms_accepted"] is True  # the old reply (the account) is still in it
    settle(client)
    view = subscription(client)
    assert view["plan_seconds"] == view["balance_seconds"] == PREVIEW
    assert view["status"] == "trialing"
    # The machine started to be made in the same breath.
    with session_scope(client.app.state.session_factory) as db:
        assert db.scalar(select(Machine).where(Machine.user_id == 1)) is not None
    assert ("terms_accepted", "") in steps(client) and ("trial_started", "preview") in steps(client)


def test_ticking_again_starts_nothing_twice(client_factory):
    client = google_client(client_factory)
    assert terms(client).json()["trial_started"] is True
    assert terms(client).json()["trial_started"] is False
    with session_scope(client.app.state.session_factory) as db:
        assert len(list(db.scalars(select(Subscription)))) == 1
    assert subscription(client)["balance_seconds"] == PREVIEW


def test_one_box_is_no_acceptance_and_no_trial(client_factory):
    client = google_client(client_factory)
    assert client.post("/api/me/terms", json={"terms": True, "privacy": False}).status_code == 400
    with session_scope(client.app.state.session_factory) as db:
        assert db.scalar(select(Subscription)) is None
    assert client.get("/api/me").json()["terms_accepted"] is False


def test_apple_gets_the_same_preview(client_factory, apple_env):  # noqa: F811
    client = client_factory(FakeApple(), **apple_env)
    assert native(client).status_code == 200
    assert client.get("/api/me").json()["preview"] is True
    assert terms(client).json()["trial_started"] is True
    assert subscription(client)["balance_seconds"] == PREVIEW
    assert client.get("/api/me").json()["preview"] is False  # spent now


def test_a_preview_is_once_per_apple_account_even_after_deleting_it(client_factory, apple_env):  # noqa: F811
    client = client_factory(FakeApple(), **apple_env)
    native(client)
    assert terms(client).json()["trial_started"] is True
    # What deleting the account leaves of it: the sub is gone, the fingerprint of the preview stays.
    with session_scope(client.app.state.session_factory) as db:
        old = db.scalar(select(User))
        assert old.preview_hash
        old.apple_sub = None
    client.cookies.clear()
    native(client)
    assert client.get("/api/me").json()["id"] != 1
    assert terms(client).json()["trial_started"] is False
    assert subscription(client)["status"] == "none"


def test_a_preview_is_once_per_google_account_even_after_deleting_it(client_factory):
    client = google_client(client_factory)
    assert terms(client).json()["trial_started"] is True
    with session_scope(client.app.state.session_factory) as db:
        db.scalar(select(User)).google_sub = None
    client.cookies.clear()
    sign_in_google(client)
    assert terms(client).json()["trial_started"] is False


def test_an_old_github_account_gets_the_week_not_the_preview(client_factory):
    client = client_factory(lambda request: httpx.Response(404), AUTH_DEV_LOGIN="true")
    assert client.get("/auth/github/login", follow_redirects=True).history
    with session_scope(client.app.state.session_factory) as db:
        db.scalar(select(User)).github_created_at = utcnow() - timedelta(days=400)
    assert terms(client).json()["trial_started"] is True
    assert subscription(client)["balance_seconds"] == plans.TRIAL.seconds
    assert ("trial_started", "week") in steps(client)


def test_a_young_github_account_gets_no_trial(client_factory):
    client = client_factory(lambda request: httpx.Response(404), AUTH_DEV_LOGIN="true")
    assert client.get("/auth/github/login", follow_redirects=True).history
    answer = terms(client).json()
    assert answer["ok"] is True and answer["trial_started"] is False
    assert subscription(client)["status"] == "none"


def test_the_trial_endpoint_still_works_for_a_preview_not_started(client_factory):
    """An account made before this change ticked its boxes without a trial: the old button starts it once."""
    client = google_client(client_factory)
    with session_scope(client.app.state.session_factory) as db:
        db.scalar(select(User)).terms_accepted_at = utcnow()
    assert client.post("/api/billing/checkout", json={"plan": "trial"}).json() == {"started": "trial"}
    assert subscription(client)["balance_seconds"] == PREVIEW
    assert client.post("/api/billing/checkout", json={"plan": "trial"}).status_code == 403


# -- B2: time as work ------------------------------------------------------------------------------


def test_the_subscription_says_how_long_the_work_lasts_on_the_current_model(client_factory):
    client = google_client(client_factory)
    terms(client)
    coef = catalog().model(DEFAULT_BUILTIN_MODEL).coef
    assert coef > 1
    view = subscription(client)
    assert view["coef"] == coef and view["work_seconds_left"] == PREVIEW // coef
    # A personal key is billed at 1:1.
    with session_scope(client.app.state.session_factory) as db:
        user = db.scalar(select(User))
        user.model_provider, user.model_key_enc = "deepseek", "sealed"
    view = subscription(client)
    assert view["coef"] == 1 and view["work_seconds_left"] == PREVIEW


def test_nothing_left_is_zero_work(client_factory):
    client = google_client(client_factory)
    terms(client)
    with session_scope(client.app.state.session_factory) as db:
        ledger.adjust(db, 1, -PREVIEW, "all spent")
    view = subscription(client)
    assert view["balance_seconds"] == 0 and view["work_seconds_left"] == 0


def test_the_trial_summary_counts_what_was_done(client_factory):
    client = google_client(client_factory)
    terms(client)
    with session_scope(client.app.state.session_factory) as db:
        machine = db.scalar(select(Machine)) or make_machine(db, db.get(User, 1))
        for status, files in ((TaskStatus.DONE, 3), (TaskStatus.DONE, 2), (TaskStatus.FAILED, 9)):
            make_task(db, db.get(User, 1), machine, status=status).files_made = files
        ledger.adjust(db, 1, -600, "work")
    summary = subscription(client)["trial_summary"]
    assert summary["tasks_done"] == 2 and summary["files_made"] == 5
    assert summary["work_seconds"] >= 0


def test_a_paid_plan_has_no_trial_summary(client_factory):
    client, platega = paid_client(client_factory)
    platega_checkout(client, "start")  # nothing paid yet
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        from conftest import make_subscription
        make_subscription(db, user, "start")
    assert "trial_summary" not in subscription(client)


# -- B13 -------------------------------------------------------------------------------------------


def signal(client, kind, country, age=timedelta(0)):
    with session_scope(client.app.state.session_factory) as db:
        db.add(RegionSignal(user_id=1, kind=kind, country=country, source="t", created_at=utcnow() - age))


def test_suggested_country(client_factory):
    client = google_client(client_factory)
    assert client.get("/api/billing/config").json()["suggested_country"] == ""
    signal(client, "ip", "RU", timedelta(days=3))
    assert client.get("/api/billing/config").json()["suggested_country"] == "RU"
    signal(client, "ip", "KG", timedelta(days=1))
    assert client.get("/api/billing/config").json()["suggested_country"] == "KG"
    # A payment is stronger than an address: the address may be a VPN's.
    signal(client, "payment", "RU", timedelta(days=2))
    assert client.get("/api/billing/config").json()["suggested_country"] == "RU"
    signal(client, "ip", "DE")
    assert client.get("/api/billing/config").json()["suggested_country"] == "RU"


def test_a_country_we_have_no_method_for_suggests_nothing(client_factory):
    client = google_client(client_factory)
    signal(client, "ip", "DE")
    assert client.get("/api/billing/config").json()["suggested_country"] == ""


def test_the_config_is_public_and_suggests_nothing_to_a_stranger(client_factory):
    client = client_factory()
    answer = client.get("/api/billing/config")
    assert answer.status_code == 200 and answer.json()["suggested_country"] == ""


# -- B9: the tasks that were waiting for hours go on ------------------------------------------------


def paused(client, age=timedelta(hours=1), reason="hours_exhausted", stamp=True, begun=True) -> int:
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        machine = db.scalar(select(Machine).where(Machine.user_id == 1)) or make_machine(db, user)
        task = make_task(db, user, machine, status=TaskStatus.PAUSED)
        task.status_reason = reason
        task.paused_at = utcnow() - age if stamp else None
        if begun:  # Kvist on the machine has said hello, so there is something to continue
            db.add(TaskEvent(task_id=task.id, seq=1, type="hello", payload={"type": "hello"}, created_at=utcnow()))
        return task.id


def state(client, task_id) -> tuple[str, str, bool]:
    with session_scope(client.app.state.session_factory) as db:
        task = db.get(Task, task_id)
        return task.status, task.status_reason, task.resume_requested


RESUMED = (TaskStatus.STARTING, "", True)


def test_a_payment_by_platega_resumes_a_task_that_ran_out_of_hours(client_factory):
    client, platega = paid_client(client_factory)
    task = paused(client)
    assert state(client, task)[0] == TaskStatus.PAUSED
    transaction = platega_checkout(client, "start")
    assert state(client, task)[0] == TaskStatus.PAUSED  # not before the money
    platega.pay(transaction)
    assert platega_callback(client, transaction).status_code == 200
    assert state(client, task) == RESUMED
    assert ("resumed_after_pay", "") in steps(client)
    assert ("paid", "start") in steps(client)


@pytest.mark.parametrize("case", ["by the person", "long ago", "no stamp", "other reason", "finished"])
def test_only_a_fresh_pause_for_hours_resumes(client_factory, case):
    client, platega = paid_client(client_factory)
    task = {
        "by the person": lambda: paused(client, reason="user"),
        "long ago": lambda: paused(client, age=timedelta(hours=25)),
        "no stamp": lambda: paused(client, stamp=False),
        "other reason": lambda: paused(client, reason="invalid_key"),
        "finished": lambda: paused(client, reason="hours_exhausted"),
    }[case]()
    if case == "finished":
        with session_scope(client.app.state.session_factory) as db:
            db.get(Task, task).status = TaskStatus.CANCELLED
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega_callback(client, transaction)
    status, reason, resume = state(client, task)
    assert status in (TaskStatus.PAUSED, TaskStatus.CANCELLED) and not resume
    assert "resumed_after_pay" not in [step for step, _ in steps(client)]


def test_nobody_elses_task_resumes(client_factory):
    client, platega = paid_client(client_factory)
    with session_scope(client.app.state.session_factory) as db:
        other = User(github_id=99, github_login="other")
        db.add(other)
        db.flush()
        foreign = make_task(db, other, make_machine(db, other), status=TaskStatus.PAUSED)
        foreign.status_reason, foreign.paused_at = "hours_exhausted", utcnow()
        foreign_id = foreign.id
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega_callback(client, transaction)
    assert state(client, foreign_id)[0] == TaskStatus.PAUSED


def test_a_payment_that_gives_no_hours_resumes_nothing(client_factory):
    client, platega = paid_client(client_factory)
    task = paused(client)
    with session_scope(client.app.state.session_factory) as db:
        from conftest import make_subscription
        make_subscription(db, db.get(User, 1), "start", hours=0)  # a plan with nothing left in it
    client.portal.call(limits.resume_after_payment, client.app, 1)
    assert state(client, task)[0] == TaskStatus.PAUSED


def test_resuming_twice_does_nothing_the_second_time(client_factory):
    client, platega = paid_client(client_factory)
    task = paused(client)
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega_callback(client, transaction)
    platega_callback(client, transaction)
    client.portal.call(limits.resume_after_payment, client.app, 1)
    assert state(client, task) == RESUMED
    assert [step for step, _ in steps(client)].count("resumed_after_pay") == 1


def test_a_payment_by_finik_resumes(payment):  # noqa: F811
    client, body = payment
    task = paused(client)
    assert send(client, body).status_code == 200
    assert state(client, task) == RESUMED


def test_a_payment_by_wallet_resumes(client_factory):
    client, _stripe = wallet_client(client_factory)
    task = paused(client)
    assert wallet_pay(client, wallet_checkout(client, "start")).status_code == 200
    assert state(client, task) == RESUMED


def test_a_payment_by_freedom_pay_resumes(client_factory):
    client, fake = freedom_client(client_factory)
    task = paused(client)
    payment_id = freedom_checkout(client)
    assert state(client, task)[0] == TaskStatus.PAUSED
    fake.pay(payment_id)
    assert freedom_callback(client, fake, payment_id).status_code == 200
    assert state(client, task) == RESUMED


def test_a_mismatched_payment_resumes_nothing(client_factory):
    client, platega = paid_client(client_factory)
    task = paused(client)
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega.tamper = {"paymentDetails": {"amount": 1.0, "currency": "RUB"}}
    platega_callback(client, transaction)
    assert state(client, task)[0] == TaskStatus.PAUSED


def test_a_pause_by_the_limit_is_stamped(client_factory):
    """admit() pauses a task for hours: the stamp the resume reads is set there too."""
    client = google_client(client_factory)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        task = make_task(db, user, make_machine(db, user), status=TaskStatus.QUEUED)
        limits.admit(db, task)
        assert task.status == TaskStatus.PAUSED and task.status_reason == "hours_exhausted"
        assert task.paused_at is not None and utcnow() - task.paused_at < timedelta(minutes=1)


# -- B8: the first screen after signing in --------------------------------------------------------


def test_signed_in_visitors_land_in_the_workspace(client_factory):
    client = client_factory(lambda request: httpx.Response(404), AUTH_DEV_LOGIN="true")
    dev_login(client)
    assert client.get("/", follow_redirects=False).headers["location"] == "/workspace/"


def test_the_sign_in_choice_leads_to_the_workspace_by_default(client_factory):
    client = client_factory(lambda request: httpx.Response(404), GOOGLE_CLIENT_ID="g", GOOGLE_CLIENT_SECRET="s",
                            **GITHUB)
    page = client.get("/auth/choose").text
    assert "next=%2Fworkspace%2F" in page and "%2Fstart" not in page
    assert "next=%2Fworkspace%2Fs%2Fabc" in client.get("/auth/choose?next=/workspace/s/abc").text
    assert "evil" not in client.get("/auth/choose?next=//evil.example").text
    assert "next=%2Fworkspace%2F" in client.get("/auth/choose?next=//evil.example").text


def test_payment_returns_to_the_workspace_or_to_the_task_it_came_from(client_factory):
    client, platega = paid_client(client_factory)

    def body(**payload):
        client.post("/api/billing/checkout", json={"plan": "start", **payload})
        return list(platega.transactions.values())[-1]["request"]

    first = body()
    assert first["return"] == "http://127.0.0.1:8740/workspace/"
    assert first["failedUrl"] == "http://127.0.0.1:8740/workspace/?payment=failed"
    with session_scope(client.app.state.session_factory) as db:
        for row in db.scalars(select(billing.BillingCheckout)):
            db.delete(row)
    assert body(next="/workspace/s/abc123")["return"] == "http://127.0.0.1:8740/workspace/s/abc123"
    for evil in ("//evil.example/x", "https://evil.example", "/a\\b"):
        with session_scope(client.app.state.session_factory) as db:
            for row in db.scalars(select(billing.BillingCheckout)):
                db.delete(row)
        assert body(next=evil)["return"] == "http://127.0.0.1:8740/workspace/"


# -- B16 -------------------------------------------------------------------------------------------


def test_the_new_steps_exist_and_an_unknown_one_is_refused(db):
    from kvist_cloud import funnel

    for step in ("signed_in", "terms_accepted", "trial_started", "starter_used", "paywall_shown", "paid",
                 "resumed_after_pay", "first_task_started", "first_task_done", "checkout_open", "pricing_view"):
        funnel.record_step(db, step, detail="x")
    with pytest.raises(ValueError):
        funnel.record_step(db, "nonsense")


def test_the_detail_is_short_and_stays_a_label(db):
    from kvist_cloud import funnel

    funnel.record_step(db, "paid", user_id=None, detail="x" * 500)
    db.flush()
    assert len(db.scalars(select(FunnelEvent.detail).order_by(FunnelEvent.id.desc())).first()) == 40


def test_signing_in_records_how(client_factory):
    client = google_client(client_factory)
    assert ("signed_in", "google") in steps(client)


def test_the_page_reports_the_paywall_and_the_starter(client_factory):
    client = google_client(client_factory)
    terms(client)
    step = "/api/funnel/step"
    assert client.post(step, json={"step": "paywall_shown", "detail": "trial_out"}).status_code == 200
    assert client.post(step, json={"step": "starter_used", "detail": "accounting.2"}).status_code == 200
    assert ("paywall_shown", "trial_out") in steps(client) and ("starter_used", "accounting.2") in steps(client)


@pytest.mark.parametrize("body", [
    {"step": "paid", "detail": "start"},  # only the server knows a payment
    {"step": "resumed_after_pay", "detail": ""},
    {"step": "paywall_shown", "detail": "anything else"},
    {"step": "starter_used", "detail": "x" * 50},
    {"step": "starter_used", "detail": "<script>"},
    {"step": "starter_used", "detail": "ivan_petrov_gmail_com"},  # personal data is not a starter
    {"step": "nonsense", "detail": ""},
])
def test_the_page_cannot_write_the_steps_the_server_owns(client_factory, body):
    client = google_client(client_factory)
    terms(client)
    assert client.post("/api/funnel/step", json=body).status_code == 422
    assert not any(step in ("paid", "resumed_after_pay") for step, _ in steps(client))


def test_the_same_report_twice_in_a_minute_is_one_row(client_factory):
    client = google_client(client_factory)
    terms(client)
    for _ in range(3):
        client.post("/api/funnel/step", json={"step": "paywall_shown", "detail": "hours_out"})
    assert steps(client).count(("paywall_shown", "hours_out")) == 1


def test_the_step_endpoint_needs_a_signed_in_person(client_factory):
    assert client_factory().post("/api/funnel/step", json={"step": "paywall_shown", "detail": "trial_out"}
                                 ).status_code in (401, 403)


def test_the_preview_size_is_the_owners_75_minutes():
    assert billing.PREVIEW_SECONDS == PREVIEW


# -- the landing's Google button ---------------------------------------------------------------------


def landing(tmp_path, client_factory, **env):
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("pricing.en", "pricing.ru", "app.en", "app.ru"):
        (dist / f"{name}.html").write_text(
            "<!doctype html><!--cta--><a class=\"own\" href=\"/auth/choose\">Start</a><!--/cta-->"
            "<!--google--><p>after</p>")
    return client_factory(FRONTEND_DIST=str(dist), **env)


def test_with_google_there_is_one_button_and_it_leads_to_the_workspace(tmp_path, client_factory):
    client = landing(tmp_path, client_factory, GOOGLE_CLIENT_ID="g", GOOGLE_CLIENT_SECRET="s", **GITHUB)
    for language in ("en", "ru"):
        page = client.get("/", headers={"Accept-Language": language}).text
        assert 'class="own"' not in page and "workspace" in page and "/start" not in page
        assert "20 minutes" not in page and "20 минут" not in page
        assert "Gmail" in page


def test_without_google_the_pages_own_button_stays(tmp_path, client_factory):
    client = landing(tmp_path, client_factory)
    assert 'class="own"' in client.get("/", headers={"Accept-Language": "en"}).text


# -- M8: a payment inside the pause grace -----------------------------------------------------------


def running_with_pending_pause(client) -> tuple[int, int]:
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        machine = db.scalar(select(Machine).where(Machine.user_id == 1)) or make_machine(db, user)
        task = make_task(db, user, machine, status=TaskStatus.RUNNING)
        task.status_reason = "hours_exhausted"
        db.add(TaskEvent(task_id=task.id, seq=1, type="hello", payload={"type": "hello"}, created_at=utcnow()))
        return task.id, machine.id


def test_a_payment_clears_the_pause_that_was_on_its_way(client_factory):
    client, platega = paid_client(client_factory)
    task, _machine = running_with_pending_pause(client)
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega_callback(client, transaction)
    assert state(client, task)[:2] == (TaskStatus.RUNNING, HOURS_PAID)
    assert client.get(f"/api/tasks/{task}").json()["reason"] == ""  # the mark is the server's own, not a word to show


def test_the_pause_that_arrives_after_the_payment_resumes_at_once(client_factory):
    from kvist_cloud import gateway

    client, platega = paid_client(client_factory)
    task, machine = running_with_pending_pause(client)
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    platega_callback(client, transaction)
    message = {"type": "task_exit", "task_id": task, "exit_code": None, "reason": "hours_exhausted"}
    client.portal.call(gateway.handle, client.app, machine, message)
    assert state(client, task) == RESUMED


def test_one_account_cannot_fill_the_funnel_table(client_factory, monkeypatch):
    from kvist_cloud import funnel

    monkeypatch.setattr(funnel, "PAGE_STEPS_PER_DAY", 3)
    client = google_client(client_factory)
    terms(client)
    for number in range(8):
        assert client.post("/api/funnel/step", json={"step": "starter_used", "detail": f"shop.{number}"}
                           ).status_code == 200
    assert len([row for row in steps(client) if row[0] == "starter_used"]) == 3


# -- what a payment must not lose, and what it must not bring back --------------------------------------------


def pay_start(client, platega) -> None:
    transaction = platega_checkout(client, "start")
    platega.pay(transaction)
    assert platega_callback(client, transaction).status_code == 200


def test_a_task_that_never_began_starts_from_its_goal_after_the_payment(client_factory):
    """It waited for the only slot when the hours ran out. "Resume" would find no checkpoint and fail the task."""
    client, platega = paid_client(client_factory)
    task = paused(client, begun=False)
    pay_start(client, platega)
    assert state(client, task) == (TaskStatus.STARTING, "", False)


def test_a_message_kvist_has_not_seen_is_not_dropped_by_the_resume(client_factory):
    client, platega = paid_client(client_factory)
    task = paused(client)
    with session_scope(client.app.state.session_factory) as db:
        db.get(Task, task).pending_text = "and now the second quarter"
    pay_start(client, platega)
    assert state(client, task) == (TaskStatus.STARTING, "", False)
    with session_scope(client.app.state.session_factory) as db:
        assert db.get(Task, task).pending_text == "and now the second quarter"


def test_a_task_being_cancelled_does_not_come_back_with_the_payment(client_factory):
    client, platega = paid_client(client_factory)
    task, machine = running_with_pending_pause(client)
    with session_scope(client.app.state.session_factory) as db:
        db.get(Task, task).status_reason = "cancelled"
    client.portal.call(limits.on_hours_exhausted, client.app, machine)
    assert state(client, task)[:2] == (TaskStatus.RUNNING, "cancelled")
