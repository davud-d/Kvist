# -*- coding: utf-8 -*-
from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

from kernel.protocol.frontend_protocol import (
    ActionOutputEvent,
    CallBeginEvent,
    CallStreamEvent,
    PURPOSE_OPEN_LINK,
    PURPOSE_QUESTION,
    ActionResultEvent,
    ArtifactEvent,
    BestofDiffEvent,
    BestofEliminatedEvent,
    BestofFinishedEvent,
    BestofStartedEvent,
    BestofStatusEvent,
    BestofVerdictEvent,
    CouncilCardEvent,
    CouncilObjectionEvent,
    CouncilStartedEvent,
    CouncilVerdictEvent,
    ExecutorActivityEvent,
    HelperActivityEvent,
    HelperReasoningEvent,
    HelperEvent,
    ImageJobEvent,
    OrderPageEvent,
    ScreenEvent,
    SkillEvent,
    TaskStateEvent,
    DebugEvent,
    ErrorEvent,
    NoticeEvent,
    FinalEvent,
    FrontendChannel,
    JobFinishedEvent,
    JobNoticeEvent,
    NeighborNoteEvent,
    NeighborsEvent,
    JobOutputEvent,
    JobStartedEvent,
    LiveStartEvent,
    LiveStopEvent,
    MessageEvent,
    AsideEvent,
    CompactionEvent,
    NarrationEvent,
    PlanEvent,
    ReasoningChunkEvent,
    ReasoningCommitEvent,
    ReasoningStartEvent,
    ReasoningStatusEvent,
    RouteEvent,
    SandboxNoticeEvent,
    SessionEndedEvent,
    SessionTitleEvent,
    ToolModeEvent,
    StatusEvent,
    StepEvent,
    StreamChunkEvent,
    StreamCommitEvent,
    StreamStartEvent,
    ContextEvent,
    UsageEvent,
    RememberedEvent,
    SteerEvent,
    UnsentEvent,
)
from kernel.sandbox.redaction import GrowingTextRedaction, redact_text, redact_value, shown_text


_OUTPUT_TAIL_CHARS = 4000
# A patch is read, not skimmed, so it gets more room than a command's tail.
_PATCH_CHARS = 20_000


class _JobOutput:
    """Rolling tail and emit schedule of one background job."""

    __slots__ = ("tail", "last_emit", "timer")

    def __init__(self) -> None:
        self.tail = ""
        self.last_emit = 0.0
        self.timer: threading.Timer | None = None


class EventStreamUI:
    """`ui.AgentUI` implementation that serializes agent output onto a channel.

    Every method maps to a `frontend_protocol` event and emits it; a remote
    frontend does the rendering and any verbosity filtering. Secret safety is
    provided by redaction (not terminal escaping) since the transport is data,
    not a terminal.
    """

    # The action loop streams a response's words through ``live_markdown`` to
    # this UI; the classic terminal prints them with the step, so it is left out.
    streams_words = True

    def __init__(
        self, channel: FrontendChannel, new_stream_id: Callable[[], str] | None = None
    ) -> None:
        self._channel = channel
        self.verbose = False
        # JournalingUI replaces the source so its journal copy of a stream
        # carries the id the live copy already sent.
        self._new_stream_id = new_stream_id or (lambda: uuid.uuid4().hex)
        self.last_stream_id = ""
        # Reasoning that arrives outside a words stream has no stream of its
        # own: one is opened when the first thought arrives and sealed when
        # the model starts writing the action.
        self._loop_reasoning: tuple[str, float] | None = None
        self.status_agent: Callable[[], Any] | None = None
        self._loop_status = None
        self._loop_reasoning_sent = ""
        self._loop_reasoning_redaction = GrowingTextRedaction()
        self._loop_reasoning_reported = False
        self._call_started: float | None = None
        # Live command output arrives from the reader threads of a child
        # process; the rolling tail is emitted at most once per interval.
        self._output_lock = threading.Lock()
        self._output_step = -1
        self._output_call_id = ""
        self._output_tail = ""
        self._output_last_emit = 0.0
        self._output_timer: threading.Timer | None = None
        self.output_interval = 0.12
        # Background jobs stream the same way, one rolling tail per job.
        self._job_outputs: dict[str, _JobOutput] = {}
        # A response's words go out once, on the first step of its batch.
        self._said_batch = ""
        # The words the last stream carried: the step that follows it would
        # say them a second time.
        self._streamed_words = ""

    def start_live(self) -> None:
        self._channel.emit(LiveStartEvent())

    def stop_live(self) -> None:
        self.end_thinking()
        self._channel.emit(LiveStopEvent())

    def _status(self, stream_id: str, *, chat: bool = False):
        if self.status_agent is None:
            return None
        from kernel.agent.reasoning_status import ReasoningStatus, enabled

        agent = self.status_agent()
        if not enabled() or agent.config.provider in {"chatgpt", "openai"} or not agent.config.fast_model:
            return None

        # Gateways also carry open reasoning in Responses summary deltas.
        model = agent.config.fast_model if chat else agent._state.selected_action_model
        name = model.rsplit("/", 1)[-1].casefold()
        if name.startswith(("gpt-", "chatgpt-", "o1", "o3", "o4")) and not name.startswith("gpt-oss"):
            return None
        return ReasoningStatus(agent, lambda phase, line: self._channel.emit(
            ReasoningStatusEvent(stream_id, phase, line)
        ))

    def set_thinking(self, text: str) -> None:
        """Cumulative reasoning of the action call in flight ("" = a new call began)."""
        if not text:
            self.end_thinking()
            self._loop_reasoning_reported = False
            self._call_started = time.monotonic()
            return
        if self._loop_reasoning is None:
            # Timed from the call, not from the first fragment: a provider that
            # sends its reasoning in one piece after thinking silently showed
            # "thought for 0 s" for minutes of work.
            started = self._call_started or time.monotonic()
            self._loop_reasoning = (self._open_stream_id(), started)
            self._channel.emit(ReasoningStartEvent(self._loop_reasoning[0]))
            self._loop_status = self._status(self._loop_reasoning[0])
        redacted = self._loop_reasoning_redaction.redact(text)
        previous = self._loop_reasoning_sent
        append = redacted.startswith(previous)
        self._loop_reasoning_sent = redacted
        if self._loop_status:
            if self._loop_status.update(redacted):
                return
            self._loop_status = None
            append = False
        delta = redacted[len(previous) :] if append else redacted
        self._channel.emit(
            ReasoningChunkEvent(self._loop_reasoning[0], delta, append=append)
        )

    def _open_stream_id(self) -> str:
        self.last_stream_id = self._new_stream_id()
        return self.last_stream_id

    def end_thinking(self) -> None:
        if self._loop_reasoning is None:
            return
        stream_id, started = self._loop_reasoning
        self._loop_reasoning = None
        if self._loop_status and self._loop_status.finish():
            self._channel.emit(ReasoningChunkEvent(stream_id, self._loop_reasoning_sent, append=False))
        self._loop_status = None
        self._loop_reasoning_sent = ""
        self._loop_reasoning_redaction = GrowingTextRedaction()
        self._loop_reasoning_reported = True
        self._channel.emit(ReasoningCommitEvent(stream_id, time.monotonic() - started))

    def update_live(
        self,
        user_message: str,
        status: str,
        step: int,
        progress: int = 0,
        plan_step: str = "working",
        is_error: bool = False,
    ) -> None:
        self._channel.emit(
            StatusEvent(
                redact_text(user_message),
                status,
                step,
                progress,
                plan_step,
                is_error,
            )
        )

    def print_plan(self, markdown: str) -> None:
        self._channel.emit(PlanEvent(redact_text(markdown)))

    def print_step_header(
        self, step: int, command: Any, reasoning_seconds: float = 0.0
    ) -> None:
        self.end_thinking()
        # The thought already went out as its own reasoning stream: a second
        # "thought for N seconds" on the step would show it twice. A batch runs
        # every one of its actions through this call with the same per-call
        # ``reasoning_seconds`` (agent_runtime._run_one_action passes
        # ``self._last_reasoning_seconds`` unchanged for each action), so the
        # flag must stay set for the rest of the batch, not just its first
        # action — it is cleared only when the next model call begins
        # (``set_thinking("")``).
        if self._loop_reasoning_reported:
            reasoning_seconds = 0.0
        text = ""
        if not command.batch_id or command.batch_id != self._said_batch:
            self._said_batch = command.batch_id
            text = command.text
            # The stream may run on past the step's own words, so they are its beginning.
            said = redact_text(text).strip()
            if said and self._streamed_words.startswith(said):
                text = ""
        # Words that introduced calls are not the answer: a later final with the same text
        # was not streamed. The final's own step keeps them for print_final.
        if command.action.type != "final_answer":
            self._streamed_words = ""
        self._channel.emit(
            StepEvent(
                step,
                command.plan_step,
                "",
                redact_text(text),
                str(command.action.type),
                redact_value(command.action.args),
                reasoning_seconds,
                redact_text(command.action.description),
                command.call_id,
                command.batch_id,
                redact_text(command.action.purpose),
                redact_value(command.action.view),
            )
        )

    def print_narration(self, text: str) -> None:
        self._channel.emit(NarrationEvent(redact_text(text)))

    def print_aside(self, aside_id: str, text: str, done: bool) -> None:
        # The core redacted the line as a whole before cutting it into pieces.
        self._channel.emit(AsideEvent(aside_id, text, done))

    def print_compaction(self, payload: dict) -> None:
        # Labels, notes and reasons come from the conversation: redacted like every other event's text.
        redacted = redact_value(payload)
        assert isinstance(redacted, dict)
        self._channel.emit(CompactionEvent(redacted))

    def debug_print(self, message: str) -> None:
        self._channel.emit(DebugEvent(redact_text(message)))

    def print_usage(self, usage: dict) -> None:
        cache_read = usage.get("cache_read_tokens")
        cache_write = usage.get("cache_write_tokens")
        self._channel.emit(
            UsageEvent(
                input_tokens=max(0, int(usage.get("input_tokens", 0))),
                output_tokens=max(0, int(usage.get("output_tokens", 0))),
                model=redact_text(str(usage.get("model", ""))),
                kind=str(usage.get("kind", "")),
                step=max(0, int(usage.get("step", 0))),
                context_tokens=max(0, int(usage.get("context_tokens", 0))),
                context_limit=max(0, int(usage.get("context_limit", 0))),
                cache_read_tokens=None if cache_read is None else max(0, int(cache_read)),
                cache_write_tokens=None if cache_write is None else max(0, int(cache_write)),
                usage_source="estimated" if usage.get("usage_source") == "estimated" else "provider",
                cost_usd=usage.get("cost_usd"),
                cost_approx=bool(usage.get("cost_approx", False)),
                plan=str(usage["plan"]) if usage.get("plan") else None,
                api_equivalent_usd=usage.get("api_equivalent_usd"),
                api_equivalent_approx=bool(usage.get("api_equivalent_approx", False)),
                agent_id=str(usage["agent_id"]) if usage.get("agent_id") else None,
                side=bool(usage.get("side", False)),
                model_name=redact_text(str(usage.get("model_name", ""))),
            )
        )

    def print_context(self, context: dict) -> None:
        self._channel.emit(
            ContextEvent(
                context_tokens=max(0, int(context.get("context_tokens", 0))),
                context_limit=max(0, int(context.get("context_limit", 0))),
                prompt=max(0, int(context.get("prompt", 0))),
                generated=max(0, int(context.get("generated", 0))),
                pending=max(0, int(context.get("pending", 0))),
            )
        )

    def print_action_output(self, step: int, text: str, call_id: str = "") -> None:
        """Feed the live output of a running command (called from reader threads)."""
        with self._output_lock:
            if step != self._output_step:
                self._reset_output(step)
                self._output_call_id = call_id
            self._output_tail = (self._output_tail + text)[-_OUTPUT_TAIL_CHARS:]
            wait = self._output_last_emit + self.output_interval - time.monotonic()
            if wait <= 0:
                self._emit_output()
            elif self._output_timer is None:
                self._output_timer = threading.Timer(wait, self._flush_output)
                self._output_timer.daemon = True
                self._output_timer.start()

    def print_call_begin(self, call_id: str, tool: str, path: str, description: str, view: dict | None = None) -> None:
        self._channel.emit(CallBeginEvent(call_id, tool, redact_text(path), redact_text(description),
                                          redact_value(view or {})))

    def print_call_stream(
        self, call_id: str, tool: str, path: str, field: str, line: int, text: str, done: bool
    ) -> None:
        self._channel.emit(
            CallStreamEvent(call_id, tool, redact_text(path), field, line, redact_text(text), done)
        )

    def print_job_started(self, job_id: str, command: list[str], purpose: str, call_id: str = "") -> None:
        self._channel.emit(
            JobStartedEvent(
                job_id=job_id,
                command=[redact_text(part) for part in command],
                purpose=redact_text(purpose),
                call_id=call_id,
            )
        )

    def print_job_output(self, job_id: str, tail: str) -> None:
        """Feed a job's rolling tail (called from its reader threads); a snapshot goes out per interval."""
        with self._output_lock:
            state = self._job_outputs.setdefault(job_id, _JobOutput())
            state.tail = tail[-_OUTPUT_TAIL_CHARS:]
            wait = state.last_emit + self.output_interval - time.monotonic()
            if wait <= 0:
                self._emit_job_output(job_id, state)
            elif state.timer is None:
                state.timer = threading.Timer(wait, self._flush_job_output, args=(job_id,))
                state.timer.daemon = True
                state.timer.start()

    def _flush_job_output(self, job_id: str) -> None:
        with self._output_lock:
            state = self._job_outputs.get(job_id)
            if state is None:
                return
            state.timer = None
            self._emit_job_output(job_id, state)

    def _emit_job_output(self, job_id: str, state: _JobOutput) -> None:
        # Redacted as a whole, like action output: a secret split across reads must not slip through.
        state.last_emit = time.monotonic()
        self._channel.emit(JobOutputEvent(job_id, redact_text(state.tail)))

    def print_job_finished(self, job_id: str, status: str, exit_code: int | None, output: str) -> None:
        with self._output_lock:
            state = self._job_outputs.pop(job_id, None)
        if state is not None and state.timer is not None:
            state.timer.cancel()
        self._channel.emit(
            JobFinishedEvent(
                job_id=job_id,
                status=status,
                exit_code=exit_code,
                output=redact_text(output[-_OUTPUT_TAIL_CHARS:]),
            )
        )

    def print_job_notice(self, text: str, job_ids: list[str]) -> None:
        self._channel.emit(JobNoticeEvent(text=redact_text(text), job_ids=list(job_ids)))

    def print_neighbors(self, count: int, overlap: int) -> None:
        self._channel.emit(NeighborsEvent(count, overlap))

    def print_neighbor_note(self, title: str, run: str, text: str, late: bool) -> None:
        self._channel.emit(NeighborNoteEvent(redact_text(title), run, redact_text(text), late))

    def print_remembered(
        self, line_id: str, state: str, text: str, quote: str, everywhere: bool, message: str, replaces: str = ""
    ) -> None:
        self._channel.emit(
            RememberedEvent(line_id, state, redact_text(text), redact_text(quote), everywhere, redact_text(message),
                            replaces)
        )

    def print_unsent(self, text: str) -> None:
        """The message just sent was taken back; nothing of its turn stays."""
        self._channel.emit(UnsentEvent(redact_text(text)))

    def print_steer(self, message_id: str, text: str) -> None:
        """The person's words joined the run that goes on."""
        self._channel.emit(SteerEvent(message_id, "taken", redact_text(text)))

    def _flush_output(self) -> None:
        with self._output_lock:
            self._output_timer = None
            # The command finished while the timer was waiting: its result owns the output now.
            if self._output_step >= 0:
                self._emit_output()

    def _emit_output(self) -> None:
        # The whole tail is redacted at once: a secret split across two reads
        # would slip through if each chunk were redacted alone.
        self._output_last_emit = time.monotonic()
        self._channel.emit(
            ActionOutputEvent(self._output_step, redact_text(self._output_tail), self._output_call_id)
        )

    def _reset_output(self, step: int) -> None:
        if self._output_timer is not None:
            self._output_timer.cancel()
            self._output_timer = None
        self._output_step = step
        self._output_tail = ""
        self._output_last_emit = 0.0

    def print_action_result(self, result: dict) -> None:
        with self._output_lock:
            self._reset_output(-1)
        path = result.get("path")
        self._channel.emit(
            ActionResultEvent(
                step=max(0, int(result.get("step", 0))),
                action_type=str(result.get("action_type", "")),
                ok=bool(result.get("ok")),
                summary=redact_text(str(result.get("summary", ""))),
                output=redact_text(str(result.get("output", ""))),
                exit_code=result.get("exit_code"),
                path=None if path is None else redact_text(str(path)),
                first_line=result.get("first_line"),
                lines_added=result.get("lines_added"),
                lines_removed=result.get("lines_removed"),
                file_delta=result.get("file_delta"),
                patch=result.get("patch"),
                call_id=str(result.get("call_id") or ""),
                batch_id=str(result.get("batch_id") or ""),
            )
        )

    def print_route(self, role: str, source: str) -> None:
        self._channel.emit(RouteEvent(str(role), str(source)))

    def print_tool_mode(self, mode: str, reason: str) -> None:
        self._channel.emit(ToolModeEvent(str(mode), str(reason)))

    def print_session_title(self, session: str, title: str) -> None:
        self._channel.emit(SessionTitleEvent(str(session), str(title)))

    def print_task_state(self, state: str, reason: str) -> None:
        self._channel.emit(TaskStateEvent(str(state), str(reason)))

    def print_screen(self, payload: dict) -> None:
        self._channel.emit(ScreenEvent(
            screen_id=str(payload["screen_id"]), skill=str(payload["skill"]), title=redact_text(str(payload["title"])),
            state=str(payload["state"]), url=str(payload.get("url") or ""),
            stream_url=str(payload.get("stream_url") or ""), frame_url=str(payload.get("frame_url") or ""),
            control=str(payload.get("control") or "agent"), input_url=str(payload.get("input_url") or ""),
            done_url=str(payload.get("done_url") or ""), purpose=str(payload.get("purpose") or ""),
            service=str(payload.get("service") or ""), address=str(payload.get("address") or ""),
            fields=list(payload.get("fields") or []),
        ))

    def person_is_asked(self, waiting: bool) -> None:
        """The run waits for the person in a window of theirs, as it does for the answer to a question."""
        if self._channel.on_waiting is not None:
            self._channel.on_waiting(waiting)

    def print_order_page(self, url: str) -> None:
        """The page of a finished order for whoever shows it beside the chat; "" takes it away."""
        self._channel.emit(OrderPageEvent("open" if url else "closed", url))

    def print_skill_status(self, payload: dict) -> None:
        self._channel.emit(SkillEvent(str(payload["skill"]), str(payload["version"]),
                                      redact_text(str(payload["name"])), str(payload["state"])))

    def print_helper(self, payload: dict) -> None:
        self._channel.emit(HelperEvent(
            agent_id=str(payload["agent_id"]), event=str(payload["event"]), state=str(payload["state"]),
            session=str(payload.get("session") or ""), task=redact_text(str(payload.get("task") or "")),
            summary=redact_text(str(payload.get("summary") or "")), stopped_by=payload.get("stopped_by"),
        ))

    def print_helper_reasoning(self, payload: dict) -> None:
        # Redacted as a whole by the helper's UI: a delta alone could split a secret.
        self._channel.emit(HelperReasoningEvent(
            agent_id=str(payload["agent_id"]), text=str(payload["text"]),
            append=bool(payload["append"]), done=bool(payload["done"]),
        ))

    def print_helper_activity(self, payload: dict) -> None:
        ok = payload.get("ok")
        self._channel.emit(HelperActivityEvent(
            agent_id=str(payload["agent_id"]), phase=str(payload["phase"]),
            call_id=str(payload.get("call_id") or ""), action_type=str(payload.get("action_type") or ""),
            label=redact_text(str(payload.get("label") or "")), ok=None if ok is None else bool(ok),
            summary=redact_text(str(payload.get("summary") or "")), output=redact_text(str(payload.get("output") or "")),
            **_call_fields(payload),
        ))

    def print_bestof_started(self, payload: dict) -> None:
        self._channel.emit(BestofStartedEvent(
            run_id=str(payload["run_id"]), task=redact_text(str(payload.get("task") or "")),
            count=int(payload["count"]), base=str(payload.get("base") or ""),
            executors=[{"executor_id": str(item["executor_id"]), "style": redact_text(str(item.get("style") or "")),
                        "branch": str(item.get("branch") or ""), "session": str(item.get("session") or "")}
                       for item in payload.get("executors") or []],
        ))

    def print_bestof_status(self, payload: dict) -> None:
        self._channel.emit(BestofStatusEvent(
            run_id=str(payload["run_id"]), executor_id=str(payload["executor_id"]),
            style=redact_text(str(payload.get("style") or "")), branch=str(payload.get("branch") or ""),
            state=str(payload["state"]), step=int(payload.get("step") or 0),
            tests=_tests_of(payload.get("tests")), diff=_diff_of(payload.get("diff")),
            usage=_usage_of(payload.get("usage")),
        ))

    def print_executor_activity(self, payload: dict) -> None:
        ok = payload.get("ok")
        self._channel.emit(ExecutorActivityEvent(
            run_id=str(payload["run_id"]), executor_id=str(payload["executor_id"]), phase=str(payload["phase"]),
            call_id=str(payload.get("call_id") or ""), action_type=str(payload.get("action_type") or ""),
            label=redact_text(str(payload.get("label") or "")), ok=None if ok is None else bool(ok),
            summary=redact_text(str(payload.get("summary") or "")), output=redact_text(str(payload.get("output") or "")),
            **_call_fields(payload),
        ))

    def print_bestof_eliminated(self, payload: dict) -> None:
        self._channel.emit(BestofEliminatedEvent(
            run_id=str(payload["run_id"]), executor_id=str(payload["executor_id"]),
            reason=redact_text(str(payload.get("reason") or "")),
        ))

    def print_bestof_verdict(self, payload: dict) -> None:
        self._channel.emit(BestofVerdictEvent(
            run_id=str(payload["run_id"]),
            rows=[{"executor_id": str(row["executor_id"]), "style": redact_text(str(row.get("style") or "")),
                   "outcome": str(row["outcome"]), "tests": _tests_of(row.get("tests")),
                   "diff": _diff_of(row.get("diff")), "note": redact_text(str(row.get("note") or ""))}
                  for row in payload.get("rows") or []],
            winner=str(payload.get("winner") or ""), reason=redact_text(str(payload.get("reason") or "")),
        ))

    def print_bestof_diff(self, payload: dict) -> None:
        self._channel.emit(BestofDiffEvent(
            run_id=str(payload["run_id"]), executor_id=str(payload["executor_id"]),
            patch=_cut_patch(redact_text(str(payload.get("patch") or ""))),
            files=[str(path) for path in payload.get("files") or []],
        ))

    def print_bestof_finished(self, payload: dict) -> None:
        self._channel.emit(BestofFinishedEvent(
            run_id=str(payload["run_id"]), outcome=str(payload["outcome"]),
            message=redact_text(str(payload.get("message") or "")),
            executor_id=str(payload.get("executor_id") or ""), commit=str(payload.get("commit") or ""),
        ))

    def print_council_started(self, payload: dict) -> None:
        self._channel.emit(CouncilStartedEvent(
            council_id=str(payload["council_id"]), question=redact_text(str(payload.get("question") or "")),
            members=[{"executor_id": str(item["executor_id"]), "angle": redact_text(str(item.get("angle") or "")),
                      "session": str(item.get("session") or "")}
                     for item in payload.get("members") or []],
        ))

    def print_council_card(self, payload: dict) -> None:
        self._channel.emit(CouncilCardEvent(
            council_id=str(payload["council_id"]), executor_id=str(payload["executor_id"]),
            angle=redact_text(str(payload.get("angle") or "")),
            decision=redact_text(str(payload.get("decision") or "")),
            argument=redact_text(str(payload.get("argument") or "")),
        ))

    def print_council_objection(self, payload: dict) -> None:
        self._channel.emit(CouncilObjectionEvent(
            council_id=str(payload["council_id"]), executor_id=str(payload["executor_id"]),
            angle=redact_text(str(payload.get("angle") or "")),
            risks=[{"target": str(item.get("target") or ""), "risk": redact_text(str(item.get("risk") or ""))}
                   for item in payload.get("risks") or []],
        ))

    def print_council_verdict(self, payload: dict) -> None:
        self._channel.emit(CouncilVerdictEvent(
            council_id=str(payload["council_id"]), chosen=str(payload.get("chosen") or ""),
            decision=redact_text(str(payload.get("decision") or "")),
            reason=redact_text(str(payload.get("reason") or "")),
            dissent=[{"executor_id": str(item["executor_id"]), "angle": redact_text(str(item.get("angle") or "")),
                      "why": redact_text(str(item.get("why") or ""))}
                     for item in payload.get("dissent") or []],
        ))

    def print_image_job(self, payload: dict) -> None:
        self._channel.emit(ImageJobEvent(
            image_id=str(payload["image_id"]), state=str(payload["state"]), name=redact_text(str(payload["name"])),
            prompt=redact_text(str(payload.get("prompt") or "")), error=redact_text(str(payload.get("error") or "")),
        ))

    def print_artifact(self, payload: dict) -> None:
        self._channel.emit(ArtifactEvent(
            name=redact_text(str(payload["name"])), mime=str(payload["mime"]), path=str(payload["path"]),
            caption=redact_text(str(payload.get("caption") or "")), skill=str(payload.get("skill") or ""),
            preview=str(payload.get("preview") or ""),
        ))

    def print_skill_message(self, skill: str, label: str, markdown: str) -> None:
        self._channel.emit(MessageEvent(f"**{label}:** {redact_text(markdown)}", "skill"))

    def print_session_ended(self, payload: dict) -> None:
        self._channel.emit(
            SessionEndedEvent(
                session_id=str(payload["session_id"]),
                warned_msg_id=payload.get("warned_msg_id"),
                closed_msg_id=int(payload["closed_msg_id"]),
                reason=redact_text(str(payload.get("reason", ""))),
                closed_notice=str(payload["closed_notice"]),
            )
        )

    @contextlib.contextmanager
    def live_markdown(self) -> Iterator[Callable[[str], None]]:
        stream_id = self._open_stream_id()
        self._channel.emit(StreamStartEvent(stream_id))
        last = ""
        words = GrowingTextRedaction()
        last_reasoning = ""
        reasoning_start: float | None = None
        reasoning_committed = False
        status = None

        def tail(previous: str, current: str) -> str:
            """Return the append-only delta, or the snapshot if text rewound."""
            return current[len(previous) :] if current.startswith(previous) else current

        def commit_reasoning() -> None:
            nonlocal reasoning_committed
            if reasoning_start is None or reasoning_committed:
                return
            reasoning_committed = True
            if status and status.finish():
                self._channel.emit(ReasoningChunkEvent(stream_id, last_reasoning, append=False))
            duration = time.monotonic() - reasoning_start
            self._channel.emit(ReasoningCommitEvent(stream_id, duration))

        def reasoning(message: str) -> None:
            nonlocal reasoning_start, last_reasoning, status
            if reasoning_committed:
                return
            if reasoning_start is None:
                reasoning_start = time.monotonic()
                self._channel.emit(ReasoningStartEvent(stream_id))
                status = self._status(stream_id, chat=True)
            previous = last_reasoning
            redacted = redact_text(message)
            append = redacted.startswith(previous)
            last_reasoning = redacted
            if status:
                if status.update(redacted):
                    return
                status = None
                append = False
            self._channel.emit(ReasoningChunkEvent(stream_id, tail(previous, redacted) if append else redacted, append=append))

        def update(message: str) -> None:
            nonlocal last
            # The first answer token means thinking is over: seal the reasoning
            # block so its text never leaks into the answer stream.
            commit_reasoning()
            redacted = words.redact(message)
            delta = tail(last, redacted)
            append = redacted.startswith(last)
            last = redacted
            self._channel.emit(StreamChunkEvent(stream_id, delta, append=append))

        update.reasoning = reasoning
        try:
            yield update
        finally:
            commit_reasoning()
            self._streamed_words = redact_text(last).strip()
            self._channel.emit(StreamCommitEvent(stream_id, redact_text(last)))

    def render_user_markdown(self, message: str, fallback_style: str = "") -> str:
        _ = fallback_style
        return redact_text(message)

    def print_user_markdown(self, message: str) -> None:
        self._channel.emit(MessageEvent(redact_text(message), "reply"))

    def print_final(
        self, final_message: str, user_messages: list[str] | None = None, outcome: str = "done"
    ) -> None:
        closed = outcome == "closed"
        paused = outcome == "paused"
        message = redact_text(final_message)
        # The core says so instead of each frontend guessing: a note or a debug line between
        # the stream and the final defeated the guess, and the answer was drawn twice.
        shown = bool(message.strip()) and message.strip() == self._streamed_words
        self._streamed_words = ""
        self._channel.emit(
            FinalEvent(
                message,
                [redact_text(m) for m in (user_messages or [])],
                "incomplete" if closed or paused else outcome,
                closed=closed,
                paused=paused,
                shown=shown,
            )
        )

    def print_result(self, message: str) -> None:
        self._channel.emit(MessageEvent(redact_text(message), "notice"))

    def print_error(self, message: str) -> None:
        self._channel.emit(ErrorEvent(redact_text(message)))

    def print_notice(self, message: str, level: str = "info") -> None:
        """Something to tell the person that is not part of the conversation (a toast, not a transcript row)."""
        self._channel.emit(NoticeEvent(redact_text(message), level))

    def print_sandbox_notice(self, note: str) -> None:
        if note:
            self._channel.emit(SandboxNoticeEvent(note))

    def choose_option(
        self,
        title: str,
        options: list[str] | list[dict[str, str]],
        current_value: str = "",
        help_text: str = "",
    ) -> str | None:
        normalized = [_shown_option(_normalize_option(option)) for option in options]
        resp = self._channel.request(
            "choice",
            shown_text(title),
            options=normalized,
            current_value=current_value,
            help_text=shown_text(help_text),
        )
        return resp.value

    def ask_choice(self, title: str, options: list[tuple[str, str]]) -> str | None:
        """Ask a short runtime choice through the frontend's standard dialog.

        The step-budget prompt uses ``(value, label)`` pairs, while the shared
        IDE dialog speaks the same structured ``choice`` request as the other
        frontend wizards. Keeping this adapter here lets VS Code and JetBrains
        render the prompt without each implementing a second dialog.
        """
        return self.choose_option(
            title,
            [{"value": value, "label": label} for value, label in options],
        )

    def ask_question(self, question: str, options: list[dict[str, str]]) -> str | None:
        """The model's own question (``ask_user``): marked, so a frontend can let the person answer in their own words.

        Any value that is not one of ``options`` is that answer.
        """
        return self._channel.request(
            "choice", shown_text(question), options=[_shown_option(option) for option in options],
            purpose=PURPOSE_QUESTION,
        ).value

    def ask_decision(
        self,
        title: str,
        options: list[tuple[str, str]],
        *,
        body: str = "",
        purpose: str = "",
        run_id: str = "",
    ) -> str | None:
        """Ask the person to decide something the core waits on, e.g. which best-of result to take.

        Like ``ask_choice`` but the request also carries ``body`` (what is being
        decided), ``purpose`` (what the answer is used for) and ``run_id``, so a
        frontend can tell this dialog from a plain choice and tie it to its run.
        """
        return self._channel.request(
            "choice",
            shown_text(redact_text(title)),
            body=shown_text(redact_text(body)),
            options=[_shown_option({"value": value, "label": label}) for value, label in options],
            purpose=purpose,
            run_id=run_id,
        ).value

    def ask_with_link(self, title: str, link: str, options: list[dict[str, str]]) -> str | None:
        """Ask while something waits in the browser; ``close_link`` takes the question back when it is over."""
        return self._channel.request(
            "choice", shown_text(title), body=shown_text(link), options=[_shown_option(option) for option in options],
            purpose=PURPOSE_OPEN_LINK,
        ).value

    def close_link(self) -> None:
        self._channel.close_requests("answered", purpose=PURPOSE_OPEN_LINK)

    def dive_request(self, action: str, params: dict) -> str | None:
        return self._channel.request(
            "text", "Dive", purpose="dive", body=json.dumps({"tool": action, "params": params}),
        ).value

    def prompt_text(
        self,
        title: str,
        current_value: str = "",
        help_text: str = "",
    ) -> str | None:
        return self._channel.request(
            "text",
            shown_text(title),
            current_value=current_value,
            help_text=shown_text(help_text),
        ).value

    def prompt_secret(
        self,
        title: str,
        current_value: str = "",
        help_text: str = "",
    ) -> str | None:
        # current_value is intentionally not forwarded: a secret must never be
        # echoed back into the request event, and the returned value is not logged.
        _ = current_value
        return self._channel.request("secret", shown_text(title), help_text=shown_text(help_text)).value

    def confirm(self, title: str, body: str = "") -> bool:
        """Yes/no gate for a destructive step; anything but an explicit yes is no."""
        response = self._channel.request("confirm", shown_text(title), body=shown_text(redact_text(body)))
        return response.approved is True


def _shown_option(option: dict[str, str]) -> dict[str, str]:
    # The value is what comes back as the answer, so it stays as given.
    return {key: value if key == "value" or not isinstance(value, str) else shown_text(value)
            for key, value in option.items()}


def _tests_of(raw: dict | None) -> dict:
    raw = raw or {}
    return {"state": str(raw.get("state") or "unknown"), "summary": redact_text(str(raw.get("summary") or ""))}


def _diff_of(raw: dict | None) -> dict:
    raw = raw or {}
    return {"files": int(raw.get("files") or 0), "added": int(raw.get("added") or 0),
            "removed": int(raw.get("removed") or 0)}


def _usage_of(raw: dict | None) -> dict:
    """Token counts always; cache reads and the price only when known, as in ``usage``."""
    raw = raw or {}
    usage: dict = {"input_tokens": int(raw.get("input_tokens") or 0), "output_tokens": int(raw.get("output_tokens") or 0)}
    if raw.get("cache_read_tokens") is not None:
        usage["cache_read_tokens"] = int(raw["cache_read_tokens"])
    if raw.get("cost_usd") is not None:
        usage["cost_usd"] = float(raw["cost_usd"])
    usage["cost_approx"] = bool(raw.get("cost_approx"))
    return usage


def _cut_patch(patch: str) -> str:
    """Keep the start of an oversized patch, with a marker saying how much was left out."""
    if len(patch) <= _PATCH_CHARS:
        return patch
    return patch[:_PATCH_CHARS] + f"\n[... {len(patch) - _PATCH_CHARS} characters omitted ...]\n"


def _normalize_option(option: str | dict[str, str]) -> dict[str, str]:
    if isinstance(option, dict):
        return option
    return {"value": option, "label": option}


def _call_fields(payload: dict) -> dict:
    """A helper's or executor's call as the translation to the frontend reads it (docs/TOOL_VIEW.md), redacted."""
    args, view = payload.get("action_args"), payload.get("view")
    return {"action_args": redact_value(args) if isinstance(args, dict) else {},
            "purpose": redact_text(str(payload.get("purpose") or "")),
            "view": redact_value(view) if isinstance(view, dict) else {}}
