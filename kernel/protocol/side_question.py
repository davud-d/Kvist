# -*- coding: utf-8 -*-
"""``/btw`` for a core that has no native gateway in front of it, and the two things the answer needs of the core.

The answer itself is made by the native program (``kernel/session-rs/src/btw``). The gateway serves the command
before it gets here; everywhere else (an IDE, a server, a desktop window) this starts ``kvist-session --btw``,
hands it the question and passes its events on. Whoever answered, the core counts what was spent and renews a
ChatGPT token: the totals, the prices and the sign-in are its own.
"""
from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kernel.sandbox.redaction import redact_text

NAME = "btw"
STOP_MESSAGE = "btw_stop"
# Lines the native program has for the core, through the gateway's pipe or the relay's.
CORE_MESSAGES = frozenset({"btw_spent", "btw_access"})
NOT_BUILT = (
    "/btw needs the kvist-session program, which is not installed here. / "
    "Для /btw нужна программа kvist-session, здесь она не установлена."
)


@dataclass(slots=True)
class WireEvent:
    """An event the native program already wrote as the frontend reads it."""

    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return self.payload


class SideQuestions:
    """The questions of one frontend that are being answered now."""

    def __init__(self, agent: Callable[[], Any], emit: Callable[[WireEvent], None]) -> None:
        # Asked anew for each question: a command between turns may have replaced the agent.
        self._agent = agent
        self._emit = emit
        self._lock = threading.Lock()
        self._running: dict[str, subprocess.Popen[str]] = {}
        self._earlier: dict[str, list[dict[str, str]]] = {}

    def ask(self, question: str) -> threading.Thread:
        thread = threading.Thread(target=self._answer, args=(question,), daemon=True, name="kvist-btw")
        thread.start()
        return thread

    def stop(self, btw_id: str) -> None:
        with self._lock:
            process = self._running.get(btw_id)
        if process is not None:
            _close(process)

    def close(self) -> None:
        with self._lock:
            running = list(self._running.values())
        for process in running:
            _close(process)

    def _answer(self, question: str) -> None:
        try:
            ended = self._relay(question)
        except (OSError, ValueError) as error:
            self._refuse(f"/btw failed: {redact_text(str(error))}")
            return
        if not ended:
            self._refuse("/btw ended without an answer. / /btw завершилась без ответа.")

    def _relay(self, question: str) -> bool:
        """Runs the program to its end; whether it said how the question ended."""
        from kernel.session.agent_logging import session_root
        from kernel.session.native import find_session_binary

        agent = self._agent()
        root = str(session_root(agent))
        binary = find_session_binary(root)
        if binary is None:
            self._refuse(NOT_BUILT)
            return True
        session = agent.current_session
        asked = {
            "workspace": root, "session": session, "question": question, "running": agent._run_active,
            "thinking": agent._state.live_thinking, "earlier": self._earlier.get(session, []),
        }
        process = subprocess.Popen(
            [binary, "--btw"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )
        ended = False
        btw_id = ""
        try:
            process.stdin.write(json.dumps(asked, ensure_ascii=False) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                event = json.loads(line)
                if event["type"] in CORE_MESSAGES:
                    serve_core_message(agent, event)
                    continue
                if event["type"] == "btw":
                    btw_id = event["btw_id"]
                    with self._lock:
                        self._running[btw_id] = process
                    if event["state"] == "done":
                        self._earlier.setdefault(session, []).append({"question": question, "answer": event["text"]})
                ended = ended or event["type"] == "command_result"
                self._emit(WireEvent(event))
        finally:
            with self._lock:
                self._running.pop(btw_id, None)
            _close(process)
            process.stdout.close()
            process.wait()
        return ended

    def _refuse(self, message: str) -> None:
        self._emit(WireEvent({"type": "command_result", "name": NAME, "ok": False, "message": message, "effects": {}}))


def _close(process: subprocess.Popen[str]) -> None:
    """The end of its input tells the program to stop."""
    try:
        process.stdin.close()
    except OSError:
        # It has already gone, with the line it was not read.
        pass


def serve_core_message(agent: Any, message: dict[str, Any]) -> None:
    if message["type"] == "btw_spent":
        _count(agent, message)
    else:
        threading.Thread(target=_renew_access, args=(agent,), daemon=True, name="kvist-btw-access").start()


def _count(agent: Any, spent: dict[str, Any]) -> None:
    from kernel.agent.agent_model import _emit_usage

    known = spent.get("input_tokens") is not None and spent.get("output_tokens") is not None
    _emit_usage(
        agent, model=str(spent.get("model") or ""), kind=NAME,
        input_tokens=spent.get("input_tokens") or 0, output_tokens=spent.get("output_tokens") or 0,
        cache_read_tokens=spent.get("cache_read_tokens"), cache_write_tokens=spent.get("cache_write_tokens"),
        usage_source="provider" if known else "estimated",
    )


def _renew_access(agent: Any) -> None:
    from kernel.providers import chatgpt_auth

    try:
        chatgpt_auth.access_token()
    except (RuntimeError, OSError) as error:
        # The question itself says that the access has run out.
        agent._ui.debug_print(f"[btw] ChatGPT access was not renewed: {redact_text(str(error))}")
