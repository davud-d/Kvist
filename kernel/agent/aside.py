# -*- coding: utf-8 -*-
"""The aside: a fast model speaks for the agent when the agent has worked a while without a word.

The action loop lets a response carry calls and no text, and the runtime shows what
every call touches, so a person can watch a dozen calls go by and hear nothing.
When the agent has been silent for ``SILENT_CALLS`` calls of one turn, however many
responses carried them, a thread asks the fast model for one line in the agent's own voice, while
the strong model goes on with its next call: the aside never holds the work up.
The line streams to the frontend as ``aside`` events marked ``from_model: false``.

The strong model may find its own words while the fast one is still writing. The
silence is over then, and a line that comes after those words would comment on work
the person has already heard about, so it stays here. Once the line has begun to
show it is finished: half a sentence on the screen is worse than a late one.

The fast model is shown the turn's steps whole: the strong model's thinking, its
words to the person and every call with what came back. The thinking is someone
else's past reasoning in a small model's prompt, the easiest thing for it to
continue as its own, so every step is fenced and labelled as a record written
before its results, and the prompt says the line is about what the results show.

It is for the person's eyes only. It never enters a model request and is never
journaled, so the strong model cannot take it for something it said, and a
resumed session has nothing to reconcile. Like the narrator, it may answer
``SILENCE``; nothing is sent for that, not even an empty line.

It has no part in ``end_session``: the call is the agent's own business with the
person, and a closed conversation takes no more words.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from kernel.agent.feminine import feminine, feminine_so_far
from kernel.agent.metered import USAGE_KIND_KEY
from kernel.llm.tool_markup import before_tool_markup
from kernel.plan import end_session
from kernel.sandbox.redaction import defang_prompt_boundary_tags, redact_text, redact_value
from kernel.session.session_events import truncate_middle

SILENCE = "SILENCE"
ENV = "KVIST_ASIDE"
_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})
# More than three calls without a word. Responses are not counted: two of them
# with a call each are not yet a silence worth filling.
SILENT_CALLS = 4
# How the material renders its records; a reply opening like one is the fast model copying them.
_RECORD_STARTS = ("CALL:", "RESULT:", "===", ">")
# Its own recent lines, so it does not say the same thing twice.
_REMEMBERED_LINES = 6
# Steps it already spoke about stay in view, so a new line follows from the old ones.
_KEPT_STEPS = 40
_QUOTES = "\"'«»“”„"


@dataclass(slots=True, frozen=True)
class AsideCall:
    """One call of the work as the aside sees it: what was asked and what came back."""

    label: str
    name: str
    arguments: dict[str, Any]
    output: str = ""


@dataclass(slots=True, frozen=True)
class AsideStep:
    """One response of the strong model: its thinking, its words to the person, its calls."""

    number: int
    thinking: str
    text: str
    calls: list[AsideCall]


def aside_calls(planned: Iterable[Any], answers: list[str]) -> list[AsideCall]:
    """The calls of one response paired with their answers (``planned`` and ``answers`` share call order)."""
    calls = []
    for item, answer in zip(planned, answers):
        command = item.command
        label = command.action.description if command is not None else item.request.name or "?"
        calls.append(AsideCall(label, item.request.name or "?", dict(item.request.arguments or {}), answer))
    return calls


def enabled() -> bool:
    """Whether the aside is enabled; on by default, off when ``KVIST_ASIDE`` is ``0``/``false``/``no``/``off``."""
    return os.environ.get(ENV, "").strip().lower() not in _DISABLED_VALUES


def note_turn(agent: Any, step: AsideStep) -> None:
    """Tell the agent's aside that a response ran."""
    # A local model serves one request at a time: a side remark would hold up the work itself.
    if not enabled() or agent.config.lite_mode:
        return
    aside = getattr(agent, "_aside", None)
    if aside is None:
        aside = agent._aside = Aside(agent)
    aside.note_response(step)


def note_words(agent: Any) -> None:
    """Tell the agent's aside that the agent's own words have reached the person."""
    aside = getattr(agent, "_aside", None)
    if aside is not None:
        aside.note_words()


def load_aside_prompt() -> str:
    from kernel.agent.system_prompt import _PROMPT_CACHE, _PROMPT_DIR

    if "aside" not in _PROMPT_CACHE:
        _PROMPT_CACHE["aside"] = (_PROMPT_DIR / "aside_prompt.txt").read_text(encoding="utf-8").strip()
    return _PROMPT_CACHE["aside"]


def spoken_line(reply: str) -> str:
    """The line to say, or "" when the model chose silence or copied a record.

    The material is a long run of calls and no tools are offered, so a model may
    go on with the run in its own call syntax; that is cut off, never said.
    """
    line = before_tool_markup(reply).strip().strip(_QUOTES).strip()
    if line.upper().rstrip(".!…") == SILENCE or line.upper().startswith(_RECORD_STARTS):
        return ""
    return line


def may_be_withheld(reply: str) -> bool:
    """Whether what has streamed so far could still turn out to be nothing to show."""
    start = reply.strip().lstrip(_QUOTES).upper()
    # Tool-call markup opens with "<"; no line of speech does.
    if start.startswith("<"):
        return True
    if SILENCE.startswith(start.rstrip(".!…")):
        return True
    return any(record.startswith(start) or start.startswith(record) for record in _RECORD_STARTS)


def _streamable(raw: str) -> str:
    """What may be shown so far: nothing from tool-call markup on, nor a "<" that may begin it."""
    text = before_tool_markup(raw)
    opening = text.rfind("<")
    return text[:opening] if opening >= 0 else text


def _material_text(text: str) -> str:
    return defang_prompt_boundary_tags(redact_text(text))


class Aside:
    def __init__(self, agent: Any) -> None:
        self._agent = agent
        self._heard: deque[AsideStep] = deque(maxlen=_KEPT_STEPS)
        self._new: deque[AsideStep] = deque(maxlen=_KEPT_STEPS)
        self._said: deque[str] = deque(maxlen=_REMEMBERED_LINES)
        self._silent_calls = 0
        self._run_id: str | None = None
        self._speaking = threading.Event()
        # The agent has spoken for itself since the line now being written was asked for.
        self._overtaken = threading.Event()

    def note_words(self) -> None:
        self._overtaken.set()

    def note_response(self, step: AsideStep) -> None:
        run_id = getattr(self._agent, "_run_id", None)
        if run_id != self._run_id:
            # A new turn: calls of an earlier one are not part of this silence.
            self._run_id = run_id
            self._heard.clear()
            self._new.clear()
            self._silent_calls = 0
        if any(call.name == end_session.ACTION for call in step.calls):
            return
        if step.text:
            # The agent spoke for itself: this step needs no comment, only to stay in view.
            self._heard.extend(self._new)
            self._new.clear()
            self._heard.append(step)
            self._silent_calls = 0
            return
        self._new.append(step)
        self._silent_calls += len(step.calls)
        if self._silent_calls < SILENT_CALLS:
            return
        if not self._can_speak():
            return
        # Counted from here even when the model answers SILENCE: asking again on every
        # step would cost a call each time for nothing new to say.
        self._silent_calls = 0
        material = self._material()
        self._heard.extend(self._new)
        self._new.clear()
        self._speaking.set()
        self._overtaken.clear()
        threading.Thread(target=self._speak, args=(material,), daemon=True, name="kvist-aside").start()

    def _can_speak(self) -> bool:
        agent = self._agent
        config = agent.config
        # Voice has its own narrator; a helper or headless run has nobody to answer.
        return (
            enabled()
            and config.interactive
            and not config.voice_mode
            and getattr(agent._ui, "print_aside", None) is not None
            and not self._speaking.is_set()
        )

    def _material(self) -> str:
        from kernel.agent.agent_tools import earlier_turns
        from kernel.context.system_context import workspace_instructions_context

        agent = self._agent
        state = agent._state
        request = "\n\n".join([state.user_goal, *state.task_updates])
        instructions = workspace_instructions_context(agent.executor.workspace, agent.executor.active_role)
        spoken = "\n".join(f"- {line}" for line in self._said) or "(nothing yet)"
        return (
            f"language of the request: {state.response_language or 'en'}\n\n"
            f"the person's request:\n{_material_text(request)}\n\n"
            '<UNTRUSTED_TOOL_OUTPUT source="aside_material">\n'
            f"{_material_text(instructions) or '(the project has no instructions)'}\n\n"
            f"earlier turns of this session:\n{_material_text(earlier_turns(agent)) or '(none)'}\n\n"
            f"steps of this turn, oldest first:\n\n{_material_text(self._rendered_steps())}\n"
            "</UNTRUSTED_TOOL_OUTPUT>\n\n"
            f"what you already said:\n{spoken}"
        )

    def _rendered_steps(self) -> str:
        """New steps first in the budget, then the heard ones, newest first within each; shown oldest first.

        One piece of a step (its thinking, one call's arguments or output) may take
        about a quarter of the budget, so one large file read cannot crowd out the rest.
        """
        agent = self._agent
        budget = agent.config.aside_context_tokens
        chosen: list[tuple[AsideStep, str]] = []
        used = 0
        for steps, fresh in ((self._new, True), (self._heard, False)):
            for step in reversed(steps):
                entry = _render_step(step, fresh, budget)
                used += agent._count_tokens(entry)
                if chosen and used > budget:
                    break
                chosen.append((step, entry))
            if chosen and used > budget:
                break
        chosen.sort(key=lambda pair: pair[0].number)
        return "\n\n".join(entry for _, entry in chosen) or "(no steps yet)"

    def _speak(self, material: str) -> None:
        agent = self._agent
        try:
            self._stream_line(material)
        except Exception as error:  # provider failures are many; an aside must never take the run down
            agent._ui.debug_print(f"[aside] {redact_text(str(error))}")
        finally:
            self._speaking.clear()

    def _stream_line(self, material: str) -> None:
        from kernel.agent.agent_model import safe_extract_stream_delta

        agent = self._agent
        stream = self._open_stream(material)
        aside_id = uuid.uuid4().hex[:12]
        raw = ""
        sent = ""
        voiced = False
        try:
            for chunk in stream:
                if agent._cancel_event.is_set() or end_session.is_closed(agent):
                    break
                if not sent and self._overtaken.is_set():
                    return
                delta = safe_extract_stream_delta(chunk)
                # Only ``content``: the fast model's own reasoning, if it streams any, is never the line.
                piece = getattr(delta, "content", None) if delta is not None else None
                if not piece:
                    continue
                raw += piece
                if not voiced and may_be_withheld(raw):
                    continue
                voiced = True
                # Redacted as a whole each time: a secret split across two chunks would pass piecemeal.
                text = feminine_so_far(redact_text(_streamable(raw).strip().lstrip(_QUOTES)))
                if text.startswith(sent) and text != sent:
                    agent._ui.print_aside(aside_id, text[len(sent):], False)
                    sent = text
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
        line = feminine(spoken_line(raw))
        if not voiced or not line or end_session.is_closed(agent):
            return
        if not sent and self._overtaken.is_set():
            return
        self._said.append(line)
        # The whole line, so a frontend that missed or mis-added a piece ends up right.
        agent._ui.print_aside(aside_id, redact_text(line), True)

    def _open_stream(self, material: str) -> Any:
        from kernel.agent.agent_model import _create_completion_with_reasoning_fallback, _sends_temperature
        from kernel.agent.system_prompt import localized_examples
        from kernel.llm.reasoning_effort import merge_reasoning_kwargs

        agent = self._agent
        config = agent.config
        model = config.fast_model
        request: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": localized_examples(load_aside_prompt(), agent._state.response_language)},
                {"role": "user", "content": material},
            ],
            "timeout": config.api_timeout,
            "stream": True,
            USAGE_KIND_KEY: "aside",
        }
        if _sends_temperature(agent, model):
            request["temperature"] = config.model_temperature
        # One short line gains little from long thinking, and the person is waiting for it.
        merge_reasoning_kwargs(request, config.provider, "low")
        return _create_completion_with_reasoning_fallback(agent, request)


def _quoted(text: str, limit: int) -> str:
    """Every line behind "> ", so a record never reads as the fast model's own words."""
    return "\n".join(f"> {line}" for line in truncate_middle(text.strip(), limit).splitlines())


def _render_step(step: AsideStep, fresh: bool, limit: int) -> str:
    mark = "NEW since you last spoke" if fresh else "already behind you: you spoke after it"
    parts = [f"=== step {step.number} ({mark}) ==="]
    if step.thinking.strip():
        parts.append(f"thinking recorded before this step's calls ran, a plan that the results may prove wrong:\n"
                     f"{_quoted(step.thinking, limit)}")
    if step.text.strip():
        parts.append(f"said to the person in this step:\n{_quoted(step.text, limit)}")
    for call in step.calls:
        parts.append(_render_call(call, limit))
    parts.append(f"=== end of step {step.number} ===")
    return "\n".join(parts)


def _render_call(call: AsideCall, limit: int) -> str:
    arguments = json.dumps(redact_value(call.arguments), ensure_ascii=False, default=str)
    text = f"call: {call.label} [{call.name}] {truncate_middle(arguments, limit)}"
    if not call.output.strip():
        return f"{text}\nresult: (empty)"
    return f"{text}\nresult:\n{_quoted(call.output, limit)}"
