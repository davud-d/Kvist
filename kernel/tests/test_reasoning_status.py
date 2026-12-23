# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from kernel.agent import reasoning_status as status
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.frontend_protocol import FrontendChannel

PAIR = '{"active":"Проверяю гипотезу…","completed":"Проверила гипотезу."}'


@pytest.fixture(autouse=True)
def default_status(monkeypatch):
    monkeypatch.setenv(status.ENV, "1")


@pytest.mark.parametrize("value", [None, "", "0", "false", "no", "off"])
def test_disabled_by_default_streams_immediately(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(status.ENV, raising=False)
    else:
        monkeypatch.setenv(status.ENV, value)
    monkeypatch.setattr(status, "_ask", lambda *_: pytest.fail("unexpected request"))
    ui, channel = setup_ui()
    ui.set_thinking("a" * 300)
    ui.set_thinking("a" * 300 + "b")
    _, first, second = channel.drain()
    assert first.append and second.append and second.text == "b"


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", " ON "])
def test_enabled_env_values(monkeypatch, value):
    monkeypatch.setenv(status.ENV, value)
    assert status.enabled()


def setup_ui(provider="deepseek"):
    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    agent = SimpleNamespace(config=SimpleNamespace(provider=provider, fast_model="fast"), _count_tokens=len, llm_session_id="main",
                            client=SimpleNamespace(), _state=SimpleNamespace(selected_action_model="main"))
    ui.status_agent = lambda: agent
    return ui, channel


@pytest.mark.parametrize("chat", [True, False])
def test_pair_brackets_only_the_live_thought(monkeypatch, chat):
    monkeypatch.setattr(status, "_ask", lambda *_: PAIR)
    ui, channel = setup_ui()

    def check_start():
        assert channel.get(1).type == "reasoning_start"
        event = channel.get(1)
        assert event.to_dict() == dict(type="reasoning_status", stream_id=ui.last_stream_id,
                                       phase="active", text="Проверяю гипотезу…")

    if chat:
        with ui.live_markdown() as write:
            assert channel.get(1).type == "stream_start"
            write.reasoning("x" * 192)
            check_start()
            write("answer")
    else:
        ui.set_thinking("x" * 191)
        ui.set_thinking("x" * 192)
        check_start()
        ui.end_thinking()
    done, commit, *rest = channel.drain()
    assert done.phase == "completed" and done.text == "Проверила гипотезу."
    assert commit.type == "reasoning_commit" and done.stream_id == commit.stream_id
    assert not chat or rest[0].text == "answer"


@pytest.mark.parametrize("provider, text", [
    ("deepseek", "short"), ("chatgpt", "x" * 300), ("openai", "x" * 300),
    ("router", "**Heading**\n" + "x" * 300),
])
def test_native_or_short_stream_keeps_original(monkeypatch, provider, text):
    ui, channel = setup_ui(provider)
    monkeypatch.setattr(status, "_ask", lambda *_: pytest.fail("unexpected request"))
    ui.set_thinking(text)
    ui.end_thinking()
    _, chunk, commit = channel.drain()
    assert chunk.type == "reasoning_chunk" and chunk.text == text
    assert commit.type == "reasoning_commit"


def test_late_reply_cannot_cross_commit(monkeypatch):
    release = threading.Event()
    started = threading.Event()
    workers = []

    def slow(*args):
        workers.append(threading.current_thread())
        started.set()
        release.wait(2)
        return PAIR

    monkeypatch.setattr(status, "_ask", slow)
    ui, channel = setup_ui()
    ui.set_thinking("x" * 300)
    assert started.wait(1)
    ui.end_thinking()
    release.set()
    assert [e.type for e in channel.drain()] == ["reasoning_start", "reasoning_chunk", "reasoning_commit"]
    workers[0].join(2)
    assert not workers[0].is_alive() and not channel.drain()


def test_keep_and_malformed_lines():
    for reply in ("KEEP", "bad", "[]", PAIR.replace("…", "\\n"), PAIR.replace("…", "*" * 60)):
        assert status._pair(reply) is None


@pytest.mark.parametrize("language, expected, absent", [
    ("ru", "Проверила порядок вызовов.", "I've checked"),
    ("en", "I've checked", "Проверила"),
])
def test_fast_request_uses_localized_examples_and_short_tail(monkeypatch, language, expected, absent):
    from kernel.agent import agent_model

    requests = []

    def fake_completion(agent, request):
        requests.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=PAIR))])

    monkeypatch.setattr(agent_model, "_create_completion_with_reasoning_fallback", fake_completion)
    ui, _ = setup_ui()
    agent = ui.status_agent()
    agent.config.api_timeout = 30
    agent._state = SimpleNamespace(response_language=language)
    assert status._ask(agent, "old" + "x" * 600 + "latest", "current") == PAIR
    request, = requests
    assert request["model"] == "fast"
    system, material = [m["content"] for m in request["messages"]]
    assert expected in system and absent not in system and "<ru>" not in system
    assert "latest" in material and "old" not in material


def test_transition_requires_new_tokens_and_time(monkeypatch):
    ui, channel = setup_ui()
    replies = iter([PAIR, '{"active":"Ищу причину…","completed":"Завершила поиск причины."}'])
    now = [1.0]
    monkeypatch.setattr(status, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(status, "_ask", lambda *_: next(replies))
    ui.set_thinking("x" * 192)
    assert channel.get(1).type == "reasoning_start"
    assert channel.get(1).phase == "active"
    ui.set_thinking("x" * 448)
    assert ui._loop_status.consumed == 192
    now[0] += 6
    ui.set_thinking("x" * 447)
    assert ui._loop_status.consumed == 192
    ui.set_thinking("x" * 448)
    assert channel.get(1).text == "Проверила гипотезу."
    assert channel.get(1).text == "Ищу причину…"
    ui.end_thinking()
    assert channel.get(1).text == "Завершила поиск причины."
    assert channel.get(1).type == "reasoning_commit"


def test_gpt_summary_without_heading_bypasses_status():
    ui, channel = setup_ui("custom")
    ui.status_agent()._state.selected_action_model = "openai/gpt-5"
    ui.set_thinking("summary" * 100)
    _, chunk = channel.drain()
    assert chunk.text == "summary" * 100


@pytest.mark.parametrize("chat", [True, False])
def test_opencode_go_deepseek_over_responses(agent_factory, monkeypatch, chat):
    from kernel.agent import agent_model
    from kernel.llm import responses_wire

    agent = agent_factory(max_steps=1, stream=True)
    model = "deepseek-v4.1-flash"
    agent.config.provider = "opencode-go"
    agent.config.fast_model = agent._state.selected_action_model = model
    agent._state.response_language = "ru"
    sent = []

    def create(**request):
        sent.append(request)
        part = SimpleNamespace(type="output_text", text=PAIR)
        return SimpleNamespace(output=[SimpleNamespace(type="message", content=[part])], usage=None)

    agent.client = SimpleNamespace(responses=SimpleNamespace(create=create))
    monkeypatch.setattr(agent_model, "_PROTOCOLS", {("opencode-go", "", model): "responses"})
    channel = FrontendChannel()
    ui = EventStreamUI(channel)
    ui.status_agent = lambda: agent
    event = SimpleNamespace(type="response.reasoning_summary_text.delta", delta="checking the order " * 110)
    chunk, = responses_wire.event_chunks(event, {})
    text = agent_model.safe_extract_reasoning_delta(chunk.choices[0].delta)

    def check_active():
        assert channel.get(1).type == "reasoning_start"
        active = channel.get(2)
        assert active is not None and active.phase == "active"

    if chat:
        with ui.live_markdown() as write:
            assert channel.get(1).type == "stream_start"
            write.reasoning(text)
            check_active()
    else:
        ui.set_thinking(text)
        check_active()
        ui.end_thinking()
    assert channel.get(1).phase == "completed"
    assert channel.get(1).type == "reasoning_commit"
    request, = sent
    assert request["reasoning"]["effort"] == "none"
