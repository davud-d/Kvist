# -*- coding: utf-8 -*-
"""Live Space headings for long, unstructured provider reasoning."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from kernel.sandbox.redaction import redact_text

_HEADING = re.compile(r"(?m)^[ \t]*\*\*[^*\n]+\*\*[ \t]*\r?$")


def _prompt(language: str) -> str:
    from kernel.agent.system_prompt import _PROMPT_CACHE, _PROMPT_DIR, localized_examples

    key = "reasoning_status"
    if key not in _PROMPT_CACHE:
        _PROMPT_CACHE[key] = (_PROMPT_DIR / "reasoning_status_prompt.txt").read_text(encoding="utf-8").strip()
    return localized_examples(_PROMPT_CACHE[key], language)


ENV = "KVIST_EXPERIMENTAL_REASONING_STATUS"
_ENABLED_VALUES = frozenset({"1", "on", "true", "yes"})


def enabled() -> bool:
    return os.getenv(ENV, "").strip().lower() in _ENABLED_VALUES


def _pair(reply: str) -> tuple[str, str] | None:
    if reply.strip() == "KEEP":
        return None
    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    lines = []
    for key, ending in (("active", "…"), ("completed", ".")):
        value = data.get(key)
        if not isinstance(value, str) or not value.isprintable():
            return None
        line = redact_text(value).strip().rstrip(".… ").strip()
        if not line or len(line) >= 48 or any(c in line for c in "*<>\x60{}"):
            return None
        lines.append(line + ending)
    return lines[0], lines[1]


def _ask(agent: Any, text: str, current: str) -> str:
    from kernel.agent.agent_model import (
        _create_completion_with_reasoning_fallback, _emit_usage, _sends_temperature, safe_extract_completion_content,
    )
    from kernel.llm.llm_clients import request_session_headers, side_session_id
    from kernel.llm.reasoning_effort import merge_reasoning_kwargs

    while agent._count_tokens(text) > 512:
        text = text[max(1, len(text) // 8):]
    language = agent._state.response_language or "en"
    prompt = _prompt(language)
    material = json.dumps({"language": language, "current": current, "excerpt": text}, ensure_ascii=False)
    config = agent.config
    model = config.fast_model
    request = {
        "model": model, "timeout": min(10, config.api_timeout),
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": material}],
    }
    if _sends_temperature(agent, model):
        request["temperature"] = 0.2
    merge_reasoning_kwargs(request, config.provider, "false")
    headers = request_session_headers(config.provider, side_session_id(agent.llm_session_id, "reasoning_status"))
    if headers:
        request["extra_headers"] = headers
    response = _create_completion_with_reasoning_fallback(agent, request)
    reply = safe_extract_completion_content(response, config.provider, model)
    _emit_usage(agent, model=model, input_tokens=agent._count_tokens(prompt + material),
                output_tokens=agent._count_tokens(reply), kind="reasoning_status")
    return reply


class ReasoningStatus:
    def __init__(self, agent: Any, emit: Callable[[str, str], None]) -> None:
        self.agent = agent
        self.emit = emit
        self.lock = threading.Lock()
        self.closed = self.busy = False
        self.current = self.completed = ""
        self.consumed = 0
        self.next_check = 0.0

    def update(self, text: str) -> bool:
        """Hold raw chunks until the stream identifies itself or ends."""
        with self.lock:
            if self.closed:
                return False
            if ("**" in text and _HEADING.search(text)) or len(text) < self.consumed:
                self.closed = True
                return False
            if self.busy or time.monotonic() < self.next_check:
                return True
            fresh = text[max(self.consumed, len(text) - 4096):]
            if self.agent._count_tokens(fresh) < (256 if self.consumed else 192):
                return True
            self.busy = True
            self.consumed = len(text)
            threading.Thread(target=self._run, args=(text[-4096:], self.current),
                             daemon=True, name="kvist-reasoning-status").start()
            return True

    def _run(self, text: str, current: str) -> None:
        try:
            pair = _pair(_ask(self.agent, text, current))
        except Exception as error:  # Provider SDKs have unrelated error hierarchies.
            logging.getLogger(__name__).debug("Status request failed (%s)", type(error).__name__)
            pair = None
        with self.lock:
            self.busy = False
            self.next_check = time.monotonic() + 6
            if self.closed or not pair or pair[0] == current:
                return
            if self.completed:
                self.emit("completed", self.completed)
            self.current, self.completed = pair
            self.emit("active", self.current)

    def finish(self) -> bool:
        """Return whether the frontend still needs the original snapshot."""
        with self.lock:
            if self.closed:
                return False
            self.closed = True
            if self.completed:
                self.emit("completed", self.completed)
            return not self.completed
