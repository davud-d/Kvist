# -*- coding: utf-8 -*-
"""Training-data record of a run: every model call as sent and received, and what its calls returned.

The session owns an append-only exchange log. Setting ``KVIST_TRAJECTORY_DIR=<dir>``
also writes training data, one JSON-lines file per run,
``<dir>/<session folder>/<run_id>.jsonl``; a resumed run appends to its own file.
The session folder is ``<workspace hash>-<session name>``: session names repeat
across workspaces. ``/rate`` moves a session's folder into ``good/`` or ``bad/``
(``rate_session``). Record types:

``run_start``  the run's goal, provider, model, role and effort.
``message``    one distinct chat message (or tool list), stored once under ``id``.
``call``       one model call that got an answer: ``kind`` ("step", "report", ...),
               ``protocol`` ("native" or "text"), the ids of the messages and tools
               exactly as sent, and the response: content, reasoning, tool calls.
``request``    an attempted model request with its options and references to the input.
``request_error``  an error from submitting a request.
``execution``  the full feedback received from one tool.
``results``    the calls of one response with their arguments and the result text
               the model was given back for each.
``run_end``    how the run ended and its final message.

Why messages are stored by id: a native-tools step sends the whole conversation
again and a text step sends the same system prompt again, so writing each prompt
in full would make a run's file grow with the square of its steps. Every id is a
hash of the message, so the exact prompt of any call is rebuilt by looking up its ids.

Why everything passes through ``redact_value``: the files are made to leave the
machine (a rented GPU, a dataset), and a prompt can hold a key the model read.

A failing disk costs the run its record, never the run: the first failure is said
once in debug output and the rest of the run records nothing.

Flushing to disk is deferred, not skipped. The session's exchange log is flushed with the next durable
session document (its checkpoint and history entries point into the log, so they never outrun it); the
training-data file is flushed when the run ends. Each used to be flushed after every record, a dozen
flushes per step, which is most of a step on a spinning disk. A killed process loses nothing either way:
the written bytes are in the operating system's cache.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kernel.sandbox.redaction import redact_text, redact_value
from kernel.session.agent_logging import get_exchange_path, log_barrier, session_root
from kernel.session.durable_json import JsonStorageError, SyncBarrier, append_private_bytes, read_private_range

TRAJECTORY_DIR_ENV = "KVIST_TRAJECTORY_DIR"


def trajectory_dir() -> Path | None:
    raw = os.environ.get(TRAJECTORY_DIR_ENV, "").strip()
    return Path(raw).expanduser().resolve() if raw else None


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def message_id(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()[:20]


_INTERNED_MAX_CHARS = 16_000_000


class Interned:
    """Redacted messages and their ids by a hash of the message, the oldest forgotten past a size."""

    def __init__(self) -> None:
        self._found: dict[bytes, tuple[str, Any, int]] = {}
        self._chars = 0
        self._lock = threading.Lock()

    def get(self, raw: bytes) -> tuple[str, Any] | None:
        found = self._found.get(raw)
        return None if found is None else (found[0], found[1])

    def put(self, raw: bytes, key: str, safe: Any, size: int) -> None:
        with self._lock:
            if raw in self._found:
                return
            self._found[raw] = (key, safe, size)
            self._chars += size
            while self._chars > _INTERNED_MAX_CHARS and len(self._found) > 1:
                oldest = next(iter(self._found))
                self._chars -= self._found.pop(oldest)[2]


@dataclass(slots=True)
class Trajectory:
    run_id: str
    path: Path
    root: Path
    known: set[str] = field(default_factory=set)
    failed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    # What each value already interned became (its id and its redacted form), by a hash of the value as
    # given. A native step sends the whole conversation again, and redacting all of it on every step cost
    # ~0.1 s per 800k characters; hashing it unredacted costs a tenth of that. The two files of a run
    # and the runs of a session share it: one message is redacted once, not once per file per run.
    interned: Interned = field(default_factory=lambda: Interned())

    def write(self, records: list[dict[str, Any]], barrier: SyncBarrier) -> list[int]:
        """Append interned inputs and the event under the same lock and locate the event for replay."""
        lines = [(json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8") for record in records]
        if records[-1]["type"] in {"call", "execution", "results", "request_error"}:
            barrier.note(self.path, self.root)
        end = append_private_bytes(self.path, b"".join(lines), boundary=self.root)
        return [end - len(lines[-1]), len(lines[-1])]

    def intern(self, value: Any, records: list[dict[str, Any]]) -> str:
        """The id of ``value``, adding its ``message`` record the first time it is seen."""
        canonical = _canonical(value)
        raw = hashlib.sha256(canonical.encode("utf-8")).digest()
        found = self.interned.get(raw)
        if found is None:
            safe = redact_value(value)
            found = (message_id(safe), safe)
            self.interned.put(raw, found[0], safe, len(canonical))
        key, safe = found
        if key not in self.known:
            self.known.add(key)
            records.append({"type": "message", "id": key, "message": safe})
        return key


LABELS = ("good", "bad")


def session_folder(agent: Any) -> str:
    workspace = str(Path(agent.executor.workspace).resolve())
    digest = hashlib.sha256(workspace.encode("utf-8")).hexdigest()[:8]
    return f"{digest}-{getattr(agent, 'current_session', 'default')}"


def _recorder(agent: Any) -> Trajectory | None:
    root = trajectory_dir()
    run_id = getattr(agent, "_run_id", None)
    if root is None or not run_id:
        return None
    current = getattr(agent, "_trajectory", None)
    if current is not None and current.run_id == run_id:
        return current
    folder = root / session_folder(agent)
    path = folder / f"{run_id}.jsonl"
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as error:
        agent._ui.debug_print(f"[trajectory] not recorded: {redact_text(str(error))}")
        agent._trajectory = Trajectory(run_id, path, root, failed=True)
        return None
    agent._trajectory = Trajectory(run_id, path, root, interned=_agent_interned(agent))
    return agent._trajectory


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _agent_interned(agent: Any) -> Interned:
    interned = getattr(agent, "_interned", None)
    if interned is None:
        interned = agent._interned = Interned()
    return interned


def _dataset_barrier(agent: Any) -> SyncBarrier:
    barrier = getattr(agent, "_dataset_barrier", None)
    if barrier is None:
        barrier = agent._dataset_barrier = SyncBarrier()
    return barrier


def _append(agent: Any, build: Any) -> None:
    run_id = getattr(agent, "_run_id", None)
    if not run_id:
        return
    local = getattr(agent, "_exchange_log", None)
    path = get_exchange_path(agent, agent.current_session)
    if local is None or local.run_id != run_id or local.path != path:
        local = agent._exchange_log = Trajectory(run_id, path, session_root(agent), interned=_agent_interned(agent))
    dataset_barrier = _dataset_barrier(agent)
    for recorder in (local, _recorder(agent)):
        if recorder is None:
            continue
        with recorder.lock:
            if recorder.failed:
                continue
            records = build(recorder)
            event = records[-1]
            event["run_id"] = run_id
            try:
                location = recorder.write(records, log_barrier(agent) if recorder is local else dataset_barrier)
            except (JsonStorageError, OSError) as error:
                recorder.failed = True
                agent._ui.debug_print(f"[trajectory] recording stopped for this run: {redact_text(str(error))}")
                continue
            if recorder is local and event["type"] in {"call", "execution", "results"}:
                agent._state.exchange_records.append(location)


def exchange_context(agent: Any, entry: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Replay this turn's new evidence without nesting prior request prompts inside each other."""
    locations = entry.get("exchange_records")
    if not locations:
        return None
    context = []
    pending = {}
    try:
        path = get_exchange_path(agent, agent.current_session)
        for offset, length in locations:
            if type(offset) is not int or type(length) is not int:
                return None
            raw = read_private_range(path, boundary=session_root(agent), offset=offset, length=length)
            if raw is None:
                return None
            event = json.loads(raw)
            if event["run_id"] != entry.get("exchange_run_id"):
                return None
            if event["type"] == "execution":
                pending[event["command"]["call_id"]] = event
            elif event["type"] == "results":
                context.extend(event["calls"])
                for call in event["calls"]:
                    pending.pop(call["call_id"], None)
            elif event["type"] == "call":
                response = event["response"]
                # Signed thinking belongs to its originating provider. The archive preserves it.
                visible = {key: response[key] for key in ("content", "tool_calls", "text_after_calls") if response.get(key)}
                if response.get("interrupted"):
                    visible["interrupted"] = True
                if visible and visible != {"content": entry.get("result")}:
                    context.append({"assistant": visible})
    except (JsonStorageError, OSError, KeyError, ValueError, TypeError) as error:
        agent._ui.debug_print(f"[session exchanges] using saved action history: {redact_text(str(error))}")
        return None
    context.extend({"command": event["command"], "feedback": event["feedback"]} for event in pending.values())
    return context


def note_run_start(agent: Any, user_goal: str, start_step: int) -> None:
    config = agent.config
    state = agent._state
    record = {
        "type": "run_start",
        "ts": _now(),
        "run_id": agent._run_id,
        "session": getattr(agent, "current_session", "default"),
        "start_step": start_step,
        "provider": config.provider,
        "model": str(getattr(state, "selected_action_model", "") or ""),
        "role": state.current_agent_role,
        "reasoning_effort": config.reasoning_effort,
        "response_language": state.response_language,
        "goal": redact_text(user_goal),
    }
    _append(agent, lambda _trajectory: [record])


def note_request(agent: Any, request: dict[str, Any]) -> str:
    """Record the model input before a transport failure or cancellation can lose it.

    Returns the record's ``id``, which the ``usage`` record of the answer repeats: requests of the
    step loop and of side calls (the permission classifier, memory) overlap in time.
    """
    request_id = uuid.uuid4().hex[:12]

    def build(recorder: Trajectory) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        messages = [recorder.intern(message, records) for message in request["messages"]]
        tools = recorder.intern(request["tools"], records) if "tools" in request else None
        options = {k: v for k, v in request.items() if k not in {"messages", "tools", "extra_headers"}}
        records.append({"type": "request", "ts": _now(), "id": request_id, "provider": agent.config.provider,
                        "messages": messages, "tools": tools, "options": redact_value(options)})
        return records

    _append(agent, build)
    return request_id


def note_usage(agent: Any, request_id: str, model: str, usage: dict[str, Any], seconds: float) -> None:
    """What the provider counted for one answered request, whichever part of Kvist sent it.

    A ``call`` record exists only for the calls that report themselves; the side calls do not,
    and their tokens are billed all the same.
    """
    record = {"type": "usage", "ts": _now(), "request": request_id, "provider": agent.config.provider,
              "model": model, "usage": usage, "seconds": round(seconds, 3)}
    _append(agent, lambda _recorder: [record])


def note_request_error(agent: Any, model: str, error: Exception) -> None:
    record = {"type": "request_error", "ts": _now(), "model": model,
              "error": redact_text(str(error)), "error_type": type(error).__name__}
    _append(agent, lambda _recorder: [record])


def note_call(
    agent: Any,
    *,
    kind: str,
    protocol: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    response: dict[str, Any],
    usage: dict[str, Any],
    seconds: float,
) -> None:
    """One model call that came back with an answer."""

    def build(trajectory: Trajectory) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        ids = [trajectory.intern(message, records) for message in messages]
        tools_id = trajectory.intern(tools, records) if tools else None
        records.append(
            {
                "type": "call",
                "ts": _now(),
                "provider": agent.config.provider,
                "step": getattr(agent, "_current_step", 0),
                "kind": kind,
                "protocol": protocol,
                "model": model,
                "messages": ids,
                "tools": tools_id,
                "response": redact_value(response),
                "usage": usage,
                "seconds": round(seconds, 3),
            }
        )
        return records

    _append(agent, build)


def note_execution(agent: Any, execution: dict[str, Any]) -> None:
    """The full executor feedback, before rendering the result for the model."""
    _append(agent, lambda _recorder: [{"type": "execution", **redact_value(execution)}])


def note_results(agent: Any, step: int, calls: list[dict[str, Any]]) -> None:
    """The calls of one response, each with the result text the model was given back."""
    record = {"type": "results", "ts": _now(), "step": step, "calls": redact_value(calls)}
    _append(agent, lambda _trajectory: [record])


def note_run_end(agent: Any, *, outcome: str, final_message: str, steps: int) -> None:
    state = agent._state
    record = {
        "type": "run_end",
        "ts": _now(),
        "outcome": outcome,
        "final_message": redact_text(final_message),
        "steps": steps,
        "files_changed": sorted(str(path) for path in state.files_changed),
        "finished_incomplete": bool(state.finished_incomplete),
    }
    _append(agent, lambda _trajectory: [record])
    try:
        _dataset_barrier(agent).flush()
    except JsonStorageError as error:
        agent._ui.debug_print(f"[trajectory] not flushed to disk: {redact_text(str(error))}")


def _session_places(root: Path, folder: str) -> list[tuple[str, Path]]:
    """(label, folder) for each place a session's runs can be: not rated yet, good, bad."""
    return [("", root / folder), *((label, root / label / folder) for label in LABELS)]


def session_label(agent: Any) -> tuple[str | None, int]:
    """The session's label ("" when not rated yet, None when nothing is recorded) and its number of runs.

    A session rated earlier and continued since has runs in two places; the newer, unrated ones decide nothing,
    so the label is the one its rated runs carry.
    """
    root = trajectory_dir()
    if root is None:
        return None, 0
    found: dict[str, int] = {}
    for label, place in _session_places(root, session_folder(agent)):
        count = len(list(place.glob("*.jsonl"))) if place.is_dir() else 0
        if count:
            found[label] = count
    if not found:
        return None, 0
    rated = [label for label in LABELS if label in found]
    return (rated[0] if rated else ""), sum(found.values())


def rate_session(agent: Any, label: str) -> Path:
    """Move every run of the agent's session into ``<root>/<label>/<session folder>/``; returns that folder.

    A run file already there (a run resumed after an earlier rating) gets the new records appended: records
    never depend on their neighbours, and a ``message`` stored twice reads back the same.
    """
    root = trajectory_dir()
    if root is None or label not in LABELS:
        raise ValueError(f"cannot rate a session as {label!r} without {TRAJECTORY_DIR_ENV}")
    folder = session_folder(agent)
    target = root / label / folder
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    for _label, place in _session_places(root, folder):
        if place == target or not place.is_dir():
            continue
        for source in sorted(place.glob("*.jsonl")):
            _move_run(source, target / source.name, root)
        if not any(place.iterdir()):
            place.rmdir()
    # The next record of this run opens its file afresh, in the new place.
    agent._trajectory = None
    return target


def _move_run(source: Path, destination: Path, root: Path) -> None:
    if destination.exists():
        append_private_bytes(destination, source.read_bytes(), boundary=root)
        source.unlink()
    else:
        source.replace(destination)
    # The empty lock file append_private_bytes leaves beside a file; it would keep the old folder alive.
    source.with_name(f".{source.name}.lock").unlink(missing_ok=True)


def _pick(ru: bool, russian: str, english: str) -> str:
    return russian if ru else english


def rate_dialog(agent: Any, ui: Any, ru: bool) -> tuple[bool, str]:
    """``/rate``: ask whether the session is a good example and file it; ``(True, "")`` when the person left."""
    if trajectory_dir() is None:
        return False, _pick(
            ru,
            f"Запись траекторий выключена. Задай {TRAJECTORY_DIR_ENV}=<папка> до запуска Kvist.",
            f"Trajectory recording is off. Set {TRAJECTORY_DIR_ENV}=<folder> before starting Kvist.",
        )
    current, runs = session_label(agent)
    if current is None:
        return False, _pick(ru, "В этой сессии ещё ничего не записано.", "Nothing is recorded in this session yet.")
    state = {
        "": _pick(ru, "ещё не оценена", "not rated yet"),
        "good": _pick(ru, "сейчас: хорошая", "now: good"),
        "bad": _pick(ru, "сейчас: плохая", "now: bad"),
    }[current]
    choice = ui.choose_option(
        _pick(ru, "Оценка сессии для обучения", "Rate this session as training data"),
        [
            {"value": "good", "label": _pick(ru, "Хороший пример", "Good example"),
             "description": _pick(ru, "работа, на которой стоит учиться (good/)", "work worth learning from (good/)")},
            {"value": "bad", "label": _pick(ru, "Плохой пример", "Bad example"),
             "description": _pick(ru, "так делать не надо (bad/)", "how not to do it (bad/)")},
        ],
        current_value=current or "good",
        help_text=_pick(
            ru,
            f"Прогонов в сессии: {runs}, {state}. Выбор только переносит файлы в {trajectory_dir()}, никуда их не отправляет.",
            f"Runs in this session: {runs}, {state}. The choice only moves files within {trajectory_dir()}; nothing is sent.",
        ),
    )
    if choice not in LABELS:
        return True, ""
    try:
        target = rate_session(agent, choice)
    except (JsonStorageError, OSError) as error:
        return False, _pick(ru, "Не удалось перенести сессию: ", "Could not move the session: ") + redact_text(str(error))
    kind = {"good": _pick(ru, "хороший", "a good"), "bad": _pick(ru, "плохой", "a bad")}[choice]
    return True, _pick(ru, f"Сессия сохранена как {kind} пример: {target}", f"Session filed as {kind} example: {target}")


def read_trajectory(path: Path) -> list[dict[str, Any]]:
    """The run's calls with their prompts rebuilt in full, in order, plus its other records.

    A ``call`` comes back with ``messages`` and ``tools`` replaced by the values
    themselves; ``message`` records are folded away.
    """
    table: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record["type"] == "message":
            table[record["id"]] = record["message"]
            continue
        if record["type"] in {"request", "call"}:
            record["messages"] = [table[key] for key in record["messages"]]
            record["tools"] = table[record["tools"]] if record["tools"] else None
        out.append(record)
    return out
