# -*- coding: utf-8 -*-
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


ActionType = Literal[
    # Internal: a response with no tool call becomes final_answer with its text
    # as the message. The model never names it.
    "final_answer",
    "refuse",
    "read_file",
    "read_multiple_files",
    "write_file",
    "append_file",
    "replace_in_file",
    "delete_file",
    "list_dir",
    "list_tree",
    "find_files",
    "search_code",
    "git_status",
    "git_diff",
    "run_shell",
    "job_output",
    "job_stop",
    "web_search",
    "fetch_url",
    "delegate_task",
    "offer_plan",
    "propose_plan",
    "edit_plan",
    "cancel_plan",
    "offer_best_of",
    "end_session",
    "generate_image",
    "skills",
    "memory",
    "sessions",
    "helper",
    "ask_user",
    "wait",
    "schedule",
    "feedback",
    "tasks",
    # Offered only to the reviewer role of a best-of run (kernel/bestof/judge.py).
    "executor",
    "verdict",
    # Internal: what a call of an attached skill's tool (<skill>__<tool>)
    # becomes after validation. The model never names it.
    "skill_call",
]

# run_shell timeout bounds shared by the parser and the terminal. The widest
# per-profile ceiling is the dev profile's; the terminal clamps again to the
# profile actually active, which the model cannot know.
MIN_SHELL_TIMEOUT_SECONDS = 1.0
MAX_SHELL_TIMEOUT_SECONDS = 300.0
# Longest a job_output call may block the run.
MAX_JOB_WAIT_SECONDS = 120.0


@dataclass(slots=True)
class Action:
    type: ActionType
    args: dict[str, Any]
    # What the call does, in the person's words, built by the core from the
    # arguments (call_labels.call_label), never written by the model.
    description: str = ""
    # run_shell's reason as the model gave it, for the person (docs/TOOL_VIEW.md).
    purpose: str = ""
    # What only the core knows about the call, for the person: a skill's and its tool's names, the
    # command of a background job (docs/TOOL_VIEW.md). Never sent to the model.
    view: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AgentCommand:
    """One call of a model response, ready for the runtime.

    ``plan_step`` is derived by the core from the calls of the response. ``text``
    is the response's words to the person, shared by every call of the batch;
    ``batch_id`` names that response and ``call_id`` this call in it.
    """

    plan_step: str
    action: Action
    text: str = ""
    call_id: str = ""
    batch_id: str = ""


@dataclass(slots=True)
class ToolCallRequest:
    """One call as the model wrote it, before validation.

    ``error`` is set when the call could not be read at all (broken JSON, no
    name); such a call is answered with the error instead of running.
    """

    call_id: str
    name: str
    arguments: dict[str, Any] | None
    error: str = ""
    # The group the model put the call in (native tools only). Calls with one
    # stage are independent and run side by side; a stage starts when the
    # previous one is done. None: the model named no stage.
    stage: int | None = None


@dataclass(slots=True)
class ModelResponse:
    """A response of the v2 contract: words to the person and zero or more calls."""

    text: str
    calls: list[ToolCallRequest]
