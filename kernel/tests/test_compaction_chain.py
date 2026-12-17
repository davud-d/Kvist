# -*- coding: utf-8 -*-
"""The whole chain, as a person lives it: a run with big reads, /compact between turns, the next turn under ANOTHER role.

Only the models are scripted: the agent's own turns (a fake Anthropic SDK) and the surgeon's. Everything else is the
real code: ``agent.run``, the stored conversation, ``/compact``, the opening of the next turn. What is asserted is
what reaches the provider.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from anthropic.types import TextBlock, ToolUseBlock

from kernel.agent import agent_model, compaction, compaction_command
from kernel.agent.conversation_items import to_items
from kernel.agent.native_tools import NativeTurn, ToolCall
from kernel.session.session_events import JournalingUI, native_run_identity, read_native_conversation
from kernel.tests.conftest import NullUI
from kernel.tests.test_native_conversation import _reply, _run_agent

FILES = ("a.py", "b.py", "c.py")
LINES = 900


class Events(NullUI):
    def __init__(self) -> None:
        self.compaction: list[dict] = []

    def print_compaction(self, payload):
        self.compaction.append(payload)


def _reads() -> Any:
    calls = [ToolUseBlock(type="tool_use", id=f"toolu_{name}", name="read_file", input={"path": name}) for name in FILES]
    return SimpleNamespace(content=[TextBlock(type="text", text="Reading all three."), *calls], stop_reason="tool_use", usage=None)


def _stored(agent) -> list[dict[str, Any]]:
    run_id = agent._session_history[-1]["native_run_id"]
    path = agent.executor.workspace / ".kvist" / "sessions" / f"{agent.current_session}.native.jsonl"
    identity = native_run_identity(path, agent.executor.workspace, run_id)
    return read_native_conversation(path, agent.executor.workspace, run_id=run_id, provider=identity[0],
                                    model=identity[1], tools=identity[2], require_intact_prefix=True)


def test_after_a_run_with_big_reads_a_compact_and_a_turn_under_another_role_the_provider_gets_the_cut_notes_not_the_outputs(
    tmp_path, monkeypatch
):
    for name in FILES:
        (tmp_path / name).write_text("\n".join(f"{name}-row-{n} some words to make the line count for something" for n in range(LINES)) + "\n",
                                     encoding="utf-8")
    agent, sdk = _run_agent(tmp_path)
    agent.config.fast_model = "surgeon-m"
    monkeypatch.setattr(agent_model, "native_tools_verdict", lambda *args: (True, "test"))
    monkeypatch.setattr(agent, "_request_session_title", lambda *args: None)
    screen = Events()
    agent._ui = JournalingUI(screen, agent._journal)

    sdk.replies.extend([_reads(), _reply(call=False, text="All three read.")])
    assert agent.run("Read the three files", routed_role="coder") == "All three read."
    first = sdk.requests[-1]
    assert "a.py-row-450" in json.dumps(first["messages"]), "the first turn really held the outputs"

    stored = _stored(agent)
    outputs = [item.number for item in to_items(stored[:-1], native=True, answered=True).items
               if item.kind == "output" and item.label.startswith("read_file")]
    assert len(outputs) == 3
    surgeon = iter([[("drop", {"items": outputs, "note": "the file was read and answered"}), ("done", {})]])

    def scripted_surgeon(_agent, _caller, _model, _messages, _tools):
        calls = next(surgeon, [("done", {})])
        return NativeTurn(content="", tool_calls=[ToolCall(f"s{n}", name, json.dumps(args)) for n, (name, args) in enumerate(calls)],
                          input_tokens=100, output_tokens=10)

    monkeypatch.setattr(compaction, "_request_turn", scripted_surgeon)
    line = compaction_command.compact_between_turns(agent)
    assert line.startswith("Conversation compacted"), line
    assert [e["state"] for e in screen.compaction][-1] == "finished"

    sdk.replies.append(_reply(call=False, text="They were read earlier; I can look again if needed."))
    agent.run("What did those files hold?", routed_role="reader")

    second = sdk.requests[-1]
    sent = json.dumps(second["messages"])
    assert second["system"] != first["system"], "another role: another system prompt"
    assert "the file was read and answered" in sent and "== context compacted ==" in sent
    assert "a.py-row-450" not in sent and "b.py-row-450" not in sent and "c.py-row-450" not in sent
    assert "Read the three files" in sent and "All three read." in sent
    assert "What did those files hold?" in json.dumps(second["messages"][-1])
