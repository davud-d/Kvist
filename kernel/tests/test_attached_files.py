# -*- coding: utf-8 -*-
"""What an editor sent along with a message stays with the task and the turn: an unsaved buffer cannot be read again."""
from __future__ import annotations

import json

import pytest

from kernel.agent import agent_runtime
from kernel.agent.agent_state import RunCancelled
from kernel.protocol.mentions import attached
from kernel.tests.test_chat_compaction import _setup, make_agent  # noqa: F401 - fixtures
from kernel.tests.test_native_conversation import _interrupted_run, _run_agent

BUFFER = "return sum(item.price for item in itemz)"
FILE = attached([("cart.py", BUFFER)])


def _send(agent, words: str, role: str) -> None:
    agent.run(f"{words}\n\n[attachment 1]", role, typed=words, attached=FILE)


@pytest.mark.parametrize("first", ["chat", "coder"])
@pytest.mark.parametrize("second", ["chat", "coder"])
def test_the_next_turn_still_has_the_file_whatever_the_roles(make_agent, first, second):  # noqa: F811
    agent = make_agent(["There is a typo in it."])
    _send(agent, "what does this do?", first)
    sent = len(agent.client.requests)
    agent.run("fix the typo you found", second)

    assert json.dumps(agent.client.requests[sent]).count(BUFFER) == 1


@pytest.mark.parametrize("model", ["chat-m", "another-model"])
def test_a_stopped_task_goes_on_with_its_file(make_agent, model):  # noqa: F811
    agent = make_agent()
    answer = agent.client.chat.completions.create

    def stopped(**request):
        answer(**request)
        raise RunCancelled()

    agent.client.chat.completions.create = stopped
    _send(agent, "fix the bug in this selection", "coder")
    agent.client.chat.completions.create = answer
    agent.config.fast_model = agent.config.smart_model = model
    sent = len(agent.client.requests)
    agent.run("continue")

    assert BUFFER in json.dumps(agent.client.requests[sent])


def test_a_resumed_conversation_gets_only_the_file_it_has_not_seen(tmp_path):
    _interrupted_run(tmp_path)
    for arrived, expected in (("", []), (FILE, [FILE])):
        agent, _sdk = _run_agent(tmp_path)
        agent._state.attached = attached([("old.py", "x = 1")]) + arrived
        agent._attached = arrived
        agent._state.native_tool_defs = agent_runtime._run_tool_defs(agent, "coder")
        agent_runtime._restore_native_conversation(agent)

        added = [message["content"] for message in agent._state.native_messages
                 if message["role"] == "user" and message["content"].startswith("User follow-ups")]
        assert ["x = 1" in text for text in added] == [False] * len(expected)
        assert [text.endswith(file) for text, file in zip(added, expected, strict=True)] == [True] * len(expected)
