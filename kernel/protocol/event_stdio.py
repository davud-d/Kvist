# -*- coding: utf-8 -*-
"""Stdio-JSON transport for an ``EventSession`` (one JSON object per line).

This proves the event protocol works across a process boundary: outbound events
are written as newline-delimited JSON to ``out_stream``; inbound input responses
are read as newline-delimited JSON from ``in_reader`` and delivered back to the
session. ``pump`` is pure and testable with in-memory streams; ``main`` wires a
real workspace agent to ``sys.stdin``/``sys.stdout``.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import queue
import sys
import threading
import uuid
from contextlib import contextmanager, redirect_stdout
from collections.abc import Callable, Iterator
from pathlib import Path
from dataclasses import dataclass, field, replace
from typing import ClassVar

from kernel.agent import model_switch, person_name
from kernel.agent.agent_state import DEFAULT_MAX_STEPS
from kernel.agent.scheduled_run import run_errand
from kernel.bestof.turns import TURN_COMMANDS, TurnResult, parse_turn_goal, run_turn, take_follow_up, turn_refusal
from kernel.session import model_choice, session_worktree
from kernel.session.agent_logging import read_session_document
from kernel.session.durable_json import JsonStorageError
from kernel.session.session_store import SessionStore
from kernel.session.session_titler import session_display_title
from kernel.protocol import leave_signals, worktree_command
from kernel.protocol.event_session import EventApprovalGate, EventSession
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.live_lane import LiveLane
from kernel.protocol.mentions import folder_choices
from kernel.protocol.side_question import CORE_MESSAGES, STOP_MESSAGE, SideQuestions, WireEvent, serve_core_message
from kernel.protocol.slash_command_table import LIVE_COMMANDS
from kernel.protocol.tool_view import frontend_stream
from kernel.sandbox.executor import SafeExecutor
from kernel.sandbox import workspace_state
from kernel.protocol.frontend_protocol import (
    CompactionContextEvent,
    FrontendChannel,
    HelloEvent,
    InputRequestEvent,
    InputResponse,
    NoticeEvent,
    SessionEvent,
    SteerEvent,
    WakeEvent,
    is_cancel_message,
    is_helper_stop_message,
    is_interrupt_message,
    is_pause_message,
    is_steer_message,
    is_undo_remembered_message,
    is_unsteer_message,
)
from kernel.sandbox.redaction import redact_text, redact_value, sanitize_display_text
from kernel.config.user_config import get_saved_provider_or_none
from kernel.config.version import kvist_version
from kernel.llm.llm_clients import preload_sdks_in_background


def _read_responses(session: EventSession, in_reader) -> None:
    try:
        for line in in_reader:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            if is_cancel_message(data):
                session.cancel()
                continue
            if is_interrupt_message(data):
                session.interrupt(unsend=data.get("unsend") is True)
                continue
            if is_pause_message(data):
                session.pause()
                continue
            if is_helper_stop_message(data):
                session.stop_helper(data["agent_id"])
                continue
            if is_undo_remembered_message(data):
                session.undo_remembered(data["line_id"])
                continue
            response = InputResponse.from_dict(data)
            session.respond(
                response.request_id,
                value=response.value,
                approved=response.approved,
                remember=response.remember,
            )
    finally:
        session.close()


@contextmanager
def _leaving_on_signals(leave: Callable[[], None]) -> Iterator[None]:
    """SIGTERM and SIGHUP call ``leave``, on a thread of its own: the one they land on may hold the locks it needs."""
    give_back = leave_signals.take(
        lambda *_: threading.Thread(target=leave, name="kvist-leave", daemon=True).start())
    try:
        yield
    finally:
        give_back()


def _stream_events(session: EventSession, out_stream) -> None:
    """Write every event of the current run to ``out_stream`` until it ends."""
    for event in session.events():
        out_stream.write(json.dumps(event.to_dict()) + "\n")
        out_stream.flush()


def _write_manifest(out_stream, agent, commands: list[str] | None = None) -> None:
    """The catalogue of roles, providers, effort levels, commands and so on, sent once after ``hello`` so
    frontends fill their pickers and their slash list from the core instead of keeping their own lists."""
    from kernel.protocol.core_manifest import build_manifest
    from kernel.protocol.frontend_protocol import ManifestEvent

    manifest = build_manifest(workspace=_workspace_of(agent), agent=agent, commands=commands or ())
    out_stream.write(json.dumps(ManifestEvent(manifest=manifest).to_dict()) + "\n")
    out_stream.flush()


def pump(
    session: EventSession,
    out_stream,
    in_reader,
    *,
    hello_event: HelloEvent | None = None,
) -> None:
    """Stream session events to ``out_stream`` while feeding it responses.

    Returns when the event stream ends (worker done + queue drained). The reader
    thread is a daemon: if it is still blocked on ``in_reader`` at that point,
    process teardown reclaims it.
    """
    out_stream.write(json.dumps((hello_event or HelloEvent()).to_dict()) + "\n")
    out_stream.flush()
    _write_manifest(out_stream, session.agent)

    reader = threading.Thread(
        target=_read_responses,
        args=(session, in_reader),
        daemon=True,
    )
    reader.start()
    _stream_events(session, out_stream)


def _workspace_of(agent) -> str | None:
    executor = getattr(agent, "executor", None)
    # The project, also for a session that works in its own copy of it (``worktree`` says so).
    workspace = getattr(executor, "copy_of", None) or getattr(executor, "workspace", None)
    return str(workspace) if workspace else None


def _edit_mode_of(agent) -> str | None:
    enabled = getattr(getattr(agent, "executor", None), "write_approval_enabled", None)
    if enabled is None:
        return None
    return "manual" if enabled else "accept_edits"


def build_session_hello(
    agent,
    *,
    routed_role: str | None = None,
    approval_mode: str | None = None,
    commands: list[str] | None = None,
) -> HelloEvent:
    """One authoritative launch-time hello snapshot for every stdio entrypoint.

    Sampled from the agent BEFORE the worker starts, so ``session``/
    ``has_checkpoint`` describe the state at connection time and cannot race a
    worker that clears the checkpoint (e.g. a fast ``--resume`` run).
    """
    from kernel.llm.llm_clients import MODEL_ROLES
    config = agent.config
    return HelloEvent(
        provider=config.provider,
        models={
            role: getattr(config, f"{role}_model", "")
            for role in MODEL_ROLES
        },
        role=routed_role or "auto",
        approval_mode=approval_mode,
        session=agent.current_session,
        has_checkpoint=agent._peek_checkpoint() is not None,
        effort=getattr(config, "reasoning_effort", None),
        commands=commands,
        kvist_version=kvist_version(),
        workspace=_workspace_of(agent),
        auto_approval=getattr(agent, "auto_approval", None),
        edit_mode=_edit_mode_of(agent),
        person=person_name.current(),
        worktree=worktree_command.facts(agent),
    )


def serve_session(
    session: EventSession,
    *,
    out_stream,
    in_reader,
    goal: str | None = None,
    resume: bool | str = False,
    routed_role: str | None = None,
    approval_mode: str | None = None,
) -> None:
    """The single stdio lifecycle: snapshot hello, submit work, pump, close.

    Every stdio entrypoint (the CLI ``launch`` and the builtin frontend
    ``serve_stdio``) routes through here so hello/session semantics can never
    diverge between them. ``goal is None`` reads the goal from ``in_reader``;
    ``resume=True`` continues the active checkpoint instead.
    """
    if isinstance(resume, str):
        session.agent.select_resume_session(resume)
    hello = build_session_hello(
        session.agent,
        routed_role=routed_role,
        approval_mode=approval_mode,
    )
    if resume:
        session.submit_resume()
    elif goal is None:
        first_line = in_reader.readline()
        session.submit(first_line.strip(), routed_role=routed_role)
    else:
        session.submit(goal, routed_role=routed_role)

    def leave() -> None:
        session.abandon_turn()
        session.close()

    try:
        with _leaving_on_signals(leave):
            pump(session, out_stream, in_reader, hello_event=hello)
            # The answer is out, and the frontend need not wait for what is still being noted.
            out_stream.write(json.dumps({"type": "turn_end"}) + "\n")
            out_stream.flush()
            # Test doubles do not listen.
            finish_listening = getattr(session.agent, "finish_listening", None)
            if finish_listening is not None:
                # On the session's thread, so that each thing noted is told when it comes and not after the last one.
                session.submit_call(finish_listening)
                _stream_events(session, out_stream)
    finally:
        # The turn is over, unless the frontend broke off and there is nowhere to write to.
        leave()


def serve_stdio(session: EventSession) -> None:
    """Serve an already-built session over real stdio (goal = first stdin line)."""
    serve_session(session, out_stream=sys.stdout, in_reader=sys.stdin)


@dataclass(slots=True)
class CommandResult:
    """What a command handler reports; ``effects`` says what changed."""

    ok: bool
    message: str
    effects: dict = field(default_factory=dict)


@dataclass(slots=True)
class CommandContext:
    """Everything a command handler may touch, bound to one stdio process.

    ``rebuild`` builds a fresh agent for the same executor and UI (a provider or
    model switch); the handler adopts it with ``session.replace_agent``.
    ``routed_role`` is the role every following goal is submitted with, so a
    handler can change it for the rest of the process.
    """

    session: EventSession
    ui: EventStreamUI | None
    rebuild: Callable[..., tuple] | None
    routed_role: str | None
    args: list[str] = field(default_factory=list)
    # A turn is running beside this command: change what it uses in place, never rebuild its agent.
    live: bool = False


CommandHandler = Callable[[CommandContext], CommandResult]


@dataclass(slots=True)
class CommandResultEvent:
    name: str
    ok: bool
    message: str
    effects: dict
    type: ClassVar[str] = "command_result"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "name": self.name,
            "ok": self.ok,
            "message": redact_text(self.message),
            "effects": redact_value(self.effects),
        }


@dataclass(slots=True)
class PathsEvent:
    query: str
    items: list[str]
    type: ClassVar[str] = "paths"

    def to_dict(self) -> dict:
        return {"type": self.type, "query": self.query, "items": self.items}


def _compaction_context_event(session: EventSession, data: dict) -> CompactionContextEvent:
    """One page of what the context held after a compaction of this session; a bad id or offset is answered, not run."""
    from kernel.agent.compaction_events import read_context

    page = read_context(session.agent, data.get("id"), data.get("offset", 0))
    return CompactionContextEvent(id=data["id"] if isinstance(data.get("id"), str) else "", **page)


def _paths_event(session: EventSession, folder: str) -> PathsEvent:
    return PathsEvent(folder, folder_choices(Path(session.agent.executor.workspace), folder))


@dataclass(slots=True)
class _Command:
    name: str
    args: list[str]


def _rejected(name: str, message: str) -> CommandResultEvent:
    return CommandResultEvent(name, False, message, {})


# Sentinel the reader pushes onto the goal queue so the multi-turn loop wakes up
# and exits when stdin reaches EOF (the process's normal termination signal).
_STDIN_EOF = object()

# Queued by the reader for a `resume` command: unlike a wizard it is a turn of
# the agent, so the loop runs it with `submit_resume` instead of `submit_call`.
_RESUME = object()

# Queued when helpers or jobs an answered turn left running end: the loop runs
# `agent.wake` as a turn of its own, announced with a `wake` event.
_WAKE = object()
# Nothing to do but write what was queued between turns: the loop does that after every item.
_FLUSH = object()
# How often an idle loop with wake-ups on forwards events queued between turns.
_IDLE_POLL_SECONDS = 0.1


class _Gate:
    """Whether the serving loop is occupied, decided under one lock.

    The reader sets ``busy`` when it queues a goal or command and the loop
    clears it once that work (and every refusal that raced its end) is written.
    ``turn``: what occupies it is a turn of the agent, so ``run_live`` may serve
    some commands beside it. ``closing``: its last event is going out, so a
    command that answers that event waits its turn instead of being refused.
    ``left``: the frontend is gone.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.busy = False
        self.turn = False
        self.closing = False
        self.left = False
        # Starts a command on the side lane; False when it is not one for a running turn.
        self.run_live: Callable[[_Command], bool] | None = None
        # What answers /btw; None where the command is not served.
        self.side: SideQuestions | None = None


def _read_multi(
    session: EventSession,
    in_reader,
    goal_queue: queue.Queue,
    gate: _Gate | None = None,
) -> None:
    """One long-lived reader for the whole multi-turn process.

    Unlike ``_read_responses`` (single turn, control messages only) this reader
    lives across every turn and classifies each stdin line into one of four:
    a cancel control message, an ``InputResponse`` for the active run, a
    ``command`` message, or — for any text line — the next turn's goal, handed
    to the loop via ``goal_queue``. A line that is a JSON object but none of
    the messages (a typo of ``cancel``, a ``goal`` without text) is refused
    with a ``command_result``; JSON that is not an object stays a text goal. On EOF it stops the turn that runs,
    closes the session (unblocking any pending input request) and releases the loop.
    """
    gate = gate if gate is not None else _Gate()
    try:
        for line in in_reader:
            stripped = line.strip()
            if not stripped:
                continue
            data = None
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                data = parsed
            if data is not None and is_cancel_message(data):
                session.cancel()
                continue
            if data is not None and is_interrupt_message(data):
                session.interrupt(unsend=data.get("unsend") is True)
                continue
            if data is not None and is_steer_message(data):
                _steer(session, data, goal_queue, gate)
                continue
            if data is not None and is_unsteer_message(data):
                if session.unsteer(data["id"]):
                    _refuse(session, goal_queue, gate, SteerEvent(data["id"], "returned"))
                continue
            if data is not None and is_pause_message(data):
                session.pause()
                continue
            if data is not None and is_helper_stop_message(data):
                session.stop_helper(data["agent_id"])
                continue
            if data is not None and is_undo_remembered_message(data):
                session.undo_remembered(data["line_id"])
                continue
            if data is not None and data.get("type") in CORE_MESSAGES:
                serve_core_message(session.agent, data)
                with gate.lock:
                    if not gate.busy:
                        goal_queue.put(_FLUSH)
                continue
            if data is not None and data.get("type") == STOP_MESSAGE:
                if gate.side is not None:
                    gate.side.stop(str(data.get("btw_id")))
                continue
            if data is not None and "request_id" in data:
                response = InputResponse.from_dict(data)
                session.respond(
                    response.request_id,
                    value=response.value,
                    approved=response.approved,
                    remember=response.remember,
                )
                continue
            if data is not None and data.get("type") == "command":
                _queue_command(session, data, goal_queue, gate)
                continue
            if data is not None and data.get("type") == "paths" and isinstance(data.get("query"), str):
                _refuse(session, goal_queue, gate, _paths_event(session, data["query"]))
                continue
            if data is not None and data.get("type") == "compaction_context":
                _refuse(session, goal_queue, gate, _compaction_context_event(session, data))
                continue
            if data is not None and data.get("type") == "takeover":
                # Meant for the ssh daemon's lease; a local core has no other frontend to take over from.
                continue
            if data is not None:
                if not (data.get("type") == "goal" and isinstance(data.get("text"), str)):
                    _refuse(session, goal_queue, gate, _unknown_message(data))
                    continue
                stripped = data["text"].strip()
                if not stripped:
                    continue
            turn = parse_turn_goal(stripped)
            if turn is not None:
                _queue_turn_goal(session, turn, goal_queue, gate)
                continue
            with gate.lock:
                _queue_turn(session, goal_queue, gate, stripped)
    finally:
        if os.getenv("KVIST_CLOUD_WORKSPACE") == "1":
            # The runner ends the input when nothing more will be said, reads on, and sends `cancel` when it means a stop.
            try:
                session.close()
            finally:
                goal_queue.put(_STDIN_EOF)
        else:
            _leave(session, goal_queue, gate)


def _leave(session: EventSession, goal_queue: queue.Queue, gate: _Gate) -> None:
    """The frontend is gone, as the end of the input or a signal says: the turn stops and the loop is released."""
    with gate.lock:
        if gate.left:
            return
        gate.left = True
        session.abandon_turn()
    try:
        session.close()
    finally:
        goal_queue.put(_STDIN_EOF)


def _queue_turn(session: EventSession, goal_queue: queue.Queue, gate: _Gate, item: object) -> None:
    """Hand the loop a turn of the agent; the caller holds ``gate.lock``."""
    if not gate.busy:
        session.expect_turn()
        gate.turn = True
    gate.busy = True
    goal_queue.put(item)


def _take_turn(session: EventSession, gate: _Gate) -> None:
    """The loop starts a turn of the person: a stop from now on is for it, and so is a frontend that has gone."""
    with gate.lock:
        session.expect_turn()
        gate.turn = True
        if gate.left:
            session.abandon_turn()


def _unknown_message(data: dict) -> CommandResultEvent:
    """The answer to a JSON object that is no message of the protocol, so a typo never becomes a paid goal."""
    kind = data.get("type")
    label = f"type {kind!r}" if isinstance(kind, str) else "no type"
    return _rejected(
        "",
        f"Unknown message ({label}); nothing was run. Send {{\"type\": \"goal\", \"text\": ...}} for a task. / "
        f"Неизвестное сообщение ({label}); ничего не запущено. Задачу шлют как {{\"type\": \"goal\", \"text\": ...}}.",
    )


def _refuse(
    session: EventSession,
    goal_queue: queue.Queue,
    gate: _Gate,
    event: CommandResultEvent | WireEvent,
) -> None:
    """Answer a command that will not run, or one served beside the loop.

    Mid-turn the running stream carries the answer out at once; when idle the
    loop is parked on the queue and nothing drains the channel, so the answer
    goes through the queue instead.
    """
    with gate.lock:
        if gate.busy:
            session.emit(event)
        else:
            goal_queue.put(event)


def _steer(session: EventSession, data: dict, goal_queue: queue.Queue, gate: _Gate) -> None:
    """Words for the running turn: its run takes them before its next request, or they come back."""
    with gate.lock:
        if gate.turn and session.steer(data["id"], data["text"]):
            return
    _refuse(session, goal_queue, gate, SteerEvent(data["id"], "returned"))


def _queue_turn_goal(
    session: EventSession,
    turn: tuple[str, str],
    goal_queue: queue.Queue,
    gate: _Gate,
) -> None:
    """A goal line that is a turn command (``/council …``): queued like a goal, run like the command."""
    name, question = turn
    refusal = turn_refusal(name, question)
    if refusal is not None:
        _refuse(session, goal_queue, gate, _rejected(name, refusal))
        return
    with gate.lock:
        _queue_turn(session, goal_queue, gate, _Command(name, [question]))


def _queue_command(
    session: EventSession,
    data: dict,
    goal_queue: queue.Queue,
    gate: _Gate,
) -> None:
    name = data.get("name")
    args = data.get("args", [])
    if not isinstance(name, str) or not name.strip():
        _refuse(session, goal_queue, gate, _rejected("", "Command needs a name."))
        return
    name = name.strip().lstrip("/").casefold()
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        _refuse(
            session,
            goal_queue,
            gate,
            _rejected(name, "Command args must be a list of strings."),
        )
        return
    if name == "btw" and gate.side is not None:
        gate.side.ask(" ".join(args).strip())
        return
    refusal = turn_refusal(name, " ".join(args).strip()) if name in TURN_COMMANDS else None
    if refusal is not None:
        _refuse(session, goal_queue, gate, _rejected(name, refusal))
        return
    with gate.lock:
        if gate.busy and name == "compact" and session.agent.request_compaction() == "queued":
            # Not a second job: the running turn does it before its next request (the queued event says so).
            session.emit(CommandResultEvent(name, True, "Queued: it runs before the next model request. / "
                                            "В очереди: это произойдёт перед следующим запросом к модели.",
                                            {"queued": True}))
            return
        if gate.turn and gate.run_live is not None and gate.run_live(_Command(name, args)):
            return
        if gate.busy and not gate.closing:
            session.emit(
                _rejected(
                    name,
                    "A turn or another command is running; wait for it to finish.",
                )
            )
            return
        if name == "resume" or name in TURN_COMMANDS or _is_errand(name):
            _queue_turn(session, goal_queue, gate, _RESUME if name == "resume" else _Command(name, args))
            return
        gate.busy = True
        goal_queue.put(_Command(name, args))


def _live_runner(
    context: CommandContext, commands: dict[str, CommandHandler], lane: LiveLane
) -> Callable[[_Command], bool]:
    """What serves a command beside a running turn: its dialogs and its ``command_result`` join the turn's stream."""

    def run(command: _Command) -> bool:
        handler = commands.get(command.name)
        if handler is None or command.name not in LIVE_COMMANDS:
            return False

        def job() -> None:
            result = _guarded(handler, replace(context, args=command.args, live=True))
            context.session.emit(CommandResultEvent(command.name, result.ok, result.message, result.effects))

        lane.submit(job)
        return True

    return run


def _end_turn(gate: _Gate, out_stream) -> None:
    with gate.lock:
        gate.closing = True
    out_stream.write(json.dumps({"type": "turn_end"}) + "\n")
    out_stream.flush()


def _run_command(
    session: EventSession,
    command: _Command,
    handlers: dict[str, CommandHandler],
    context: CommandContext,
    gate: _Gate,
    out_stream,
) -> None:
    """Serve one command: its dialogs stream as events, then ``command_result``."""
    handler = handlers.get(command.name)
    if handler is None:
        result = CommandResult(
            False,
            f"Unknown command: {command.name}",
        )
    else:
        context.args = command.args
        session.submit_call(lambda: _guarded(handler, context))
        _stream_events(session, out_stream)
        result = session.result
    with gate.lock:
        gate.closing = True
    _write_event(
        CommandResultEvent(command.name, result.ok, result.message, result.effects),
        out_stream,
    )
    if result.ok and result.effects.keys() & {"connected_services", "commands_changed"}:
        _write_manifest(out_stream, session.agent, commands=sorted(handlers))


def _run_turn_command(session: EventSession, command: _Command, gate: _Gate, out_stream) -> None:
    """Serve a command that is a turn (``/council``): its events, ``turn_end``, then ``command_result``.

    ``turn_end`` comes first because that is what ends a turn for a frontend; the ``command_result`` after it is
    for the ones that wait for the outcome of a command.
    """
    agent = session.agent
    question = " ".join(command.args).strip()
    session.submit_call(lambda: run_turn(agent, command.name, question), turn=True)
    _stream_events(session, out_stream)
    _end_turn(gate, out_stream)
    result = session.result
    if isinstance(result, TurnResult):
        event = CommandResultEvent(command.name, result.ok, result.message, result.effects)
    else:
        # The worker raised; its error event is already in the stream.
        detail = str(session.error).strip() or type(session.error).__name__
        event = _rejected(command.name, f"Command failed: {detail}")
    _write_event(event, out_stream)


def _is_errand(name: str) -> bool:
    """``scheduled-run <id>``: the cloud's server starts Kvist with it when a schedule is due (cloud_schedules)."""
    return name == "scheduled-run" and os.getenv("KVIST_CLOUD_WORKSPACE") == "1"


def _run_errand(session: EventSession, command: _Command, gate: _Gate, out_stream) -> None:
    """A schedule's run as an ordinary turn: nobody typed the command, so nobody waits for a ``command_result``."""
    schedule_id = " ".join(command.args).strip()
    session.submit_call(lambda: run_errand(session.agent, schedule_id), turn=True)
    _stream_events(session, out_stream)
    _end_turn(gate, out_stream)


def _resumable_session(agent) -> str | None:
    """The session whose checkpoint ``resume`` would continue, if any."""
    if agent._peek_checkpoint() is not None:
        return agent.current_session
    return agent._find_resumable_session()


def _run_resume(session: EventSession, gate: _Gate, out_stream) -> None:
    """Continue an interrupted run as an ordinary turn (events, then turn_end).

    From a session end_session closed the core answers the resume itself with
    its closed-session reply, whatever checkpoints exist elsewhere.
    """
    if not session.agent.is_session_closed() and not _announce_resume(session, out_stream):
        # It was queued as a turn, and none begins.
        session.agent.control.settle()
        return
    session.submit_resume()
    _stream_events(session, out_stream)
    _end_turn(gate, out_stream)


def _announce_resume(session: EventSession, out_stream) -> bool:
    """Name the session the resume continues in; False (and a refusal) when there is none."""
    try:
        holder = _resumable_session(session.agent)
        document = session.agent._read_session_document(holder) if holder is not None else {}
    except JsonStorageError as exc:
        detail = str(exc).strip() or type(exc).__name__
        _write_event(
            CommandResultEvent(
                "resume",
                False,
                f"Resume failed: {detail}",
                {},
            ),
            out_stream,
        )
        return False
    if holder is None:
        _write_event(
            _rejected(
                "resume",
                "No saved checkpoint to resume.",
            ),
            out_stream,
        )
        return False
    # The run may switch sessions itself; announcing the target first lets the
    # frontend show the right conversation before the first turn event.
    session.emit(SessionEvent(holder, True, title=session_display_title(document)))
    return True


def _queue_wake(goal_queue: queue.Queue, gate: _Gate) -> None:
    """Called from a job's or helper's thread: start a wake-up turn unless the loop is busy.

    A busy loop checks for the same news when its current item ends, so
    nothing that ended meanwhile is lost.
    """
    with gate.lock:
        if gate.busy:
            return
        gate.busy = True
        goal_queue.put(_WAKE)


def _run_wake(session: EventSession, gate: _Gate, out_stream) -> None:
    """Run ``agent.wake`` as a turn; nothing at all when the news was already told."""
    if not session.agent.wake_due():
        return
    with gate.lock:
        gate.turn = True
    # The `job_finished` that caused the wake-up comes before the turn it opens.
    for event in session.drain_events():
        out_stream.write(json.dumps(event.to_dict()) + "\n")
    out_stream.write(json.dumps(WakeEvent().to_dict()) + "\n")
    out_stream.flush()
    session.submit_call(session.agent.wake, turn=True)
    _stream_events(session, out_stream)
    _end_turn(gate, out_stream)


def _next_item(session: EventSession, goal_queue: queue.Queue, out_stream, wake: bool):
    """The next queued item; with wake-ups on, events queued between turns are written while waiting."""
    if not wake:
        return goal_queue.get()
    while True:
        try:
            return goal_queue.get(timeout=_IDLE_POLL_SECONDS)
        except queue.Empty:
            events = session.drain_events()
            for event in events:
                out_stream.write(json.dumps(event.to_dict()) + "\n")
            if events:
                out_stream.flush()


def _write_event(event: CommandResultEvent | PathsEvent | CompactionContextEvent | WireEvent, out_stream) -> None:
    out_stream.write(json.dumps(event.to_dict()) + "\n")
    out_stream.flush()


def _guarded(handler: CommandHandler, context: CommandContext) -> CommandResult:
    try:
        return handler(context)
    except Exception as exc:
        # A wizard failing halfway (storage, provider, network) must still end
        # in a command_result, or the frontend would wait for one forever.
        detail = str(exc).strip() or type(exc).__name__
        return CommandResult(False, f"Command failed: {detail}")


def run_command_handler(handler: CommandHandler, context: CommandContext) -> CommandResult:
    """Run one in-process slash-command handler with the stdio failure contract.

    Public so a non-stdio transport (ACP) reuses ``STDIO_COMMANDS`` unchanged
    instead of importing ``_guarded`` or copying its error handling. The
    handler's dialogs are ordinary input requests on ``context.session``'s
    channel, and the return value is the same ``CommandResult`` the stdio
    transport would have written as ``command_result``.
    """
    return _guarded(handler, context)


def _serve_items(
    context: CommandContext,
    commands: dict[str, CommandHandler],
    out_stream,
    goal_queue: queue.Queue,
    gate: _Gate,
    lane: LiveLane,
    *,
    wake: bool,
) -> None:
    """Serve what the reader queues, one item after another, until the frontend is gone."""
    session = context.session
    while True:
        item = _next_item(session, goal_queue, out_stream, wake)
        if item is _STDIN_EOF:
            # The cloud runner closes stdin on turn_end but keeps reading stdout until exit.
            if os.getenv("KVIST_CLOUD_WORKSPACE") == "1":
                session.agent.wait_for_session_title()
                session.agent.finish_listening()
                _stream_events(session, out_stream)
            return
        with gate.lock:
            gate.closing = False
        if isinstance(item, (CommandResultEvent, PathsEvent, CompactionContextEvent, WireEvent)):
            _write_event(item, out_stream)
        elif item is _FLUSH:
            pass
        elif isinstance(item, SteerEvent):
            _write_event(item, out_stream)
        elif item is _RESUME:
            _take_turn(session, gate)
            _run_resume(session, gate, out_stream)
        elif item is _WAKE:
            if not gate.left:
                _run_wake(session, gate, out_stream)
        elif isinstance(item, _Command) and _is_errand(item.name):
            _take_turn(session, gate)
            _run_errand(session, item, gate, out_stream)
        elif isinstance(item, _Command) and item.name in TURN_COMMANDS:
            _take_turn(session, gate)
            _run_turn_command(session, item, gate, out_stream)
        elif isinstance(item, _Command):
            _run_command(session, item, commands, context, gate, out_stream)
        else:
            _take_turn(session, gate)
            session.submit(item, routed_role=context.routed_role)
            _stream_events(session, out_stream)
            # A chat reply ends without `final`, so the stream alone cannot
            # tell a frontend the turn is over.
            _end_turn(gate, out_stream)
        # Before anything queued meanwhile: the person said yes to this, so it is the next turn.
        follow_up = take_follow_up(session.agent)
        if follow_up is not None and not gate.left:
            with gate.lock:
                gate.closing = False
            name, question = follow_up
            _run_turn_command(session, _Command(name, [question]), gate, out_stream)
        _finish_live(session, gate, lane, out_stream)
        with gate.lock:
            # Refusals emitted while this item ran may have missed its
            # stream; flush them before the gate reopens.
            _stream_events(session, out_stream)
            if not goal_queue.empty():
                continue
            # Work that ended while this item ran had no idle loop to wake.
            if wake and session.agent.wake_due():
                goal_queue.put(_WAKE)
            else:
                gate.busy = gate.closing = False


def _finish_live(session: EventSession, gate: _Gate, lane: LiveLane, out_stream) -> None:
    """Let the commands served beside the turn end (a picker may still be open), then keep what they changed.

    Returns with the gate closed to new ones, so nothing runs beside a command between turns, which may
    replace the agent.
    """
    while True:
        with gate.lock:
            if gate.left or not lane.busy:
                gate.turn = False
                # What the turn ended before taking; none can come after this, so the next turn never gets it.
                unheard = session.unheard()
                break
        event = session.next_event(_IDLE_POLL_SECONDS)
        if event is not None:
            _write_event(event, out_stream)
    for message_id in unheard:
        _write_event(SteerEvent(message_id, "returned"), out_stream)
    # A model picked after the turn's last request: the next turn starts on it.
    model_switch.apply_pending(session.agent)


def serve_session_multi(
    session: EventSession,
    *,
    out_stream,
    in_reader,
    routed_role: str | None = None,
    approval_mode: str | None = None,
    commands: dict[str, CommandHandler] | None = None,
    ui: EventStreamUI | None = None,
    rebuild: Callable[..., tuple] | None = None,
    resume: bool | str = False,
    wake: bool = False,
    state_announced: bool = False,
) -> None:
    """Multi-turn stdio lifecycle: one hello, one reader, one run per goal line.

    ``state_announced``: a hello already went out (the early one of ``_ask_foreign_state``), so the real session
    is told with a ``session`` event instead of a second hello.

    With ``wake`` the frontend handles turns it did not start: helpers and
    background jobs outlive a final answer, and when one ends on its own the
    core runs ``agent.wake`` as a turn (``wake`` event, its events,
    ``turn_end``). Events queued between turns are then written as they come.

    The process and its agent outlive every turn: ``hello`` is emitted once, a
    single reader thread owns stdin for the process lifetime, and each goal line
    drives one submit + event drain. Cancellation (phase 1) interrupts only the
    turn it targets; the process keeps serving. EOF on stdin, SIGTERM and SIGHUP
    stop the turn that runs, as a cancel does, and end the process.

    A ``{"type": "command", ...}`` line runs the matching entry of ``commands``
    in this same process between turns (its dialogs are ordinary input
    requests) and ends with a ``command_result`` event. The ones in
    ``LIVE_COMMANDS`` run during a turn too, on a thread of their own.

    ``serve_session`` (single turn) is untouched, so every pre-existing stdio
    frontend keeps its exact behavior.
    """
    if isinstance(resume, str):
        session.agent.select_resume_session(resume)
    served = sorted({*(commands or {}), "resume", *TURN_COMMANDS})
    hello = build_session_hello(
        session.agent,
        routed_role=routed_role,
        approval_mode=approval_mode,
        commands=served,
    )
    goal_queue: queue.Queue = queue.Queue()
    if resume:
        session.expect_turn()
        goal_queue.put(_RESUME)
    gate = _Gate()
    # This loop starts the best-of turn the person agreed to after the turn that offered it (below), so the
    # model may offer it here; a transport without that step must not.
    session.agent.bestof_follow_up = True
    # Before hello: a frontend treats it as the signal that the loop is serving,
    # and a job finishing first must still find somewhere to report itself.
    if wake:
        session.agent.wake_listener = lambda: _queue_wake(goal_queue, gate)
    if state_announced:
        announcement = SessionEvent(hello.session or "", bool(hello.has_checkpoint)).to_dict()
    else:
        announcement = hello.to_dict()
    out_stream.write(json.dumps(announcement) + "\n")
    out_stream.flush()
    _write_manifest(out_stream, session.agent, served)
    # After hello: the interface is up, and a later provider switch need not wait for an SDK.
    preload_sdks_in_background()

    context = CommandContext(session, ui, rebuild, routed_role)
    lane = LiveLane()
    gate.run_live = _live_runner(context, commands or {}, lane)
    if "btw" in (commands or {}):
        gate.side = SideQuestions(lambda: session.agent, lambda event: _refuse(session, goal_queue, gate, event))
    reader = threading.Thread(
        target=_read_multi,
        args=(session, in_reader, goal_queue, gate),
        daemon=True,
    )
    reader.start()

    try:
        with _leaving_on_signals(lambda: _leave(session, goal_queue, gate)):
            _serve_items(context, commands or {}, out_stream, goal_queue, gate, lane, wake=wake)
    finally:
        if gate.side is not None:
            gate.side.close()
        # The turn is over, unless the frontend broke off and there is nowhere to write to.
        session.abandon_turn()
        session.close()


def launch(
    workspace: str,
    goal: str,
    build_agent_fn: Callable,
    *,
    in_stream=None,
    out_stream=None,
    provider_override: str | None = None,
    models_override: dict[str, str] | None = None,
    routed_role: str | None = None,
    approval_mode: str = "ask",
    resume: bool | str = False,
) -> None:
    """Run the real Kvist core behind the stdio frontend boundary."""
    source = in_stream if in_stream is not None else sys.stdin
    # The person reads tool calls in their words, never the core's action names (docs/TOOL_VIEW.md).
    destination = frontend_stream(out_stream if out_stream is not None else sys.stdout)

    if (
        not provider_override
        and not os.getenv("AGENT_LLM_PROVIDER")
        and get_saved_provider_or_none() is None
    ):
        raise RuntimeError(
            "Kvist stdio frontend requires a pre-configured provider. "
            "Run Kvist once in an interactive terminal first."
        )

    # One goal and nobody to answer a question: a foreign .kvist refuses (or is set aside by the environment).
    workspace_state.resolve(workspace, None)
    with redirect_stdout(sys.stderr):
        channel = FrontendChannel()
        ui = EventStreamUI(channel)
        executor, _copy_gone = _executor_of(
            workspace, EventApprovalGate(channel, mode=approval_mode, workspace=workspace), None
        )
        original_stdin = sys.stdin
        try:
            with open(os.devnull, encoding="utf-8") as null_input:
                sys.stdin = null_input
                # A provider given at launch is not a new pick: it must not replace the saved one.
                agent, _config, _warnings = build_agent_fn(
                    executor,
                    max_steps=DEFAULT_MAX_STEPS,
                    persist_logs=False,
                    verbose=False,
                    provider_override=provider_override,
                    models_override=models_override,
                    ui=ui,
                    persist_selection=False,
                )
        finally:
            sys.stdin = original_stdin
        # A frontend answers this process's dialogs.
        agent.config.interactive = True
        serve_session(
            EventSession(channel, agent),
            out_stream=destination,
            in_reader=source,
            goal=None if resume else goal,
            resume=resume,
            routed_role=routed_role,
            approval_mode=approval_mode,
        )


def launch_multi(
    workspace: str,
    build_agent_fn: Callable,
    *,
    in_stream=None,
    out_stream=None,
    provider_override: str | None = None,
    models_override: dict[str, str] | None = None,
    routed_role: str | None = None,
    approval_mode: str = "ask",
    commands: dict[str, CommandHandler] | None = None,
    resume: bool | str = False,
    wake: bool = False,
    on_ready: Callable[[EventSession], None] | None = None,
    open_session: str | None = None,
) -> None:
    """Run the real Kvist core behind the multi-turn stdio frontend boundary.

    Same launch-time contract as ``launch`` (provider check, stdout redirected
    to stderr, one agent build), but the session serves an unbounded sequence of
    goals read from stdin instead of a single goal. ``commands`` are the
    in-process slash-command handlers (see ``CommandContext``). ``on_ready``
    receives the session before it starts serving (the remote daemon asks it
    which dialogs are still open). ``open_session`` names the session to work in;
    without it that is the folder's active one, which another window may move.
    """
    source = in_stream if in_stream is not None else sys.stdin
    # The person reads tool calls in their words, never the core's action names (docs/TOOL_VIEW.md).
    destination = frontend_stream(out_stream if out_stream is not None else sys.stdout)

    if (
        not provider_override
        and not os.getenv("AGENT_LLM_PROVIDER")
        and get_saved_provider_or_none() is None
    ):
        raise RuntimeError(
            "Kvist stdio frontend requires a pre-configured provider. "
            "Run Kvist once in an interactive terminal first."
        )

    # Before anything reads or writes .kvist (the executor reads its permissions as it is built).
    source, state_announced = _settle_workspace_state(
        workspace,
        source,
        destination,
        provider_override=provider_override,
        models_override=models_override,
        routed_role=routed_role,
        approval_mode=approval_mode,
        commands=sorted({*(commands or {}), "resume", *TURN_COMMANDS}),
    )
    with redirect_stdout(sys.stderr):
        channel = FrontendChannel()
        ui = EventStreamUI(channel)
        approvals = EventApprovalGate(channel, mode=approval_mode, workspace=workspace)
        executor, copy_gone = _executor_of(workspace, approvals, open_session)
        original_stdin = sys.stdin
        try:
            with open(os.devnull, encoding="utf-8") as null_input:
                sys.stdin = null_input
                # A provider given at launch is not a new pick: it must not replace the saved one.
                (agent, _config, _warnings), lost_choice = _build_in_session(
                    build_agent_fn,
                    executor,
                    open_session,
                    max_steps=DEFAULT_MAX_STEPS,
                    persist_logs=False,
                    verbose=False,
                    provider_override=provider_override,
                    models_override=models_override,
                    ui=ui,
                    end_session=True,
                    persist_selection=False,
                )
        finally:
            sys.stdin = original_stdin
        agent.config.interactive = True
        session = EventSession(channel, agent)
        if lost_choice:
            session.emit(NoticeEvent(lost_choice, "warn"))
        if copy_gone:
            session_worktree.remember(agent, None)
            session.emit(NoticeEvent(_COPY_GONE, "warn"))
        if os.getenv("KVIST_SPACE_CLIENT") == "1":
            ui.status_agent = lambda: session.agent
        if on_ready is not None:
            on_ready(session)

        def executor_now() -> SafeExecutor:
            agent = session.agent
            if session_worktree.works_in_place(agent):
                return agent.executor
            return session_worktree.open_executor(Path(workspace), approvals, {"worktree": agent.worktree})[0]

        def rebuild(provider_override=None, models_override=None, interactive=False, persist_selection=False):
            current = session.agent.config
            # Not the folder's active session: a window beside this one may have moved that marker.
            stay = {"session": session.agent.current_session, "effort": current.reasoning_effort}
            # Same stdin guard as the launch build: a credential prompt must
            # not consume the protocol lines the reader thread is waiting on.
            # ``interactive`` instead routes those prompts through the event
            # stream; the launch build never does, because no reader is
            # running yet and the request would wait forever.
            saved_stdin = sys.stdin
            try:
                with open(os.devnull, encoding="utf-8") as null_input:
                    sys.stdin = null_input
                    return build_agent_fn(
                        executor_now(),
                        max_steps=current.max_steps,
                        persist_logs=current.persist_logs,
                        verbose=current.verbose,
                        provider_override=provider_override,
                        models_override=models_override,
                        ui=ui,
                        end_session=True,
                        persist_selection=persist_selection,
                        **stay,
                        **({"interactive_ui": ui} if interactive else {}),
                    )
            finally:
                sys.stdin = saved_stdin

        serve_session_multi(
            session,
            out_stream=destination,
            in_reader=source,
            routed_role=routed_role,
            approval_mode=approval_mode,
            commands=commands,
            ui=ui,
            rebuild=rebuild,
            resume=resume,
            wake=wake,
            state_announced=state_announced,
        )


_COPY_GONE = (
    "The copy of the project this session worked in (/worktree) is no longer there; it goes on in your folder. / "
    "Копии проекта, в которой работала эта сессия (/worktree), больше нет; она продолжает в твоей папке."
)


def _executor_of(workspace: str, approvals: EventApprovalGate, name: str | None) -> tuple[SafeExecutor, bool]:
    """The executor of the session about to open: in its own copy of the project when it has one, else in the project.

    ``name`` is None for the folder's active session. The flag says that the copy it had is gone."""
    store = SessionStore(workspace)
    document = read_session_document(store, name or store.current_session)
    return session_worktree.open_executor(Path(workspace), approvals, document)


def _build_in_session(build_agent_fn: Callable, executor: SafeExecutor, name: str | None, **options):
    """Build the agent in session ``name`` with the models and the effort it keeps; returns it and a note for the person.

    What the session keeps wins over the launcher's choice, which is only the default for new sessions. When its
    provider cannot be used any more (the key or the provider is gone), the session opens with that default.
    """
    if not name:
        return build_agent_fn(executor, **options), ""
    store = SessionStore(executor.copy_of or executor.workspace)
    document = read_session_document(store, name)
    if not document:
        raise ValueError(f"Unknown session: {name!r}")
    choice = model_choice.read(document)
    if choice is None:
        return build_agent_fn(executor, session=name, **options), ""
    own = {"provider_override": choice.provider, "models_override": choice.models, "effort": choice.effort}
    try:
        return build_agent_fn(executor, session=name, **{**options, **own}), ""
    except (RuntimeError, ValueError) as error:
        reason = sanitize_display_text(str(error))
    note = (
        f"This session worked with {choice.provider}, which cannot be used now ({reason}); it goes on with the usual model. / "
        f"Эта сессия работала с {choice.provider}, сейчас это недоступно ({reason}); она продолжает на обычной модели."
    )
    return build_agent_fn(executor, session=name, **options), note


def _settle_workspace_state(
    workspace: str,
    source,
    out_stream,
    *,
    provider_override: str | None,
    models_override: dict[str, str] | None,
    routed_role: str | None,
    approval_mode: str,
    commands: list[str],
):
    """Make ``.kvist`` safe to use; returns the input to read goals from and whether a hello already went out.

    Owned and absent folders are quiet (an absent one gets an owned ``.kvist``) and the stream is untouched. A foreign
    one is asked about, unless the environment says to set it aside.
    """
    state = workspace_state.classify(workspace)
    if state != workspace_state.FOREIGN or os.environ.get(workspace_state.FOREIGN_STATE_ENV, "").strip().casefold() == "quarantine":
        workspace_state.resolve(workspace, None)
        return source, False
    if workspace_state.is_decided(workspace):
        return source, False
    return _ask_foreign_state(
        workspace, source, out_stream,
        provider_override=provider_override, models_override=models_override,
        routed_role=routed_role, approval_mode=approval_mode, commands=commands,
    ), True


def _ask_foreign_state(
    workspace: str,
    source,
    out_stream,
    *,
    provider_override: str | None,
    models_override: dict[str, str] | None,
    routed_role: str | None,
    approval_mode: str,
    commands: list[str],
):
    """Ask the person about a foreign ``.kvist`` before an agent exists; returns the input with what was read replayed.

    Three frontends wait for ``hello`` before they draw anything, so it goes first, built from the config alone and
    marked ``state_pending``. Lines that are not the answer (a goal typed early, a cancel) are kept and replayed to
    the normal reader. No timeout: only an answer decides, and the end of input leaves everything as it was.
    """
    from kernel.config.user_config import get_saved_models, get_saved_provider, get_saved_reasoning_effort

    provider = provider_override or os.getenv("AGENT_LLM_PROVIDER") or get_saved_provider()
    hello = HelloEvent(
        provider=provider,
        models=models_override or get_saved_models(provider),
        role=routed_role or "auto",
        approval_mode=approval_mode,
        session="",
        has_checkpoint=False,
        effort=get_saved_reasoning_effort(),
        commands=commands,
        kvist_version=kvist_version(),
        workspace=str(workspace),
        state_pending=True,
    )
    request_id = uuid.uuid4().hex
    question = InputRequestEvent(
        request_id=request_id,
        kind="confirm",
        title=workspace_state.QUESTION_TITLE,
        body=workspace_state.QUESTION_BODY,
        purpose="foreign_state",
    )
    for event in (hello, question):
        out_stream.write(json.dumps(event.to_dict()) + "\n")
        out_stream.flush()
    held: list[str] = []
    answer: bool | None = None
    for line in source:
        data = _json_object(line)
        if data is None or data.get("request_id") != request_id:
            held.append(line)
            continue
        if isinstance(data.get("approved"), bool):
            answer = data["approved"]
            break
    if answer is None:
        raise workspace_state.ForeignStateError(workspace_state.refusal_message(workspace))
    if answer:
        workspace_state.adopt(workspace)
    else:
        workspace_state.quarantine(workspace)
    return itertools.chain(held, source)


def _json_object(line: str) -> dict | None:
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _parse_args(argv: list[str]) -> tuple[str, str]:
    parser = argparse.ArgumentParser(description="Kvist stdio-JSON event transport")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("goal", nargs="*")
    args = parser.parse_args(argv)
    goal = " ".join(args.goal).strip()
    if not goal:
        goal = sys.stdin.readline().strip()
    return args.workspace, goal


def main() -> None:
    # Imported lazily: main.py pulls in prompt_toolkit and provider SDKs that a
    # test importing ``pump`` should not have to load.
    from kernel.main import build_agent

    workspace, goal = _parse_args(sys.argv[1:])
    launch(workspace, goal, build_agent)


if __name__ == "__main__":
    main()
