# -*- coding: utf-8 -*-
"""The model gateway: the endpoints Kvist on a machine and personal API keys call for built-in models.

The caller's token is the only thing taken from the request that proves anything: the browser's cookie session is
never read here. What goes upstream is built from our own data (the prepared body, the vendor's URL and key from the
catalog and the admin panel); not one header of the client's is forwarded, and nothing of the vendor's but the status
and the body comes back. Every call holds a reservation that is settled exactly once, whatever happens.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import abuse, ledger, llm_billing, llm_wire, regions, vendor_keys
from .auth import app_http_client
from .db import session_scope, utcnow
from .errors import ApiError
from .llm_auth import Caller, resolve
from .llm_billing import CallMeta
from .llm_catalog import ModelSpec, Usage, catalog
from .llm_wire import Prepared, UsageReader, WireError

log = logging.getLogger("kvist_cloud.llm_gateway")
router = APIRouter()

WIRES = ("anthropic", "openai")
ANTHROPIC_VERSION = "2023-06-01"
INLINE_TOOLS_BETA = "inline-tools-2026-09-15"
UPSTREAM_TIMEOUT = httpx.Timeout(600.0, connect=10.0)
MAX_SSE_LINE = 16 * 1024 * 1024
# The vendor refusing OUR credentials or balance is the operator's problem, not something the caller can act on.
VENDOR_OPERATOR_STATUSES = frozenset({401, 402, 403})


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


def _authenticate(app: FastAPI, request: Request) -> Caller | None:
    token = _token_of(request)
    if not token:
        return None
    peer = request.client.host if request.client else ""
    with session_scope(app.state.session_factory) as db:
        return resolve(db, app.state.settings, token, peer)


async def _json_body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _upstream_url(wire: str, base_url: str) -> str:
    return base_url.rstrip("/") + ("/v1/messages" if wire == "anthropic" else "/chat/completions")


def _has_system_message(body: dict) -> bool:
    messages = body.get("messages")
    return isinstance(messages, list) and any(isinstance(m, dict) and m.get("role") == "system" for m in messages)


def _upstream_headers(wire: str, key: str, body: dict) -> dict[str, str]:
    if wire == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json",
                   "accept-encoding": "identity"}
        # Kvist's core sends this beta for system-role messages; it is derived from the body, never copied from the
        # client, whose other beta values could switch on costly features.
        if _has_system_message(body):
            headers["anthropic-beta"] = INLINE_TOOLS_BETA
        return headers
    return {"authorization": f"Bearer {key}", "content-type": "application/json", "accept-encoding": "identity"}


@dataclass(slots=True)
class _Admitted:
    spec: ModelSpec
    key: str
    plan_id: str


def _check_in(app: FastAPI, caller: Caller, wire: str, prepared: Prepared,
              client_ip: str) -> _Admitted | JSONResponse:
    """The model, its vendor's key, the region and the abuse guards: everything that decides before money is held."""
    cat = catalog()
    spec = cat.model(prepared.model_id)
    if spec is None or cat.vendors[spec.vendor].wire != wire:
        return _error(wire, 400, "wrong_endpoint", "This model is served on the other endpoint.")
    with session_scope(app.state.session_factory) as db:
        key = vendor_keys.key_for(db, app.state.vault, app.state.settings, spec.vendor)
        if not key:
            return _error(wire, 503, "vendor_off", "This model is not available right now.")
        now = utcnow()
        if regions.locked(db, caller.user_id, spec.vendor, now):
            return _error(wire, 403, "region_locked",
                          "This model is not available in your region under the provider's rules.")
        refusal = abuse.admit(db, app.state.settings, caller, spec, prepared.prefix_hash, client_ip, now)
        if refusal is not None:
            return _api_error(wire, refusal)
        subscription = ledger.current_subscription(db, caller.user_id)
        return _Admitted(spec, key, subscription.plan if subscription is not None else "")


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
    started: float = field(default_factory=time.monotonic)
    done: bool = False
    request_id: str = field(default_factory=lambda: "req_" + secrets.token_hex(8))

    def finish(self, usage: Usage | None, status: str) -> None:
        if self.done:
            return
        self.done = True
        duration = int((time.monotonic() - self.started) * 1000)
        meta = CallMeta(prefix_hash=self.meta_prefix, client_ip=self.client_ip if self.caller.is_sdk else "",
                        duration_ms=duration)
        try:
            with session_scope(self.app.state.session_factory) as db:
                llm_billing.settle(db, self.reservation_id, self.caller, self.spec, usage, status, meta)
        finally:
            abuse.leave(self.caller)
        log.info("llm call user=%s task=%s key=%s model=%s status=%s ms=%d", self.caller.user_id,
                 self.caller.task_id, self.caller.api_key_id, self.spec.id, status, duration)

    def headers(self) -> dict[str, str]:
        return {"x-request-id": self.request_id}


def _reserve(app: FastAPI, caller: Caller, spec: ModelSpec, prepared: Prepared) -> int | ApiError:
    with session_scope(app.state.session_factory) as db:
        return llm_billing.reserve(db, caller, spec, prepared, utcnow())


def _passthrough_error(call: _Call, response: httpx.Response, body: bytes) -> JSONResponse | Response:
    """The vendor's refusal, as it said it; our own wording when it is about OUR credentials."""
    if response.status_code in VENDOR_OPERATOR_STATUSES:
        log.warning("vendor %s answered %s to our key", call.spec.vendor, response.status_code)
        return _error(call.wire, 502, "vendor_unavailable", "The model's provider is not available right now.",
                      **call.headers())
    return Response(body, status_code=response.status_code, media_type="application/json", headers=call.headers())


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


async def _relay(call: _Call, client: httpx.AsyncClient, response: httpx.Response) -> AsyncIterator[bytes]:
    """The vendor's bytes as they arrive; settles when the stream ends, is cut by the client or dies."""
    reader = UsageReader(call.wire)
    buffer = b""
    usage: Usage | None = None
    status = "cut"
    try:
        async for chunk in response.aiter_bytes():
            buffer, payloads = _sse_payloads(buffer, chunk)
            for payload in payloads:
                reader.feed_event(payload)
            yield chunk
        usage = reader.usage
        status = "ok" if usage is not None else "cut"
    except httpx.HTTPError as error:
        log.warning("vendor %s stream died: %s", call.spec.vendor, type(error).__name__)
    finally:
        # Before any await: a cancelled task must still settle.
        call.finish(usage if status == "ok" else None, status)
        await response.aclose()
        await client.aclose()


async def _send(call: _Call, client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict,
                stream: bool) -> Response:
    request = client.build_request("POST", url, headers=headers, content=json.dumps(body).encode(),
                                   timeout=UPSTREAM_TIMEOUT)
    try:
        response = await client.send(request, stream=True)
    except httpx.HTTPError as error:
        log.warning("vendor %s unreachable: %s", call.spec.vendor, type(error).__name__)
        await client.aclose()
        call.finish(Usage(), "upstream_error")
        return _error(call.wire, 502, "vendor_unreachable", "The model's provider did not answer; try again.",
                      **call.headers())
    if response.status_code >= 300:
        try:
            raw = await response.aread()
        except httpx.HTTPError:
            raw = b""
        finally:
            await response.aclose()
            await client.aclose()
        call.finish(Usage(), "upstream_error")
        return _passthrough_error(call, response, raw)
    if stream:
        return StreamingResponse(_relay(call, client, response), status_code=200,
                                 media_type="text/event-stream", headers=call.headers())
    try:
        raw = await response.aread()
    except httpx.HTTPError as error:
        log.warning("vendor %s answer died: %s", call.spec.vendor, type(error).__name__)
        call.finish(None, "cut")
        return _error(call.wire, 502, "vendor_unreachable", "The model's provider did not answer; try again.",
                      **call.headers())
    finally:
        await response.aclose()
        await client.aclose()
    reader = UsageReader(call.wire)
    reader.feed_body(raw)
    call.finish(reader.usage, "ok")
    return Response(raw, status_code=200, media_type=response.headers.get("content-type", "application/json"),
                    headers=call.headers())


async def _handle(request: Request, wire: str) -> Response:
    app: FastAPI = request.app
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
        reservation = _reserve(app, caller, admitted.spec, prepared)
    except BaseException:
        abuse.leave(caller)
        raise
    if isinstance(reservation, ApiError):
        abuse.leave(caller)
        return _api_error(wire, reservation)
    call = _Call(app, wire, caller, admitted.spec, reservation, prepared.prefix_hash, client_ip)
    return await _forward(call, app, admitted, prepared)


async def _forward(call: _Call, app: FastAPI, admitted: _Admitted, prepared: Prepared) -> Response:
    url = _upstream_url(call.wire, catalog().vendors[admitted.spec.vendor].base_url)
    body = {**prepared.body, "model": admitted.spec.upstream}
    try:
        return await _send(call, app_http_client(app), url, _upstream_headers(call.wire, admitted.key, body), body,
                           prepared.stream)
    except BaseException:
        # Anything unexpected after the vendor may have been asked: charge the reservation, give the slot back.
        call.finish(None, "cut")
        raise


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
    return {"id": spec.id, "object": "model", "created": 0, "owned_by": "kvist-cloud",
            "context_window": spec.context_cap, "context_cap": spec.context_cap}


@router.get("/gateway/llm/{wire}/models")
@router.get("/gateway/llm/{wire}/v1/models")
async def list_models(wire: str, request: Request) -> Response:
    if wire not in WIRES:
        return JSONResponse({"error": {"code": "not_found", "message": "Unknown endpoint."}}, status_code=404)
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
