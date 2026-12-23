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
    "the tool returned an error. read the error in the tool result. if you can fix the cause, call a tool again "
    "in a different way. if you cannot, tell the user what did not work."
)
# Beside the task, or a small model forgets the voice by the time it answers. For native tool calls only:
# on the text protocol the same note made a 4B model write its report at once, with nothing done (runs of
# Dec 2026). For the same reason the prompt has no sample phrases: it said them instead of working.
# The work is named before the words, or it answers "creating the file" and creates nothing.
_VOICE_NOTE = (
    "\n(call a tool if the task needs one. text for the user: small letters, a few short sentences, no lists.)\n"
)
# Chat has no tools and the reviewer of a best-of run has its own; both keep their prompts.
_ROLES = frozenset({"universal", "coder", "devops", "reader"})


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _number(description: str) -> dict[str, Any]:
    return {"type": "integer", "minimum": 1, "description": description}


_FILE = _text("file path, for example src/app.py")

# name: (when to use it, arguments, required arguments). Every argument is one the parser accepts.
_TOOLS: dict[str, tuple[str, dict[str, Any], tuple[str, ...]]] = {
    "read_file": (
        "read a file. use it before you change a file.",
        {"path": _FILE, "start_line": _number("first line, only for a long file"),
         "end_line": _number("last line, only for a long file")},
        ("path",),
    ),
    "write_file": (
        "create a new file, or replace a whole file. give the full text of the file.",
        {"path": _FILE, "content": _text("the full text of the file")},
        ("path", "content"),
    ),
    "replace_in_file": (
        "change a part of a file. use it for small changes. read the file first.",
        {"path": _FILE, "old_text": _text("the old text, copied exactly from the file, with its spaces"),
         "new_text": _text("the new text to put in its place")},
        ("path", "old_text", "new_text"),
    ),
    "delete_file": (
        "delete a file or a folder. use it only when the user asked to delete it.",
        {"path": _FILE},
        ("path",),
    ),
    "list_dir": (
        "show the files in a folder. use it when you do not know which files exist.",
        {"path": _text("folder path. use . for the workspace")},
        ("path",),
    ),
    "find_files": (
        "find files by name.",
        {"pattern": _text("name pattern, for example **/*.py")},
        ("pattern",),
    ),
    "search_code": (
        "find a text inside all files. use it to find where something is written.",
        {"query": _text("the exact text to find")},
        ("query",),
    ),
    "run_shell": (
        "run one command and get its output. use it to run programs and tests. "
        "write one plain command, not a script. do not start programs that never stop, like servers.",
        {"command": _text("the command, for example python app.py"),
         "purpose": _text("why you run it, a few words for the user"),
         "network": {"type": "boolean", "description": "true only if the command needs the internet, like pip install"}},
        ("command", "purpose"),
    ),
    "web_search": (
        "search the internet. use it when you need fresh facts you do not know.",
        {"query": _text("what to search for")},
        ("query",),
    ),
    "fetch_url": (
        "read one web page.",
        {"url": _text("full address, starts with https://")},
        ("url",),
    ),
}

_TEXT_FORMAT = """== how to call a tool ==

write one block like this. inside it is one json object with "name" and "arguments":

<tool_call>{"name": "read_file", "arguments": {"path": "src/app.py"}}</tool_call>

long text, like a whole file, goes between three quotes, as it is:

<tool_call>{"name": "write_file", "arguments": {"path": "hello.py", "content": \"\"\"
print("hello")
\"\"\"}}</tool_call>

== tools ==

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
    from kernel.agent.system_prompt import _PROMPT_DIR, localized_examples, tag_sections
    from kernel.context.system_context import short_workspace_instructions
    from kernel.session.agent_logging import session_root

    prompt = (_PROMPT_DIR / "lite_prompt.txt").read_text(encoding="utf-8").strip()
    parts = [tag_sections(localized_examples(prompt, agent._state.response_language))]
    if not native_tools:
        listed = "\n".join(_text_line(tool) for tool in tool_definitions(agent, role))
        parts.append(tag_sections(_TEXT_FORMAT + listed))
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

    The headers are the ones ``agent_context.SECTION_PRIORITIES`` trims by. The task and how to
    answer it come last: a small model follows best what it read last.
    """
    from kernel.agent.agent_context import _plan_mode_block, render_session_history
    from kernel.context.system_context import current_time_context, workspace_entries_context

    state = agent._state
    voice = _VOICE_NOTE if state.native_tools else ""
    task = f"user task:\n{user_goal}{state.mention_context}{state.attached}\n{voice}"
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


def unescaped_replacement(original: str, old_text: str, new_text: str) -> tuple[str, str] | None:
    """A replacement copied with the JSON escapes the file was shown with, as the file has it; None when unsure.

    File contents reach the model inside JSON, and a 4B model copied the backslashes too: twelve edits of one
    session failed on ``\\"kimi\\"`` where the file has ``"kimi"``. Both texts lose the escapes together, and only
    when the old one then stands in the file exactly once.
    """
    if '\\"' not in old_text or old_text in original:
        return None
    try:
        # strict=False: the line breaks themselves are usually real ones.
        old, new = (json.loads(f'"{text}"', strict=False) for text in (old_text, new_text))
    except json.JSONDecodeError:
        return None
    if original.count(old) != 1:
        return None
    # Only the quotes were escaped, yet the new text has other escapes: a line break or a "\\n" of the code?
    quotes_only = old_text.replace('\\"', '"') == old
    if quotes_only and new_text.replace('\\"', '"') != new:
        return None
    return old, new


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
