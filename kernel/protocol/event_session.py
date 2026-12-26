# -*- coding: utf-8 -*-
"""Headless event session: run a LocalAgent on a worker thread and stream events.

The agent's synchronous ``run`` blocks, so a frontend that consumes structured
events needs it driven off the calling thread. ``EventSession`` owns that worker
thread and exposes the produced events as an iterator whose end-of-stream is
"worker finished AND the channel is drained". ``EventApprovalGate`` routes the
executor's human-in-the-loop confirmations through the same channel, staying
fail-closed when the channel is closed.
"""
from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from kernel.sandbox.approvals import ApprovalTimedOut, FetchDecision, start_approval_reminder
from kernel.sandbox.terminal_rules import approval_line, is_chain, is_script
from kernel.protocol.frontend_protocol import PURPOSE_BESTOF_DECISION, ErrorEvent, FrontendChannel, InputResponse
from kernel.protocol.unified_diff import OVERWRITE_INTRO
from kernel.sandbox.redaction import shown_text


def _raise_if_timed_out(response: InputResponse) -> None:
    if response.timed_out:
        raise ApprovalTimedOut("no answer before the deadline")


class EventApprovalGate:
    """`approvals.ApprovalGate` that confirms via a `FrontendChannel` request."""

    # Each request waits on its own id, so a writing helper's thread can ask
    # while the main agent's thread asks too.
    answers_from_any_thread = True

    def __init__(self, channel: FrontendChannel, mode: str = "ask", workspace: str | Path | None = None) -> None:
        if mode not in {"ask", "deny"}:
            raise ValueError("Approval mode must be 'ask' or 'deny'.")
        self._channel = channel
        self._mode = mode
        self._workspace = Path(workspace) if workspace else None
        self._remembered: tuple[str, ...] = ()
        # Of the thread that asks: a helper's question may come between another's offer and its own.
        self._offered = threading.local()

    def offer_script_rules(self, rules: tuple[str, ...]) -> None:
        self._offered.rules = rules

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        self._remembered = ()
        offered, self._offered.rules = getattr(self._offered, "rules", ()), ()
        if self._mode == "deny":
            return False
        # Shell-join for display, operators of a chain bare as sh runs them.
        command_str = approval_line(command, folder)
        # Intrinsic DANGEROUS commands must never be saved; the remember option
        # is shown only when the pattern is eligible. A rule matches one command: a chain
        # gets none, and a script the rules of its parts, which the terminal works out.
        from kernel.sandbox.command_policy import RiskLevel, assess_command
        from kernel.sandbox.permission_policy import literal_pattern
        assessment = assess_command(command, role="coder")
        eligible = assessment.risk != RiskLevel.DANGEROUS and not is_chain(command) and not is_script(command)
        pattern = literal_pattern(command) if eligible else None
        rules = offered if is_script(command) else (pattern,) if pattern else ()
        remember_pattern = "; ".join(rules) or None

        response = self._channel.request(
            "confirm",
            "Dangerous command",
            body="",
            subject={"kind": "command", "command": shown_text(command_str), "reason": shown_text(reason)},
            remember_pattern=shown_text(remember_pattern) if remember_pattern else None,
            timeout=timeout,
        )
        _raise_if_timed_out(response)
        if response.approved is True and response.remember is True and self._workspace:
            self._remembered = rules
        return response.approved is True

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        if self._mode == "deny":
            return "deny"
        response = self._channel.request(
            "choice",
            shown_text(f"Fetch a page from {host}?"),
            body=shown_text(url),
            options=[
                {"value": "once", "label": "Yes"},
                {"value": "always", "label": shown_text(f"Always yes for {host}")},
                {"value": "deny", "label": "No"},
            ],
            timeout=timeout,
        )
        _raise_if_timed_out(response)
        if response.value in ("once", "always"):
            return response.value
        return "deny"

    def commit_remembered_rule(self) -> None:
        rules, self._remembered = self._remembered, ()
        if rules:
            self._save_allow_rules(rules)

    def waiting_confirm_command(self) -> threading.Timer | None:
        # The frontend shows the request, but a window the user is not looking at cannot say so.
        return start_approval_reminder()

    def ask_secret(self, title: str, help_text: str) -> str | None:
        """A password through the frontend's secret field; the value is never part of an event."""
        if self._mode == "deny":
            return None
        return self._channel.request("secret", shown_text(title), help_text=shown_text(help_text)).value or None

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None) -> bool:
        _ = question
        # `_remembered` is left alone: it belongs to the command approved
        # last, which may still be running while a helper asks about a file.
        if self._mode == "deny":
            return False
        # File overwrites: diff is in body, but we want it structured for the UI.
        # The diff preview starts after "overwrite <path>:\n\n" and is already unified.
        subject = None
        if "overwrite" in title.lower() and "\n\n" in body:
            parts = body.split("\n\n", 1)
            if parts[0].startswith(OVERWRITE_INTRO):
                path = parts[0].removeprefix(OVERWRITE_INTRO).rstrip(":")
                diff = parts[1] if len(parts) > 1 else ""
                subject = {"kind": "overwrite", "path": shown_text(path), "diff": shown_text(diff)}
        response = self._channel.request(
            "confirm",
            shown_text(title),
            body=shown_text(body) if not subject else "",
            subject=subject,
            remember_pattern=None,  # Overwrites and capability grants are never saved
            timeout=timeout,
        )
        _raise_if_timed_out(response)
        return response.approved is True

    def _save_allow_rules(self, rules: tuple[str, ...]) -> None:
        """Append the patterns to project allow rules."""
        if not self._workspace:
            return
        from kernel.sandbox.permission_policy import append_allow_rules
        try:
            append_allow_rules(self._workspace, rules)
        except (OSError, ValueError) as error:
            # Best-effort: the approval itself already went through.
            print(f"Failed to save allow rule: {error}", file=sys.stderr)


class EventSession:
    """Drive a LocalAgent on a worker thread and expose its events as a stream."""

    def __init__(self, channel: FrontendChannel, agent) -> None:
        self._channel = channel
        self._agent = agent
        # Read through self so a rebuilt agent (replace_agent) is the one that reports.
        channel.on_waiting = lambda waiting: self._agent.control.awaiting_input(waiting)
        self._worker: threading.Thread | None = None
        # A worker is seen only once it runs: ``close`` on another thread joins it.
        self._starting = threading.Lock()
        self._worker_done = threading.Event()
        self.result: str | None = None
        self.error: Exception | None = None

    @property
    def agent(self):
        """The wrapped LocalAgent. Read-only handle for launch-time metadata."""
        return self._agent

    def open_request_ids(self) -> list[str]:
        return self._channel.open_request_ids()

    def submit(self, user_goal: str, routed_role: str | None = None, **beside: str) -> None:
        """Start a turn; ``beside`` is what came with the message (``typed``, ``attached`` of ``LocalAgent.run``)."""
        self._start_worker(self._run, (user_goal, routed_role, beside), turn=True)

    def submit_call(self, target: Callable[[], object], *, turn: bool = False) -> None:
        """Run ``target`` on the worker thread so its dialogs can stream; ``turn``: it runs a turn of the agent.

        A command wizard blocks on input requests; running it off the caller's
        thread lets ``events()`` keep delivering those requests. The return
        value lands in ``result`` like a run's answer does.
        """
        self._start_worker(self._run_call, (target,), turn=turn)

    def expect_turn(self) -> None:
        """A turn is queued and nothing runs before it: a stop that comes first is meant for it."""
        self._agent.control.expect()

    def abandon_turn(self) -> None:
        """The frontend is gone. On its own the turn would go on with every question answered "no"."""
        self._agent.control.abandon()

    def submit_resume(self) -> None:
        """Resume the active session's checkpoint instead of running a new goal."""
        self._start_worker(self._run_resume, (), turn=True)

    def replace_agent(self, agent) -> None:
        """Adopt a rebuilt agent (provider/model switch) for the next run.

        Called from a command's own worker, so it cannot refuse while a worker
        is alive; the transport only runs commands between turns. Work the old
        agent left running is stopped, and its wake listener moves over.
        """
        previous = self._agent
        stop_listening = getattr(previous, "stop_listening", None)
        if stop_listening is not None:
            stop_listening()
        listener = getattr(previous, "wake_listener", None)
        if listener is not None:
            previous.wake_listener = None
            previous.stop_left_running()
            agent.wake_listener = listener
        old_client = getattr(previous, "client", None)
        if old_client is not getattr(agent, "client", None):
            close_idle = getattr(old_client, "close_idle_sessions", None)
            if close_idle is not None:
                close_idle()
        self._agent = agent

    def drain_events(self) -> list:
        """Events queued while no turn runs (a background job ending, a helper's approval request)."""
        return self._channel.drain()

    def next_event(self, timeout: float):
        """The next event of any source, or None when none came in ``timeout`` seconds."""
        return self._channel.get(timeout=timeout)

    def emit(self, event) -> None:
        """Queue an out-of-band event from any thread, in stream order."""
        self._channel.emit(event)

    def _start_worker(self, target, args: tuple, *, turn: bool = False) -> None:
        if self.is_running():
            raise RuntimeError("A run is already active on this session.")
        self.result = None
        self.error = None
        done = threading.Event()
        control = self._agent.control
        if turn:
            # The person sees a task from here on, and may stop it before the agent has begun it.
            control.expect()

        def work() -> None:
            try:
                target(*args)
            finally:
                control.settle()
                done.set()
                # Without it ``events`` notices the end only at its next poll, 50 ms later.
                self._channel.wake()

        worker = threading.Thread(target=work, daemon=True)
        with self._starting:
            self._worker = worker
            self._worker_done = done
            worker.start()

    def _run(self, user_goal: str, routed_role: str | None, beside: dict[str, str]) -> None:
        try:
            self.result = self._agent.run(user_goal, routed_role, **beside)
        except Exception as exc:
            # Surface the failure both to the caller (``self.error``) and to the
            # event stream, so a transport watching only events still sees it.
            self.error = exc
            self._channel.emit(ErrorEvent(str(exc)))

    def _run_call(self, target: Callable[[], object]) -> None:
        try:
            self.result = target()
        except Exception as exc:
            self.error = exc
            self._channel.emit(ErrorEvent(str(exc)))

    def _run_resume(self) -> None:
        try:
            result = self._agent.resume()
        except Exception as exc:
            self.error = exc
            self._channel.emit(ErrorEvent(str(exc)))
            return
        if result is None:
            self._channel.emit(ErrorEvent("No saved checkpoint to resume."))
            return
        self.result = result

    def events(self) -> Iterator:
        """Every event until the current run (or command) has ended, then whatever is queued."""
        while True:
            worker = self._worker
            # Checked before waiting: a run already over must not cost a poll interval.
            if worker is None or self._worker_done.is_set() or not worker.is_alive():
                break
            event = self._channel.get(timeout=0.05)
            if event is not None:
                yield event
        if worker is not None:
            # Only its own wind-down can be left; a caller may start the next worker on return.
            worker.join()
        yield from self._channel.drain()

    def respond(
        self, request_id: str, *, value=None, approved=None, remember: bool = False
    ) -> None:
        self._channel.respond(
            request_id, value=value, approved=approved, remember=remember
        )

    def cancel(self) -> None:
        """"Stop all": the active run, its helpers, calls and processes — or a paused task's leftovers.

        Delegates to the agent's transport-agnostic ``request_cancel``, then closes the best-of decision dialog if
        one is open: its turn ends on the stop and the run waits, so the question must leave the screen.
        """
        self._agent.request_cancel()
        self._close_decision_dialog()

    def pause(self) -> None:
        """Pause the active run and its helpers at their next safe point; nothing is lost."""
        self._agent.request_pause()
        self._close_decision_dialog()

    def interrupt(self, *, unsend: bool = False) -> None:
        """Esc: the active run stops now. A dialog it waits in closes unanswered, which allows nothing.

        ``unsend``: the frontend takes the message back when nothing has come of it yet (``unsent`` event).
        """
        if self._agent.request_interrupt(unsend_message=unsend):
            self._channel.close_requests("cancelled", purpose=None)

    def steer(self, message_id: str, text: str) -> bool:
        """Leave the person's words for the run that goes on; False when they need a turn of their own."""
        return self._agent.steering.offer(message_id, text)

    def unsteer(self, message_id: str) -> bool:
        return self._agent.steering.withdraw(message_id)

    def unheard(self) -> list[str]:
        """The ids of the words the ended turn did not take."""
        # Transports drive test doubles too, which hear nothing.
        steering = getattr(self._agent, "steering", None)
        return [] if steering is None else [message_id for message_id, _text in steering.take()]

    def _close_decision_dialog(self) -> None:
        # Only a stop that reached a turn closes it; the flag is what the best-of turn reads to end on the stop.
        if self._agent.control.interrupted():
            self._channel.close_requests("cancelled", purpose=PURPOSE_BESTOF_DECISION)

    def stop_helper(self, agent_id: str) -> None:
        """The person stopped one helper; a failure (unknown id) is reported as an error event."""
        try:
            self._agent.stop_helper(agent_id)
        except (ValueError, RuntimeError) as error:
            self._channel.emit(ErrorEvent(str(error)))

    def undo_remembered(self, line_id: str) -> None:
        """The person took back a line Kvist had just remembered; only storage that fails is an error."""
        try:
            self._agent.undo_remembered(line_id)
        except ValueError as error:
            self._channel.emit(ErrorEvent(str(error)))

    def close(self, timeout: float = 5.0) -> None:
        self._channel.close()
        # First, as the worker may be waiting for just that: a message still being read is left for the next start.
        stop_listening = getattr(self._agent, "stop_listening", None)
        if stop_listening is not None:
            stop_listening()
        with self._starting:
            worker = self._worker
        if worker is not None:
            worker.join(timeout=timeout)
        # The frontend is gone: everything the session's tasks own stops; a
        # checkpoint stays for the next launch. Test doubles have no shutdown.
        shutdown = getattr(self._agent, "shutdown", None)
        if shutdown is not None:
            shutdown("app_closed")

    def is_running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.is_alive()
