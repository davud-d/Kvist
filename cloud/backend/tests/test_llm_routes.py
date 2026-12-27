# -*- coding: utf-8 -*-
"""One OpenRouter key serves every built-in model; a vendor's own key is asked first and OpenRouter takes the rest."""
from __future__ import annotations

import json

import httpx
import pytest
from conftest import make_machine, make_subscription, make_task, make_user
from llm_vendor_fake import ANTHROPIC_HOST, ANTHROPIC_JSON, DEEPSEEK_HOST, OPENAI_JSON, anthropic_stream
from test_llm_gateway import ANTHROPIC_BODY, OPENAI_BODY, SDK, TASK, Rig

from kvist_cloud import abuse, llm_auth, llm_billing, llm_routes, vendor_keys
from kvist_cloud.errors import ApiError
from kvist_cloud.llm_auth import Caller
from kvist_cloud.llm_catalog import Usage, catalog
from kvist_cloud.llm_routes import Route, VendorStream
from kvist_cloud.models import LlmReservation, ModelCall
from kvist_cloud.vendor_keys import OPENROUTER

OPENROUTER_HOST = "openrouter.ai"
OPENROUTER_KEY = "sk-or-OURS"


class World:
    """Every upstream at once: each host answers as `hosts` says, else like a healthy vendor."""

    def __init__(self) -> None:
        self.hosts: dict[str, httpx.Response | Exception] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.hosts.get(request.url.host)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)
        whole = ANTHROPIC_JSON if request.url.path.endswith("/messages") else OPENAI_JSON
        return httpx.Response(200, json=whole)

    @property
    def asked(self) -> list[str]:
        return [request.url.host for request in self.requests]

    def body(self, number: int = -1) -> dict:
        return json.loads(self.requests[number].content)


@pytest.fixture
def world():
    return World()


@pytest.fixture
def rig(client_factory, monkeypatch, world):
    monkeypatch.setattr(llm_routes, "_resting", {})
    abuse._held_micros.clear()
    rig = Rig(client_factory(world), world, monkeypatch)
    rig.keys[OPENROUTER] = OPENROUTER_KEY
    return rig


def only_openrouter(rig) -> None:
    rig.keys = {OPENROUTER: OPENROUTER_KEY}


def refused(status: int, body: dict | None = None, **headers: str) -> httpx.Response:
    return httpx.Response(status, json=body or {"error": {"message": "no"}},
                          headers={name.replace("_", "-"): value for name, value in headers.items()})


# --- one key for everything -----------------------------------------------------------------------------------------

def test_every_model_of_the_catalog_has_its_name_at_openrouter():
    assert [spec.id for spec in catalog().models.values() if spec.enabled and not spec.openrouter] == []


def test_claude_goes_to_openrouter_on_the_anthropic_wire(rig, world):
    only_openrouter(rig)
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).json() == ANTHROPIC_JSON
    request, body = world.requests[0], world.body()
    assert str(request.url) == "https://openrouter.ai/api/v1/messages"
    assert request.headers["authorization"] == f"Bearer {OPENROUTER_KEY}" and "x-api-key" not in request.headers
    assert body["model"] == "anthropic/claude-haiku-5.5"
    assert body["provider"] == {"data_collection": "deny",
                                "max_price": {"prompt": "0.101000", "completion": "0.505000"}}
    assert body["user"] and body["session_id"].startswith(body["user"])
    assert rig.settled[0][3] == "ok" and rig.settled[0][4].payee == OPENROUTER


def test_deepseek_goes_to_openrouter_never_dearer_than_the_person_pays(rig, world):
    only_openrouter(rig)
    body = {**OPENAI_BODY, "stream": True, "thinking": {"type": "enabled"}, "reasoning_effort": "high"}
    assert rig.post("openai/v1/chat/completions", body).status_code == 200
    sent = world.body()
    assert str(world.requests[0].url) == "https://openrouter.ai/api/v1/chat/completions"
    assert sent["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert sent["provider"]["max_price"] == {"prompt": "0.303000", "completion": "1.212000"}
    assert sent["provider"]["data_collection"] == "deny" and "fp4" not in sent["provider"]["quantizations"]
    assert sent["reasoning"] == {"effort": "high"}
    assert not {"thinking", "reasoning_effort", "stream_options"} & set(sent)


@pytest.mark.parametrize(("asked", "sent"), [
    ({"thinking": {"type": "disabled"}, "reasoning_effort": "high"}, {"enabled": False}),
    ({"thinking": {"type": "enabled"}}, {"enabled": True}),
    ({}, None),
])
def test_the_thinking_switch_in_openrouters_words(asked, sent):
    spec = catalog().model("deepseek-flash")
    body = {"model": "x", "messages": [], **asked}
    before = json.dumps(body)
    _, _, out = llm_routes.request(Route(OPENROUTER, "k"), catalog().vendors["deepseek"], spec, body, "u", "p")
    assert out.get("reasoning") == sent
    assert json.dumps(body) == before  # the next route builds its request from the same body


# --- who is asked, and in what order --------------------------------------------------------------------------------

def test_the_vendors_own_key_is_asked_first(rig, world):
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    rig.post("openai/chat/completions", OPENAI_BODY)
    assert world.asked == [ANTHROPIC_HOST, DEEPSEEK_HOST]
    assert [settled[4].payee for settled in rig.settled] == ["anthropic", "deepseek"]


@pytest.mark.parametrize("caller", [
    SDK, Caller(user_id=1, task_id=None, api_key_id=3, models=SDK.models, machine_id=9)], ids=["kvk", "remote"])
def test_a_personal_key_never_reaches_openrouter(rig, world, caller):
    rig.caller = caller
    world.hosts[DEEPSEEK_HOST] = refused(500)
    assert rig.post("openai/chat/completions", OPENAI_BODY).status_code == 500
    only_openrouter(rig)
    assert rig.post("openai/chat/completions", OPENAI_BODY).json()["error"]["code"] == "vendor_off"
    assert OPENROUTER_HOST not in world.asked


def test_an_openrouter_key_opens_no_model_to_personal_keys(db, settings, monkeypatch):
    monkeypatch.setattr(vendor_keys, "has_key", lambda db, settings, vendor: vendor == OPENROUTER)
    assert llm_auth.sdk_models(db, settings) == frozenset()


# --- when the vendor does not take the call -------------------------------------------------------------------------

@pytest.mark.parametrize("trouble", [
    refused(429), refused(500), refused(529), refused(401), refused(402), refused(404),
    refused(400, {"error": {"message": "Your credit balance is too low"}}), httpx.ConnectError("no route"),
], ids=["429", "500", "529", "401", "402", "404", "balance", "unreachable"])
def test_what_the_vendor_cannot_take_goes_to_openrouter_in_the_same_call(rig, world, trouble):
    world.hosts[ANTHROPIC_HOST] = trouble
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 200 and answer.json() == ANTHROPIC_JSON
    assert world.asked == [ANTHROPIC_HOST, OPENROUTER_HOST]
    assert len(rig.settled) == 1 and rig.settled[0][4].payee == OPENROUTER
    assert rig.left == rig.entered == 1 and abuse._held() == 0


def test_a_fault_of_the_request_itself_is_not_tried_again(rig, world):
    world.hosts[ANTHROPIC_HOST] = refused(400)
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 400
    assert world.asked == [ANTHROPIC_HOST]


def test_a_vendor_that_may_be_at_work_still_is_not_paid_beside(rig, world):
    world.hosts[ANTHROPIC_HOST] = httpx.ReadTimeout("slow")
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 502
    assert world.asked == [ANTHROPIC_HOST]


def test_a_vendor_that_failed_rests_and_then_is_first_again(rig, world, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(llm_routes, "_clock", lambda: now[0])
    world.hosts[ANTHROPIC_HOST] = refused(429, retry_after="45")
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    del world.hosts[ANTHROPIC_HOST]
    world.requests.clear()
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    now[0] += 46
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert world.asked == [OPENROUTER_HOST, ANTHROPIC_HOST]


def test_a_new_key_ends_the_rest(rig, world):
    world.hosts[ANTHROPIC_HOST] = refused(401)
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    llm_routes.wake("anthropic")
    world.requests.clear()
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert world.asked[0] == ANTHROPIC_HOST


def test_the_only_key_is_asked_again_even_after_it_failed(rig, world):
    only_openrouter(rig)
    world.hosts[OPENROUTER_HOST] = refused(500)
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 500
    del world.hosts[OPENROUTER_HOST]
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 200


def test_the_vendors_monthly_cap_moves_the_calls_to_openrouter(rig, world, monkeypatch):
    monkeypatch.setattr(abuse, "payee_cap", cap_on("anthropic"))
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 200
    assert world.asked == [OPENROUTER_HOST]
    monkeypatch.setattr(abuse, "payee_cap", cap_on("anthropic", OPENROUTER))
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).json()["error"]["type"] == "vendor_paused"


def cap_on(*closed: str):
    return lambda db, settings, payee, now: ApiError(503, "vendor_paused", "x") if payee in closed else None


def test_busy_wins_over_an_empty_balance_so_that_kvist_tries_again(rig, world):
    world.hosts = {ANTHROPIC_HOST: refused(429), OPENROUTER_HOST: refused(402)}
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 429
    assert len(rig.settled) == 1 and rig.settled[0][2] == Usage() and rig.settled[0][3] == "upstream_error"


# --- openrouter's own answers ---------------------------------------------------------------------------------------

def test_a_balance_held_by_calls_in_flight_is_busy_not_empty(rig, world):
    only_openrouter(rig)
    world.hosts[OPENROUTER_HOST] = refused(402, retry_after="3")
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 429
    world.hosts[OPENROUTER_HOST] = refused(402)
    assert rig.post("anthropic/v1/messages", ANTHROPIC_BODY).status_code == 502


def test_an_error_inside_a_200_is_an_error(rig, world):
    only_openrouter(rig)
    world.hosts[OPENROUTER_HOST] = refused(200, {"error": {"code": 502, "message": "host died"}})
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 502 and "host died" not in answer.text
    assert rig.settled[0][2] == Usage() and rig.settled[0][3] == "upstream_error"


def test_a_whole_answers_thinking_comes_under_deepseeks_name(rig, world):
    only_openrouter(rig)
    message = {"role": "assistant", "content": "Hi", "reasoning": "hm", "reasoning_details": [{"text": "hm"}]}
    world.hosts[OPENROUTER_HOST] = refused(200, {**OPENAI_JSON, "choices": [{"message": message}]})
    answer = rig.post("openai/chat/completions", OPENAI_BODY).json()
    assert answer["choices"][0]["message"] == {"role": "assistant", "content": "Hi", "reasoning_content": "hm"}


def test_a_streams_thinking_too_wherever_the_chunks_are_cut():
    events = [{"choices": [{"delta": {"reasoning": "думаю", "reasoning_details": []}}]},
              {"choices": [{"delta": {"content": 'the word "reasoning" stays'}}]}]
    raw = b": OPENROUTER PROCESSING\n\n" + b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n" for event in events) + b"data: [DONE]"
    for size in (1, 7, len(raw)):
        stream = VendorStream()
        out = b"".join(stream.feed(raw[at:at + size]) for at in range(0, len(raw), size)) + stream.rest()
        lines = [line for line in out.split(b"\n") if line]
        assert lines[0] == b": OPENROUTER PROCESSING" and lines[-1] == b"data: [DONE]"
        assert json.loads(lines[1][6:])["choices"][0]["delta"] == {"reasoning_content": "думаю"}
        assert json.loads(lines[2][6:]) == events[1]


def test_a_claude_stream_through_openrouter_is_untouched(rig, world):
    only_openrouter(rig)
    raw = b"".join(anthropic_stream())
    world.hosts[OPENROUTER_HOST] = httpx.Response(200, content=raw, headers={"content-type": "text/event-stream"})
    answer = rig.post("anthropic/v1/messages", {**ANTHROPIC_BODY, "stream": True})
    assert answer.content == raw and rig.settled[0][3] == "ok"


def test_the_payee_is_written_with_the_call(db):
    user = make_user(db)
    make_subscription(db, user)
    task = make_task(db, user, make_machine(db, user))
    caller = Caller(user_id=user.id, task_id=task.id, api_key_id=None, models=TASK.models)
    for payee in ("", OPENROUTER):
        row = LlmReservation(user_id=user.id, task_id=task.id, seconds=1)
        db.add(row)
        db.flush()
        llm_billing.settle(db, row.id, caller, catalog().model("deepseek-flash"), Usage(output_tokens=1), "ok",
                           llm_billing.CallMeta("", "", 1, payee))
    assert [(call.vendor, call.payee) for call in db.query(ModelCall).order_by(ModelCall.id)] == [
        ("deepseek", "deepseek"), ("deepseek", OPENROUTER)]
