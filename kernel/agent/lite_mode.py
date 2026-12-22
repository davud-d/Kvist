# -*- coding: utf-8 -*-
"""Lite mode (``KVIST_LITE=1``): the whole request in about 2000 tokens, for small local models.

The ordinary request is close to 40,000 tokens: principles, a voice, thirty-odd tools. A small
model cannot use most of that, and a local one spends minutes reading it. Here it gets plain
instructions, ten tools that say when to use them, and the task. Only what the model is told
changes: the sandbox, the approvals and the checks of every call are the ordinary ones.
"""
from __future__ import annotations

import json
from typing import Any

from kernel.agent.agent_state import PLAN_PLANNING
from kernel.agent.native_tools import tool_definition, tools_for_role
from kernel.protocol.protocol import ToolCallRequest

ENV = "KVIST_LITE"
STARTUP_WARNING = (
    "Lite mode (KVIST_LITE=1): a short prompt and ten basic tools for small local models. "
    "Skills, memory, helpers and plans are off."
)
# Says what to do, step by step: a 1.5B model gave the ordinary note back to the person as its answer.
FAILED_CALL_NOTE = (
    "The tool returned an error. Read the error in the tool result. If you can fix the cause, call a tool again "
    "in a different way. If you cannot, tell the user what did not work."
)
# Chat has no tools and the reviewer of a best-of run has its own; both keep their prompts.
_ROLES = frozenset({"universal", "coder", "devops", "reader"})


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _number(description: str) -> dict[str, Any]:
    return {"type": "integer", "minimum": 1, "description": description}


_FILE = _text("File path, for example src/app.py")

# name: (when to use it, arguments, required arguments). Every argument is one the parser accepts.
_TOOLS: dict[str, tuple[str, dict[str, Any], tuple[str, ...]]] = {
    "read_file": (
        "Read a file. Use it before you change a file.",
        {"path": _FILE, "start_line": _number("First line, only for a long file"),
         "end_line": _number("Last line, only for a long file")},
        ("path",),
    ),
    "write_file": (
        "Create a new file, or replace a whole file. Give the full text of the file.",
        {"path": _FILE, "content": _text("The full text of the file")},
        ("path", "content"),
    ),
    "replace_in_file": (
        "Change a part of a file. Use it for small changes. Read the file first.",
        {"path": _FILE, "old_text": _text("The old text, copied exactly from the file, with its spaces"),
         "new_text": _text("The new text to put in its place")},
        ("path", "old_text", "new_text"),
    ),
    "delete_file": (
        "Delete a file or a folder. Use it only when the user asked to delete it.",
        {"path": _FILE},
        ("path",),
    ),
    "list_dir": (
        "Show the files in a folder. Use it when you do not know which files exist.",
        {"path": _text("Folder path. Use . for the workspace")},
        ("path",),
    ),
    "find_files": (
        "Find files by name.",
        {"pattern": _text("Name pattern, for example **/*.py")},
        ("pattern",),
    ),
    "search_code": (
        "Find a text inside all files. Use it to find where something is written.",
        {"query": _text("The exact text to find")},
        ("query",),
    ),
    "run_shell": (
        "Run one command and get its output. Use it to run programs and tests. "
        "Do not use > or < or $(). Do not start programs that never stop, like servers.",
        {"command": _text("The command, for example python app.py"),
         "purpose": _text("Why you run it, a few words for the user"),
         "network": {"type": "boolean", "description": "true only if the command needs the internet, like pip install"}},
        ("command", "purpose"),
    ),
    "web_search": (
        "Search the internet. Use it when you need fresh facts you do not know.",
        {"query": _text("What to search for")},
        ("query",),
    ),
    "fetch_url": (
        "Read one web page.",
        {"url": _text("Full address, starts with https://")},
        ("url",),
    ),
}

_TEXT_FORMAT = """# How to call a tool

Write one block like this. Inside it is one JSON object with "name" and "arguments":

<tool_call>{"name": "read_file", "arguments": {"path": "src/app.py"}}</tool_call>

Long text, like a whole file, goes between three quotes, as it is:

<tool_call>{"name": "write_file", "arguments": {"path": "hello.py", "content": \"\"\"
print("hello")
\"\"\"}}</tool_call>

# Tools

"""


def applies(agent: Any, role: str) -> bool:
    # Lightweight agents in tests and tools carry only part of a config.
    return bool(getattr(agent.config, "lite_mode", False)) and role in _ROLES


def tool_definitions(agent: Any, role: str) -> list[dict[str, Any]]:
    """The lite tools this role may use, in the provider's tool format."""
    from kernel.agent.system_prompt import _load_role_prompt

    allowed = {tool["function"]["name"] for tool in tools_for_role(_load_role_prompt(role))}
    tools = [_definition(name) for name in _TOOLS if name in allowed]
    if agent._state.plan_phase == PLAN_PLANNING:
        # A session resumed in the middle of planning can only end its turn with this call.
        tools.append(tool_definition("propose_plan"))
    return tools


def _definition(name: str) -> dict[str, Any]:
    summary, properties, required = _TOOLS[name]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": summary,
            "parameters": {"type": "object", "properties": properties, "required": list(required)},
        },
    }


def system_prompt(agent: Any, role: str, *, native_tools: bool) -> str:
    from kernel.agent.system_prompt import _PROMPT_DIR
    from kernel.context.system_context import short_workspace_instructions
    from kernel.session.agent_logging import session_root

    parts = [(_PROMPT_DIR / "lite_prompt.txt").read_text(encoding="utf-8").strip()]
    if agent._state.response_language == "ru":
        # Shown to every request, a Russian example pulls English answers into Russian.
        parts[0] += "\n- О себе пиши в женском роде: «я сделала», «я проверила»."
    if not native_tools:
        parts.append(_TEXT_FORMAT + "\n".join(_text_line(tool) for tool in tool_definitions(agent, role)))
    project = short_workspace_instructions(session_root(agent))
    if project:
        parts.append(project)
    return "\n\n".join(parts)


def _text_line(tool: dict[str, Any]) -> str:
    """One tool for the text protocol: ``- name {arguments}: when to use it``."""
    function = tool["function"]
    parameters = function["parameters"]
    arguments = {
        name: spec.get("description", spec["type"]) + ("" if name in parameters["required"] else " (optional)")
        for name, spec in parameters["properties"].items()
    }
    return f"- {function['name']} {json.dumps(arguments, ensure_ascii=False)}: {function['description']}"


def runtime_prompt(agent: Any, user_goal: str, *, include_history: bool) -> str:
    """The first message of a turn: where the model is, what came before, then the task.

    The headers are the ones ``agent_context.SECTION_PRIORITIES`` trims by. The task comes last:
    a small model follows best what it read last.
    """
    from kernel.agent.agent_context import _plan_mode_block, render_session_history
    from kernel.context.system_context import current_time_context, workspace_entries_context

    state = agent._state
    task = f"user task:\n{user_goal}{state.mention_context}\n"
    if not include_history:
        return _plan_mode_block(state) + task
    parts = [
        "system environment:\n"
        f"- system: {state.system_os}\n"
        f"- files in the workspace: {workspace_entries_context(agent.executor.workspace)}\n"
        f"- time: {current_time_context()['current_time']}\n"
        f"- your language model: {state.selected_action_model or agent.config.fast_model}\n\n",
        render_session_history(getattr(agent, "_session_history", None), include_outputs=True, agent=agent),
        _plan_mode_block(state),
    ]
    # Filled only when a run that already worked opens a new conversation.
    if state.files_changed:
        parts.append(f"changed files: {', '.join(state.files_changed)}\n\n")
    if state.recent_result_details:
        details = "\n\n".join(state.recent_result_details[-agent.config.detailed_feedback_limit:])
        parts.append(f"detailed recent action data:\n{details}\n\n")
    if state.pending_instruction:
        parts.append(f"additional instruction:\n{state.pending_instruction}\n\n")
    return "".join(parts) + task


def complete_call(request: ToolCallRequest, language: str) -> ToolCallRequest:
    """A network command with the reason its approval question shows, which the lite schema does not ask for."""
    arguments = request.arguments
    if request.name != "run_shell" or not arguments or not arguments.get("network") or arguments.get("justification"):
        return request
    reason = arguments.get("purpose") or (
        "Команде нужен интернет." if language == "ru" else "The command needs the internet."
    )
    return ToolCallRequest(
        request.call_id, request.name, {**arguments, "justification": reason}, request.error, request.stage
    )
