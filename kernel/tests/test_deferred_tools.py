# -*- coding: utf-8 -*-
"""Deferred tools: names in load_tools until the model loads them, then in the list for the conversation."""
from __future__ import annotations

from kernel.agent import system_prompt
from kernel.agent.agent_runtime import _native_tool_defs
from kernel.agent.agent_tools import run_agent_tool
from kernel.agent.native_tools import DEFERRED_TOOLS, LOAD_TOOLS, loadable_tools, tools_for_role, without_deferred
from kernel.protocol.parser import build_command
from kernel.protocol.protocol import ToolCallRequest


def _names(tools: list[dict]) -> list[str]:
    return [tool["function"]["name"] for tool in tools]


def _load(agent, *names: str) -> dict:
    command = build_command(ToolCallRequest("c1", LOAD_TOOLS, {"names": list(names)}), text="", batch_id="b", plan_step="inspect", language="en")
    return run_agent_tool(agent, command)


def test_deferred_tools_are_named_only_inside_load_tools():
    full = tools_for_role(system_prompt._load_role_prompt("universal"))
    cut = without_deferred(full, [])

    assert not set(_names(cut)) & set(DEFERRED_TOOLS)
    assert _names(cut)[-1] == LOAD_TOOLS
    assert set(loadable_tools(cut)) == set(_names(full)) & set(DEFERRED_TOOLS)
    assert "- memory: " in cut[-1]["function"]["description"]
    assert {"read_file", "write_file", "run_shell", "ask_user"} <= set(_names(cut))


def test_a_loaded_tool_keeps_its_schema_and_load_tools_goes_when_nothing_waits():
    full = tools_for_role(system_prompt._load_role_prompt("universal"))

    assert "memory" in _names(without_deferred(full, ["memory"]))
    assert LOAD_TOOLS not in _names(without_deferred(full, DEFERRED_TOOLS))


def test_loading_appends_the_schema_from_the_next_response_and_keeps_it_for_the_conversation(agent_factory):
    agent = agent_factory()
    agent._state.native_tool_defs = _native_tool_defs(agent, "universal")
    first = list(agent._state.native_tool_defs)
    assert "memory" not in _names(first)

    result = _load(agent, "memory", "memory")

    assert result["ok"] and result["data"]["loaded"] == ["memory"]
    after = _native_tool_defs(agent, "universal")
    # Appended, never reordered: what the provider cached stays a prefix.
    assert after[: len(first)] == first and _names(after)[len(first)] == "memory"
    agent._state.native_tool_defs = []
    assert "memory" in _names(_native_tool_defs(agent, "universal"))


def test_a_name_load_tools_does_not_offer_is_refused_with_what_it_can_load(agent_factory):
    agent = agent_factory()
    agent._state.native_tool_defs = _native_tool_defs(agent, "universal")

    result = _load(agent, "read_file")

    assert not result["ok"]
    assert "Cannot load read_file" in result["error"] and "memory" in result["error"]


def test_a_tool_this_run_filtered_out_is_not_brought_back_by_an_earlier_load(agent_factory):
    agent = agent_factory()
    # A calendar run has no conversation to wait in, so it never offers wait.
    agent.unattended = True
    agent._state.native_tool_defs = _native_tool_defs(agent, "universal")
    assert "wait" not in loadable_tools(agent._state.native_tool_defs)
    agent._loaded_tools = ["wait"]

    assert "wait" not in _names(_native_tool_defs(agent, "universal"))


def test_another_session_starts_without_the_loaded_tools(agent_factory):
    agent = agent_factory()
    agent._loaded_tools = ["memory"]

    agent._restore_session_document({})

    assert agent._loaded_tools == []
