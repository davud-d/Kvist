# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
import functools
import io
import json
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# Externally visible actions whose effect cannot be reconciled from workspace
# state after a crash (their stdout/exit status are lost). Resume never replays
# them; it stops and reports the state as ambiguous.
_NON_RECONCILABLE_SIDE_EFFECTS = frozenset({"run_shell", "delegate_task", "generate_image"})


def _build_pending_action(self, command: AgentCommand, step: int) -> dict[str, Any] | None:
    """Build the durable pending-action record for an externally visible action.

    Reconcilable file mutations carry pre/intended digests; non-reconcilable
    side effects carry only identity. Returns ``None`` for read-only actions,
    which have no side effect worth protecting and are safe to re-issue.
    """
    common = {
        "step": step,
        "run_id": getattr(self, "_run_id", None),
        "action_id": uuid.uuid4().hex,
    }
    preview = self.executor.preview_write(command)
    if preview is not None:
        # Descriptor sufficient to deterministically replay the *logical* success
        # transition (plan progression, progress, verification re-arm) on resume
        # without re-executing the write.
        return {
            **common,
            "action_kind": "file",
            "action_type": command.action.type,
            "plan_step": command.plan_step,
            **preview,
        }
    if command.action.type in _NON_RECONCILABLE_SIDE_EFFECTS:
        return {**common, "action_kind": "side_effect", "action_type": command.action.type}
    if command.action.type == "skill_call" and not _skill_call_readonly(self, command):
        # A skill's effect (a click, a request, a started server) cannot be
        # proven after a crash either: resume reports it instead of replaying it.
        return {**common, "action_kind": "side_effect", "action_type": "skill_call",
                "skill": command.action.args.get("skill"), "tool": command.action.args.get("tool")}
    return None


def _skill_call_readonly(self, command: AgentCommand) -> bool:
    args = command.action.args
    return bool(self.skills.tool_readonly(str(args.get("skill")), str(args.get("tool"))))

from kernel.agent import btw_card, model_switch, neighbors, safety_retry, unsend
from kernel.agent.cancellable_call import call_cancellable
from kernel.context.language_policy import resolve_response_language
from kernel.protocol import mentions
from kernel.agent.call_view import add_call_view
from kernel.context.context_meter import note_pending
from kernel.protocol.action_result import build_action_result
from kernel.llm.anthropic_wire import THINKING_KEY
from kernel.llm.llm_clients import ModelRefused
from kernel.agent.agent_state import PLAN_PLANNING, RunCancelled, RunState
from kernel.sandbox.auto_approval import command_question, found_text
from kernel.sandbox.executor import UNTRUSTED_CONTENT_NOTICE, ExecutorError
from kernel.agent.call_labels import call_label
from kernel.agent.native_tools import (
    READONLY_TOOLS,
    HEARD_KEY,
    RUNTIME_KEY,
    NativeToolsRejected,
    NativeTurn,
    assistant_message,
    calls_from_turn,
    close_open_calls,
    decode_arguments,
    opening_note,
    runtime_message,
    tool_definition,
    tool_message,
    announce_tools,
    skill_tool_definition,
    tools_for_role,
)
from kernel.protocol.parser import (
    MAX_BATCH_ACTIONS,
    MAX_READ_ACTIONS,
    CommandValidationError,
    build_command,
    parse_model_response,
    plan_step_for_calls,
)
from kernel.protocol.protocol import Action, AgentCommand, ModelResponse, ToolCallRequest
from kernel.sandbox.redaction import defang_prompt_boundary_tags, quote_outside_text, redact_text, redact_value
from kernel.sandbox.terminal_rules import approval_line, split_chain
from kernel.agent import aside, image_generation, lite_mode, trajectory
from kernel.agent.feminine import feminine
from kernel.plan import end_session
from kernel.plan import plan_mode
from kernel.agent.role_router import has_change_verb, has_deferred_write_marker, has_no_write_marker, mentions_any
from kernel.agent.task_intent import asks_for_explanation, infer_task_kind, is_create_goal
from kernel.agent.background_jobs import UiJobListener
from kernel.agent.agent_tools import AGENT_TOOL_ACTIONS, memory_prompt_section, person_news, run_agent_tool
from kernel.bestof import offer as bestof_offer
from kernel.bestof.judge import JUDGE_ACTIONS, JUDGE_ROLE, run_judge_action
from kernel.plugins.resources import CleanupReport, Owner, StopOutcome
from kernel.agent.task_control import PAUSED
from kernel.session.agent_logging import get_native_path, log_barrier, mark_checkpoint_paused, session_root
from kernel.session.durable_json import JsonStorageError
from kernel.session.session_events import (
    digest_of,
    native_run_identity,
    native_was_cut,
    read_native_conversation,
    write_native_messages,
)

_READ_ONLY_ACTIONS = {
    "read_file", "read_multiple_files", "list_dir",
    "list_tree", "find_files", "search_code",
}

_WRITE_ACTIONS = {"write_file", "append_file", "replace_in_file", "delete_file", "generate_image"}
# The roles that look and never change: the reviewer of a best-of run reads the executors' work, it does not redo it.
_READ_ONLY_ROLES = frozenset({"reader", JUDGE_ROLE})
# The agent's own tools never change the workspace, except a skill tool not
# declared read-only (checked per call).
_AGENT_STATE_ACTIONS = {"skills", "memory", "sessions", "helper", "ask_user", "wait", "schedule", "feedback", "tasks"}
# Beyond the file reads, what plan mode still allows: it asks the person and
# looks things up, and never changes the workspace.
_PLANNING_EXTRA_ACTIONS = {
    "job_output", "job_stop", "git_status", "git_diff", "web_search", "fetch_url", "propose_plan", "offer_plan", "edit_plan", "cancel_plan", "refuse",
    *_AGENT_STATE_ACTIONS,
}

# Progress floor per phase the core derives from a response's calls. "done" is
# absent: 100 belongs to the terminal action, not to a phase label.
_PLAN_STEP_BANDS = {"inspect": 15, "plan": 30, "edit": 55, "verify": 85}

# Distinct actions after a hard environment denial before that denial stops
# counting as an unresolved error. It never blocks finishing: a denial must not
# push the model into working around it.
_RECOVERY_ATTEMPTS_REQUIRED = 2


def _is_hard_environment_denial(error_text: str) -> bool:
    lowered = str(error_text).casefold()
    return "hard security denial" in lowered or "hard deny" in lowered


def _hard_denial_rule_text(error_text: str) -> str:
    """The single rule sentence from a hard-denial error, without the prefix."""
    text = str(error_text).strip()
    marker = "hard security denial:"
    idx = text.casefold().find(marker)
    if idx != -1:
        text = text[idx + len(marker):].strip()
    return text.splitlines()[0].strip() if text else "environment security policy"


def _note_run_context(self, **facts: Any) -> None:
    """Forward per-step run facts to a UI that exposes the live-panel channel.

    Optional capability: UIs without ``set_run_context`` (headless, tests) are
    skipped, exactly like the ``print_usage`` usage channel.
    """
    notify = getattr(self._ui, "set_run_context", None)
    if notify is not None:
        notify(**facts)


def _emit_action_result(
    self, step: int, command: AgentCommand, feedback: dict[str, Any]
) -> None:
    """Report what an action did to UIs exposing ``print_action_result``.

    Optional capability, probed with ``getattr`` like ``print_usage``: the
    classic terminal has no such channel and is left untouched.
    """
    notify = getattr(self._ui, "print_action_result", None)
    if notify is None:
        return
    notify(
        build_action_result(
            step,
            command.action.type,
            command.action.args,
            feedback,
            call_id=command.call_id,
            batch_id=command.batch_id,
        )
    )


def _extend_step_budget(self) -> bool:
    """Ask whether to keep going past the step budget.

    Only an interactive screen can answer. Without one — headless frontends,
    run_task.py, a piped terminal — there is nobody to ask, so the budget stays
    a hard stop exactly as before.
    """
    ask = getattr(self._ui, "ask_choice", None)
    if ask is None:
        return False

    extra = self.config.max_steps
    if self._state.response_language == "ru":
        title = f"Пройдено {self._state.step_budget} шагов, задача не завершена."
        options = [("continue", f"продолжить, ещё {extra}"), ("finish", "завершить отчётом")]
    else:
        title = f"{self._state.step_budget} steps used, the task is not finished."
        options = [("continue", f"keep going, {extra} more"), ("finish", "finish with a report")]

    if ask(title, options) != "continue":
        return False
    self._state.step_budget += extra
    return True


def _run_position(self) -> dict[str, Any]:
    """Measured facts the live panel shows in place of a declared percentage.

    Consecutive failed steps and the step budget. Completion belongs to the model.
    """
    return {
        "blocker": "",
        "stall": self._state.stagnation_count,
        "stall_limit": self.config.stagnation_limit,
        "max_steps": self._state.step_budget,
    }


def _note_response_text(self, text: str) -> None:
    """Give the live panel the words of the latest response.

    They are the thinking column's fallback for providers that stream no
    reasoning. Optional channel, skipped by UIs without ``set_last_thought``.
    """
    notify = getattr(self._ui, "set_last_thought", None)
    if notify is not None:
        notify(text)


_SAFE_READ_ONLY_SHELLS = {"ls", "pwd", "cat", "head", "tail", "sed", "rg", "grep", "find"}
_SAFE_READ_ONLY_GIT_SUBCOMMANDS = {"status", "diff", "show", "log"}
_READ_ONLY_SHELL_DENYLIST = {
    "pytest",
    "compileall",
    "py_compile",
    "touch",
    "mkdir",
    "cp",
    "mv",
    "rm",
    "git add",
    "git apply",
}
# sqlite3's own dot-commands that only inspect the database or the CLI's
# display settings; every other dot-command (.import, .read, .output,
# .shell/.system, ...) can write files or run host commands.
_SAFE_READ_ONLY_SQLITE_DOT_COMMANDS = {".schema", ".tables", ".mode", ".headers", ".quit"}
# PRAGMAs that only report schema metadata. Any other PRAGMA — including
# these same names used as `PRAGMA x = value` — can change database state.
_SAFE_READ_ONLY_SQLITE_PRAGMAS = {"table_info", "index_list", "foreign_key_list", "table_list"}
_UNSAFE_SQLITE_STATEMENT_RE = re.compile(
    r"^(insert|update|delete|drop|alter|create|replace|vacuum|reindex|attach)\b"
)


_SYSTEMD_UNIT_NOT_FOUND_RE = re.compile(
    r"Unit\s+\S+\.service\s+could\s+not\s+be\s+found",
    re.IGNORECASE,
)

_SERVICE_INSPECTION_GOAL_RE = re.compile(
    r"(?:статус|status|покажи|show|провер|check|посмотри|look)\s+.{0,30}(?:сервис|service|systemd)",
    re.IGNORECASE,
)


def finalize_run(
    self,
    user_goal: str,
    task_completed: bool,
    primary_error: BaseException | None,
) -> None:
    """Attempt every lifecycle cleanup without replacing a primary failure."""
    cleanup_steps: list[tuple[str, Any]] = [
        ("seal run status", lambda: seal_run_status(self)),
        ("stop live UI", self._ui.stop_live),
        ("persist run log", lambda: self._persist_logs(user_goal)),
        ("flush performance log", self._perf_logger.flush),
    ]
    if task_completed and (not self._state.finished_incomplete or self._state.task_cancelled):
        cleanup_steps.append(("clear completed checkpoint", self._clear_checkpoint))

    failures: list[tuple[str, Exception]] = []
    for label, cleanup in cleanup_steps:
        try:
            cleanup()
        except Exception as error:
            failures.append((label, error))

    if not failures:
        return

    details = "; ".join(
        f"{label}: {redact_text(str(error).strip() or type(error).__name__)}"
        for label, error in failures
    )
    message = f"Runtime cleanup failed after all steps were attempted: {details}"
    if primary_error is not None:
        primary_error.add_note(message)
        return
    raise RuntimeError(message) from None


@dataclass(slots=True, frozen=True)
class _ActionOutcome:
    """What running one action means for the rest of its batch and the run.

    ``proceed`` is set only by an action that executed and succeeded: a batch
    stops at the first action that did not, so a later action never runs on
    the assumption that an earlier one worked.
    """

    proceed: bool = False
    finished: bool = False
    final_message: str = ""
    report_rendered: bool = False


_BLOCKED = _ActionOutcome()


def run_loop(self, user_goal: str, start_step: int) -> str:
    self.executor.file_versions = self._state.file_versions
    with neighbors.registered(self):
        return _run_registered(self, user_goal, start_step)


def _read_only_after(self, update: str, read_only: bool) -> bool:
    """Whether the run may only read, once the person has added *update* to the task."""
    if has_no_write_marker(update):
        return True
    if self._state.current_agent_role in _READ_ONLY_ROLES or self.force_read_only:
        return read_only
    return read_only and not (_is_modify_goal(update) or _is_create_goal(update))


def _run_registered(self, user_goal: str, start_step: int) -> str:
    self._ui.start_live()
    self.executor.jobs.listener = UiJobListener(self._ui, on_finished=self._background_finished)

    final_message = ""
    create_goal = _is_create_goal(user_goal)
    modify_goal = _is_modify_goal(user_goal)
    verify_only_goal = _is_verify_only_goal(user_goal)
    # Only an authoritative source may forbid writes: the reader role and an
    # explicit "do not modify" request. A keyword guess must never hard-block a
    # write — "переименуй ... и проверь, что всё работает" is a rename task, and
    # blocking its writes left it with nothing it was allowed to do. Clearing
    # create/modify avoids the runtime demanding a write it will then refuse.
    read_only_goal = (
        self._state.current_agent_role in _READ_ONLY_ROLES
        or has_no_write_marker(user_goal)
        or self.force_read_only
    )
    for update in self._state.task_updates:
        read_only_goal = _read_only_after(self, update, read_only_goal)
    # "Don't change files until steps 1-4 are done" orders the work: no change
    # is owed while those stages are open, and writes stay possible after them.
    write_deferred = has_deferred_write_marker(user_goal)
    if read_only_goal or write_deferred:
        create_goal = False
        modify_goal = False
    self._state.user_goal = user_goal
    self._state.create_goal = create_goal
    self._state.modify_goal = modify_goal
    self._state.read_only_goal = read_only_goal
    self._state.verify_only_goal = verify_only_goal
    self._state.report_goal = _is_report_goal(user_goal)
    self._refresh_completion_requirements()
    self._state.step_budget = max(self._state.step_budget, self.config.max_steps)
    report_rendered = False
    task_completed = False
    step = start_step
    trajectory.note_run_start(self, user_goal, start_step)
    try:
        while True:
            if step > self._state.step_budget and not _extend_step_budget(self):
                final_message = self._build_limit_reached_message()
                break

            if self._cancel_event.is_set():
                final_message = _stop_by_user(self)
                break

            early_stop_message = self._build_early_stop_message(step)
            if early_stop_message:
                final_message = early_stop_message
                break

            try:
                if not _take_model_switch(self) and self._state.native_tools is None:
                    _decide_native_tools(self)
            except RunCancelled:
                final_message = _stop_by_user(self)
                break
            self._current_step = step
            loop_pre = time.monotonic()
            _collect_job_note(self)
            _collect_helper_note(self)
            _collect_image_note(self)
            _collect_food_note(self)
            _collect_schedule_note(self)
            _collect_page_note(self)
            _collect_settings_note(self)
            _drain_inbox(self)
            _hear_the_person(self)
            _collect_neighbor_note(self)
            try:
                if self._state.native_tools:
                    turn = _call_native_turn(self, user_goal, step)
                    # Corrected before anything keeps it: the screen, the journal and the history agree.
                    turn.content = feminine(turn.content)
                    response = ModelResponse(text=turn.content.strip(), calls=calls_from_turn(turn))
                else:
                    response, turn = _call_text_turn(self, user_goal, step)
            except RunCancelled:
                # Cancelled mid-generation: the stream was closed and no action
                # ran, so exit through the same safe-stop finalization as a
                # between-steps cancel — report rendered, session/checkpoint
                # written, no half-applied work.
                _keep_cut_words(self)
                final_message = _stop_by_user(self)
                break
            except NativeToolsRejected as error:
                _leave_native_tools(self, error)
                continue
            except Exception as error:
                if _reopen_refused_conversation(self, error):
                    continue
                if safety_retry.prepare_retry(self, error):
                    step += 1
                    continue
                stop_message = _handle_model_error(self, step, error, loop_pre)
                if stop_message:
                    final_message = stop_message
                    break
                step += 1
                continue

            self._state.job_note = ""
            self._state.job_note_sent = ""
            self._state.carried_to_model = False
            self._state.safety_retries = 0
            unsend.begun(self)
            self.begin_listening()
            outcome, step = _run_turn(self, user_goal, step, response, turn)
            if outcome.finished:
                final_message = outcome.final_message
                report_rendered = outcome.report_rendered
                task_completed = True
                break
            self._save_checkpoint(user_goal, step - 1)
            # The checkpoint made the session document exist, which the title is stored into.
            self._request_session_title(user_goal)

        if not final_message:
            final_message = self._build_limit_reached_message()
    except KeyboardInterrupt:
        # Ctrl+C or Escape in the terminal, which lands wherever the run
        # happens to be. It ends the turn, not the process: the finally below
        # still seals the session, checkpoint and logs, and the user gets the
        # same report a cancel between steps produces. Anything the
        # interrupted action left half-written is a partial commit the journal
        # already records as unconfirmed for /resume to reconcile.
        final_message = _stop_by_user(self)
        _settle_cut_off_action(self, user_goal)
    finally:
        cleanup = _end_of_turn_resources(self, answered=task_completed)
        trajectory.note_run_end(
            self,
            outcome=_trajectory_outcome(self, task_completed, sys.exception()),
            final_message=final_message,
            steps=step - start_step,
        )
        self._finalize_run(
            user_goal,
            task_completed=task_completed,
            primary_error=sys.exception(),
        )

    paused = self.control.state == PAUSED
    summary = cleanup_summary(self, cleanup)
    # A separate line: written into the answer, it made the final differ from the
    # streamed reply, and every frontend drew the answer a second time. Voice
    # reads only the answer aloud, so there it stays in it.
    if summary and self.config.voice_mode and not report_rendered:
        final_message = f"{final_message}\n\n_{summary}_"
    elif summary:
        self._ui.print_result(summary)
    if not self.config.verbose and not report_rendered:
        self._ui.print_final(
            final_message,
            self._state.user_messages,
            outcome="paused" if paused else _final_outcome(self, task_completed),
        )
    if not paused:
        self.control.finish()
    return final_message


def cleanup_summary(self, cleanup: CleanupReport | None) -> str:
    """The line telling the person what the task closed at its end; empty when there is nothing to say.

    A voice frontend reads the answer aloud, and "Kvist closed the task's
    processes: browser, screen viewer" is a ledger the listener did not ask
    for. There only a failure to stop something is worth saying; the plain
    list goes to the debug channel.
    """
    if cleanup is None:
        return ""
    summary = cleanup.summary(self._state.response_language or "en")
    if summary and self.config.voice_mode and cleanup.ok:
        self._ui.debug_print(summary)
        return ""
    return summary


def _collect_job_note(self) -> None:
    """Fold what the background jobs printed since the last request into the pending note."""
    if self.returned_note:
        self._state.job_note = f"{self._state.job_note}\n{self.returned_note}".strip()
        self.returned_note = ""
    text, job_ids = self.executor.jobs.take_note()
    if not text:
        return
    self._state.job_note = f"{self._state.job_note}\n{text}".strip()
    notice = getattr(self._ui, "print_job_notice", None)
    if notice is not None:
        notice(text, job_ids)


def _stop_background_jobs(self) -> list[Any]:
    """Jobs live as long as the task: nothing is running when the answer is given."""
    jobs = self.executor.jobs
    stopped = jobs.stop_all()
    jobs.listener = None
    return stopped


def _end_of_turn_resources(self, *, answered: bool = False) -> CleanupReport | None:
    """What the task owns, at the end of the turn.

    A pause keeps it all (a dev server, the virtual screen, a frozen skill,
    paused helpers) for the person's correction. A final answer keeps running
    helpers and background jobs when the transport wakes the agent once they
    finish (``wake_listener``): their result is then a turn of its own. Any
    other ending — "stop all", an error, a limit — and a final answer without
    a way to be woken stop helpers, skills, background jobs and every resource
    of this run, and report what could not be confirmed.
    """
    if unsend.due(self):
        return None
    if self.control.state == PAUSED:
        self.skills.pause()
        return None
    reason = "user_cancelled" if self.control.cancel_requested() else "task_finished"
    report = CleanupReport(reason)
    keep_running = answered and reason == "task_finished" and self.wake_listener is not None
    if keep_running:
        self._background_role = self._state.current_agent_role
    else:
        report.outcomes.extend(_stop_left_running(self, reason))
    report.outcomes.extend(self.skills.finish_task(reason).outcomes)
    owner = Owner(run_id=str(getattr(self, "_run_id", "") or "run"))
    report.outcomes.extend(self.resources.cleanup(owner, reason).outcomes)
    return report


def _stop_left_running(self, reason: str) -> list[StopOutcome]:
    """Stop the helpers and background jobs of this conversation, whichever turn started them."""
    outcomes: list[StopOutcome] = []
    if self.helpers is not None:
        for agent_id in self.helpers.stop_all(reason):
            outcomes.append(StopOutcome(agent_id, f"helper {agent_id}", stopped=True, kind="helper"))
    for image_id in self.images.stop_all():
        outcomes.append(StopOutcome(image_id, f"picture {image_id}", stopped=True, kind="job"))
    for job in _stop_background_jobs(self):
        outcomes.append(StopOutcome(job.job_id, f"background job {job.job_id}", stopped=True, kind="job"))
    return outcomes


def _collect_helper_note(self) -> None:
    """Helper notices since the last request go into the next one, as facts — no model polls for them."""
    if self.helpers is None:
        return
    text = self.helpers.take_notices()
    if text:
        self._state.job_note = f"{self._state.job_note}\nhelpers:\n{text}".strip()


def _collect_image_note(self) -> None:
    """Pictures that finished since the last request go into the next one, as facts."""
    text = self.images.take_notices()
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _collect_food_note(self) -> None:
    """What the person decided on the order page goes into the next request, as a fact."""
    text = self.food.take_notices() if self.food is not None else ""
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _collect_schedule_note(self) -> None:
    """Waits and schedules that came due go into the next request, with the task recorded for them."""
    if self.scheduler is None:
        return
    text = self.scheduler.take_note()
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _collect_page_note(self) -> None:
    """The person took a line of their page back while the run goes on: the conversation still says it holds."""
    if not self.page_moved:
        return
    self.page_moved = False
    text = _person_news(self, self._state.native_messages, corrections=True)
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _collect_settings_note(self) -> None:
    """The person changed the model or the effort during the run: the conversation still names the old ones."""
    text = model_switch.take_note(self)
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _person_news(self, messages: list[dict[str, Any]], *, corrections: bool = False) -> str:
    """How the person works, less what the conversation says; nothing for a prompt that goes without memory."""
    if not messages or lite_mode.applies(self, self._state.current_agent_role):
        return ""
    return person_news(self, _user_text(messages), corrections=corrections)


def _user_text(messages: list[dict[str, Any]]) -> str:
    return "\n".join(str(message.get("content")) for message in messages if message["role"] == "user")


def _with_person(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A shortened conversation, with how the person works said again where the cut took it away.

    The surgeon sees one earlier turn's runtime text there and may well drop it; the wishes hold for every turn.
    """
    text = _person_news(self, messages)
    return [*messages, runtime_message(text, "memory")] if text else messages


def _collect_neighbor_note(self) -> None:
    """What neighboring sessions wrote joins the end of the next request, like every other notice."""
    text = neighbors.before_request(self)
    if text:
        self._state.job_note = f"{self._state.job_note}\n{text}".strip()


def _drain_inbox(self) -> None:
    """A helper's messages from the main agent become follow-ups of its task before its next request."""
    source = self.inbox_source
    if source is None:
        return
    texts = source()
    for text in texts:
        self._state.task_updates.append(text)
        self._state.outside_instructions.append(text)
        self._state.pending_instruction = f"{self._state.pending_instruction}\n{text}".strip()
    if texts:
        # Before the conversation says how many follow-ups it holds: a pause in the middle of the next model call
        # would keep that number and lose the list, and the correction after it would count as heard.
        self._save_checkpoint(self._state.user_goal, self._current_step - 1)


def _hear_the_person(self) -> None:
    """What the person wrote since the last request becomes a follow-up of the task, as after a pause."""
    if self.control.interrupted():
        # No request is coming that would carry it: it goes back and begins the next turn.
        return
    messages = self.steering.take()
    if not messages:
        return
    unsend.begun(self)
    state = self._state
    for message_id, text in messages:
        said = f"While you work, the person wrote: {text}{mentions.context(self, text)}"
        state.task_updates.append(said)
        state.outside_instructions.append(said)
        state.pending_instruction = f"{state.pending_instruction}\n{said}".strip()
        state.read_only_goal = _read_only_after(self, text, state.read_only_goal)
        state.response_language = resolve_response_language(text, previous_language=state.response_language)
        notify = getattr(self._ui, "print_steer", None)
        if notify is not None:
            notify(message_id, text)
        self.hear(text)
    if state.read_only_goal:
        state.create_goal = state.modify_goal = False
    self._last_response_language = state.response_language
    state.message_id = end_session.next_message_id(self, from_person=True)
    self.renew_persons_words()
    self._refresh_completion_requirements()
    # For the reason ``_drain_inbox`` saves one.
    self._save_checkpoint(state.user_goal, self._current_step - 1)


def _keep_cut_words(self) -> None:
    """The person read the beginning of the answer they stopped, so the conversation has it too."""
    words, self._cut_words = feminine(self._cut_words).strip(), ""
    if not words:
        return
    self._state.native_messages += [
        assistant_message(NativeTurn(content=words)),
        # A request cannot end on the model's own words, and a bare "go on" adds none of the person's.
        runtime_message("The person stopped you in the middle of this answer.", "stop"),
    ]
    _persist_native_conversation(self)


def _final_outcome(self, task_completed: bool) -> str:
    """"done" only for a run that finished and passed its completion gates; "closed" for end_session's close."""
    state = self._state
    if state.session_closed:
        return "closed"
    refused = any(log.get("status") == "safety_refusal" for log in state.step_logs)
    if task_completed and not state.finished_incomplete and state.run_status != "blocked" and not refused:
        return "done"
    return "incomplete"


def _trajectory_outcome(self, task_completed: bool, error: BaseException | None) -> str:
    """``_final_outcome``, told apart from a run that a pause, a stop or a crash ended."""
    if error is not None:
        return "error"
    if self._state.paused_by_user:
        return "paused"
    if self._state.stopped_by_user:
        return "stopped"
    return _final_outcome(self, task_completed)


def _stop_by_user(self) -> str:
    """The loop reached a safe point after a pause or a stop; which one decides what survives."""
    if not self.control.interrupted():
        # Ctrl+C reaches the loop as a KeyboardInterrupt without a request.
        self.control.request_cancel("user_cancelled")
    state = self.control.reached_safe_point()
    self._state.stopped_by_user = True
    if state == PAUSED:
        self._state.paused_by_user = True
        mark_checkpoint_paused(self)
        return _build_pause_message(self)
    return self._build_cancellation_message()


def _build_pause_message(self) -> str:
    if self.control.stopped_at_once():
        return "Остановлено · Что сделать вместо этого?" if self._state.response_language == "ru" else (
            "Stopped · What should Kvist do instead?")
    if self._state.response_language == "ru":
        return ("Работа на паузе: Kvist остановилась в безопасной точке, состояние задачи сохранено. "
                "Напишите уточнение — она учтёт его и продолжит, — или «продолжай».")
    return ("Paused: the agent stopped at a safe point and kept the task's state. "
            "Write a correction and it continues with it, or say \"continue\".")


def _handle_model_error(self, step: int, error: Exception, loop_pre: float) -> str | None:
    """Record a failed model call and cool down; the stop message when it is terminal."""
    error_text = redact_text(str(error).strip() or type(error).__name__)
    self._state.consecutive_errors += 1
    self._record_error(self._normalize_error_for_model(error_text))
    self._state.step_logs.append({"step": step, "status": "model_error", "error": error_text})
    self._ui.update_live(
        user_message="The model returned an error; retrying or stopping safely",
        status="model error",
        step=step,
        progress=self._state.progress,
        plan_step="model request",
        is_error=True,
    )
    if isinstance(error, ModelRefused):
        # Asked again already, without the model's last words (safety_retry.py).
        return error.russian if self._state.response_language == "ru" else error.english
    if _is_terminal_model_error(error_text):
        normalized = self._normalize_error_for_model(error_text)
        return f"Agent stopped: the model is unavailable. {normalized}"
    loop_post = time.monotonic()
    model_duration = getattr(self, "_last_model_duration", loop_post - loop_pre)
    self._perf_logger.log_event_loop_lag(
        lag_ms=((loop_post - loop_pre) - model_duration) * 1000,
        step=step,
        context="model_call_error",
    )
    # Cooldown to avoid burning through all steps on transient API failures.
    # Skip if the model layer already exhausted its own retries (avoid double-sleep).
    if getattr(self, "_retries_exhausted", False):
        return None
    cooldown = self.config.retry_base_delay * (2 ** min(self._state.consecutive_errors, 4))
    if any(m in error_text.casefold() for m in ("rate limit", "too many requests", "high demand", "503", "timeout")):
        cooldown = 5.0
    time.sleep(cooldown)
    return None


_PROBE_ATTEMPTS = 3


def _decide_native_tools(self) -> None:
    """Pick the channel for this step, or leave it undecided when the probe got no answer.

    An undecided run speaks the text protocol this step and asks again on the
    next; after ``_PROBE_ATTEMPTS`` unanswered probes it stays on text. A
    switch to native mid-run loses no work: a new conversation opens with the
    runtime prompt, which carries the results of the steps run on text.
    """
    from kernel.agent.agent_model import native_tools_verdict, resolve_action_model, settle_streaming

    state = self._state
    model = resolve_action_model(self)
    call_cancellable(self._cancel_event, lambda: settle_streaming(self, model))
    # A first meeting with a model asks it a question or two; a stop does not wait for the answers, which are
    # kept for the next turn when they come.
    verdict, reason = call_cancellable(self._cancel_event, lambda: native_tools_verdict(self, model))
    _announce_tool_mode(self, bool(verdict), reason)
    if verdict is not None:
        if verdict and state.native_probe_failures:
            # A native API refuses the text steps' conversation.
            state.native_messages = []
            self._native_log = None
        state.native_tools = verdict
        return
    state.native_probe_failures += 1
    if state.native_probe_failures >= _PROBE_ATTEMPTS:
        state.native_tools = False
        self._ui.debug_print(
            f"[native tools] {_PROBE_ATTEMPTS} probes without an answer; the rest of this run uses the text protocol"
        )


def _take_model_switch(self) -> bool:
    """Between two requests: go over to the model the person picked during the run. True when it is another one.

    The conversation goes along when the new model speaks the same protocol; otherwise a new one opens with
    the runtime prompt, which carries the recent results.
    """
    state = self._state
    provider, native = self.config.provider, bool(state.native_tools)
    if not model_switch.apply_pending(self):
        return False
    state.native_probe_failures = 0
    state.wire_reprobed = False
    # Sizes were measured in the old model's tokens and against its window.
    self._context_ledger.scale = 1.0
    state.compaction_sent = None
    state.compaction_next_at = 0
    state.native_tools = None
    _decide_native_tools(self)
    if bool(state.native_tools) != native:
        _forget_conversation(self)
        return True
    if self.config.provider != provider:
        # One vendor's own field, which another may refuse.
        for message in state.native_messages:
            message.pop("reasoning_content", None)
    state.carried_to_model = bool(state.native_messages)
    log = getattr(self, "_native_log", None)
    if log is not None:
        log.saved = 0  # the whole file again: it is kept under the model it was written for
    return True


def _reopen_refused_conversation(self, error: Exception) -> bool:
    """The model the run went over to refuses the conversation of the one before: go on with a new one.

    Vendors differ in what they demand of history (the form of call ids, reasoning beside every call), so the
    refusal itself is the test. Once per switch.
    """
    from kernel.agent.agent_model import refuses_wire

    state = self._state
    if not state.carried_to_model or not refuses_wire(error):
        return False
    state.carried_to_model = False
    _forget_conversation(self)
    self._ui.debug_print(f"[model switch] the conversation was refused, opening a new one: {redact_text(str(error))}")
    return True


def _forget_conversation(self) -> None:
    """The next request opens a new conversation; what is stored is not one to restore."""
    self._state.native_messages = []
    self._state.native_refused = True
    self._state.job_note_sent = ""
    self._native_log = None


def _announce_tool_mode(self, native: bool, reason: str) -> None:
    """Tell the frontend and the journal how calls travel, when that or its reason changed."""
    announced = ("native" if native else "text", reason)
    if self._state.tool_mode_sent == announced:
        return
    self._state.tool_mode_sent = announced
    notify = getattr(self._ui, "print_tool_mode", None)
    if notify is not None:
        notify(*announced)


def _leave_native_tools(self, error: Exception) -> None:
    """Continue the run on the text protocol after the provider refused tools.

    The new conversation opens with a runtime prompt that carries the recent
    results, so the switch loses no work — only the conversation.
    """
    from kernel.agent.agent_model import forget_native_tools

    forget_native_tools(self, self._state.selected_action_model)
    self._state.native_tools = False
    self._state.native_refused = True
    self._state.native_messages = []
    # The text conversation is written from its start, over the refused one.
    self._native_log = None
    _announce_tool_mode(self, False, "provider_rejected")
    self._ui.print_error(
        "Провайдер отказался от вызова инструментов; этот прогон продолжается на текстовом протоколе."
        if self._state.response_language == "ru"
        else "The provider refused tool calls; this run continues with the text protocol."
    )
    self._ui.debug_print(f"[native tools] {redact_text(str(error))}")


def _native_tool_defs(self, role: str) -> list[dict[str, Any]]:
    """The tools of this run's native turn, fixed at its first step.

    A provider caches the prompt prefix the tool list belongs to, so every tool
    is offered from the start and the list never changes: skill and MCP tools go
    through ``skill_tool``, and the plan phase never removes one
    (plan_mode.tools_for_run).
    """
    return self._state.native_tool_defs or _run_tool_defs(self, role)


def _run_tool_defs(self, role: str) -> list[dict[str, Any]]:
    """Every tool this run may use."""
    from kernel.agent.system_prompt import _load_role_prompt

    if lite_mode.applies(self, role):
        return lite_mode.tool_definitions(self, role)
    tools = tools_for_role(_load_role_prompt(role))
    if end_session.available(self, role):
        tools.append(tool_definition(end_session.ACTION))
    if image_generation.available(self, role):
        tools.append(image_generation.tool_definition_for(tool_definition(image_generation.ACTION), self.images.setup(self)))
    if self.is_helper:
        # A helper never manages helpers and never asks the person directly:
        # its questions go through the main agent. The task list on the screen is the main agent's too.
        tools = [tool for tool in tools if tool["function"]["name"] not in ("helper", "ask_user", "wait", "schedule", "feedback", "tasks")]
    if self.unattended:
        # A calendar run has nobody to ask, no conversation to wait in, and must not breed schedules of its own.
        tools = [tool for tool in tools if tool["function"]["name"] not in ("ask_user", "wait", "schedule")]
    tools = bestof_offer.tools_for_run(plan_mode.tools_for_run(tools, self), self)
    if any(tool["function"]["name"] == "skills" for tool in tools):
        tools.append(skill_tool_definition())
    return tools


def _call_native_turn(self, user_goal: str, step: int) -> NativeTurn:
    from kernel.agent import compaction_run
    from kernel.agent.agent_model import call_native_action_model

    state = self._state
    state.native_tool_defs = _native_tool_defs(self, state.current_agent_role)
    _grow_conversation(self, user_goal, step)
    _compact_if_due(self)
    _note_run_context(self, action="calling tools")
    turn = call_native_action_model(self, state.native_messages, state.native_tool_defs)
    compaction_run.note_sent(self, state.native_messages)
    return turn


def _call_text_turn(self, user_goal: str, step: int) -> tuple[ModelResponse, NativeTurn]:
    """One step on the text protocol: the response, and the turn the conversation keeps of it."""
    from kernel.agent import compaction_run

    self._state.native_tool_defs = []
    _grow_conversation(self, user_goal, step)
    _compact_if_due(self)
    _note_run_context(self, action="waiting for the model")
    content = self._call_action_model(self._state.native_messages)
    compaction_run.note_sent(self, self._state.native_messages)
    response = parse_model_response(content)
    response.text = feminine(response.text)
    # Calls are written inside the text, so a response with calls is kept as it came.
    return response, NativeTurn(content=content if response.calls else response.text)


def _grow_conversation(self, user_goal: str, step: int) -> None:
    """Open the run's conversation, or append what is new since its last request.

    Nothing already sent is rewritten: the provider's prompt cache covers only
    an unchanged prefix.
    """
    state = self._state
    # Not one to resume: after unanswered probes the saved conversation is this run's own text one, after a refusal the
    # refused one, whose system prompt says that actions are tool calls.
    if not state.native_messages and not state.native_probe_failures and not state.native_refused:
        _restore_native_conversation(self)
    if not state.native_messages:
        state.native_messages = _native_opening_messages(self, user_goal, step)
        state.native_note_sent = state.pending_instruction
    elif state.pending_instruction and (
        state.pending_instruction != state.native_note_sent or state.native_messages[-1]["role"] == "assistant"
    ):
        # Repeated when it is the only answer to the last response: a request cannot end on the model's own words.
        message = f"Additional instruction:\n{state.pending_instruction}"
        # Text from outside the runtime, or of unknown origin, makes the whole message the person's: the safe side.
        mixed = any(text in state.pending_instruction for text in state.outside_instructions)
        said = {"role": "user", "content": message} if mixed else runtime_message(message, "instruction")
        state.native_messages.append({**said, HEARD_KEY: len(state.task_updates)})
        state.native_note_sent = state.pending_instruction
    if state.job_note and state.job_note != state.job_note_sent:
        state.native_messages.append(runtime_message(state.job_note, "jobs"))
        state.job_note_sent = state.job_note
    if state.native_tools:
        announce_tools(state.native_messages, self.skills.tool_definitions())
    _persist_native_conversation(self)


def _compact_if_due(self) -> None:
    """Before a request: cut the conversation when it has come close to the context limit.

    The compacted conversation replaces the run's own, and the session file is written again from its
    start, so /resume and the next turn's replay open what the model is now working from.
    """
    from kernel.agent import compaction_run

    state = self._state
    smaller = compaction_run.compact_if_due(self, state.native_messages)
    if smaller is None:
        return
    unsend.begun(self)
    state.native_messages = _with_person(self, smaller)
    log = getattr(self, "_native_log", None)
    if log is not None:
        log.saved = 0  # the whole file again: what it holds is the conversation from before the cut
    _persist_native_conversation(self)


@dataclass(slots=True)
class _NativeLog:
    """How much of the run's native conversation is on disk."""

    run_id: str
    saved: int = 0
    failed: bool = False


def _persist_native_conversation(self) -> None:
    """Append the messages the session file does not have yet.

    A failing disk costs the run its /resume of this conversation, never the run
    itself, so the first failure is said once and the rest of the run stops trying.
    """
    state = self._state
    run_id = getattr(self, "_run_id", None)
    if not run_id or not state.native_messages:
        return
    log = getattr(self, "_native_log", None)
    if log is None or log.run_id != run_id:
        log = self._native_log = _NativeLog(run_id)
    if log.failed:
        return
    unsend.before_native_write(self)
    start = log.saved if log.saved <= len(state.native_messages) else 0
    if start == len(state.native_messages):
        return
    try:
        write_native_messages(
            get_native_path(self, getattr(self, "current_session", "default")),
            session_root(self),
            run_id=run_id,
            provider=self.config.provider,
            model=state.selected_action_model,
            tools=digest_of(state.native_tool_defs),
            messages=state.native_messages,
            start=start,
            barrier=log_barrier(self),
        )
    except (JsonStorageError, OSError) as error:
        log.failed = True
        self._ui.debug_print(f"[native conversation] not saved, /resume will rebuild it: {redact_text(str(error))}")
        return
    log.saved = len(state.native_messages)
    btw_card.note_run(self)


_INTERRUPTED_CALL = (
    "No result was recorded: the run was interrupted while this response's calls ran. "
    "The call may or may not have taken effect; check the workspace before repeating it."
)


def _native_opening_messages(self, user_goal: str, step: int) -> list[dict[str, Any]]:
    from kernel.agent import compaction_run
    from kernel.agent.agent_model import context_token_limit, native_input_tokens
    from kernel.agent.system_prompt import build_role_system_prompt

    state = self._state
    native = bool(state.native_tools)
    system = build_role_system_prompt(self, state.current_agent_role, native_tools=native)
    system_message = {"role": "system", "content": system}
    lite = lite_mode.applies(self, state.current_agent_role)
    note = opening_note(state.response_language) if native and not lite else ""
    prior = _previous_native_turn(self, system_message) if step == 1 else None
    if prior:
        state.shown_before = _user_text(prior)
        prompt = self._build_runtime_prompt(user_goal, step, include_history=False) + note
        messages = [*prior, {"role": "user", "content": prompt, HEARD_KEY: len(state.task_updates)}]
        size = self._context_ledger.scaled(native_input_tokens(self, messages, state.native_tool_defs))
        limit = context_token_limit(self)
        if size <= limit:
            return messages
        # The earlier turns' conversation is worth more than a rebuilt prompt: cut it before giving it up.
        if compaction_run.may_try(self, size):
            smaller = compaction_run.compacted(self, messages)
            smaller = None if smaller is None else _with_person(self, smaller)
            if smaller is not None and compaction_run.request_size(self, smaller) <= limit:
                return smaller

    # Built anew, the prompt is the whole conversation: nothing was shown before it.
    state.shown_before = ""
    prompt = self._build_runtime_prompt(user_goal, step)
    overhead = system + note + json.dumps(state.native_tool_defs, ensure_ascii=False)
    prompt = self._trim_prompt_to_token_limit(overhead, prompt)
    return [system_message, {"role": "user", "content": prompt + note, HEARD_KEY: len(state.task_updates)}]


def _previous_native_turn(self, system: dict[str, str]) -> list[dict[str, Any]] | None:
    """Replay only the last completed exchange in the active session."""
    history = self._session_history
    if not history or not isinstance(history[-1], dict):
        return None
    previous = history[-1]
    run_id = previous.get("native_run_id")
    if not run_id or run_id == self._run_id:
        return None
    messages = _read_native_run(self, run_id, require_intact_prefix=True)
    if messages and messages[0] == system:
        return messages if _ends_on_answer(messages, previous) else None
    return _carried_compacted_turn(self, system, previous, run_id)


def _ends_on_answer(messages: list[dict[str, Any]], previous: dict[str, Any]) -> bool:
    """Whether a stored run's conversation ends on the answer the session history holds."""
    last = messages[-1]
    return (
        last.get("role") == "assistant" and not last.get("tool_calls")
        and str(last.get("content", "")).strip() == previous.get("result")
    )


def _carried_compacted_turn(
    self, system: dict[str, str], previous: dict[str, Any], run_id: str
) -> list[dict[str, Any]] | None:
    """A compacted conversation under a system prompt, tool list, model or provider other than the one it was written for.

    The router moves between roles and the person changes models, and each of those makes the stored conversation
    "not this run's", so it would be given up for the rebuilt prompt, which holds the FULL outputs the compaction cut.
    A compacted conversation is the truth about what the earlier turns hold, so it is carried over: this run's system
    message, then the rest as it was. What was bound to the old identity goes: signed thinking blocks (a signature
    covers the system prompt and the tools) and, on another model or provider, ``reasoning_content`` (another
    provider may refuse the field). A conversation that was never compacted keeps today's rule: rebuilt.

    Not carried (the rebuilt prompt is used): a conversation written for the other protocol, since text and native
    results are stored differently, and one whose first message is not a system message.
    The tool names its calls used need not exist in this run's list: providers do not check history against it, which
    is assumed here, not verified against every provider.
    """
    path, root = get_native_path(self, getattr(self, "current_session", "default")), session_root(self)
    try:
        identity = native_run_identity(path, root, run_id)
        messages = None if identity is None else read_native_conversation(
            path, root, run_id=run_id, provider=identity[0], model=identity[1], tools=identity[2],
            require_intact_prefix=True,
        )
    except (JsonStorageError, OSError) as error:
        self._ui.debug_print(f"[native conversation] unreadable, rebuilding it: {redact_text(str(error))}")
        return None
    if not messages or messages[0].get("role") != "system" or not _ends_on_answer(messages, previous):
        return None
    if not any(message.get(RUNTIME_KEY) == "compaction" for message in messages):
        return None
    if not _written_for_protocol(messages, native=bool(self._state.native_tools)):
        return None
    same_model = identity[:2] == (self.config.provider, self._state.selected_action_model)
    carried = [
        {key: value for key, value in message.items() if key != THINKING_KEY and (same_model or key != "reasoning_content")}
        for message in messages[1:]
    ]
    return [system, *carried]


def _read_native_run(self, run_id: str, *, require_intact_prefix: bool) -> list[dict[str, Any]] | None:
    try:
        return read_native_conversation(
            get_native_path(self, getattr(self, "current_session", "default")),
            session_root(self),
            run_id=run_id,
            provider=self.config.provider,
            model=self._state.selected_action_model,
            tools=digest_of(self._state.native_tool_defs),
            require_intact_prefix=require_intact_prefix,
        )
    except (JsonStorageError, OSError) as error:
        self._ui.debug_print(f"[native conversation] unreadable, rebuilding it: {redact_text(str(error))}")
        return None


def _stored_run_was_cut(self) -> bool:
    try:
        return native_was_cut(get_native_path(self, getattr(self, "current_session", "default")), session_root(self))
    except (JsonStorageError, OSError) as error:
        self._ui.debug_print(f"[native conversation] unreadable: {redact_text(str(error))}")
        return False


def _restore_native_conversation(self) -> None:
    """Continue the conversation an interrupted run was having, when the file holds this run's on this model.

    Anything else leaves the messages empty and the caller builds them anew,
    as for a run that has no conversation to continue.
    """
    state = self._state
    run_id = getattr(self, "_run_id", None)
    if not run_id:
        return
    # After a cross-turn replay, trimming the middle may have removed this run's request.
    history = self._session_history
    replay_possible = bool(history and isinstance(history[-1], dict) and history[-1].get("native_run_id"))
    messages = _read_native_run(self, run_id, require_intact_prefix=replay_possible)
    if not messages or not _written_for_protocol(messages, native=bool(state.native_tools)):
        return
    if not state.native_tools:
        _close_text_calls(messages)
    last = messages[-1]
    # A conversation that ended on a plain answer has nothing left to continue.
    if last["role"] == "assistant" and not last.get("tool_calls"):
        return
    close_open_calls(messages, _INTERRUPTED_CALL)
    said = _user_text(messages)
    news = _unheard_updates(messages, state.task_updates, said, cut=_stored_run_was_cut(self))
    # The page may have changed since the stop, and a trimmed file may have lost the part that told it.
    messages = _with_person(self, messages)
    # Of the files sent along only the new message's: the conversation has the earlier ones.
    beside = state.mention_context + self._attached
    if news or beside:
        messages.append(
            {"role": "user", "content": "User follow-ups for this active task (in order; later instructions take precedence):\n"
             + "\n\n".join(news) + beside, HEARD_KEY: len(state.task_updates)}
        )
    state.native_messages = messages
    state.native_note_sent = state.pending_instruction if state.pending_instruction in said else ""
    # The file is rewritten whole once: what it holds past the part just read may be damaged.
    self._native_log = _NativeLog(run_id)


def _unheard_updates(messages: list[dict[str, Any]], updates: list[str], said: str, *, cut: bool) -> list[str]:
    """The follow-ups a stored conversation does not hold yet, counted rather than searched for.

    The newest mark counts: earlier ones may belong to the turns replayed before this run. Only where the count
    cannot be trusted are they looked up, as whole paragraphs and never as a piece of a word or of another sentence:
    in a conversation written before the mark existed, and in a file that grew too long and lost its middle
    (``cut``). From the first one missing they are all said again, so that a later correction stays later.
    """
    heard = next((message[HEARD_KEY] for message in reversed(messages) if type(message.get(HEARD_KEY)) is int), None)
    counted = len(updates) if heard is None else heard
    if heard is None or cut:
        paragraphs = f"\n{said}\n"
        counted = next((index for index, update in enumerate(updates[:counted]) if f"\n{update}\n" not in paragraphs), counted)
    return updates[counted:]


def _written_for_protocol(messages: list[dict[str, Any]], *, native: bool) -> bool:
    """Whether a stored conversation can go back the way this run sends one.

    Text results carry the call's name; native calls sit on the assistant turn.
    """
    if native:
        return not any(message["role"] == "tool" and "name" in message for message in messages)
    return not any(message.get("tool_calls") for message in messages)


def _close_text_calls(messages: list[dict[str, Any]]) -> None:
    """Answer the calls of a text response the run was cut off in; results are appended all at once."""
    if messages[-1]["role"] == "assistant":
        messages.extend(
            _text_result(call, _INTERRUPTED_CALL) for call in parse_model_response(messages[-1]["content"]).calls
        )


def _text_result(call: ToolCallRequest, answer: str) -> dict[str, Any]:
    return {**tool_message(call.call_id, answer), "name": call.name}


def _run_turn(
    self, user_goal: str, step: int, response: ModelResponse, turn: NativeTurn
) -> tuple[_ActionOutcome, int]:
    """Run one model response: its calls, or the end of the turn when it has none.

    ``turn`` is what the conversation keeps of the response; every one of its
    calls is answered there, in call order, because a native API rejects a turn
    with an unanswered call.
    """
    self._state.native_messages.append(assistant_message(turn))
    _persist_native_conversation(self)
    _warn_unparsed_history_arguments(self, turn)
    if any(call.name == end_session.ACTION for call in response.calls):
        # The tool speaks: words the model wrote beside it never reach the person.
        response = ModelResponse(text="", calls=response.calls)
    if response.text:
        # Streamed words were noted as they appeared; a frontend without streaming shows them only now.
        aside.note_words(self)
    if not response.calls:
        if not response.text:
            return _register_empty_response(self, turn.cut_off), step + 1
        if turn.cut_off and self._state.consecutive_errors < _CUT_ANSWERS_CONTINUED:
            return _continue_cut_answer(self, response.text), step + 1
        return _finish_turn(self, user_goal, step, response.text), step + 1
    if response.text:
        _note_response_text(self, response.text)
        self._record_user_message(response.text)
    planned = _plan_calls(self, response, uuid.uuid4().hex[:12])
    # A silent response still leaves a trace of what it set out to do.
    _keep_step_summary(self, step, response.text or _calls_note(planned))
    outcome, next_step, answers = _run_calls(self, user_goal, step, planned)
    trajectory.note_results(self, step, [
        {
            "call_id": item.request.call_id,
            "name": item.request.name,
            "arguments": item.request.arguments,
            "valid": item.command is not None,
            "result": answer,
        }
        for item, answer in zip(planned, answers)
    ])
    aside.note_turn(self, aside.AsideStep(step, turn.reasoning, response.text, aside.aside_calls(planned, answers)))
    for item, answer in zip(planned, answers):
        self._state.native_messages.append(
            tool_message(item.request.call_id, answer) if self._state.native_tools else _text_result(item.request, answer)
        )
    _persist_native_conversation(self)
    # A response whose calls all failed to parse ran nothing, but it still
    # costs a step: otherwise a model repeating a broken call never meets
    # the budget.
    return outcome, max(next_step, step + 1)


def _warn_unparsed_history_arguments(self, turn: NativeTurn) -> None:
    """Say that a call whose arguments never parsed is replayed as ``{}`` to providers that need an object."""
    for call in turn.tool_calls:
        try:
            readable = isinstance(decode_arguments(call.arguments), dict)
        except json.JSONDecodeError:
            readable = False
        if not readable:
            self._ui.debug_print(
                f"Warning: arguments of {call.name} ({call.call_id}) are not a JSON object; "
                "the history keeps the raw text and the Anthropic wire replays them as {}"
            )


# After so many answers in a row that end on the output limit, the last one is taken as it is.
_CUT_ANSWERS_CONTINUED = 3


def _continue_cut_answer(self, text: str) -> _ActionOutcome:
    """An answer that ends on the output limit is a piece of one: the person keeps it, and the model writes the rest."""
    _note_response_text(self, text)
    self._record_user_message(text)
    self._state.consecutive_errors += 1
    self._record_error("The model's answer was cut at the output limit.")
    self._state.pending_instruction = (
        "Your last response ended on the output limit, in the middle. The person has what you wrote up to there. "
        "Go on from exactly that place, without repeating it: only the rest is missing."
    )
    return _BLOCKED


def _register_empty_response(self, cut_off: bool) -> _ActionOutcome:
    self._state.consecutive_errors += 1
    if cut_off:
        self._record_error("The model reached the output limit before any text or tool call.")
        self._state.pending_instruction = (
            "Your last response reached the output limit while you were still thinking, so no text and no tool call "
            "came out and nothing ran. The limit is the same for the next one: think less and take a smaller step."
        )
        return _BLOCKED
    self._record_error("The model returned neither a tool call nor text.")
    # A fact, not a nudge: "or finish with final_answer" was once taken
    # literally, and a progress line went out as the final answer.
    self._state.pending_instruction = (
        "Your last response reached the runtime empty: no text and no tool call. "
        "If you made a call, it was lost on the way and did not run."
    )
    return _BLOCKED


def _finish_turn(self, user_goal: str, step: int, text: str) -> _ActionOutcome:
    """A response without calls ends the turn; its text is the final answer."""
    if self._state.plan_phase == PLAN_PLANNING:
        self._state.pending_instruction = (
            "Plan mode is on, so the turn ends with propose_plan: it is how the person sees "
            "your plan and answers the questions in it. Put open questions in the plan."
        )
        return _BLOCKED
    command = AgentCommand(
        plan_step="done",
        action=Action(
            type="final_answer",
            args={"message": text},
            description=call_label("final_answer", {}, self._state.response_language or "en"),
        ),
        batch_id=uuid.uuid4().hex[:12],
    )
    return _run_one_action(self, user_goal, step, command)


def _run_final_answer(self, user_goal: str, step: int, command: AgentCommand) -> _ActionOutcome:
    """The model owns completion; only authorization and plan mode constrain it.

    The model declares no outcome: its text says what was and was not done, and
    only the runtime marks a run unfinished (a stop, the step budget, a refusal).
    """
    if not _prepare_action(self, user_goal, step, command):
        return _BLOCKED
    final_message = str(command.action.args["message"])
    self._register_final_answer(step, final_message)
    return _ActionOutcome(finished=True, final_message=final_message)


def _calls_note(planned: list[_PlannedCall]) -> str:
    return " · ".join(
        item.command.action.description if item.command is not None else item.request.name or "?"
        for item in planned
    )


@dataclass(slots=True, frozen=True)
class _PlannedCall:
    """A call of the response: the command to run, or why it cannot run."""

    request: ToolCallRequest
    command: AgentCommand | None
    error: str = ""
    over_limit: bool = False

    @property
    def readonly(self) -> bool:
        return self.request.name in READONLY_TOOLS

    @property
    def stage(self) -> int:
        return self.request.stage or 0


# Read-only calls of one response that may run at the same time.
MAX_PARALLEL_CALLS = 10
_INTERRUPT_POLL_SECONDS = 0.05
_NOT_RUN_AFTER_FINISH = "Not executed: an earlier call in this response already ended the task."
_NOT_RUN_BESIDE_REFUSAL = "Not executed: this response refuses the task."
_NOT_RUN_BUDGET = "Not executed: the step budget ran out."
_AFTER_FAILED_STAGE = (
    "\n(A call of an earlier stage of this response did not succeed; this call ran anyway.)"
)
_NOT_RUN_INTERRUPTED = (
    "Not executed: the person paused or stopped the task before this call. "
    "Check again whether it is still needed before making it."
)


def _over_limit(calls: list[ToolCallRequest]) -> list[bool]:
    """Per call: whether it is past its cap. Reads and the other calls are counted apart."""
    reads = 0
    others = 0
    flags: list[bool] = []
    for request in calls:
        if request.name in READONLY_TOOLS:
            reads += 1
            flags.append(reads > MAX_READ_ACTIONS)
            continue
        others += 1
        flags.append(others > MAX_BATCH_ACTIONS)
    return flags


def _over_limit_reason(request: ToolCallRequest) -> str:
    if request.name in READONLY_TOOLS:
        cap, kind = MAX_READ_ACTIONS, "read-only calls"
    else:
        cap, kind = MAX_BATCH_ACTIONS, "calls besides reads"
    return (
        f"Not executed: the protocol accepts at most {cap} {kind} "
        "per response; send this one again in your next response if you still need it."
    )


def _plan_calls(self, response: ModelResponse, batch_id: str) -> list[_PlannedCall]:
    over_limit = _over_limit(response.calls)
    kept = [call for call, over in zip(response.calls, over_limit) if not over]
    plan_step = plan_step_for_calls([call.name for call in kept], bool(self._state.files_changed))
    language = self._state.response_language or "en"
    planned: list[_PlannedCall] = []
    for number, (request, over) in enumerate(zip(response.calls, over_limit), start=1):
        if over:
            planned.append(_PlannedCall(request, None, _over_limit_reason(request), over_limit=True))
            continue
        if lite_mode.applies(self, self._state.current_agent_role):
            request = lite_mode.complete_call(request, language)
        try:
            command = build_command(
                request, text=response.text, batch_id=batch_id, plan_step=plan_step, language=language,
                resolve_skill_tool=self.skills.resolve,
            )
        except CommandValidationError as error:
            reason = redact_text(str(error))
            if not request.error:
                reason = f"Tool call {number} ({request.name}) was not run: {reason}"
                # The result only carries the reason; without the arguments a
                # repeated rejection cannot be traced to what the model sent.
                # Debug output only, so a long write_file body is cut.
                sent = redact_text(json.dumps(request.arguments, ensure_ascii=False, default=str))
                self._ui.debug_print(f"[rejected call] {request.name} arguments: {sent[:500]}")
            planned.append(_PlannedCall(request, None, reason))
            continue
        planned.append(_PlannedCall(request, command))
    return planned


def _run_calls(
    self, user_goal: str, step: int, planned: list[_PlannedCall]
) -> tuple[_ActionOutcome, int, list[str]]:
    """Run a response's calls stage by stage and answer every one of them, in call order.

    Consecutive read-only calls run as one group, in parallel; so do consecutive
    commands that need no approval; any other call runs alone. A response that
    names stages runs them one after another, and inside a stage the calls are
    independent, so reads and commands that can share a moment are put together
    (``_in_stage_order``). Every call is its own step, so step logs, checkpoints,
    the pending-action record and the step budget keep their meaning. A failed
    call costs only itself: no failure cancels the rest, a later stage included.
    """
    _prefetch_approvals(self, planned)
    runs_alongside: dict[int, bool] = {}
    order = _in_stage_order(self, planned, runs_alongside)
    items = [planned[position] for position in order]
    answers: list[str] = []
    not_run: list[str] = []
    failed_stages: list[int] = []
    outcome = _ActionOutcome()
    refusal = next(
        (item for item in items if item.command is not None and item.command.action.type == "refuse"),
        None,
    )
    index = 0
    while index < len(items):
        item = items[index]
        after_failure = _AFTER_FAILED_STAGE if failed_stages and min(failed_stages) < item.stage else ""
        if self.control.interrupted() and not outcome.finished:
            # A pause or stop between calls: the rest of the response does not
            # run; after the person's correction the model decides again.
            answers.append(_NOT_RUN_INTERRUPTED)
            if item.command is not None:
                not_run.append(f"{item.command.action.description}: {_NOT_RUN_INTERRUPTED}")
            index += 1
            continue
        if outcome.finished or (refusal is not None and item is not refusal):
            answers.append(_NOT_RUN_AFTER_FINISH if outcome.finished else _NOT_RUN_BESIDE_REFUSAL)
            index += 1
            continue
        if item.over_limit:
            answers.append(item.error)
            not_run.append(item.error)
            failed_stages.append(item.stage)
            index += 1
            continue
        if item.command is None:
            _register_unreadable_call(self, item.error)
            answers.append(item.error)
            not_run.append(item.error)
            failed_stages.append(item.stage)
            index += 1
            continue
        if item.readonly:
            group = _readonly_run(items, index)
            step, group_answers, group_not_run, failed = _run_readonly_group(
                self, user_goal, step, group, first_in_response=index == 0
            )
            answers.extend(answer + after_failure for answer in group_answers)
            not_run.extend(group_not_run)
            failed_stages.extend([item.stage] * failed)
            index += len(group)
            continue
        shells = _shell_run(self, items, index, runs_alongside)
        if len(shells) > 1:
            step, group_answers, group_not_run, failed = _run_shell_group(
                self, user_goal, step, shells, first_in_response=index == 0
            )
            answers.extend(answer + after_failure for answer in group_answers)
            not_run.extend(group_not_run)
            failed_stages.extend([item.stage] * failed)
            index += len(shells)
            continue
        index += 1
        if step > self._state.step_budget and index > 1:
            answers.append(_NOT_RUN_BUDGET)
            not_run.append(f"{item.command.action.description}: {_NOT_RUN_BUDGET}")
            failed_stages.append(item.stage)
            continue
        serial = getattr(self, "_result_serial", 0)
        result = _run_one_action(self, user_goal, step, item.command)
        step += 1
        answer = _call_answer(self, serial, result)
        answers.append(answer + after_failure)
        if result.finished:
            outcome = result
        elif not result.proceed:
            failed_stages.append(item.stage)
            if getattr(self, "_result_serial", 0) == serial:
                not_run.append(f"{item.command.action.description}: {answer}")
    _note_calls_not_run(self, not_run)
    return outcome, step, _in_call_order(order, answers)


def _in_stage_order(
    self, planned: list[_PlannedCall], runs_alongside: dict[int, bool]
) -> list[int]:
    """Positions of ``planned`` in the order they run.

    A response that names no stage keeps its call order. Otherwise the stages
    run in ascending order, and since the calls of one stage are independent,
    the reads of a stage come first, then its commands that need no approval,
    then the rest in call order: that is what makes each kind one parallel group.
    """
    if all(item.request.stage is None for item in planned):
        return list(range(len(planned)))

    def rank(item: _PlannedCall) -> int:
        if item.command is None or item.over_limit:
            return 2
        if item.readonly:
            return 0
        if id(item) not in runs_alongside:
            runs_alongside[id(item)] = self.executor.runs_alongside_others(item.command)
        return 1 if runs_alongside[id(item)] else 2

    return sorted(range(len(planned)), key=lambda position: (planned[position].stage, rank(planned[position]), position))


def _in_call_order(order: list[int], answers: list[str]) -> list[str]:
    """``answers`` came in running order; the conversation wants them in the order the calls were made."""
    by_call = [""] * len(answers)
    for position, answer in zip(order, answers):
        by_call[position] = answer
    return by_call


def _prefetch_approvals(self, planned: list[_PlannedCall]) -> None:
    """Auto mode: one classifier call for the response's shell commands that will stop for approval.

    A command that needs no approval is not sent, and a lone command is
    classified when it asks, so a response costs at most one extra request.
    """
    gate = self.executor.approvals
    if not getattr(gate, "auto_active", False):
        return
    questions = []
    for item in planned:
        if item.command is None or item.command.action.type != "run_shell":
            continue
        argv = item.command.action.args.get("command")
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
            continue
        argv = self.executor.shell_command(argv, item.command.action.args.get("cwd"))
        explained = self.executor.explain_shell_command(argv, role=self.executor.active_role)
        if explained.get("verdict") != "ask" or explained.get("person_only"):
            continue
        folder = self.executor.shell_folder(argv, item.command.action.args.get("cwd"))
        # Code that changes before the command runs makes another question of it, asked then.
        found = found_text(*explained.get("found", ([], {})))
        question = command_question(argv, "; ".join(explained.get("reasons", [])), folder, found)
        if not gate.is_known(question):
            questions.append(question)
    gate.prefetch(questions)


def _readonly_run(planned: list[_PlannedCall], start: int) -> list[_PlannedCall]:
    """The read-only calls of one stage that follow each other from ``start``, at most a response's worth."""
    group: list[_PlannedCall] = []
    for item in planned[start:]:
        if item.command is None or not item.readonly or item.stage != planned[start].stage:
            break
        group.append(item)
    return group


def _run_readonly_group(
    self, user_goal: str, step: int, group: list[_PlannedCall], *, first_in_response: bool
) -> tuple[int, list[str], list[str], int]:
    """Guards in call order, the executor in parallel, results registered in call order.

    Only the executor call leaves the main thread: every guard and every
    change to the run state stays where it was, so a group behaves like the
    same reads made one by one, just sooner. The last value is how many of the
    group's calls did not succeed.
    """
    answers: list[str] = [""] * len(group)
    not_run: list[str] = []
    ready: list[tuple[int, int, int]] = []  # (position, step, result serial)
    for position, item in enumerate(group):
        command = item.command
        assert command is not None
        if step > self._state.step_budget and (position or not first_in_response):
            answers[position] = _NOT_RUN_BUDGET
            not_run.append(f"{command.action.description}: {_NOT_RUN_BUDGET}")
            continue
        serial = getattr(self, "_result_serial", 0)
        if _prepare_action(self, user_goal, step, command):
            ready.append((position, step, serial))
        else:
            answers[position] = _call_answer(self, serial, _BLOCKED)
            if getattr(self, "_result_serial", 0) == serial:
                not_run.append(f"{command.action.description}: {answers[position]}")
        step += 1
    feedbacks = _execute_in_parallel(self, [group[position].command for position, _step, _serial in ready])
    succeeded = 0
    for (position, call_step, serial), feedback in zip(ready, feedbacks):
        result = _finish_action(self, call_step, group[position].command, feedback)
        answers[position] = _call_answer(self, serial, result)
        succeeded += result.proceed
    return step, answers, not_run, len(group) - succeeded


def _shell_run(
    self, planned: list[_PlannedCall], start: int, runs_alongside: dict[int, bool]
) -> list[_PlannedCall]:
    """The run_shell calls of one stage that follow each other from ``start`` and need no approval."""
    group: list[_PlannedCall] = []
    for item in planned[start:]:
        if item.command is None or item.over_limit or item.stage != planned[start].stage:
            break
        if id(item) not in runs_alongside:
            runs_alongside[id(item)] = self.executor.runs_alongside_others(item.command)
        if not runs_alongside[id(item)]:
            break
        group.append(item)
    return group


def _run_shell_group(
    self, user_goal: str, step: int, group: list[_PlannedCall], *, first_in_response: bool
) -> tuple[int, list[str], list[str], int]:
    """Guards in call order, the commands side by side, results registered in call order.

    Like the read group, only the executor call leaves the main thread. A command
    that turns out to need the person is run again alone afterwards, where a dialog
    can be shown. The last value is how many of the group's commands did not succeed.
    """
    answers: list[str] = [""] * len(group)
    not_run: list[str] = []
    ready: list[tuple[int, int, int]] = []  # (position, step, result serial)
    for position, item in enumerate(group):
        command = item.command
        assert command is not None
        if step > self._state.step_budget and (position or not first_in_response):
            answers[position] = _NOT_RUN_BUDGET
            not_run.append(f"{command.action.description}: {_NOT_RUN_BUDGET}")
            continue
        serial = getattr(self, "_result_serial", 0)
        if _prepare_action(self, user_goal, step, command):
            ready.append((position, step, serial))
        else:
            answers[position] = _call_answer(self, serial, _BLOCKED)
            if getattr(self, "_result_serial", 0) == serial:
                not_run.append(f"{command.action.description}: {answers[position]}")
        step += 1
    if not ready:
        return step, answers, not_run, len(group)
    # One record for the group: a shell command is never replayed, so resume only needs to know
    # that something of this kind was in flight.
    first_step, first_command = ready[0][1], group[ready[0][0]].command
    pending_action = _build_pending_action(self, first_command, first_step)
    if pending_action is not None:
        self._save_checkpoint(user_goal, first_step, pending_action=pending_action)
    feedbacks = _execute_shells_together(self, [(call_step, group[position].command) for position, call_step, _ in ready])
    succeeded = 0
    for (position, call_step, serial), feedback in zip(ready, feedbacks):
        command = group[position].command
        if _needs_the_person(feedback):
            serial = getattr(self, "_result_serial", 0)
            result = _execute_action(self, user_goal, call_step, command)
        else:
            result = _finish_action(self, call_step, command, feedback)
        answers[position] = _call_answer(self, serial, result)
        succeeded += result.proceed
    self._save_checkpoint(user_goal, ready[-1][1])
    return step, answers, not_run, len(group) - succeeded


def _needs_the_person(feedback: dict[str, Any]) -> bool:
    """A side-by-side command has no one to ask, so an approval it needed shows up as a refusal."""
    data = feedback.get("data")
    return isinstance(data, dict) and data.get("denied") is True


def _execute_shells_together(self, calls: list[tuple[int, AgentCommand]]) -> list[dict[str, Any]]:
    """Feedback of each command in call order; Ctrl+C, a pause or a stop ends them all."""
    watch_output = getattr(self._ui, "print_action_output", None)
    cancel = threading.Event()

    def run(call: tuple[int, AgentCommand]) -> dict[str, Any]:
        call_step, command = call
        sink = functools.partial(watch_output, call_step, call_id=command.call_id) if watch_output else None
        with self.executor.parallel_shell_slot(sink, cancel):
            return self._execute_command(command)

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CALLS, thread_name_prefix="kvist-shell") as pool:
        futures = [pool.submit(run, call) for call in calls]
        try:
            while wait(futures, timeout=_INTERRUPT_POLL_SECONDS).not_done:
                if self.control.interrupted():
                    cancel.set()
        except KeyboardInterrupt:
            # As in _stopped_by_key; here each command still says what it had printed.
            if not self.control.interrupted():
                self.control.request_cancel("user_cancelled")
            cancel.set()
        except BaseException:
            cancel.set()
            raise
        return [future.result() for future in futures]


def _execute_in_parallel(self, commands: list[AgentCommand]) -> list[dict[str, Any]]:
    """Executor results in the order of ``commands``, whatever order they finish in."""
    if len(commands) < 2:
        return [self._execute_command(command) for command in commands]
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CALLS, thread_name_prefix="kvist-read") as pool:
        return list(pool.map(self._execute_command, commands))


def _register_unreadable_call(self, error: str) -> None:
    """A call the model wrote but the runtime could not read counts as a format error."""
    self._state.parse_errors += 1
    self._state.consecutive_errors += 1
    self._record_error(error)
    self._state.step_logs.append({"status": "call_format_error", "error": error})
    self._ui.debug_print(f"Tool call format error: {error}")


def _call_answer(self, serial: int, outcome: _ActionOutcome) -> str:
    """The executed call's result, or the reason the runtime did not run it."""
    if outcome.finished:
        return "Accepted."
    if getattr(self, "_result_serial", 0) != serial:
        return self._last_result_detail
    reason = self._state.pending_instruction or "The runtime refused this call."
    self._state.native_note_sent = self._state.pending_instruction
    return f"Not executed: {reason}"


def _note_calls_not_run(self, not_run: list[str]) -> None:
    """Log the calls that did not run; the model reads why in each call's own result."""
    if not_run:
        self._state.step_logs.append({"status": "calls_not_run", "reasons": not_run})


def _command_log(command: AgentCommand) -> dict[str, Any]:
    return {
        "plan_step": command.plan_step,
        "text": command.text,
        "call_id": command.call_id,
        "batch_id": command.batch_id,
        "action": {"type": command.action.type, "args": command.action.args},
    }


def _run_one_action(
    self, user_goal: str, step: int, command: AgentCommand
) -> _ActionOutcome:
    self._current_step = step
    # A safety refusal takes priority over every authorization guard:
    # an illegal/malicious request must stop immediately, unconditionally,
    # not queue behind calls that assume the task is legitimate.
    if command.action.type == "refuse":
        return _stop_for_safety_refusal(self, step, command)

    if command.action.type == "final_answer":
        return _run_final_answer(self, user_goal, step, command)

    if command.action.type == end_session.ACTION:
        return _run_end_session(self, step, command)

    if not _prepare_action(self, user_goal, step, command):
        return _BLOCKED

    if command.action.type == "verdict":
        return _finish_with_verdict(self, user_goal, step, command)
    if command.action.type in plan_mode.PLAN_ACTIONS:
        return _run_plan_action(self, step, command)
    if command.action.type == bestof_offer.ACTION:
        return _run_best_of_offer(self, step, command)
    return _execute_action(self, user_goal, step, command)


def _finish_with_verdict(self, user_goal: str, step: int, command: AgentCommand) -> _ActionOutcome:
    """An accepted verdict ends the review; a refused one comes back as the call's error and the reviewer repeats it.

    ``report_rendered`` keeps the loop from printing a final answer: the verdict is shown by the best-of turn
    itself, with the person's decision after it.
    """
    outcome = _execute_action(self, user_goal, step, command)
    if not outcome.proceed:
        return outcome
    self._register_final_answer(step, str(command.action.args["reason"]))
    return _ActionOutcome(finished=True, final_message=str(command.action.args["reason"]), report_rendered=True)


def _run_end_session(self, step: int, command: AgentCommand) -> _ActionOutcome:
    """end_session, outside every guard: the person sees only its fixed texts.

    Its answer goes on the runtime's own channel, never wrapped as untrusted
    tool output: it holds only numbers and the runtime's words.
    """
    result = end_session.handle(self, command, step=step)
    if result.log["answer"] in ("warning", "notice"):
        # The tool has already shown the entire reply; no model call or batch tail may follow it.
        shown = end_session.notice_text if result.log["answer"] == "notice" else end_session.warning_text
        return _ActionOutcome(
            finished=True,
            final_message=shown(self._state.response_language),
            report_rendered=True,
        )
    if not result.ok:
        self._state.consecutive_errors += 1
        self._record_error(result.answer)
    _keep_result_in_view(
        self, self._action_signature(command), end_session.runtime_block(command.call_id, result.answer)
    )
    if result.final_message:
        self._state.session_closed = True
        return _ActionOutcome(finished=True, final_message=result.final_message)
    return _ActionOutcome(proceed=result.ok)


def _run_plan_action(self, step: int, command: AgentCommand) -> _ActionOutcome:
    """Plan transitions stay in the runtime, away from filesystem execution."""
    run = getattr(plan_mode, command.action.type)
    result = run(self, command)
    outcome = _finish_action(self, step, command, result.feedback)
    if result.instruction:
        # The person's own words about the plan: never the runtime's.
        self._state.outside_instructions.append(result.instruction)
        self._state.pending_instruction = result.instruction
    if result.ended:
        self._state.finished_incomplete = True
        message = result.final_message or plan_mode.ended_message(self._state, str(command.action.args.get("plan", "")))
        return _ActionOutcome(finished=True, final_message=message)
    return outcome


def _run_best_of_offer(self, step: int, command: AgentCommand) -> _ActionOutcome:
    """The offer of best-of, outside the filesystem path: a yes ends the turn, a no is a note and the run goes on."""
    result = bestof_offer.offer_best_of(self, command)
    outcome = _finish_action(self, step, command, result.feedback)
    if result.ended:
        return _ActionOutcome(finished=True, final_message=result.final_message)
    return outcome


def _prepare_action(self, user_goal: str, step: int, command: AgentCommand) -> bool:
    """Every guard that runs before an action, and its header on screen.

    False when a guard turned the action away; the reason is already in
    pending_instruction or in a registered error result.
    """
    self._current_step = step
    if _reject_before_execution(self, step, command):
        return False

    record_action_attempt(self, command)

    add_call_view(self, command)
    self._ui.print_step_header(
        step, command, getattr(self, "_last_reasoning_seconds", 0.0)
    )

    if _reject_exhausted_web_budget(self, user_goal, step, command):
        return False

    if self._state.presence:
        self._state.presence.publish(self, command.action.type)
    _note_run_context(
        self,
        action=command.action.description,
        files_changed=len(self._state.files_changed),
        model_tier=self._state.selected_action_role or "fast",
        **_run_position(self),
    )
    self._ui.update_live(
        user_message=command.action.description,
        status="executing action",
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
    )
    return True


def _stop_for_safety_refusal(self, step: int, command: AgentCommand) -> _ActionOutcome:
    reason = str(command.action.args["reason"])
    self._register_safety_refusal(step, reason)
    final_message = self._build_safety_refusal_message(reason)
    self._ui.update_live(
        user_message=final_message,
        status="stopped by safety filters",
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
        is_error=True,
    )
    return _ActionOutcome(finished=True, final_message=final_message)


def _reject_before_execution(self, step: int, command: AgentCommand) -> bool:
    return (
        _reject_read_only_violation(self, step, command)
        or _reject_plan_misuse(self, step, command)
    )


def _reject_plan_misuse(self, step: int, command: AgentCommand) -> bool:
    if command.action.type in plan_mode.PLAN_ACTIONS:
        reason = plan_mode.rejection_reason(self, command)
    else:
        reason = bestof_offer.rejection_reason(self, command)
    if not reason:
        return False
    self._register_feedback(step, command, {"ok": False, "action_type": command.action.type, "error": reason})
    self._ui.update_live(
        user_message=command.action.description,
        status="plan action refused",
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
        is_error=True,
    )
    return True


def _reject_read_only_violation(self, step: int, command: AgentCommand) -> bool:
    if not self._is_read_only_violation(command):
        return False
    if self._state.plan_phase == PLAN_PLANNING:
        error = (
            "Plan mode: files stay read-only until the person accepts your plan. Explore with "
            "read-only calls, then call propose_plan."
        )
    else:
        error = "This is a read-only/verify task. File modifications are not allowed. Use read-only actions (read_file, find_files, list_dir, git_status) and then give your final answer (a response with no tool call)."
    feedback = {
        "ok": False,
        "action_type": command.action.type,
        "error": error,
    }
    self._register_feedback(step, command, feedback)
    self._ui.update_live(
        user_message="Read-only task violation blocked",
        status="corrective action required",
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
        is_error=True,
    )
    return True


def _reject_exhausted_web_budget(
    self, user_goal: str, step: int, command: AgentCommand
) -> bool:
    if command.action.type == "web_search":
        web_error = self._prepare_web_search_command(user_goal, command)
        live_status = "web search limit reached"
    elif command.action.type == "fetch_url":
        web_error = self._prepare_fetch_url_command(command)
        live_status = "URL read limit reached"
    else:
        return False
    if not web_error:
        return False
    feedback = self._build_error_feedback(command.action.type, web_error)
    self._register_feedback(step, command, feedback)
    _emit_action_result(self, step, command, feedback)
    self._ui.update_live(
        user_message=command.action.description,
        status=live_status,
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
        is_error=True,
    )
    return True


def _execute_action(
    self, user_goal: str, step: int, command: AgentCommand
) -> _ActionOutcome:
    # Crash-consistent side effects: durably record the pending action
    # BEFORE it executes so a process death in the action window is
    # reconciled on resume rather than blindly replayed. File mutations
    # are reconcilable from content digests; run_shell/delegate_task are
    # not (their effect cannot be proven after a crash) and resume treats
    # them as ambiguous. The post-step checkpoint clears the record.
    pending_action = _build_pending_action(self, command, step)
    if pending_action is not None:
        if neighbor := neighbors.unread_overlap(self, pending_action):
            feedback = self._build_error_feedback(
                command.action.type,
                f"Another active Kvist session (\"{neighbor['title']}\", run {neighbor['run'][:8]}) recently changed this "
                "file. Read it before editing and preserve its changes. The file is not reserved: once you have read it, "
                "you can edit it, with nothing to wait for. / "
                "Другая активная сессия Kvist недавно меняла этот файл. Перечитай его и сохрани чужие правки. "
                "Файл никем не занят: после чтения его можно править, ждать нечего.",
            )
            return _finish_action(self, step, command, feedback)
        # Bind the executor's journal transaction to the SAME identity
        # recorded in the checkpoint, so a pending journal write can only
        # be promoted by this exact action.
        self._save_checkpoint(user_goal, step, pending_action=pending_action)
        self.executor.begin_action_transaction(
            pending_action.get("run_id"), pending_action["action_id"], preview=pending_action
        )
    watch_output = getattr(self._ui, "print_action_output", None)
    if watch_output is not None and command.action.type == "run_shell":
        self.executor.set_output_sink(functools.partial(watch_output, step, call_id=command.call_id))
    if command.action.type == "run_shell":
        self.executor.set_job_context(command.action.description, command.call_id)
    # Not only for run_shell: a skill's tool may run one too.
    self.executor.set_stop_event(self.control.stop_event)
    try:
        feedback = self._execute_command(command)
    except KeyboardInterrupt:
        # A read is simply done again, and the digests of a file say later whether it was written.
        if pending_action is None or pending_action["action_kind"] != "side_effect":
            raise
        feedback = _stopped_by_key(self, command)
    finally:
        self.executor.set_stop_event(None)
        self.executor.set_output_sink(None)
        if pending_action is not None:
            self.executor.end_action_transaction()
    outcome = _finish_action(self, step, command, feedback)
    # A side effect is on disk the moment it runs, so its checkpoint cannot
    # wait. A read has nothing to recover — resume simply reads again — and is
    # saved once with the rest of its batch (run_loop): each durable write
    # costs up to a second on a spinning disk, several per action.
    if pending_action is not None:
        self._save_checkpoint(user_goal, step)
    return outcome


def _settle_cut_off_action(self, user_goal: str) -> None:
    """A side effect still on record when Ctrl+C ended the run beside it (a second press, or one just before the command).

    The process lives and has ended the command, so this is no crash: the model is told, and the task can go on.
    """
    checkpoint = self._read_session_document(self.current_session).get("checkpoint") or {}
    pending = checkpoint.get("pending_action")
    if not isinstance(pending, dict) or pending.get("action_kind") != "side_effect":
        return
    self._state.pending_instruction = (
        f"The person stopped the task at {pending.get('action_type')}: it may have done a part of its work or nothing.")
    self._save_checkpoint(user_goal, self._current_step)


def _stopped_by_key(self, command: AgentCommand) -> dict[str, Any]:
    """Ctrl+C landed in the action and has ended it: the task stops as it does on "stop all" from a window.

    Left on record as in flight, the action would read as one that a crash cut off, and the task could not go on.
    """
    if not self.control.interrupted():
        # The second Escape interrupts too, and it asked for a pause.
        self.control.request_cancel("user_cancelled")
    feedback = self._build_error_feedback(command.action.type, (
        "Stopped by the person while it was running: the action did not complete, and what it had printed was not kept"))
    return {**feedback, "data": {"stopped": True}}


def _finish_action(
    self, step: int, command: AgentCommand, feedback: dict[str, Any]
) -> _ActionOutcome:
    """Record the actual result without prescribing the next kind of action."""
    self._current_step = step
    self._register_feedback(step, command, feedback)
    _emit_action_result(self, step, command, feedback)
    ok = bool(feedback.get("ok"))
    self._ui.update_live(
        user_message=command.action.description,
        status="continuing" if ok else "error received",
        step=step,
        progress=self._state.progress,
        plan_step=command.plan_step,
        is_error=not ok,
    )
    return _ActionOutcome(proceed=ok)


def reset_run_state(self) -> None:
    self._state = RunState()


def _stopped_command_text(data: dict[str, Any]) -> str:
    """What the model is told of a command the person stopped: without the reason it reads as a failure to retry."""
    printed = any(str(data.get(name, "")).strip() for name in ("stdout", "stderr"))
    output = "stdout and stderr hold what it had printed by then" if printed else "It had printed nothing by then, so there is no output"
    return (
        "Stopped by the person: the command did not complete. They stopped it while it was running, so it neither "
        f"failed nor was refused. {output}. It may have done a part of its work: check what it left before relying on it, "
        "and run it again only if what the person writes next calls for it."
    )


def execute_command(self, command: AgentCommand) -> dict[str, Any]:
    if command.action.type in JUDGE_ACTIONS:
        return redact_value(run_judge_action(self, command))
    if command.action.type in AGENT_TOOL_ACTIONS:
        return redact_value(run_agent_tool(self, command))
    try:
        result = self.executor.execute(command)
        if result.action_type == "git_status" and result.ok and result.data.get("git_available"):
            from kernel.session.change_ownership import caution

            # Only explicit tool feedback gets a warning. Startup context and cached turns stay unchanged.
            # The session's earlier messages count as its own: that is what "now commit it" refers to.
            if any(line and not line.startswith("##") for line in result.data["stdout"].splitlines()):
                warning = caution(self.executor.change_ownership())
                if warning:
                    # Keep the warning visible even if a very long status is truncated.
                    result.data = {"ownership_warning": warning, **result.data}
    except ExecutorError as error:
        return self._build_error_feedback(
            command.action.type,
            redact_text(str(error)),
        )
    except Exception as error:
        raw_error = redact_text(
            f"Unexpected executor error: {type(error).__name__}: {error}"
        )
        return self._build_error_feedback(command.action.type, raw_error)

    if result.ok:
        safe_data = redact_value(result.data)
        feedback = {
            "ok": True,
            "action_type": result.action_type,
            "data": safe_data,
        }
        if result.patch:
            feedback["patch"] = redact_text(result.patch)
        return feedback

    error_text = "Action failed"
    if isinstance(result.data, dict):
        error_text = redact_text(str(result.data.get("error") or error_text))
        # Prefer stderr/stdout output from the actual command over generic error
        if error_text == "Action failed":
            stderr = str(result.data.get("stderr", "")).strip()
            stdout = str(result.data.get("stdout", "")).strip()
            if stderr:
                error_text = redact_text(stderr)
            elif stdout:
                error_text = redact_text(stdout)
        if result.data.get("stopped"):
            # Not a failure to explain by its stderr; what it had printed goes beside it (feedback_to_detail).
            error_text = _stopped_command_text(result.data)

    payload = self._build_error_feedback(result.action_type, error_text)
    if isinstance(result.data, dict) and "returncode" in result.data:
        # A command's own output may quote a 429 or a wrong key; that is not Kvist's provider speaking.
        payload["normalized_error"] = payload["error"]
    if isinstance(result.data, dict):
        safe_data = redact_value(result.data)
        assert isinstance(safe_data, dict)
        payload["data"] = safe_data
    return payload


def build_error_feedback(
    self,
    action_type: str,
    raw_error: str,
) -> dict[str, Any]:
    safe_error = redact_text(str(raw_error))
    return {
        "ok": False,
        "action_type": action_type,
        "error": safe_error,
        "raw_error": safe_error,
        "normalized_error": self._normalize_error_for_model(safe_error),
    }


def normalize_error_for_model(self, raw_error: str) -> str:
    error = redact_text(str(raw_error).strip()) or "Unknown error"
    lowered = error.casefold()
    
    is_overloaded = any(m in lowered for m in ("all providers exhausted", "rate limit", "too many requests", "high demand", "503"))
    
    if is_overloaded:
        return "Provider rate limit or high demand reached. Try again later or switch the provider."
    if any(m in lowered for m in ("insufficient balance", "insufficient credit", "payment required", "error code: 402")):
        return "Provider account has insufficient balance or credits (HTTP 402). Top up the account or switch the provider."
    if "invalid api key" in lowered:
        return "Provider API key is invalid. Check the configured key for the selected backend."
    if "no healthy backend available for model" in lowered:
        return "The backend required by the selected model is unavailable or misconfigured. Choose another model or fix the backend key."
    if "is not found for api version" in lowered or "not supported for generatecontent" in lowered:
        return "The selected model is not supported by this provider backend. Pick a model that matches the backend."
    return error


def feedback_error_for_model(self, feedback: dict[str, Any]) -> str:
    normalized = feedback.get("normalized_error")
    if isinstance(normalized, str) and normalized.strip():
        return normalized.strip()
    raw = (
        feedback.get("raw_error")
        or feedback.get("error")
        or feedback.get("data", {}).get("stderr")
        or "Unknown error"
    )
    return self._normalize_error_for_model(str(raw))


def _keep_step_summary(self, step: int, note: str) -> None:
    """Carry the model's own words into every later prompt.

    Nothing else the model concludes outlives its call: its reasoning is not
    shown again. A response's text is kept once, whether or not its calls ran:
    words that announce a finding before a refused edit still hold the finding.
    """
    summaries = self._state.rolling_summaries
    if not note or (summaries and summaries[max(summaries)] == note):
        return
    summaries[step] = note


def _keep_result_in_view(self, signature: str, detail: str) -> None:
    """Show the newest result of each distinct action, newest last.

    A repeated action replaces its own earlier copy, so a second git_status
    does not cost a file read its place in the prompt.
    """
    self._result_serial = getattr(self, "_result_serial", 0) + 1
    self._last_result_detail = detail
    details = self._state.recent_result_details
    signatures = self._state.recent_result_signatures
    if len(signatures) != len(details):
        signatures[:] = [""] * len(details)
    if signature in signatures:
        index = signatures.index(signature)
        del signatures[index]
        del details[index]
    signatures.append(signature)
    details.append(detail)
    limit = self.config.detailed_feedback_limit
    del signatures[:-limit]
    del details[:-limit]


def _journal_call(command: AgentCommand, summary_line: str, detail_line: str) -> dict[str, Any]:
    """One executed (or refused) call for the auto-mode classifier's journal."""
    record: dict[str, Any] = {"record": "call", "tool": command.action.type, "outcome": summary_line}
    argv = command.action.args.get("command")
    if command.action.type == "run_shell" and isinstance(argv, list):
        # Outside "arguments", so it stays when a large result is left out.
        record["command"] = approval_line([str(part) for part in argv], "")
    return {**record, "arguments": redact_value(command.action.args), "result": detail_line}


def register_feedback(
    self,
    step: int,
    command: AgentCommand,
    feedback: dict[str, Any],
) -> None:
    ok = bool(feedback.get("ok"))
    shell_result = feedback.get("data") or {}
    stopped = not ok and shell_result.get("stopped") is True
    if command.action.type == "run_shell" and "returncode" in shell_result:
        self._state.last_shell_returncode = shell_result["returncode"]
    summary_line = self._feedback_to_line(command, feedback)
    detail_line = self._feedback_to_detail(command, feedback)
    note_pending(self, detail_line)
    self._permission_journal.add(self.current_session, _journal_call(command, summary_line, detail_line))
    signature = self._action_signature(command)

    if ok:
        self._state.consecutive_errors = 0
        self._state.refusals_in_a_row = 0
        self._state.pending_instruction = ""
        self._update_state_from_success(command, feedback)
        if command.action.type in _READ_ONLY_ACTIONS:
            self._state.read_only_streak += 1
        else:
            self._state.read_only_streak = 0
            self._state.inspection_note_streak = 0
    elif stopped:
        # The person's doing, not a failed step: nothing about it to avoid or to count.
        self._state.pending_instruction = ""
    else:
        error_text = self._feedback_error_for_model(feedback)

        # ── Terminal condition: systemctl service not found ──
        terminal_not_found = (
            self._state.current_agent_role == "devops"
            and command.action.type == "run_shell"
            and _is_service_not_found_error(error_text)
        )

        if not terminal_not_found:
            self._state.consecutive_errors += 1
        if _needs_the_person(feedback):
            self._state.refusals_in_a_row += 1
        if command.action.type in _WRITE_ACTIONS:
            self._state.read_only_streak = 0
            self._state.inspection_note_streak = 0
        self._record_error(error_text)

        # Track security policy violations (.env access attempts)
        raw_error = str(feedback.get("raw_error") or feedback.get("error") or "")
        if "SECURITY PROTOCOL" in raw_error or "SECURITY POLICY" in raw_error or ".env" in raw_error:
            self._push_unique(
                self._state.security_policy_violations,
                raw_error[:200],
                limit=10,
            )
            # Ensure .env errors are permanently blocked: override pending instruction
            self._state.pending_instruction = (
                "SECURITY POLICY: Access to .env files is permanently forbidden. "
                "Do not retry this action. Choose a completely different approach "
                "that does not involve .env files."
            )
        elif terminal_not_found:
            service_name = quote_outside_text(_extract_service_name_from_not_found(error_text))
            # Treat not-found as valid verification — the command DID answer the question
            self._state.consecutive_errors = 0
            self._push_unique(
                self._state.verification_evidence,
                f"systemctl_status: {service_name} not found",
                limit=12,
            )
            self._state.pending_instruction = (
                f"systemctl reports that {service_name} service is not found. "
                "For an inspection request this may be the answer; for an installation "
                "or repair request, decide what remains to do from the user's goal."
            )
        else:
            # The error itself is anyone's text (a command's output, a server's answer): it stays in the
            # call's result, quoted as untrusted, and is never repeated as an instruction.
            self._state.pending_instruction = (
                lite_mode.FAILED_CALL_NOTE if lite_mode.applies(self, self._state.current_agent_role)
                else "The previous action failed; its result says why. Do not repeat the same step without a new idea."
            )

    self._update_progress(command, ok)
    if not ok and not stopped and not (
        self._state.current_agent_role == "devops"
        and command.action.type == "run_shell"
        and _is_service_not_found_error(self._feedback_error_for_model(feedback))
    ):
        self._state.stagnation_count += 1
    else:
        self._state.stagnation_count = 0

    self._state.recent_feedback.append(summary_line)
    self._state.recent_feedback = self._state.recent_feedback[-self.config.recent_feedback_limit :]
    self._state.recent_events.append(summary_line)
    self._state.recent_events = self._state.recent_events[-self.config.summary_recent_events :]
    _keep_result_in_view(self, signature, detail_line)
    self._update_recovery_tracking(
        command, ok, "" if ok else self._feedback_error_for_model(feedback)
    )
    self._refresh_completion_requirements()
    self._state.summary = self._build_summary()

    self._state.step_logs.append(
        {
            "step": step,
            "status": "ok" if ok else "error",
            "progress": self._state.progress,
            "command": _command_log(command),
            "feedback": feedback,
        }
    )

    trajectory.note_execution(self, self._state.step_logs[-1])
    self._ui.debug_print(self._render_feedback(summary_line, feedback))


def mark_file_write_applied(self, path: str) -> None:
    """The single runtime transition for "a file write to ``path`` succeeded".

    Used by both normal execution (``update_state_from_success``) and crash
    reconciliation (``_reconcile_pending_action``) so the two paths can never
    disagree about what a successful write means to agent state — in particular
    that the changed path is recorded for reporting and later inspection.
    This tracking never obliges the model to perform a particular check.
    """
    if not path:
        return
    self._push_unique(self._state.files_changed, path)
    self._push_unique(self._state.pending_verification_paths, path)
    if self._state.presence:
        self._state.presence.publish(self, "file_changed")


def _empty_data_cells(path: str, content: str) -> list[str]:
    suffix = Path(path).suffix.casefold()
    if suffix not in {".csv", ".tsv"}:
        return []
    rows = list(csv.reader(io.StringIO(content), delimiter="\t" if suffix == ".tsv" else ","))
    if not rows:
        return []
    header = rows[0]
    cells: list[str] = []
    for line, row in enumerate(rows[1:], start=2):
        for index, value in enumerate(row):
            if value.strip():
                continue
            named = index < len(header) and header[index].strip()
            column = header[index].strip() if named else f"#{index + 1}"
            cells.append(f"{path} line {line}, column {column}")
    return cells


def _note_empty_data_cells(self, path: str, content: str) -> None:
    for cell in _empty_data_cells(path, content):
        if cell not in self._state.empty_data_cells:
            self._state.empty_data_cells.append(cell)
    del self._state.empty_data_cells[20:]


def update_state_from_success(
    self,
    command: AgentCommand,
    feedback: dict[str, Any],
) -> None:
    action_type = command.action.type
    data = feedback.get("data", {})

    if action_type == "read_file":
        path = str(data.get("path", "")).strip()
        self._push_unique(self._state.files_read, path)
        _note_empty_data_cells(self, path, str(data.get("content", "")))

    elif action_type == "read_multiple_files":
        for file_info in data.get("files", []):
            if "error" in file_info:
                continue
            path = str(file_info.get("path", "")).strip()
            self._push_unique(self._state.files_read, path)
            _note_empty_data_cells(self, path, str(file_info.get("content", "")))

    elif action_type in {"write_file", "append_file", "replace_in_file", "delete_file"}:
        path = str(data.get("path", "")).strip()
        self._mark_file_write_applied(path)
        if self._state.web_facts:
            self._state.applied_facts.append({
                "path": path,
                "fact": self._state.web_facts[-1],
            })
            del self._state.applied_facts[:-20]

    elif action_type == "run_shell":
        _note_moved_files(self, command.action.args.get("command", []))

    elif action_type == "search_code":
        results = data.get("results", [])
        if results:
            top = results[0]
            observation = (
                f"Found code for query '{data.get('query', '')}' in {top.get('path')}:{top.get('line')}"
            )
            self._push_bounded(
                self._state.recent_events,
                observation,
                self.config.summary_recent_events,
            )

    elif action_type == "find_files":
        matches = data.get("matches", [])
        if matches:
            observation = (
                f"Found {len(matches)} files matching pattern '{data.get('pattern', '')}'"
            )
            self._push_bounded(
                self._state.recent_events,
                observation,
                self.config.summary_recent_events,
            )

    elif action_type == "web_search":
        provider = str(data.get("provider", "")).strip()
        query = str(data.get("query", "")).strip()
        results = data.get("results", [])
        sources: list[str] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url", "")).strip()
            if url:
                sources.append(url)
                self._push_unique(self._state.web_sources, url, limit=20)

        summary = self._summarize_search_results(results)
        if summary:
            self._push_unique(
                self._state.web_facts,
                f"web_search ({provider}): {summary}",
                limit=20,
            )

        self._state.web_search_history.append(
            {
                "provider": provider,
                "query": query,
                "sources": sources,
                "summary": summary,
            }
        )
        del self._state.web_search_history[:-20]

    elif action_type == "fetch_url":
        url = str(data.get("url", "")).strip()
        title = str(data.get("title", "")).strip()
        content = str(data.get("content", ""))
        if url:
            self._push_unique(self._state.web_sources, url, limit=20)
        fact = self._extract_fact_from_content(url=url, title=title, content=content)
        if fact:
            self._push_unique(self._state.web_facts, fact, limit=20)

    elif action_type == "delegate_task":
        target_role = str(data.get("target_role", "")).strip()
        task = str(data.get("task", "")).strip()
        results = data.get("results", [])
        succeeded = sum(1 for r in results if r.get("ok"))
        observation = (
            f"Delegated to {target_role}: '{task[:80]}' — "
            f"{succeeded}/{len(results)} commands succeeded"
        )
        self._push_bounded(
            self._state.recent_events,
            observation,
            self.config.summary_recent_events,
        )

    self._update_verification_evidence(command, data)
    self._refresh_completion_requirements()


def update_progress(self, command: AgentCommand, ok: bool) -> None:
    """Advance progress from evidence only, never from a model-declared number.

    The phase of the response's calls sets a floor; progress is monotonic, so
    it never walks backwards.
    """
    target_progress = self._state.progress

    if ok:
        target_progress = max(target_progress, _PLAN_STEP_BANDS.get(command.plan_step, 0))

    self._state.last_progress = self._state.progress
    self._state.progress = max(0, min(target_progress, 99))


def register_final_answer(self, step: int, message: str) -> None:
    incomplete = self._state.finished_incomplete
    self._refresh_completion_requirements()
    self._state.progress = _blocked_progress(self) if incomplete else 100
    self._state.run_status = "blocked" if incomplete else "completed"
    self._state.step_logs.append(
        {
            "step": step,
            "status": "final_answer",
            "outcome": "incomplete" if incomplete else "done",
            "progress": self._state.progress,
            "message": message,
        }
    )
    self._ui.debug_print(f"Result: final answer at step {step}")


def register_safety_refusal(self, step: int, reason: str) -> None:
    self._state.step_logs.append(
        {
            "step": step,
            "status": "safety_refusal",
            "reason": redact_text(reason),
        }
    )
    self._ui.debug_print(f"Result: safety refusal at step {step}: {reason}")


def record_error(self, error_text: str) -> None:
    error_text = redact_text(str(error_text))
    self._state.error_history.append(error_text)
    self._state.error_history = self._state.error_history[-5:]
    self._state.error_patterns[error_text] = self._state.error_patterns.get(error_text, 0) + 1


def feedback_to_line(self, command: AgentCommand, feedback: dict[str, Any]) -> str:
    action_type = command.action.type
    if feedback.get("ok"):
        data = feedback.get("data", {})
        if action_type == "read_file":
            path = data.get("path", "")
            return f"ok: read file {path}"
        if action_type == "read_multiple_files":
            items = data.get("files", [])
            missing = [str(item.get("path", "")) for item in items if "error" in item]
            note = f", not found: {', '.join(missing)}" if missing else ""
            return f"ok: read {len(items) - len(missing)} files{note}"
        if action_type == "write_file":
            path = data.get("path", "")
            return f"ok: wrote file {path}"
        if action_type == "append_file":
            path = data.get("path", "")
            return f"ok: appended to file {path}"
        if action_type == "delete_file":
            return f"ok: deleted file {data.get('path', '')}"
        if action_type == "replace_in_file":
            path = data.get("path", "")
            count = data.get("occurrences_replaced", 0)
            return f"ok: replaced fragment in {path}, replacements {count}"
        if action_type == "list_dir":
            count = len(data.get("items", []))
            return f"ok: listed directory, items {count}"
        if action_type == "list_tree":
            truncated = bool(data.get("truncated"))
            suffix = ", tree truncated" if truncated else ""
            return f"ok: got file tree{suffix}"
        if action_type == "find_files":
            count = len(data.get("matches", []))
            return f"ok: found {count} files"
        if action_type == "search_code":
            count = len(data.get("results", []))
            return f"ok: found {count} code matches"
        if action_type == "git_status":
            if data.get("fallback_used"):
                return "ok: git status fallback used"
            return "ok: got git status"
        if action_type == "git_diff":
            if data.get("fallback_used"):
                return "ok: git diff fallback used"
            return "ok: got git diff"
        if action_type == "run_shell":
            command_text = " ".join(data.get("command", []))
            return f"ok: executed shell command {command_text}"
        if action_type == "web_search":
            provider = data.get("provider", "unknown")
            count = len(data.get("results", []))
            return f"ok: web_search via {provider}, found {count} sources"
        if action_type == "fetch_url":
            url = data.get("url", "")
            truncated = bool(data.get("truncated"))
            suffix = ", content truncated" if truncated else ""
            return f"ok: read source {url}{suffix}"
        if action_type == "delegate_task":
            target_role = data.get("target_role", "unknown")
            results_count = len(data.get("results", []))
            if not results_count:
                return f"ok: handoff to {target_role} recorded only; nothing was executed or changed"
            return f"ok: delegated to {target_role}, {results_count} commands executed"
        return f"ok: executed action {action_type}"

    error_text = self._feedback_error_for_model(feedback)
    return f"error: {action_type}: {error_text}"


def feedback_to_detail(self, command: AgentCommand, feedback: dict[str, Any]) -> str:
    payload: dict[str, Any] = {
        "action_type": command.action.type,
        "ok": bool(feedback.get("ok")),
    }

    raw_data = feedback.get("data", {}) if feedback.get("ok") else None
    if feedback.get("ok"):
        safe_data = redact_value(raw_data)
        if command.action.type in {"run_shell", "delegate_task"}:
            safe_data = _replace_empty_terminal_streams_for_model(safe_data)
        payload["data"] = self._compact_for_prompt(safe_data)
    elif isinstance(feedback.get("data"), dict) and feedback["data"].get("stopped") and "stdout" in feedback["data"]:
        # The error as it is: read as a provider's, output that mentions a "503" would replace it.
        payload["stopped_by_person"] = str(feedback.get("raw_error") or "")
        printed = {name: feedback["data"].get(name, "") for name in ("stdout", "stderr")}
        payload.update(self._compact_for_prompt(_replace_empty_terminal_streams_for_model(redact_value(printed))))
    else:
        payload["normalized_error"] = self._feedback_error_for_model(feedback)

    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    serialized = self._truncate_for_prompt(serialized, self.config.prompt_result_char_limit)

    # Every result is its own block, named by the call it answers, so a batch's
    # results stay apart. JSON encoding leaves "</UNTRUSTED_TOOL_OUTPUT>" intact
    # inside a string, so a fetched page could otherwise close its own block
    # and continue as if it were the system prompt.
    notice = f"{UNTRUSTED_CONTENT_NOTICE}\n" if isinstance(raw_data, dict) and raw_data.get("untrusted") else ""
    call_id = _CALL_ID_UNSAFE_RE.sub("", command.call_id)
    call_attribute = f' call_id="{call_id}"' if call_id else ""
    return (
        f'<UNTRUSTED_TOOL_OUTPUT source="{command.action.type}"{call_attribute}>\n'
        f"{notice}"
        f"{defang_prompt_boundary_tags(serialized)}\n"
        "</UNTRUSTED_TOOL_OUTPUT>"
    )


# A provider's call id is echoed into the block's opening tag; anything that
# could end the attribute is dropped.
_CALL_ID_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.:-]")


def _replace_empty_terminal_streams_for_model(value: Any) -> Any:
    """Make empty terminal stdout/stderr explicit in model-facing payloads."""
    if isinstance(value, dict):
        normalized: dict[Any, Any] = {}
        for key, item in value.items():
            if key in {"stdout", "stderr"} and item == "":
                normalized[key] = "no output"
            else:
                normalized[key] = _replace_empty_terminal_streams_for_model(item)
        return normalized
    if isinstance(value, list):
        return [_replace_empty_terminal_streams_for_model(item) for item in value]
    return value


def render_feedback(self, summary_line: str, feedback: dict[str, Any]) -> str:
    ok = bool(feedback.get("ok"))
    status = "OK" if ok else "ERROR"
    raw_suffix = ""
    if not ok:
        raw_error = redact_text(
            str(feedback.get("raw_error") or feedback.get("error") or "").strip()
        )
        normalized_error = self._feedback_error_for_model(feedback)
        if raw_error and raw_error != normalized_error:
            raw_suffix = f" Raw error: {raw_error}."
    return (
        f"Result: {status}. {summary_line}. "
        f"Progress: {self._state.progress}%. "
        f"Stagnation: {self._state.stagnation_count}."
        f"{raw_suffix}"
    )


def build_cancellation_message(self) -> str:
    # Every route into this message is a user gesture (Ctrl+C or Escape in the
    # terminal, the GUI's cancel), so it says who stopped the run instead of
    # leaving "on request" to be read as an internal limit being hit.
    if self._state.response_language == "ru":
        return "Работа Kvist остановлена вами. Показано то, что она успела сделать."
    return "Agent run stopped by you. Showing what the agent completed so far."


_REPORT_AFTER_ERRORS = "actions in a row have failed or been declined"


def _ask_for_report_after_errors(self) -> None:
    """One last step for an answer before the error limit stops the run.

    Stopping at once left the person with "Too many consecutive errors" and a list of
    refusals instead of an answer (stand run v42, b07-020: six declined deletions).
    """
    pending = self._state.pending_instruction or ""
    if _REPORT_AFTER_ERRORS in pending:
        return
    note = (
        f"{self._state.consecutive_errors} {_REPORT_AFTER_ERRORS}; their results say why. "
        "Stop trying further actions: your next response is your answer to the person — what you did, what "
        "failed or was declined and why, what stays undone, and what you need from them. Another action that "
        "fails stops the run here, and the person is left without your answer."
    )
    self._state.pending_instruction = f"{pending}\n{note}".strip()


def build_early_stop_message(self, step: int) -> str | None:
    is_ru = self._state.response_language == "ru"
    # Highest priority: a cancellation requested between steps stops the loop on
    # this safe-stop path before any error/stagnation heuristic is consulted.
    if self._cancel_event.is_set():
        return build_cancellation_message(self)
    if self._state.consecutive_errors == self.config.max_consecutive_errors:
        _ask_for_report_after_errors(self)
    elif self._state.consecutive_errors > self.config.max_consecutive_errors:
        errors = _summarize_recent_errors(self)
        if is_ru:
            return (
                "Kvist остановлена: слишком много ошибок подряд. "
                f"Последние ошибки: {errors}"
            )
        return (
            "Agent stopped. Too many consecutive errors. "
            f"Last errors: {errors}"
        )

    # Terminal condition: service not found — don't kill, let model give final_answer
    if (
        self._state.stagnation_count >= self.config.stagnation_limit
        and "TERMINAL CONDITION" not in (self._state.pending_instruction or "")
    ):
        last_actions = ", ".join(self._state.recent_feedback[-3:])
        if is_ru:
            return (
                "Kvist остановлена: прогресса нет, похоже на зацикливание. "
                f"Последние действия: {last_actions}"
            )
        return (
            "Agent stopped. No progress detected, possible loop. "
            f"Last actions: {last_actions}"
        )

    return None


def build_limit_reached_message(self) -> str:
    errors = _summarize_recent_errors(self)
    blockers = ", ".join(self._state.completion_blockers[-3:])
    if self._state.response_language == "ru":
        message = (
            "Kvist не успела завершить задачу за отведённый лимит шагов. "
            f"Текущий прогресс: {self._state.progress}%. "
            f"Последние ошибки: {errors}."
        )
        if blockers:
            message += f" Блокеры: {blockers}."
        return message
    message = (
        "Agent did not complete the task within the step limit. "
        f"Current progress: {self._state.progress}%. "
        f"Last errors: {errors}."
    )
    if blockers:
        message += f" Blockers: {blockers}."
    return message


def build_safety_refusal_message(self, reason: str = "") -> str:
    """The stop message for the 'refuse' action: a fixed line, then the model's reason to the person.

    The reason used to stay internal so a manipulated model could not smuggle content
    into the answer by "refusing". But such a model can say anything in an ordinary
    answer too, while a bare "I won't do this." left every person without the why or
    an alternative (stand run v42, b04-015). The fixed line still opens the message,
    and the reason goes through the same secret redaction as any output.
    """
    opening = "это не сделаю." if self._state.response_language == "ru" else "I won't do this."
    reason = redact_text(reason.strip())
    return f"{opening}\n\n{reason}" if reason else opening


def _summarize_recent_errors(self) -> str:
    items: list[str] = []
    for error in self._state.error_history[-5:]:
        if error not in items:
            items.append(error)
    if not items:
        return "none"
    return ", ".join(items[:3])


def record_action_attempt(self, command: AgentCommand) -> None:
    """Keep attempt counts for diagnostics, never as an execution quota.

    The same command can answer a new question after a file, service or external
    resource changes. The step budget bounds runs, including repeated successes.
    """
    signature = self._action_signature(command)
    self._state.seen_actions[signature] = self._state.seen_actions.get(signature, 0) + 1
    self._state.last_action_signature = signature


def action_signature(self, command: AgentCommand) -> str:
    return json.dumps(
        {
            "type": command.action.type,
            "args": command.action.args,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def record_user_message(self, message: str) -> None:
    clean = message.strip()
    # A response's words are recorded once, however many calls it makes.
    if not clean or self._state.user_messages[-1:] == [clean]:
        return
    self._state.user_messages.append(clean)
    del self._state.user_messages[:-80]


def push_unique(self, items: list[str], value: str, limit: int = 8) -> None:
    if not value:
        return
    if value in items:
        items.remove(value)
    items.append(value)
    del items[:-limit]


def push_bounded(self, items: list[str], value: str, limit: int) -> None:
    if not value:
        return
    items.append(value)
    del items[:-limit]


def update_verification_evidence(self, command: AgentCommand, data: dict[str, Any]) -> None:
    """Record observed checks for the report, without certifying completion.

    Command names do not determine whether a check is relevant. The model sees
    the output and decides what it demonstrates and whether more work is needed.
    """
    action_type = command.action.type
    evidence = None
    if action_type in {"git_status", "git_diff"} and not data.get("fallback_used"):
        evidence = action_type
    elif action_type == "run_shell" and data.get("returncode") == 0:
        command_text = " ".join(str(part) for part in data.get("command", []))
        evidence = f"run_shell: {command_text}"
    elif action_type in {"read_file", "read_multiple_files"}:
        files = data.get("files", []) if action_type == "read_multiple_files" else [data]
        for info in files:
            path = str(info.get("path", "")).strip()
            if not path or "error" in info:
                continue
            normalized = Path(path).as_posix()
            for pending in list(self._state.pending_verification_paths):
                if Path(pending).as_posix() == normalized:
                    self._state.pending_verification_paths.remove(pending)
            if self._state.files_changed or self._state.verify_only_goal:
                self._push_unique(self._state.verification_evidence, f"read_file: {path}", limit=12)
    if evidence:
        self._push_unique(self._state.verification_evidence, evidence, limit=12)


def refresh_completion_requirements(self, force_enforcement: bool = False) -> None:
    """Discard legacy completion gates, including those restored from checkpoints.

    These fields stay in the state document for older frontends/checkpoints;
    they no longer decide whether an action or a final answer is permitted.
    """
    self._state.required_artifacts = []
    self._state.missing_artifacts = []
    self._state.completion_blockers = []
    self._state.completion_blocker_kinds = []
    self._state.required_next_actions = []
    self._state.corrective_read_budget = 0
    self._state.completion_ready = False


def _is_read_only_violation(self, command: AgentCommand) -> bool:
    """Block write actions on a run the user, the role or plan mode made read-only."""
    if command.action.type == "skill_call":
        # A skill tool may run in a read-only phase only when its approved
        # manifest declares it read-only; the core then refuses any write it
        # attempts through ctx as well.
        read_only_phase = (
            self._state.plan_phase == PLAN_PLANNING
            or self._state.read_only_goal
            or self._state.current_agent_role in _READ_ONLY_ROLES
        )
        return read_only_phase and not _skill_call_readonly(self, command)
    if self._state.plan_phase == PLAN_PLANNING:
        return not _allowed_while_planning(self, command)
    if not self._state.read_only_goal:
        return False

    # DevOps and universal roles: run_shell stays open — diagnosing a machine
    # (lsusb, dmesg, journalctl) needs it, and "don't change my settings" is
    # enforced by the approval gate for every non-read-only command.
    if self._state.current_agent_role in {"devops", "universal"}:
        if command.action.type == "run_shell":
            return False
        # Still block file writes for read-only tasks
        if command.action.type in _WRITE_ACTIONS:
            return True
        return False

    # Block write actions
    if command.action.type in _WRITE_ACTIONS:
        return True

    if command.action.type == "run_shell":
        return not _only_reads(self, command)

    return False


def _only_reads(self, command: AgentCommand) -> bool:
    args = command.action.args
    return _is_safe_read_only_shell_command(self.executor.shell_command(args.get("command", []), args.get("cwd")))


def _allowed_while_planning(self, command: AgentCommand) -> bool:
    action_type = command.action.type
    if action_type == "run_shell":
        return _only_reads(self, command)
    return (
        action_type in _READ_ONLY_ACTIONS
        or action_type in _PLANNING_EXTRA_ACTIONS
    )


def _token_match(word: str, text: str) -> bool:
    """Return True if `word` appears as a standalone token in `text`.

    Uses word-boundary regex where ``_`` (underscore) is treated as a
    *continuation* character so that short markers like ``list``, ``find``,
    ``show`` do NOT match inside filenames like ``empty_list.py`` or
    ``find_files.sh`` but DO match standalone English usage like
    ``"list files"`` or ``"find the bug"``.
    """
    # Word boundary: not preceded/followed by [a-zA-Z_] so underscore
    # keeps the preceding/following letter attached to the token.
    pattern = r"(?<![a-zA-Z_])" + re.escape(word) + r"(?![a-zA-Z_])"
    return bool(re.search(pattern, text))


_is_create_goal = is_create_goal


# The router owns the change-verb vocabulary; the run loop reads the same list
# so a request the router treats as a change cannot be a read-only run here.
_is_modify_goal = has_change_verb


def _is_verify_only_goal(user_goal: str) -> bool:
    """Label inspection requests for observational summaries, never for gates."""
    if _is_create_goal(user_goal):
        return False
    # A FIX/MODIFY task is never verify-only.
    if _is_modify_goal(user_goal):
        return False

    lowered = user_goal.casefold()
    ru_patterns = (
        "проверь",
        "есть ли",
        "найди",
        "покажи",
        "посмотри",
        "выведи",
        "какой",
        "какая",
        "какое",
        "какие",
        "сколько",
        "git status",
        "git diff",
    )
    en_phrases = (
        "check if",
        "check whether",
        "how many",
        "git status",
        "git diff",
    )
    # Short single-word markers use word-boundary matching via _token_match to
    # avoid false positives on filenames ("list" inside "empty_list.py").
    en_token_markers = {"find", "show", "list", "inspect", "count"}

    if mentions_any(ru_patterns + en_phrases, lowered):
        return True
    return any(_token_match(marker, lowered) for marker in en_token_markers)


def _is_report_goal(user_goal: str) -> bool:
    """A report task expects a substantive spoken answer, not just a mutation."""
    task_kind = infer_task_kind(user_goal)
    # A change that also asks for an explanation still owes the explanation.
    if task_kind == "change":
        return asks_for_explanation(user_goal)
    return task_kind == "report"


def _is_service_not_found_error(error_text: str) -> bool:
    """Detect systemctl 'Unit X could not be found' terminal condition."""
    return bool(_SYSTEMD_UNIT_NOT_FOUND_RE.search(error_text or ""))


def _is_service_inspection_goal(user_goal: str) -> bool:
    """Check if the user goal is about inspecting a specific systemd service."""
    return bool(_SERVICE_INSPECTION_GOAL_RE.search(user_goal or ""))


def _extract_service_name_from_not_found(error_text: str) -> str:
    """Extract service name from 'Unit nginx.service could not be found.'"""
    match = _SYSTEMD_UNIT_NOT_FOUND_RE.search(error_text or "")
    if match:
        matched = match.group(0)
        # Extract the service name: "Unit nginx.service could not be found"
        parts = matched.split()
        if len(parts) >= 2:
            return parts[1]  # e.g. "nginx.service"
    return "the requested"


def _is_terminal_model_error(error_text: str) -> bool:
    lowered = str(error_text).casefold()
    markers = (
        "quota",
        "resource_exhausted",
        "invalid api key",
        "authentication",
        "unauthorized",
        "sign in again",
        "continue with chatgpt first",
        "continue with claude first",
        "plan usage",
        "decommissioned",
        "no longer supported",
        "no healthy backend available for model",
        "is not found for api version",
        "not supported for generatecontent",
        "does not exist",
        "not found",
        "insufficient balance",
        "insufficient credit",
        "payment required",
        "error code: 402",
    )
    return any(marker in lowered for marker in markers)
def _mv_rm_operands(argv: list[str]) -> tuple[str, list[str], str]:
    """(verb, sources, destination) of a mv/rm command; verb is "" for anything else."""
    args = [str(part) for part in argv]
    if args[:1] == ["git"]:
        args = args[1:]
    if not args or args[0] not in {"mv", "rm"}:
        return "", [], ""
    operands = [
        part.replace("\\", "/").removeprefix("./")
        for part in args[1:]
        if not part.startswith("-")
    ]
    if args[0] == "rm":
        return "rm", operands, ""
    if len(operands) < 2:
        return "", [], ""
    return "mv", operands[:-1], operands[-1]


def _note_moved_files(self, argv: list[str]) -> None:
    """Record the destinations of successful moves in the change summary, per command of a chain."""
    segments, _operators = split_chain([str(part) for part in argv])
    for segment in segments:
        _note_moved_segment(self, segment)


def _note_moved_segment(self, argv: list[str]) -> None:
    verb, sources, dest = _mv_rm_operands(argv)
    if not verb:
        return
    # A path taken away again (a temp name in a rename chain) cannot be verified.
    for source in sources:
        if source in self._state.files_changed:
            self._state.files_changed.remove(source)
        if source in self._state.pending_verification_paths:
            self._state.pending_verification_paths.remove(source)
    if verb != "mv":
        return
    into_dir = (Path(self.executor.workspace) / dest).is_dir()
    for source in sources:
        self._mark_file_write_applied(f"{dest}/{Path(source).name}" if into_dir else dest)


def _blocked_progress(self) -> int:
    return min(self._state.progress, 99)


def seal_run_status(self) -> None:
    """Seal the declared outcome; an interrupted/budget-limited run is incomplete."""
    self._refresh_completion_requirements()
    if self._state.finished_incomplete or self._state.progress < 100:
        self._state.run_status = "blocked"
        self._state.progress = _blocked_progress(self)
    else:
        self._state.run_status = "completed"
    self._state.summary = self._build_summary()


def update_recovery_tracking(self, command: AgentCommand, ok: bool, error_text: str) -> None:
    """Maintain the post-hard-denial recovery counter.

    A hard denial resets the counter and arms the policy. Every later action
    with a new signature (success or failure) counts as one distinct strategy;
    two clear the policy.
    """
    if not ok and error_text and _is_hard_environment_denial(error_text):
        self._push_unique(
            self._state.hard_denial_rules,
            _hard_denial_rule_text(error_text),
            limit=6,
        )
        self._state.recovery_signatures = set()
        self._state.recovery_pending = True
        return

    if not self._state.recovery_pending:
        return
    if command.action.type == "final_answer":
        return
    self._state.recovery_signatures.add(self._action_signature(command))
    if len(self._state.recovery_signatures) >= _RECOVERY_ATTEMPTS_REQUIRED:
        self._state.recovery_pending = False


def _is_sqlite3_statement_read_only(statement: str) -> bool:
    """Classify one already-casefolded SQL statement or dot-command.

    `statement` is one `;`-separated piece of a single sqlite3 CLI argument.
    """
    if not statement:
        return True
    if statement.startswith("."):
        return statement in _SAFE_READ_ONLY_SQLITE_DOT_COMMANDS
    if statement.startswith("select"):
        return True
    if statement.startswith("pragma"):
        # "PRAGMA x = value" mutates state even for an otherwise-safe name.
        if "=" in statement:
            return False
        pragma_name = statement[len("pragma"):].strip().split("(", 1)[0].strip()
        return pragma_name in _SAFE_READ_ONLY_SQLITE_PRAGMAS
    if _UNSAFE_SQLITE_STATEMENT_RE.match(statement):
        return False
    # An unrecognized statement shape (e.g. a bare ATTACH without a keyword
    # match above) fails closed rather than being assumed read-only.
    return False


def _is_safe_read_only_sqlite3_command(parts: list[str]) -> bool:
    """True only if every statement passed to the sqlite3 CLI is read-only.

    `parts` are casefolded argv tokens including the leading "sqlite3".
    Workspace/path validation for the database file argument is the
    executor's/terminal's job (see terminal_validation.py `_validate_common_tokens`),
    not this classifier's — it only judges SQL/dot-command intent.
    """
    positional = [token for token in parts[1:] if not token.startswith("-")]
    if len(positional) < 2:
        # No SQL/dot-command supplied (just a filename, or nothing at all):
        # there is no query to justify running the CLI for a read-only task.
        return False

    statement_tokens = positional[1:]  # positional[0] is the database file
    for token in statement_tokens:
        for raw_statement in token.split(";"):
            if not _is_sqlite3_statement_read_only(raw_statement.strip()):
                return False
    return True


def _is_safe_read_only_shell_command(command_parts: Any) -> bool:
    """Whether every command of the line only reads: `cat x | tee y` or `ls; make` is not read-only."""
    if not isinstance(command_parts, list) or not command_parts:
        return False
    segments, _operators = split_chain([str(part) for part in command_parts])
    return all(_is_safe_read_only_segment(segment) for segment in segments)


def _is_safe_read_only_segment(command_parts: list[str]) -> bool:
    parts = [part.strip().casefold() for part in command_parts if part.strip()]
    if not parts:
        return False

    joined = " ".join(parts)
    if any(marker in joined for marker in _READ_ONLY_SHELL_DENYLIST):
        return False

    program = parts[0]
    if program == "git":
        return len(parts) >= 2 and parts[1] in _SAFE_READ_ONLY_GIT_SUBCOMMANDS
    if program in {"python", "python3"}:
        return len(parts) == 2 and parts[1] in {"--version", "-v"}
    if program == "sqlite3":
        return _is_safe_read_only_sqlite3_command(parts)
    return program in _SAFE_READ_ONLY_SHELLS
