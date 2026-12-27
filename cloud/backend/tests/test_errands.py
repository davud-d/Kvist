# -*- coding: utf-8 -*-
"""Errands: asked for by Kvist's schedule tool, started by the server when due, each in a chat of its own."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import eventually, make_user
from sqlalchemy import select, update
from test_pages import received
from test_tasks_api import relay, runner, signed_in

from kvist_cloud import errands, ledger
from kvist_cloud.db import make_session_factory, session_scope, utcnow
from kvist_cloud.errands import Timing, next_after, plan_times, runs_a_month
from kvist_cloud.errors import ApiError
from kvist_cloud.models import Errand, LedgerEntry, LedgerKind, Notification, Task, TaskEvent, TaskStatus, User

BISHKEK = ZoneInfo("Asia/Bishkek")
BERLIN = ZoneInfo("Europe/Berlin")
MONDAY = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)  # 12:00 in Bishkek


# -- times -----------------------------------------------------------------------------------


def test_the_hour_is_the_persons():
    repeat, first = plan_times(Timing(time="9:00"), MONDAY, BISHKEK)
    assert first == datetime(2026, 12, 29, 3, 0, tzinfo=UTC) and repeat == {"time": "09:00"}
    _, friday = plan_times(Timing(time="13:00", weekdays=["fri", "mon"]), MONDAY, BISHKEK)
    assert friday == datetime(2026, 12, 28, 7, 0, tzinfo=UTC)  # still ahead today
    _, once = plan_times(Timing(at="2026-12-28T18:30"), MONDAY, BISHKEK)
    assert once == datetime(2026, 12, 28, 12, 30, tzinfo=UTC)


def test_the_hour_stays_when_the_clocks_change():
    before = datetime(2027, 3, 27, 12, 0, tzinfo=UTC)
    first = next_after({"time": "09:00"}, before, BERLIN)
    assert first == datetime(2027, 3, 28, 7, 0, tzinfo=UTC)  # summer time from that night
    assert next_after({"time": "09:00"}, before - timedelta(days=1), BERLIN).hour == 8


def test_every_n_days_keeps_its_rhythm():
    repeat, first = plan_times(Timing(time="09:00", every_days=3), MONDAY, BISHKEK)
    assert first.astimezone(BISHKEK).date().isoformat() == "2026-12-31"
    assert next_after(repeat, first, BISHKEK) == first + timedelta(days=3)


@pytest.mark.parametrize("timing", [
    Timing(), Timing(at="yesterday"), Timing(at="2020-01-01T10:00"), Timing(at="0001-01-01T00:00"),
    Timing(at="2027-01-01T10:00", time="10:00"), Timing(every_minutes=30), Timing(every_minutes=90, time="10:00"),
    Timing(weekdays=["mon"]), Timing(time="10:00", weekdays=["mon"], every_days=2),
])
def test_a_time_that_makes_no_sense_is_refused(timing):
    with pytest.raises(ApiError) as refused:
        plan_times(timing, MONDAY, BISHKEK)
    assert refused.value.status == 400


def test_runs_a_month():
    assert runs_a_month({"time": "09:00"}) == 30 and runs_a_month({}) == 0
    assert runs_a_month({"time": "09:00", "weekdays": [0]}) == pytest.approx(4.29, abs=0.01)


# -- the whole way ---------------------------------------------------------------------------


@pytest.fixture
def cloud(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    client.headers["X-Time-Zone"] = "Asia/Bishkek"
    client.get("/api/me")
    with runner(client, fake_provider) as machine:
        machine.send_json({"type": "hello", "tasks": [], "features": ["errands"]})
        eventually(lambda: client.app.state.gateway.features.get(1))
        yield client, machine


def in_db(engine):
    return session_scope(make_session_factory(engine))


def ask_kvist(client, machine, goal: str = "watch the kettle's price every morning") -> tuple[int, dict]:
    """A chat at work, and the headers its Kvist's schedule tool uses."""
    task_id = client.post("/api/tasks", json={"goal": goal}).json()["id"]
    start = received(machine, "start_task")
    relay(machine, task_id, {"type": "hello", "protocol_version": 1})
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == TaskStatus.RUNNING)
    env = start["env"]
    assert env["KVIST_CLOUD_SCHEDULE_URL"].endswith("/gateway/schedules")
    return task_id, {"Authorization": "Bearer " + env["KVIST_CLOUD_SCHEDULE_API_KEY"]}


def tool(client, headers: dict, **body):
    return client.post("/gateway/schedules", json=body, headers=headers)


def leaves(machine, task_id: int, reason: str, code: int = 0) -> None:
    machine.send_json({"type": "task_exit", "task_id": task_id, "exit_code": code, "reason": reason,
                       "said_hello": True})


def ends(client, machine, task_id: int, answer: str = "Done.") -> None:
    relay(machine, task_id, {"type": "final", "outcome": "done", "message": answer})
    relay(machine, task_id, {"type": "turn_end"})
    leaves(machine, task_id, "finished", 0)
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == TaskStatus.DONE)


def make_due(engine) -> None:
    with in_db(engine) as db:
        db.execute(update(Errand).values(next_run=utcnow() - timedelta(minutes=1)))


def sweep(client) -> None:
    client.portal.call(errands.settle_ended, client.app)
    client.portal.call(errands.start_due, client.app)


def notices(engine) -> list[str]:
    with in_db(engine) as db:
        return list(db.scalars(select(Notification.kind).order_by(Notification.id)))


@pytest.fixture
def kettle(cloud):
    client, machine = cloud
    task_id, headers = ask_kvist(client, machine)
    made = tool(client, headers, op="add", task="Check the kettle's price and say if it fell.", time="09:00")
    assert made.status_code == 200, made.text
    ends(client, machine, task_id)
    return client, machine, headers


def test_an_errand_runs_in_a_chat_of_its_own(kettle, engine):
    client, machine, _headers = kettle
    [listed] = client.get("/api/errands").json()
    assert listed["repeat"] == {"time": "09:00"} and listed["runs"] == 0 and listed["session"] == ""
    assert datetime.fromisoformat(listed["next_run"]).astimezone(BISHKEK).hour == 9
    sweep(client)
    assert len(client.get("/api/tasks").json()) == 1  # not due yet

    make_due(engine)
    sweep(client)
    start = received(machine, "start_task")
    chat = start["task_id"]
    assert start["goal"] == f"/scheduled-run e{listed['id']}" and start["command"] is True
    assert start["follow_up"] is False and start["session"] == f"task-{chat}"
    sweep(client)  # it is at work: not started a second time
    assert len(client.get("/api/tasks").json()) == 2

    relay(machine, chat, {"type": "hello", "protocol_version": 1})
    eventually(lambda: client.get(f"/api/tasks/{chat}").json()["status"] == TaskStatus.RUNNING)
    run_headers = {"Authorization": "Bearer " + start["env"]["KVIST_CLOUD_SCHEDULE_API_KEY"]}
    given = tool(client, run_headers, op="claim", id=f"e{listed['id']}").json()
    assert given["task"].startswith("Check the kettle") and given["run"] == 1
    refused = tool(client, run_headers, op="add", task="more", time="10:00")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "unattended"

    ends(client, machine, chat, "1990 roubles, no change.")
    sweep(client)
    [listed] = client.get("/api/errands").json()
    assert (listed["runs"], listed["last_status"], listed["active"]) == (1, "done", False)
    assert datetime.fromisoformat(listed["next_run"]) > utcnow()
    assert notices(engine) == ["errand_done"]
    with in_db(engine) as db:
        opened = list(db.scalars(select(TaskEvent.payload).where(
            TaskEvent.task_id == chat, TaskEvent.type == "errand_run")))
    assert [event["run"] for event in opened] == [1]

    # The next morning: the same chat, and now there is a conversation to go back to.
    make_due(engine)
    sweep(client)
    again = received(machine, "start_task")
    assert again["task_id"] == chat and again["follow_up"] is True


def test_the_tool_changes_only_its_owners_errands(kettle, engine):
    client, machine, headers = kettle
    assert tool(client, headers, op="list").status_code == 403  # its task is over
    _task, headers = ask_kvist(client, machine, "what is on my schedule?")
    [row] = tool(client, headers, op="list").json()["schedules"]
    assert row["repeat"] == {"time": "09:00"} and row["next_run"].endswith("09:00")
    with in_db(engine) as db:
        stranger = make_user(db, "stranger", 99)
        theirs = Errand(user_id=stranger.id, instruction="x", next_run=utcnow() + timedelta(days=1))
        db.add(theirs)
        db.flush()
        other = f"e{theirs.id}"
    assert tool(client, headers, op="cancel", id=other).status_code == 404
    assert client.delete(f"/api/errands/{other[1:]}").status_code == 404
    assert tool(client, headers, op="claim", id=row["id"]).status_code == 409
    changed = tool(client, headers, op="update", id=row["id"], time="21:30").json()["updated"]
    assert changed["next_run"].endswith("21:30")
    assert tool(client, headers, op="cancel", id=row["id"]).status_code == 200
    assert client.get("/api/errands").json() == []
    assert tool(client, {"Authorization": "Bearer 1.x"}, op="list").status_code == 403


def test_a_paused_errand_waits_and_goes_on_from_the_next_time(kettle, engine):
    client, _machine, _headers = kettle
    [errand] = client.get("/api/errands").json()
    assert client.patch(f"/api/errands/{errand['id']}", json={"paused": True}).json()["next_run"] is None
    make_due(engine)
    sweep(client)
    assert len(client.get("/api/tasks").json()) == 1
    resumed = client.patch(f"/api/errands/{errand['id']}", json={"paused": False}).json()
    assert datetime.fromisoformat(resumed["next_run"]) > utcnow()  # what was missed is not made up for


def spend_everything(engine) -> None:
    with in_db(engine) as db:
        user = db.scalars(select(User)).first()
        ledger.adjust(db, user.id, -ledger.balance_seconds(db, user.id), "spent")


def test_without_hours_it_is_skipped_and_said_once(kettle, engine):
    client, _machine, _headers = kettle
    spend_everything(engine)
    for _morning in range(3):
        make_due(engine)
        sweep(client)
    [errand] = client.get("/api/errands").json()
    assert (errand["last_status"], errand["last_reason"], errand["runs"]) == ("skipped", "no_hours", 0)
    assert notices(engine) == ["errand_skipped"]


def test_three_failures_in_a_row_stop_it(kettle, engine):
    client, machine, _headers = kettle
    for _morning in range(3):
        make_due(engine)
        sweep(client)
        chat = received(machine, "start_task")["task_id"]
        relay(machine, chat, {"type": "hello", "protocol_version": 1})
        leaves(machine, chat, "crashed", 1)
        eventually(lambda chat=chat: client.get(f"/api/tasks/{chat}").json()["status"] == TaskStatus.FAILED)
    sweep(client)
    [errand] = client.get("/api/errands").json()
    assert errand["paused"] and errand["last_status"] == "failed"
    assert notices(engine) == ["errand_failed", "errand_failed", "errand_stopped"]


def test_a_run_cut_by_the_hours_is_done_anew_after_a_payment(kettle, engine):
    client, machine, _headers = kettle
    make_due(engine)
    sweep(client)
    chat = received(machine, "start_task")["task_id"]
    relay(machine, chat, {"type": "hello", "protocol_version": 1})
    leaves(machine, chat, "hours_exhausted", 0)
    eventually(lambda: client.get(f"/api/tasks/{chat}").json()["status"] == TaskStatus.PAUSED)
    assert client.post(f"/api/tasks/{chat}/resume").status_code == 200
    start = received(machine, "start_task")
    assert start["resume"] is False and start["goal"].startswith("/scheduled-run e")


def test_the_persons_words_in_a_paused_run_go_first(kettle, engine):
    client, machine, _headers = kettle
    make_due(engine)
    sweep(client)
    chat = received(machine, "start_task")["task_id"]
    relay(machine, chat, {"type": "hello", "protocol_version": 1})
    leaves(machine, chat, "provider_unavailable", 0)
    eventually(lambda: client.get(f"/api/tasks/{chat}").json()["status"] == TaskStatus.PAUSED)
    assert client.post(f"/api/tasks/{chat}/messages", json={"text": "look at another shop"}).status_code == 200
    assert received(machine, "start_task")["goal"] == "look at another shop"
    assert client.get("/api/errands").json()[0]["active"] is False


def test_run_now_leaves_the_schedule(kettle, engine):
    client, machine, _headers = kettle
    [before] = client.get("/api/errands").json()
    assert client.post(f"/api/errands/{before['id']}/run").status_code == 202
    received(machine, "start_task")
    [after] = client.get("/api/errands").json()
    assert after["active"] and after["next_run"] == before["next_run"]
    assert client.post(f"/api/errands/{before['id']}/run").json()["error"]["code"] == "errand_busy"


def test_a_one_time_errand_leaves_only_its_chat(cloud, engine):
    client, machine = cloud
    task_id, headers = ask_kvist(client, machine)
    assert tool(client, headers, op="add", task="remind me", at="2099-01-01T10:00").status_code == 200
    ends(client, machine, task_id)
    make_due(engine)
    sweep(client)
    chat = received(machine, "start_task")["task_id"]
    relay(machine, chat, {"type": "hello", "protocol_version": 1})
    ends(client, machine, chat)
    sweep(client)
    assert client.get("/api/errands").json() == []


def test_the_month_is_counted_from_the_runs(kettle, engine):
    client, _machine, _headers = kettle
    with in_db(engine) as db:
        errand, user = db.scalars(select(Errand)).one(), db.scalars(select(User)).one()
        chat = db.scalars(select(Task)).first()
        errand.task_id, errand.runs = chat.id, 2
        period = ledger.current_subscription(db, user.id).current_period_start
        db.add(LedgerEntry(user_id=user.id, task_id=chat.id, kind=LedgerKind.USAGE, seconds=-360, period_start=period,
                           reason="work"))
    assert client.get("/api/errands").json()[0]["month_work_seconds"] == 180 * 30


def test_an_old_runner_gets_no_errands(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    with runner(client, fake_provider) as machine:
        machine.send_json({"type": "hello", "tasks": [], "features": []})
        client.post("/api/tasks", json={"goal": "hi"})
        assert "KVIST_CLOUD_SCHEDULE_URL" not in received(machine, "start_task")["env"]


# -- what the first critic found (Dec 28) --------------------------------------------------------


def test_an_always_allow_reaches_kvist(cloud):
    client, machine = cloud
    task_id, _headers = ask_kvist(client, machine)
    relay(machine, task_id, {"type": "input_request", "request_id": "r1", "kind": "confirm"})
    relay(machine, task_id, {"type": "task_state", "state": "awaiting_input"})
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == TaskStatus.WAITING_FOR_USER)
    answer = {"request_id": "r1", "approved": True, "remember": True}
    assert client.post(f"/api/tasks/{task_id}/input", json=answer).status_code == 200
    assert received(machine, "input_response")["response"] == answer


def test_files_a_script_made_are_counted(cloud):
    client, machine = cloud
    task_id, _headers = ask_kvist(client, machine)
    relay(machine, task_id, {"type": "final", "outcome": "done", "message": "Готово."})
    relay(machine, task_id, {"type": "turn_end", "documents": ["Отчёт.xlsx"], "presentations": ["Урок.pptx"]})
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["files_made"] == 2)


def test_a_model_that_did_not_answer_is_no_success(cloud):
    client, machine = cloud
    task_id, _headers = ask_kvist(client, machine)
    relay(machine, task_id, {"type": "final", "outcome": "incomplete",
                             "message": "Agent stopped: the model is unavailable. overloaded"})
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == TaskStatus.FAILED)
    assert client.get(f"/api/tasks/{task_id}").json()["reason"] == "model_unavailable"


def test_the_first_days_limit_pauses_and_says_so(cloud):
    from types import SimpleNamespace

    from kvist_cloud import limits

    client, machine = cloud
    task_id, _headers = ask_kvist(client, machine)
    client.portal.call(limits.on_daily_limit, client.app, SimpleNamespace(task_id=task_id))
    assert received(machine, "control")["action"] == "hours_exhausted"
    relay(machine, task_id, {"type": "task_state", "state": "paused"})
    leaves(machine, task_id, "hours_exhausted")
    eventually(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == TaskStatus.PAUSED)
    assert client.get(f"/api/tasks/{task_id}").json()["reason"] == "daily_limit"


def test_files_can_be_taken_after_the_plan_ended(client_factory, engine, fake_provider):
    from kvist_cloud.models import Machine, MachineStatus, Subscription, SubscriptionStatus

    client = signed_in(client_factory, engine)
    with in_db(engine) as db:
        db.execute(update(Subscription).values(status=SubscriptionStatus.CANCELLED))
        db.execute(update(Machine).values(status=MachineStatus.ASLEEP))
    fake_provider.calls.clear()
    assert client.post("/api/machines/1/export").status_code == 202
    eventually(lambda: ("wake", "m1") in fake_provider.calls)
