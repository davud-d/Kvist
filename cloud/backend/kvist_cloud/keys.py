# -*- coding: utf-8 -*-
"""The customer's model key: one cheap check request, encrypted storage, and Kvist's environment.

Check results are codes the frontend turns into plain words next to the field:
``invalid_key``, ``no_funds``, ``rate_limited``, ``provider_down``, ``bad_endpoint``,
``model_not_found``.
"""
from __future__ import annotations

import ipaddress
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Request
from kernel.llm.provider_registry import MANUAL_OPENAI_PROVIDERS
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from . import ledger, llm_auth, llm_catalog, plans, regions, vendor_keys
from .auth import current_user, http_client
from .chatgpt import require_enabled
from .config import Settings
from .db import get_db, lock_account, releases_lock, utcnow
from .errors import ApiError
from .funnel import record_step
from .llm_auth import task_token
from .llm_catalog import ModelSpec, catalog
from .models import ModelKey, Notification, Task, User
from .outbound import PublicEndpointTransport, bounded_get
from .secrets import Vault, last4, remember
from .validation import InputModel


@dataclass(frozen=True, slots=True)
class ModelProvider:
    id: str
    label: str
    keys_page: str
    kvist_provider: str
    key_env: str
    # Where the customer's requests go when the provider has one fixed address.
    default_base_url: str = ""
    # Only for providers without a fixed address (the customer's own endpoint).
    needs_base_url: bool = False
    base_url_env: str = ""
    # Vendors that change model ids too often for Kvist to guess: the customer types one.
    # The others pick by themselves unless the customer picks a model from the list.
    needs_model: bool = False
    # No key to paste: the customer signs in with their ChatGPT plan (chatgpt.py).
    sign_in: bool = False


def _registry_provider(provider_id: str, config: dict[str, str]) -> ModelProvider:
    """A third-party OpenAI-compatible provider, as the core describes it."""
    return ModelProvider(
        provider_id,
        config["label"],
        "",
        provider_id,
        config["api_key_key"].upper(),
        default_base_url=config["default_base_url"],
        needs_base_url=not config["default_base_url"],
        base_url_env=config["base_url_key"].upper(),
        needs_model=True,
    )


# The vendors with their own balance check first, then the rest of the core's list, then the
# customer's own endpoint.
PROVIDERS: dict[str, ModelProvider] = {
    "deepseek": ModelProvider(
        "deepseek", "DeepSeek", "https://platform.deepseek.com/api_keys", "deepseek", "DEEPSEEK_API_KEY",
        default_base_url="https://api.deepseek.com",
    ),
    "openai": ModelProvider(
        "openai", "OpenAI", "https://platform.openai.com/api-keys", "openai", "OPENAI_API_KEY",
        default_base_url="https://api.openai.com/v1",
    ),
    "anthropic": ModelProvider(
        "anthropic", "Anthropic", "https://console.anthropic.com/settings/keys", "anthropic", "ANTHROPIC_API_KEY",
        default_base_url="https://api.anthropic.com/v1",
    ),
    "chatgpt": ModelProvider("chatgpt", "ChatGPT", "", "chatgpt", "", sign_in=True),
    **{
        provider_id: _registry_provider(provider_id, config)
        for provider_id, config in MANUAL_OPENAI_PROVIDERS.items()
    },
    # Any OpenAI-compatible endpoint, run through Kvist's omniroute provider.
    "other": ModelProvider(
        "other", "Other", "", "omniroute", "OMNIROUTE_API_KEY",
        needs_base_url=True, base_url_env="OMNIROUTE_BASE_URL", needs_model=True,
    ),
}

router = APIRouter()

# The built-in models are a provider of their own next to the customer's key and ChatGPT: the model is a catalog id.
BUILTIN_PROVIDER = "kvist"
DEFAULT_BUILTIN_MODEL = "deepseek-flash"


@dataclass(frozen=True, slots=True)
class KeyCheck:
    ok: bool
    code: str = ""


class KeyIn(InputModel):
    provider: str
    key: str = Field(min_length=8, max_length=500)
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    # "other" only: extra HTTP headers a gateway asks for (OpenCode Go wants a session id, for example).
    headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    # "other" only: stream the answers, so a file shows as the model writes it. Some gateways cannot.
    stream: bool = True


class EffortIn(InputModel):
    level: str = Field(max_length=16)


# Kvist's own scale (kernel/llm/reasoning_effort.py); "" puts it back to the core's default.
EFFORT_LEVELS = ("false", "low", "medium", "high", "xhigh", "max", "persistent")
MAX_HEADERS = 8
HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# What the request or the key itself decides: setting these would only break the call or smuggle a second login.
FORBIDDEN_HEADERS = frozenset({
    "authorization", "host", "content-length", "content-type", "transfer-encoding", "connection", "upgrade", "te",
    "trailer", "cookie", "accept-encoding",
})
SESSION_PLACEHOLDER = "{session}"
# OpenAI lists everything it serves; the agent can only work with the chat models among them.
OPENAI_CHAT_MODEL = re.compile(r"^(gpt-|o\d)")
OPENAI_NOT_CHAT = re.compile(r"audio|realtime|tts|transcribe|image|search|instruct")
BAD_HEADERS = ApiError(400, "bad_headers", "Check the extra headers: a name, a colon, a value; at most eight. "
                       "/ Проверьте заголовки: имя, двоеточие, значение; не больше восьми.")


def clean_headers(raw: dict[str, str]) -> dict[str, str]:
    """The customer's extra headers, or ``bad_headers``. Values may be secrets, so nothing here is ever logged."""
    cleaned: dict[str, str] = {}
    for name, value in raw.items():
        name, value = name.strip(), value.strip()
        lower = name.lower()
        if (not HEADER_NAME.match(name) or lower in FORBIDDEN_HEADERS or lower.startswith("proxy-")
                or lower in {seen.lower() for seen in cleaned}
                or not value or len(value) > 500 or not value.isascii() or not value.isprintable()):
            raise BAD_HEADERS
        cleaned[name] = value
    if len(cleaned) > MAX_HEADERS:
        raise BAD_HEADERS
    return cleaned


def with_session(headers: dict[str, str]) -> dict[str, str]:
    """``{session}`` becomes one id for this call: some gateways refuse a request that has none."""
    session = str(uuid.uuid4())
    return {name: value.replace(SESSION_PLACEHOLDER, session) for name, value in headers.items()}


def endpoint_problem(base_url: str, allow_local: bool) -> str:
    """Empty when the endpoint may be called; otherwise why not."""
    try:
        parsed = urlparse(base_url)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return "bad_endpoint"
    if parsed.username or parsed.password or parsed.fragment or port == 0:
        return "bad_endpoint"
    if not host:
        return "bad_endpoint"
    if allow_local:
        return "" if parsed.scheme in {"http", "https"} else "bad_endpoint"
    if parsed.scheme != "https" or host == "localhost" or host.endswith(".local"):
        return "bad_endpoint"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return ""
    if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
        return "bad_endpoint"
    return ""


def _error_text(response: httpx.Response) -> str:
    try:
        return response.text.lower()
    except UnicodeDecodeError:
        return ""


def _classify(response: httpx.Response) -> KeyCheck:
    status = response.status_code
    body = _error_text(response)
    if status in (401, 403):
        return KeyCheck(False, "invalid_key")
    if status == 402 or "insufficient_quota" in body or "credit balance" in body or "insufficient balance" in body:
        return KeyCheck(False, "no_funds")
    if status == 429:
        return KeyCheck(False, "rate_limited")
    if status >= 500:
        return KeyCheck(False, "provider_down")
    if status != 200:
        return KeyCheck(False, "bad_endpoint")
    return KeyCheck(True)


async def check_key(
    client: httpx.AsyncClient, provider: str, key: str, base_url: str = "", model: str = "",
    headers: dict[str, str] | None = None,
) -> KeyCheck:
    """One request that costs nothing: a balance or a model list, never a completion."""
    try:
        if provider == "deepseek":
            response = await bounded_get(
                client, "https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {key}"}
            )
            result = _classify(response)
            if result.ok and response.json().get("is_available") is False:
                return KeyCheck(False, "no_funds")
            return result
        if provider == "openai":
            return _classify(await bounded_get(
                client, "https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"}
            ))
        if provider == "anthropic":
            return _classify(await bounded_get(
                client, "https://api.anthropic.com/v1/models",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            ))
        if base_url:
            response = await bounded_get(client, f"{base_url.rstrip('/')}/models",
                                         headers={**with_session(headers or {}), "Authorization": f"Bearer {key}"})
            if response.status_code in (404, 405) and provider != "other":
                # A vendor with no model list: nothing cheap to ask, and a wrong key is caught by its first task.
                return KeyCheck(True)
            result = _classify(response)
            if not result.ok:
                return result
            # Some vendors list ids as "models/<id>".
            served = {str(item.get("id")).removeprefix("models/")
                      for item in response.json().get("data", []) if isinstance(item, dict)}
            if served and model.removeprefix("models/") not in served:
                return KeyCheck(False, "model_not_found")
            return result
    except httpx.HTTPError:
        return KeyCheck(False, "provider_down")
    except ValueError:
        # A 200 that is not JSON: whatever answered is not the API we expected.
        return KeyCheck(False, "bad_endpoint")
    return KeyCheck(False, "unknown_provider")


def _user_environment(user: User) -> dict[str, str]:
    env = {}
    if user.effort:
        env["KVIST_REASONING_EFFORT"] = user.effort
    if user.timezone:
        env["KVIST_USER_TZ"] = user.timezone
    return env


def kvist_environment(user: User, key: str, headers: dict[str, str] | None = None) -> dict[str, str]:
    """What Kvist needs in its environment to talk to the customer's model."""
    provider = PROVIDERS[user.model_provider]
    env = {"AGENT_LLM_PROVIDER": provider.kvist_provider}
    if provider.key_env:
        env[provider.key_env] = key
    if provider.needs_base_url:
        env[provider.base_url_env] = user.model_base_url
        if headers:
            env["OMNIROUTE_HEADERS"] = json.dumps(headers)
        if user.model_stream:
            env["OMNIROUTE_STREAM"] = "1"
    if user.model_name:
        env["AGENT_FAST_MODEL"] = user.model_name
        env["AGENT_SMART_MODEL"] = user.model_name
    return {**env, **_user_environment(user)}


@dataclass(frozen=True, slots=True)
class BuiltinWire:
    """How the core reaches a vendor's wire: its provider, the env names, and the path the gateway serves."""
    provider: str
    key_env: str
    base_env: str
    # The core appends /v1/messages (Anthropic SDK) or /chat/completions (the OpenAI client; its base ends in /v1).
    path: str


BUILTIN_WIRES: dict[str, BuiltinWire] = {
    "anthropic": BuiltinWire("anthropic", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "anthropic"),
    "deepseek": BuiltinWire("deepseek", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "openai/v1"),
    vendor_keys.OPENROUTER: BuiltinWire("openrouter", "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "openai/v1"),
}


def builtin_environment(settings: Settings, task: Task, spec: ModelSpec) -> dict[str, str]:
    """Kvist talks only to our gateway; the vendor's own key never leaves the server."""
    wire = BUILTIN_WIRES[spec.core]
    return {
        "AGENT_LLM_PROVIDER": wire.provider,
        wire.base_env: f"{settings.public_url}/gateway/llm/{wire.path}",
        # Named *_API_KEY so the runner scrubs it from everything the task prints.
        wire.key_env: task_token(settings, task.id, task.machine_id),
        "AGENT_SMART_MODEL": spec.id,
        "AGENT_FAST_MODEL": spec.fast_model,
        "AGENT_MAX_CONTEXT_TOKENS": str(spec.context_cap),
    }


def builtin_environment_for(settings: Settings, task: Task, spec: ModelSpec, user: User) -> dict[str, str]:
    return {**builtin_environment(settings, task, spec), **_user_environment(user)}


def ensure_default(user: User) -> None:
    """A person with neither a key nor ChatGPT starts on the built-in model, with nothing to choose or paste.

    Only on a metered plan: the Remote plan has no hours of ours to spend, and with no plan there is nothing to bill.
    """
    if user.model_provider or user.model_key_enc or user.chatgpt_state == "connected":
        return
    db = object_session(user)
    subscription = ledger.current_subscription(db, user.id) if db is not None else None
    if subscription is None or not plans.get_plan(subscription.plan).metered:
        return
    user.model_provider = BUILTIN_PROVIDER
    user.model_name = DEFAULT_BUILTIN_MODEL


def has_model_access(user: User) -> bool:
    """A key is saved, the ChatGPT sign-in is chosen and still good, or a built-in model is chosen and served."""
    if user.model_provider == BUILTIN_PROVIDER:
        return catalog().model(user.model_name) is not None
    if user.model_provider == "chatgpt":
        return user.chatgpt_state == "connected"
    return bool(user.model_key_enc)


def _label(provider_id: str) -> str:
    if provider_id == BUILTIN_PROVIDER:
        return "Kvist"
    known = PROVIDERS.get(provider_id)
    return known.label if known else ""


def saved_key(user: User, provider_id: str) -> ModelKey | None:
    return next((row for row in user.saved_keys if row.provider == provider_id), None)


def _activate(user: User, row: ModelKey) -> None:
    """Makes a saved key the one tasks start with."""
    user.model_provider = row.provider
    user.model_key_enc = row.key_enc
    user.model_key_last4 = row.last4
    user.model_base_url = row.base_url
    user.model_name = row.model
    user.model_headers_enc = row.headers_enc
    user.model_header_names = row.header_names
    user.model_stream = row.stream
    user.builtin_default = False


def _deactivate(user: User) -> None:
    user.model_provider = ""
    user.model_key_enc = ""
    user.model_key_last4 = ""
    user.model_base_url = ""
    user.model_name = ""
    user.model_headers_enc = ""
    user.model_header_names = ""
    user.model_stream = True


def _saved_list(user: User) -> list[dict[str, str]]:
    """What can be switched to without pasting anything: the saved keys, and a ChatGPT sign-in that still works."""
    saved = [{"provider": row.provider, "label": _label(row.provider), "last4": row.last4, "model": row.model,
              "base_url": row.base_url, "stream": row.stream} for row in user.saved_keys]
    if user.chatgpt_state == "connected":
        saved.append({"provider": "chatgpt", "label": _label("chatgpt"), "last4": "", "model": "", "base_url": "",
                      "stream": True})
    return saved


def key_summary(user: User) -> dict[str, object]:
    ensure_default(user)
    builtin = user.model_provider == BUILTIN_PROVIDER
    spec = catalog().model(user.model_name) if builtin else None
    db = object_session(user)
    notice = _pending_switch(db, user.id) if db is not None and builtin else None
    return {
        **({"switched_from": {"model_id": notice.params["model_id"], "label": notice.params["label"],
                              "reason": notice.params["reason"]}} if notice is not None else {}),
        "provider": user.model_provider,
        "label": spec.label if spec else _label(user.model_provider),
        "builtin": builtin,
        "model_id": user.model_name if builtin else "",
        # An own key or a ChatGPT sign-in is a choice, even for an account made before the flag existed.
        "builtin_default": user.builtin_default and (builtin or not user.model_provider),
        "last4": user.model_key_last4,
        "base_url": user.model_base_url,
        "model": user.model_name,
        "headers": user.model_header_names.split(",") if user.model_header_names else [],
        "stream": user.model_stream,
        "effort": user.effort,
        "set": has_model_access(user),
        "chatgpt_state": user.chatgpt_state,
        "chatgpt_email": user.chatgpt_email,
        "saved": _saved_list(user),
    }


async def _provider_client(request: Request, provider: ModelProvider) -> httpx.AsyncClient:
    """The customer's own endpoint is only ever reached through the public-address guard."""
    settings: Settings = request.app.state.settings
    client = http_client(request)
    if provider.needs_base_url and not settings.allow_local_endpoints and request.app.state.http_transport is None:
        await client.aclose()
        client = httpx.AsyncClient(transport=PublicEndpointTransport(), trust_env=False, timeout=10.0)
    return client


@router.get("/api/model-providers")
def list_providers(request: Request) -> list[dict[str, object]]:
    sign_in_allowed = request.app.state.settings.chatgpt_signin
    return [
        {"id": p.id, "label": p.label, "keys_page": p.keys_page, "needs_base_url": p.needs_base_url,
         "needs_model": p.needs_model, "sign_in": p.sign_in}
        for p in PROVIDERS.values()
        if sign_in_allowed or not p.sign_in
    ]


class CatalogIn(InputModel):
    provider: str
    key: str = Field(min_length=8, max_length=500)
    base_url: str = Field(default="", max_length=500)
    headers: dict[str, str] = Field(default_factory=dict, max_length=16)


@router.post("/api/model-catalog")
async def model_catalog(payload: CatalogIn, request: Request, user: User = Depends(current_user)) -> dict[str, object]:
    """The provider's live model list, so the customer picks a model instead of typing its id.

    An empty list is not an error: some vendors publish none and the customer types the id.
    """
    settings: Settings = request.app.state.settings
    key = payload.key.strip()
    remember(key)
    provider = PROVIDERS.get(payload.provider)
    if provider is None or provider.sign_in or not provider.needs_model:
        return {"models": []}
    base_url = payload.base_url.strip() if provider.needs_base_url else provider.default_base_url
    if not base_url or endpoint_problem(base_url, settings.allow_local_endpoints):
        return {"models": []}
    try:
        headers = clean_headers(payload.headers) if provider.needs_base_url else {}
    except ApiError:
        return {"models": []}
    return {"models": await _list_models(request, provider, key, base_url, headers)}


async def _list_models(
    request: Request, provider: ModelProvider, key: str, base_url: str, headers: dict[str, str]
) -> list[str]:
    """The ids the provider's /models lists; empty when it lists none or does not answer."""
    auth = {"Authorization": f"Bearer {key}"}
    if provider.id == "anthropic":
        # Anthropic pages its list (20 by default) and takes its own key header.
        auth = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    try:
        async with await _provider_client(request, provider) as client:
            response = await bounded_get(
                client, f"{base_url.rstrip('/')}/models",
                params={"limit": 1000} if provider.id == "anthropic" else None,
                headers={**with_session(headers), **auth})
        data = response.json().get("data", []) if response.status_code == 200 else []
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    # Some vendors list ids as "models/<id>".
    ids = {str(item.get("id")).removeprefix("models/") for item in data if isinstance(item, dict) and item.get("id")}
    if provider.id == "openai":
        ids = {model for model in ids if OPENAI_CHAT_MODEL.match(model) and not OPENAI_NOT_CHAT.search(model)}
    return sorted(ids)


def _saved_access(request: Request, row: ModelKey | None) -> tuple[ModelProvider, str, str, dict[str, str]] | None:
    """A saved key's provider, key, address and headers, when there is one to pick a model with."""
    provider = PROVIDERS.get(row.provider) if row else None
    if provider is None:
        return None
    vault: Vault = request.app.state.vault
    key = vault.decrypt(row.key_enc)
    remember(key)
    headers = json.loads(vault.decrypt(row.headers_enc)) if row.headers_enc else {}
    return provider, key, row.base_url or provider.default_base_url, headers


@router.get("/api/model-catalog/saved")
async def saved_model_catalog(
    request: Request, provider: str = "", user: User = Depends(current_user)
) -> dict[str, object]:
    """The models of a provider whose key is saved (the one in use unless named), with no key pasted again."""
    access = _saved_access(request, saved_key(user, provider or user.model_provider))
    if access is None:
        return {"models": []}
    known, key, base_url, headers = access
    if not base_url or endpoint_problem(base_url, request.app.state.settings.allow_local_endpoints):
        return {"models": []}
    return {"models": await _list_models(request, known, key, base_url, headers)}


class ModelIn(InputModel):
    # "" gives the choice back to Kvist, where the provider allows that.
    model: str = Field(default="", max_length=200)
    # A built-in model id: switches to it and ignores the fields of an own key.
    builtin: str = Field(default="", max_length=60)
    # "" keeps the provider in use; another one must have its key saved.
    provider: str = Field(default="", max_length=40)


@router.put("/api/model")
async def set_model(
    payload: ModelIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    """Another model, of the provider in use or of another saved one, checked with one cheap request."""
    if payload.builtin:
        return _select_builtin(user, db, payload.builtin.strip(), request.app.state.settings)
    target = payload.provider or user.model_provider
    model = payload.model.strip()
    if target == "chatgpt":
        return _switch_to_chatgpt(request, user, db, model, payload.provider)
    row = saved_key(user, target)
    access = _saved_access(request, row)
    if access is None:
        return {"ok": False, "code": "model_fixed"}
    provider, key, base_url, headers = access
    allow_local = request.app.state.settings.allow_local_endpoints
    problem = endpoint_problem(base_url, allow_local) if provider.needs_base_url else ""
    if problem:
        return {"ok": False, "code": problem}
    if not model and provider.needs_model:
        return {"ok": False, "code": "model_missing"}
    if model:
        async with await _provider_client(request, provider) as client:
            result = await check_key(client, target, key, base_url, model, headers)
        if not result.ok:
            return {"ok": False, "code": result.code}
        # The key check of these providers does not look at the model: their list does.
        if not provider.needs_model:
            served = await _list_models(request, provider, key, base_url, headers)
            if model not in served:
                return {"ok": False, "code": "model_not_found" if served else "provider_down"}
    row.model = model
    _activate(user, row)
    db.commit()
    return {"ok": True, "code": "", "key": key_summary(user)}


def _switch_to_chatgpt(
    request: Request, user: User, db: Session, model: str, asked: str
) -> dict[str, object]:
    """Back to a ChatGPT sign-in that is still good. Its models are not picked, so there is only the switch."""
    if model or not asked or user.chatgpt_state != "connected":
        return {"ok": False, "code": "model_fixed"}
    require_enabled(request)
    _deactivate(user)
    user.model_provider = asked
    user.builtin_default = False
    db.commit()
    return {"ok": True, "code": "", "key": key_summary(user)}


@router.get("/api/model-key")
@releases_lock
def get_key(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    if settle_region(db, user):
        db.commit()
    return key_summary(user)


@router.post("/api/model-key")
async def save_key(
    payload: KeyIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    settings: Settings = request.app.state.settings
    key = payload.key.strip()
    remember(key)
    provider = PROVIDERS.get(payload.provider)
    if provider is None:
        raise ApiError(400, "unknown_provider", "Pick a provider. / Выберите провайдера.")
    if provider.sign_in:
        require_enabled(request)
        raise ApiError(400, "sign_in_required", "This one is connected by signing in. / Он подключается входом.")
    # Only what this provider asks for is kept: a stale address or model from another choice is dropped.
    base_url = payload.base_url.strip() if provider.needs_base_url else ""
    model = payload.model.strip() if provider.needs_model else ""
    headers = clean_headers(payload.headers) if provider.needs_base_url else {}
    if provider.needs_base_url:
        problem = endpoint_problem(base_url, settings.allow_local_endpoints)
        if problem:
            return {"ok": False, "code": problem}
    if provider.needs_model and not model:
        return {"ok": False, "code": "model_missing"}
    async with await _provider_client(request, provider) as client:
        result = await check_key(client, payload.provider, key, base_url or provider.default_base_url, model, headers)
    if not result.ok:
        return {"ok": False, "code": result.code}
    vault: Vault = request.app.state.vault
    row = saved_key(user, payload.provider)
    if row is None:
        row = ModelKey(provider=payload.provider)
        user.saved_keys.append(row)
    row.key_enc = vault.encrypt(key)
    row.last4 = last4(key)
    row.base_url = base_url
    row.model = model
    row.headers_enc = vault.encrypt(json.dumps(headers)) if headers else ""
    row.header_names = ",".join(headers)
    row.stream = payload.stream if provider.needs_base_url else True
    _activate(user, row)
    record_step(db, "key_valid", user_id=user.id)
    db.commit()
    return {"ok": True, "code": "", "key": key_summary(user)}


@router.get("/api/models")
@releases_lock
def list_models(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict[str, object]]:
    """The built-in models: lock, what the balance buys, and whether SDK keys reach each."""
    if settle_region(db, user):
        db.commit()
    balance = max(ledger.balance_seconds(db, user.id), 0)
    now = utcnow()
    sdk_open = llm_auth.sdk_models(db, request.app.state.settings)
    own_machine = _on_remote(db, user.id)
    everybodys = not own_machine and _whole_list_open(db, request.app.state.settings)
    return [
        {"id": spec.id, "label": spec.label, "vendor": spec.vendor, "vendor_label": _vendor_label(spec.vendor),
         "coef": spec.coef, "default": spec.id == DEFAULT_BUILTIN_MODEL, "vision": spec.vision,
         "featured": spec.featured,
         "locked": (lock := _lock(db, user, spec, now)) is not None, "lock": lock,
         "work_seconds_left": balance // spec.coef, "sdk_open": spec.id in sdk_open,
         # Only a Remote machine is limited to what its key reaches; everywhere else every model is available.
         "available": not own_machine or spec.id in sdk_open}
        for spec in catalog().models.values() if spec.enabled and (spec.featured or everybodys)
    ]


def _whole_list_open(db: Session, settings: Settings) -> bool:
    """Everything beyond our own short list is served by OpenRouter alone."""
    return vendor_keys.has_key(db, settings, vendor_keys.OPENROUTER)


def _vendor_label(vendor: str) -> str:
    return vendor_keys.NAMES.get(vendor) or vendor.replace("-", " ").title()


def _lock(db: Session, user: User, spec: ModelSpec, now: datetime) -> dict[str, str] | None:
    """Why this vendor is closed to the person, named by vendor and by the country that closed it."""
    if not regions.locked(db, user.id, spec.region, now):
        return None
    country = regions.locking_country(db, user.id, spec.region, now)
    return {"reason": "region", "vendor_label": _vendor_label(spec.vendor), "country": country,
            "country_name": regions.country_name(country, user.locale) if country else ""}


def _on_remote(db: Session, user_id: int) -> bool:
    subscription = ledger.current_subscription(db, user_id)
    return subscription is not None and plans.get_plan(subscription.plan).own_machine


SWITCHED = "model_switched"


def _pending_switch(db: Session, user_id: int) -> Notification | None:
    return db.scalar(select(Notification).where(
        Notification.user_id == user_id, Notification.kind == SWITCHED, Notification.read_at.is_(None))
        .order_by(Notification.id.desc()).limit(1))


def settle_region(db: Session, user: User) -> bool:
    """A built-in model that is no longer served, or became locked for the person's region, is replaced by the default
    one, here and now, so a paused task goes on with the next message. builtin_default stays as it was; the person
    sees one notice."""
    if user.model_provider != BUILTIN_PROVIDER:
        return False
    model_id = user.model_name
    spec = catalog().model(model_id)
    now = utcnow()
    gone = spec is None and llm_catalog.complete()
    if not gone and (spec is None or not regions.locked(db, user.id, spec.region, now)):
        return False
    fallback = catalog().model(DEFAULT_BUILTIN_MODEL)
    if fallback is None or regions.locked(db, user.id, fallback.region, now):
        return False
    # The page asks for its models and its key at the same moment: only the first of the two switches and says so.
    db.flush()  # the refresh must not drop what this session has changed
    lock_account(db, user.id)
    db.refresh(user, ["model_provider", "model_name"])
    if user.model_provider != BUILTIN_PROVIDER or user.model_name != model_id:
        return False
    if _pending_switch(db, user.id) is None:
        db.add(Notification(user_id=user.id, kind=SWITCHED,
                            params={"model_id": model_id, "label": spec.label if spec else model_id.rsplit("/", 1)[-1],
                                    "reason": "gone" if gone else "region"}))
    user.model_name = fallback.id
    return True


def clear_switch_notice(db: Session, user_id: int) -> None:
    notice = _pending_switch(db, user_id)
    if notice is not None:
        notice.read_at = utcnow()


@router.post("/api/model/switch-seen")
def switch_seen(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    """The page showed the "switched to the default model" notice; it is not shown again."""
    clear_switch_notice(db, user.id)
    db.commit()
    return key_summary(user)


def _select_builtin(user: User, db: Session, model_id: str, settings: Settings) -> dict[str, object]:
    """Switches to a built-in model; the saved keys stay, so switching back is one tap."""
    spec = catalog().model(model_id)
    if spec is None or not (spec.featured or _whole_list_open(db, settings)):
        raise ApiError(404, "model_not_found", "No such model. / Такой модели нет.")
    if regions.locked(db, user.id, spec.region, utcnow()):
        raise ApiError(403, "region_locked", "This model is not available in your region. "
                       "/ Эта модель недоступна в вашем регионе.")
    if _on_remote(db, user.id) and spec.id not in llm_auth.sdk_models(db, settings):
        raise ApiError(403, "no_model_for_remote", "This model does not run on your own machine. "
                       "/ Эта модель не работает на вашей машине.")
    _deactivate(user)
    user.model_provider = BUILTIN_PROVIDER
    user.model_name = spec.id
    user.builtin_default = False
    clear_switch_notice(db, user.id)
    db.commit()
    return {"ok": True, "code": "", "key": key_summary(user)}


@router.put("/api/effort")
def set_effort(
    payload: EffortIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, object]:
    """Applies from the next start of Kvist: a core that is running keeps the level it began with."""
    level = payload.level.strip().casefold()
    if level and level not in EFFORT_LEVELS:
        raise ApiError(400, "bad_effort", "Pick one of the listed levels. / Выберите один из уровней списка.")
    user.effort = level
    db.commit()
    return key_summary(user)


@router.delete("/api/model-key")
def delete_key(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    """Forgets the key in use; the other providers' keys stay."""
    row = saved_key(user, user.model_provider)
    if row is not None:
        user.saved_keys.remove(row)
    _deactivate(user)
    db.commit()
    return key_summary(user)
