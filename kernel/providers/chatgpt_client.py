# -*- coding: utf-8 -*-
"""Adapt Kvist's completion interface to ChatGPT plan Responses requests."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from types import SimpleNamespace as NS
from typing import Any

from kernel.lazy import lazy_import
from kernel.llm.llm_clients import OpenAI
from kernel.llm.prompt_prefix import split_style_tail
from kernel.llm.responses_wire import event_chunks, incomplete_reason, input_items, merged_calls
from kernel.providers import chatgpt_auth as auth

httpx = lazy_import("httpx")
openai = lazy_import("openai")


def _input(messages: list[dict]) -> list[dict]:
    # "developer", not `instructions`: the plan backend never counts that field as cached for some models
    # (measured on gpt-6.3-astra: 8% of a repeated request cached with it, 93% without).
    return input_items(messages, system_role="developer", namespace="kvist")


def _request(kwargs: dict) -> dict:
    request = {"model": kwargs["model"], "input": _input(kwargs["messages"]), "store": False, "stream": True}
    if kwargs.get("timeout") is not None:
        request["timeout"] = kwargs["timeout"]
    # The plan backend sends no reasoning-summary events unless the request asks for them.
    request["reasoning"] = {"summary": "auto"}
    if kwargs.get("reasoning_effort"):
        # "persistent" is a client-side level: Codex sends it as "disabled", and the plan backend
        # takes that, while it refuses the hosted clock that the API's persistent reasoning requires.
        effort = kwargs["reasoning_effort"]
        request["reasoning"]["effort"] = "disabled" if effort == "persistent" else effort
    if kwargs.get("response_format"):
        request["text"] = {"format": kwargs["response_format"]}
    if kwargs.get("tools"):
        request["tools"] = [{"type": "namespace", "name": "kvist", "description": "Kvist workspace tools",
                             # Responses API defaults to strict, which makes the model fill every property of a flat schema.
                             "tools": [{"type": "function", "strict": False, **tool["function"]} for tool in kwargs["tools"]]}]
        choice = kwargs.get("tool_choice")
        if isinstance(choice, str):
            request["tool_choice"] = choice
        elif isinstance(choice, dict):
            # The plan backend refuses a named function inside a namespace ("Unknown parameter:
            # tool_choice.namespace"); the only forced choice is the probe's, which offers one tool.
            request["tool_choice"] = "required"
    return request


def _prompt_cache_key(account_id: str, request: dict) -> str:
    # Nothing that changes within a conversation may change the routing key: not the growing
    # history, not a tool attached mid-run, and not the working style (runs that differ only in
    # it must land on the same machine).
    first = next(iter(request["input"]), {})
    shared, _style = split_style_tail(first["content"] if first.get("role") == "developer" else "")
    prefix = {"account": account_id, "model": request["model"], "instructions": shared}
    digest = hashlib.sha256(json.dumps(prefix, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return "kvist-" + digest[:58]


def _session_headers(cache_key: str) -> dict[str, str]:
    # Without these headers the plan backend spreads requests over machines and almost never reuses the cache
    # (measured: 0 of 6 repeats cached without, 4 of 5 with), so every step is billed to the plan limit in full.
    session = str(uuid.uuid5(uuid.NAMESPACE_URL, cache_key))
    return {"session-id": session, "thread-id": session, "x-client-request-id": session}


# Error codes that mean the subscription's usage allowance is spent or cannot be read;
# neither changes by retrying, so the message names the page where the person sees it.
_USAGE_LIMIT_CODES = frozenset({
    "subscription_sharing_usage_limit_exceeded",
    "subscription_sharing_usage_unavailable",
    "usage_limit_reached",
    "usage_not_included",
})


# The shortest window the plan has is five hours (300 minutes), the longest is a week (10080).
_WEEKLY_WINDOW_MINUTES = 24 * 60


class UsageLimitReached(RuntimeError):
    """The plan's allowance is spent. `resets_at` (epoch seconds) and `window_minutes` are None when the server did not say."""

    def __init__(self, resets_at: int | None = None, window_minutes: int | None = None):
        super().__init__("ChatGPT plan usage is unavailable or its limit was reached. "
                         "Check https://chatgpt.com/settings/usage / Проверьте лимиты подписки ChatGPT.")
        self.resets_at = resets_at
        self.window_minutes = window_minutes

    @property
    def resets_in(self) -> float | None:
        return None if self.resets_at is None else max(0.0, self.resets_at - time.time())

    @property
    def is_weekly(self) -> bool:
        return self.window_minutes is not None and self.window_minutes >= _WEEKLY_WINDOW_MINUTES


def _whole_number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage_limit(detail: Any) -> UsageLimitReached:
    """The error with what the backend says about its window; `detail` is a dict or an object with the same fields."""
    read = detail.get if isinstance(detail, dict) else lambda name: getattr(detail, name, None)
    return UsageLimitReached(_whole_number(read("resets_at")), _whole_number(read("limit_window_minutes")))


def _http_error_detail(error: openai.APIStatusError) -> dict:
    body = error.body if isinstance(error.body, dict) else {}
    return body.get("error") if isinstance(body.get("error"), dict) else body


def _http_error_code(error: openai.APIStatusError) -> str:
    detail = _http_error_detail(error)
    return str(detail.get("code") or detail.get("type") or "")


def _response_error(event: Any) -> RuntimeError:
    response = getattr(event, "response", None)
    error = getattr(response, "error", None) or getattr(event, "error", None)
    code = getattr(error, "code", None) or getattr(event, "code", None) or event.type
    if code == "response.incomplete" and incomplete_reason(response) == "content_filter":
        code = "content_filter"
    if code in _USAGE_LIMIT_CODES:
        return _usage_limit(error)
    # Server error text can echo inputs; expose only the structured code.
    return RuntimeError(f"ChatGPT response failed ({code}) / Ответ ChatGPT не завершён.")


class ChatGPTClient:
    def __init__(self):
        self.account_id = auth.account_status()["active"]
        if not self.account_id or not auth.has_credentials():
            raise auth.ChatGPTAuthError("Continue with ChatGPT first / Сначала войдите через ChatGPT.")
        self.chat = NS(completions=self)

    def create(self, **kwargs):
        request = _request(kwargs)
        request["prompt_cache_key"] = kwargs.get("prompt_cache_key") or _prompt_cache_key(self.account_id, request)
        request["extra_headers"] = _session_headers(request["prompt_cache_key"])
        stream = self._stream(request)
        if kwargs.get("stream"):
            return stream
        text, reasoning, calls, usage = [], [], [], None
        for chunk in stream:
            delta = chunk.choices[0].delta
            text.append(delta.content)
            reasoning.append(delta.reasoning_content)
            calls.extend(delta.tool_calls)
            usage = chunk.usage or usage
        calls = merged_calls(calls)
        return NS(choices=[NS(message=NS(content="".join(text), reasoning_content="".join(reasoning),
                                         tool_calls=calls), finish_reason="tool_calls" if calls else "stop")], usage=usage)

    def _stream(self, request: dict):
        for attempt in range(2):
            token = auth.access_token(self.account_id, force_refresh=bool(attempt))
            try:
                yield from self._stream_request(request, token)
                return
            except openai.AuthenticationError:
                if attempt:
                    raise auth.ChatGPTAuthError("ChatGPT access was revoked. Sign in again / Войдите в ChatGPT снова.") from None
            except openai.APIStatusError as error:
                if _http_error_code(error) in _USAGE_LIMIT_CODES:
                    raise _usage_limit(_http_error_detail(error)) from None
                raise

    def _stream_request(self, request: dict, token: str):
        completed = False
        # A call is passed on from its first event, its arguments as they are written: the words
        # before it are then shown at once, not after the minutes a long write's arguments take.
        # Keyed by output_index; the value is the call's index and whether arguments arrived.
        open_calls: dict[int, list] = {}
        # Long unattended work may stay silent far longer than an ordinary step.
        quiet = 60
        if request.get("reasoning", {}).get("effort") == "disabled":
            quiet = 600
            # The request's own timeout would win over the client's.
            request = {**request, "timeout": max(quiet, request.get("timeout") or 0)}
        with OpenAI(api_key=token, base_url=auth.RESOURCE, max_retries=0,
                    timeout=httpx.Timeout(quiet, connect=10)) as client:
            with client.responses.create(**request) as stream:
                for event in stream:
                    if event.type in {"response.failed", "response.incomplete", "error"}:
                        raise _response_error(event)
                    yield from event_chunks(event, open_calls)
                    if event.type == "response.completed":
                        completed = True
        if not completed:
            raise RuntimeError("ChatGPT stream interrupted before completion / Поток ChatGPT прерван до завершения.")


def fetch_models() -> list[str]:
    try:
        response = httpx.get(auth.RESOURCE + "/models", headers={"Authorization": "Bearer " + auth.access_token()}, timeout=20)
        response.raise_for_status()
        value = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise RuntimeError("Could not load ChatGPT models / Не удалось загрузить модели ChatGPT.") from error
    if not isinstance(value, dict):
        raise RuntimeError("Invalid ChatGPT model catalog / Некорректный каталог моделей ChatGPT.")
    models = value.get("models", [])
    if not isinstance(models, list):
        raise RuntimeError("Invalid ChatGPT model catalog / Некорректный каталог моделей ChatGPT.")
    return [item["slug"] for item in models if isinstance(item, dict) and item.get("visibility") == "list"
            and isinstance(item.get("slug"), str) and item["slug"]]
