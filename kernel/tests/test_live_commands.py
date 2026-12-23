# -*- coding: utf-8 -*-
"""Commands served while a turn runs, and a model or an effort changed between two requests of one run."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from kernel import main
from kernel.agent import agent_model, model_switch
from kernel.agent.model_switch import ModelSwitch
from kernel.protocol.core_manifest import _slash_commands
from kernel.protocol.event_session import EventSession
from kernel.protocol.event_stdio import CommandContext, CommandResult
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.frontend_protocol import FrontendChannel
from kernel.protocol.slash_command_table import LIVE_COMMANDS
from kernel.tests.test_event_stdio_commands import _command, _finish, _result, _saved, _serve, home  # noqa: F401
from kernel.tests.test_native_tools import _call, _response


def _start_turn(agent, reader) -> None:
    agent.release.clear()
    reader.push("long goal")
    deadline = time.time() + 3.0
    while not agent.goals and time.time() < deadline:
        time.sleep(0.01)
    assert agent.goals


# ── transport ───────────────────────────────────────────────────────────────


def test_a_live_command_is_answered_while_the_turn_runs():
    seen = []

    def effort(ctx: CommandContext) -> CommandResult:
        seen.append((ctx.live, ctx.args))
        return CommandResult(True, "ok", {"effort": ctx.args[0]})

    agent, reader, out, thread = _serve({"effort": effort})
    _start_turn(agent, reader)
    for level in ("low", "high", "max"):
        reader.push(_command("effort", level))
    out.wait_for(lambda e: e["type"] == "command_result" and e["effects"].get("effort") == "max")

    assert not any(e["type"] == "turn_end" for e in out.events()), "the turn went on"
    assert seen == [(True, ["low"]), (True, ["high"]), (True, ["max"])]
    agent.release.set()
    out.wait_for(lambda e: e["type"] == "turn_end")
    _finish(reader, thread)


def test_a_live_dialog_may_outlast_the_turn_and_the_next_goal_waits_for_it():
    def pick(ctx: CommandContext) -> CommandResult:
        return CommandResult(True, "", {"picked": ctx.ui.choose_option("Pick", [{"value": "a", "label": "A"}])})

    agent, reader, out, thread = _serve({"models": pick})
    _start_turn(agent, reader)
    reader.push(_command("models"))
    request = out.wait_for(lambda e: e["type"] == "input_request")
    agent.release.set()
    out.wait_for(lambda e: e["type"] == "turn_end")
    reader.push("next goal")
    time.sleep(0.2)
    assert len(agent.goals) == 1

    reader.push(json.dumps({"request_id": request["request_id"], "value": "a"}))
    assert _result(out, "models")["effects"] == {"picked": "a"}
    deadline = time.time() + 3.0
    while len(agent.goals) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert [goal for goal, _role in agent.goals] == ["long goal", "next goal"]
    _finish(reader, thread)


def test_the_frontend_leaving_closes_a_live_dialog():
    def pick(ctx: CommandContext) -> CommandResult:
        return CommandResult(True, "", {"picked": ctx.ui.choose_option("Pick", [{"value": "a", "label": "A"}])})

    agent, reader, out, thread = _serve({"models": pick})
    _start_turn(agent, reader)
    reader.push(_command("models"))
    out.wait_for(lambda e: e["type"] == "input_request")
    agent.release.set()
    _finish(reader, thread)


def test_nothing_runs_beside_another_command():
    opened = threading.Event()
    release = threading.Event()

    def slow(ctx: CommandContext) -> CommandResult:
        opened.set()
        release.wait(3.0)
        return CommandResult(True, "slow")

    agent, reader, out, thread = _serve({"slow": slow, "effort": lambda ctx: CommandResult(True, "ok")})
    reader.push(_command("slow"))
    assert opened.wait(3.0)
    reader.push(_command("effort", "low"))
    assert _result(out, "effort")["ok"] is False
    release.set()
    _result(out, "slow")
    _finish(reader, thread)


def test_the_manifest_says_what_is_taken_during_a_turn():
    entries = {entry["name"]: entry for entry in _slash_commands(frozenset(main.STDIO_COMMANDS))}
    assert LIVE_COMMANDS <= set(main.STDIO_COMMANDS)
    assert entries["effort"]["live"] and entries["models"]["live"] and entries["compact"]["live"]
    assert "live" not in entries["provider"]


# ── the handlers ────────────────────────────────────────────────────────────


def _live(name, agent, *args):
    channel = FrontendChannel()
    context = CommandContext(EventSession(channel, agent), EventStreamUI(channel), None, None, list(args), live=True)
    return main.STDIO_COMMANDS[name](context)


def test_models_during_a_turn_wait_for_the_next_request(home, agent_factory):  # noqa: F811
    agent = agent_factory(provider="openai", fast_model="gpt-5.4-mini", smart_model="gpt-5.4")
    client = agent.client

    result = _live("models", agent, "gpt-5.4", "gpt-5.4")

    assert result.ok and result.effects["models"] == {"fast": "gpt-5.4", "smart": "gpt-5.4"}
    assert agent.config.fast_model == "gpt-5.4-mini", "the request in flight keeps its model"
    assert _saved("llm_models")["openai"]["fast"] == "gpt-5.4"
    model_switch.apply_pending(agent)
    assert agent.config.fast_model == "gpt-5.4" and agent.client is client


def test_models_of_another_provider_bring_their_own_client(home, agent_factory, monkeypatch):  # noqa: F811
    made = []
    monkeypatch.setattr(main, "ensure_provider_credentials", lambda **kwargs: {"deepseek_api_key": "k"})
    monkeypatch.setattr(main, "create_llm_client", lambda **kwargs: made.append(kwargs["provider"]) or "client")
    agent = agent_factory(provider="openai")

    assert _live("models", agent, "deepseek", "deepseek-v4-flash", "deepseek-v4-pro").ok
    assert _live("models", agent, "deepseek", "deepseek-v4-pro", "deepseek-v4-pro").ok

    assert made == ["deepseek"], "the second pick reuses the client that waits"
    model_switch.apply_pending(agent)
    assert (agent.config.provider, agent.config.fast_model, agent.client) == ("deepseek", "deepseek-v4-pro", "client")


def test_a_provider_that_cannot_be_reached_leaves_the_run_alone(home, agent_factory, monkeypatch):  # noqa: F811
    def refuse(**kwargs):
        raise RuntimeError("DeepSeek API key is required for DeepSeek.")

    monkeypatch.setattr(main, "ensure_provider_credentials", refuse)
    agent = agent_factory(provider="openai")

    result = _live("models", agent, "deepseek", "deepseek-v4-flash", "deepseek-v4-pro")

    assert not result.ok and "required" in result.message
    assert agent.pending_model_switch is None


# ── the run ─────────────────────────────────────────────────────────────────


class _Refused(Exception):
    status_code = 400


class _Provider:
    """Answers with *turns*; ``during`` runs while a request is in flight."""

    def __init__(self, turns, during=None):
        self.turns = list(turns)
        self.during = dict(during or {})
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        act = self.during.get(len(self.requests))
        if act is not None:
            act()
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


@pytest.fixture
def run_agent(agent_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(agent_model, "native_tools_verdict", lambda agent, model: (model != "text-only", "probe_ok"))
    (tmp_path / "a.py").write_text("print(1)\n", encoding="utf-8")
    agent = agent_factory(provider="openrouter", fast_model="old", smart_model="old", stream=False, max_steps=6,
                          reasoning_effort="low")
    agent._state.response_language = "en"
    return agent


def _reads(serial: int = 1):
    return _response(calls=[_call(f"c{serial}", "read_file", path="a.py")])


def _said(request: dict) -> str:
    return json.dumps(request["messages"])


def test_the_effort_changes_with_the_next_request(run_agent):
    provider = run_agent.client = _Provider(
        [_reads(), _response("done")], {1: lambda: model_switch.change_effort(run_agent, "high")}
    )

    assert run_agent._run_loop("read a.py", start_step=1) == "done"

    first, second = provider.requests
    assert first["extra_body"]["reasoning"]["effort"] == "low"
    assert second["extra_body"]["reasoning"]["effort"] == "high"
    assert second["messages"][: len(first["messages"])] == first["messages"], "the cached prefix stays"
    assert "reasoning effort = high" in second["messages"][-1]["content"]


def test_the_model_changes_with_the_next_request_and_keeps_the_conversation(run_agent):
    provider = _Provider([_reads(), _response("done")])
    provider.during[1] = lambda: model_switch.request(
        run_agent, ModelSwitch("openrouter", "new", "new", provider, False)
    )
    run_agent.client = provider

    assert run_agent._run_loop("read a.py", start_step=1) == "done"

    first, second = provider.requests
    assert (first["model"], second["model"]) == ("old", "new")
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert "print(1)" in _said(second) and "model = new" in second["messages"][-1]["content"]


def test_another_provider_takes_over_in_the_middle_of_a_run(run_agent):
    new = _Provider([_response("done")])
    old = run_agent.client = _Provider(
        [_reads()], {1: lambda: model_switch.request(run_agent, ModelSwitch("groq", "new", "new", new, False))}
    )

    assert run_agent._run_loop("read a.py", start_step=1) == "done"

    assert len(old.requests) == 1 and new.requests[0]["model"] == "new"
    assert "print(1)" in _said(new.requests[0])


def test_a_refused_conversation_is_opened_anew_once(run_agent):
    new = _Provider([_Refused("tool call id must be 9 characters"), _response("done")])
    run_agent.client = _Provider(
        [_reads()], {1: lambda: model_switch.request(run_agent, ModelSwitch("groq", "new", "new", new, False))}
    )

    assert run_agent._run_loop("read a.py", start_step=1) == "done"

    refused, opened = new.requests
    assert any(message.get("tool_calls") for message in refused["messages"])
    assert not any(message.get("tool_calls") for message in opened["messages"])
    assert "print(1)" in _said(opened), "the new conversation carries the results"


def test_a_model_without_native_tools_continues_on_the_text_protocol(run_agent):
    run_agent.client = _Provider(
        [_reads()],
        {1: lambda: model_switch.request(run_agent, ModelSwitch("openrouter", "text-only", "text-only", run_agent.client, False))},
    )
    asked = []
    run_agent._call_action_model = lambda messages: asked.append(json.dumps(messages)) or "done"

    assert run_agent._run_loop("read a.py", start_step=1) == "done"

    assert len(asked) == 1 and "print(1)" in asked[0] and "tool_calls" not in asked[0]
