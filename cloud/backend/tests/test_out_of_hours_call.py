# -*- coding: utf-8 -*-
"""The hours run out under a task at work: when it pauses, what a payment does to that pause, and what it must not."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from conftest import make_machine, make_subscription, make_task
from platega_fake import callback as platega_callback
from platega_fake import open_checkout as platega_checkout
from platega_fake import paid_client
from sqlalchemy import delete, select

from kvist_cloud import gateway, limits, llm_auth, llm_gateway, llm_wire, regions, vendor_keys
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.errors import ApiError
from kvist_cloud.llm_catalog import catalog
from kvist_cloud.models import LedgerEntry, LedgerKind, LlmReservation, Machine, Task, TaskEvent, TaskStatus, User
from kvist_cloud.tasks import HOURS_PAID

FLASH, SONNET, OPUS = "deepseek-flash", "claude-sonnet-5-5", "claude-opus-5-5"
# The core's first request with its tools and system prompt: 183 kB, about 72 000 tokens by the gateway's estimate.
FIRST_REQUEST = "hello wo" * 22_400
FEW_SECONDS = 100 / 3600  # more than none, too few for any call


def event(**fields) -> dict:
    return {"type": "event", "event": fields}


def exit_message(reason: str = "hours_exhausted") -> dict:
    return {"type": "task_exit", "exit_code": 0, "reason": reason}


# What Kvist's core says after a 402 (agent_runtime._handle_model_error): an answer, not an error.
CORE_GAVE_UP = event(type="final", outcome="incomplete", user_messages=[],
                     message="Agent stopped: the model is unavailable. Provider account has insufficient balance.")
PAUSED_AT_A_SAFE_POINT = event(type="final", outcome="incomplete", user_messages=[], message="Paused.", paused=True)
DONE = event(type="final", outcome="done", user_messages=[], message="All done.")
# The grace is over and Kvist has not paused: the runner cancels it (runner task._watch).
GRACE_OVER = (event(type="task_state", state="cancelling"), event(type="task_state", state="cancelled"),
              event(type="final", outcome="incomplete", message="Agent run stopped by you.", user_messages=[]),
              event(type="turn_end"))


class World:
    """One account with a task at work, its runner's messages, and what the server sent to the machine."""

    def __init__(self, client_factory, monkeypatch, plan="trial", hours=FEW_SECONDS, model=FLASH) -> None:
        self.client, self.platega = paid_client(client_factory)
        self.app, self.model, self.sent, self.reachable = self.client.app, model, [], True
        monkeypatch.setattr(vendor_keys, "key_for", lambda *_: "sk-ours")
        monkeypatch.setattr(vendor_keys, "has_key", lambda *_: True)
        monkeypatch.setattr(regions, "locked", lambda *_: False)
        monkeypatch.setattr(llm_auth, "peer_in_task_networks", lambda *_: True)
        monkeypatch.setattr(llm_gateway, "IN_FLIGHT_WAIT_SECONDS", 0)
        monkeypatch.setattr(self.app.state.gateway, "send", self._send)
        monkeypatch.setattr(self.app.state.gateway, "connected", lambda _machine_id: True)
        settings = self.app.state.settings
        with session_scope(self.app.state.session_factory) as db:
            user = db.get(User, 1)
            user.model_provider, user.model_name = "kvist", model
            make_subscription(db, user, plan, hours=hours)
            machine = make_machine(db, user)
            self.machine = machine.id
            if plan == "remote":
                machine.provider = "remote"
            self.task = self.another_task(db)
            self.token = (llm_auth.issue_machine_key(db, settings, machine) if plan == "remote"
                          else llm_auth.task_token(settings, self.task, machine.id))

    def another_task(self, db, status=TaskStatus.RUNNING, model="") -> int:
        machine = db.get(Machine, self.machine)
        task = make_task(db, db.get(User, 1), machine, status=status)
        if machine.provider != "remote":
            task.model_id, task.model_coef = self.model, catalog().models[self.model].coef
        name = model or self.model
        db.add(TaskEvent(task_id=task.id, seq=1, type="hello", created_at=utcnow(),
                         payload={"type": "hello", "models": {"fast": name, "smart": name}}))
        task.next_seq = 2
        return task.id

    async def _send(self, _machine_id, message) -> bool:
        if self.reachable:
            self.sent.append(message)
        return self.reachable

    def scope(self):
        return session_scope(self.app.state.session_factory)

    def body(self) -> dict:
        return {"model": self.model, "stream": True, "messages": [{"role": "user", "content": FIRST_REQUEST}]}

    @property
    def wire(self) -> str:
        return catalog().vendors[catalog().models[self.model].vendor].wire

    def call(self):
        path = "anthropic/v1/messages" if self.wire == "anthropic" else "openai/v1/chat/completions"
        return self.client.post(f"/gateway/llm/{path}", json=self.body(),
                                headers={"authorization": f"Bearer {self.token}"})

    def prepared(self) -> tuple[llm_auth.Caller, llm_wire.Prepared]:
        with self.scope() as db:
            caller = llm_auth.resolve(db, self.app.state.settings, self.token, "10.0.0.1")
        return caller, llm_wire.prepare(self.wire, self.body(), caller.models, catalog(), "u")

    def start_a_call(self) -> int:
        """A call that is streaming now: what the gateway does up to its reservation."""
        caller, prepared = self.prepared()
        reservation = llm_gateway._reserve(self.app, caller, catalog().models[self.model], prepared)
        assert isinstance(reservation, int), reservation
        return reservation

    def runner_says(self, *messages) -> None:
        for message in messages:
            self.client.portal.call(gateway.handle, self.app, self.machine, {**message, "task_id": self.task})

    def hours_over(self) -> None:
        self.client.portal.call(limits.on_hours_exhausted, self.app, self.machine)

    def pay(self, kind="hours") -> None:
        transaction = platega_checkout(self.client, kind)
        self.platega.pay(transaction)
        assert platega_callback(self.client, transaction).status_code == 200
        assert platega_callback(self.client, transaction).status_code == 200  # a retried webhook changes nothing

    def state(self, task_id=None) -> tuple[str, str]:
        with self.scope() as db:
            task = db.get(Task, task_id or self.task)
            return task.status, task.status_reason

    def reason_on_the_page(self) -> str:
        return self.client.get(f"/api/tasks/{self.task}").json()["reason"]

    def types(self) -> list[str]:
        return [message["type"] for message in self.sent]


@pytest.fixture
def world(client_factory, monkeypatch):
    return lambda **options: World(client_factory, monkeypatch, **options)


PAUSED = (TaskStatus.PAUSED, "hours_exhausted")
STARTED = (TaskStatus.STARTING, "")
plans = pytest.mark.parametrize("plan", ["trial", "remote"])


# -- a call the hours cannot pay --------------------------------------------------------------------------------


@plans
def test_the_task_pauses_for_hours_and_is_not_started_into_the_same_refusal(world, plan):
    here = world(plan=plan)
    answer = here.call()
    assert (answer.status_code, answer.json()["error"]["code"]) == (402, "hours_exhausted")
    assert here.sent == [{"type": "control", "task_id": here.task, "action": "hours_exhausted"}]
    here.runner_says({"type": "task_reason", "reason": "hours_exhausted"}, CORE_GAVE_UP, exit_message())
    assert here.state() == PAUSED and here.reason_on_the_page() == "hours_exhausted"
    assert here.types() == ["control"]  # no start_task: nothing was paid
    with here.scope() as db:
        assert db.scalar(select(LlmReservation)) is None
        assert sum(entry.seconds for entry in db.scalars(select(LedgerEntry))) == 100


def test_only_the_callers_task_pauses(world):
    """One task's long conversation no longer fits the hours; the other's short one may."""
    here = world()
    with here.scope() as db:
        other = here.another_task(db)
    here.call()
    assert here.state()[1] == "hours_exhausted" and here.state(other) == (TaskStatus.RUNNING, "")


def test_on_a_remote_machine_only_what_works_on_a_built_in_model_pauses(world):
    here = world(plan="remote")
    with here.scope() as db:
        own_key = here.another_task(db, model="gpt-5")
        waiting = here.another_task(db, status=TaskStatus.WAITING_FOR_USER)
    here.call()
    assert here.state() == (TaskStatus.RUNNING, "hours_exhausted")
    assert here.state(own_key) == (TaskStatus.RUNNING, "")
    assert here.state(waiting) == (TaskStatus.WAITING_FOR_USER, "")  # it asks the person, not the model


def test_the_daily_limit_of_a_new_payer_pauses_under_its_own_name(world):
    """Not "hours are out": a payment would not lift it.

    Unpaused, the task would read as done with an English refusal.
    """
    here = world(plan="start", hours=50, model=OPUS)
    with here.scope() as db:
        entry = db.scalar(select(LedgerEntry))
        db.add(LedgerEntry(user_id=1, period_start=entry.period_start, kind=LedgerKind.MODEL_OVERAGE, seconds=-59_000))
    answer = here.call()
    assert (answer.status_code, answer.json()["error"]["type"]) == (402, "new_account_daily_limit")
    assert here.state() == (TaskStatus.RUNNING, "daily_limit") and len(here.sent) == 1


# -- only calls in flight are in the way ------------------------------------------------------------------------


@pytest.mark.parametrize(("options", "in_flight"), [
    ({"plan": "trial", "hours": 5, "model": SONNET}, 2),
    ({"plan": "trial", "hours": 1.25}, 3),
    ({"plan": "start", "hours": 50, "model": OPUS}, 3),  # the new payer's daily third, not the balance
])
def test_calls_in_flight_never_pause_a_task_whose_hours_are_there(world, options, in_flight):
    here = world(**options)
    for _ in range(in_flight):
        here.start_a_call()
    answer = here.call()
    assert answer.status_code == 429  # the core tries it again
    assert here.state() == (TaskStatus.RUNNING, "") and here.sent == []


def test_a_call_waits_for_the_hours_a_call_in_flight_holds(world, monkeypatch):
    here = world(hours=1.25)
    for _ in range(3):
        here.start_a_call()
    monkeypatch.setattr(llm_gateway, "IN_FLIGHT_WAIT_SECONDS", 20)
    looks = []

    async def the_others_end(seconds):
        looks.append(seconds)
        if len(looks) == 2:
            with here.scope() as db:
                db.execute(delete(LlmReservation))

    monkeypatch.setattr(llm_gateway, "asyncio", SimpleNamespace(sleep=the_others_end))
    caller, prepared = here.prepared()

    async def connected() -> bool:
        return False

    request = SimpleNamespace(app=here.app, is_disconnected=connected)
    spec = catalog().models[here.model]
    assert isinstance(asyncio.run(llm_gateway._reserve_or_wait(request, caller, spec, prepared)), int)
    assert len(looks) == 2
    # The answer is as long as the freed hours allow, not as short as the first look could give.
    assert prepared.max_tokens == prepared.body["max_tokens"] > 50_000


def test_a_persons_own_tool_is_told_at_once(world, monkeypatch):
    here = world(hours=1.25)
    here.start_a_call()
    monkeypatch.setattr(llm_gateway, "IN_FLIGHT_WAIT_SECONDS", 20)
    tool = llm_auth.Caller(user_id=1, task_id=None, api_key_id=1, models=frozenset({here.model}))
    # About 3000 of the 4500 base seconds at the penalty of such a key; the call in flight holds half of them.
    asked = llm_wire.Prepared(body={}, model_id=here.model, stream=True, max_tokens=40_000, input_estimate=1000,
                              prefix_hash="")
    no_wait = SimpleNamespace(app=here.app)  # a second look would ask it whether the tool is still there
    answer = asyncio.run(llm_gateway._reserve_or_wait(no_wait, tool, catalog().models[here.model], asked))
    assert isinstance(answer, ApiError) and answer.status == 429
    assert asked.max_tokens == 40_000  # what the tool asked for is its own business


# -- a payment and the pause --------------------------------------------------------------------------------------


@plans
def test_a_payment_brings_the_paused_task_back(world, plan):
    here = world(plan=plan)
    here.call()
    here.runner_says(CORE_GAVE_UP, exit_message())
    here.pay()
    assert here.state() == STARTED
    starts = [message for message in here.sent if message["type"] == "start_task"]
    assert len(starts) == 1 and starts[0]["resume"] is True


@plans
@pytest.mark.parametrize("ending", [(PAUSED_AT_A_SAFE_POINT,), GRACE_OVER, (CORE_GAVE_UP,), ()],
                         ids=["paused", "the grace ended in a cancel", "the core gave up", "killed"])
def test_a_payment_while_the_pause_is_on_its_way_loses_nothing(world, plan, ending):
    here = world(plan=plan)
    here.hours_over()
    here.pay()
    assert here.state() == (TaskStatus.RUNNING, HOURS_PAID)
    assert here.reason_on_the_page() == ""  # the mark is the server's own, not a word to show
    # The runner's own report of the reason may cross the payment: it must not take the payment's effect away.
    here.runner_says({"type": "task_reason", "reason": "hours_exhausted"}, *ending)
    assert here.reason_on_the_page() == ""
    here.runner_says(exit_message())
    assert here.state() == STARTED
    assert here.types() == ["control", "start_task"]


def test_a_payment_between_the_pause_and_the_exit_starts_it_after_the_exit_too(world):
    """The runner drops a start that comes while the old process still listens."""
    here = world()
    here.call()
    here.runner_says(CORE_GAVE_UP, event(type="turn_end"))
    here.pay()
    here.runner_says(exit_message())
    assert here.state() == STARTED and here.types() == ["control", "start_task", "start_task"]


def test_a_payment_that_gives_no_hours_leaves_the_pause_unpaid(world):
    """Remote counts no hours of its own, so "has hours" is always true there: the pack decides."""
    here = world(plan="remote", hours=0)
    here.hours_over()
    here.client.portal.call(limits.resume_after_payment, here.app, 1)
    assert here.state() == (TaskStatus.RUNNING, "hours_exhausted")


def test_a_paid_task_that_cannot_go_on_shows_why_it_waits(world):
    here = world()
    here.hours_over()
    here.pay()
    with here.scope() as db:  # the money went back before the run had ended
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.kind == LedgerKind.PURCHASE))
        db.add(LedgerEntry(user_id=1, period_start=entry.period_start, kind=LedgerKind.REVERSAL, seconds=-37_000))
    here.runner_says(PAUSED_AT_A_SAFE_POINT, exit_message())
    assert here.state() == PAUSED


# -- what a payment must not bring back ----------------------------------------------------------------------------


@pytest.mark.parametrize("ending", [(PAUSED_AT_A_SAFE_POINT,), GRACE_OVER], ids=["paused", "the grace ran out"])
def test_a_pause_the_person_made_stays_theirs(world, ending):
    here = world()
    here.call()
    assert here.client.post(f"/api/tasks/{here.task}/pause").status_code == 200
    here.runner_says(*ending, exit_message())
    assert here.state() == (TaskStatus.PAUSED, "user") and "start_task" not in here.types()
    here.pay()
    assert here.state() == (TaskStatus.PAUSED, "user") and "start_task" not in here.types()


@pytest.mark.parametrize("ending", [(), (PAUSED_AT_A_SAFE_POINT,), (event(type="task_state", state="paused"),),
                                    GRACE_OVER], ids=["killed", "paused", "paused without a word", "cancelled"])
def test_a_task_the_person_cancelled_stays_cancelled(world, ending):
    here = world()
    here.call()
    assert here.client.post(f"/api/tasks/{here.task}/cancel").status_code == 200
    here.runner_says(*ending, exit_message())
    assert here.state()[0] == TaskStatus.CANCELLED
    here.pay()
    assert here.state()[0] == TaskStatus.CANCELLED and "start_task" not in here.types()


@pytest.mark.parametrize("paid", [False, True])
@pytest.mark.parametrize("ending", [
    (DONE,), (event(type="stream_commit", text="Here is the answer."), event(type="turn_end"))], ids=["task", "chat"])
def test_work_that_was_finished_before_the_pause_came_is_done(world, ending, paid):
    here = world()
    here.hours_over()
    if paid:
        here.pay()
    here.runner_says(*ending, exit_message())
    if not paid:
        here.pay()
    assert here.state() == (TaskStatus.DONE, "") and "start_task" not in here.types()


# -- the machine went away meanwhile -------------------------------------------------------------------------------


def runner_back(here, *task_ids) -> None:
    here.reachable = True
    here.client.portal.call(gateway.handle, here.app, here.machine,
                            {"type": "hello", "tasks": [{"task_id": task_id} for task_id in task_ids]})


def test_a_pause_asked_for_while_the_machine_was_away_is_asked_for_again(world):
    here = world()
    here.reachable = False
    here.call()
    assert here.sent == []
    runner_back(here, here.task)
    assert {"type": "control", "task_id": here.task, "action": "hours_exhausted"} in here.sent
    assert here.state() == (TaskStatus.RUNNING, "hours_exhausted")


@pytest.mark.parametrize("paid", ["before it is back", "after"])
def test_a_run_that_ended_with_its_machine_still_waits_for_hours(world, paid):
    here = world()
    here.hours_over()
    if paid == "before it is back":
        here.pay()
    runner_back(here)
    if paid == "after":
        assert here.state() == PAUSED
        here.pay()
    assert here.state() == STARTED and here.types().count("start_task") == 1


def test_a_task_not_sent_to_its_machine_yet_gets_no_mark(world):
    """The mark would stay on it when it runs, and the pause it needs at the real end would never be asked for."""
    here = world()
    with here.scope() as db:
        waiting = here.another_task(db, status=TaskStatus.STARTING)
        sent = here.another_task(db, status=TaskStatus.STARTING)
        db.get(Task, sent).started_at = utcnow()
    here.hours_over()
    assert here.state(waiting) == (TaskStatus.STARTING, "")
    assert here.state(sent) == (TaskStatus.STARTING, "hours_exhausted")


def test_a_cancelled_run_that_ended_with_its_machine_stays_cancelled(world):
    here = world()
    here.call()
    here.client.post(f"/api/tasks/{here.task}/cancel")
    runner_back(here)
    assert here.state()[0] == TaskStatus.CANCELLED
    here.pay()
    assert here.state()[0] == TaskStatus.CANCELLED and "start_task" not in here.types()


# -- other ends of a run ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("mark", ["machine_sleeping", "core_updated", "invalid_key"])
def test_work_finished_before_any_pause_came_is_done(world, mark):
    """Continued later, it would find no checkpoint of its own."""
    here = world(hours=2)
    here.runner_says({"type": "task_reason", "reason": mark},
                     {"type": "event", "event": {"type": "final", "message": "All done.", "outcome": "done"}},
                     exit_message(mark))
    assert here.state() == (TaskStatus.DONE, "")


def test_the_hours_running_out_leave_the_persons_pause_theirs(world):
    here = world(hours=2)
    here.client.post(f"/api/tasks/{here.task}/pause")
    here.hours_over()
    # The runner is still told: the hours are over for the command that keeps the pause waiting too.
    assert here.sent[-1] == {"type": "control", "task_id": here.task, "action": "hours_exhausted"}
    assert here.state() == (TaskStatus.RUNNING, "user")
    here.runner_says(exit_message())
    assert here.state() == (TaskStatus.PAUSED, "user")
    here.pay()
    assert here.state() == (TaskStatus.PAUSED, "user")


def test_a_release_switch_does_not_go_on_with_what_the_person_paused(world):
    here = world(hours=2)
    here.client.post(f"/api/tasks/{here.task}/pause")
    here.app.state.updates.applying[here.machine] = utcnow()
    here.runner_says({**exit_message("core_updated"), "said_hello": True})
    assert here.state() == (TaskStatus.PAUSED, "user")


def test_a_release_switch_that_failed_starts_what_it_stopped(world):
    here = world(hours=2)
    here.app.state.updates.applying[here.machine] = utcnow()
    here.runner_says({**exit_message("core_updated"), "said_hello": True})
    assert here.state() == STARTED and "start_task" not in here.types()
    here.runner_says({"type": "update_failed", "release": "r2", "reason": "disk"})
    assert here.types().count("start_task") == 1


@pytest.mark.parametrize("status", [TaskStatus.STARTING, TaskStatus.CANCELLED])
@pytest.mark.parametrize("wrote", ["", "do this instead"])
def test_a_stopped_task_the_runner_came_back_without_is_settled(world, status, wrote):
    here = world(hours=2)
    with here.scope() as db:
        task = db.get(Task, here.task)
        task.status, task.status_reason, task.started_at, task.pending_text = status, "cancelled", utcnow(), wrote
    here.runner_says({"type": "hello", "tasks": []})
    started = [message["goal"] for message in here.sent if message["type"] == "start_task"]
    assert started == ([wrote] if wrote else [])
    assert here.state() == (STARTED if wrote else (TaskStatus.CANCELLED, "cancelled"))


def test_a_stopped_run_that_is_still_ending_is_left_to_its_exit(world):
    here = world(hours=2)
    with here.scope() as db:
        task = db.get(Task, here.task)
        task.status, task.status_reason, task.pending_text = TaskStatus.CANCELLED, "cancelled", "do this instead"
    here.runner_says({"type": "hello", "tasks": [{"task_id": here.task, "running": True}]})
    assert here.state()[0] == TaskStatus.CANCELLED and "start_task" not in here.types()
