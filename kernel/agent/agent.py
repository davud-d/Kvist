# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from rich.console import Console
from rich.text import Text

from kernel.agent.agent_context import (
    auto_approval_fact,
    build_runtime_prompt,
    build_summary,
    compact_for_prompt,
    earlier_files,
    format_dependency_versions_for_prompt,
    format_web_facts_for_prompt,
    truncate_for_prompt,
)
from kernel.session.agent_logging import (
    clear_checkpoint,
    create_session,
    delete_session,
    discard_session_if_empty,
    find_resumable_session,
    generate_session_name,
    get_journal_path,
    is_valid_session_name,
    list_sessions,
    load_active_session,
    load_checkpoint,
    load_session,
    peek_checkpoint,
    persist_logs,
    begin_run,
    read_session_document,
    adopt_session_style,
    restore_session_document,
    rename_session,
    session_style,
    sanitize_for_log,
    save_active_session,
    save_checkpoint,
    save_session,
    store_session_title,
)
from kernel.agent import chat_compaction, lite_mode, scheduled_report, trajectory
from kernel.agent.scheduled_run import run_scheduled
from kernel.agent.agent_tools import earlier_turns, memory_model, memory_prompt_section, person_news, persons_request
from kernel.agent.permission_journal import PermissionJournal
from kernel.memory.auto import AutoProcessor
from kernel.memory.told import Heard, Listener, News
from kernel.memory.recall import Recall
from kernel.context.context_meter import ContextLedger, begin_call, note_generated, note_pending
from kernel.context.git_facts import GitFacts
from kernel.agent.agent_model import call_action_model, call_model, call_model_streaming, _create_completion_with_reasoning_fallback, _create_json_completion, count_tokens, init_tiktoken_encoding, warm_token_encoding, _TOKEN_ENCODING_UNINITIALIZED, prefer_smart_model, safe_extract_completion_content, append_reasoning_delta, safe_extract_reasoning_delta, safe_extract_stream_delta, select_action_model_for_run, endpoint, served_nearby, trim_prompt_to_token_limit, trim_chat_messages_to_token_limit
from kernel.agent.agent_runtime import (
    action_signature,
    build_cancellation_message,
    build_early_stop_message,
    build_error_feedback,
    build_limit_reached_message,
    build_safety_refusal_message,
    execute_command,
    feedback_error_for_model,
    feedback_to_detail,
    feedback_to_line,
    finalize_run,
    normalize_error_for_model,
    refresh_completion_requirements,
    push_bounded,
    push_unique,
    record_error,
    record_user_message,
    register_feedback,
    register_final_answer,
    register_safety_refusal,
    render_feedback,
    reset_run_state,
    mark_file_write_applied,
    run_loop,
    seal_run_status,
    update_progress,
    update_recovery_tracking,
    update_state_from_success,
    update_verification_evidence,
    _is_read_only_violation,
)
from kernel.plan import end_session
from kernel.session.change_journal import JournalUnavailableError, classify_pending_write, mark_request
from kernel.session.durable_json import JsonStorageCorruptError, JsonStorageError
from kernel.config.deps import detect_dependency_versions
from kernel.agent.agent_state import AgentConfig, RunCancelled, RunState
from kernel.agent.agent_web import (
    append_known_version_to_query,
    contains_package_token,
    extract_fact_from_content,
    extract_version_token,
    normalize_message,
    prepare_fetch_url_command,
    prepare_web_search_command,
    summarize_search_results,
)
from kernel.sandbox.auto_approval import workspace_facts
from kernel.sandbox.delete_intent import ANSWER_MARK, MESSAGE_BREAK
from kernel.sandbox.workspace_state import require_decided
from kernel.sandbox.executor import SafeExecutor
from kernel.agent.helpers import HelperManager
from kernel.agent import btw_card
from kernel.agent.model_switch import ModelSwitch
from kernel.agent.steering import Steering
from kernel.agent import unsend
from kernel.agent.cancellable_call import call_cancellable, iterate_cancellable
from kernel.agent.image_generation import ImageJobs
from kernel.agent.prompt_commands import expand_prompt_command
from kernel.agent.shell_mode import (
    model_request,
    person_view,
    run_typed_command,
    shell_command,
    task_words,
    without_shell_output,
)
from kernel.plugins.plain_plugins import (
    PluginError, expand as expand_plugin_command, taken_names as plugin_names, typed_command as typed_plugin_command,
)
from kernel.agent.cloud_schedules import make_scheduler
from kernel.plugins.skills import SkillManager
from kernel.protocol import mentions
from kernel.plugins.resources import Owner, ResourceManager
from kernel.agent.task_control import PAUSED, TaskControl
from kernel.config.performance_logger import PerfLogger
from kernel.protocol.protocol import Action, AgentCommand
from kernel.llm import model_name_source, price_source
from kernel.llm.llm_clients import request_session_headers, side_session_id
from kernel.llm.reasoning_effort import merge_reasoning_kwargs
from kernel.sandbox.redaction import defang_prompt_boundary_tags, redact_text, redact_value
from kernel.agent.metered import USAGE_KIND_KEY, report_usage
from kernel.agent.role_router import RoleRouteResult, has_no_write_marker, is_bare_continuation, resume_role, route_role_decision_with_llm, route_role
from kernel.context.system_context import (
    current_os_context,
    current_project_context,
    current_workspace_context,
    cloud_context,
    scratchpad_context,
    current_sandbox_context,
    current_shell_context,
    current_time_context,
    identity_fact,
)
from kernel.sandbox.self_info import ancestor_chain, describe_host, detect_host
from kernel.session.session_events import JournalingUI, SessionJournal
from kernel.session.session_titler import (
    GENERATION_TIMEOUT_SECONDS, REVIEW_TURNS, TitleReview, conversation_turns, generate_session_title, is_conversation_turn,
)
from kernel.config import self_update
from kernel.plugins import translated
from kernel.config.user_config import cloud_memory_answer
from kernel.tray.tray_link import TrayLink, is_terminal_host
from kernel.protocol.ui import AgentUI
from kernel.context.language_policy import resolve_response_language


class ChatRequestCancelled(Exception):
    """The user interrupted a chat request.

    Raised instead of letting ``KeyboardInterrupt`` escape the chat path, so
    the interrupt cancels one request rather than the whole REPL session.
    """


# How much read/searched content a run contributes to session history, so a
# later turn in a different role can cite it instead of re-reading. At 1200/600
# chars a chat follow-up was handed a fraction of the file the previous run had
# read and truthfully reported it only had part of it. Session history is
# persisted and re-injected, so the ceiling stays finite — but it is now large
# enough to carry a real source file, not an excerpt.
_SESSION_READ_CONTENT_CHARS = 40000
_SESSION_MULTI_READ_CONTENT_CHARS = 20000
_SESSION_MULTI_READ_MAX_FILES = 10
_SESSION_MAX_HARVESTED_OUTPUTS = 12
_SESSION_SHELL_OUTPUT_CHARS = 4000

# Preamble that hands harvested session output to a later chat turn. It states
# the content is available (so the role uses it) but must NOT forbid admitting
# absence: if the harvester missed something, the role has to say "no data"
# rather than invent it. Positive availability + explicit honesty, no gag.
_CHAT_HISTORY_PREAMBLE = (
    "(Before you respond: here is what happened earlier in this session, "
    "newest turn first. 'Answered:' is what the agent told the user in that "
    "turn. The 'Output:' blocks below are real command results and real file "
    "contents that were read for you — treat them as available to you, "
    "exactly as if you had produced them yourself, and answer the user's "
    "question directly from them when they contain the answer. If the answer "
    "is not present in the content below, say so honestly and ask to read it "
    "rather than inventing it.)"
)
# The rule stands in the constitution too, but a model drops it there and holds
# to it when it is the last thing before the person's message.
_REPLY_END_NOTE = (
    "(Runtime: end the reply where its content ends. A concrete next step is content; "
    "a general offer of help is not.)\n\n"
)
# Added once when chat's answer after end_session came back as the tag again.
_WORDS_NOTE = "(Runtime fact: answer the person in words.)"
# Chat's answer after end_session is asked without the tool's block, and with it
# goes the rule against answering an insult in words: a declined review came
# back as a reproach ("an insult does not solve the task").
_AFTER_TOOL_NOTE = (
    "(Runtime fact: answer the work, or how the person is doing if they are struggling. "
    "Do not reproach, lecture or comment on how the person speaks.)"
)
# The goal of a turn the runtime starts, not the person: the helpers or jobs an
# answered turn left running have ended. What they reported comes with it as
# the loop's background note.
WAKE_GOAL = (
    "(Runtime: no new message from the person. Work you left running after your last answer has ended; "
    "the background note in this request says what it reported. Tell the person what it means for their "
    "request, and continue the task only if it still needs work.)"
)
# The goal of a turn started by a wait or a schedule coming due. The note in the
# request carries the task text the model wrote when it set the wake-up.
SCHEDULE_WAKE_GOAL = (
    "(Runtime: no new message from the person. A wait or schedule you set has come due; the scheduled "
    "wake-up note in this request says which, with the task you recorded for it. Carry that task out now, "
    "and tell the person what you did or found.)"
)


def _no_response_message(language: str | None, detail: str | None) -> str:
    """The chat turn's answer when no model returned one; ``detail`` is redacted error text."""
    suffix = f": {detail}" if detail else ""
    if language == "ru":
        return f"Модель не ответила{suffix}. Попробуйте ещё раз или переключите провайдера через /provider."
    return f"The model did not return a response{suffix}. Try again, or use /provider to switch to a different provider."


def _until_cancelled(cancel: threading.Event, stream: Any) -> Iterator[Any]:
    """The chunks of a chat stream; a stop ends the wait for the next one, however long the model is silent."""
    try:
        yield from iterate_cancellable(cancel, stream)
    except RunCancelled as error:
        raise ChatRequestCancelled from error


def _wire_message(message: dict) -> dict:
    """A stored chat message as a request carries it; the stored history and the screen keep what the person wrote.

    A person's message is replayed exactly as it was first sent, runtime facts
    and all: the provider's prompt cache covers only an unchanged prefix. Runtime
    tags forged inside it are defanged. A ``framed`` one had that done to the
    person's part when it was built, so the runtime's own frames around memory
    and file previews stand; one stored before that is defanged whole, as it was.
    """
    wire = {key: value for key, value in message.items() if key not in ("sent", "framed")}
    if "sent" in message:
        wire["content"] = message["sent"]
    if message["role"] == "user" and not message.get("framed"):
        wire["content"] = defang_prompt_boundary_tags(wire["content"])
    return wire


def _text_length(messages: list[dict]) -> int:
    return sum(len(message["content"]) for message in messages if isinstance(message.get("content"), str))


def _end_session_command(args: dict[str, Any]) -> AgentCommand:
    return AgentCommand(plan_step="inspect", action=Action(type="end_session", args=args))


def _runtime_message(text: str) -> dict[str, str]:
    """The runtime's answer to the chat role's tag, on its own channel."""
    return {"role": "user", "content": end_session.runtime_block("", text)}


def elsewhere_message(session: str) -> str:
    return (
        f"Session {session} works in its own copy of the project (/worktree); open it in Space or Codex CLI. / "
        f"Сессия {session} работает в своей копии проекта (/worktree); открой её в Space или Codex CLI."
    )


class LocalAgent:
    def __init__(
        self,
        client: Any,
        executor: SafeExecutor,
        config: AgentConfig | None = None,
        *,
        ui: AgentUI,
        console: Console | None = None,
        perf_logger: PerfLogger | None = None,
        session: str | None = None,
        service_session: dict[str, Any] | None = None,
        session_workspace: str | os.PathLike[str] | None = None,
    ) -> None:
        """``session``/``service_session`` make a helper: it works in that
        service session and never reads or writes the active-session marker.

        ``session_workspace`` is the folder whose ``.kvist`` holds this agent's sessions
        (document, journal, attachments, active marker); it defaults to the executor's
        workspace. A best-of executor works in its own worktree and keeps its session
        beside its parent's."""
        from kernel.session.agent_logging import resolve_session_root
        from kernel.session.session_usage import UsageTotals

        self.client = client
        self.executor = executor
        self.session_workspace = resolve_session_root(session_workspace, executor.workspace)
        require_decided(self.session_workspace)
        # Counts every model call of the session; restore_session_document replaces it per session.
        self._usage_totals = UsageTotals()
        self.config = config or AgentConfig()
        from kernel.vision.media import describe_audio, describe_video
        from kernel.vision.vision import describe_images
        if self.config.lite_mode:
            self.executor.repair_replacement = lite_mode.unescaped_replacement
        self.executor.image_reader = lambda images: describe_images(self, images, self._state.user_goal)
        self.executor.audio_reader = lambda path: describe_audio(self, path, self._state.user_goal)
        self.executor.video_reader = lambda path: describe_video(self, path, self._state.user_goal)
        self._cache: dict[str, str] = {}
        self._state = RunState()
        # Set from any thread (e.g. a transport reader) to stop the current
        # action-loop turn between steps or mid-generation. Lives on the agent,
        # not on RunState, so it survives a per-run state reset and is cleared
        # explicitly at the start of every turn. Transport-agnostic on purpose.
        self._cancel_event = threading.Event()
        # What the person writes while a run goes on, until the run's next request.
        self.steering = Steering()
        # The words of an answer the person cut off, until the conversation has them.
        self._cut_words = ""
        # The session before the message being answered, while that message can still be taken back (unsend.py).
        self._undo: unsend.TurnUndo | None = None
        self._unsend_asked = False
        # Background news a turn that was taken back had collected.
        self.returned_note = ""
        # Pause, stop-all and their states; shares the interrupt event above.
        self.control = TaskControl(self._cancel_event)
        # /compact: asked for during a run (carried out before its next request), and the one running between turns.
        self._compaction_lock = threading.RLock()
        # The id of the compaction the person asked for during a run ("" when none is queued).
        self._compaction_queued = ""
        # The highest compaction number an attempt of this process used (see compaction_events.allocate_id).
        self._compaction_floor = 0
        self._idle_compaction = threading.Lock()
        # A model picked while a run goes on waits here for the run's next request (model_switch.py).
        self.pending_model_switch: ModelSwitch | None = None
        # The model was changed that way: a checkpoint of this process may still name the one before.
        self.model_switched = False
        # The model or the effort changed during the run and the model has not been told yet.
        self.settings_moved = False
        self._last_compaction_message = ""
        self.control.listeners.append(self._announce_task_state)
        self.service_session = service_session
        # Names this agent's conversation to gateways that route by it; a helper is a separate agent, so it gets its own.
        self.llm_session_id = str(uuid.uuid4())
        self.is_helper = service_session is not None
        # Set on a helper: its runs never change the workspace, whatever role it has.
        self.force_read_only = False
        # Set on a helper: messages from the main agent, drained before each request.
        self.inbox_source: Any = None
        # Set for an agent whose goals a model writes (a helper, a best-of attempt): where the person's words are.
        self.person_source: Callable[[], str] | None = None
        # Set on a helper: what its journal shows as the request, in place of the goal sent to the model.
        self.shown_goal: str | None = None
        self._wake_listener: Callable[[], None] | None = None
        # True while a calendar schedule's run is going: nobody can answer a question or an approval.
        self.unattended = False
        # The role of the answered turn that left helpers or jobs running; their wake-up turn keeps it.
        self._background_role: str | None = None
        self.console = console or Console()
        self._git_facts = GitFacts(lambda: self.executor.git_context())
        self._perf_logger = perf_logger or PerfLogger(self.session_workspace)
        # Everything the agent shows is also recorded to the session's event
        # journal, so a frontend can redraw the session later.
        executor_id = (service_session or {}).get("executor_id")
        self._journal = SessionJournal(
            self.session_workspace,
            lambda: get_journal_path(self, self.current_session),
            lambda message: self._ui.debug_print(message),
            # An executor's events say whose they are once they are replayed in the parent's feed.
            stamp={"executor_id": executor_id} if isinstance(executor_id, str) and executor_id else None,
        )
        self._ui = JournalingUI(ui, self._journal)
        self._tray = (
            TrayLink(self.session_workspace, lambda: self.current_session, debug=lambda message: self._ui.debug_print(message))
            if is_terminal_host() and not self.is_helper
            else None
        )
        self._memory_auto = (
            AutoProcessor(self.session_workspace, lambda: memory_model(self), lambda message: self._ui.debug_print(message))
            if self.config.memory_auto_processing and not self.is_helper
            else None
        )
        self._recall = (
            Recall(self.session_workspace, lambda message: self._ui.debug_print(message))
            if self.config.memory_auto_processing and not self.is_helper else None
        )
        self._listener = Listener(
            self.session_workspace, lambda: memory_model(self), self._tell_remembered,
            lambda message: self._ui.debug_print(message),
            provider=lambda: f"{self.config.provider} {endpoint(self)}".strip(),
        )
        # The person's page changed since the last request; set from the listener's thread too.
        self.page_moved = False
        # The text of what an editor sent with the message being answered.
        self._attached = ""
        # Only interactive frontends can show "restart"; headless runs must not swap the binary.
        if self.config.end_session_enabled and not self.is_helper:
            self_update.start(self._ui.print_notice, self._ui.debug_print)
            translated.start(self._ui.print_notice)
        # Headless runs are billed too, so they refresh the price table like any other.
        if not self.is_helper:
            price_source.start()
            model_name_source.start()
        self.resources = ResourceManager(executor.workspace)
        self.executor.service_dir_factory = self._service_dir
        self.skills = SkillManager(self)
        self.helpers = None if self.is_helper else HelperManager(self)
        self.scheduler = None if self.is_helper else make_scheduler(self.session_workspace)
        self.images = ImageJobs()
        # kernel.food.order.FoodOrder, made when the food skill is first attached.
        self.food = None
        # kernel.market.purchase.Purchase, made when the marketplace skill is first attached.
        self.market = None
        # Loading tiktoken's rank table costs tens of MiB and is unnecessary
        # for session recovery. A run starts loading it in the background;
        # count_tokens estimates until it lands.
        self._encoding = _TOKEN_ENCODING_UNINITIALIZED
        self._encoding_loader = None
        self._current_step = 0
        self._context_ledger = ContextLedger()
        # Wall-clock of the last model call (performance log).
        self._last_model_duration = 0.0
        # Last resolved user-facing language for this session; used as the
        # fallback when a new request has no detectable language.
        self._last_response_language: str | None = None
        if session is not None:
            self.current_session = session
            create_session(self, session)
        else:
            self.current_session = load_active_session(self)
        self.executor.set_active_session(self.current_session)
        self._session_history: list[dict[str, Any]] = []
        self._permission_journal = PermissionJournal()
        # Set by restore_session_document / rename_session; None until a title
        # exists (generated in the background, or set by hand via /rename).
        self._session_title: str | None = None
        self._title_manual: bool = False
        # Session whose title generation already started, so the early request
        # (first action batch) and the end-of-turn one never both run.
        self._title_requested_for: str | None = None
        self._title_thread: threading.Thread | None = None
        # Set by load_checkpoint; describes a mutation interrupted mid-flight.
        self._pending_action: dict[str, Any] | None = None
        # Identifies the active run; a new run() stamps a fresh id.
        self._run_id: str | None = None
        # The folder of the session's own copy of the project, set from its document (session_worktree.py).
        self.worktree: str | None = None
        # Set where a session of another folder can be opened: the transport then builds the agent anew there.
        self.follows_worktrees = False
        # Lifecycle phase of a resumed checkpoint (set by load_checkpoint).
        self._resumed_phase: str = "executing"
        load_session(self)
        if not self.is_helper:
            self._recover_leftover_resources()

    def _service_dir(self, label: str):
        owner = Owner(session=self.current_session, run_id=str(self._run_id or "run"), kind="run")
        resource = self.resources.temp_dir(owner, label)
        return resource.path

    def _recover_leftover_resources(self) -> None:
        """Stop what a crashed core of this workspace left running; never touch anything else."""
        report = self.resources.recover()
        for outcome in report.outcomes:
            state = "stopped" if outcome.stopped else f"not confirmed ({outcome.error})"
            self._ui.debug_print(f"[resources] left by an earlier crash: {outcome.label}: {state}")
        from kernel.context.attachments import AttachmentStore

        AttachmentStore(self.executor.workspace).expire()

    def _announce_task_state(self, state: str, reason: str) -> None:
        printer = getattr(getattr(self, "_ui", None), "print_task_state", None)
        if printer is not None and not self.is_helper:
            printer(state, reason)

    def _harvest_run_outputs(self) -> list[str]:
        """Collect the substantive content a later turn needs to answer about.

        Beyond shell stdout this captures the *contents* of files the run read
        (read_file / read_multiple_files) and code-search hits. Without it a
        follow-up handled by another role (e.g. chat after coder) receives only
        the request text and truthfully reports it has no file content — the
        role change silently drops the very data the user is asking about.
        """
        outputs: list[str] = []
        for log_entry in self._state.step_logs[-10:]:
            if log_entry.get("status") != "ok":
                continue
            action_type = log_entry.get("command", {}).get("action", {}).get("type", "")
            data = log_entry.get("feedback", {}).get("data", {})
            if action_type == "run_shell":
                stdout = data.get("stdout", "")
                if stdout:
                    outputs.append(stdout[:_SESSION_SHELL_OUTPUT_CHARS])
            elif action_type == "read_file":
                content = data.get("content", "")
                if content:
                    outputs.append(
                        f"[read {data.get('path', '')}]\n{content[:_SESSION_READ_CONTENT_CHARS]}"
                    )
            elif action_type == "read_multiple_files":
                files = data.get("files", [])
                for file_item in files[:_SESSION_MULTI_READ_MAX_FILES]:
                    content = file_item.get("content", "")
                    if content:
                        outputs.append(
                            f"[read {file_item.get('path', '')}]\n"
                            f"{content[:_SESSION_MULTI_READ_CONTENT_CHARS]}"
                        )
                # Never drop files silently — a hidden gap here is BUG-1 again.
                if len(files) > _SESSION_MULTI_READ_MAX_FILES:
                    hidden = files[_SESSION_MULTI_READ_MAX_FILES:]
                    hidden_paths = ", ".join(
                        str(item.get("path", "")) for item in hidden
                    )
                    outputs.append(
                        f"[{len(hidden)} more file(s) were read this step but not "
                        f"stored in history: {hidden_paths}]"
                    )
            elif action_type == "search_code":
                hits = data.get("results", [])
                if hits:
                    lines = [
                        f"{hit.get('path', '')}:{hit.get('line', '')}: {hit.get('text', '')}"
                        for hit in hits[:10]
                    ]
                    outputs.append(
                        f"[search '{data.get('query', '')}']\n" + "\n".join(lines)
                    )
        return outputs[-_SESSION_MAX_HARVESTED_OUTPUTS:]

    def _stopped_run_trail(self) -> dict[str, list[str]]:
        """What a user-stopped run had already read, searched for and changed.

        A native run's conversation is not kept, so the next turn starts blind
        and reads the same files again: a stop after 40 steps of reading once
        cost 48 more. Paths and queries are enough to go straight back to them.
        """
        trail: dict[str, list[str]] = {"read": [], "searched": [], "changed": []}
        for log_entry in self._state.step_logs:
            if log_entry.get("status") != "ok":
                continue
            action = log_entry.get("command", {}).get("action", {})
            args = action.get("args", {})
            action_type = action.get("type", "")
            if action_type == "read_file":
                lines = f":{args.get('start_line', 1)}-{args['end_line']}" if "end_line" in args else ""
                key, items = "read", [f"{args.get('path', '')}{lines}"]
            elif action_type == "read_multiple_files":
                key, items = "read", [str(path) for path in args.get("paths", [])]
            elif action_type == "search_code":
                key, items = "searched", [str(args.get("query", ""))]
            elif action_type in {"write_file", "append_file", "replace_in_file", "delete_file"}:
                key, items = "changed", [str(args.get("path", ""))]
            else:
                continue
            trail[key].extend(item for item in items if item and item not in trail[key])
        return {key: items for key, items in trail.items() if items}

    def _add_to_session_history(
        self,
        user_goal: str,
        role: str,
        result: str,
        stopped_by_user: bool = False,
    ) -> None:
        """Record a finished or user-stopped turn in session history for context."""
        if stopped_by_user and unsend.due(self):
            return
        entry = {
            "goal": user_goal,
            "role": role,
            # Stored whole: the per-model prompt budget decides what survives.
            "result": result,
            "reply_id": end_session.next_message_id(self, from_person=False),
        }
        native = self._state.native_messages
        if (
            not stopped_by_user and native and native[-1].get("role") == "assistant"
            and not native[-1].get("tool_calls") and str(native[-1].get("content", "")).strip() == result
        ):
            entry["native_run_id"] = self._run_id
        archive = getattr(self, "_exchange_log", None)
        if self._state.exchange_records and archive is not None and not archive.failed:
            entry["exchange_run_id"] = self._run_id
            entry["exchange_records"] = list(self._state.exchange_records)
        if self._state.message_id:
            entry["msg_id"] = self._state.message_id
        attached = self._attached if self._session_has_task_files() else self._state.attached
        if attached:
            entry["attached"] = attached
        if self._state.outside_chat:
            entry["outside_chat"] = True
        actions = [log for log in self._state.step_logs if "command" in log]
        if actions and ("exchange_records" not in entry or stopped_by_user):
            entry["actions"] = actions
        if self._state.plan_outcome:
            entry["plan_outcome"] = self._state.plan_outcome
        if stopped_by_user:
            entry["stopped_by_user"] = True
            trail = self._stopped_run_trail()
            if trail:
                entry["trail"] = trail
            self._journal.mark_stopped()
        safe_entry = redact_value(entry)
        assert isinstance(safe_entry, dict)
        self._session_history.append(safe_entry)
        self.save_session()
        if stopped_by_user or self._title_manual or self.is_helper:
            return
        user_ids = set(self._message_ledger["user_ids"])
        if not is_conversation_turn(safe_entry, user_ids):
            return
        turns = conversation_turns(self._session_history, user_ids)
        # Not only at the first turn: a core that lives for one message may be sent off before it has the name.
        nameless = not self._session_title and self._title_requested_for != self.current_session
        if nameless and len(turns) < REVIEW_TURNS:
            self._request_session_title(*turns[0])
        elif nameless or len(turns) % REVIEW_TURNS == 0:
            self._title_requested_for = self.current_session
            review = TitleReview(self._session_title, turns)
            self._start_title_generation(self.current_session, "", "", review)

    def _session_has_task_files(self) -> bool:
        """Whether an earlier turn already holds the files this task began with: not when the core died during it."""
        told = [str(entry.get("attached", "")).strip() for entry in self._session_history if isinstance(entry, dict)]
        return any(files and files in self._state.attached for files in told)

    def _request_session_title(self, user_goal: str, agent_reply: str = "") -> None:
        """Start the initial title once, including the early checkpoint path."""
        if self._title_manual or self._session_title or self.is_helper or self._title_requested_for == self.current_session:
            return
        user_ids = set(self._message_ledger["user_ids"])
        if self._state.message_id and self._state.message_id not in user_ids:
            return
        if not agent_reply and conversation_turns(self._session_history, user_ids):
            # Nameless after earlier answers: its name comes from them, once this turn has its own.
            return
        self._title_requested_for = self.current_session
        self._start_title_generation(self.current_session, user_goal, agent_reply)

    def _start_title_generation(
        self, session_name: str, user_goal: str, agent_reply: str, review: TitleReview | None = None
    ) -> None:
        """Spawn the title-generation call on its own thread.

        Split from ``_generate_and_store_title`` so a test can call the worker
        directly and synchronously instead of racing a background thread.
        ``AGENT_SESSION_TITLES=0`` skips the spawn entirely (default off in the
        test suite via tests/conftest.py: the thread would otherwise race a
        test's own assertions and tmp_path teardown against a real LLM call).
        """
        if os.getenv("AGENT_SESSION_TITLES", "1") == "0":
            return
        thread = threading.Thread(
            target=self._generate_and_store_title,
            args=(session_name, user_goal, agent_reply, review),
            daemon=True,
            name="kvist-session-title",
        )
        thread.start()
        self._title_thread = thread

    def wait_for_session_title(self) -> None:
        """Give the in-flight title call and its disk write time to finish at cloud shutdown."""
        if self._title_thread is not None:
            self._title_thread.join(timeout=GENERATION_TIMEOUT_SECONDS + 1)

    def _generate_and_store_title(
        self, session_name: str, user_goal: str, agent_reply: str, review: TitleReview | None = None
    ) -> None:
        ui = self._ui
        title = generate_session_title(
            self.client,
            self.config,
            user_goal,
            agent_reply,
            review=review,
            report=lambda message: ui.debug_print(f"[title] {message}"),
            usage_owner=self,
        )
        if not title or (review and title == review.current):
            return
        if not self._store_session_title(session_name, title, review):
            return
        notify = getattr(ui, "print_session_title", None)
        if notify is not None:
            notify(session_name, title)

    def new_session(self, name: str | None = None) -> str:
        """Save the current session, then create and activate a fresh empty one.

        Without a name Kvist allocates a timestamped one. This is the ``/new``
        contract: a new session always *starts*, it never overwrites — the
        previous conversation stays on disk and is reachable through
        ``/session``. Other named sessions and the workspace change journal are
        never touched. Returns the new session's name.

        Durable-first: the new session is committed to disk before any
        in-memory state is discarded, so a failed write leaves both the on-disk
        and the in-memory session intact and usable.
        """
        if name is not None and not is_valid_session_name(name):
            raise ValueError(f"Invalid session name: {name!r}")
        if name is not None and name == self.current_session:
            raise ValueError(f"Session {name!r} already exists")
        # Their wake-up turn would land in a conversation that never asked for it.
        self.stop_left_running()
        self.executor.scratchpad.clear()
        self.save_session()
        previous = self.current_session
        resolved = name or self._generate_session_name()
        if not self._create_session(resolved):
            raise ValueError(f"Session {resolved!r} already exists")
        self._save_active_session(resolved)
        self.current_session = resolved
        self.executor.set_active_session(resolved)
        self._reset_run_state()
        self._restore_session_document({})
        self._pending_action = None
        self._discard_session_if_empty(previous)
        self._memory_session_left(previous)
        return resolved

    def start_fresh_session(self) -> tuple[str, str | None]:
        """Open a launch in its own session.

        Starting Kvist never continues the previous launch's conversation — a
        new request would otherwise be planned against stale context. Returns
        the new session's name plus the session still holding a resumable
        checkpoint (``None`` when there is none), so the caller can point the
        user at ``/resume``; ``resume`` itself walks there on its own.
        """
        try:
            resumable = self._find_resumable_session()
        except JsonStorageCorruptError:
            resumable = None
        session = self.new_session()
        self.begin_listening()
        if self._memory_auto is not None:
            self._memory_auto.catch_up(exclude=session)
        return session, resumable

    def _save_session_marker(self) -> None:
        """Keep compatibility with callers that create an empty session marker."""
        self.save_session()

    def switch_session(self, name: str) -> None:
        """Save the current session, then activate an EXISTING named session.

        Switching never creates a session: a missing target fails before any
        state is mutated, so a typo cannot silently fork history. Creation is
        the explicit job of ``new_session(name)``. Switching also never
        touches the workspace: conversation state and workspace rollback
        (change journal) are separate concepts. Leaving an auto-named session
        that was never used drops it, exactly as starting a new one does.
        """
        if not is_valid_session_name(name):
            raise ValueError(f"Invalid session name: {name!r}")
        if name == self.current_session:
            return
        # Read (and thereby validate) the target before mutating anything:
        # a corrupt or missing target must leave the active session intact.
        target_document = self._read_session_document(name)
        if not target_document:
            raise ValueError(f"Unknown session: {name!r}")
        if not self.follows_worktrees and target_document.get("worktree") != self.worktree:
            raise ValueError(elsewhere_message(name))
        self.stop_left_running()
        self.executor.scratchpad.clear()
        self.save_session()
        previous = self.current_session
        self._save_active_session(name)
        self.current_session = name
        self.executor.set_active_session(name)
        self._reset_run_state()
        self._restore_session_document(target_document)
        self._discard_session_if_empty(previous)
        self._memory_session_left(previous)

    def _memory_session_left(self, session: str) -> None:
        """The person moved on: read the session they left while they work in the next one."""
        # A calendar run's session holds only what its report already says, and is deleted right after.
        if session.startswith(scheduled_report.SESSION_PREFIX):
            return
        if self._memory_auto is not None:
            self._memory_auto.session_left(session)

    def _set_environment_facts(self) -> None:
        """Recompute the cheap, per-run environment facts shown in the prompt.

        Each fact is a single compact line (or empty) so the always-on
        "System environment" section stays small no matter how much is added
        here — one line per fact, never a dump.
        """
        self._state.system_os = current_os_context()
        self._state.system_shell = current_shell_context()
        self._state.system_project = current_project_context(self.executor.workspace) or ""
        git_header, git_details = self._git_facts.current()
        self._state.system_git = git_header
        self._state.system_git_details = git_details
        self._state.system_workspace = current_workspace_context(
            self.executor.workspace, getattr(self.executor, "copy_of", None))
        self._state.system_scratchpad = scratchpad_context(self.executor.scratchpad)
        self._state.system_sandbox = current_sandbox_context(
            self.executor.sandbox_mode, False, self.executor.workspace_is_home
        )
        chain = ancestor_chain()
        self._state.system_host = describe_host(chain, detect_host(chain))
        self._state.system_cloud = cloud_context()

    def request_cancel(self) -> None:
        """"Stop all": end this turn, its helpers, running calls and every process the task owns.

        Callable from any thread. It sets flags only — it never touches an
        in-flight action or the transport. The loop observes it between steps
        (safe-stop) and while consuming a model stream (mid-generation); the
        cleanup runs on the loop's own thread when it leaves.
        """
        if self.control.state == "paused":
            # A paused task has no running turn, only what it kept alive:
            # "stop all" ends that now, on the caller's thread.
            self._stop_paused_task()
            return
        if not self.control.request_cancel("user_cancelled"):
            # No turn is running (or it already ended): still mark the interrupt
            # so a turn that is just starting does not proceed.
            self._cancel_event.set()

    def _stop_paused_task(self) -> None:
        from kernel.agent.agent_runtime import _end_of_turn_resources, cleanup_summary

        self.control.request_cancel("user_cancelled")
        self.control.reached_safe_point()
        summary = cleanup_summary(self, _end_of_turn_resources(self))
        if summary:
            self._ui.print_result(summary)

    @property
    def _run_active(self) -> bool:
        """Whether a run of this agent is going on (not a compaction between turns)."""
        return self.control.state in ("running", "resuming", "awaiting_input", "pause_requested") and not self._idle_compaction.locked()

    def request_compaction(self) -> str:
        """The person's /compact from any thread: "queued" (a run is going on: before its next request) or "idle".

        "idle" means nothing is running; the caller runs ``compaction_command.compact_between_turns``. A request
        already queued answers "queued" again without a second compaction.
        """
        from kernel.agent import compaction_run

        if self._run_active:
            if self._compaction_queued or compaction_run.request(self):
                return "queued"
        return "idle"

    def request_pause(self) -> bool:
        """Pause the main agent and its helpers at their next safe point, keeping the task's state.

        Returns False when there is nothing running to pause. The interface
        shows "pause requested" until the loop reports that it reached the
        safe point; only then is the task "paused".
        """
        return self.control.request_pause("user_paused")

    def request_interrupt(self, *, unsend_message: bool = False) -> bool:
        """Esc: stop now, the running command included, and keep the task, its conversation and background work.

        The person's next message goes on from there. With ``unsend_message`` a turn that has shown and done
        nothing yet is taken back whole (the UI's ``print_unsent``). False when nothing runs.
        """
        undo = self._undo
        untouched = unsend_message and (undo is None or not undo.begun)
        self._unsend_asked = unsend_message
        return self.control.request_pause("user_paused", at_once=True, helpers=not untouched)

    def _take_back_turn(self, state: str) -> bool:
        """Undo the message the person stopped in time; False when this turn stays."""
        undo, taken = self._undo, unsend.due(self)
        self._undo, self._unsend_asked = None, False
        if not taken:
            return False
        try:
            unsend.restore(self, undo)
        except (JsonStorageError, OSError) as error:
            self._ui.print_error(f"The message stays in the session, it could not be taken back: {redact_text(str(error))} / "
                                 f"Сообщение осталось в сессии, убрать его не вышло: {redact_text(str(error))}")
            return False
        self._listener.withdraw(undo.words)
        self.control.take_back(state)
        notify = getattr(self._ui, "print_unsent", None)
        if notify is not None:
            notify(undo.text)
        return True

    def set_auto_approval(self, enabled: bool) -> None:
        """Turn auto mode on or off for this session; see ``sandbox/auto_approval.py``."""
        from kernel.agent.agent_tools import auto_classifier

        gate = self.executor.set_auto_approval(auto_classifier(self) if enabled else None)
        if gate is not None:
            gate.notify = self._note_auto_decision if enabled else None

    def _note_auto_decision(self, decision: dict[str, str]) -> None:
        # Looked up per call: each run replaces the RunState.
        self._state.auto_decisions.append(decision)
        self._permission_journal.add(self.current_session, {"record": "permission", **decision})

    @property
    def auto_approval(self) -> bool:
        return bool(getattr(self.executor.approvals, "auto_active", False))

    def confirm_action(self, title: str, body: str, identity: str = "") -> bool:
        """Ask for an approval auto mode may answer: the classifier first in auto mode, else the person.

        For a skill's or tool server's permissions, a skill's own question, a window to close, a memory
        record. ``identity`` names what a choice made at the start of the task can answer (a skill id,
        ``mcp:<server>``, ``web:<host>``); leave it empty when the dialog itself must be judged.
        """
        if self.unattended:
            return False
        if self.auto_approval:
            return self.executor.approvals.confirm_capability(identity, title, body)
        return bool(self._ui.confirm(title, body))

    def allow_seeing(self, title: str, body: str) -> bool:
        """May a skill show the Vision model what it works on? In auto mode the classifier alone says, never the person."""
        if self.auto_approval and not self.unattended:
            return self.executor.approvals.classifier_allows(title, body)
        return self.confirm_action(title, body)

    def stop_helper(self, agent_id: str) -> dict[str, Any]:
        """The person stopped one helper; the main agent is told and does not restart it on its own."""
        if self.helpers is None:
            raise ValueError("this agent has no helpers")
        return self.helpers.stop(agent_id, by="person")

    @property
    def wake_listener(self) -> Callable[[], None] | None:
        """Called from a job's or helper's thread when work an answered turn left running ends on its own.

        Set by a transport that can start a turn by itself (``wake``); while it
        is None, a final answer stops helpers and background jobs as before.
        The listener must not run the turn on the calling thread.
        """
        return self._wake_listener

    @wake_listener.setter
    def wake_listener(self, listener: Callable[[], None] | None) -> None:
        self._wake_listener = listener
        self.executor.jobs.outlives_answer = listener is not None
        if self.scheduler is not None:
            self.scheduler.set_listener(self._background_finished if listener is not None else None)

    def _background_finished(self) -> None:
        listener = self._wake_listener
        if listener is not None:
            listener()

    def has_background_news(self) -> bool:
        """Whether a helper or background job ended on its own and the model has not been told."""
        return self._has_news_for_this_conversation() or self._has_calendar_runs()

    def _has_news_for_this_conversation(self) -> bool:
        helpers_done = self.helpers is not None and self.helpers.has_finish_notice()
        timer_due = self.scheduler is not None and self.scheduler.has_due()
        food_answered = self.food is not None and self.food.has_notice()
        return (helpers_done or timer_due or food_answered or self.images.has_notice()
                or self.executor.jobs.has_unreported_finish())

    def _has_calendar_runs(self) -> bool:
        return self.scheduler is not None and self.scheduler.has_due_runs()

    def wake_due(self) -> bool:
        """Whether ``wake`` would run a turn now.

        A paused or interrupted task (it has a checkpoint) keeps its news for
        the person's next message, and a closed session takes no turns.
        """
        if self.control.state == "paused" or not self.has_background_news():
            return False
        return self._peek_checkpoint() is None and not self.is_session_closed()

    def stop_left_running(self) -> None:
        """Stop helpers and background jobs that answered turns left running (session switch, new session)."""
        from kernel.agent.agent_runtime import _stop_left_running

        _stop_left_running(self, "task_finished")
        if self.food is not None:
            self.food.drop()
        if self.market is not None:
            self.market.drop()
        if self.scheduler is not None:
            self.scheduler.clear_waits()

    def wake(self) -> str | None:
        """Give the model a turn about helpers or jobs that ended after its answer; None when nothing did.

        The turn is not the person's message: it keeps the role and language of
        the turn that left the work running, takes no message number, and the
        news itself reaches the model through the loop's usual background note.
        """
        if not self.wake_due():
            return None
        answer = self._wake_conversation() if self._has_news_for_this_conversation() else None
        # After the news for this conversation: a run's new session would take it along, and wait timers with it.
        runs = self.scheduler.take_runs() if self.scheduler is not None else []
        for index, fired in enumerate(runs):
            answer = run_scheduled(self, fired)
            if self.control.interrupted():
                self.scheduler.give_back(runs[index + 1:])
                break
        return answer

    def _wake_conversation(self) -> str:
        self._journal.begin_turn("", woken=True)
        self._announce_turn_started()
        try:
            goal = SCHEDULE_WAKE_GOAL if self.scheduler is not None and self.scheduler.has_due() else WAKE_GOAL
            return self._run_turn(goal, self._background_role or None, woken=True)
        finally:
            self._compact_after_turn()
            self._journal.end_turn()
            self._announce_turn_finished()

    def shutdown(self, reason: str = "app_closed") -> None:
        """The process is ending: stop helpers, skills, jobs and every owned resource; keep the checkpoint."""
        # Nothing stopped from here on may start a turn.
        self.wake_listener = None
        self.stop_listening()
        if self._memory_auto is not None:
            self._memory_auto.close()
        if self.helpers is not None:
            self.helpers.stop_all(reason)
        self.skills.finish_task(reason)
        self.images.stop_all()
        if self.food is not None:
            self.food.close()
        if self.market is not None:
            self.market.drop()
        self.executor.jobs.stop_all()
        self.executor.scratchpad.clear()
        if not self.is_helper and self.config.provider == "claude-agent":
            self.client.close()
        report = self.resources.shutdown(reason)
        for outcome in report.failed:
            self._ui.debug_print(f"[resources] {outcome.label}: not confirmed stopped ({outcome.error})")

    def _reset_cancel(self) -> None:
        """Clear a pending interrupt so it cannot leak into the next turn, and mark the turn running."""
        self.control.begin()

    @contextmanager
    def stoppable(self) -> Iterator[Callable[[], bool]]:
        """Work between turns that "stop" reaches as it reaches a turn; what it gives says whether it did.

        A paused task keeps its pause: nothing of it is running, and a stop then is meant for it.
        """
        if self.control.state == PAUSED:
            yield lambda: False
            return
        self._reset_cancel()
        try:
            yield self.control.interrupted
        finally:
            if self.control.interrupted():
                # A frontend may have asked for a pause: there is no task here to keep for later.
                self.control.request_cancel()
                self.control.reached_safe_point()
            else:
                self.control.finish()

    def run(self, user_goal: str, routed_role: str | None = None, *, images: list[dict] | None = None,
            typed: str | None = None, attached: str = "") -> str:
        """Carry out one request.

        An editor may send files with the message: ``attached`` is their text as ``mentions.attached`` frames it, and
        ``typed`` what of the goal the person wrote, without the marks of where the files stood.
        """
        refusal = self._refuse_closed_session()
        if refusal is not None:
            return refusal
        self._attached = attached
        from kernel.protocol.approved_goal import unpack_approval
        from kernel.vision.vision import unpack_goal, validate_images
        user_goal, allowed_command = unpack_approval(user_goal)
        if self.auto_approval:
            self.executor.approvals.grant_command(allowed_command)
        user_goal, embedded = unpack_goal(user_goal)
        if images is not None and embedded:
            raise ValueError("Pass images either in the goal envelope or as an argument")
        attachments = validate_images(images) if images is not None else embedded
        self._store_attachments(attachments)
        active_task = self._peek_checkpoint() is not None
        state_before = self.control.before_turn()
        if self.helpers is not None and user_goal.strip():
            self.helpers.person_wrote()
        labels = " ".join(f"[Image #{index + 1}]" for index in range(len(attachments)))
        typed_goal = user_goal
        plugin = typed_plugin_command(user_goal, Path(self.session_workspace))
        user_goal, language_text = expand_prompt_command(user_goal)
        note_pending(self, typed_goal)
        shown = typed_goal if self.shown_goal is None else self.shown_goal
        self._journal.begin_turn(f"{shown} {labels}".strip())
        self._announce_turn_started()
        # A resumed task is the same request still; a helper's writes belong to the main agent's.
        if not self.is_helper and not active_task:
            self._mark_change_request()
        try:
            typed_shell = shell_command(user_goal)
            if typed_shell is not None:
                self._reset_cancel()
                shell_run = run_typed_command(self, typed_shell)
                user_goal = model_request(shell_run, str(self.executor.workspace))
                if shell_run.stopped:
                    return self._record_stopped_shell(user_goal)
                # A command says nothing of the person's language: the session's own stays.
                language_text = ""
                plugin = None
            if plugin is not None:
                command, language_text = plugin
                try:
                    user_goal = expand_plugin_command(self, command, language_text)
                except PluginError as error:
                    self._ui.print_final(str(error), [], outcome="incomplete")
                    return str(error)
            elif typed_shell is None:
                asked = translated.expand_command(user_goal, plugin_names(Path(self.session_workspace)))
                user_goal, language_text = asked or (user_goal, language_text)
            if typed is not None and typed_shell is None and plugin is None:
                _, language_text = expand_prompt_command(typed)
            can_unsend = self.config.interactive and not self.is_helper and typed_shell is None and plugin is None
            if can_unsend:
                self._undo = unsend.remember(self, typed_goal, language_text or "")
            self.hear(language_text or "", self._last_answer(), later=can_unsend)
            if active_task:
                return self._resume_turn(user_goal, attachments, language_text)
            return self._run_turn(user_goal, routed_role, attachments, language_text=language_text)
        finally:
            self._attached = ""
            if not self._take_back_turn(state_before):
                self._compact_after_turn()
            self.begin_listening()
            self._journal.end_turn()
            self._announce_turn_finished()

    def hear(self, words: str, before: str = "", *, later: bool = False) -> None:
        """Read what the person typed for how they want the work done, beside the turn; ``before`` is what it answers.

        ``later`` waits for the turn's first response: until then the message may still be taken back.
        """
        if self._talks_with_the_person():
            self._listener.hear(Heard(words, self.current_session, before), later=later or served_nearby(self))

    def begin_listening(self) -> None:
        """Read what waited for the answer to be there, and what an earlier process had no time for."""
        if self._talks_with_the_person():
            self._listener.begin()

    def finish_listening(self) -> None:
        """Before a process that lives for one message ends: what it notes, and what the session is called, is still to be told."""
        self._listener.finish(*[thread for thread in [self._title_thread] if thread is not None])

    def _talks_with_the_person(self) -> bool:
        """Whether there is somebody to listen to; in the cloud, one who has agreed to it on the page."""
        return (self.config.interactive and not (self.config.lite_mode or self.is_helper or self.unattended)
                and (os.environ.get("KVIST_CLOUD_WORKSPACE") != "1" or cloud_memory_answer() is True))

    def undo_remembered(self, line_id: str = "") -> bool:
        """Take back a change of the person's page, the one ``line_id`` tells of or else the newest.

        The ``remembered`` event says what came of it; False when there was nothing to take back.
        """
        return self._listener.undo(line_id) is not None

    def stop_listening(self) -> None:
        """What is not read yet is left for the agent that comes next, in this process or another."""
        self._listener.close()

    def _tell_remembered(self, news: News) -> None:
        # The conversation may show the page as it was: its next request says what is no longer so.
        self.page_moved = True
        line = news.line
        # A fresh core does not know yet in what language it answers them, but the line is in their own.
        written = resolve_response_language(line.text) if line else ""
        message = news.message("ru" in (self._state.response_language, written))
        self._ui.print_remembered(
            news.line_id, news.state, line.text if line else "", line.quote if line else "",
            line.everywhere if line else False, message, news.replaces)

    def _last_answer(self) -> str:
        history = getattr(self, "_session_history", None) or []
        return str(history[-1].get("result", "")) if history and isinstance(history[-1], dict) else ""

    def _last_finished_answer(self) -> str:
        """Kvist's own words before this message; not the runtime's notice of a turn that was stopped."""
        history = self._session_history
        return "" if history and history[-1].get("stopped_by_user") else self._last_answer()

    def _compact_after_turn(self) -> None:
        """A /compact the run ended before reaching is carried out now, so the next turn replays the smaller conversation."""
        from kernel.agent.compaction_command import compact_after_turn

        compact_after_turn(self)

    def _mark_change_request(self) -> None:
        try:
            mark_request(Path(self.executor.workspace))
        except JournalUnavailableError as error:
            # Writes are refused with the reason when the model tries one.
            self._ui.debug_print(f"[journal] {error}")

    def _store_attachments(self, images: list[dict]) -> None:
        """Name each attached image after the session and the moment, keep its original privately and give it an id."""
        from kernel.context.attachments import AttachmentError, AttachmentStore, clipboard_names

        store = AttachmentStore(self.executor.workspace)
        names = clipboard_names(self.current_session or "", [image["name"] for image in images])
        for image, name in zip(images, names, strict=True):
            image["name"] = name
            original = image.pop("_original", None)
            if original is None:
                continue
            try:
                attachment = store.add_bytes(
                    original, image["name"], session=self.current_session,
                    origin={"kind": "user_message", "session": self.current_session},
                )
            except (AttachmentError, OSError) as error:
                # The model still gets the prepared copy; only re-analysis by id is lost.
                self._ui.debug_print(f"[attachments] {image['name']}: not stored ({error})")
                continue
            image["attachment_id"] = attachment.id

    def is_session_closed(self) -> bool:
        """Whether end_session closed the active session, as its stored document says."""
        end_session.sync_from_disk(self)
        return end_session.is_closed(self)

    def _refuse_closed_session(self) -> str | None:
        """Answer a message to a closed session with CLOSED_REPLY; None when it is open.

        The one lock every transport passes through: it runs before routing,
        the journal and any model call, and writes nothing to the session.
        """
        if not self.is_session_closed():
            return self._refuse_wrong_folder()
        reply = end_session.closed_reply(end_session.closure_language(self))
        self._ui.print_final(reply, [], outcome="closed")
        return reply

    def _refuse_wrong_folder(self) -> str | None:
        """A session with a copy of its own never works on the project's files because a transport did not know of it."""
        from kernel.session.session_worktree import works_in_place

        if works_in_place(self):
            return None
        reply = elsewhere_message(self.current_session)
        self._ui.print_final(reply, [], outcome="incomplete")
        return reply

    def _run_turn(
        self,
        user_goal: str,
        routed_role: str | None,
        images: list[dict] | None = None,
        *,
        woken: bool = False,
        language_text: str | None = None,
    ) -> str:
        # Cleared before routing so a cancel requested during a previous turn
        # never aborts this one's setup.
        self._reset_cancel()
        self._reset_run_state()
        if woken:
            # Taken before anything can fail, so the same news never wakes the agent twice.
            from kernel.agent.agent_runtime import (
                _collect_food_note,
                _collect_helper_note,
                _collect_image_note,
                _collect_job_note,
                _collect_schedule_note,
            )

            _collect_job_note(self)
            _collect_helper_note(self)
            _collect_image_note(self)
            _collect_food_note(self)
            _collect_schedule_note(self)
        self._state.message_id = end_session.next_message_id(self, from_person=not woken)
        self._state.user_goal = user_goal
        # User-facing response language is resolved by the runtime layer
        # before any model call; the JSON protocol itself stays English. A
        # wake-up's goal is the runtime's English, not the person's language.
        self._state.response_language = (
            self._last_response_language or "en"
            if woken
            else resolve_response_language(
                user_goal if language_text is None else language_text,
                previous_language=self._last_response_language,
            )
        )
        self._last_response_language = self._state.response_language
        # A deletion that cannot be undone needs the person's own words for it (delete_intent).
        if self.person_source is None:
            said = person_view(user_goal)
            self.executor.person_request = "" if woken else said
        else:
            said = self._take_persons_words()
        self._state.mention_context = mentions.context(self, language_text or "")
        self._state.attached = self._attached
        self._warm_token_encoding()

        # ── Role routing: either passed from outside or detected locally ─────
        # The environment facts (git is usually read ahead) and the router's
        # model call need nothing from each other, so they overlap instead of queueing before the first
        # thought. The facts finish before the executor learns the role.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="kvist-facts") as pool:
            facts = pool.submit(self._set_environment_facts)
            # A shell command's output must not pick the role; a plugin's instructions may.
            self._state.current_agent_role = self._choose_role(without_shell_output(user_goal), routed_role)
            facts.result()
        # Shell risk assessment (command_policy) is role-aware; keep it in
        # sync with the routed role for this run.
        self.executor.set_active_role(self._state.current_agent_role)

        if self.config.verbose:
            self._select_action_model_for_run()
            # selected_action_role is model tier (fast/smart), not agent role
            self._ui.debug_print(
                f"Actual role: {self._state.current_agent_role} | "
                f"Selected tier: {self._state.selected_action_role} | "
                f"Selected model: {self._state.selected_action_model}"
            )

        # ── Chat mode: lightweight path, no JSON protocol ────────
        if self._state.current_agent_role == "chat":
            self._run_id = uuid.uuid4().hex
            try:
                from kernel.vision.vision import prepare_goal
                user_goal = prepare_goal(self, user_goal, images or [])
                self._state.user_goal = user_goal
                result = self._run_chat(user_goal)
            except (ChatRequestCancelled, InterruptedError):
                self._add_to_session_history(
                    user_goal,
                    "chat",
                    self._stopped_chat_reply(),
                    stopped_by_user=True,
                )
                return self._report_cancelled_turn()
            self._add_to_session_history(user_goal, "chat", result)
            return result

        # ── Standard path (coder / devops): single run_loop ──────
        # Run identity: durably activate this run BEFORE any model/tool call.
        # begin_run atomically replaces any prior resumable checkpoint with a
        # NEW phase="starting" record, so a crash before the first step leaves
        # NEW recoverable (no side effect yet) and OLD unreachable — never a
        # window where neither exists.
        self._run_id = uuid.uuid4().hex
        self._pending_action = None
        pending_goal = user_goal
        if images:
            pending_goal += "\n[Image analysis pending. If resuming without image descriptions, ask the user to reattach the images.]"
        self._begin_run(pending_goal, self._run_id)
        try:
            if images:
                from kernel.vision.vision import prepare_goal
                user_goal = prepare_goal(self, user_goal, images)
                self._state.user_goal = user_goal
                self._begin_run(user_goal, self._run_id)
            if not self._state.selected_action_model:
                self._select_action_model_for_run()
            self._state.dependency_versions = detect_dependency_versions(self.executor.workspace)
            self._ui.print_sandbox_notice(self.executor.sandbox_note)
        except (KeyboardInterrupt, InterruptedError):
            return self._report_stop_before_loop(user_goal)
        if self.auto_approval:
            self.executor.approvals.preapprove(
                said, workspace_facts(self.executor.workspace), self.skills.preapprovable(),
                self.executor.workspace,
            )
        result = self._run_loop(user_goal, start_step=1)
        self._record_run_turn(user_goal, result)
        return result

    def _take_persons_words(self) -> str:
        """The person's words for an agent whose goals a model writes.

        Setting them says the person wrote again, which lifts what they declined: so only for words that differ,
        and not for the empty ones of a turn the runtime woke the main agent for.
        """
        words = self.person_source()
        if words and words != self.executor.person_request:
            if words.rpartition(MESSAGE_BREAK)[2].startswith(ANSWER_MARK):
                self.executor.continue_request(words)
            else:
                self.executor.person_request = words
        return words

    def renew_persons_words(self) -> None:
        """Give the guards all that the person said for this task."""
        if self.person_source is None:
            self.executor.continue_request(task_words([self._state.user_goal, *self._state.task_updates]))

    def _record_run_turn(self, user_goal: str, result: str) -> None:
        self._add_to_session_history(
            user_goal,
            self._state.current_agent_role,
            result,
            stopped_by_user=self._state.stopped_by_user,
        )

    def _record_stopped_shell(self, request: str) -> str:
        """A shell-mode command the person stopped: kept for the next request, the model not woken."""
        self._reset_run_state()
        self._state.stopped_by_user = True
        self._state.outside_chat = True
        message = "Команда остановлена." if self._last_response_language == "ru" else "Command stopped."
        self._ui.print_final(message, [], outcome="incomplete")
        self._add_to_session_history(request, "chat", message, stopped_by_user=True)
        self.control.reached_safe_point()
        return message

    def _report_stop_before_loop(self, user_goal: str) -> str:
        """End a turn the user stopped before its first step.

        Nothing ran yet, but the turn is still recorded: the next request may
        well be "carry on", and it has to know this one was cut short.
        """
        self._state.stopped_by_user = True
        message = self._build_cancellation_message()
        self._ui.print_final(message, self._state.user_messages)
        self._record_run_turn(user_goal, message)
        return message

    def select_resume_session(self, session_id: str) -> None:
        """Select an explicit checkpoint without falling back to another session."""
        if not is_valid_session_name(session_id):
            raise ValueError(f"Invalid session id / Неверный id сессии: {session_id!r}")
        document = self._read_session_document(session_id)
        if not document:
            raise ValueError(f"Unknown session / Сессия не найдена: {session_id!r}")
        if document.get("closed") is True:
            raise ValueError(f"Session is closed / Сессия закрыта: {session_id!r}")
        if self._peek_checkpoint(session_id) is None:
            raise ValueError(f"No saved checkpoint / Нет checkpoint: {session_id!r}")
        self.switch_session(session_id)

    def resume(self) -> str | None:
        refusal = self._refuse_closed_session()
        if refusal is not None:
            return refusal
        self._journal.begin_turn("", resumed=True)
        self._announce_turn_started()
        try:
            return self._resume_turn()
        finally:
            self._compact_after_turn()
            self._journal.end_turn()
            self._announce_turn_finished()

    def _announce_turn_started(self) -> None:
        """Tell the tray icon and background memory that a turn runs."""
        if self._tray is not None:
            self._tray.turn_started()
        if self._memory_auto is not None:
            self._memory_auto.turn_started()
            # A model server on this machine answers one request at a time: there the reading waits for the answer.
            if not served_nearby(self):
                self._memory_auto.catch_up(exclude=self.current_session)
        if self._recall is not None:
            self._recall.look(self.current_session)

    def prefetch_git_facts(self) -> None:
        """Read the next request's git facts while the person is still typing it."""
        self._git_facts.prefetch()

    def _announce_turn_finished(self) -> None:
        if self.config.interactive:
            self.prefetch_git_facts()
        if self._tray is not None:
            self._tray.turn_finished()
        if self._memory_auto is not None:
            self._memory_auto.turn_finished(self.current_session)
            self._memory_auto.catch_up(exclude=self.current_session)

    def _resume_turn(self, instruction: str = "", images: list[dict] | None = None, typed: str = "") -> str | None:
        self._reset_cancel()
        self._reset_run_state()
        self._follow_checkpoint_to_its_session()
        result = self._load_checkpoint()
        if result is None:
            return None
        user_goal, last_step = result
        self._journal.describe_turn(user_goal)
        resumed_phase = getattr(self, "_resumed_phase", "executing")

        # Reconcile a mutation that was in-flight when the process died. The
        # checkpoint carries the intended write's pre/intended digests, so we
        # can prove whether it executed instead of blindly replaying it.
        start_step = last_step + 1
        pending = getattr(self, "_pending_action", None)
        if isinstance(pending, dict):
            reconciliation = self._reconcile_pending_action(pending)
            if reconciliation is None:
                return self._report_ambiguous_resume(pending)
            start_step = reconciliation

        # An explicit continuation authorizes another turn without reviving
        # the previous turn's stop limits or losing its collected evidence.
        self._state.consecutive_errors = 0
        self._state.stagnation_count = 0
        self._state.refusals_in_a_row = 0
        self._state.parse_errors = 0
        self._state.step_budget = last_step + self.config.max_steps

        notes = self.skills.restore(self._state.attached_skills)
        if notes:
            self._state.pending_instruction = " ".join([self._state.pending_instruction, *notes]).strip()
        self.skills.resume()
        if self.person_source is not None:
            self._take_persons_words()
        self._state.mention_context = mentions.context(self, typed)
        self._state.attached += self._attached
        self._state.user_goal = user_goal
        if instruction or images:
            self._state.message_id = end_session.next_message_id(self, from_person=True)
            if images:
                from kernel.vision.vision import prepare_goal
                instruction = prepare_goal(self, instruction, images)
            if images or not is_bare_continuation(instruction):
                prefix = "After pausing the work, the person wrote: " if self._state.paused_by_user else ""
                self._state.task_updates.append(prefix + instruction)
            self._state.response_language = resolve_response_language(
                instruction, previous_language=self._last_response_language
            )
            self._state.paused_by_user = False
            self._save_checkpoint(user_goal, start_step - 1)
        self._state.paused_by_user = False
        # The guards still hold the words of the last turn, which may be another session's; a new process holds none.
        self.renew_persons_words()

        # Environment facts are recomputed for the current machine rather than
        # restored: run() sets them, resume() must too or the prompt shows blanks.
        self._warm_token_encoding()
        self._set_environment_facts()
        # Re-detect for the current workspace like run() does; the restored
        # versions may be stale after an interrupted run.
        self._state.dependency_versions = detect_dependency_versions(self.executor.workspace)
        self.executor.set_active_role(self._state.current_agent_role)
        notify = getattr(self._ui, "print_route", None)
        if notify is not None:
            notify(self._state.current_agent_role, "resume")
        if self._state.response_language not in ("ru", "en"):
            self._state.response_language = resolve_response_language(
                user_goal, previous_language=self._last_response_language
            )
        self._last_response_language = self._state.response_language
        if not self._state.selected_action_model or self.model_switched:
            self._select_action_model_for_run()
        self._ui.debug_print(
            f"Restored from checkpoint: goal='{user_goal}', step={last_step}, progress={self._state.progress}%"
        )
        self._ui.debug_print(
            f"Execution model restored: tier={self._state.selected_action_role}, model={self._state.selected_action_model}"
        )
        # A run interrupted before its first step made no external side
        # effect: start NEW from step 1 rather than reviving the superseded run.
        if resumed_phase == "starting":
            start_step = 1
        # A helper shares the main agent's gate, and what that one was allowed ahead is not the helper's to drop.
        if self.auto_approval and not self.is_helper:
            # What was allowed ahead was chosen for the words before the pause, or for another session's task.
            self.executor.approvals.preapprove(
                persons_request(self), workspace_facts(self.executor.workspace), self.skills.preapprovable(),
                self.executor.workspace,
            )
        result = self._run_loop(user_goal, start_step=start_step)
        self._record_run_turn(instruction or user_goal, result)
        return result

    def _follow_checkpoint_to_its_session(self) -> None:
        """Activate the session holding the interrupted run, if it is elsewhere.

        A launch opens its own session, so the checkpoint the user means by
        ``/resume`` usually lives in the session they were in before. Resuming
        into it also restores that conversation, which is the context the
        interrupted run belongs to.
        """
        try:
            if self._peek_checkpoint() is not None:
                return
            holder = self._find_resumable_session()
        except JsonStorageCorruptError:
            return
        if holder is None or holder == self.current_session:
            return
        self.switch_session(holder)
        if self._last_response_language == "ru":
            message = f"Возобновляю прерванную задачу из сессии «{holder}»."
        else:
            message = f"Resuming the interrupted task from session '{holder}'."
        self.console.print(Text(message, style="dim"))

    def _reconcile_pending_action(self, pending: dict[str, Any]) -> int | None:
        """Decide where to resume given an interrupted action.

        Returns the step to resume at, or ``None`` when the outcome is ambiguous
        and Kvist must stop and ask instead of guessing. Distinguishes intent
        (the agent meant to produce content) from provenance (the agent is
        proven to have produced it): matching the intended content alone never
        grants ``/revert`` ownership.
        """
        pending_step = pending.get("step")
        if not isinstance(pending_step, int):
            return None
        # Action identity: a pending action stamped with a different run must
        # never be reconciled against this run.
        run_id = pending.get("run_id")
        if run_id is not None and self._run_id is not None and run_id != self._run_id:
            return None

        # Non-reconcilable side effects (run_shell, delegate_task): their effect
        # cannot be proven from workspace state after a crash, so they are never
        # replayed — the only safe answer is ambiguous.
        if pending.get("action_kind") == "side_effect":
            return None

        path = pending.get("path")
        intended_digest = pending.get("intended_digest")
        if not isinstance(path, str) or not isinstance(intended_digest, str):
            return None
        try:
            outcome = classify_pending_write(
                self.executor.workspace,
                path,
                pending.get("pre_digest"),
                intended_digest,
                run_id=pending.get("run_id"),
                action_id=pending.get("action_id"),
            )
        except JournalUnavailableError:
            # The recovery journal itself is unreadable: we cannot prove anything.
            return None
        if outcome == "ambiguous":
            return None
        if outcome in ("agent_committed", "desired_present"):
            # The desired file state is on disk, so the write must NOT be
            # replayed. Reconstruct the FULL logical post-action runtime state
            # via the same transition normal success uses, then resume past the
            # step. `agent_committed` already carries journal ownership (promoted
            # in-process); `desired_present` is left unowned — authorship is
            # unproven, so `/revert` will not destroy it.
            self._apply_recovered_file_write(pending)
            return pending_step + 1
        # not_executed: the workspace still holds the pre-mutation content, so
        # the step can safely be retried from scratch.
        return pending_step

    def _apply_recovered_file_write(self, pending: dict[str, Any]) -> None:
        """Replay the logical success transition of a recovered file write.

        Routes a synthetic successful command+feedback through the SAME
        ``_register_feedback`` path as normal execution, so plan progression,
        progress, verification re-arm, recent-result state, and step logs are
        reconstructed identically — without re-executing the write.
        """
        from kernel.protocol.protocol import Action, AgentCommand

        action_type = str(pending.get("action_type") or "write_file")
        path = str(pending.get("path") or "")
        step = int(pending.get("step") or self._current_step or 1)
        command = AgentCommand(
            plan_step=str(pending.get("plan_step") or "edit"),
            action=Action(type=action_type, args={"path": path}),
        )
        feedback = {"ok": True, "action_type": action_type, "data": {"path": path}}
        self._register_feedback(step, command, feedback)

    def _report_ambiguous_resume(self, pending: dict[str, Any]) -> str:
        if pending.get("action_kind") == "side_effect":
            action = str(pending.get("action_type", "command"))
            if self._last_response_language == "ru":
                message = (
                    f"Возобновление остановлено: прерванное действие «{action}» "
                    f"могло уже выполниться, и повторять его небезопасно. Проверьте "
                    f"его эффект вручную; checkpoint сохранён. При необходимости "
                    f"начните заново через /new."
                )
            else:
                message = (
                    f"Resume stopped safely: the interrupted '{action}' may have "
                    f"already run, and replaying it is unsafe. Verify its effect "
                    f"manually; the checkpoint is kept. Start over with /new if "
                    f"needed."
                )
            self._ui.print_final(message, [], outcome="incomplete")
            return message

        path = str(pending.get("path", "?"))
        if self._last_response_language == "ru":
            message = (
                f"Возобновление остановлено: невозможно определить, выполнилось ли "
                f"прерванное изменение файла «{path}». Проверьте файл вручную; "
                f"checkpoint сохранён. Исправьте состояние и повторите /resume, "
                f"либо начните заново через /new."
            )
        else:
            message = (
                f"Resume stopped safely: cannot determine whether the interrupted "
                f"write to '{path}' completed. Inspect the file manually; the "
                f"checkpoint is kept. Fix the state and retry /resume, or start "
                f"over with /new."
            )
        self._ui.print_final(message, [], outcome="incomplete")
        return message

    _reset_run_state = reset_run_state
    _run_loop = run_loop
    _finalize_run = finalize_run

    _build_runtime_prompt = build_runtime_prompt
    _format_dependency_versions_for_prompt = format_dependency_versions_for_prompt
    _format_web_facts_for_prompt = format_web_facts_for_prompt
    _compact_for_prompt = compact_for_prompt
    _truncate_for_prompt = truncate_for_prompt
    _build_summary = build_summary

    _call_action_model = call_action_model
    _call_model = call_model
    _call_model_streaming = call_model_streaming
    _create_json_completion = _create_json_completion
    _init_tiktoken_encoding = staticmethod(init_tiktoken_encoding)
    _count_tokens = count_tokens
    _warm_token_encoding = warm_token_encoding
    _trim_prompt_to_token_limit = trim_prompt_to_token_limit
    _trim_chat_messages_to_token_limit = trim_chat_messages_to_token_limit
    _prefer_smart_model = prefer_smart_model
    _select_action_model_for_run = select_action_model_for_run

    _execute_command = execute_command
    _build_error_feedback = build_error_feedback
    _feedback_error_for_model = feedback_error_for_model
    _normalize_error_for_model = normalize_error_for_model
    _register_feedback = register_feedback
    _update_state_from_success = update_state_from_success
    _mark_file_write_applied = mark_file_write_applied
    _update_progress = update_progress
    _register_final_answer = register_final_answer
    _register_safety_refusal = register_safety_refusal
    _seal_run_status = seal_run_status
    _update_recovery_tracking = update_recovery_tracking
    _refresh_completion_requirements = refresh_completion_requirements
    _record_error = record_error
    _feedback_to_line = feedback_to_line
    _feedback_to_detail = feedback_to_detail
    _render_feedback = render_feedback
    _build_early_stop_message = build_early_stop_message
    _build_cancellation_message = build_cancellation_message
    _build_limit_reached_message = build_limit_reached_message
    _build_safety_refusal_message = build_safety_refusal_message
    _action_signature = action_signature
    _record_user_message = record_user_message
    _push_unique = push_unique
    _push_bounded = push_bounded
    _update_verification_evidence = update_verification_evidence
    _is_read_only_violation = _is_read_only_violation

    _prepare_web_search_command = prepare_web_search_command
    _prepare_fetch_url_command = prepare_fetch_url_command
    _append_known_version_to_query = append_known_version_to_query
    _contains_package_token = contains_package_token
    _extract_version_token = extract_version_token
    _extract_fact_from_content = extract_fact_from_content
    _summarize_search_results = summarize_search_results
    _normalize_message = normalize_message

    _sanitize_for_log = sanitize_for_log
    _persist_logs = persist_logs
    _save_checkpoint = save_checkpoint
    _load_checkpoint = load_checkpoint
    _clear_checkpoint = clear_checkpoint
    _create_session = create_session
    _generate_session_name = generate_session_name
    _find_resumable_session = find_resumable_session
    _discard_session_if_empty = discard_session_if_empty
    _begin_run = begin_run
    _peek_checkpoint = peek_checkpoint
    save_session = save_session
    _load_session = load_session
    _read_session_document = read_session_document
    _restore_session_document = restore_session_document
    adopt_session_style = adopt_session_style
    session_style = session_style
    _save_active_session = save_active_session
    _list_sessions = list_sessions
    _delete_session = delete_session
    _store_session_title = store_session_title
    rename_session = rename_session

    # ── Role routing ─────────────────────────────────────────────

    def _choose_role(self, user_goal: str, routed_role: str | None) -> str:
        """Pick the turn's role and tell a UI that listens which way it was chosen."""
        if routed_role:
            decided, source = routed_role, "explicit"
        else:
            decision = self._route_decision(user_goal)
            decided, source = decision.role, decision.source
        role = resume_role(user_goal, decided, self._session_history)
        if role != decided:
            source = "resume"
        if self.config.lite_mode and role == "chat":
            # The chat prompt is as long as the ordinary ones; the lite prompt answers questions too.
            role = "universal"
        notify = getattr(self._ui, "print_route", None)
        if notify is not None:
            notify(role, source)
        return role

    def _route_decision(self, user_goal: str) -> RoleRouteResult:
        """Determine agent role via LLM router (fast_model)."""
        if self.config.lite_mode:
            # One prompt serves every request there; only a ban on changes needs its own role.
            return RoleRouteResult(role="reader" if has_no_write_marker(user_goal) else "universal", source="direct")
        if self.control.interrupted():
            # Stopped before it began: no model is asked for a turn that will not run.
            return RoleRouteResult(role=route_role(user_goal), source="keyword_fallback")
        context = f"workspace: {current_workspace_context(self.executor.workspace)}"
        turns = earlier_turns(self)
        if turns:
            context = f"{context}\n\n{turns}"
        try:
            return call_cancellable(self._cancel_event, lambda: route_role_decision_with_llm(
                user_goal=user_goal,
                client=self.client,
                model=self.config.fast_model,
                extra_headers=request_session_headers(
                    self.config.provider, side_session_id(self.llm_session_id, "router"), "router"
                ),
                context=context,
                on_reply=self._count_router_call,
            ))
        except Exception:
            # Fallback to keyword-based routing
            return RoleRouteResult(role=route_role(user_goal), source="keyword_fallback")

    def _count_router_call(self, messages: list, response: Any, seconds: float) -> None:
        choices = getattr(response, "choices", None)
        content = getattr(choices[0].message, "content", None) if choices else None
        report_usage(self, "router", self.config.fast_model, messages, usage=getattr(response, "usage", None),
                     text=content or "", seconds=seconds)

    # ── Chat mode ────────────────────────────────────────────────

    def _run_chat(self, user_goal: str) -> str:
        """Lightweight chat mode: direct markdown streaming, no JSON protocol."""
        from kernel.agent.system_prompt import build_role_system_prompt
        from kernel.llm.llm_clients import fallback_candidates_for_model

        system_prompt = build_role_system_prompt(self, "chat")

        # Initialize chat history if it doesn't exist
        if not hasattr(self, "_chat_history"):
            self._chat_history = [{"role": "system", "content": system_prompt}]
        elif self._chat_history and self._chat_history[0]["role"] == "system":
            # Refreshed every turn so an edit to KVIST-CHAT.md lands on the
            # next message instead of the next session.
            self._chat_history[0] = {"role": "system", "content": system_prompt}

        use_tag = end_session.available(self, "chat")

        if self.control.interrupted():
            # Stopped before it began: no model is asked, and the next message tells what this one was.
            self._state.outside_chat = True
            self._chat_answer_chunks = []
            raise ChatRequestCancelled

        # Snapshot before the turn mutates history: a cancelled or failed turn
        # must not leave a user message that no answer ever replies to.
        history_before = list(self._chat_history)
        # "content" is what the person wrote and what every screen shows; "sent"
        # is what the model got, replayed unchanged on later turns.
        user_message = {
            "role": "user",
            "content": user_goal,
            "sent": self._chat_turn_message(user_goal, offer_tag=use_tag, earlier=self._chat_history),
            "framed": True,
        }
        self._chat_history.append(user_message)

        # Close to the limit the surgeon cuts the history first (visibly: the compaction event); the trimming
        # below still runs after it and is all that happens when the surgeon fails.
        self._chat_answer_chunks = []
        cut = False
        try:
            if chat_compaction.compact_if_due(self):
                cut = True
                # What was cut stays cut even when this turn fails or is stopped.
                history_before = list(self._chat_history[:-1])
        except (RunCancelled, KeyboardInterrupt) as error:
            self._chat_history = history_before + [user_message, {"role": "assistant", "content": self._stopped_chat_reply()}]
            raise ChatRequestCancelled from error

        # Re-trimmed so the runtime facts can't push the request over the hard input limit.
        whole = [_wire_message(message) for message in self._chat_history]
        wire_history = self._trim_chat_messages_to_token_limit(whole)
        if cut or _text_length(wire_history) < _text_length(whole):
            # The message that told how the person works may be among what was cut.
            told = person_news(self, "\n".join(message["content"] for message in wire_history if message["role"] == "user"))
            if told:
                user_message = self._chat_history[-1]
                # At its head: a message too long for the window is cut in the middle, and it is cut once more now.
                user_message["sent"] = f"{told}\n\n{user_message['sent']}"
                wire_history = self._trim_chat_messages_to_token_limit([_wire_message(message) for message in self._chat_history])

        btw_card.note_chat(self, wire_history)
        content = ""
        last_error: str | None = None

        # Build model list: fast model first, then fallback candidates
        models_to_try: list[str] = [self.config.fast_model]
        try:
            fallbacks = fallback_candidates_for_model(
                self.config.provider,
                self.config.fast_model,
                allow_runtime_fallbacks=True,
            )
            for fb in fallbacks:
                if fb not in models_to_try:
                    models_to_try.append(fb)
        except Exception:
            pass

        self._chat_answer_chunks: list[str] = []
        for attempt, model in enumerate(models_to_try):
            try:
                content = self._chat_reply(wire_history, model, hold_tag=use_tag, hold_thought=use_tag)
                if content:
                    break

                # Empty content (but no exception) — try next model
                last_error = "Model returned empty content"
                continue

            except (ChatRequestCancelled, KeyboardInterrupt) as error:
                # Ordered before ``Exception`` so a stopped turn is never
                # retried against a fallback model. The turn stays in history,
                # answered by what arrived plus a note that the user cut it
                # short, so the next message is read with that in mind.
                self._chat_history = history_before + [
                    user_message,
                    {"role": "assistant", "content": self._stopped_chat_reply()},
                ]
                raise ChatRequestCancelled from error

            except Exception as error:
                last_error = redact_text(
                    str(error).strip() or type(error).__name__
                )
                if attempt < len(models_to_try) - 1:
                    self._ui.debug_print(
                        f"Chat attempt {attempt + 1} failed ({last_error}), "
                        "trying fallback..."
                    )
                continue

        if not content:
            # All models exhausted — show friendly error, don't crash REPL
            self._chat_history = history_before
            self._state.outside_chat = True
            fallback_msg = _no_response_message(self._state.response_language, last_error)
            # An event, not console text: a frontend over stdio never sees the console.
            self._ui.print_error(fallback_msg)
            return fallback_msg

        if use_tag and end_session.tag_only(content):
            content = self._chat_end_session(wire_history, model, content, history_before)
        self._chat_history.append({"role": "assistant", "content": content})
        btw_card.note_chat(self, [*wire_history, {"role": "assistant", "content": content}])
        return content

    def _chat_turn_message(self, user_goal: str, *, offer_tag: bool, earlier: list) -> str:
        """The person's message as the model gets it: this turn's runtime facts, the session, the text."""
        from kernel.agent.system_prompt import message_ethics

        # Who the model is and which model serves this turn are two facts: given
        # only the second, the model named itself after its vendor or another product.
        model_note = (
            f"(Runtime fact: {identity_fact(self.config.provider, self.config.fast_model, self.config.reasoning_effort)})\n\n"
        )
        # Without the host fact a chat reply to "restart the editor" invented
        # that the conversation would be lost; it is on disk.
        host_note = (
            f"(Runtime fact: host = {self._state.system_host})\n\n"
            if self._state.system_host
            else ""
        )
        # The number end_session's tag names; only where the tag is offered.
        cloud_note = (
            f"(Runtime fact: {self._state.system_cloud})\n\n"
            if self._state.system_cloud
            else ""
        )
        workspace_note = (
            f"(Runtime fact: workspace = {self._state.system_workspace})\n\n"
            if self._state.system_workspace
            else ""
        )
        message_note = (
            f"(Runtime fact: this is the person's message #{self._state.message_id}.)\n\n"
            if offer_tag
            else ""
        )
        shown_before = "\n".join(str(message.get("sent", message["content"])) for message in earlier if message["role"] == "user")
        memory = memory_prompt_section(self, [user_goal], shown_before)
        memory_note = f"{memory}\n\n" if memory else ""
        # The hour lets a greeting at two in the night differ from one at noon.
        time_note = (
            f"(Runtime fact: local time = {current_time_context()['current_time']})\n"
            f"({auto_approval_fact(self.auto_approval)})\n\n"
        )
        files = f"{self._state.mention_context}{self._state.attached}".strip()
        return (
            # First, as text that never changes: the message's prefix stays cacheable.
            message_ethics() + "\n\n"
            + model_note + host_note + cloud_note + workspace_note + message_note + memory_note
            + self._chat_session_context(earlier)
            # The person's words stay last: a message too long for the window is cut in the middle, where the files are.
            + time_note + (f"{files}\n\n" if files else "") + _REPLY_END_NOTE + defang_prompt_boundary_tags(user_goal)
        )

    def _chat_session_context(self, earlier: list) -> str:
        """The turns of this session that ``earlier``, the chat messages sent before, do not already tell."""
        entries = getattr(self, "_session_history", None) or []
        if any("sent" in message for message in earlier):
            # Each sent message told what preceded it, so only what followed the last one is new.
            last_chat = max((index for index, entry in enumerate(entries)
                             if entry.get("role") == "chat" and not entry.get("outside_chat")), default=-1)
            entries = entries[last_chat + 1:]
        if not entries:
            return ""
        history_lines = [_CHAT_HISTORY_PREAMBLE]
        # Newest first: when the budget cuts this message it keeps the
        # head and the tail, so the oldest turns are what goes.
        reports = 0
        for entry in reversed(entries):
            if isinstance(entry.get("scheduled_report"), dict):
                reports += 1
                if reports <= scheduled_report.KEPT_IN_PROMPT:
                    history_lines.extend(scheduled_report.render(entry, "    "))
                continue
            history_lines.append(f"- [{entry['role']}] Asked: \"{entry['goal']}\"")
            if entry.get("stopped_by_user"):
                history_lines.append("    Status: the user stopped this turn before it finished.")
            elif entry.get("outside_chat"):
                history_lines.append("    Status: no model answered this message, and the person was told so.")
            # A chat reply is already in _chat_history as an assistant message.
            if entry["role"] != "chat" and entry.get("result"):
                history_lines.append(f"    Answered: {entry['result']}")
            exchanges = trajectory.exchange_context(self, entry)
            for action in exchanges if exchanges is not None else entry.get("actions", []):
                history_lines.append(f"    Action and result: {json.dumps(action, ensure_ascii=False, default=str)}")
            for output in entry.get("outputs", []):
                history_lines.append(f"    Output: {output}")
        already = [str(message.get("sent", "")) for message in earlier]
        files = earlier_files(entries, shown="\n".join([*already, self._state.attached]))
        if files:
            history_lines.append(files)
        return defang_prompt_boundary_tags("\n".join(history_lines)) + "\n\n---\n\n"

    def _chat_reply(self, messages: list, model: str, *, hold_tag: bool, hold_thought: bool = False) -> str:
        """One chat reply, shown as it arrives; a reply that is the end_session tag is never shown."""
        from kernel.agent.agent_model import settle_streaming

        call_cancellable(self._cancel_event, lambda: settle_streaming(self, model))
        if self.config.stream:
            return self._stream_chat_response(messages, model=model, hold_tag=hold_tag, hold_thought=hold_thought)
        content = self._complete_chat(messages, model)
        if not (hold_tag and end_session.tag_only(content)):
            self._ui.print_user_markdown(content)
        return content

    def _complete_chat(self, messages: list, model: str) -> str:
        from kernel.agent.agent_model import _completion_reasoning

        safe_history = redact_value(messages)
        assert isinstance(safe_history, list)
        chat_kwargs: dict[str, Any] = {
            "model": model,
            "messages": safe_history,
            USAGE_KIND_KEY: "chat",
        }
        merge_reasoning_kwargs(
            chat_kwargs,
            self.config.provider,
            self.config.reasoning_effort,
        )
        begin_call(self, sum(self._count_tokens(str(message.get("content", ""))) for message in safe_history))
        started = time.monotonic()
        response = _create_completion_with_reasoning_fallback(self, chat_kwargs)
        content = safe_extract_completion_content(response, self.config.provider, model)
        self._record_chat_call(safe_history, model, content, _completion_reasoning(response), time.monotonic() - started)
        return content

    def _record_chat_call(self, messages: list, model: str, content: str, reasoning: str, seconds: float) -> None:
        """Keep one completed chat call in the trajectory; its cost is counted where the request is sent."""
        input_tokens = sum(self._count_tokens(str(message.get("content", ""))) for message in messages)
        output_tokens = self._count_tokens(content) + self._count_tokens(reasoning)
        trajectory.note_call(
            self, kind="chat", protocol="text", model=model, messages=messages, tools=None,
            response={"content": content, "reasoning": reasoning},
            usage={"input_tokens": input_tokens, "output_tokens": output_tokens, "source": "estimated"},
            seconds=seconds,
        )

    def _chat_end_session(self, wire_history: list, model: str, tag_reply: str, history_before: list) -> str:
        """Run a chat reply that is the end_session tag through the one gate.

        Returns the turn's answer for the person and the history: WARNING,
        CLOSED, or the model's words after a declined review or a refused tag.
        The tag exchange lives only in this turn's requests.
        """
        message_id = end_session.flag_tag(tag_reply)
        try:
            if message_id is None:
                return self._chat_words(model)
            flag_args: dict[str, Any] = {"message_id": message_id}
            if end_session.flag_tag_is_request(tag_reply):
                flag_args["request"] = True
            flagged = end_session.handle(self, _end_session_command(flag_args), tag_syntax=True)
            if flagged.log["answer"] == "warning":
                return end_session.warning_text(self._state.response_language)
            if flagged.log["answer"] == "notice":
                return end_session.notice_text(self._state.response_language)
            if flagged.log["answer"] == "review":
                # The review is answered with the tag, so it is never streamed.
                exchange = [*wire_history, {"role": "assistant", "content": tag_reply}, _runtime_message(flagged.answer)]
                decision_reply = self._complete_chat(exchange, model)
                # The reply itself goes into the log: without it a decline and
                # an unreadable answer look the same afterwards.
                unread = f"the review reply was not the decision tag: {json.dumps(decision_reply, ensure_ascii=False)}"
                decision = end_session.decision_tag(decision_reply)
                confirm, reason = decision or (False, unread)
                verdict = end_session.handle(
                    self,
                    _end_session_command({"confirm": confirm, "reason": reason}),
                    unread_reply=None if decision else decision_reply,
                )
                if verdict.final_message:
                    self._state.session_closed = True
                    self._ui.print_final(verdict.final_message, [], outcome="closed")
                    return verdict.final_message
            return self._chat_words(model)
        except (ChatRequestCancelled, KeyboardInterrupt) as error:
            self._chat_history = history_before + [
                self._chat_history[-1],
                {"role": "assistant", "content": self._stopped_chat_reply()},
            ]
            raise ChatRequestCancelled from error
        except Exception as error:
            # The gate has already acted, so the turn is answered, not retried.
            detail = redact_text(str(error).strip() or type(error).__name__)
            message = _no_response_message(self._state.response_language, detail)
            self._ui.print_error(message)
            return message
        finally:
            self._persist_end_session_log()

    def _chat_words(self, model: str) -> str:
        """The turn's answer after end_session acted: asked as if the tool had never been offered.

        The tool has done its part in this turn, so the request carries neither
        the tag nor the review nor the tool's block. A reply that is still the
        tag is never shown: one retry with a runtime fact, then a fixed line.
        """
        messages = self._chat_words_history()
        reply = self._chat_reply(messages, model, hold_tag=True)
        if not end_session.tag_only(reply):
            return reply
        messages[-1] = {**messages[-1], "content": f"{messages[-1]['content']}\n\n{_WORDS_NOTE}"}
        reply = self._chat_reply(messages, model, hold_tag=True)
        if not end_session.tag_only(reply):
            return reply
        end_session.log_tag_instead_of_words(self)
        carry_on = end_session.carry_on_text(self._state.response_language)
        self._ui.print_user_markdown(carry_on)
        return carry_on

    def _chat_words_history(self) -> list:
        """The first call's conversation without the tool: its system prompt, earlier turns, this message."""
        from kernel.agent.system_prompt import build_role_system_prompt

        system_prompt = build_role_system_prompt(self, "chat", offer_end_session=False)
        earlier = [_wire_message(message) for message in self._chat_history[:-1] if message["role"] != "system"]
        message = self._chat_turn_message(self._state.user_goal, offer_tag=False, earlier=self._chat_history[:-1])
        turn = {"role": "user", "content": f"{message}\n\n{_AFTER_TOOL_NOTE}"}
        history = [{"role": "system", "content": system_prompt}, *earlier, turn]
        return self._trim_chat_messages_to_token_limit(history)

    def _persist_end_session_log(self) -> None:
        """A chat turn has no run log of its own; one that used end_session gets one."""
        try:
            self._persist_logs(self._state.user_goal)
        except (JsonStorageError, OSError) as error:
            self._ui.debug_print(f"end_session log not written: {redact_text(str(error))}")

    def _stopped_chat_reply(self) -> str:
        note = (
            "[Ответ остановлен пользователем до завершения.]"
            if self._state.response_language == "ru"
            else "[The user stopped this reply before it finished.]"
        )
        partial = "".join(getattr(self, "_chat_answer_chunks", [])).rstrip()
        if end_session.tag_prefix_state(partial) != "text":
            # Never shown, so never kept: the start of an end_session tag.
            partial = ""
        return f"{partial}\n\n{note}" if partial else note

    def _report_cancelled_turn(self) -> str:
        message = (
            "Ответ остановлен вами."
            if self._state.response_language == "ru"
            else "Reply stopped by you."
        )
        self.console.print(Text(message, style="yellow"))
        return message

    def _stream_chat_response(
        self, messages: list, model: str | None = None, *, hold_tag: bool = False, hold_thought: bool = False
    ) -> str:
        """Stream chat response as markdown directly to console."""
        stream_model = model or self.config.fast_model
        safe_messages = redact_value(messages)
        assert isinstance(safe_messages, list)
        stream_kwargs: dict[str, Any] = {
            "model": stream_model,
            "messages": safe_messages,
            "stream": True,
            USAGE_KIND_KEY: "chat",
        }
        merge_reasoning_kwargs(
            stream_kwargs, self.config.provider, self.config.reasoning_effort
        )
        begin_call(
            self,
            sum(
                self._count_tokens(str(message.get("content", "")))
                for message in safe_messages
                if isinstance(message, dict)
            ),
        )
        started = time.monotonic()
        try:
            stream = call_cancellable(
                self._cancel_event, lambda: _create_completion_with_reasoning_fallback(self, stream_kwargs)
            )
        except (KeyboardInterrupt, RunCancelled) as error:
            raise ChatRequestCancelled from error
        complete = False
        try:
            content = self._consume_chat_stream(stream, hold_tag=hold_tag, hold_thought=hold_thought)
            complete = True
            self._record_chat_call(
                safe_messages, stream_model, content, "".join(getattr(self, "_last_chat_reasoning", []) or []),
                time.monotonic() - started,
            )
            return content
        except KeyboardInterrupt as error:
            raise ChatRequestCancelled from error
        finally:
            # Applies to cancellation, provider failure, and success alike:
            # an abandoned HTTP stream would otherwise hold its connection.
            self._close_chat_stream(stream)
            if not complete:
                trajectory.note_call(
                    self, kind="chat", protocol="text", model=stream_model, messages=safe_messages, tools=None,
                    response={"interrupted": True, "content": "".join(self._chat_answer_chunks),
                              "reasoning": "".join(self._last_chat_reasoning)},
                    usage={}, seconds=time.monotonic() - started,
                )

    def _close_chat_stream(self, stream: Any) -> None:
        close = getattr(stream, "close", None)
        if close is None:
            return
        try:
            close()
        except Exception as error:
            # Already unwinding; a close failure must not replace the reason
            # we are here, but it is reported rather than swallowed.
            self._ui.debug_print(
                f"Chat stream close failed: {redact_text(str(error))}"
            )

    def _consume_chat_stream(self, stream: Any, *, hold_tag: bool = False, hold_thought: bool = False) -> str:
        """Show a streamed reply as it arrives and return it.

        ``hold_tag`` holds back the first characters until they show whether
        the reply opens with the end_session tag. One that does is never
        shown; any other is released whole the moment that is clear.
        ``hold_thought`` (with ``hold_tag``) holds the thinking back as well:
        where the tag is offered, a call that ends in it is the tool's own
        move, and the person never sees what led to it.
        """
        chunks: list[str] = []
        holding = hold_tag
        holding_thought = hold_thought
        # Shared, not copied: if the user stops the reply mid-stream, the turn
        # is recorded with whatever had arrived by then.
        self._chat_answer_chunks = chunks
        reasoning_chunks: list[str] = []
        self._last_chat_reasoning = reasoning_chunks

        last_update = time.monotonic()
        last_reasoning_update = last_update

        with self._ui.live_markdown() as update_markdown:
            reasoning_update = getattr(update_markdown, "reasoning", None)
            for chunk in _until_cancelled(self._cancel_event, stream):
                # The same flag the action loop watches (see agent_model's
                # stream loop). Without it a cancel requested from another
                # thread — the GUI's only way to stop a turn — was ignored
                # here and a chat answer kept streaming to its end.
                if self._cancel_event.is_set():
                    raise ChatRequestCancelled
                text = ""

                # 1. OpenAI variant (strict objects with attributes)
                delta = safe_extract_stream_delta(chunk)
                if delta is not None:
                    text = getattr(delta, "content", "") if not isinstance(delta, dict) else delta.get("content", "")

                # 2. freeflow-llm variant (raw dicts)
                elif isinstance(chunk, dict):
                    if "choices" in chunk and chunk["choices"]:
                        text = chunk["choices"][0].get("delta", {}).get("content", "")
                    else:
                        text = chunk.get("content", "")

                # 3. freeflow-llm variant (simple object with content field)
                elif hasattr(chunk, "content"):
                    text = chunk.content

                # 4. Fallback for raw string
                elif isinstance(chunk, str):
                    text = chunk

                note_generated(self, lambda: "".join(reasoning_chunks) + "".join(chunks))
                reasoning_text = safe_extract_reasoning_delta(delta)
                if reasoning_text:
                    append_reasoning_delta(reasoning_chunks, reasoning_text)
                    now = time.monotonic()
                    if reasoning_update is not None and not chunks and not holding_thought and now - last_reasoning_update > 0.1:
                        reasoning_update("".join(reasoning_chunks))
                        last_reasoning_update = now

                if text:
                    # The first answer token seals thinking: flush whatever
                    # reasoning was buffered so a fast stream never drops it.
                    if not chunks and reasoning_update is not None and reasoning_chunks and not holding_thought:
                        reasoning_update("".join(reasoning_chunks))
                    chunks.append(text)
                    unsend.begun(self)
                    if holding:
                        holding = end_session.tag_prefix_state("".join(chunks)) != "text"
                        if holding:
                            continue
                        if holding_thought and reasoning_update is not None and reasoning_chunks:
                            reasoning_update("".join(reasoning_chunks))
                        holding_thought = False
                        update_markdown("".join(chunks))
                        last_update = time.monotonic()
                        continue

                    # Throttle rendering to ~10 FPS to prevent CPU choke
                    now = time.monotonic()
                    if now - last_update > 0.1:
                        update_markdown("".join(chunks))
                        last_update = now

            # Final update to guarantee the last parts are rendered. A reply
            # still held is shown now, with any thinking held behind it, unless
            # it is the tag and nothing else.
            reply = "".join(chunks)
            hidden = holding and end_session.tag_only(reply)
            if reasoning_update is not None and reasoning_chunks and not hidden and (holding_thought or not chunks):
                reasoning_update("".join(reasoning_chunks))
            if not hidden:
                update_markdown(reply)

        return "".join(chunks)
