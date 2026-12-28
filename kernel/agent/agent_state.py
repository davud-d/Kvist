# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Effectively unlimited: an interactive run asks past it, a headless one stops.
DEFAULT_MAX_STEPS = 150_000


class RunCancelled(Exception):
    """The user interrupted an action-loop run while the model was generating.

    Raised from the streaming action call when a cancellation was requested, so
    the loop stops on its normal safe-stop path instead of running the model
    call to completion. Cancellation surfaces the work already done; it never
    rolls anything back and never aborts an action that is already executing.
    """


@dataclass(slots=True)
class AgentConfig:
    provider: str = "openai"
    fast_model: str = "gpt-5-mini"
    smart_model: str = "gpt-5-mini"
    # Model used for background session-title generation (session_titler.py).
    # Empty means "derive": the fast tier is already the cheapest configured
    # model for the active provider, so it is the default rather than a
    # fourth model id the user has to set explicitly.
    title_model: str = ""
    # Model that cuts the conversation down when it nears the context limit
    # (compaction.py). Empty means "derive": the fast tier, for the same reason
    # as ``title_model`` — cheap, and the job is reading, not reasoning.
    compact_model: str = ""
    vision_model: str = ""
    max_steps: int = DEFAULT_MAX_STEPS
    stagnation_limit: int = 6
    max_consecutive_errors: int = 6
    # Accepted for compatibility with existing configurations; calls have no
    # repetition quota. max_steps bounds every run instead.
    repeat_action_limit: int = 4
    summary_recent_events: int = 8
    recent_feedback_limit: int = 4
    # How many *full* action payloads stay in the prompt, one per distinct
    # action. At 3 a file read fell out of context three steps later and the
    # model re-read it; at 8, once a response could carry a batch of 8 actions,
    # one batch of listings pushed every file read out before the model could
    # edit from it. Reads are not capped per response, so 35 leaves room for a
    # response of a few dozen reads. The prompt budget (context_budget.py) is what actually caps
    # the size.
    detailed_feedback_limit: int = 35
    # Char caps on one action payload and on one string inside it. They exist to
    # stop a single runaway value from filling the window, not to summarize: a
    # file the executor already capped at max_read_chars must reach the model
    # whole, so prompt_value_char_limit is never below that cap.
    prompt_result_char_limit: int = 400_000
    prompt_value_char_limit: int = 200_000
    cache_enabled: bool = True
    persist_logs: bool = True
    logs_dirname: str = ".kvist/logs"
    state_filename: str = ".kvist/state.json"
    # Global reasoning-effort level on the Kvist scale (reasoning_effort.py):
    # false|low|medium|high|xhigh|max. Translated per provider at call time.
    reasoning_effort: str = "medium"
    max_retries: int = 2
    retry_base_delay: float = 2.0
    # 0 means "derive from the active model's real context window"
    # (context_budget.py). Non-zero pins it for embedders and tests; people pin
    # it with the AGENT_MAX_CONTEXT_TOKENS env var, which wins over both.
    max_context_tokens: int = 0
    runtime_model_fallbacks_enabled: bool = False
    stream: bool = True
    # Nobody has asked this provider for a stream yet: the first run does and sets ``stream``.
    stream_unsettled: bool = False
    verbose: bool = False
    api_request_interval: float = 5.0
    # True when the interval above is the user's own choice (/settings-api), so
    # it outranks the per-provider pacing table in agent_model — a number the
    # user typed for OpenAI must not be silently zeroed by that table.
    api_interval_user_set: bool = False
    api_timeout: float = 60.0
    # Set only by the interactive frontends (classic terminal, stdio-multi,
    # ACP): end_session needs a person reading the conversation.
    end_session_enabled: bool = False
    # Read finished sessions into memory in the background (kernel/memory/auto.py).
    # Only the interactive frontends: a headless run or a test must never call a
    # model on its own, and the person's consent is asked in a dialog.
    memory_auto_processing: bool = False
    # A person answers dialogs (the GUI, the terminals, ACP). False for
    # headless runs and helpers: a question then reports "no_interactive_user"
    # and an approval is refused instead of waiting for nobody.
    interactive: bool = False
    # The person hears the answers (a voice frontend): the role prompts get the
    # VOICE MODE section and a fast model narrates while the strong one thinks.
    voice_mode: bool = False
    dive_mode: bool = False
    # The short prompt and tool set for small local models (lite_mode.py).
    lite_mode: bool = False
    # The narrator stays quiet for the first seconds of a model call, since a
    # quick call needs no company, then speaks at most once per interval.
    narrator_delay_seconds: float = 4.0
    narrator_interval_seconds: float = 6.0
    # How much of the work so far the narrator is shown, newest steps first.
    narrator_context_tokens: int = 2000
    # How much of this turn's work the aside is shown: the strong model's
    # thinking, its words and every call with what came back. Fast models
    # have large windows, and a line that misses what the work showed is noise.
    aside_context_tokens: int = 15000


PLAN_OFFERED = "offered"
PLAN_PLANNING = "planning"
PLAN_APPROVED = "approved"


@dataclass(slots=True)
class RunState:
    presence: Any = field(default=None, kw_only=True, repr=False, compare=False)
    # (run, text) of the notes this task left for neighboring sessions.
    neighbor_notes: list[tuple[str, str]] = field(default_factory=list, kw_only=True, repr=False, compare=False)
    current_agent_role: str = "coder"
    # Background-job output the model has not seen yet. Kept until a model call
    # succeeds so a retried request still carries it; ``job_note_sent`` is the
    # part already appended to a native conversation.
    job_note: str = ""
    job_note_sent: str = ""
    # Language ("ru"/"en") of the runtime's own canned strings, resolved by
    # language_policy; the model is told to follow the request's language.
    response_language: str = "en"
    system_os: str = ""
    system_shell: str = ""
    system_project: str = ""
    system_git: str = ""
    system_git_details: str = ""
    system_workspace: str = ""
    system_scratchpad: str = ""
    system_sandbox: str = ""
    system_host: str = ""
    system_cloud: str = ""
    user_goal: str = ""
    mention_context: str = ""
    # The framed text of what an editor sent with this task's messages: the goal only marks where it stood, and an
    # unsaved buffer cannot be read again, so it is kept with the task and with the turn.
    attached: str = ""
    # A turn recorded as chat that the chat conversation does not hold: no model answered it, or none was asked.
    outside_chat: bool = False
    # What the conversation this turn's prompt joins already says: memory shows a line once per conversation.
    shown_before: str = field(default="", repr=False, compare=False)
    create_goal: bool = False
    modify_goal: bool = False
    # Writes are hard-blocked, so only an authoritative source sets it: the
    # reader role or an explicit "do not modify" request.
    read_only_goal: bool = False
    # A keyword guess used only for recording observations, never for gates.
    verify_only_goal: bool = False
    # The user asked for a substantive spoken answer (explain/describe/list/
    # "what would you change"), not just a file mutation or a yes/no check.
    # Such a task must end with the model's own final_answer, never with the
    # synthetic auto-completion stub.
    report_goal: bool = False
    # Plan mode (plan_mode.py). "" until the model offers a plan, then
    # "offered" (the person declined it; work continues), "planning" (read-only
    # exploration until propose_plan is accepted) or "approved".
    plan_phase: str = ""
    # The accepted plan, kept whole: it is model-visible input, so it is also
    # in the checkpoint and the prompt.
    approved_plan: str = ""
    # The task list as the model last sent it (the tasks tool): {"title", "status"} each.
    tasks: list[dict[str, str]] = field(default_factory=list)
    # User clarifications remain part of the task across stops and resumes.
    task_updates: list[str] = field(default_factory=list)
    task_cancelled: bool = False
    # How plan mode ended for this turn ("declined", "not_accepted",
    # "approved", or ""); recorded in session history for the next turn.
    plan_outcome: str = ""
    # The number of the person's message this turn answers (end_session.py);
    # 0 for a resumed turn, which has no new message.
    message_id: int = 0
    # Set by end_session when it hands the model END_SESSION REVIEW; the
    # decision call is accepted only while it is set, so only in this turn.
    end_session_review: dict[str, Any] | None = None
    # end_session closed the session in this turn.
    session_closed: bool = False
    selected_action_role: str = ""
    selected_action_model: str = ""
    progress: int = 0
    summary: str = ""
    files_read: list[str] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    file_versions: dict[str, list[int] | None] = field(default_factory=dict)
    pending_verification_paths: list[str] = field(default_factory=list)
    security_policy_violations: list[str] = field(default_factory=list)
    # Legacy completion-gate fields retained in persisted state for old clients.
    # They are cleared on load and never restrict actions or completion.
    required_artifacts: list[str] = field(default_factory=list)
    missing_artifacts: list[str] = field(default_factory=list)
    verification_evidence: list[str] = field(default_factory=list)
    completion_blockers: list[str] = field(default_factory=list)
    completion_blocker_kinds: list[str] = field(default_factory=list)
    required_next_actions: list[str] = field(default_factory=list)
    completion_ready: bool = False
    # Sealed outcome of the run: "in_progress" until finalize, then "completed"
    # or "blocked". A model-declared finish completes the run; explicit
    # incomplete outcomes, cancellation and runtime limits leave it blocked.
    run_status: str = "in_progress"
    # The user stopped this run (Ctrl+C, Escape, the GUI's cancel). Recorded in
    # session history so later turns know the work was cut short on purpose.
    stopped_by_user: bool = False
    # The person paused (not stopped) this task: the next message continues it
    # and is presented to the model as the correction that follows a pause.
    paused_by_user: bool = False
    # Skills attached to this task ({id, version, digest}), restored on resume.
    attached_skills: list[dict[str, Any]] = field(default_factory=list)
    # The model ended the run with outcome "incomplete": seals as "blocked"
    # however clean the evidence looks, because nothing was claimed as done.
    finished_incomplete: bool = False
    # Exit code of the latest run_shell that actually ran (None until one
    # does). This is an observation, not a prerequisite for finishing.
    last_shell_returncode: int | None = None
    # Legacy refusal count, unused by the model-owned completion path.
    finish_refusals: int = 0
    # Blank cells observed in CSV/TSV reads. Legacy flag fields are unused;
    # accounting for missing data is the model's responsibility.
    empty_data_cells: list[str] = field(default_factory=list)
    empty_cells_flagged: bool = False
    security_removal_flagged: bool = False
    # Rule texts of hard environment denials seen this run (e.g. a sandbox
    # security refusal). Logged only; a denial never obliges the model to
    # try other approaches before finishing.
    hard_denial_rules: list[str] = field(default_factory=list)
    # Distinct action signatures attempted since the most recent hard denial.
    # Until two exist the denial still counts as an unresolved error.
    recovery_signatures: set[str] = field(default_factory=set)
    recovery_pending: bool = False
    recent_feedback: list[str] = field(default_factory=list)
    recent_events: list[str] = field(default_factory=list)
    recent_result_details: list[str] = field(default_factory=list)
    # The action signature each detail came from, index-aligned with
    # recent_result_details ("" when unknown, e.g. an older checkpoint).
    recent_result_signatures: list[str] = field(default_factory=list)
    # Native tool calling (native_tools.py): None until the first step decides.
    # The native conversation has its own session log for resume and follow-ups.
    native_tools: bool | None = None
    # Probes of this run that got no answer; the run asks again on its next step
    # until the count reaches the limit in agent_runtime, then stays on text.
    native_probe_failures: int = 0
    # The provider took the probe and refused the tools of a real request: the run opens a text conversation anew.
    native_refused: bool = False
    # The conversation was begun on another model, and the present one has not accepted it yet.
    carried_to_model: bool = False
    # Requests repeated in a row after the provider's safety filter stopped the reply (safety_retry.py).
    safety_retries: int = 0
    # The thinking of the newest response, as far as it has come: /btw is told what is being thought about now.
    live_thinking: str = ""
    # Both APIs were already asked again after a refusal (agent_model.reprobe_wire).
    wire_reprobed: bool = False
    # The (mode, reason) last sent as a tool_mode event, so only a change is announced.
    tool_mode_sent: tuple[str, str] | None = None
    # The run's conversation, on both protocols (agent_runtime._grow_conversation).
    native_messages: list[dict[str, Any]] = field(default_factory=list)
    # Fixed at the run's first native step; later only skill tools are appended (agent_runtime._native_tool_defs).
    native_tool_defs: list[dict[str, Any]] = field(default_factory=list)
    native_note_sent: str = ""
    # The size (provider tokens) the request must reach before compaction is tried again: set after
    # every attempt, successful or not, so a run never pays for the surgeon on every step
    # (agent/compaction_run.py).
    compaction_next_at: int = 0
    # The surgeon has no model to run on, and the person was told: said once per run, not at every attempt.
    compaction_unavailable_told: bool = False
    # (the conversation list, how many of its messages the last request carried, that request's size in the
    # provider's tokens): what compaction_run starts from, so a step far below the limit measures only the
    # messages added since instead of tokenizing the whole conversation again.
    compaction_sent: tuple[list[dict[str, Any]], int, int] | None = None
    # Text in pending_instruction that did not come from the runtime (a helper's follow-ups from the main
    # agent, the person's words about a plan, an instruction restored from a checkpoint, whose origin is
    # not known). A message that carries any of it is not marked as the runtime's.
    outside_instructions: list[str] = field(default_factory=list)
    # Legacy inspection-nudge counter, no longer used to direct the workflow.
    inspection_note_streak: int = 0
    # (provider, model) pairs already warned about this run for a dropped
    # reasoning-control kwarg / dropped JSON mode (agent_model.py). Warned once
    # per run rather than once per process: the rejection itself is cached at
    # process scope, but a fresh run is a fresh chance to notice it.
    warned_reasoning_unsupported: set[tuple[str, str]] = field(default_factory=set)
    warned_json_mode_unsupported: set[tuple[str, str]] = field(default_factory=set)
    error_history: list[str] = field(default_factory=list)
    error_patterns: dict[str, int] = field(default_factory=dict)
    seen_actions: dict[str, int] = field(default_factory=dict)
    # Legacy corrective-guard counts retained for old state documents.
    blocked_actions: dict[str, int] = field(default_factory=dict)
    # Legacy read quota, ignored and cleared on checkpoint load.
    corrective_read_budget: int = 0
    # Legacy diff heuristic, ignored by completion and cleared on checkpoint load.
    destructive_diff: str = ""
    stalled_reasons: list[str] = field(default_factory=list)
    # Byte ranges of this turn's replies and results in the session exchange log.
    exchange_records: list[list[int]] = field(default_factory=list)
    step_logs: list[dict[str, Any]] = field(default_factory=list)
    user_messages: list[str] = field(default_factory=list)
    dependency_versions: dict[str, str] = field(default_factory=dict)
    web_search_history: list[dict[str, Any]] = field(default_factory=list)
    web_sources: list[str] = field(default_factory=list)
    web_facts: list[str] = field(default_factory=list)
    applied_facts: list[dict[str, str]] = field(default_factory=list)
    consecutive_errors: int = 0
    stagnation_count: int = 0
    # How many of those failures in a row were the person (or the classifier answering for them)
    # not approving an action: counted apart because they say nothing about the model's ability.
    refusals_in_a_row: int = 0
    # Steps this run may still use. Seeded from config.max_steps and
    # extended only when the user answers the budget question.
    step_budget: int = 0
    parse_errors: int = 0
    read_only_streak: int = 0
    pending_instruction: str = ""
    rolling_summaries: dict[int, str] = field(default_factory=dict)
    # What the auto-mode classifier decided this run: for the run log, never for the screen.
    auto_decisions: list[dict[str, str]] = field(default_factory=list)
    last_action_signature: str = ""
    last_progress: int = 0
    last_web_query: str = ""
    last_web_thought: str = ""
    cached_static_prompt: str = ""
    cached_static_suffix: str = ""
