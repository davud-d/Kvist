# -*- coding: utf-8 -*-
"""The model gateway: the endpoints Kvist on a machine and personal API keys call for built-in models.

The caller's token is the only thing taken from the request that proves anything: the browser's cookie session is
never read here. What goes upstream is built from our own data (the prepared body, the vendor's URL and key from the
catalog and the admin panel); not one header of the client's is forwarded, and nothing of the vendor's but the status
and the body comes back. A call goes to the vendor or, behind it, to OpenRouter
(llm_routes.py). Every call holds a reservation that is settled exactly once, whatever happens.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import abuse, ledger, limits, llm_billing, llm_routes, llm_wire, regions
from .auth import app_http_client
from .db import session_scope, utcnow
from .errors import ApiError
from .llm_auth import Caller, peer_in_task_networks, resolve
from .llm_billing import CallMeta
from .llm_catalog import ModelSpec, Usage, catalog, reservation_micros
from .llm_routes import Route, VendorStream
from .llm_wire import Prepared, UsageReader, WireError
from .vendor_keys import OPENROUTER

log = logging.getLogger("kvist_cloud.llm_gateway")
router = APIRouter()

WIRES = ("anthropic", "openai")
UPSTREAM_TIMEOUT = httpx.Timeout(600.0, connect=10.0)
MAX_SSE_LINE = 16 * 1024 * 1024
# The vendor refusing OUR credentials or balance is the operator's problem, not something the caller can act on.
VENDOR_OPERATOR_STATUSES = frozenset({401, 402, 403})
# Vendors word an empty balance as a plain 400 or 429; the words below say it is our account, not the caller's request.
VENDOR_BILLING_WORDS = ("credit balance", "billing", "insufficient_quota", "insufficient balance", "out of credits")
# Why 30 minutes: no honest answer streams longer; a stream that never ends would hold a slot and a reservation.
MAX_STREAM_SECONDS = 30 * 60
# How long a call of Kvist's waits here for the hours that calls in flight hold. The core tries a 429 again for about
# 25 seconds in all (28 requests) and then ends the task, and an answer often streams longer than that; each request
# waiting this long gives it some nine minutes. Well under the core's 60-second read timeout.
IN_FLIGHT_WAIT_SECONDS = 20.0
IN_FLIGHT_LOOK_SECONDS = 1.0
BUSY_MESSAGE = "The model's provider is busy. Retry in a moment."
ERROR_TYPE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _error(wire: str, status: int, code: str, message: str, **headers: str) -> JSONResponse:
    """An error in the shape the wire's SDK parses."""
    if wire == "anthropic":
        body = {"type": "error", "error": {"type": code, "message": message}}
    else:
        body = {"error": {"message": message, "type": code, "code": code}}
    return JSONResponse(body, status_code=status, headers=headers or None)


def _api_error(wire: str, error: ApiError) -> JSONResponse:
    return _error(wire, error.status, error.code, error.message)


def _token_of(request: Request) -> str:
    key = request.headers.get("x-api-key", "").strip()
    if key:
        return key
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header[:7].lower() == "bearer " else ""


def _end_user(settings, user_id: int) -> str:
    return hashlib.sha256(f"kvist-user:{user_id}:{settings.session_secret}".encode()).hexdigest()[:16]


def _peer_of(request: Request) -> str:
    return request.client.host if request.client else ""


def _throttled(request: Request) -> bool:
    """Too many failed tokens from this address; the machines' own hosts are shared by many tenants and exempt."""
    peer = _peer_of(request)
    if peer_in_task_networks(request.app.state.settings, peer):
        return False
    return abuse.token_attempts_blocked(peer)


def _authenticate(app: FastAPI, request: Request) -> Caller | None:
    peer = _peer_of(request)
    token = _token_of(request)
    caller = None
    if token:
        with session_scope(app.state.session_factory) as db:
            caller = resolve(db, app.state.settings, token, peer)
    if caller is None and not peer_in_task_networks(app.state.settings, peer):
        abuse.note_failed_token(peer)
    return caller


async def _json_body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


@dataclass(slots=True)
class _Admitted:
    spec: ModelSpec
    routes: list[Route]
    plan_id: str


def _check_in(app: FastAPI, caller: Caller, wire: str, prepared: Prepared,
              client_ip: str) -> _Admitted | JSONResponse:
    """The model, the ways to it, the region and the abuse guards: everything that decides before money is held."""
    cat = catalog()
    spec = cat.model(prepared.model_id)
    if spec is None or cat.vendors[spec.vendor].wire != wire:
        return _error(wire, 400, "wrong_endpoint", "This model is served on the other endpoint.")
    with session_scope(app.state.session_factory) as db:
        routes = llm_routes.routes_for(db, app.state.vault, app.state.settings, caller, spec)
        if not routes:
            return _error(wire, 503, "vendor_off", "This model is not available right now.")
        now = utcnow()
        if regions.locked(db, caller.user_id, spec.region, now):
            return _error(wire, 403, "region_locked",
                          "This model is not available in your region under the provider's rules.")
        refusal = abuse.admit(db, app.state.settings, caller, prepared.prefix_hash, client_ip, now)
        if refusal is not None:
            return _api_error(wire, refusal)
        caps = [abuse.payee_cap(db, app.state.settings, route.payee, now) for route in routes]
        routes = [route for route, cap in zip(routes, caps, strict=True) if cap is None]
        if not routes:
            return _api_error(wire, caps[0])
        subscription = ledger.current_subscription(db, caller.user_id)
        return _Admitted(spec, routes, subscription.plan if subscription is not None else "")


@dataclass(slots=True)
class _Call:
    """One call in flight: settles its reservation and gives back its slot exactly once."""

    app: FastAPI
    wire: str
    caller: Caller
    spec: ModelSpec
    reservation_id: int
    meta_prefix: str
    client_ip: str
    # Whom the present attempt pays; the worst-case cost is held under that name.
    payee: str
    input_estimate: int = 0
    held_micros: int = 0
    started: float = field(default_factory=time.monotonic)
    done: bool = False
    request_id: str = field(default_factory=lambda: "req_" + secrets.token_hex(8))

    def pay(self, payee: str) -> None:
        """The next attempt goes to another payee: what is held moves with it."""
        if payee == self.payee:
            return
        abuse.hold(payee, self.held_micros)
        abuse.release(self.payee, self.held_micros)
        self.payee = payee

    def finish(self, usage: Usage | None, status: str) -> None:
        if self.done:
            return
        self.done = True
        duration = int((time.monotonic() - self.started) * 1000)
        meta = CallMeta(prefix_hash=self.meta_prefix, client_ip=self.client_ip if self.caller.is_sdk else "",
                        duration_ms=duration, payee=self.payee)
        try:
            with session_scope(self.app.state.session_factory) as db:
                llm_billing.settle(db, self.reservation_id, self.caller, self.spec, usage, status, meta)
        finally:
            abuse.release(self.payee, self.held_micros)
            abuse.leave(self.caller)
        log.info("llm call user=%s task=%s key=%s model=%s payee=%s status=%s ms=%d", self.caller.user_id,
                 self.caller.task_id, self.caller.api_key_id, self.spec.id, self.payee, status, duration)

    def known_usage(self, reader: UsageReader | None = None, streamed_bytes: int = 0) -> Usage:
        """What is known of a call that ended without the vendor's final usage."""
        return (reader or UsageReader(self.wire)).known_usage(self.input_estimate, streamed_bytes)

    def headers(self) -> dict[str, str]:
        return {"x-request-id": self.request_id}


def _reserve(app: FastAPI, caller: Caller, spec: ModelSpec, prepared: Prepared) -> int | ApiError:
    with session_scope(app.state.session_factory) as db:
        now = utcnow()
        llm_billing.fit_output(db, caller, spec, prepared, now)
        return llm_billing.reserve(db, caller, spec, prepared, now)


async def _reserve_or_wait(request: Request, caller: Caller, spec: ModelSpec, prepared: Prepared) -> int | ApiError:
    """The reservation; while only calls in flight are in its way, a call of Kvist's waits for them for a while."""
    asked = prepared.max_tokens
    deadline = time.monotonic() + IN_FLIGHT_WAIT_SECONDS
    while True:
        reservation = _reserve(request.app, caller, spec, prepared)
        if not isinstance(reservation, ApiError) or reservation.status != 429:
            return reservation
        if (caller.task_id is None and caller.machine_id is None) or time.monotonic() >= deadline:
            return reservation
        await asyncio.sleep(IN_FLIGHT_LOOK_SECONDS)
        if await request.is_disconnected():
            return reservation
        # The next look fits the answer to the room there is then, not to what was left now.
        prepared.max_tokens = prepared.body["max_tokens"] = asked


def _vendor_error_type(body: bytes) -> str:
    """The vendor's own error type from either wire's error body; empty when it is not a plain identifier."""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    kind = error.get("type") if isinstance(error, dict) else None
    return kind if isinstance(kind, str) and ERROR_TYPE.match(kind) else ""


def _is_billing_error(body: bytes) -> bool:
    text = body.decode("utf-8", errors="replace").lower()
    return any(word in text for word in VENDOR_BILLING_WORDS)


@dataclass(frozen=True, slots=True)
class _Refusal:
    """An attempt without an answer: what the caller hears if no other route takes the call."""

    response: JSONResponse
    # How long the route is left alone. 0 = the request itself is at fault, no other route would take it either.
    rest_seconds: float


def _retry_after(response: httpx.Response) -> float:
    value = response.headers.get("retry-after", "")
    return float(value) if value.isascii() and value.isdigit() else llm_routes.BUSY_SECONDS


def _refusal(call: _Call, response: httpx.Response, body: bytes) -> _Refusal:
    """The vendor's refusal without its words: its text names our organization and limits. Only the status class and
    the error type reach the caller; a problem with OUR account is the operator's and shows as unavailable."""
    status = response.status_code
    if status == 402 and "retry-after" in response.headers:
        # OpenRouter: the calls in flight hold the balance for a moment; it is not spent.
        return _Refusal(_error(call.wire, 429, "rate_limit_error", BUSY_MESSAGE, **call.headers()),
                        _retry_after(response))
    if status in VENDOR_OPERATOR_STATUSES or _is_billing_error(body):
        log.error("%s answered %s about our account or balance; the operator must act", call.payee, status)
        return _Refusal(_error(call.wire, 502, "vendor_unavailable",
                               "The model's provider is not available right now.", **call.headers()),
                        llm_routes.ACCOUNT_SECONDS)
    if status == 429:
        message, rest_seconds = BUSY_MESSAGE, _retry_after(response)
    elif status >= 500:
        message, rest_seconds = "The model's provider had an error. Try again.", llm_routes.BUSY_SECONDS
    else:
        message = "The model's provider refused this request."
        # 404: this route does not have the model; another one may.
        rest_seconds = llm_routes.BUSY_SECONDS if status == 404 else 0
    kind = _vendor_error_type(body) or ("rate_limit_error" if status == 429 else "api_error")
    return _Refusal(_error(call.wire, status, kind, message, **call.headers()), rest_seconds)


def _unreachable(call: _Call, error: httpx.HTTPError) -> _Refusal:
    log.warning("%s unreachable: %s", call.payee, type(error).__name__)
    # After a read timeout the vendor may be at work on the answer still: asking another one would pay twice.
    rest_seconds = 0 if isinstance(error, httpx.ReadTimeout) else llm_routes.BUSY_SECONDS
    return _Refusal(_error(call.wire, 502, "vendor_unreachable", "The model's provider did not answer; try again.",
                           **call.headers()), rest_seconds)


def _failed_inside(body: bytes) -> bool:
    """OpenRouter reports a host that failed after the start as a 200 with `error` in place of the answer."""
    try:
        answer = json.loads(body)
    except ValueError:
        return False
    return isinstance(answer, dict) and bool(answer.get("error")) and not answer.get("choices")


def _sse_payloads(buffer: bytes, chunk: bytes) -> tuple[bytes, list[bytes]]:
    """Complete `data:` payloads of the buffered stream and the unfinished tail."""
    buffer += chunk
    *lines, tail = buffer.split(b"\n")
    payloads = []
    for line in lines:
        line = line.strip()
        if line.startswith(b"data:"):
            payload = line[5:].strip()
            if payload and payload != b"[DONE]":
                payloads.append(payload)
    return (tail if len(tail) < MAX_SSE_LINE else b""), payloads


def _speaks_openrouter(call: _Call) -> bool:
    """Its chat answers differ from DeepSeek's, whom Kvist believes to be talking to. On the Anthropic wire it answers
    in Anthropic's own words, and for its other models Kvist knows it is OpenRouter."""
    return call.payee == OPENROUTER and call.spec.core == "deepseek"


async def _relay(call: _Call, client: httpx.AsyncClient, response: httpx.Response) -> AsyncIterator[bytes]:
    """The vendor's bytes as they arrive; settles when the stream ends, is cut by the client, dies or runs too long."""
    reader = UsageReader(call.wire)
    renamed = VendorStream() if _speaks_openrouter(call) else None
    buffer = b""
    forwarded = 0
    final: Usage | None = None
    status = "cut"
    try:
        async with asyncio.timeout(MAX_STREAM_SECONDS):
            async for chunk in response.aiter_bytes():
                buffer, payloads = _sse_payloads(buffer, chunk)
                for payload in payloads:
                    reader.feed_event(payload)
                forwarded += len(chunk)
                if renamed is not None:
                    chunk = renamed.feed(chunk)
                if chunk:
                    yield chunk
            if renamed is not None and (tail := renamed.rest()):
                yield tail
        final = reader.usage
        status = "ok" if final is not None else "cut"
    except httpx.HTTPError as error:
        log.warning("%s stream died: %s", call.payee, type(error).__name__)
    except TimeoutError:
        log.warning("%s stream cut after %d s", call.payee, MAX_STREAM_SECONDS)
    finally:
        # Before any await: a cancelled task must still settle.
        call.finish(final if status == "ok" else call.known_usage(reader, forwarded), status)
        await response.aclose()
        await client.aclose()


async def _send(call: _Call, client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict,
                stream: bool) -> Response | _Refusal:
    """One attempt on one route. A refusal leaves the call open: `_forward` may try the next route with it."""
    request = client.build_request("POST", url, headers=headers, content=json.dumps(body).encode(),
                                   timeout=UPSTREAM_TIMEOUT)
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        return _unreachable(call, error)
    if response.status_code >= 300:
        try:
            raw = await response.aread()
        except httpx.HTTPError:
            raw = b""
        finally:
            await response.aclose()
            await client.aclose()
        return _refusal(call, response, raw)
    if stream:
        return StreamingResponse(_relay(call, client, response), status_code=200,
                                 media_type="text/event-stream", headers=call.headers())
    try:
        raw = await response.aread()
    except httpx.HTTPError as error:
        log.warning("%s answer died: %s", call.payee, type(error).__name__)
        call.finish(call.known_usage(), "cut")
        return _error(call.wire, 502, "vendor_unreachable", "The model's provider did not answer; try again.",
                      **call.headers())
    finally:
        await response.aclose()
        await client.aclose()
    if call.payee == OPENROUTER and _failed_inside(raw):
        return _Refusal(_error(call.wire, 502, "api_error", "The model's provider had an error. Try again.",
                               **call.headers()), llm_routes.BUSY_SECONDS)
    if _speaks_openrouter(call):
        raw = llm_routes.vendor_answer(raw)
    reader = UsageReader(call.wire)
    reader.feed_body(raw)
    call.finish(reader.usage, "ok")
    return Response(raw, status_code=200, media_type=response.headers.get("content-type", "application/json"),
                    headers=call.headers())


async def _handle(request: Request, wire: str) -> Response:
    app: FastAPI = request.app
    if _throttled(request):
        return _error(wire, 429, "too_many_requests", "Too many failed attempts. Wait a minute.")
    caller = _authenticate(app, request)
    if caller is None:
        return _error(wire, 401, "authentication_error", "Invalid or missing API key.")
    body = await _json_body(request)
    if body is None:
        return _error(wire, 400, "invalid_request", "The request body must be a JSON object.")
    try:
        prepared = llm_wire.prepare(wire, body, caller.models, catalog(),
                                    _end_user(app.state.settings, caller.user_id))
    except WireError as error:
        return _error(wire, error.status, error.code, error.message)
    client_ip = request.client.host if request.client else ""
    admitted = _check_in(app, caller, wire, prepared, client_ip)
    if isinstance(admitted, JSONResponse):
        return admitted
    if not abuse.enter(caller, admitted.plan_id):
        return _error(wire, 429, "too_many_requests", "Too many calls in flight; wait for one to finish.")
    try:
        reservation = await _reserve_or_wait(request, caller, admitted.spec, prepared)
    except BaseException:
        abuse.leave(caller)
        raise
    if isinstance(reservation, ApiError):
        abuse.leave(caller)
        if (reservation.status, reservation.code) == (402, "hours_exhausted"):
            # Before the answer: the core ends its run on it, and that end must read as a pause for hours.
            await limits.on_call_refused(app, caller)
        elif (reservation.status, reservation.code) == (402, "new_account_daily_limit"):
            await limits.on_daily_limit(app, caller)
        return _api_error(wire, reservation)
    held = reservation_micros(admitted.spec, prepared.input_estimate, prepared.max_tokens)
    payee = admitted.routes[0].payee
    abuse.hold(payee, held)
    call = _Call(app, wire, caller, admitted.spec, reservation, prepared.prefix_hash, client_ip, payee,
                 input_estimate=prepared.input_estimate, held_micros=held)
    return await _forward(call, app, admitted, prepared)


async def _forward(call: _Call, app: FastAPI, admitted: _Admitted, prepared: Prepared) -> Response:
    """The first route that takes the call answers it; the person sees one call, whoever that was."""
    vendor = catalog().vendors[admitted.spec.vendor]
    end_user = _end_user(app.state.settings, call.caller.user_id)
    refusals: list[_Refusal] = []
    try:
        for route in admitted.routes:
            call.pay(route.payee)
            url, headers, body = llm_routes.request(route, vendor, admitted.spec, prepared.body, end_user,
                                                    prepared.prefix_hash)
            answer = await _send(call, app_http_client(app), url, headers, body, prepared.stream)
            if not isinstance(answer, _Refusal):
                return answer
            refusals.append(answer)
            if answer.rest_seconds == 0:
                break
            llm_routes.rest(route.payee, admitted.spec.id, answer.rest_seconds)
        call.finish(Usage(), "upstream_error")
        return _told(refusals)
    except BaseException:
        # Anything unexpected after the vendor may have been asked: charge the reservation, give the slot back.
        call.finish(call.known_usage(), "cut")
        raise


def _told(refusals: list[_Refusal]) -> JSONResponse:
    """What the caller hears when nobody took the call: a refusal of the request itself, else "busy" if any route was
    only busy (Kvist tries again), else the last one's words."""
    last = refusals[-1]
    if last.rest_seconds == 0:
        return last.response
    busy = [refusal for refusal in refusals if refusal.response.status_code == 429]
    return (busy[0] if busy else last).response


@router.post("/gateway/llm/anthropic/v1/messages")
async def anthropic_messages(request: Request) -> Response:
    return await _handle(request, "anthropic")


@router.post("/gateway/llm/openai/chat/completions")
@router.post("/gateway/llm/openai/v1/chat/completions")
async def openai_chat(request: Request) -> Response:
    return await _handle(request, "openai")


def _model_entry(wire: str, spec: ModelSpec) -> dict:
    """The fields Kvist's core reads from a vendor's /models (kernel/llm/model_facts.py), plus context_cap."""
    if wire == "anthropic":
        return {"type": "model", "id": spec.id, "display_name": spec.label, "created_at": "2025-01-01T00:00:00Z",
                "max_input_tokens": spec.context_cap, "max_tokens": spec.max_output,
                "context_cap": spec.context_cap}
    entry = {"id": spec.id, "object": "model", "created": 0, "owned_by": "kvist-cloud",
             "context_window": spec.context_cap, "context_cap": spec.context_cap}
    if spec.core == OPENROUTER:
        entry["architecture"] = {"input_modalities": ["text", "image"] if spec.vision else ["text"]}
    return entry


@router.get("/gateway/llm/{wire}/models")
@router.get("/gateway/llm/{wire}/v1/models")
async def list_models(wire: str, request: Request) -> Response:
    if wire not in WIRES:
        return JSONResponse({"error": {"code": "not_found", "message": "Unknown endpoint."}}, status_code=404)
    if _throttled(request):
        return _error(wire, 429, "too_many_requests", "Too many failed attempts. Wait a minute.")
    caller = _authenticate(request.app, request)
    if caller is None:
        return _error(wire, 401, "authentication_error", "Invalid or missing API key.")
    cat = catalog()
    specs = [spec for model_id in sorted(caller.models)
             if (spec := cat.model(model_id)) is not None and cat.vendors[spec.vendor].wire == wire]
    data = [_model_entry(wire, spec) for spec in specs]
    if wire == "anthropic":
        return JSONResponse({"data": data, "has_more": False, "first_id": data[0]["id"] if data else None,
                             "last_id": data[-1]["id"] if data else None})
    return JSONResponse({"object": "list", "data": data})
