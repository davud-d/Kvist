# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import re
import shlex
import uuid
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

from kernel.agent.call_labels import call_label, trim_purpose
from kernel.protocol.protocol import (
    MAX_JOB_WAIT_SECONDS,
    MAX_SHELL_TIMEOUT_SECONDS,
    MIN_SHELL_TIMEOUT_SECONDS,
    AgentCommand,
    Action,
    ModelResponse,
    ToolCallRequest,
)
from kernel.memory.schema import KINDS as MEMORY_KINDS
from kernel.memory.schema import OPERATIONS as MEMORY_OPERATIONS
from kernel.memory.schema import RELATIONS as MEMORY_RELATIONS
from kernel.agent.feedback import MAX_BODY_CHARS as FEEDBACK_MAX_BODY, MAX_TITLE_CHARS as FEEDBACK_MAX_TITLE, not_english
from kernel.agent.scheduler import MAX_WAIT_SECONDS, WEEKDAYS
from kernel.sandbox.terminal_rules import SCRIPT_SHELLS

ALLOWED_ACTIONS = {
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
    # Offered only by an interactive frontend (end_session.available); the
    # runtime answers it as an unknown tool everywhere else.
    "end_session",
    # Offered only where image models are set up (image_generation.available).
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
    # The reviewer of a best-of run; only its role prompt lists them, and the runtime refuses them elsewhere.
    "executor",
    "verdict",
}
SKILL_CALL = "skill_call"
_SKILL_OPS = ("list", "attach", "detach", "read", "status", "scaffold", "check", "install")
_MEMORY_OPS = MEMORY_OPERATIONS
_MEMORY_BASES = ("observed", "inferred", "person")
_SESSION_OPS = ("list", "active", "notify", "search", "read")
_TASK_STATUSES = ("pending", "in_progress", "done")
_HELPER_OPS = ("start", "message", "update", "status", "wait", "inspect", "result", "stop")
_HELPER_ROLES = ("reader", "coder", "devops", "universal")
_SCHEDULE_OPS = ("add", "list", "update", "cancel", "pause", "resume")
EXECUTOR_OPS = ("status", "wait", "inspect", "message", "start", "diff", "check", "set_check", "eliminate")
VERDICT_OUTCOMES = ("winner", "finalist", "eliminated", "failed")
# A wait only parks the reviewer; the step budget, not this, bounds a whole review.
MAX_EXECUTOR_WAIT_SECONDS = 600.0

# The attempts an offered best-of run may take; the same bounds as /best-of (kernel/bestof/styles.py, which
# test_bestof_offer.py compares them with: this module does not import the best-of package).
MIN_BESTOF_ATTEMPTS = 2
MAX_BESTOF_ATTEMPTS = 6

MAX_BATCH_ACTIONS = 30
MAX_READ_ACTIONS = 40

# Plain text without calls ends the turn: the runtime makes it a final_answer.
FINISHING_ACTIONS = frozenset({"final_answer", "refuse"})
_WRITE_ACTIONS = frozenset({"write_file", "append_file", "replace_in_file", "delete_file"})
PURPOSE_KEY = "purpose"
# run_shell's purpose is its label; git_status/git_diff take a stand-in one
# (native_tools._PURPOSE) that is dropped unseen.
_PURPOSE_ACTIONS = frozenset({"run_shell", "git_status", "git_diff"})

FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class CommandValidationError(Exception):
    pass


def load_single_json_object(text: str) -> Any:
    last_error: str | None = None
    decoder = json.JSONDecoder()

    for candidate in _json_candidates(text):
        for sanitized in _sanitized_candidates(candidate):
            try:
                parsed, end = decoder.raw_decode(sanitized)
            except json.JSONDecodeError as error:
                last_error = str(error)
                continue

            if sanitized[end:].strip():
                last_error = "JSON must contain exactly one object and no trailing text"
                continue

            return parsed

    for candidate in _json_candidates(text):
        for sanitized in _sanitized_candidates(candidate):
            parsed = _extract_embedded_json_object(decoder, sanitized)
            if parsed is not _JSON_NOT_FOUND:
                return parsed

    if last_error is None:
        raise CommandValidationError("Could not find a JSON object in the model response")
    raise CommandValidationError(f"Invalid JSON: {last_error}")


def build_command(
    call: ToolCallRequest,
    *,
    text: str,
    batch_id: str,
    plan_step: str,
    language: str,
    resolve_skill_tool: Callable[[str], Any] | None = None,
) -> AgentCommand:
    """One call of a response as a runtime command, or CommandValidationError.

    A call's ``purpose`` (run_shell's reason, and the stand-in argument of the
    tools that take none) is taken off before the arguments are checked: the
    executor never sees it, and only run_shell's reaches the person.

    ``resolve_skill_tool`` maps a ``<skill>__<tool>`` name of an attached skill
    to its declaration; such a call is checked against the tool's schema and
    becomes ``skill_call``. A name no attached skill declares is unknown.
    """
    if call.error:
        raise CommandValidationError(call.error)
    if call.name not in ALLOWED_ACTIONS:
        resolved = resolve_skill_tool(call.name) if resolve_skill_tool is not None else None
        if resolved is None:
            hint = ": no attached skill declares it (attach the skill first)" if "__" in call.name else ""
            raise CommandValidationError(f"Unknown tool {call.name!r}{hint}")
        return _skill_command(call, resolved, text=text, batch_id=batch_id, plan_step=plan_step, language=language)
    # A model that fills every property of a flat multi-operation schema sends
    # null for the ones this operation does not take; absent and null mean the same.
    # null means absent, except for a verdict's winner: there null is the answer "none", and leaving the key out
    # is still an error (the reviewer must say it).
    args = {key: value for key, value in (call.arguments or {}).items()
            if value is not None or (call.name == "verdict" and key == "winner")}
    purpose = trim_purpose(args.pop(PURPOSE_KEY, "")) if call.name in _PURPOSE_ACTIONS else ""
    validate_action_args(call.name, args)
    return AgentCommand(
        plan_step=plan_step,
        action=Action(
            type=call.name,  # type: ignore[arg-type]
            args=args,
            description=call_label(call.name, args, language, purpose),
            purpose=purpose,
        ),
        text=text,
        call_id=call.call_id,
        batch_id=batch_id,
    )


def _skill_command(
    call: ToolCallRequest, resolved: Any, *, text: str, batch_id: str, plan_step: str, language: str
) -> AgentCommand:
    from kernel.plugins.schema import validate

    schema = resolved.tool.parameters
    declared = schema.get("properties", {})
    # null means absent; filler in a field the tool does not declare is a provider forcing every field to be filled.
    arguments = {
        key: value for key, value in (call.arguments or {}).items()
        if value is not None and not (key not in declared and is_filler(value))
    }
    errors = validate(arguments, schema)
    if errors:
        raise CommandValidationError(f"{resolved.label}: " + "; ".join(errors[:5]))
    args = {"skill": resolved.skill_id, "tool": resolved.tool.name, "arguments": arguments}
    view = resolved.view(arguments)
    return AgentCommand(
        plan_step=plan_step,
        action=Action(
            type=SKILL_CALL,  # type: ignore[arg-type]
            args=args,
            description=call_label(SKILL_CALL, args, language, view=view),
            view=view,
        ),
        text=text,
        call_id=call.call_id,
        batch_id=batch_id,
    )


def plan_step_for_calls(names: list[str], files_changed: bool) -> str:
    """The phase a response is in, read from what it calls, never declared by the model."""
    kinds = set(names)
    if kinds & FINISHING_ACTIONS:
        return "done"
    if kinds & {"offer_plan", "propose_plan", "edit_plan", "cancel_plan", "offer_best_of"}:
        return "plan"
    if kinds & _WRITE_ACTIONS:
        return "edit"
    if "run_shell" in kinds and files_changed:
        return "verify"
    return "inspect"


def validate_action_args(action_type: str, args: dict[str, Any]) -> None:
    if action_type == "final_answer":
        require_keys(args, {"message"})
        require_only_allowed_keys(args, {"message"})
        require_str(args, "message")

    elif action_type == "refuse":
        require_keys(args, {"reason"})
        require_only_allowed_keys(args, {"reason"})
        require_str(args, "reason")

    elif action_type == "read_file":
        require_keys(args, {"path"})
        require_only_allowed_keys(args, {"path", "start_line", "end_line"})
        require_str(args, "path")
        _require_line_range(args)

    elif action_type == "read_multiple_files":
        require_keys(args, {"paths"})
        require_only_allowed_keys(args, {"paths"})
        paths = args["paths"]
        if not isinstance(paths, list) or not paths:
            raise CommandValidationError("'paths' must be a non-empty list of strings")
        if not all(isinstance(item, str) and item.strip() for item in paths):
            raise CommandValidationError("'paths' must contain only non-empty strings")

    elif action_type == "write_file":
        require_keys(args, {"path", "content"})
        require_only_allowed_keys(args, {"path", "content"})
        require_str(args, "path")
        require_text(args, "content")

    elif action_type == "append_file":
        require_keys(args, {"path", "content"})
        require_only_allowed_keys(args, {"path", "content"})
        require_str(args, "path")
        require_text(args, "content")

    elif action_type == "delete_file":
        require_keys(args, {"path"})
        require_only_allowed_keys(args, {"path"})
        require_str(args, "path")

    elif action_type == "replace_in_file":
        require_keys(args, {"path", "old_text", "new_text"})
        require_only_allowed_keys(args, {"path", "old_text", "new_text", "count"})
        require_str(args, "path")
        require_str(args, "old_text")
        new_text = args.get("new_text")
        if not isinstance(new_text, str):
            raise CommandValidationError("'new_text' must be a string")
        count = args.get("count")
        if count is not None:
            if not isinstance(count, int):
                raise CommandValidationError("'count' must be an integer")
            if count < 1 or count > 1000:
                raise CommandValidationError("'count' must be in range 1..1000")

    elif action_type == "list_dir":
        require_keys(args, {"path"})
        require_only_allowed_keys(args, {"path"})
        require_str(args, "path")

    elif action_type == "list_tree":
        require_keys(args, {"path"})
        require_only_allowed_keys(args, {"path", "max_depth"})
        require_str(args, "path")
        max_depth = args.get("max_depth")
        if max_depth is not None:
            if not isinstance(max_depth, int):
                raise CommandValidationError("'max_depth' must be an integer")
            if max_depth < 1 or max_depth > 10:
                raise CommandValidationError("'max_depth' must be in range 1..10")

    elif action_type == "find_files":
        require_keys(args, {"pattern"})
        require_only_allowed_keys(args, {"pattern", "path"})
        require_str(args, "pattern")
        require_optional_str(args, "path")

    elif action_type == "search_code":
        require_keys(args, {"query"})
        require_only_allowed_keys(args, {"query", "path", "max_results"})
        require_str(args, "query")
        require_optional_str(args, "path")
        max_results = args.get("max_results")
        if max_results is not None:
            if not isinstance(max_results, int):
                raise CommandValidationError("'max_results' must be an integer")
            if max_results < 1 or max_results > 200:
                raise CommandValidationError("'max_results' must be in range 1..200")

    elif action_type == "git_status":
        if args:
            require_only_allowed_keys(args, set())

    elif action_type == "git_diff":
        require_only_allowed_keys(args, {"path", "ref", "staged"})
        require_optional_str(args, "path")
        require_optional_str(args, "ref")
        staged = args.get("staged")
        if staged is not None and not isinstance(staged, bool):
            raise CommandValidationError("'staged' must be a boolean")

    elif action_type == "run_shell":
        require_keys(args, {"command"})
        require_only_allowed_keys(
            args,
            {"command", "cwd", "timeout", "sandbox", "network", "home", "justification", "background", "expose_port",
             "heavy", "gpu"},
        )
        if not isinstance(args.get("gpu", False), bool):
            raise CommandValidationError("'gpu' must be a boolean")
        if not isinstance(args.get("background", False), bool):
            raise CommandValidationError("'background' must be a boolean")
        if not isinstance(args.get("heavy", False), bool):
            raise CommandValidationError("'heavy' must be a boolean")
        if "expose_port" in args:
            port = args["expose_port"]
            if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
                raise CommandValidationError("'expose_port' must be a port number in 1024..65535")
        if not isinstance(args.get("sandbox", "default"), str) or args.get("sandbox", "default") not in {"default", "host"}:
            raise CommandValidationError("'sandbox' must be 'default' or 'host'")
        if not isinstance(args.get("network", False), bool):
            raise CommandValidationError("'network' must be a boolean")
        if not isinstance(args.get("home", False), bool):
            raise CommandValidationError("'home' must be a boolean")
        require_optional_str(args, "justification")
        needs_reason = args.get("sandbox") == "host" or args.get("network") or args.get("home")
        if needs_reason and not str(args.get("justification") or "").strip():
            raise CommandValidationError("'justification' is required for host, home or network access")
        command = _command_argv(args["command"])
        if not command:
            raise CommandValidationError("'command' must not be empty")
        if not all(isinstance(x, str) and x for x in command):
            raise CommandValidationError("'command' must contain only non-empty strings")
        args["command"] = command
        require_optional_str(args, "cwd")
        timeout = args.get("timeout")
        if timeout is not None:
            if not isinstance(timeout, (int, float)):
                raise CommandValidationError("'timeout' must be a number")
            # The model cannot know the active profile's ceiling, so an
            # out-of-range number is clamped here instead of costing the whole
            # response a format error. The terminal clamps again per profile.
            args["timeout"] = min(
                max(timeout, MIN_SHELL_TIMEOUT_SECONDS), MAX_SHELL_TIMEOUT_SECONDS
            )

    elif action_type == "job_output":
        require_keys(args, {"job_id"})
        require_only_allowed_keys(args, {"job_id", "wait"})
        require_str(args, "job_id")
        wait = args.get("wait")
        if wait is not None:
            if isinstance(wait, bool) or not isinstance(wait, (int, float)):
                raise CommandValidationError("'wait' must be a number of seconds")
            # Clamped like run_shell's timeout: the model cannot know the ceiling.
            args["wait"] = min(max(wait, 0), MAX_JOB_WAIT_SECONDS)

    elif action_type == "job_stop":
        require_keys(args, {"job_id"})
        require_only_allowed_keys(args, {"job_id"})
        require_str(args, "job_id")

    elif action_type == "web_search":
        require_keys(args, {"query"})
        require_only_allowed_keys(
            args,
            {"query", "top_k", "domain_filter", "freshness", "max_results"},
        )
        require_str(args, "query")

        top_k = args.get("top_k")
        if top_k is not None:
            if not isinstance(top_k, int):
                raise CommandValidationError("'top_k' must be an integer")
            if top_k < 1 or top_k > 50:
                raise CommandValidationError("'top_k' must be in range 1..50")

        max_results = args.get("max_results")
        if max_results is not None:
            if not isinstance(max_results, int):
                raise CommandValidationError("'max_results' must be an integer")
            if max_results < 1 or max_results > 50:
                raise CommandValidationError("'max_results' must be in range 1..50")

        domain_filter = args.get("domain_filter")
        if domain_filter is not None:
            if not isinstance(domain_filter, list) or not domain_filter:
                raise CommandValidationError("'domain_filter' must be a non-empty list of strings")
            if not all(isinstance(item, str) and item.strip() for item in domain_filter):
                raise CommandValidationError("'domain_filter' must contain only non-empty strings")

        freshness = args.get("freshness")
        if freshness is not None:
            if not isinstance(freshness, str):
                raise CommandValidationError("'freshness' must be a string")
            if freshness not in {"any", "day", "week", "month"}:
                raise CommandValidationError("'freshness' must be one of: any, day, week, month")

    elif action_type == "fetch_url":
        require_keys(args, {"url"})
        require_only_allowed_keys(args, {"url", "max_chars", "extract_mode"})
        require_str(args, "url")

        url = str(args.get("url", "")).strip()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise CommandValidationError("'url' must use http or https scheme")
        if not parsed.netloc:
            raise CommandValidationError("'url' must contain a domain")

        max_chars = args.get("max_chars")
        if max_chars is not None:
            if not isinstance(max_chars, int):
                raise CommandValidationError("'max_chars' must be an integer")
            if max_chars < 500 or max_chars > 50000:
                raise CommandValidationError("'max_chars' must be in range 500..50000")

        extract_mode = args.get("extract_mode")
        if extract_mode is not None:
            if not isinstance(extract_mode, str):
                raise CommandValidationError("'extract_mode' must be a string")
            if extract_mode not in {"text", "markdown"}:
                raise CommandValidationError("'extract_mode' must be one of: text, markdown")

    elif action_type == "delegate_task":
        require_keys(args, {"target_role", "task"})
        require_only_allowed_keys(args, {"target_role", "task", "commands"})
        require_str(args, "target_role")
        target_role = str(args["target_role"]).strip()
        if target_role not in {"coder", "devops", "chat"}:
            raise CommandValidationError(
                "'target_role' must be one of: coder, devops, chat"
            )
        require_str(args, "task")
        commands = args.get("commands")
        if commands is not None:
            if not isinstance(commands, list):
                raise CommandValidationError("'commands' must be a list of strings")
            if not all(isinstance(c, str) and c.strip() for c in commands):
                raise CommandValidationError(
                    "'commands' must contain only non-empty strings"
                )

    elif action_type in {"offer_plan", "cancel_plan"}:
        require_keys(args, {"reason"})
        require_only_allowed_keys(args, {"reason"})
        require_str(args, "reason")

    elif action_type == "offer_best_of":
        require_keys(args, {"reason"})
        require_only_allowed_keys(args, {"reason", "count"})
        require_str(args, "reason")
        count = args.get("count")
        if count is not None and (
            type(count) is not int or not MIN_BESTOF_ATTEMPTS <= count <= MAX_BESTOF_ATTEMPTS
        ):
            raise CommandValidationError(
                f"'count' must be a whole number of attempts from {MIN_BESTOF_ATTEMPTS} to {MAX_BESTOF_ATTEMPTS}"
            )

    elif action_type in {"propose_plan", "edit_plan"}:
        require_keys(args, {"plan"})
        require_only_allowed_keys(args, {"plan"})
        require_str(args, "plan")

    elif action_type == "end_session":
        _validate_end_session(args)

    elif action_type == "generate_image":
        require_keys(args, {"prompt", "path"})
        require_only_allowed_keys(args, {"prompt", "path", "high_quality", "animated", "frames", "frame_ms"})
        require_str(args, "prompt")
        require_str(args, "path")
        for flag in ("high_quality", "animated"):
            if not isinstance(args.get(flag, False), bool):
                raise CommandValidationError(f"'{flag}' must be a boolean")
        for number in ("frames", "frame_ms"):
            value = args.get(number, 1)
            if isinstance(value, bool) or not isinstance(value, int):
                raise CommandValidationError(f"'{number}' must be an integer")

    elif action_type == "skills":
        _validate_skills(args)

    elif action_type == "memory":
        _validate_memory(args)

    elif action_type == "sessions":
        _validate_sessions(args)

    elif action_type == "helper":
        _validate_helper(args)

    elif action_type == "ask_user":
        require_keys(args, {"question"})
        require_only_allowed_keys(args, {"question", "options", "allow_text"})
        require_str(args, "question")
        _optional_question_options(args)
        if not isinstance(args.get("allow_text", False), bool):
            raise CommandValidationError("'allow_text' must be a boolean")

    elif action_type == "wait":
        require_keys(args, {"seconds", "reason"})
        require_only_allowed_keys(args, {"seconds", "reason"})
        require_str(args, "reason")
        _require_number(args, "seconds", 1, MAX_WAIT_SECONDS)

    elif action_type == "schedule":
        _validate_schedule(args)

    elif action_type == "feedback":
        require_keys(args, {"title", "body"})
        require_only_allowed_keys(args, {"title", "body"})
        require_str(args, "title")
        require_str(args, "body")
        if not_english(args["title"]) or not_english(args["body"]):
            raise CommandValidationError(
                "Write the report in English: it goes to a public tracker, whatever language the person speaks. "
                "Quote non-English error text inside a code block."
            )
        if len(args["title"]) > FEEDBACK_MAX_TITLE:
            raise CommandValidationError(f"'title' is {len(args['title'])} characters; at most {FEEDBACK_MAX_TITLE}")
        if len(args["body"]) > FEEDBACK_MAX_BODY:
            raise CommandValidationError(f"'body' is {len(args['body'])} characters; at most {FEEDBACK_MAX_BODY}")

    elif action_type == "tasks":
        _validate_tasks(args)

    elif action_type == "executor":
        _validate_executor(args)

    elif action_type == "verdict":
        _validate_verdict(args)

    elif action_type == SKILL_CALL:
        require_keys(args, {"skill", "tool"})
        require_only_allowed_keys(args, {"skill", "tool", "arguments"})
        if not isinstance(args.get("arguments", {}), dict):
            raise CommandValidationError("'arguments' must be an object")


def _validate_tasks(args: dict[str, Any]) -> None:
    require_keys(args, {"items"})
    require_only_allowed_keys(args, {"items"})
    items = args["items"]
    if not isinstance(items, list) or len(items) < 2:
        raise CommandValidationError("'items' must be a list of at least 2 tasks; a single piece of work needs no list")
    for item in items:
        if not isinstance(item, dict):
            raise CommandValidationError("each item must be an object with 'title' and 'status'")
        require_keys(item, {"title", "status"})
        require_only_allowed_keys(item, {"title", "status", "doing"})
        require_str(item, "title")
        if "doing" in item:
            require_str(item, "doing")
            item["doing"] = " ".join(item["doing"].split())
        if item["status"] not in _TASK_STATUSES:
            raise CommandValidationError(f"'status' must be one of: {', '.join(_TASK_STATUSES)}")
        # One row of a panel, and one line of the prompt.
        item["title"] = " ".join(item["title"].split())


def _require_op(args: dict[str, Any], ops: tuple[str, ...]) -> str:
    op = args.get("op")
    if op not in ops:
        raise CommandValidationError(f"'op' must be one of: {', '.join(ops)}")
    return op


def _require_number(args: dict[str, Any], key: str, low: float, high: float) -> None:
    value = args.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise CommandValidationError(f"'{key}' must be a number in {low}..{high}")


def _validate_schedule(args: dict[str, Any]) -> None:
    op = _require_op(args, _SCHEDULE_OPS)
    timing = {"at", "time", "weekdays", "every_days", "every_minutes"}
    if op == "list":
        require_only_allowed_keys(args, {"op"})
        return
    if op in ("cancel", "pause", "resume"):
        require_keys(args, {"id"})
        require_only_allowed_keys(args, {"op", "id"})
        require_str(args, "id")
        return
    if op == "add":
        require_keys(args, {"task"})
        require_only_allowed_keys(args, {"op", "task", *timing})
    else:
        require_keys(args, {"id"})
        require_only_allowed_keys(args, {"op", "id", "task", *timing})
        require_str(args, "id")
    require_optional_str(args, "task")
    if op == "add":
        require_str(args, "task")
    require_optional_str(args, "at")
    require_optional_str(args, "time")
    _optional_int(args, "every_days", 1, 365)
    _optional_int(args, "every_minutes", 5, 7 * 24 * 60)
    weekdays = args.get("weekdays")
    if weekdays is not None and (not isinstance(weekdays, list) or not weekdays or not all(day in WEEKDAYS for day in weekdays)):
        raise CommandValidationError(f"'weekdays' must be a non-empty list of: {', '.join(WEEKDAYS)}")
    if op == "add" and not any(key in args for key in ("at", "time", "every_minutes")):
        raise CommandValidationError("a schedule needs 'at' (one time) or 'time' / 'every_minutes' (recurring)")


def _optional_int(args: dict[str, Any], key: str, low: int, high: int) -> None:
    value = args.get(key)
    if value is None:
        return
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise CommandValidationError(f"'{key}' must be an integer in {low}..{high}")


def _optional_question_options(args: dict[str, Any]) -> None:
    """Each option is a label, or ``{"label", "description"}``."""
    options = args.get("options")
    if options is None:
        return
    if not isinstance(options, list) or len(options) > 8:
        raise CommandValidationError("'options' must be a list of at most 8 options")
    for option in options:
        if isinstance(option, dict):
            require_only_allowed_keys(option, {"label", "description"})
            require_str(option, "label")
            if not isinstance(option.get("description", ""), str):
                raise CommandValidationError("an option's 'description' must be a string")
        elif not isinstance(option, str) or not option.strip():
            raise CommandValidationError("an option must be a non-empty string or {label, description}")


def _optional_str_list(args: dict[str, Any], key: str, limit: int) -> None:
    value = args.get(key)
    if value is None:
        return
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(item, str) and item.strip() for item in value):
        raise CommandValidationError(f"'{key}' must be a list of at most {limit} non-empty strings")


# On Windows a backslash separates path parts (C:\Users\me), so it cannot also be sh's escape:
# as one, every backslash of a path would vanish. Quotes still group an argument with spaces.
_SHELL_ESCAPE = "" if os.name == "nt" else "\\"


def _command_argv(value: Any) -> list[str]:
    """Turn a command line the model writes as one string into argv.

    A line of commands joined with | && || ; is split into words, operators as
    tokens of their own ("a&&b" -> "a", "&&", "b"), and no shell reads it raw. "#" is
    not a comment there: a URL fragment or a commit message must survive. A line
    with any other shell syntax stays whole, as ``[shell, "-c", line]``: the
    terminal reads every command in it and always asks (sandbox/terminal_script.py).
    An argv list (an older session, a caller inside the core) passes through unchanged.
    """
    if isinstance(value, list):
        return value
    if not isinstance(value, str):
        raise CommandValidationError("'command' must be a command line string")
    # Imported here: only a command needs it, and every frontend's start loads this module.
    from kernel.sandbox.sandbox import running_in_container
    from kernel.sandbox.script_shells import is_script_line, script_shell

    shell = script_shell()
    if shell is not None and is_script_line(value, shell):
        return shell.argv(value.strip())
    lexer = shlex.shlex(value, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = _SHELL_ESCAPE
    try:
        argv = list(lexer)
    except ValueError as error:
        raise CommandValidationError(f"'command' could not be split into arguments: {error}") from error
    if len(argv) == 3 and argv[0] in SCRIPT_SHELLS and argv[1] == "-lc" and not running_in_container():
        # A login shell only adds the person's startup files, which no script runs with. A container's belong to its task.
        argv[1] = "-c"
    return argv


def _validate_skills(args: dict[str, Any]) -> None:
    op = _require_op(args, _SKILL_OPS)
    if op != "list":
        # A provider that forces every schema field to be filled writes a number here; it means nothing outside list.
        args.pop("page", None)
    if op == "list":
        require_only_allowed_keys(args, {"op", "query", "page"})
        require_optional_str(args, "query")
        _optional_int(args, "page", 1, 100)
    elif op in ("attach", "detach"):
        require_keys(args, {"skill"})
        require_only_allowed_keys(args, {"op", "skill"})
        require_str(args, "skill")
    elif op == "read":
        require_keys(args, {"skill", "reference"})
        require_only_allowed_keys(args, {"op", "skill", "reference"})
        require_str(args, "skill")
        require_str(args, "reference")
    elif op == "scaffold":
        require_keys(args, {"skill"})
        require_only_allowed_keys(args, {"op", "skill", "path", "summary"})
        require_str(args, "skill")
        require_optional_str(args, "path")
        require_optional_str(args, "summary")
    elif op in ("check", "install"):
        require_keys(args, {"path"})
        require_only_allowed_keys(args, {"op", "path"})
        require_str(args, "path")
    else:
        require_only_allowed_keys(args, {"op"})


def _validate_memory(args: dict[str, Any]) -> None:
    op = _require_op(args, _MEMORY_OPS)
    if op == "search":
        require_only_allowed_keys(args, {"op", "query", "kinds", "include_inactive", "limit"})
        require_optional_str(args, "query")
        _optional_choices(args, "kinds", MEMORY_KINDS)
        _optional_bool(args, "include_inactive")
        _optional_int(args, "limit", 1, 50)
    elif op == "remember":
        _validate_memory_remember(args)
    elif op == "update":
        require_keys(args, {"id", "expected_version", "reason"})
        require_only_allowed_keys(args, {"op", "id", "expected_version", "reason", "content", "topic", "files",
                                         "status"})
        require_str(args, "id")
        require_str(args, "reason")
        _optional_int(args, "expected_version", 1, 10**9)
        for key in ("content", "topic"):
            require_optional_str(args, key)
        _optional_str_list(args, "files", limit=20)
        if args.get("status") not in (None, "active", "stale"):
            raise CommandValidationError("'status' must be active or stale; link records to supersede or contradict")
    elif op == "link":
        require_keys(args, {"source_id", "target_id", "relation"})
        require_only_allowed_keys(args, {"op", "source_id", "target_id", "relation", "reason"})
        require_str(args, "source_id")
        require_str(args, "target_id")
        if args.get("relation") not in MEMORY_RELATIONS:
            raise CommandValidationError(f"'relation' must be one of: {', '.join(MEMORY_RELATIONS)}")
        require_optional_str(args, "reason")
    else:
        require_keys(args, {"id"})
        require_only_allowed_keys(args, {"op", "id"})
        require_str(args, "id")


def _validate_memory_remember(args: dict[str, Any]) -> None:
    require_keys(args, {"content"})
    require_only_allowed_keys(args, {"op", "content", "kind", "basis", "scope", "topic", "files", "sources"})
    require_str(args, "content")
    if args.get("kind", "project_fact") not in MEMORY_KINDS:
        raise CommandValidationError(f"'kind' must be one of: {', '.join(MEMORY_KINDS)}")
    if args.get("basis", "inferred") not in _MEMORY_BASES:
        raise CommandValidationError(f"'basis' must be one of: {', '.join(_MEMORY_BASES)}")
    if args.get("scope", "workspace") not in ("workspace", "user"):
        raise CommandValidationError("'scope' must be workspace or user")
    require_optional_str(args, "topic")
    _optional_str_list(args, "files", limit=20)
    sources = args.get("sources")
    if sources is None:
        return
    if not isinstance(sources, list) or len(sources) > 10:
        raise CommandValidationError("'sources' must be a list of at most 10 {session, seq} objects")
    for source in sources:
        valid = (isinstance(source, dict) and set(source) == {"session", "seq"}
                 and isinstance(source["session"], str) and source["session"].strip()
                 and isinstance(source["seq"], int) and not isinstance(source["seq"], bool) and source["seq"] >= 1)
        if not valid:
            raise CommandValidationError("each source is {\"session\": <name>, \"seq\": <event number>} "
                                         "from a sessions search or read")


def _optional_choices(args: dict[str, Any], key: str, choices: tuple[str, ...]) -> None:
    value = args.get(key)
    if value is None:
        return
    if not isinstance(value, list) or not value or not all(item in choices for item in value):
        raise CommandValidationError(f"'{key}' must be a non-empty list of: {', '.join(choices)}")


def _optional_bool(args: dict[str, Any], key: str) -> None:
    if args.get(key) is not None and not isinstance(args[key], bool):
        raise CommandValidationError(f"'{key}' must be true or false")


def _validate_sessions(args: dict[str, Any]) -> None:
    op = _require_op(args, _SESSION_OPS)
    if op in {"list", "active"}:
        require_only_allowed_keys(args, {"op", "limit"})
        _optional_int(args, "limit", 1, 200)
    elif op == "notify":
        require_keys(args, {"session", "text"})
        require_only_allowed_keys(args, {"op", "session", "text"})
        require_str(args, "session")
        require_str(args, "text")
        if len(args["text"]) > 300:
            raise CommandValidationError("'text' must be at most 300 characters")
    elif op == "search":
        require_keys(args, {"query"})
        require_only_allowed_keys(args, {"op", "query", "limit"})
        require_str(args, "query")
        _optional_int(args, "limit", 1, 100)
    else:
        require_keys(args, {"session"})
        require_only_allowed_keys(args, {"op", "session", "before", "limit"})
        require_str(args, "session")
        _optional_int(args, "before", 1, 10**12)
        _optional_int(args, "limit", 1, 200)


def _validate_helper(args: dict[str, Any]) -> None:
    op = _require_op(args, _HELPER_OPS)
    allowed = {
        "start": {"op", "task", "role", "context", "attachments"},
        "message": {"op", "agent_id", "text"},
        "update": {"op", "agent_id", "task"},
        "status": {"op", "agent_id"},
        "wait": {"op", "agent_id", "timeout"},
        "inspect": {"op", "agent_id", "cursor", "limit"},
        "result": {"op", "agent_id"},
        "stop": {"op", "agent_id"},
    }[op]
    require_only_allowed_keys(args, allowed)
    if op == "start":
        require_keys(args, {"task"})
        require_str(args, "task")
        if args.get("role") not in (None, *_HELPER_ROLES):
            raise CommandValidationError(f"'role' must be one of: {', '.join(_HELPER_ROLES)}")
        require_optional_str(args, "context")
        _optional_str_list(args, "attachments", limit=8)
        return
    if op != "status":
        require_keys(args, {"agent_id"})
    require_optional_str(args, "agent_id")
    if op == "message":
        require_keys(args, {"text"})
        require_str(args, "text")
    if op == "update":
        require_keys(args, {"task"})
        require_str(args, "task")
    if op == "wait":
        timeout = args.get("timeout")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))):
            raise CommandValidationError("'timeout' must be a number of seconds")
        if timeout is not None:
            args["timeout"] = min(max(float(timeout), 0.0), 600.0)
    _optional_int(args, "cursor", 0, 10**9)
    _optional_int(args, "limit", 1, 100)


_EXECUTOR_KEYS = {
    "status": {"op"},
    "wait": {"op", "executor_id", "timeout"},
    "inspect": {"op", "executor_id", "cursor", "limit"},
    "message": {"op", "executor_id", "text"},
    "start": {"op", "executor_id", "instruction"},
    "diff": {"op", "executor_id", "path"},
    "check": {"op", "executor_id", "command"},
    "set_check": {"op", "command"},
    "eliminate": {"op", "executor_id", "reason"},
}
_EXECUTOR_REQUIRED = {
    "wait": set(), "inspect": {"executor_id"}, "message": {"executor_id", "text"},
    "start": {"executor_id", "instruction"}, "diff": {"executor_id"}, "check": {"executor_id"},
    "set_check": {"command"}, "eliminate": {"executor_id", "reason"}, "status": set(),
}


def _validate_executor(args: dict[str, Any]) -> None:
    op = _require_op(args, EXECUTOR_OPS)
    require_only_allowed_keys(args, _EXECUTOR_KEYS[op])
    require_keys(args, _EXECUTOR_REQUIRED[op])
    for key in ("executor_id", "text", "instruction", "reason"):
        if key in args:
            require_str(args, key)
    require_optional_str(args, "path")
    if "command" in args:
        args["command"] = _command_argv(args["command"])
        _optional_str_list(args, "command", limit=64)
        if not args["command"]:
            raise CommandValidationError("'command' must not be empty")
    timeout = args.get("timeout")
    if timeout is not None:
        _require_number(args, "timeout", 0, MAX_EXECUTOR_WAIT_SECONDS)
    _optional_int(args, "cursor", 0, 10**9)
    _optional_int(args, "limit", 1, 100)


def _validate_verdict(args: dict[str, Any]) -> None:
    require_keys(args, {"rows", "winner", "reason"})
    require_only_allowed_keys(args, {"rows", "winner", "reason"})
    # null is the honest answer when no executor solved the task; "" is read the same way.
    if args["winner"] is not None:
        require_str(args, "winner")
    require_str(args, "reason")
    rows = args["rows"]
    if not isinstance(rows, list) or not rows:
        raise CommandValidationError("'rows' must be a non-empty list: one row per executor")
    for row in rows:
        if not isinstance(row, dict):
            raise CommandValidationError("every row of 'rows' must be an object")
        require_keys(row, {"executor_id", "outcome"})
        require_only_allowed_keys(row, {"executor_id", "outcome", "note"})
        require_str(row, "executor_id")
        require_optional_str(row, "note")
        if row["outcome"] not in VERDICT_OUTCOMES:
            raise CommandValidationError(f"a row's 'outcome' must be one of: {', '.join(VERDICT_OUTCOMES)}")


_MESSAGE_ID_RE = re.compile(r"#?\s*([1-9][0-9]*)")


def _validate_end_session(args: dict[str, Any]) -> None:
    """Two forms: ``{message_id[, request]}`` flags a message, ``{confirm, reason}`` answers the review.

    A provider that makes the model fill every field sends both forms at once; which one counts depends
    on whether a review is open, which only the runtime knows (``end_session._run``). Each part present
    is checked on its own here.
    """
    if "message_id" not in args:
        require_keys(args, {"confirm", "reason"})
    require_only_allowed_keys(args, {"message_id", "request", "confirm", "reason"})
    if "message_id" in args:
        if "request" in args and args["request"] is not True:
            raise CommandValidationError("'request' must be true, or left out")
        value = args["message_id"]
        text = str(value).strip() if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
        match = _MESSAGE_ID_RE.fullmatch(text)
        if match is None:
            raise CommandValidationError("'message_id' must be the number of a message, e.g. 7")
        args["message_id"] = int(match.group(1))
    if "message_id" not in args:
        if not isinstance(args["confirm"], bool):
            raise CommandValidationError("'confirm' must be true or false")
        require_str(args, "reason")
        return
    # Beside a message_id the pair is an answer to the review only when it is a whole one; anything less
    # is filler and goes.
    answer_ok = isinstance(args.get("confirm"), bool) and isinstance(args.get("reason"), str) and args["reason"].strip()
    if not answer_ok:
        args.pop("confirm", None)
        args.pop("reason", None)


def _require_line_range(args: dict[str, Any]) -> None:
    for key in ("start_line", "end_line"):
        value = args.get(key)
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise CommandValidationError(f"'{key}' must be an integer >= 1")
    start, end = args.get("start_line"), args.get("end_line")
    if start is not None and end is not None and end < start:
        raise CommandValidationError("'end_line' must not be less than 'start_line'")


def require_keys(data: dict[str, Any], required: set[str]) -> None:
    missing = required - set(data.keys())
    if missing:
        raise CommandValidationError(
            f"Missing required fields: {', '.join(sorted(missing))}"
        )


_FILLER_WORDS = frozenset({"none", "null", "nil", "n/a"})


def is_filler(value: Any) -> bool:
    """What a provider that forces every schema field to be filled writes into the ones that do not apply.

    Besides null and "NONE" that is the neutral value of the type: false (never true: it asks for something), empty containers, 0 and 1
    (1 is the schema minimum of most counters). A real path or text is never filler.
    """
    if value is None or value is False:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return value.strip().lower() in ("", *_FILLER_WORDS)
    if isinstance(value, (int, float)):
        return value in (0, 1)
    return isinstance(value, (list, dict)) and not value


def require_only_allowed_keys(data: dict[str, Any], allowed: set[str]) -> None:
    # Filler in a field the operation does not take is not the model's mistake: leave it out. The same
    # text in a field it does take (write_file content) is a value, and the per-field checks judge it.
    extra = {key for key in data if key not in allowed}
    for key in [key for key in extra if is_filler(data[key])]:
        del data[key]
        extra.discard(key)
    if extra:
        # Name the accepted fields: a model that only hears "extra" repeats the same call.
        accepted = ", ".join(sorted(allowed)) or "none"
        raise CommandValidationError(
            f"Extra fields: {', '.join(sorted(extra))}. This call accepts only: {accepted}. "
            "Leave out fields it does not take."
        )


def require_str(data: dict[str, Any], key: str) -> None:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CommandValidationError(f"'{key}' must be a non-empty string")


def require_text(data: dict[str, Any], key: str) -> None:
    value = data.get(key)
    if not isinstance(value, str):
        raise CommandValidationError(f"'{key}' must be a string")


def require_optional_str(data: dict[str, Any], key: str) -> None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise CommandValidationError(f"'{key}' must be a string")


def _json_candidates(text: str) -> Iterable[str]:
    stripped = text.strip()
    if stripped:
        yield stripped

    fenced = FENCE_RE.fullmatch(stripped)
    if fenced is not None:
        cleaned = fenced.group(1).strip()
        if cleaned:
            yield cleaned

    for fenced_match in FENCE_RE.finditer(text):
        cleaned = fenced_match.group(1).strip()
        if cleaned:
            yield cleaned


def _sanitized_candidates(text: str) -> Iterable[str]:
    replacements = {
        "\u201c": '"',
        "\u201d": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u00a0": " ",
    }

    cleaned = text.strip()
    for src, dst in replacements.items():
        cleaned = cleaned.replace(src, dst)

    yield cleaned
    yield re.sub(r",(\s*[}\]])", r"\1", cleaned)


_JSON_NOT_FOUND = object()


def _extract_embedded_json_object(decoder: json.JSONDecoder, text: str) -> Any:
    for index, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            parsed, _end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return _JSON_NOT_FOUND


# --- v2 response: free text plus <tool_call>{json}</tool_call> blocks --------

_OPEN_TAG_RE = re.compile(r"<\s*tool_call\s*>", re.IGNORECASE)
_CLOSE_TAG_RE = re.compile(r"<\s*/\s*tool_call\s*>", re.IGNORECASE)
# A model that wraps its tags in a markdown fence leaves the opening fence line
# in the text before them; only a fence touching a tag is removed, so a code
# block in the narration itself survives.
_FENCE_BEFORE_TAG_RE = re.compile(r"```[\w+-]*[ \t]*$")
_NAME_KEYS = ("name", "tool", "type")
_ARGUMENT_KEYS = ("arguments", "args", "parameters", "input")
_CALL_SHAPE = '{"name": "<tool>", "arguments": {...}}'


_LEADING_FENCE_RE = re.compile(r"^```[\w+-]*[ \t]*\n?")
_OPEN_TAG_LITERAL = "<tool_call"


def speakable_prefix(text: str) -> str:
    """The words for the person in a response that is still arriving.

    Ends before the first ``<tool_call>`` (and before a partial one at the end
    of the text, which the next chunk may complete). A response that opens with
    a JSON object is the JSON protocol: it carries no words, so nothing of it
    is shown.
    """
    body = _LEADING_FENCE_RE.sub("", text.lstrip(), count=1)
    if body.startswith("{"):
        return ""
    tag = _OPEN_TAG_RE.search(text)
    if tag is not None:
        return _FENCE_BEFORE_TAG_RE.sub("", text[: tag.start()].rstrip(), count=1).strip()
    for size in range(len(_OPEN_TAG_LITERAL), 0, -1):
        if text.endswith(_OPEN_TAG_LITERAL[:size]):
            return text[: len(text) - size].strip()
    return text.lstrip()


def parse_model_response(text: str) -> ModelResponse:
    """Split a text-mode response into the words for the person and its calls.

    Never raises: a call that cannot be read becomes a call carrying an error,
    so one broken block costs only itself.
    """
    if not _OPEN_TAG_RE.search(text):
        return _whole_object_response(text) or ModelResponse(text=text.strip(), calls=[])
    calls: list[ToolCallRequest] = []
    # Only the words before the first call are kept: whatever follows describes
    # a result the model has not been given, so it is a prediction ("done!").
    opening = text[: _OPEN_TAG_RE.search(text).start()]
    for _start, body, _end, _closed in _tagged_bodies(text):
        calls.append(_read_tagged_call(body, len(calls) + 1))
    return ModelResponse(text=_FENCE_BEFORE_TAG_RE.sub("", opening.rstrip(), count=1).strip(), calls=calls)


def _tagged_bodies(text: str) -> Iterable[tuple[int, str, int, bool]]:
    """(tag start, body, end, closed) per <tool_call>; an unclosed body runs to the next tag."""
    opens = list(_OPEN_TAG_RE.finditer(text))
    for index, match in enumerate(opens):
        limit = opens[index + 1].start() if index + 1 < len(opens) else len(text)
        close = _CLOSE_TAG_RE.search(text, match.end(), limit)
        if close is not None:
            yield match.start(), text[match.end():close.start()], close.end(), True
        else:
            yield match.start(), text[match.end():limit], limit, False


def _read_tagged_call(body: str, number: int) -> ToolCallRequest:
    """The call in one tag body."""
    stripped = _strip_inner_fence(body.strip())
    start = stripped.find("{")
    if start < 0:
        return _broken_call(number, f"no JSON object inside the tag; write {_CALL_SHAPE}", stripped)
    decoded = _decode_object(stripped[start:])
    if decoded is None:
        expanded = _expand_triple_quotes(stripped[start:])
        decoded = _decode_object(expanded) if expanded is not None else None
    if decoded is None:
        return _broken_call(number, f"invalid JSON; write {_CALL_SHAPE}", stripped)
    return _call_from_object(decoded[0], number)


# A raw string ends at the """ that a JSON object would go on from: the next key or the closing brace.
# A """ inside the text (a Python docstring, a call like f("""x""", 1)) is followed by neither.
_TRIPLE_QUOTE_END_RE = re.compile(r'"""(?=\s*(?:,\s*"[^"\n]*"\s*:|\}))')


def _expand_triple_quotes(text: str) -> str | None:
    """The call with each \"\"\"raw text\"\"\" value rewritten as a JSON string.

    File contents written raw spare the model escaping every newline, quote and
    backslash. Nothing inside is an escape: the text is taken as written, minus
    one newline right after the opening quotes, so the content can start on its
    own line. None when there is no such value or one never closes.
    """
    parts: list[str] = []
    index = 0
    changed = False
    while index < len(text):
        if text.startswith('"""', index):
            close = _TRIPLE_QUOTE_END_RE.search(text, index + 3)
            if close is None:
                return None
            raw = text[index + 3:close.start()]
            raw = raw[2:] if raw.startswith("\r\n") else raw[1:] if raw.startswith("\n") else raw
            parts.append(json.dumps(raw, ensure_ascii=False))
            index = close.end()
            changed = True
        elif text[index] == '"':
            end = _json_string_end(text, index)
            if end is None:
                return None
            parts.append(text[index:end])
            index = end
        else:
            parts.append(text[index])
            index += 1
    return "".join(parts) if changed else None


def _json_string_end(text: str, start: int) -> int | None:
    """The index just past the ordinary JSON string opening at ``start``."""
    index = start + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index + 1
        index += 1
    return None


def _strip_inner_fence(body: str) -> str:
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else body[3:]
    if body.rstrip().endswith("```"):
        body = body.rstrip()[:-3]
    return body.strip()


def _decode_object(text: str) -> tuple[Any, int | None] | None:
    """The first JSON value in ``text`` and where it ended in the raw text.

    The end is None when only a repaired copy (smart quotes, trailing commas)
    parsed, since its offsets no longer match the raw text.
    """
    decoder = json.JSONDecoder()
    try:
        value, end = decoder.raw_decode(text)
        return value, end
    except json.JSONDecodeError:
        pass
    for sanitized in _sanitized_candidates(text):
        try:
            value, _end = decoder.raw_decode(sanitized)
        except json.JSONDecodeError:
            continue
        return value, None
    return None


def _call_from_object(value: Any, number: int) -> ToolCallRequest:
    if not isinstance(value, dict):
        return _broken_call(number, f"a call must be a JSON object: {_CALL_SHAPE}")
    function = value.get("function")
    if isinstance(function, dict):
        value = {**value, **function}
    name = next((value[key] for key in _NAME_KEYS if isinstance(value.get(key), str) and value[key].strip()), "")
    if not name or name == "function":
        return _broken_call(number, f"the call has no tool name: {_CALL_SHAPE}")
    arguments: Any = next((value[key] for key in _ARGUMENT_KEYS if key in value), None)
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError as error:
            return _broken_call(number, f"arguments of {name} are not valid JSON ({error})", name=name)
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _broken_call(number, f"arguments of {name} must be a JSON object", name=name)
    return ToolCallRequest(call_id=_new_call_id(), name=name.strip(), arguments=arguments)


def _broken_call(number: int, reason: str, raw: str = "", *, name: str = "") -> ToolCallRequest:
    if not name and raw:
        match = re.search(r'"(?:name|tool)"\s*:\s*"([A-Za-z_]+)"', raw)
        name = match.group(1) if match else ""
    return ToolCallRequest(
        call_id=_new_call_id(),
        name=name,
        arguments=None,
        error=f"Tool call {number} was not run: {reason}.",
    )


def _new_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:12]}"


def _whole_object_response(text: str) -> ModelResponse | None:
    """A response that is nothing but one JSON object of a call-like shape.

    The pre-v2 contract ({"actions": [...]}) from a model prompted with a cached
    older schema, or a bare call object without its tags. Only a response that
    is the object and nothing else qualifies: a JSON example inside an answer
    must never run.
    """
    stripped = text.strip()
    candidates = [stripped]
    fenced = FENCE_RE.fullmatch(stripped)
    if fenced is not None:
        candidates.append(fenced.group(1).strip())
    for candidate in candidates:
        for sanitized in _sanitized_candidates(candidate):
            try:
                value = json.loads(sanitized)
            except json.JSONDecodeError:
                continue
            return _response_from_object(value)
    return None


def _response_from_object(value: Any) -> ModelResponse | None:
    if not isinstance(value, dict):
        return None
    if "actions" in value or "action" in value:
        items = value.get("actions") if "actions" in value else [value.get("action")]
        if not isinstance(items, list):
            items = [items]
        words = value.get("user_message")
        text = words.strip() if isinstance(words, str) else ""
        # In that contract final_answer was how a turn ended; today a response's text ends it.
        answer = next((item for item in items if isinstance(item, dict) and item.get("type") == "final_answer"), None)
        if answer is not None:
            items = [item for item in items if item is not answer]
            message = (answer.get("args") or {}).get("message")
            text = message.strip() if isinstance(message, str) and not items else text
        calls = [_call_from_object(item, number) for number, item in enumerate(items, start=1)]
        return ModelResponse(text=text, calls=calls)
    if isinstance(value.get("name"), str) and any(key in value for key in _ARGUMENT_KEYS):
        return ModelResponse(text="", calls=[_call_from_object(value, 1)])
    return None
