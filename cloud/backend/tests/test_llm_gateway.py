# -*- coding: utf-8 -*-
"""The model gateway: token auth, the flow of a call, what goes upstream, and that every reservation is settled once."""
from __future__ import annotations

import asyncio
import hashlib
import json

import httpx
import pytest
from conftest import dev_login, make_machine, make_user
from llm_vendor_fake import ANTHROPIC_HOST, DEEPSEEK_HOST, VendorFake, anthropic_stream
from llm_vendor_fake import Seen as _Seen  # noqa: F401  (re-exported for readers of the tests)

from kvist_cloud import abuse, llm_billing, llm_gateway, llm_wire, regions, vendor_keys
from kvist_cloud.db import session_scope
from kvist_cloud.errors import ApiError
from kvist_cloud.llm_auth import Caller
from kvist_cloud.llm_catalog import Usage, catalog
from kvist_cloud.llm_wire import Prepared, WireError

OUR_KEYS = {"anthropic": "sk-ant-OURS", "deepseek": "sk-ds-OURS"}
TASK = Caller(user_id=1, task_id=7, api_key_id=None, models=frozenset({"deepseek-flash", "claude-haiku-5-5"}))
SDK = Caller(user_id=1, task_id=None, api_key_id=3, models=frozenset({"claude-sonnet-5-5", "deepseek-flash"}))
ANTHROPIC_BODY = {"model": "claude-sonnet-5-5", "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]}
OPENAI_BODY = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "hi"}]}


class FakeReader:
    """Stands in for WIRE's reader: final usage appears once the vendor's last usage event has been read."""

    def __init__(self, wire: str) -> None:
        self.wire = wire
        self.seen: Usage | None = None
        self._input = 0

    def feed_event(self, data: bytes) -> None:
        event = json.loads(data)
        usage = event.get("usage") or event.get("message", {}).get("usage") or {}
        if event.get("type") == "message_start":
            self._input = usage["input_tokens"]
        elif event.get("type") == "message_delta":
            self.seen = Usage(input_tokens=self._input, output_tokens=usage["output_tokens"])
        elif "prompt_tokens" in usage:
            self.seen = Usage(input_tokens=usage["prompt_tokens"], output_tokens=usage["completion_tokens"])

    def feed_body(self, body: bytes) -> None:
        usage = json.loads(body)["usage"]
        self.seen = Usage(input_tokens=usage.get("input_tokens", usage.get("prompt_tokens", 0)),
                          output_tokens=usage.get("output_tokens", usage.get("completion_tokens", 0)))

    @property
    def usage(self) -> Usage | None:
        return self.seen


class Rig:
    """A client on the fake vendor, with the other streams' modules replaced by recorders."""

    def __init__(self, client, vendor: VendorFake, monkeypatch) -> None:
        self.client = client
        self.vendor = vendor
        self.settled: list[tuple] = []
        self.reserved: list[tuple] = []
        self.admitted: list[tuple] = []
        self.entered = 0
        self.left = 0
        self.reserve_result: int | ApiError = 55
        self.admit_result: ApiError | None = None
        self.enter_result = True
        self.locked = False
        self.keys = dict(OUR_KEYS)
        self.caller: Caller | None = TASK
        self.prepare_calls: list[tuple] = []
        self.settle_error: Exception | None = None
        self._patch(monkeypatch)

    def _patch(self, monkeypatch) -> None:
        monkeypatch.setattr(llm_gateway, "UsageReader", FakeReader)
        monkeypatch.setattr(llm_gateway, "resolve", self._resolve)
        monkeypatch.setattr(vendor_keys, "key_for", lambda db, vault, settings, vendor: self.keys.get(vendor, ""))
        monkeypatch.setattr(regions, "locked", lambda db, user_id, vendor, now: self.locked)
        monkeypatch.setattr(abuse, "admit", self._admit)
        monkeypatch.setattr(abuse, "enter", self._enter)
        monkeypatch.setattr(abuse, "leave", self._leave)
        monkeypatch.setattr(llm_billing, "reserve", self._reserve)
        monkeypatch.setattr(llm_billing, "settle", self._settle)
        original = llm_wire.prepare

        def prepare(wire, body, allowed, cat, end_user):
            self.prepare_calls.append((wire, dict(body), allowed, end_user))
            return original(wire, body, allowed, cat, end_user)
        monkeypatch.setattr(llm_wire, "prepare", prepare)

    def _resolve(self, db, settings, token, peer):
        return self.caller if token == "good-token" else None

    def _admit(self, db, settings, caller, spec, prefix_hash, client_ip, now):
        self.admitted.append((spec.id, prefix_hash, client_ip))
        return self.admit_result

    def _enter(self, caller, plan_id):
        self.entered += 1
        return self.enter_result

    def _leave(self, caller):
        self.left += 1

    def _reserve(self, db, caller, spec, prepared, now):
        self.reserved.append((spec.id, prepared.model_id))
        return self.reserve_result

    def _settle(self, db, reservation_id, caller, spec, usage, status, meta):
        if self.settle_error is not None:
            raise self.settle_error
        self.settled.append((reservation_id, spec.id, usage, status, meta))

    def post(self, path: str, body: dict, **headers):
        return self.client.post(f"/gateway/llm/{path}", json=body, headers={"authorization": "Bearer good-token",
                                                                              **headers})


@pytest.fixture
def rig(client_factory, monkeypatch):
    vendor = VendorFake()
    return Rig(client_factory(vendor), vendor, monkeypatch)


def _only(rig: Rig):
    assert len(rig.settled) == 1, rig.settled
    assert rig.left == rig.entered == 1
    return rig.settled[0]


# --- happy paths ---------------------------------------------------------------------------------------------------

def test_anthropic_non_streaming(rig):
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 200 and answer.json()["content"][0]["text"] == "Hi"
    request = rig.vendor.requests[0]
    assert (request.host, request.path) == (ANTHROPIC_HOST, "/v1/messages")
    reservation, spec, usage, status, meta = _only(rig)
    assert (reservation, spec, status) == (55, "claude-sonnet-5-5", "ok")
    assert usage == Usage(input_tokens=11, output_tokens=7)
    assert meta.client_ip == "" and meta.duration_ms >= 0


def test_anthropic_streaming_is_forwarded_unchanged_and_settled_with_usage(rig):
    answer = rig.post("anthropic/v1/messages", {**ANTHROPIC_BODY, "stream": True})
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/event-stream")
    assert answer.content == b"".join(anthropic_stream())
    _, _, usage, status, _ = _only(rig)
    assert status == "ok" and usage == Usage(input_tokens=11, output_tokens=7)


@pytest.mark.parametrize("path", ["openai/chat/completions", "openai/v1/chat/completions"])
def test_openai_non_streaming_on_both_paths(rig, path):
    answer = rig.post(path, OPENAI_BODY)
    assert answer.status_code == 200 and answer.json()["choices"][0]["message"]["content"] == "Hi"
    request = rig.vendor.requests[0]
    assert (request.host, request.path) == (DEEPSEEK_HOST, "/chat/completions")
    assert _only(rig)[2] == Usage(input_tokens=20, output_tokens=5)


def test_openai_streaming(rig):
    answer = rig.post("openai/chat/completions", {**OPENAI_BODY, "stream": True})
    assert answer.status_code == 200 and b"[DONE]" in answer.content
    _, _, usage, status, _ = _only(rig)
    assert status == "ok" and usage == Usage(input_tokens=20, output_tokens=5)


def test_the_vendor_is_called_by_its_own_model_name(rig, monkeypatch):
    spec = catalog().model("deepseek-flash")
    prepared = Prepared({"model": "x", "stream": False}, spec.id, False, 1, 1, "h")
    monkeypatch.setattr(llm_wire, "prepare", lambda *a: prepared)
    rig.post("openai/chat/completions", OPENAI_BODY)
    assert rig.vendor.requests[0].body["model"] == spec.upstream


# --- auth ----------------------------------------------------------------------------------------------------------

def test_no_token_or_a_bad_token_is_401_and_nothing_is_called(rig):
    for headers in ({}, {"authorization": "Bearer nope"}, {"x-api-key": "nope"}, {"authorization": "Basic good-token"}):
        answer = rig.client.post("/gateway/llm/anthropic/v1/messages", json=ANTHROPIC_BODY, headers=headers)
        assert answer.status_code == 401
        assert answer.json()["type"] == "error"
    assert not rig.vendor.requests and not rig.reserved and rig.entered == 0


def test_the_token_may_come_in_x_api_key(rig):
    answer = rig.client.post("/gateway/llm/anthropic/v1/messages", json=ANTHROPIC_BODY,
                             headers={"x-api-key": "good-token"})
    assert answer.status_code == 200


def test_a_logged_in_browser_gets_401_without_a_token(client_factory):
    """The real resolver, no patches: a session cookie is not a credential here."""
    vendor = VendorFake()
    client = client_factory(vendor, AUTH_DEV_LOGIN="true")
    dev_login(client)
    for path, body in (("anthropic/v1/messages", ANTHROPIC_BODY), ("openai/chat/completions", OPENAI_BODY)):
        assert client.post(f"/gateway/llm/{path}", json=body).status_code == 401
    assert client.get("/gateway/llm/openai/models").status_code == 401
    assert not vendor.requests


def test_a_real_task_token_is_accepted_by_the_real_resolver(client_factory, monkeypatch):
    from conftest import make_task

    from kvist_cloud.llm_auth import task_token

    vendor = VendorFake()
    client = client_factory(vendor)
    monkeypatch.setattr(vendor_keys, "key_for", lambda *a: "k")
    with session_scope(client.app.state.session_factory) as db:
        user = make_user(db)
        machine = make_machine(db, user)
        task = make_task(db, user, machine)
        task.model_id = "deepseek-flash"
        token = task_token(client.app.state.settings, task.id, machine.id)
    answer = client.post("/gateway/llm/openai/chat/completions", json=OPENAI_BODY,
                         headers={"authorization": f"Bearer {token}"})
    assert answer.status_code == 200


def test_a_body_that_is_not_a_json_object_is_400(rig):
    answer = rig.client.post("/gateway/llm/openai/chat/completions", content=b"[1]",
                             headers={"authorization": "Bearer good-token"})
    assert answer.status_code == 400 and not rig.vendor.requests


# --- what goes upstream --------------------------------------------------------------------------------------------

def test_client_headers_are_not_forwarded_and_our_key_is_used(rig):
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY, cookie="kvist_session=abc", **{
        "x-forwarded-for": "1.2.3.4", "anthropic-beta": "x-beta", "user-agent": "evil/1", "x-custom": "y",
        "anthropic-version": "1999-01-01"})
    headers = rig.vendor.requests[0].headers
    assert headers["x-api-key"] == OUR_KEYS["anthropic"]
    assert headers["anthropic-version"] == "2023-06-01"
    for name in ("cookie", "x-forwarded-for", "anthropic-beta", "authorization", "x-custom"):
        assert name not in headers
    assert "evil" not in headers.get("user-agent", "") and "good-token" not in json.dumps(headers)


def test_the_inline_tools_beta_is_ours_and_only_for_system_role_messages(rig):
    rig.post("anthropic/v1/messages", ANTHROPIC_BODY, **{"anthropic-beta": "context-1m-2025-08-07"})
    assert "anthropic-beta" not in rig.vendor.requests[0].headers
    with_system = {**ANTHROPIC_BODY, "messages": [{"role": "system", "content": "s"}, *ANTHROPIC_BODY["messages"]]}
    rig.post("anthropic/v1/messages", with_system, **{"anthropic-beta": "context-1m-2025-08-07"})
    assert rig.vendor.requests[1].headers["anthropic-beta"] == "inline-tools-2026-09-15"


def test_openai_upstream_uses_our_bearer_only(rig):
    rig.post("openai/chat/completions", OPENAI_BODY, cookie="s=1", **{"x-api-key": "good-token"})
    headers = rig.vendor.requests[0].headers
    assert headers["authorization"] == f"Bearer {OUR_KEYS['deepseek']}"
    assert "x-api-key" not in headers and "cookie" not in headers


def test_nothing_of_the_vendors_headers_comes_back(rig):
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert "set-cookie" not in answer.headers and "x-vendor-secret" not in answer.headers
    assert answer.headers["x-request-id"].startswith("req_")
    streamed = rig.post("openai/chat/completions", {**OPENAI_BODY, "stream": True})
    assert "x-vendor-secret" not in streamed.headers


def test_end_user_is_a_hash_of_the_user_and_the_secret_and_the_prefix_hash_is_recorded(rig):
    rig.post("openai/chat/completions", OPENAI_BODY)
    secret = rig.client.app.state.settings.session_secret
    expected = hashlib.sha256(f"kvist-user:{TASK.user_id}:{secret}".encode()).hexdigest()[:16]
    assert rig.prepare_calls[0][3] == expected and len(expected) == 16
    assert rig.prepare_calls[0][2] == TASK.models
    assert rig.settled[0][4].prefix_hash == ""


def test_call_meta_carries_the_prefix_hash_and_the_ip_for_sdk_only(rig, monkeypatch):
    spec = catalog().model("deepseek-flash")
    monkeypatch.setattr(llm_wire, "prepare",
                        lambda *a: Prepared({"messages": []}, spec.id, False, 5, 5, "abcd1234abcd1234"))
    rig.post("openai/chat/completions", OPENAI_BODY)
    assert rig.settled[0][4].prefix_hash == "abcd1234abcd1234" and rig.settled[0][4].client_ip == ""
    rig.caller = SDK
    rig.post("openai/chat/completions", OPENAI_BODY)
    assert rig.settled[1][4].client_ip == "127.0.0.1"
    assert rig.admitted[1] == ("deepseek-flash", "abcd1234abcd1234", "127.0.0.1")


# --- refusals before money is held ---------------------------------------------------------------------------------

def test_wire_error_passes_its_status_and_code(rig, monkeypatch):
    def refuse(*args):
        raise WireError(400, "model_not_allowed", "No such model.")
    monkeypatch.setattr(llm_wire, "prepare", refuse)
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 400 and answer.json()["error"]["type"] == "model_not_allowed"
    assert not rig.vendor.requests and not rig.reserved and rig.entered == 0 and not rig.settled


def test_a_model_of_the_other_wire_is_refused(rig):
    answer = rig.post("anthropic/v1/messages", {**ANTHROPIC_BODY, "model": "deepseek-flash"})
    assert answer.status_code == 400 and answer.json()["error"]["type"] == "wrong_endpoint"
    assert not rig.vendor.requests and rig.entered == 0


def test_a_vendor_without_a_key_is_503(rig):
    rig.keys.pop("anthropic")
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 503 and answer.json()["error"]["type"] == "vendor_off"
    assert not rig.vendor.requests and not rig.reserved and rig.entered == 0


def test_a_locked_region_is_403(rig):
    rig.locked = True
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "region_locked"
    assert "region" in answer.json()["error"]["message"]
    assert not rig.vendor.requests and not rig.reserved


def test_abuse_refusal_means_no_reservation_and_no_upstream_call(rig):
    rig.admit_result = ApiError(429, "flood", "Slow down.")
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 429 and answer.json()["error"]["code"] == "flood"
    assert not rig.vendor.requests and not rig.reserved and rig.entered == 0


def test_no_free_slot_is_429_and_no_reservation(rig):
    rig.enter_result = False
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 429
    assert not rig.vendor.requests and not rig.reserved and not rig.settled


def test_a_refused_reservation_is_402_with_no_upstream_call_and_gives_the_slot_back(rig):
    rig.reserve_result = ApiError(402, "hours_exhausted", "Out of hours.")
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 402 and answer.json()["error"]["type"] == "hours_exhausted"
    assert not rig.vendor.requests and not rig.settled
    assert rig.entered == rig.left == 1


# --- failures upstream ---------------------------------------------------------------------------------------------

def test_upstream_500_passes_the_vendors_error_and_settles_zero(rig):
    rig.vendor.mode, rig.vendor.status = "status", 500
    rig.vendor.error_body = {"error": {"message": "boom"}}
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 500 and answer.json() == {"error": {"message": "boom"}}
    assert "x-vendor-secret" not in answer.headers
    _, _, usage, status, _ = _only(rig)
    assert usage == Usage() and status == "upstream_error"


def test_a_vendor_429_passes_through_but_a_vendor_401_is_not_shown_to_the_caller(rig):
    rig.vendor.mode, rig.vendor.status = "status", 429
    assert rig.post("openai/chat/completions", OPENAI_BODY).status_code == 429
    rig.vendor.status = 401
    answer = rig.post("openai/chat/completions", OPENAI_BODY)
    assert answer.status_code == 502 and answer.json()["error"]["code"] == "vendor_unavailable"
    assert OUR_KEYS["deepseek"] not in answer.text


def test_an_unreachable_vendor_is_502_and_settles_zero(rig):
    rig.vendor.mode = "unreachable"
    answer = rig.post("anthropic/v1/messages", ANTHROPIC_BODY)
    assert answer.status_code == 502 and answer.json()["error"]["type"] == "vendor_unreachable"
    _, _, usage, status, _ = _only(rig)
    assert usage == Usage() and status == "upstream_error"


def test_a_stream_that_ends_without_final_usage_is_cut(rig):
    rig.vendor.mode = "cut"
    rig.post("anthropic/v1/messages", {**ANTHROPIC_BODY, "stream": True})
    _, _, usage, status, _ = _only(rig)
    assert usage is None and status == "cut"


def test_an_upstream_that_dies_mid_stream_is_cut(rig):
    rig.vendor.mode = "die"
    rig.post("openai/chat/completions", {**OPENAI_BODY, "stream": True})
    _, _, usage, status, _ = _only(rig)
    assert usage is None and status == "cut"


def test_the_client_going_away_mid_stream_settles_cut_once(rig):
    """Drives the relay the way Starlette does and closes it after the first chunk, as a disconnect does."""
    async def scenario():
        call = llm_gateway._Call(rig.client.app, "anthropic", TASK, catalog().model("claude-sonnet-5-5"), 55, "", "")
        client = httpx.AsyncClient(transport=httpx.MockTransport(rig.vendor))
        request = client.build_request("POST", "https://api.anthropic.com/v1/messages", json={"stream": True})
        response = await client.send(request, stream=True)
        relay = llm_gateway._relay(call, client, response)
        await relay.__anext__()
        await relay.aclose()
        call.finish(Usage(), "ok")  # a second settle attempt must change nothing
    asyncio.run(scenario())
    rig.left += 0
    assert len(rig.settled) == 1
    assert rig.settled[0][2] is None and rig.settled[0][3] == "cut"


def test_the_relay_settles_when_its_task_is_cancelled(rig):
    async def scenario():
        call = llm_gateway._Call(rig.client.app, "openai", TASK, catalog().model("deepseek-flash"), 55, "", "")
        client = httpx.AsyncClient(transport=httpx.MockTransport(rig.vendor))
        request = client.build_request("POST", "https://api.deepseek.com/chat/completions", json={"stream": True})
        response = await client.send(request, stream=True)
        gate = asyncio.Event()

        async def consume():
            async for _ in llm_gateway._relay(call, client, response):
                await gate.wait()
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert len(rig.settled) == 1 and rig.settled[0][3] == "cut"


# --- exceptions: settle once, always leave -------------------------------------------------------------------------

def test_an_exception_while_forwarding_still_settles_and_leaves(rig, monkeypatch):
    async def explode(*args, **kwargs):
        raise RuntimeError("bug")
    monkeypatch.setattr(httpx.AsyncClient, "send", explode)
    with pytest.raises(RuntimeError):
        rig.post("openai/chat/completions", OPENAI_BODY)
    _, _, usage, status, _ = _only(rig)
    assert usage is None and status == "cut"


def test_an_exception_in_reserve_gives_the_slot_back(rig, monkeypatch):
    def explode(*args):
        raise RuntimeError("db down")
    monkeypatch.setattr(llm_billing, "reserve", explode)
    with pytest.raises(RuntimeError):
        rig.post("openai/chat/completions", OPENAI_BODY)
    assert rig.entered == rig.left == 1 and not rig.vendor.requests


def test_a_failing_settle_still_gives_the_slot_back(rig):
    rig.settle_error = RuntimeError("db down")
    with pytest.raises(RuntimeError):
        rig.post("openai/chat/completions", OPENAI_BODY)
    assert rig.entered == rig.left == 1


# --- models listing ------------------------------------------------------------------------------------------------

def test_models_list_for_a_task_has_its_models_of_that_wire(rig):
    openai = rig.client.get("/gateway/llm/openai/models", headers={"authorization": "Bearer good-token"}).json()
    assert [m["id"] for m in openai["data"]] == ["deepseek-flash"]
    entry = openai["data"][0]
    spec = catalog().model("deepseek-flash")
    assert entry["context_window"] == entry["context_cap"] == spec.context_cap and entry["object"] == "model"
    anthropic = rig.client.get("/gateway/llm/anthropic/v1/models", headers={"x-api-key": "good-token"}).json()
    assert [m["id"] for m in anthropic["data"]] == ["claude-haiku-5-5"]
    assert anthropic["data"][0]["max_input_tokens"] == anthropic["data"][0]["context_cap"]
    assert anthropic["has_more"] is False
    assert not rig.vendor.requests and not rig.reserved


def test_models_list_for_an_sdk_caller_and_both_paths(rig):
    rig.caller = SDK
    headers = {"authorization": "Bearer good-token"}
    for path in ("anthropic/models", "anthropic/v1/models"):
        assert [m["id"] for m in rig.client.get(f"/gateway/llm/{path}", headers=headers).json()["data"]] == [
            "claude-sonnet-5-5"]
    assert [m["id"] for m in rig.client.get("/gateway/llm/openai/v1/models", headers=headers).json()["data"]] == [
        "deepseek-flash"]


def test_models_need_a_token_and_a_known_wire(rig):
    assert rig.client.get("/gateway/llm/openai/models").status_code == 401
    unknown = rig.client.get("/gateway/llm/gemini/models", headers={"authorization": "Bearer good-token"})
    assert unknown.status_code == 404
