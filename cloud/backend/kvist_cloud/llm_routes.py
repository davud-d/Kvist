# -*- coding: utf-8 -*-
"""Where a built-in model's call goes: the vendor's own API first, OpenRouter behind it.

One OpenRouter key serves every model of the catalog. A vendor's own key, once pasted, is asked first; what it cannot
take (its limits, an outage, an empty balance, our monthly cap) goes to OpenRouter in the same call, and the vendor
is left alone for a while. A route that failed is only moved to the end, never closed: with one key it is still tried.

OpenRouter's terms (section 7.4) allow models inside our own product and forbid reselling API access, so personal
keys (kvk_) and the key a Remote machine holds never go there: they need the vendor's own key, as before.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from . import vendor_keys
from .config import Settings
from .llm_auth import Caller
from .llm_catalog import ModelSpec, Vendor
from .secrets import Vault
from .vendor_keys import OPENROUTER

ANTHROPIC_VERSION = "2023-06-01"
INLINE_TOOLS_BETA = "inline-tools-2026-09-15"
OPENROUTER_ANTHROPIC_URL = "https://openrouter.ai/api"
OPENROUTER_OPENAI_URL = "https://openrouter.ai/api/v1"
# Open models are served there by dozens of hosts: 4-bit copies are left out, they answer worse than the model we name.
OPENROUTER_QUANTIZATIONS = ("fp8", "fp16", "bf16", "fp32", "unknown")
PRICE_SLACK = 1.01
# Why 30 seconds: rate limits are counted per minute; each change of route also loses the vendor's prompt cache.
BUSY_SECONDS = 30.0
# Why 10 minutes: a refused key or an empty balance waits for the operator, and each look costs a call its time.
ACCOUNT_SECONDS = 600.0
MAX_BUSY_SECONDS = 600.0

_lock = threading.Lock()
_clock = time.monotonic
_resting: dict[tuple[str, str], float] = {}


@dataclass(frozen=True, slots=True)
class Route:
    # Whom we pay for the call: the vendor's id or "openrouter". The monthly caps are counted by it.
    payee: str
    key: str


def routes_for(db: Session, vault: Vault, settings: Settings, caller: Caller, spec: ModelSpec) -> list[Route]:
    """Every way this caller's call may go, the best one first; empty = the model is not served."""
    payees = [spec.vendor] if spec.upstream else []
    if spec.openrouter and not caller.is_sdk:
        payees.append(OPENROUTER)
    routes = [Route(payee, key) for payee in payees if (key := vendor_keys.key_for(db, vault, settings, payee))]
    now = _clock()
    with _lock:
        # A stable sort: among routes in the same state the vendor's own stays first.
        return sorted(routes, key=lambda route: _resting.get((route.payee, spec.id), 0.0) > now)


def rest(payee: str, model_id: str, seconds: float) -> None:
    """This route just failed for this model: the next calls ask the others first."""
    with _lock:
        _resting[(payee, model_id)] = _clock() + min(seconds, MAX_BUSY_SECONDS)


def wake(payee: str) -> None:
    """A new key was saved: what the old one was refused for is over."""
    with _lock:
        for place in [place for place in _resting if place[0] == payee]:
            del _resting[place]


def _has_system_message(body: dict) -> bool:
    return any(message.get("role") == "system" for message in body["messages"])


def request(route: Route, vendor: Vendor, spec: ModelSpec, body: dict, end_user: str,
            prefix_hash: str) -> tuple[str, dict[str, str], dict]:
    """The address, the headers and the body of one attempt; nothing in them comes from the client's headers."""
    if route.payee == OPENROUTER:
        return _openrouter_request(route, vendor.wire, spec, body, end_user, prefix_hash)
    body = {**body, "model": spec.upstream}
    if vendor.wire != "anthropic":
        return f"{vendor.base_url}/chat/completions", _headers(authorization=f"Bearer {route.key}"), body
    headers = _headers(**{"x-api-key": route.key, "anthropic-version": ANTHROPIC_VERSION})
    # Kvist's core sends this beta for system-role messages; it is derived from the body, never copied from the
    # client, whose other beta values could switch on costly features.
    if _has_system_message(body):
        headers["anthropic-beta"] = INLINE_TOOLS_BETA
    return f"{vendor.base_url}/v1/messages", headers, body


def _headers(**auth: str) -> dict[str, str]:
    return {**auth, "content-type": "application/json", "accept-encoding": "identity"}


def _openrouter_request(route: Route, wire: str, spec: ModelSpec, body: dict, end_user: str,
                        prefix_hash: str) -> tuple[str, dict[str, str], dict]:
    # Our privacy policy promises that nobody trains on the tasks' data.
    # The hosts' prices differ up to thirty times, and the person pays by ours: never dearer than that. The hundredth
    # above it is for the rounding of prices as small as 0.0000001.
    provider: dict[str, object] = {"data_collection": "deny", "max_price": {
        "prompt": f"{spec.prices.input * PRICE_SLACK:.6f}", "completion": f"{spec.prices.output * PRICE_SLACK:.6f}"}}
    # session_id keeps a conversation on one host, where its prompt cache is.
    body = {**body, "model": spec.openrouter, "user": end_user, "session_id": f"{end_user}-{prefix_hash}",
            "provider": provider}
    headers = _headers(authorization=f"Bearer {route.key}")
    if wire == "anthropic":
        return f"{OPENROUTER_ANTHROPIC_URL}/v1/messages", headers, body
    body.pop("stream_options", None)
    if spec.core == OPENROUTER:
        return f"{OPENROUTER_OPENAI_URL}/chat/completions", headers, body  # written in its own words already
    provider["quantizations"] = list(OPENROUTER_QUANTIZATIONS)
    provider["require_parameters"] = True
    thinking = (body.pop("thinking", None) or {}).get("type")
    effort = body.pop("reasoning_effort", None)
    if thinking == "disabled":
        body["reasoning"] = {"enabled": False}
    elif effort:
        body["reasoning"] = {"effort": effort}
    elif thinking == "enabled":
        body["reasoning"] = {"enabled": True}
    return f"{OPENROUTER_OPENAI_URL}/chat/completions", headers, body


# ── OpenRouter's chat answers in the vendor's words ────────────────────────────────────────────────────────────


def _rename_thinking(answer: dict) -> None:
    """OpenRouter says `reasoning` where DeepSeek says `reasoning_content`, the name Kvist sends back with the
    history: without it a conversation that later goes to DeepSeek itself would be refused."""
    choices = answer.get("choices")
    for choice in choices if isinstance(choices, list) else ():
        for part in (choice.get("delta"), choice.get("message")) if isinstance(choice, dict) else ():
            if not isinstance(part, dict):
                continue
            part.pop("reasoning_details", None)
            thought = part.pop("reasoning", None)
            if thought:
                part.setdefault("reasoning_content", thought)


def vendor_answer(raw: bytes) -> bytes:
    """A whole chat answer, or one `data:` payload, with the thinking under the vendor's own name."""
    if b'"reasoning' not in raw:
        return raw
    try:
        answer = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(answer, dict):
        return raw
    _rename_thinking(answer)
    return json.dumps(answer, ensure_ascii=False).encode()


class VendorStream:
    """The same for a stream: whole lines go out renamed, an unfinished one waits for its end."""

    def __init__(self) -> None:
        self._tail = b""

    def feed(self, chunk: bytes) -> bytes:
        *lines, self._tail = (self._tail + chunk).split(b"\n")
        return b"".join(self._line(line) + b"\n" for line in lines)

    def rest(self) -> bytes:
        tail, self._tail = self._tail, b""
        return self._line(tail)

    @staticmethod
    def _line(line: bytes) -> bytes:
        return b"data: " + vendor_answer(line[5:].strip()) if line.startswith(b"data:") else line
