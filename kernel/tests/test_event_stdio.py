# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import json
import threading

import pytest

from kernel.protocol import event_stdio
from kernel.protocol.event_session import EventSession
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.frontend_protocol import FrontendChannel
from kernel.agent.agent import LocalAgent
from kernel.agent.agent_state import DEFAULT_MAX_STEPS, AgentConfig
from kernel.tests.conftest import FakeLLMClient


def test_launch_fails_before_build_when_provider_is_not_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENT_LLM_PROVIDER", raising=False)
    monkeypatch.setattr(event_stdio, "get_saved_provider_or_none", lambda: None)
    called = False

    def build_agent(*args, **kwargs):
        nonlocal called
        called = True

    with pytest.raises(RuntimeError, match="pre-configured provider"):
        event_stdio.launch(
            str(tmp_path),
            "Inspect project",
            build_agent,
            in_stream=io.StringIO(""),
            out_stream=io.StringIO(),
        )

    assert called is False


def test_launch_runs_real_local_agent_over_ndjson(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "openai")

    def build_agent(
        executor,
        *,
        max_steps,
        persist_logs,
        verbose,
        provider_override,
        models_override,
        ui,
        persist_selection,
    ):
        assert persist_selection is False
        assert max_steps == DEFAULT_MAX_STEPS
        assert persist_logs is False
        assert verbose is False
        assert provider_override == "omniroute"
        assert models_override == {
            "fast": "fast-id",
            "smart": "smart-id",
        }
        config = AgentConfig(
            persist_logs=False,
            api_request_interval=0,
            stream=False,
        )
        agent = LocalAgent(
            FakeLLMClient(content="Kvist GUI is connected."),
            executor,
            config,
            ui=ui,
        )
        return agent, config, []

    output = io.StringIO()
    event_stdio.launch(
        str(tmp_path),
        "Say hello",
        build_agent,
        in_stream=io.StringIO(""),
        out_stream=output,
        provider_override="omniroute",
        models_override={
            "fast": "fast-id",
            "smart": "smart-id",
        },
        routed_role="chat",
        approval_mode="deny",
    )

    events = [json.loads(line) for line in output.getvalue().splitlines()]
    # effort mirrors the saved user preference, so only its shape is stable
    # across machines.
    from kernel.config.version import kvist_version

    assert events[0].pop("effort") in {"false", "low", "medium", "high", "xhigh", "max"}
    assert events[0].pop("kvist_version") == kvist_version()
    # The core says which folder it works in, so a frontend can show it.
    assert events[0].pop("workspace") == str(tmp_path.resolve())
    # Like effort, both mirror the saved preferences: only their shape is stable.
    assert isinstance(events[0].pop("auto_approval"), bool)
    assert events[0].pop("edit_mode") in {"manual", "accept_edits"}
    assert events[0] == {
        "type": "hello",
        "protocol_version": 1,
        "provider": "openai",
        "models": {
            "fast": "gpt-5-mini",
            "smart": "gpt-5-mini",
        },
        "model_names": {"gpt-5-mini": "GPT-5 Mini"},
        "role": "chat",
        "approval_mode": "deny",
        "session": "default",
        "has_checkpoint": False,
    }
    # session_title is emitted from a background thread once the first turn's
    # title generation finishes, independently of the turn's own event order —
    # it may or may not have landed by the time output is read here.
    turn_events = [event for event in events if event["type"] != "session_title"]
    assert turn_events[-1]["type"] == "turn_end"
    assert turn_events[-2]["type"] in {"final", "message", "stream_commit"}
    assert any("Kvist GUI is connected." in json.dumps(event) for event in events)


def test_the_turn_is_over_before_the_core_waits_for_what_it_still_notes(agent_factory):
    channel = FrontendChannel()
    agent = agent_factory(stream=False)
    agent._ui = EventStreamUI(channel)
    left = threading.Event()
    output = io.StringIO()

    def finish_listening() -> None:
        assert output.getvalue().splitlines()[-1] == '{"type": "turn_end"}'
        agent._ui.print_remembered("w_1", "kept", "answer briefly", "briefly please", False, "noted: answer briefly", "")

    def silence():
        left.wait(10)
        yield from ()

    agent.run = lambda *_args, **_kwargs: agent._ui.print_user_markdown("Hello!")
    agent.finish_listening = finish_listening
    event_stdio.serve_session(EventSession(channel, agent), out_stream=output, in_reader=silence(), goal="hi")
    left.set()

    types = [json.loads(line)["type"] for line in output.getvalue().splitlines()]
    assert types[-3:] == ["message", "turn_end", "remembered"]


def test_what_is_noted_after_the_turn_is_told_at_once_and_an_ended_input_ends_the_wait(agent_factory):
    channel = FrontendChannel()
    agent = agent_factory(stream=False)
    agent._ui = EventStreamUI(channel)
    told, gone = threading.Event(), threading.Event()

    class Output(io.StringIO):
        def write(self, text: str) -> int:
            if '"remembered"' in text:
                told.set()
            return super().write(text)

    def finish_listening() -> None:
        agent._ui.print_remembered("w_1", "kept", "answer briefly", "briefly please", False, "noted: answer briefly", "")
        assert told.wait(5) and gone.wait(5)

    def silence():
        told.wait(10)
        yield from ()

    agent.run = lambda *_args, **_kwargs: agent._ui.print_user_markdown("Hello!")
    agent.finish_listening, agent.stop_listening = finish_listening, gone.set
    session = EventSession(channel, agent)
    event_stdio.serve_session(session, out_stream=Output(), in_reader=silence(), goal="hi")

    assert session.error is None


def test_launch_hello_reports_resumable_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_LLM_PROVIDER", "openai")
    from kernel.sandbox.executor import SafeExecutor
    from kernel.tests.conftest import NullUI

    seed = LocalAgent(
        FakeLLMClient(),
        SafeExecutor(tmp_path),
        AgentConfig(persist_logs=False, api_request_interval=0),
        ui=NullUI(),
    )
    seed.new_session("feature")
    seed._save_checkpoint("interrupted work", 3)

    def build_agent(executor, *, ui, **kwargs):
        agent = LocalAgent(
            FakeLLMClient(content="ok"),
            executor,
            AgentConfig(persist_logs=False, api_request_interval=0, stream=False),
            ui=ui,
        )
        return agent, AgentConfig(persist_logs=False, api_request_interval=0), []

    output = io.StringIO()
    event_stdio.launch(
        str(tmp_path),
        "say ok",
        build_agent,
        in_stream=io.StringIO(""),
        out_stream=output,
        routed_role="chat",
    )

    hello = json.loads(output.getvalue().splitlines()[0])
    assert hello["session"] == "feature"
    assert hello["has_checkpoint"] is True

    from kernel.config.version import kvist_version

    assert hello["kvist_version"] == kvist_version()
