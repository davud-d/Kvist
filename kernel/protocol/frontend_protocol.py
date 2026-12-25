# -*- coding: utf-8 -*-
from __future__ import annotations

import queue
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from kernel.llm.model_names import model_names


PROTOCOL_VERSION = 1


# --- Out events (core -> frontend) -------------------------------------------
# Pure data. No imports of agent/rich/redaction modules: redaction of action
# args happens in the transport adapter, not here.


@dataclass(slots=True)
class HelloEvent:
    protocol_version: int = PROTOCOL_VERSION
    provider: str | None = None
    models: dict[str, str] | None = None
    role: str | None = None
    approval_mode: str | None = None
    # Optional additive fields (still protocol v1: frontends ignore unknown
    # fields): the active named session and whether it holds a resumable
    # checkpoint. Session lifecycle operations themselves go through the
    # separate --session-op mode, not this stream.
    session: str | None = None
    has_checkpoint: bool | None = None
    # stdio-multi extras: the current reasoning-effort level and the command
    # names the core can execute.
    effort: str | None = None
    commands: list[str] | None = None
    # The running kvist's own version (version.kvist_version()), for a
    # frontend footer or a bug report — never part of the handshake check.
    kvist_version: str | None = None
    # The folder this core works in, absolute on the machine the core runs on. For a core on a server the proxy adds
    # ``location`` (machine name, a colon, that path), which is what a frontend shows instead of its own stand-in folder.
    workspace: str | None = None
    # Where the person's two approval switches stand at connection time, so a frontend that shows them (a footer
    # with the permission mode) starts from the truth: ``auto_approval`` is auto mode, ``edit_mode`` is
    # "manual" (file edits ask first) or "accept_edits". ``approval_mode`` above is only the launch argument.
    auto_approval: bool | None = None
    edit_mode: str | None = None
    # What /name saved, ``{"name": str, "form"?: "masculine"|"feminine"}``, for a frontend that greets the person
    # by name. Absent when no name is set.
    person: dict[str, str] | None = None
    # True only on the early hello of a start in a folder whose .kvist is foreign: the core has no agent yet and asks
    # one question (an input_request with purpose "foreign_state") before it reads anything; the real session follows
    # as a ``session`` event. ``session`` is "" and ``has_checkpoint`` False in that hello.
    state_pending: bool | None = None
    # The session works in its own copy of the project: ``{"branch": str, "path": str}``. Absent when it does not.
    worktree: dict[str, str] | None = None
    type: ClassVar[str] = "hello"

    def to_dict(self) -> dict:
        payload = {
            "type": self.type,
            "protocol_version": self.protocol_version,
        }
        if self.provider is not None:
            payload["provider"] = self.provider
        if self.models is not None:
            payload["models"] = self.models
            payload["model_names"] = model_names(self.models.values(), self.provider or "")
        if self.role is not None:
            payload["role"] = self.role
        if self.approval_mode is not None:
            payload["approval_mode"] = self.approval_mode
        if self.session is not None:
            payload["session"] = self.session
        if self.has_checkpoint is not None:
            payload["has_checkpoint"] = self.has_checkpoint
        if self.effort is not None:
            payload["effort"] = self.effort
        if self.commands is not None:
            payload["commands"] = self.commands
        if self.kvist_version is not None:
            payload["kvist_version"] = self.kvist_version
        if self.workspace is not None:
            payload["workspace"] = self.workspace
        if self.worktree is not None:
            payload["worktree"] = self.worktree
        if self.auto_approval is not None:
            payload["auto_approval"] = self.auto_approval
        if self.edit_mode is not None:
            payload["edit_mode"] = self.edit_mode
        if self.person is not None:
            payload["person"] = self.person
        if self.state_pending:
            payload["state_pending"] = True
        return payload


@dataclass(slots=True)
class ManifestEvent:
    """UI-facing catalogue of roles, providers, effort levels, etc.

    Sent once right after the hello so a frontend can populate its pickers from
    the core rather than hardcoding its own copies.  The payload is built by
    ``core_manifest.build_manifest``.
    """

    manifest: dict
    type: ClassVar[str] = "manifest"

    def to_dict(self) -> dict:
        return {"type": self.type, **self.manifest}

@dataclass(slots=True)
class LiveStartEvent:
    type: ClassVar[str] = "live_start"

    def to_dict(self) -> dict:
        return {"type": self.type}


@dataclass(slots=True)
class LiveStopEvent:
    type: ClassVar[str] = "live_stop"

    def to_dict(self) -> dict:
        return {"type": self.type}


@dataclass(slots=True)
class StatusEvent:
    user_message: str
    status: str
    step: int
    progress: int
    plan_step: str
    is_error: bool
    type: ClassVar[str] = "status"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "user_message": self.user_message,
            "status": self.status,
            "step": self.step,
            "progress": self.progress,
            "plan_step": self.plan_step,
            "is_error": self.is_error,
        }


@dataclass(slots=True)
class StepEvent:
    step: int
    plan_step: str
    thought: str
    user_message: str
    action_type: str
    action_args: dict
    reasoning_seconds: float = 0.0
    action_description: str = ""
    # Additive (protocol v1 unchanged): the call this step runs and the model
    # response it came from. ``thought`` is always "" since the v2 contract;
    # ``user_message`` carries the response's words on the first step of its
    # batch and "" on the others, so an older frontend shows them once.
    call_id: str = ""
    batch_id: str = ""
    # Internal, for the translation to the frontend (docs/TOOL_VIEW.md), which takes them out with
    # action_type, action_args and action_description; the journal keeps them.
    purpose: str = ""
    view: dict = field(default_factory=dict)
    type: ClassVar[str] = "step"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "step": self.step,
            "plan_step": self.plan_step,
            "thought": self.thought,
            "user_message": self.user_message,
            "action_type": self.action_type,
            "action_args": self.action_args,
            "reasoning_seconds": self.reasoning_seconds,
            "action_description": self.action_description,
            "call_id": self.call_id,
            "batch_id": self.batch_id,
            "purpose": self.purpose,
            "view": self.view,
        }


@dataclass(slots=True)
class PlanEvent:
    """The plan the model proposes for the person's decision (plan mode)."""

    markdown: str
    type: ClassVar[str] = "plan"

    def to_dict(self) -> dict:
        return {"type": self.type, "markdown": self.markdown}


@dataclass(slots=True)
class SandboxNoticeEvent:
    note: str
    type: ClassVar[str] = "sandbox_notice"

    def to_dict(self) -> dict:
        return {"type": self.type, "note": self.note}


@dataclass(slots=True)
class FinalEvent:
    message: str
    user_messages: list[str]
    # Additive: "done" when the run finished and passed its completion gates,
    # "incomplete" for every other ending (an honest "not done", a stop, the
    # step budget, a refusal).
    outcome: str = "done"
    # Additive: the closing words of end_session or a closed session's reply.
    # A frontend shows them as an ordinary message, with no status; the
    # outcome stays "incomplete" for frontends that do not know the field.
    closed: bool = False
    # Additive: the person paused the task; it continues with their next
    # message. The outcome stays "incomplete" for frontends that do not know it.
    paused: bool = False
    # Additive: ``message`` is exactly the text the turn's last stream_commit
    # already showed, so a frontend does not draw it again.
    shown: bool = False
    type: ClassVar[str] = "final"

    def to_dict(self) -> dict:
        payload = {
            "type": self.type,
            "message": self.message,
            "user_messages": self.user_messages,
            "outcome": self.outcome,
        }
        if self.closed:
            payload["closed"] = True
        if self.paused:
            payload["paused"] = True
        if self.shown:
            payload["shown"] = True
        return payload


@dataclass(slots=True)
class TaskStateEvent:
    """The task's lifecycle state: running, pause_requested, paused, cancelling, cancelled, ...

    ``pause_requested`` means the loop has not reached a safe point yet; a
    frontend shows "pausing…" and never "paused" until ``paused`` arrives.
    """

    state: str
    reason: str = ""
    type: ClassVar[str] = "task_state"

    def to_dict(self) -> dict:
        return {"type": self.type, "state": self.state, "reason": self.reason}


@dataclass(slots=True)
class ScreenEvent:
    """The agent's virtual screen: live preview URLs on 127.0.0.1 carrying their access token.

    One screen, several views: ``stream_url`` (MJPEG) for a small preview,
    ``url`` for a browser tab. ``state``: starting, running, paused,
    unavailable, closed (URLs are empty once closed). ``control`` is "person"
    while the skill has handed the screen to the person: then ``input_url`` and
    ``done_url`` take their input and their "done" (empty otherwise). Then too, when
    the screen is a window opened for that alone (kernel/food/cloud_window.py):
    ``purpose`` ("sign_in", "pay"), ``service``, the host in ``address`` and the
    places that take words in ``fields`` (fractions of the picture and a kind).
    """

    screen_id: str
    skill: str
    title: str
    state: str
    url: str = ""
    stream_url: str = ""
    frame_url: str = ""
    control: str = "agent"
    input_url: str = ""
    done_url: str = ""
    purpose: str = ""
    service: str = ""
    address: str = ""
    fields: list[dict] = field(default_factory=list)
    type: ClassVar[str] = "screen"

    def to_dict(self) -> dict:
        shown = {"type": self.type, "screen_id": self.screen_id, "skill": self.skill, "title": self.title,
                 "state": self.state, "url": self.url, "stream_url": self.stream_url, "frame_url": self.frame_url,
                 "control": self.control, "input_url": self.input_url, "done_url": self.done_url}
        if self.purpose:
            shown.update(purpose=self.purpose, service=self.service, address=self.address, fields=self.fields)
        return shown


@dataclass(slots=True)
class OrderPageEvent:
    """In Kvist Cloud: the page of a finished food order, on 127.0.0.1 behind its own secret path (kernel/food/page.py).

    ``state``: open, closed (then ``url`` is empty). Elsewhere the page opens in the person's browser and this is not sent.
    """

    state: str
    url: str = ""
    page_id: str = "food"
    type: ClassVar[str] = "order_page"

    def to_dict(self) -> dict:
        return {"type": self.type, "page_id": self.page_id, "state": self.state, "url": self.url}


@dataclass(slots=True)
class SkillEvent:
    """A skill was attached to or detached from the task."""

    skill: str
    version: str
    name: str
    state: str
    type: ClassVar[str] = "skill"

    def to_dict(self) -> dict:
        return {"type": self.type, "skill": self.skill, "version": self.version, "name": self.name,
                "state": self.state}


@dataclass(slots=True)
class HelperEvent:
    """A compact notice about a helper agent; its full activity is in its service ``session``."""

    agent_id: str
    event: str
    state: str
    session: str = ""
    task: str = ""
    summary: str = ""
    stopped_by: str | None = None
    type: ClassVar[str] = "helper"

    def to_dict(self) -> dict:
        payload = {"type": self.type, "agent_id": self.agent_id, "event": self.event, "state": self.state,
                   "session": self.session, "task": self.task, "summary": self.summary}
        if self.stopped_by:
            payload["stopped_by"] = self.stopped_by
        return payload


@dataclass(slots=True)
class HelperReasoningEvent:
    """A helper's thinking as it arrives. Live only: its service session journals each whole thought.

    ``append`` as in ``reasoning_chunk``; ``done`` (with no text) ends the thought.
    """

    agent_id: str
    text: str
    append: bool
    done: bool
    type: ClassVar[str] = "helper_reasoning"

    def to_dict(self) -> dict:
        return {"type": self.type, "agent_id": self.agent_id, "text": self.text,
                "append": self.append, "done": self.done}


@dataclass(slots=True)
class HelperActivityEvent:
    """One call of a helper as it happens: ``phase`` is ``step`` when it starts, ``result`` when it ends.

    Live only, like ``action_output``: the helper's service session journals its
    full activity, so the main session's journal keeps just the ``helper`` notices.
    ``ok``, ``summary`` and ``output`` (the last lines, redacted) come with ``result``.
    """

    agent_id: str
    phase: str
    call_id: str
    action_type: str
    label: str = ""
    ok: bool | None = None
    summary: str = ""
    output: str = ""
    # Internal, for the translation to the frontend (docs/TOOL_VIEW.md); set with phase "step".
    action_args: dict = field(default_factory=dict)
    purpose: str = ""
    view: dict = field(default_factory=dict)
    type: ClassVar[str] = "helper_activity"

    def to_dict(self) -> dict:
        payload = {"type": self.type, "agent_id": self.agent_id, "phase": self.phase, "call_id": self.call_id,
                   "action_type": self.action_type, "label": self.label, "ok": self.ok,
                   "summary": self.summary, "output": self.output}
        if self.phase == "step":
            payload.update(action_args=self.action_args, purpose=self.purpose, view=self.view)
        return payload


# --- best-of and council --------------------------------------------------------
# Several executors work on one task in their own child sessions; these events are
# what the main session shows of them. The executors' own events never enter the
# main stream: only the snapshots (``bestof_status``) and calls (``executor_activity``)
# below do. ``executors``, ``rows``, ``members``, ``risks`` and ``dissent`` are lists of
# already normalized dicts; ``EventStreamUI`` builds them from the orchestrator's payload.


@dataclass(slots=True)
class BestofStartedEvent:
    """A best-of run begins: ``executors`` are ``{executor_id, style, branch, session}``."""

    run_id: str
    task: str
    count: int
    base: str
    executors: list[dict]
    type: ClassVar[str] = "bestof_started"

    def to_dict(self) -> dict:
        return {"type": self.type, "run_id": self.run_id, "task": self.task, "count": self.count,
                "base": self.base, "executors": self.executors}


@dataclass(slots=True)
class BestofStatusEvent:
    """One executor's current state; a snapshot that replaces the previous one (live only).

    ``state``: waiting, running, finished, failed, stopped, eliminated, lost.
    ``tests`` is ``{state: unknown|running|passed|failed, summary}``, ``diff`` is
    ``{files, added, removed}``, ``usage`` is ``{input_tokens, output_tokens, cost_approx}``
    plus ``cache_read_tokens`` and ``cost_usd`` when known.
    """

    run_id: str
    executor_id: str
    style: str
    branch: str
    state: str
    step: int
    tests: dict
    diff: dict
    usage: dict
    type: ClassVar[str] = "bestof_status"

    def to_dict(self) -> dict:
        return {"type": self.type, "run_id": self.run_id, "executor_id": self.executor_id, "style": self.style,
                "branch": self.branch, "state": self.state, "step": self.step, "tests": self.tests,
                "diff": self.diff, "usage": self.usage}


@dataclass(slots=True)
class ExecutorActivityEvent:
    """One call of a best-of executor as it happens (live only), like ``helper_activity``.

    ``phase`` is ``step`` when the call starts, ``result`` when it ends; ``ok``,
    ``summary`` and ``output`` come with ``result``.
    """

    run_id: str
    executor_id: str
    phase: str
    call_id: str
    action_type: str
    label: str = ""
    ok: bool | None = None
    summary: str = ""
    output: str = ""
    # Internal, for the translation to the frontend (docs/TOOL_VIEW.md); set with phase "step".
    action_args: dict = field(default_factory=dict)
    purpose: str = ""
    view: dict = field(default_factory=dict)
    type: ClassVar[str] = "executor_activity"

    def to_dict(self) -> dict:
        payload = {"type": self.type, "run_id": self.run_id, "executor_id": self.executor_id, "phase": self.phase,
                   "call_id": self.call_id, "action_type": self.action_type, "label": self.label,
                   "summary": self.summary, "output": self.output}
        if self.phase == "step":
            payload.update(action_args=self.action_args, purpose=self.purpose, view=self.view)
        if self.ok is not None:
            payload["ok"] = self.ok
        return payload


@dataclass(slots=True)
class BestofEliminatedEvent:
    """An executor dropped out of the comparison, and why."""

    run_id: str
    executor_id: str
    reason: str
    type: ClassVar[str] = "bestof_eliminated"

    def to_dict(self) -> dict:
        return {"type": self.type, "run_id": self.run_id, "executor_id": self.executor_id, "reason": self.reason}


@dataclass(slots=True)
class BestofVerdictEvent:
    """The outcome of the check: one row per executor.

    A row is ``{executor_id, style, outcome, tests, diff, note}`` where ``outcome`` is
    winner, finalist, eliminated or failed.
    """

    run_id: str
    rows: list[dict]
    winner: str
    reason: str
    type: ClassVar[str] = "bestof_verdict"

    def to_dict(self) -> dict:
        return {"type": self.type, "run_id": self.run_id, "rows": self.rows, "winner": self.winner,
                "reason": self.reason}


@dataclass(slots=True)
class BestofDiffEvent:
    """An executor's patch against the base, for review (live only; redacted and cut with a marker)."""

    run_id: str
    executor_id: str
    patch: str
    files: list[str]
    type: ClassVar[str] = "bestof_diff"

    def to_dict(self) -> dict:
        return {"type": self.type, "run_id": self.run_id, "executor_id": self.executor_id, "patch": self.patch,
                "files": self.files}


@dataclass(slots=True)
class BestofFinishedEvent:
    """How a best-of run ended: accepted, discarded, cancelled, failed, or pending (waiting for the person).

    ``executor_id`` and ``commit`` are left out when there is no chosen executor or no commit.
    """

    run_id: str
    outcome: str
    message: str
    executor_id: str = ""
    commit: str = ""
    type: ClassVar[str] = "bestof_finished"

    def to_dict(self) -> dict:
        payload = {"type": self.type, "run_id": self.run_id, "outcome": self.outcome, "message": self.message}
        if self.executor_id:
            payload["executor_id"] = self.executor_id
        if self.commit:
            payload["commit"] = self.commit
        return payload


@dataclass(slots=True)
class CouncilStartedEvent:
    """A council begins: ``members`` are ``{executor_id, angle, session}``."""

    council_id: str
    question: str
    members: list[dict]
    type: ClassVar[str] = "council_started"

    def to_dict(self) -> dict:
        return {"type": self.type, "council_id": self.council_id, "question": self.question,
                "members": self.members}


@dataclass(slots=True)
class CouncilCardEvent:
    """One member's decision and the argument for it."""

    council_id: str
    executor_id: str
    angle: str
    decision: str
    argument: str
    type: ClassVar[str] = "council_card"

    def to_dict(self) -> dict:
        return {"type": self.type, "council_id": self.council_id, "executor_id": self.executor_id,
                "angle": self.angle, "decision": self.decision, "argument": self.argument}


@dataclass(slots=True)
class CouncilObjectionEvent:
    """One member's objections to the others' cards: ``risks`` are ``{target, risk}``."""

    council_id: str
    executor_id: str
    angle: str
    risks: list[dict]
    type: ClassVar[str] = "council_objection"

    def to_dict(self) -> dict:
        return {"type": self.type, "council_id": self.council_id, "executor_id": self.executor_id,
                "angle": self.angle, "risks": self.risks}


@dataclass(slots=True)
class CouncilVerdictEvent:
    """The council's choice; ``dissent`` lists members who disagreed, as ``{executor_id, angle, why}``."""

    council_id: str
    chosen: str
    decision: str
    reason: str
    dissent: list[dict]
    type: ClassVar[str] = "council_verdict"

    def to_dict(self) -> dict:
        return {"type": self.type, "council_id": self.council_id, "chosen": self.chosen,
                "decision": self.decision, "reason": self.reason, "dissent": self.dissent}


@dataclass(slots=True)
class ImageJobEvent:
    """A picture from ``generate_image`` is being drawn in the background, or could not be made (live only).

    A finished picture is an ``artifact`` event with ``skill: "image"``.
    """

    image_id: str
    state: str
    name: str
    prompt: str = ""
    error: str = ""
    type: ClassVar[str] = "image_job"

    def to_dict(self) -> dict:
        return {"type": self.type, "image_id": self.image_id, "state": self.state, "name": self.name,
                "prompt": self.prompt, "error": self.error}


@dataclass(slots=True)
class ArtifactEvent:
    """A file or image a skill produced for the person; ``preview`` is a small JPEG data URL (live only)."""

    name: str
    mime: str
    path: str
    caption: str = ""
    skill: str = ""
    preview: str = ""
    type: ClassVar[str] = "artifact"

    def to_dict(self) -> dict:
        payload = {"type": self.type, "name": self.name, "mime": self.mime, "path": self.path,
                   "caption": self.caption, "skill": self.skill}
        if self.preview:
            payload["preview"] = self.preview
        return payload


@dataclass(slots=True)
class MessageEvent:
    markdown: str
    # What the message is: "reply" is the assistant speaking to the person (a chat
    # reply, a report), "notice" a note of the runtime (a warning, a clean-up line),
    # "skill" a skill's message. A frontend that reads replies aloud reads only the first.
    source: str = "reply"
    type: ClassVar[str] = "message"

    def to_dict(self) -> dict:
        return {"type": self.type, "markdown": self.markdown, "source": self.source}


@dataclass(slots=True)
class StreamStartEvent:
    stream_id: str
    type: ClassVar[str] = "stream_start"

    def to_dict(self) -> dict:
        return {"type": self.type, "stream_id": self.stream_id}


@dataclass(slots=True)
class StreamChunkEvent:
    stream_id: str
    text: str
    # True means ``text`` is the next bytes to append to the live answer. Older
    # events omitted it and carried a cumulative snapshot in ``text``.
    append: bool = True
    type: ClassVar[str] = "stream_chunk"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "stream_id": self.stream_id,
            "text": self.text,
            "append": self.append,
        }



@dataclass(slots=True)
class StreamCommitEvent:
    stream_id: str
    text: str
    type: ClassVar[str] = "stream_commit"

    def to_dict(self) -> dict:
        return {"type": self.type, "stream_id": self.stream_id, "text": self.text}


@dataclass(slots=True)
class ReasoningStartEvent:
    # Shares the answer's stream_id so a frontend can attach the thinking block
    # to the reply it precedes. Emitted on the first reasoning token, which is
    # how a frontend learns dynamically that the model is a thinking model.
    stream_id: str
    type: ClassVar[str] = "reasoning_start"

    def to_dict(self) -> dict:
        return {"type": self.type, "stream_id": self.stream_id}


@dataclass(slots=True)
class ReasoningChunkEvent:
    stream_id: str
    text: str
    # True means ``text`` is the next bytes to append to the live reasoning.
    # Older events omitted it and carried a cumulative snapshot in ``text``.
    append: bool = True
    type: ClassVar[str] = "reasoning_chunk"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "stream_id": self.stream_id,
            "text": self.text,
            "append": self.append,
        }


@dataclass(slots=True)
class ReasoningStatusEvent:
    stream_id: str
    phase: str
    text: str
    type: ClassVar[str] = "reasoning_status"

    def to_dict(self) -> dict:
        return {"type": self.type, "stream_id": self.stream_id, "phase": self.phase, "text": self.text}


@dataclass(slots=True)
class ReasoningCommitEvent:
    stream_id: str
    duration_seconds: float
    type: ClassVar[str] = "reasoning_commit"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "stream_id": self.stream_id,
            "duration_seconds": self.duration_seconds,
        }


@dataclass(slots=True)
class NarrationEvent:
    """One spoken line from the narrator while the strong model thinks (live-only)."""

    text: str
    type: ClassVar[str] = "narration"

    def to_dict(self) -> dict:
        return {"type": self.type, "text": self.text}


@dataclass(slots=True)
class AsideEvent:
    """A line a fast model says in the agent's voice while the agent works (live-only).

    ``from_model`` is always false: the words are not the action model's own, and a
    frontend may style them apart. While ``done`` is false ``text`` is the next piece
    to append to the line ``aside_id`` names; when ``done`` is true it is the whole line.
    """

    aside_id: str
    text: str
    done: bool
    type: ClassVar[str] = "aside"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "aside_id": self.aside_id,
            "text": self.text,
            "done": self.done,
            "from_model": False,
        }


@dataclass(slots=True)
class CompactionEvent:
    """One step in the life of a compaction of the conversation (UI_API.md, ``compaction``).

    ``payload`` holds ``id``, ``state`` (queued, started, progress, finished, failed, cancelled) and the
    fields of that state; it is built and redacted by the core, so a frontend gets exactly what is documented.
    """

    payload: dict
    type: ClassVar[str] = "compaction"

    def to_dict(self) -> dict:
        return {"type": self.type, **self.payload}


@dataclass(slots=True)
class CompactionContextEvent:
    """The answer to ``{"type": "compaction_context", "id": ..., "offset": ...}``: one page of what the context held after a cut."""

    id: str
    ok: bool
    text: str = ""
    offset: int = 0
    next_offset: int | None = None
    total: int = 0
    error: str = ""
    type: ClassVar[str] = "compaction_context"

    def to_dict(self) -> dict:
        payload: dict = {"type": self.type, "id": self.id, "ok": self.ok}
        if self.ok:
            payload.update({"text": self.text, "offset": self.offset, "next_offset": self.next_offset, "total": self.total})
        else:
            payload["error"] = self.error
        return payload


@dataclass(slots=True)
class DebugEvent:
    message: str
    type: ClassVar[str] = "debug"

    def to_dict(self) -> dict:
        return {"type": self.type, "message": self.message}


@dataclass(slots=True)
class ContextEvent:
    """Live size of the context window, from ``context_meter``.

    Emitted while a call streams (at most every ``REFRESH_SECONDS``) and at
    every point where the size changes at once: a request is sent, a call
    ends, a tool result or a new message is added. ``context_tokens`` is the
    sum of ``prompt``, ``generated`` and ``pending``; a frontend assigns it.
    """

    context_tokens: int
    context_limit: int
    prompt: int = 0
    generated: int = 0
    pending: int = 0
    type: ClassVar[str] = "context"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "context_tokens": self.context_tokens,
            "context_limit": self.context_limit,
            "prompt": self.prompt,
            "generated": self.generated,
            "pending": self.pending,
        }


# "provider": the counts come from the provider's own usage block.
# "estimated": at least one of input/output was counted locally.
UsageSource = Literal["provider", "estimated"]


@dataclass(slots=True)
class UsageEvent:
    """Token usage of one model call (real tiktoken counts, not estimates).

    Emitted after each completed model call so a frontend can accumulate run
    totals. ``kind`` names the call site ("step", "plan", "chat", "report",
    "model" when unspecified); ``step`` is the agent loop step (0 outside it).

    ``input_tokens``/``output_tokens`` are spend and are meant to be summed;
    ``context_tokens`` and ``context_limit`` are the core's current answer from
    ``context_meter.context_usage``: the size of the last conversation prompt
    and the budget the core trims it to. A frontend assigns them as they are.

    ``cache_read_tokens``/``cache_write_tokens`` are the parts of
    ``input_tokens`` served from / written to the provider's prompt cache, so
    ``input_tokens >= cache_read_tokens + cache_write_tokens``. None means the
    provider did not report it; the keys are then left out of the payload.

    ``plan`` names the subscription the call was spent from ("chatgpt"); such a call has no
    ``cost_usd``. ``api_equivalent_usd`` is what it would have cost at that vendor's API list
    price (never a bill), left out when the API does not price the model.

    ``agent_id`` marks a call a helper made: its tokens and money are the conversation's spend,
    while ``context_*`` stay the main agent's and ``model`` is empty.

    ``side`` marks a call that is not the conversation itself (the permission classifier, the
    title, a helper): spend like any other, but neither the model the person talks to (``model``
    is empty) nor the answer a frontend is timing.
    """

    input_tokens: int
    output_tokens: int
    model: str = ""
    kind: str = ""
    step: int = 0
    context_tokens: int = 0
    context_limit: int = 0
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    usage_source: UsageSource = "provider"
    cost_usd: float | None = None
    cost_approx: bool = False
    plan: str | None = None
    api_equivalent_usd: float | None = None
    api_equivalent_approx: bool = False
    agent_id: str | None = None
    side: bool = False
    # ``model`` as a person reads it.
    model_name: str = ""
    type: ClassVar[str] = "usage"

    def to_dict(self) -> dict:
        payload = {
            "type": self.type,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "model": self.model,
            "kind": self.kind,
            "step": self.step,
            "context_tokens": self.context_tokens,
            "context_limit": self.context_limit,
            "usage_source": self.usage_source,
        }
        if self.cache_read_tokens is not None:
            payload["cache_read_tokens"] = self.cache_read_tokens
        if self.cache_write_tokens is not None:
            payload["cache_write_tokens"] = self.cache_write_tokens
        if self.model_name:
            payload["model_name"] = self.model_name
        if self.cost_usd is not None:
            payload["cost_usd"] = self.cost_usd
            payload["cost_approx"] = self.cost_approx
        if self.plan:
            payload["plan"] = self.plan
        if self.api_equivalent_usd is not None:
            payload["api_equivalent_usd"] = self.api_equivalent_usd
            payload["api_equivalent_approx"] = self.api_equivalent_approx
        if self.agent_id:
            payload["agent_id"] = self.agent_id
        if self.side:
            payload["side"] = True
        return payload


@dataclass(slots=True)
class ActionResultEvent:
    """Outcome of one executed action, so a frontend can show what it did.

    ``summary`` is one short line; ``output`` is the (redacted, size-capped)
    command output or error text. ``exit_code`` is set for shell-like actions
    only. ``path``/``first_line`` are set for file writes: ``first_line`` is the
    1-based line of the resulting file where the written text begins, which lets
    a frontend number the lines of a diff. ``lines_added``/``lines_removed`` are
    the write's line diff, for a frontend that shows per-file counts.
    ``patch`` is the write's unified diff (redacted, capped), for a frontend
    that shows what changed in a file.
    """

    step: int
    action_type: str
    ok: bool
    summary: str
    output: str = ""
    exit_code: int | None = None
    path: str | None = None
    first_line: int | None = None
    lines_added: int | None = None
    lines_removed: int | None = None
    patch: str | None = None
    # Additive: the call this result answers (see StepEvent).
    call_id: str = ""
    batch_id: str = ""
    # Net changes since this request first touched the path, not the last operation.
    file_delta: dict | None = None
    type: ClassVar[str] = "action_result"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "step": self.step,
            "action_type": self.action_type,
            "ok": self.ok,
            "summary": self.summary,
            "output": self.output,
            "exit_code": self.exit_code,
            "path": self.path,
            "first_line": self.first_line,
            "lines_added": self.lines_added,
            "lines_removed": self.lines_removed,
            **({"file_delta": self.file_delta} if self.file_delta is not None else {}),
            "patch": self.patch,
            "call_id": self.call_id,
            "batch_id": self.batch_id,
        }


@dataclass(slots=True)
class ActionOutputEvent:
    """Live output of a running shell command, before its ``action_result``.

    ``output`` is a rolling snapshot of the most recent output (redacted and
    capped), not a delta, so a frontend replaces what it shows. The final,
    complete output still arrives with the ``action_result``.
    """

    step: int
    output: str
    call_id: str = ""
    type: ClassVar[str] = "action_output"

    def to_dict(self) -> dict:
        return {"type": self.type, "step": self.step, "output": self.output, "call_id": self.call_id}


@dataclass(slots=True)
class CallBeginEvent:
    """A tool call the model has finished writing, before the response ends.

    A response may hold dozens of calls and the ``step`` card of each appears only
    when the runtime reaches it, after the last one was written. This lets a
    frontend show the calls one by one while the model is still producing the rest;
    the ``step`` with the same ``call_id`` then fills the card in. Live only.
    """

    call_id: str
    tool: str
    path: str
    description: str
    # Internal: a skill tool's names for the person (docs/TOOL_VIEW.md); the translation takes it out.
    view: dict = field(default_factory=dict)
    type: ClassVar[str] = "call_begin"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "call_id": self.call_id,
            "tool": self.tool,
            "path": self.path,
            "description": self.description,
            "view": self.view,
        }


@dataclass(slots=True)
class CallStreamEvent:
    """Text of a tool call the model is still writing, whole lines at a time.

    ``field`` is the argument being written (``content``, ``old_text``,
    ``new_text``) and ``text`` is what is new in it, starting at line ``line``
    (0-based, counted within that field): a frontend appends. ``done`` closes the
    field, and its last ``text`` may end without a newline. Live only: the
    finished call still arrives as ``action_result``. A secret is redacted per
    delivery, so one split across lines can get through here.
    """

    call_id: str
    tool: str
    path: str
    field: str
    line: int
    text: str
    done: bool
    type: ClassVar[str] = "call_stream"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "call_id": self.call_id,
            "tool": self.tool,
            "path": self.path,
            "field": self.field,
            "line": self.line,
            "text": self.text,
            "done": self.done,
        }


@dataclass(slots=True)
class JobStartedEvent:
    """A ``run_shell`` command with ``background: true`` began running.

    ``job_id`` identifies the job in every later ``job_*`` event and in the
    ``job_output``/``job_stop`` actions. ``call_id`` is the ``step`` call that
    started it, so a frontend can attach the job to that call's card.
    """

    job_id: str
    command: list[str]
    purpose: str = ""
    call_id: str = ""
    type: ClassVar[str] = "job_started"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "job_id": self.job_id,
            "command": list(self.command),
            "purpose": self.purpose,
            "call_id": self.call_id,
        }


@dataclass(slots=True)
class JobOutputEvent:
    """Live output of a background job: a redacted, capped snapshot of its tail.

    Not a delta, like ``action_output``: a frontend replaces what it shows.
    Live-only, never recorded in the session journal.
    """

    job_id: str
    output: str
    type: ClassVar[str] = "job_output"

    def to_dict(self) -> dict:
        return {"type": self.type, "job_id": self.job_id, "output": self.output}


@dataclass(slots=True)
class JobFinishedEvent:
    """A background job ended (exit, timeout, ``job_stop`` or the end of the turn).

    ``status`` is ``exited`` (``exit_code`` set), ``timed_out`` or ``stopped``.
    ``output`` is the redacted tail kept for the person, capped.
    """

    job_id: str
    status: str
    exit_code: int | None
    output: str = ""
    type: ClassVar[str] = "job_finished"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "job_id": self.job_id,
            "status": self.status,
            "exit_code": self.exit_code,
            "output": self.output,
        }


@dataclass(slots=True)
class JobNoticeEvent:
    """What the runtime told the model about background jobs before a request.

    Recorded so the conversation can be reconstructed: ``text`` is exactly the
    redacted, capped note the model saw (new output and completions).
    """

    text: str
    job_ids: list[str]
    type: ClassVar[str] = "job_notice"

    def to_dict(self) -> dict:
        return {"type": self.type, "text": self.text, "job_ids": list(self.job_ids)}


@dataclass(slots=True)
class NeighborsEvent:
    """How many other Kvist runs work in this workspace, sent only when that changes during a turn.

    ``overlap`` of them recently changed a file this run changed too. The turn
    ends with ``0, 0`` when it showed anything else: between turns nothing
    refreshes the number, so a frontend has none to show.
    """

    count: int
    overlap: int
    type: ClassVar[str] = "neighbors"

    def to_dict(self) -> dict:
        return {"type": self.type, "count": self.count, "overlap": self.overlap}


@dataclass(slots=True)
class NeighborNoteEvent:
    """A short note another session's model left for this run, as untrusted plain text.

    ``late``: it came after the run's last request, so only the person sees it.
    """

    title: str
    run: str
    text: str
    late: bool = False
    type: ClassVar[str] = "neighbor_note"

    def to_dict(self) -> dict:
        return {"type": self.type, "title": self.title, "run": self.run, "text": self.text, "late": self.late}


@dataclass(slots=True)
class RememberedEvent:
    """A line Kvist put on the person's page "how this person works" because they just said it, or took off it.

    ``state``: ``kept``, ``changed`` (it replaced an earlier line) or ``undone``. ``message`` is the whole thing to
    show, in the person's language; ``quote`` is their own words it rests on. Untrusted plain text. The line can be
    taken back with ``{"type": "undo_remembered", "line_id"}``, during a turn too. ``replaces`` is the id of the
    line a ``changed`` one stands for: that one is gone.
    """

    line_id: str
    state: str
    text: str
    quote: str
    everywhere: bool
    message: str
    replaces: str = ""
    type: ClassVar[str] = "remembered"

    def to_dict(self) -> dict:
        return {"type": self.type, "line_id": self.line_id, "state": self.state, "text": self.text,
                "quote": self.quote, "everywhere": self.everywhere, "message": self.message, "replaces": self.replaces}


@dataclass(slots=True)
class SteerEvent:
    """What became of a ``steer`` message; every one gets exactly one of these.

    ``taken``: the next model request carries it, and here it stands in the conversation. ``returned``: it did
    not reach the model (the turn ended first, the person withdrew it, or it needs a turn of its own), so the
    frontend still has it to send as a goal or to give back to the person.
    """

    id: str
    state: str
    text: str = ""
    type: ClassVar[str] = "steer"

    def to_dict(self) -> dict:
        return {"type": self.type, "id": self.id, "state": self.state, "text": self.text}


@dataclass(slots=True)
class UnsentEvent:
    """The person's last message was taken back: the session is as it was before it.

    Answers ``{"type": "interrupt", "unsend": true}`` when Kvist had said and done nothing yet. The frontend removes
    the message and everything after it, and gives ``text`` back to the input; ``turn_end`` follows.
    """

    text: str
    type: ClassVar[str] = "unsent"

    def to_dict(self) -> dict:
        return {"type": self.type, "text": self.text}


@dataclass(slots=True)
class WakeEvent:
    """The core starts a turn nobody typed: helpers or jobs left running ended.

    Sent by a multi-turn transport whose frontend asked for wake-ups
    (``--wake``), before the turn's own events; the turn ends with
    ``turn_end`` like any other. No request text: the ``job_notice`` and
    ``helper`` events of the turn say what ended.
    """

    type: ClassVar[str] = "wake"

    def to_dict(self) -> dict:
        return {"type": self.type}


@dataclass(slots=True)
class SessionEvent:
    """The session a resumed run continues in, or the one a switch moved to.

    ``closed``/``closed_notice`` are present only for a session end_session
    closed: it is read-only, and the notice is the core's text for the place
    of the input box, in the session's language.
    """

    session: str
    has_checkpoint: bool
    closed_notice: str | None = None
    # What the session list calls it, so a frontend can name its window; absent for a session with nothing in it.
    title: str | None = None
    type: ClassVar[str] = "session"

    def to_dict(self) -> dict:
        payload = {
            "type": self.type,
            "session": self.session,
            "has_checkpoint": self.has_checkpoint,
        }
        if self.closed_notice is not None:
            payload["closed"] = True
            payload["closed_notice"] = self.closed_notice
        if self.title:
            payload["title"] = self.title
        return payload


@dataclass(slots=True)
class SessionEndedEvent:
    """end_session closed the session for good (additive, protocol v1).

    ``reason`` is the model's one-line reason, recorded for the log; the
    person's closing words arrive as the turn's ``final``.
    """

    session_id: str
    warned_msg_id: int | None
    closed_msg_id: int
    reason: str
    closed_notice: str
    type: ClassVar[str] = "session_ended"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "session_id": self.session_id,
            "warned_msg_id": self.warned_msg_id,
            "closed_msg_id": self.closed_msg_id,
            "reason": self.reason,
            "closed_notice": self.closed_notice,
        }


@dataclass(slots=True)
class RouteEvent:
    """The role a turn actually runs under, emitted once per turn.

    ``source`` says who decided: "explicit" (the caller passed the role),
    "direct"/"llm"/"keyword_fallback"/"default"/"timeout" (the router; "timeout":
    it named no role within 3 s and the turn runs as universal), or "resume"
    (a bare "continue" inherited the stopped run's role).
    """

    role: str
    source: str
    type: ClassVar[str] = "route"

    def to_dict(self) -> dict:
        return {"type": self.type, "role": self.role, "source": self.source}


@dataclass(slots=True)
class ToolModeEvent:
    """How the model's calls travel in this run: native tool calls or the text protocol.

    Sent when the run picks its mode and again at every switch. ``reason`` is
    ``probe_ok``, ``probe_no_tool_call``, ``probe_failed`` (the probe got no
    answer; the run asks again), ``provider_rejected`` or ``forced_by_env``.
    """

    mode: str
    reason: str
    type: ClassVar[str] = "tool_mode"

    def to_dict(self) -> dict:
        return {"type": self.type, "mode": self.mode, "reason": self.reason}


@dataclass(slots=True)
class SessionTitleEvent:
    """A title was generated, revised in the background or set with /rename.
    ``session`` names the session the title
    belongs to, which may differ from the one currently active."""

    session: str
    title: str
    type: ClassVar[str] = "session_title"

    def to_dict(self) -> dict:
        return {"type": self.type, "session": self.session, "title": self.title}


@dataclass(slots=True)
class ErrorEvent:
    message: str
    type: ClassVar[str] = "error"

    def to_dict(self) -> dict:
        return {"type": self.type, "message": self.message}


@dataclass(slots=True)
class NoticeEvent:
    """A short word for the person that is not part of the conversation: a frontend shows it where it shows notifications
    (a toast, a status line), never as something the agent said. ``level`` is ``info``, ``warn`` or ``error``."""

    text: str
    level: str = "info"
    type: ClassVar[str] = "notice"

    def to_dict(self) -> dict:
        return {"type": self.type, "text": self.text, "level": self.level}


@dataclass(slots=True)
class InputRequestEvent:
    request_id: str
    kind: str  # one of "choice", "text", "secret", "confirm"
    title: str
    body: str = ""
    options: list[dict] | None = None
    current_value: str = ""
    help_text: str = ""
    subject: dict | None = None  # {kind: "command", command, reason} or {kind: "overwrite", path, diff}
    remember_pattern: str | None = None  # non-null = user may choose "don't ask again for this pattern"
    timeout_seconds: float | None = None  # non-null = unanswered after this long counts as "no" (auto mode)
    # What the dialog decides (e.g. "bestof_decision") and the run it belongs to; sent only when non-empty.
    purpose: str = ""
    run_id: str = ""
    type: ClassVar[str] = "input_request"

    def to_dict(self) -> dict:
        payload = {
            "type": self.type,
            "request_id": self.request_id,
            "kind": self.kind,
            "title": self.title,
            "body": self.body,
            "options": self.options,
            "current_value": self.current_value,
            "help_text": self.help_text,
        }
        if self.subject is not None:
            payload["subject"] = self.subject
        if self.remember_pattern is not None:
            payload["remember_pattern"] = self.remember_pattern
        if self.timeout_seconds is not None:
            payload["timeout_seconds"] = self.timeout_seconds
        if self.purpose:
            payload["purpose"] = self.purpose
        if self.run_id:
            payload["run_id"] = self.run_id
        return payload


@dataclass(slots=True)
class InputClosedEvent:
    """An input request the core stopped waiting for; the frontend drops its dialog."""

    request_id: str
    reason: str  # "timeout", or "cancelled" when the person stopped the turn the request belonged to
    type: ClassVar[str] = "input_closed"

    def to_dict(self) -> dict:
        return {"type": self.type, "request_id": self.request_id, "reason": self.reason}


# --- Inbound response --------------------------------------------------------


@dataclass(slots=True)
class InputResponse:
    request_id: str
    value: str | None = None
    approved: bool | None = None
    remember: bool = False  # true = save this approval pattern to project permissions
    timed_out: bool = False  # the core gave up waiting; never sent by a frontend

    @classmethod
    def from_dict(cls, d: dict) -> InputResponse:
        return cls(
            request_id=d.get("request_id", ""),
            value=d.get("value"),
            approved=d.get("approved"),
            remember=d.get("remember", False),
        )


# The one inbound control message that is not an InputResponse: it asks the
# active run to stop and carries no fields. A plain InputResponse never has a
# "type" key, so the transport routes on that discriminator alone and every
# pre-existing frontend keeps parsing unchanged.
CANCEL_MESSAGE_TYPE = "cancel"
# Inbound control messages besides cancel ("stop all"): pause the task at its
# next safe point, and stop one helper agent ({"type": "helper_stop", "agent_id"}).
PAUSE_MESSAGE_TYPE = "pause"
HELPER_STOP_MESSAGE_TYPE = "helper_stop"
# Esc: stop now and keep the task ({"type": "interrupt"}).
INTERRUPT_MESSAGE_TYPE = "interrupt"
# Words for the run that goes on ({"type": "steer", "id", "text"}), and taking them back ({"type": "unsteer", "id"}).
STEER_MESSAGE_TYPE = "steer"
UNSTEER_MESSAGE_TYPE = "unsteer"
# Take back a line Kvist has just remembered ({"type": "undo_remembered", "line_id"}).
UNDO_REMEMBERED_MESSAGE_TYPE = "undo_remembered"


def is_cancel_message(d: dict) -> bool:
    return d.get("type") == CANCEL_MESSAGE_TYPE


def is_pause_message(d: dict) -> bool:
    return d.get("type") == PAUSE_MESSAGE_TYPE


def is_interrupt_message(d: dict) -> bool:
    return d.get("type") == INTERRUPT_MESSAGE_TYPE


def is_steer_message(d: dict) -> bool:
    return d.get("type") == STEER_MESSAGE_TYPE and isinstance(d.get("id"), str) and isinstance(d.get("text"), str)


def is_unsteer_message(d: dict) -> bool:
    return d.get("type") == UNSTEER_MESSAGE_TYPE and isinstance(d.get("id"), str)


def is_helper_stop_message(d: dict) -> bool:
    return d.get("type") == HELPER_STOP_MESSAGE_TYPE and isinstance(d.get("agent_id"), str)


def is_undo_remembered_message(d: dict) -> bool:
    return d.get("type") == UNDO_REMEMBERED_MESSAGE_TYPE and isinstance(d.get("line_id"), str)


# --- Channel -----------------------------------------------------------------


@dataclass(slots=True)
class _Waiter:
    event: threading.Event
    response: InputResponse | None = None
    purpose: str = ""


# The best-of decision dialog (``input_request.purpose``): the one dialog a Stop closes instead of leaving open.
PURPOSE_BESTOF_DECISION = "bestof_decision"
# The model's own question to the person (``ask_user``); the answer may be words that are none of its options.
PURPOSE_QUESTION = "question"
# Something waits in the browser: the options may name a ``key`` that takes them, and the core closes the dialog itself.
PURPOSE_OPEN_LINK = "open_link"


# Put on the out-queue by ``FrontendChannel.wake``; never handed to a consumer.
_WAKE = object()


class FrontendChannel:
    """Thread-safe bridge between the agent worker thread and a frontend transport.

    Out-events are produced by the worker via `emit` and consumed by a transport
    thread via `drain`/`get`. Input requests originate on the worker thread
    (`request`, which blocks) and are fulfilled from the transport thread
    (`respond`). `close` unblocks every pending waiter so a shutdown never hangs.
    """

    def __init__(self) -> None:
        self._out: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._waiters: dict[str, _Waiter] = {}
        self._closed = False
        # Called with True when the first request opens and False when the last one is answered or
        # gives up, so the task can report ``awaiting_input`` for every dialog, not only ``ask_user``.
        self.on_waiting: Callable[[bool], None] | None = None

    def emit(self, event) -> None:
        self._out.put(event)

    def drain(self) -> list:
        events: list = []
        while True:
            try:
                event = self._out.get_nowait()
            except queue.Empty:
                break
            if event is not _WAKE:
                events.append(event)
        return events

    def get(self, timeout=None):
        """The next event, or None after ``timeout`` or a ``wake``."""
        try:
            event = self._out.get(timeout=timeout)
        except queue.Empty:
            return None
        return None if event is _WAKE else event

    def wake(self) -> None:
        """End a waiting ``get`` now: there may be nothing more to wait for."""
        self._out.put(_WAKE)

    def request(
        self,
        kind: str,
        title: str,
        *,
        body: str = "",
        options: list[dict] | None = None,
        current_value: str = "",
        help_text: str = "",
        subject: dict | None = None,
        remember_pattern: str | None = None,
        timeout: float | None = None,
        purpose: str = "",
        run_id: str = "",
    ) -> InputResponse:
        request_id = uuid.uuid4().hex
        waiter = _Waiter(event=threading.Event(), purpose=purpose)
        with self._lock:
            if self._closed:
                return InputResponse(request_id, value=None, approved=None)
            self._waiters[request_id] = waiter
            first_open = len(self._waiters) == 1
        if first_open:
            self._notify_waiting(True)

        self.emit(
            InputRequestEvent(
                request_id=request_id,
                kind=kind,
                title=title,
                body=body,
                options=options,
                current_value=current_value,
                help_text=help_text,
                subject=subject,
                remember_pattern=remember_pattern,
                timeout_seconds=timeout,
                purpose=purpose,
                run_id=run_id,
            )
        )

        answered = waiter.event.wait(timeout)
        with self._lock:
            self._waiters.pop(request_id, None)
            none_left = not self._waiters
        if none_left:
            self._notify_waiting(False)
        if not answered and waiter.response is None:
            self.emit(InputClosedEvent(request_id, "timeout"))
            return InputResponse(request_id, value=None, approved=None, timed_out=True)
        if waiter.response is None:
            return InputResponse(request_id, value=None, approved=None)
        return waiter.response

    def _notify_waiting(self, waiting: bool) -> None:
        listener = self.on_waiting
        if listener is not None:
            listener(waiting)

    def respond(
        self, request_id: str, *, value=None, approved=None, remember: bool = False
    ) -> None:
        with self._lock:
            waiter = self._waiters.get(request_id)
            # A request already answered or closed (``close_requests``) takes no second answer.
            if waiter is None or waiter.response is not None:
                return
            waiter.response = InputResponse(
                request_id, value=value, approved=approved, remember=remember
            )
            waiter.event.set()

    def close_requests(self, reason: str, *, purpose: str | None) -> list[str]:
        """Stop waiting for the open requests of ``purpose`` (None: all of them): tell the frontend (``input_closed``) and wake the waiters.

        The waiting call returns an empty answer (no value, not approved), as for a request the frontend closed;
        an answer that arrives later is ignored. Returns the ids closed.
        """
        with self._lock:
            closing = [(request_id, waiter) for request_id, waiter in self._waiters.items()
                       if purpose in (None, waiter.purpose) and waiter.response is None]
            for request_id, waiter in closing:
                waiter.response = InputResponse(request_id, value=None, approved=None)
        for request_id, waiter in closing:
            # The event first: whatever the woken thread emits next must come after it.
            self.emit(InputClosedEvent(request_id, reason))
            waiter.event.set()
        return [request_id for request_id, _waiter in closing]

    def open_request_ids(self) -> list[str]:
        """Requests still waiting for an answer; a reattaching frontend shows only these."""
        with self._lock:
            return list(self._waiters)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            waiters = list(self._waiters.values())
        for waiter in waiters:
            if waiter.response is None:
                waiter.response = InputResponse("", value=None, approved=None)
            waiter.event.set()
