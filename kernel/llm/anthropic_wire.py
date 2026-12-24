# -*- coding: utf-8 -*-
"""OpenAI chat-completions shapes translated to Anthropic Messages shapes.

The agent speaks OpenAI (``tools``, assistant ``tool_calls``, ``role: tool``
results); the Anthropic adapter calls these helpers on the way out so the rest
of the kernel never sees the difference.
"""
from __future__ import annotations

import json
from typing import Any

from kernel.vision.vision import anthropic_content

# The key an assistant message carries its signed thinking blocks under:
# {"provider", "model", "blocks"}. Only this module's caller, an Anthropic
# request, ever reads it.
THINKING_KEY = "anthropic_thinking"
_THINKING_TYPES = ("thinking", "redacted_thinking")
# Where a kept block stood in its turn: 1 behind the words, 2 behind the first call, and so on; absent
# before everything. Kvist's own note, taken off before the block goes back.
PLACE_KEY = "kvist_place"


def tools_to_anthropic(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for tool in tools:
        function = tool["function"]
        entry: dict[str, Any] = {
            "name": function["name"],
            "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
        }
        if function.get("description"):
            entry["description"] = function["description"]
        converted.append(entry)
    return converted


def tool_choice_to_anthropic(choice: Any, *, thinking: bool) -> dict[str, Any] | None:
    """The OpenAI ``tool_choice`` as Anthropic's, or None to leave it to the default.

    Anthropic rejects a forced tool while extended thinking is on, so a forced
    choice degrades to ``auto`` there: the model may answer in prose, which the
    probe reads as "no native tools" rather than as a request error.
    """
    if not choice:
        return None
    if choice == "none":
        return {"type": "none"}
    if choice == "auto" or (thinking and choice != "none"):
        return {"type": "auto"}
    if choice == "required":
        return {"type": "any"}
    if isinstance(choice, dict) and choice.get("type") == "function":
        return {"type": "tool", "name": choice["function"]["name"]}
    return None


def _tool_input(arguments: Any) -> dict[str, Any]:
    """The decoded arguments of a recorded call.

    History keeps the model's raw argument text, including text that never
    parsed (the run answered it with an error). Anthropic wants an object, so
    an unparseable record is replayed as an empty one rather than failing the
    whole request.
    """
    if not arguments:
        return {}
    try:
        value = json.loads(arguments)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def reads_thinking_of(writer: str, reader: str) -> bool:
    """Whether a request to ``reader`` carries the thinking ``writer`` signed.

    Between Claude models it always does: the API itself drops, unbilled, a block the model cannot read,
    and only it knows which those are. Any other pair is refused, so there the writer must be the reader.
    """
    from kernel.llm.reasoning_effort import is_claude

    return writer == reader or (is_claude(writer) and is_claude(reader))


def signed_thinking(blocks: Any) -> list[dict[str, Any]]:
    """The thinking blocks of a reply as they must go back: text and signature, or the opaque data.

    The signature holds the whole thought, encrypted; the text is a summary and may be empty. A block
    without its signature (a gateway that drops it) cannot be replayed, so it is not kept. A block that
    stood behind the reply's words or a call says so under ``PLACE_KEY``.
    """
    kept: list[dict[str, Any]] = []
    place = 0
    for block in blocks or []:
        kind = getattr(block, "type", None)
        entry: dict[str, Any] | None = None
        if kind == "tool_use":
            place = max(place, 1) + 1
        elif kind == "text":
            place = max(place, 1)
        elif kind == "thinking" and getattr(block, "signature", None):
            entry = {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
        elif kind == "redacted_thinking" and getattr(block, "data", None):
            entry = {"type": "redacted_thinking", "data": block.data}
        if entry is not None:
            kept.append({**entry, PLACE_KEY: place} if place else entry)
    return kept


def _signed_blocks(item: dict[str, Any], model: str | None) -> list[tuple[int, dict[str, Any]]]:
    """The turn's thinking blocks this request may carry, each with its place in the turn."""
    held = item.get(THINKING_KEY)
    if not held or model is None or not reads_thinking_of(str(held.get("model")), model):
        return []
    return [
        (block.get(PLACE_KEY, 0), {key: value for key, value in block.items() if key != PLACE_KEY})
        for block in held["blocks"]
    ]


def _assistant_blocks(item: dict[str, Any], model: str | None) -> list[dict[str, Any]]:
    """The turn as the model wrote it: a thinking block that is changed or moved is a 400."""
    thinking = _signed_blocks(item, model)
    blocks = [block for place, block in thinking if place == 0]
    text = item.get("content")
    if isinstance(text, str) and text:
        blocks.append({"type": "text", "text": text})
    elif isinstance(text, list):
        blocks.extend(anthropic_content(text))
    calls = item["tool_calls"]
    for number, call in enumerate(calls, 1):
        blocks.extend(block for place, block in thinking if place == number)
        function = call["function"]
        blocks.append(
            {
                "type": "tool_use",
                "id": call["id"],
                "name": function["name"],
                "input": _tool_input(function.get("arguments")),
            }
        )
    blocks.extend(block for place, block in thinking if place > len(calls))
    return blocks


def _is_results_message(message: dict[str, Any]) -> bool:
    content = message["content"]
    return (
        message["role"] == "user"
        and isinstance(content, list)
        and bool(content)
        and all(block.get("type") == "tool_result" for block in content)
    )


def _answer_with_thinking(item: dict[str, Any], model: str | None) -> Any:
    """The content of an assistant turn without calls, behind its thinking blocks if it has any."""
    content = anthropic_content(item.get("content", ""))
    thinking = _signed_blocks(item, model)
    if not thinking:
        return content
    if isinstance(content, str):
        content = [{"type": "text", "text": content}] if content else []
    before = [block for place, block in thinking if place == 0]
    return [*before, *content, *(block for place, block in thinking if place)]


def replays_tool_use_without_thinking(messages: list[dict[str, Any]]) -> bool:
    """Whether a replayed assistant turn that called a tool lacks its thinking block.

    Matters to the models with a thinking budget only: they refuse such a history while thinking is on.
    With adaptive thinking the model itself may skip a thought, and the turn is valid without one.
    """
    for message in messages:
        content = message["content"]
        if message["role"] != "assistant" or not isinstance(content, list):
            continue
        if any(block.get("type") == "tool_use" for block in content) and content[0].get("type") not in _THINKING_TYPES:
            return True
    return False


def history_to_anthropic(items: list[dict[str, Any]], model: str | None = None) -> list[dict[str, Any]]:
    """Non-system chat messages as Anthropic messages.

    Results of parallel calls arrive as consecutive ``role: tool`` messages;
    Anthropic wants them together in one user message, right after the
    assistant turn that made the calls. ``model`` is the one the request goes
    to: it decides which of the signed thinking blocks go along (``reads_thinking_of``).
    """
    messages: list[dict[str, Any]] = []
    # A system message must follow a user turn and come before the assistant's or the end.
    added: list[dict[str, Any]] = []
    for item in items:
        role = str(item.get("role", "")).casefold()
        if "added_tools" in item:
            added.extend(_tool_addition(tool) for tool in tools_to_anthropic(item["added_tools"]))
            continue
        if role == "assistant" and added:
            messages.append({"role": "system", "content": added})
            added = []
        if role == "tool":
            result = {
                "type": "tool_result",
                "tool_use_id": item["tool_call_id"],
                "content": anthropic_content(item.get("content", "")),
            }
            if messages and _is_results_message(messages[-1]):
                messages[-1]["content"].append(result)
            else:
                messages.append({"role": "user", "content": [result]})
        elif role == "assistant" and item.get("tool_calls"):
            messages.append({"role": "assistant", "content": _assistant_blocks(item, model)})
        elif role == "assistant":
            messages.append({"role": role, "content": _answer_with_thinking(item, model)})
        else:
            messages.append({"role": role, "content": anthropic_content(item.get("content", ""))})
    if added:
        messages.append({"role": "system", "content": added})
    return messages


def _tool_addition(definition: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": definition}}
