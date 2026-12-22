# -*- coding: utf-8 -*-
"""Kvist frontend events -> ACP session updates.

One direction only, no I/O: ``AcpEventTranslator.translate`` takes a
``frontend_protocol`` event and returns the ACP ``session/update`` payloads to
send. The ACP transport owns the connection; this module owns the mapping so
the mapping can be tested without a client.

Two shapes have to be reconciled. ACP message and thought chunks are
append-only deltas, while Kvist's ``stream_chunk`` / ``reasoning_chunk`` /
``action_output`` events are cumulative snapshots of one buffer. The
translator therefore keeps the last snapshot it saw per ``stream_id`` (or per
``call_id``) and emits only the new suffix. When a snapshot no longer extends
the previous one the buffer was reset upstream, so the whole new snapshot is
emitted and the buffer is replaced — never a silent duplicate of text the
client already has.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from acp import helpers, schema

from kernel.protocol.tool_view import present
from kernel.ssh.messages import ui_language

# Picks the heading language of a proposed plan from the plan text itself; the
# translator is not told the turn's response language.
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
# What Markdown would read as emphasis, code, a link, HTML or an entity inside a line.
_MARKDOWN = re.compile(r"([\\`*_\[\]<>~&])")

# ACP ToolKind for each kind of the core's `tool` object (docs/TOOL_VIEW.md); a kind not listed is `other`.
_TOOL_KINDS: dict[str, str] = {
    "terminal": "execute",
    "read": "read",
    "write": "edit",
    "edit": "edit",
    "delete": "delete",
    "list": "read",
    "search": "search",
    "git": "read",
}

# FinalEvent.outcome values that mean the model refused rather than finished.
_REFUSAL_OUTCOMES = frozenset({"refused", "refusal"})


def acp_tool_kind(tool: dict) -> str:
    """ACP tool kind for a `tool` object; a web call fetches when it names a URL, else it searches."""
    if tool.get("kind") == "web":
        return "fetch" if "url" in (tool.get("input") or {}) else "search"
    return _TOOL_KINDS.get(str(tool.get("kind")), "other")


def tool_title(tool: dict, language: str) -> str:
    """What the client shows for a call: the skill's name first, then what the call is, then what it touches."""
    name = (tool.get("name") or {}).get(language) or (tool.get("name") or {}).get("en") or ""
    skill = (tool.get("skill") or {}).get(language) or (tool.get("skill") or {}).get("en") or ""
    label = f"{skill} · {name}" if skill else name
    target = tool.get("target") or ""
    return f"{label} {target}".strip() or "tool"


def _shown(event: Any) -> dict | None:
    """The event as a frontend gets it (docs/TOOL_VIEW.md); None when the person never sees it.

    The translation takes events as the core journals them, so a dataclass event goes through ``to_dict``.
    """
    raw = event.to_dict() if hasattr(event, "to_dict") else dict(vars(event))
    return present(raw)


@dataclass(slots=True)
class _StreamState:
    """Last cumulative snapshot seen for one ``stream_id``/``call_id``."""

    text: str = ""


@dataclass(slots=True)
class AcpUpdate:
    """One outbound ACP ``session/update`` payload.

    ``update`` is a schema object the transport passes to
    ``Client.session_update``. ``kind`` names it for tests and logging; it is
    never sent on the wire.
    """

    kind: str
    update: Any


@dataclass(slots=True)
class AcpEventTranslator:
    """Translate Kvist frontend events into ACP session updates.

    Stateful per turn: call :meth:`begin_turn` before the first event of a
    prompt and :meth:`end_turn` after the last one. The buffers that turn
    established are dropped at ``end_turn`` so two turns can never share a
    snapshot.
    """

    _streams: dict[str, _StreamState] = field(default_factory=dict)
    _thoughts: dict[str, _StreamState] = field(default_factory=dict)
    _outputs: dict[str, _StreamState] = field(default_factory=dict)
    _tools: set[str] = field(default_factory=set)
    _committed_bodies: set[str] = field(default_factory=set)
    _usage: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0, "total": 0})
    _stopped_by_user: bool = False
    _hit_step_budget: bool = False
    _refused: bool = False
    _errors: list[str] = field(default_factory=list)
    # A message is append-only: a line arriving while an answer is being written would cut it in two, so it waits.
    _writing: bool = False
    _held: list[AcpUpdate] = field(default_factory=list)
    # Absolute workspace root for ACP tool-call locations; empty keeps paths raw.
    workspace_root: str = ""
    # Language of the call labels; Zed tells the agent nothing of its own, so the locale decides.
    language: str = field(default_factory=ui_language)

    # -- turn lifecycle -----------------------------------------------------

    def begin_turn(self) -> None:
        """Start a turn: every buffer is fresh."""
        self._streams.clear()
        self._thoughts.clear()
        self._outputs.clear()
        self._tools.clear()
        self._committed_bodies.clear()
        self._usage = {"input": 0, "output": 0, "total": 0}
        self._stopped_by_user = False
        self._hit_step_budget = False
        self._refused = False
        self._errors.clear()
        self._writing = False
        self._held.clear()

    def end_turn(self) -> None:
        """Drop per-turn buffers so a later turn cannot inherit a snapshot."""
        self._streams.clear()
        self._thoughts.clear()
        self._outputs.clear()
        self._tools.clear()

    # -- outcomes ----------------------------------------------------------

    @property
    def usage(self) -> dict[str, int]:
        """Token totals accumulated this turn, for ``PromptResponse.usage``."""
        return dict(self._usage)

    @property
    def errors(self) -> list[str]:
        """Error messages the turn produced, in arrival order."""
        return list(self._errors)

    def stop_reason(self) -> str:
        """ACP ``stopReason`` for the turn that just ended."""
        if self._stopped_by_user:
            return "cancelled"
        if self._refused:
            return "refusal"
        if self._hit_step_budget:
            return "max_turn_requests"
        return "end_turn"

    # -- mapping -----------------------------------------------------------

    def translate(self, event: Any) -> list[AcpUpdate]:
        """Map one Kvist event to zero or more ACP session updates."""
        handler = getattr(self, f"_on_{getattr(event, 'type', '')}", None)
        if handler is None:
            return []
        return handler(event)

    def _text(self, text: str) -> schema.TextContentBlock:
        return helpers.text_block(text)

    def _delta(self, buffers: dict[str, _StreamState], key: str, snapshot: str) -> str:
        """New suffix of a cumulative snapshot, or the whole snapshot after a reset."""
        state = buffers.get(key)
        if state is not None and snapshot.startswith(state.text):
            suffix = snapshot[len(state.text) :]
            state.text = snapshot
            return suffix
        buffers[key] = _StreamState(snapshot)
        return snapshot

    def _piece(self, buffers: dict[str, _StreamState], key: str, event: Any) -> str:
        """What a chunk adds: its text when it carries ``append``, else the suffix of its snapshot.

        The core sends appended pieces; older cores and every commit carry the whole text.
        """
        if not getattr(event, "append", False):
            return self._delta(buffers, key, event.text)
        state = buffers.setdefault(key, _StreamState())
        state.text += event.text
        return event.text

    # Message-bearing events share one rule: only text the client has not been
    # shown goes out. `message` and `final` are whole bodies rather than
    # snapshots, so they are deduplicated against committed stream bodies.

    def _agent_text(self, body: str) -> list[AcpUpdate]:
        if not body:
            return []
        if body in self._committed_bodies:
            return []
        self._committed_bodies.add(body)
        return [AcpUpdate("agent_message_chunk", helpers.update_agent_message(self._text(body)))]

    def _on_message(self, event: Any) -> list[AcpUpdate]:
        return self._agent_text(event.markdown)

    # Zed cannot draw the agent's virtual screen, so it gets the local viewer
    # link once per opened screen; skills, helpers and result files are short
    # lines of the agent's message.

    def _on_screen(self, event: Any) -> list[AcpUpdate]:
        if getattr(event, "state", "") != "running" or not getattr(event, "url", ""):
            return []
        return self._agent_text(f"\n\n_{event.title}: the agent's own screen (view only) — {event.url}_\n\n")

    def _on_skill(self, event: Any) -> list[AcpUpdate]:
        return self._agent_text(f"\n\n_Skill {event.name} {event.version} {event.state}._\n\n")

    def _on_helper(self, event: Any) -> list[AcpUpdate]:
        if event.event in ("update_applied",):
            return []
        summary = f": {event.summary}" if event.summary else ""
        return self._agent_text(f"\n\n_Helper {event.agent_id} {event.event}{summary}_\n\n")

    def _on_artifact(self, event: Any) -> list[AcpUpdate]:
        return self._agent_text(f"\n\n_{event.caption or event.name}: {event.path}_\n\n")

    def _on_remembered(self, event: Any) -> list[AcpUpdate]:
        """A line of the person's page changed; not the answer, so it takes no part in deduplication."""
        # The message quotes the person: one line, shown as written.
        message = _MARKDOWN.sub(r"\\\1", " ".join(event.message.split()))
        undo = " · `/memory undo`" if event.state in ("kept", "changed") else ""
        chunk = helpers.update_agent_message(self._text(f"\n\n{message}{undo}\n\n"))
        update = AcpUpdate("agent_message_chunk", chunk)
        if self._writing:
            self._held.append(update)
            return []
        return [update]

    def _on_user(self, event: Any) -> list[AcpUpdate]:
        """A stored prompt, replayed so a reloaded thread shows both sides.

        Only the session journal carries this type — a live turn's prompt is
        already on the client — so it can never duplicate a prompt in Zed.
        """
        text = str(getattr(event, "text", "") or "")
        if not text:
            return []
        return [AcpUpdate("user_message_chunk", helpers.update_user_message(self._text(text)))]

    def _on_final(self, event: Any) -> list[AcpUpdate]:
        updates = self._agent_text(event.message)
        if str(getattr(event, "outcome", "done")) in _REFUSAL_OUTCOMES:
            self._refused = True
        return updates

    def _on_stream_start(self, event: Any) -> list[AcpUpdate]:
        self._streams.setdefault(event.stream_id, _StreamState())
        return []

    def _on_stream_chunk(self, event: Any) -> list[AcpUpdate]:
        suffix = self._piece(self._streams, event.stream_id, event)
        if not suffix:
            return []
        self._committed_bodies.add(self._streams[event.stream_id].text)
        self._writing = True
        return [AcpUpdate("agent_message_chunk", helpers.update_agent_message(self._text(suffix)))]

    def _on_stream_commit(self, event: Any) -> list[AcpUpdate]:
        suffix = self._delta(self._streams, event.stream_id, event.text)
        self._writing = False
        held, self._held = self._held, []
        if not suffix:
            return held
        self._committed_bodies.add(event.text)
        return [AcpUpdate("agent_message_chunk", helpers.update_agent_message(self._text(suffix))), *held]

    def _on_reasoning_start(self, event: Any) -> list[AcpUpdate]:
        self._thoughts.setdefault(event.stream_id, _StreamState())
        return []

    def _on_reasoning_chunk(self, event: Any) -> list[AcpUpdate]:
        suffix = self._piece(self._thoughts, event.stream_id, event)
        if not suffix:
            return []
        return [AcpUpdate("agent_thought_chunk", helpers.update_agent_thought(self._text(suffix)))]

    def _on_reasoning_commit(self, event: Any) -> list[AcpUpdate]:
        _ = event
        return []

    # Plans -----------------------------------------------------------------

    def _on_plan(self, event: Any) -> list[AcpUpdate]:
        # ACP's plan update is a list of status entries; the proposed plan is free
        # Markdown, so it goes out as message text, which every client renders.
        title = "Предложенный план" if _CYRILLIC.search(event.markdown) else "Proposed plan"
        text = f"**{title}**\n\n{event.markdown}\n\n"
        return [AcpUpdate("agent_message_chunk", helpers.update_agent_message(self._text(text)))]

    def _on_step(self, event: Any) -> list[AcpUpdate]:
        shown = _shown(event)
        tool = shown.get("tool") if shown else None
        if not tool:
            return []
        call_id = self._tool_call_id(event)
        raw_input = tool.get("input") or None
        self._tools.add(call_id)
        start = helpers.start_tool_call(
            call_id,
            title=tool_title(tool, self.language),
            kind=acp_tool_kind(tool),  # type: ignore[arg-type]
            status="in_progress",  # type: ignore[arg-type]
            locations=self._locations(raw_input),
            raw_input=raw_input,
        )
        return [AcpUpdate("tool_call", start)]

    def _on_action_output(self, event: Any) -> list[AcpUpdate]:
        call_id = self._tool_call_id(event)
        suffix = self._delta(self._outputs, call_id, str(event.output or ""))
        if not suffix:
            return []
        if call_id not in self._tools:
            # Output can precede the step event when a call id is minted late;
            # open the tool call so the update has a start to attach to.
            self._tools.add(call_id)
            return [
                AcpUpdate(
                    "tool_call",
                    helpers.start_tool_call(
                        call_id,
                        title=call_id,
                        kind="other",  # type: ignore[arg-type]
                        status="in_progress",  # type: ignore[arg-type]
                        raw_output=suffix,
                    ),
                )
            ]
        return [
            AcpUpdate(
                "tool_call_update",
                helpers.update_tool_call(
                    call_id, status="in_progress", raw_output=str(event.output or "")  # type: ignore[arg-type]
                ),
            )
        ]

    def _on_action_result(self, event: Any) -> list[AcpUpdate]:
        shown = _shown(event)
        tool = shown.get("tool") if shown else None
        if not tool:
            return []
        call_id = self._tool_call_id(event)
        body = str(getattr(event, "output", "") or "")
        suffix = self._delta(self._outputs, call_id, body)
        status = "completed" if getattr(event, "ok", True) else "failed"
        title = tool_title(tool, self.language)
        locations = []
        path = getattr(event, "path", None)
        if isinstance(path, str) and path:
            line = getattr(event, "first_line", None)
            locations = [
                helpers.ToolCallLocation(
                    path=self._safe_location(path),
                    line=line if isinstance(line, int) else None,
                )
            ]
        raw_output = body or suffix or None
        if call_id not in self._tools:
            self._tools.add(call_id)
            start = helpers.start_tool_call(
                call_id,
                title=title,
                kind=acp_tool_kind(tool),
                status=status,  # type: ignore[arg-type]
                locations=locations,
                raw_output=raw_output,
            )
            return [AcpUpdate("tool_call", start)]
        return [
            AcpUpdate(
                "tool_call_update",
                helpers.update_tool_call(
                    call_id,
                    status=status,  # type: ignore[arg-type]
                    locations=locations,
                    raw_output=raw_output,
                ),
            )
        ]

    # Background jobs -------------------------------------------------------
    # A job is its own tool call, separate from the `run_shell` call that
    # started it (that one finished the moment it returned the job id).

    def _job_call_id(self, event: Any) -> str:
        return f"kvist-job-{event.job_id}"

    def _on_job_started(self, event: Any) -> list[AcpUpdate]:
        call_id = self._job_call_id(event)
        command = [str(part) for part in event.command]
        title = str(getattr(event, "purpose", "") or "").strip() or " ".join(command)
        self._tools.add(call_id)
        start = helpers.start_tool_call(
            call_id,
            title=title[:60] or "background job",
            kind="execute",  # type: ignore[arg-type]
            status="in_progress",  # type: ignore[arg-type]
            raw_input={"command": command},
        )
        return [AcpUpdate("tool_call", start)]

    def _on_job_output(self, event: Any) -> list[AcpUpdate]:
        call_id = self._job_call_id(event)
        snapshot = str(event.output or "")
        # The update carries the whole snapshot (rawOutput replaces the
        # previous value); the delta only tells whether anything changed.
        if call_id not in self._tools or not self._delta(self._outputs, call_id, snapshot):
            return []
        return [
            AcpUpdate(
                "tool_call_update",
                helpers.update_tool_call(
                    call_id, status="in_progress", raw_output=snapshot  # type: ignore[arg-type]
                ),
            )
        ]

    def _on_job_finished(self, event: Any) -> list[AcpUpdate]:
        call_id = self._job_call_id(event)
        if call_id not in self._tools:
            return []
        self._tools.discard(call_id)
        self._outputs.pop(call_id, None)
        # `stopped` is the person's or the runtime's decision, not a failure.
        ok = event.status == "stopped" or (event.status == "exited" and event.exit_code == 0)
        return [
            AcpUpdate(
                "tool_call_update",
                helpers.update_tool_call(
                    call_id,
                    status="completed" if ok else "failed",  # type: ignore[arg-type]
                    raw_output=str(event.output or "") or None,
                ),
            )
        ]

    # Metadata --------------------------------------------------------------

    def _on_session_title(self, event: Any) -> list[AcpUpdate]:
        return [
            AcpUpdate(
                "session_info_update",
                helpers.SessionInfoUpdate(
                    title=str(event.title), sessionUpdate="session_info_update"  # type: ignore[call-arg]
                ),
            )
        ]

    def _on_usage(self, event: Any) -> list[AcpUpdate]:
        self._usage["input"] += int(getattr(event, "input_tokens", 0) or 0)
        self._usage["output"] += int(getattr(event, "output_tokens", 0) or 0)
        self._usage["total"] = self._usage["input"] + self._usage["output"]
        return self._on_context(event)

    def _on_context(self, event: Any) -> list[AcpUpdate]:
        limit = int(getattr(event, "context_limit", 0) or 0)
        used = int(getattr(event, "context_tokens", 0) or 0)
        if limit <= 0:
            return []
        return [
            AcpUpdate(
                "usage_update",
                schema.UsageUpdate(used=used, size=limit, sessionUpdate="usage_update"),
            )
        ]

    def _on_error(self, event: Any) -> list[AcpUpdate]:
        text = str(event.message or "")
        self._errors.append(text)
        if not text:
            return []
        return [AcpUpdate("agent_message_chunk", helpers.update_agent_message(self._text(text)))]

    def _on_status(self, event: Any) -> list[AcpUpdate]:
        # The stop budget is reported through the status channel rather than a
        # dedicated event: `run_loop` answers a limit-reached prompt there.
        status = str(getattr(event, "status", "") or "")
        if "budget" in status or "limit reached" in status or "бюджет" in status:
            self._hit_step_budget = True
        return []

    # -- helpers -----------------------------------------------------------

    def note_user_cancel(self) -> None:
        """Record that the client cancelled the turn."""
        self._stopped_by_user = True

    def _tool_call_id(self, event: Any) -> str:
        call_id = str(getattr(event, "call_id", "") or "")
        if call_id:
            return call_id
        step = int(getattr(event, "step", 0) or 0)
        batch = str(getattr(event, "batch_id", "") or "")
        return f"kvist-step-{step}-{batch or 'single'}"

    def _locations(self, tool_input: Any) -> list[schema.ToolCallLocation]:
        if not isinstance(tool_input, dict):
            return []
        locations: list[schema.ToolCallLocation] = []
        for key in ("path", "file_path", "target", "destination"):
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                locations.append(helpers.ToolCallLocation(path=self._safe_location(value)))
        paths = tool_input.get("paths")
        if isinstance(paths, list):
            for value in paths:
                if isinstance(value, str) and value:
                    locations.append(helpers.ToolCallLocation(path=self._safe_location(value)))
        return locations

    def _safe_location(self, path: str) -> str:
        """Absolute path for an ACP location, or the raw string when unknown.

        ACP locations are absolute. Kvist paths are workspace-relative by
        design, so a location is only emitted when the transport has supplied
        the workspace root (``workspace_root``); otherwise the raw relative
        string is dropped rather than presented as a path the client would
        resolve against the wrong directory.
        """
        root = self.workspace_root
        if not root:
            return path

        candidate = Path(path)
        if candidate.is_absolute():
            return str(candidate)
        return str(Path(root) / candidate)
