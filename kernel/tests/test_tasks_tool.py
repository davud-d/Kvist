# -*- coding: utf-8 -*-
"""The task list the person watches: what the parser takes, where the list is kept, who is offered it."""
from __future__ import annotations

import pytest

from kernel.agent.agent_context import SECTION_PRIORITIES, _tasks_block
from kernel.agent.agent_runtime import _run_tool_defs
from kernel.agent.agent_tools import run_agent_tool
from kernel.protocol.parser import CommandValidationError, validate_action_args
from kernel.tests.conftest import make_command

pytestmark = pytest.mark.offline_smoke


def _items(*statuses: str) -> list[dict[str, str]]:
    return [{"title": f"stage {index}", "status": status} for index, status in enumerate(statuses)]


def test_a_call_replaces_the_list_and_the_prompt_carries_it(agent_factory):
    agent = agent_factory()
    assert _tasks_block(agent._state) == ""
    run_agent_tool(agent, make_command("tasks", {"items": _items("in_progress", "pending", "pending")}))
    result = run_agent_tool(agent, make_command("tasks", {"items": _items("done", "in_progress")}))
    assert result["data"] == {"done": 1, "total": 2}
    block = _tasks_block(agent._state)
    assert block.startswith("task list:\n- [done] stage 0\n- [in_progress] stage 1\n")
    assert "stage 2" not in block
    assert "task list:" in SECTION_PRIORITIES


@pytest.mark.parametrize("items", [
    None, "read, write", [], _items("pending"), ["read", "write"], _items("pending", "finished"),
    [{"title": " ", "status": "pending"}, *_items("pending")],
    [{"title": "x", "status": "pending", "note": "y"}, *_items("pending")],
])
def test_a_list_that_is_none_is_refused(items):
    with pytest.raises(CommandValidationError):
        validate_action_args("tasks", {"items": items})


def test_a_title_is_one_line():
    args = {"items": [{"title": "read\n the  code", "status": "in_progress", "doing": "reading\nit"}, *_items("pending")]}
    validate_action_args("tasks", args)
    assert args["items"][0]["title"] == "read the code"
    assert args["items"][0]["doing"] == "reading it"


def test_a_helper_has_no_list_of_its_own(agent_factory):
    agent = agent_factory()

    def offered() -> set[str]:
        return {tool["function"]["name"] for tool in _run_tool_defs(agent, "coder")}

    assert "tasks" in offered()
    agent.is_helper = True
    assert "tasks" not in offered()
