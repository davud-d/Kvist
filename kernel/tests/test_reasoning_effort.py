# -*- coding: utf-8 -*-
from __future__ import annotations

from types import SimpleNamespace

import pytest

from kernel.agent.agent_state import AgentConfig
from kernel.llm.llm_clients import AnthropicCompatibleClient
from kernel.tests.conftest import FakeLLMClient
from kernel.llm.reasoning_effort import (
    DEFAULT_EFFORT,
    EFFORT_LEVELS,
    anthropic_request_config,
    anthropic_uses_adaptive_thinking,
    effort_advisories,
    effort_advisory,
    is_reasoning_error,
    merge_reasoning_kwargs,
    normalize_effort,
    reasoning_request_kwargs,
    strip_reasoning_kwargs,
)
from kernel.config.user_config import get_saved_reasoning_effort, save_reasoning_effort


# ── scale / normalization ───────────────────────────────────────────────────


def _conversation(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def test_default_effort_is_medium_and_in_scale():
    assert DEFAULT_EFFORT == "medium"
    assert DEFAULT_EFFORT in EFFORT_LEVELS


@pytest.mark.parametrize("bad", ["", None, "turbo", "  ", "LOW "])
def test_normalize_effort_rejects_unknown_but_trims_known(bad):
    result = normalize_effort(bad)
    if str(bad).strip().casefold() == "low":
        assert result == "low"
    else:
        assert result == DEFAULT_EFFORT


# ── per-provider mapping ────────────────────────────────────────────────────


def test_openai_sends_max_and_false_as_minimal():
    assert reasoning_request_kwargs("openai", "max") == {"reasoning_effort": "max"}
    assert reasoning_request_kwargs("openai", "false") == {"reasoning_effort": "minimal"}
    assert reasoning_request_kwargs("openai", "high") == {"reasoning_effort": "high"}


def test_deepseek_disables_thinking_and_maps_supported_effort_levels():
    assert reasoning_request_kwargs("deepseek", "false") == {
        "extra_body": {"thinking": {"type": "disabled"}}
    }
    assert reasoning_request_kwargs("deepseek", "low") == {
        "reasoning_effort": "low",
        "extra_body": {"thinking": {"type": "enabled"}},
    }
    assert reasoning_request_kwargs("deepseek", "max") == {
        "reasoning_effort": "max",
        "extra_body": {"thinking": {"type": "enabled"}},
    }


def test_openrouter_uses_nested_reasoning_effort():
    assert reasoning_request_kwargs("openrouter", "xhigh") == {
        "extra_body": {"reasoning": {"effort": "xhigh"}}
    }
    assert reasoning_request_kwargs("openrouter", "false") == {
        "extra_body": {"reasoning": {"effort": "none"}}
    }


def test_anthropic_passes_the_neutral_marker_through():
    assert reasoning_request_kwargs("anthropic", "high") == {"reasoning_effort": "high"}


def test_freeflow_premaps_to_groq_values():
    assert reasoning_request_kwargs("freeflow", "max") == {"reasoning_effort": "high"}
    assert reasoning_request_kwargs("freeflow", "false") == {"reasoning_effort": "low"}


def test_every_level_maps_without_error_for_every_known_provider():
    for provider in (
        "openai",
        "omniroute",
        "openrouter",
        "deepseek",
        "anthropic",
        "freeflow",
    ):
        for level in EFFORT_LEVELS:
            assert isinstance(reasoning_request_kwargs(provider, level), dict)


# ── merge / strip ───────────────────────────────────────────────────────────


def test_merge_preserves_an_existing_extra_body_entry():
    kwargs = {"model": "x", "extra_body": {"foo": 1}}
    merge_reasoning_kwargs(kwargs, "openrouter", "high")
    assert kwargs["extra_body"] == {"foo": 1, "reasoning": {"effort": "high"}}


def test_strip_removes_reasoning_effort_and_nested_reasoning():
    kwargs = {"model": "x", "timeout": 5}
    merge_reasoning_kwargs(kwargs, "openrouter", "high")
    merge_reasoning_kwargs(kwargs, "openai", "high")
    cleaned = strip_reasoning_kwargs(kwargs)
    assert cleaned == {"model": "x", "timeout": 5}


def test_strip_keeps_unrelated_extra_body_keys():
    cleaned = strip_reasoning_kwargs(
        {"model": "x", "extra_body": {"reasoning": {}, "cache": True}}
    )
    assert cleaned == {"model": "x", "extra_body": {"cache": True}}


# ── error detection ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "message",
    [
        "400: reasoning_effort must be 'none' or 'default'",
        "Unsupported parameter: 'reasoning_effort'",
        "invalid request: thinking.budget_tokens exceeds max_tokens",
        "model does not support extended thinking",
        "Anthropic bad request: Error code: 400 - output_config.effort: 'low' is not supported for this model",
        'Anthropic bad request: Error code: 400 - "thinking.type.enabled" is not supported for this model',
    ],
)
def test_is_reasoning_error_true_for_rejections(message):
    assert is_reasoning_error(Exception(message)) is True


@pytest.mark.parametrize(
    "message",
    [
        "rate limit exceeded",
        "the assistant was still thinking about it",
        "connection reset",
        "Error code: 400 - Thinking mode does not support this tool_choice",
        # Thinking blocks of the replayed history: another cause, and dropping the
        # effort would hide it by running the request without thinking.
        "Anthropic bad request: 400 - messages.3.content.0.thinking.signature: Invalid signature in thinking block",
        "Anthropic bad request: 400 - `thinking` or `redacted_thinking` blocks in the latest assistant "
        "message cannot be modified",
        "Anthropic bad request: 400 - Expected `thinking` or `redacted_thinking`, but found `tool_use`. "
        "When `thinking` is enabled, a final `assistant` message must start with a thinking block",
        "Anthropic bad request: 400 - thinking block prefix mismatch",
    ],
)
def test_is_reasoning_error_false_otherwise(message):
    assert is_reasoning_error(Exception(message)) is False


# ── advisories ──────────────────────────────────────────────────────────────


def test_advisory_flags_openai_max_fallback_and_deepseek_collapse():
    advisory = effort_advisory("openai", "max")
    assert "'xhigh'" in advisory and "retries" in advisory
    assert "high" in effort_advisory("deepseek", "medium")


def test_advisory_is_quiet_when_the_level_maps_cleanly():
    assert effort_advisory("deepseek", "high") is None
    assert effort_advisory("deepseek", "low") is None
    assert effort_advisory("deepseek", "max") is None
    assert effort_advisory("openai", "high") is None
    assert effort_advisory("openrouter", "high") is None


def test_advisory_always_warns_for_custom_providers():
    assert effort_advisory("custom:acme", "medium") is not None


# ── anthropic thinking translation ──────────────────────────────────────────


HAIKU = "claude-haiku-5-5"
OLD_HAIKU = "claude-haiku-4-5"


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-5", "claude-opus-4-8", "claude-sonnet-4-5", "claude-fable-5-2"])
def test_no_claude_but_haiku_can_be_told_not_to_think(model):
    """Without thinking these models write a call into the text instead of emitting it, and nothing runs."""
    assert anthropic_request_config(model, "false") == anthropic_request_config(model, "low")
    advisory = effort_advisories("anthropic", "false", (model,))
    assert "cannot be turned off" in advisory and "не отключаются" in advisory and "Warning" not in advisory


def test_haiku_may_work_without_thinking_and_the_person_is_warned():
    assert anthropic_request_config(HAIKU, "false") == {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
    assert anthropic_request_config(OLD_HAIKU, "false") == {}
    warning = effort_advisories("anthropic", "false", (HAIKU, HAIKU))
    assert warning.count("Warning") == 1 and "mix up its tools" in warning and "путаться в инструментах" in warning


def test_each_of_the_two_models_is_spoken_of():
    advisory = effort_advisories("anthropic", "false", ("claude-opus-5-6", HAIKU))
    assert "claude-opus-5-6: thinking cannot be turned off" in advisory and f"Warning: {HAIKU}" in advisory


def test_the_warning_comes_wherever_thinking_really_goes_off():
    assert "Warning" in effort_advisories("deepseek", "false", ("deepseek-v4-pro",))
    assert "Warning" in effort_advisories("openrouter", "false", ("deepseek/deepseek-v4",))
    assert "Warning" not in effort_advisories("openrouter", "false", ("anthropic/claude-opus-5-5",))
    assert "Warning" not in effort_advisories("openai", "false", ("gpt-6-sol",))
    assert effort_advisories("deepseek", "high", ("deepseek-v4-pro",)) is None


def test_openrouter_keeps_a_claude_thinking():
    off = {"extra_body": {"reasoning": {"effort": "none"}}}
    assert reasoning_request_kwargs("openrouter", "false", "anthropic/claude-opus-5-5") == {
        "extra_body": {"reasoning": {"effort": "low"}}
    }
    assert reasoning_request_kwargs("openrouter", "false", "anthropic/claude-haiku-5-5") == off


def test_the_old_models_budget_grows_with_the_level():
    low, high = (anthropic_request_config("claude-sonnet-4-5", level)["thinking"]["budget_tokens"] for level in ("low", "max"))
    assert 0 < low < high


def _fake_anthropic(record: dict):
    def create(**kwargs):
        record.update(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(text="{}")], stop_reason="end_turn"
        )

    return SimpleNamespace(messages=SimpleNamespace(create=create))


def test_anthropic_wrapper_enables_thinking_and_never_sends_a_temperature():
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)

    client.chat.completions.create(
        model="claude-sonnet-4-5-20250929",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.1,
        max_tokens=1024,
        reasoning_effort="high",
    )

    assert record["thinking"] == {"type": "enabled", "budget_tokens": 8192}
    assert "temperature" not in record
    assert record["max_tokens"] > record["thinking"]["budget_tokens"]


def test_modern_anthropic_models_receive_adaptive_effort_config():
    assert anthropic_uses_adaptive_thinking("cc/claude-sonnet-5")
    assert not anthropic_uses_adaptive_thinking("claude-sonnet-4-5-20250929")
    assert anthropic_request_config("claude-sonnet-5", "medium") == {
        "thinking": {"type": "adaptive", "display": "summarized"},
        "output_config": {"effort": "medium"},
    }


@pytest.mark.parametrize(
    "model",
    [
        "claude-haiku-5-5",
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-fable-5-2",
        "claude-sonnet-4-6",
        "claude-opus-4-8",
        # A model Kvist has never heard of is new, not old.
        "claude-nova-6-0",
        "anthropic/claude-haiku-5-5",
        "cc/claude-fable-5-2",
        "us.anthropic.claude-haiku-5-5-v1:0",
    ],
)
def test_new_and_unknown_claude_models_use_adaptive_thinking(model):
    assert anthropic_uses_adaptive_thinking(model)
    assert anthropic_request_config(model, "low") == {
        "thinking": {"type": "adaptive", "display": "summarized"},
        "output_config": {"effort": "low"},
    }


@pytest.mark.parametrize(
    "model",
    [
        "claude-haiku-4-5",
        "claude-haiku-4-5-20251001",
        "claude-sonnet-4-5-20250929",
        "claude-opus-4-1-20250805",
        "claude-opus-4-20250514",
        "claude-sonnet-4-20250514",
        "claude-3-5-sonnet-20241022",
        "claude-3-opus-20240229",
        "anthropic/claude-sonnet-4-5",
        "cc/claude-haiku-4-5",
        # Not a Claude behind an Anthropic-compatible gateway: keeps what it got.
        "glm-4.6",
    ],
)
def test_old_claude_models_keep_the_budget_block(model):
    assert not anthropic_uses_adaptive_thinking(model)
    assert anthropic_request_config(model, "medium") == {
        "thinking": {"type": "enabled", "budget_tokens": 4096}
    }


def test_anthropic_wrapper_sends_effort_for_sonnet_5():
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)
    client.chat.completions.create(
        model="claude-sonnet-5",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.1,
        reasoning_effort="medium",
    )
    assert record["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert record["output_config"] == {"effort": "medium"}
    assert "temperature" not in record


def test_anthropic_wrapper_sends_no_temperature_without_an_effort_either():
    """The SDK has no such argument any more: passing it on raised before the request was sent."""
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)

    client.chat.completions.create(
        model="claude-sonnet-4-6",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.1,
    )

    assert "thinking" not in record and "temperature" not in record


# ── prompt caching ──────────────────────────────────────────────────────────


def test_anthropic_direct_caches_system_prompt_only_for_a_single_message():
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)

    client.chat.completions.create(
        model="claude-sonnet-5-5",
        messages=[
            {"role": "system", "content": "stable role prompt"},
            {"role": "user", "content": "changing runtime prompt"},
        ],
    )

    assert record["system"] == [
        {"type": "text", "text": "stable role prompt", "cache_control": {"type": "ephemeral"}}
    ]
    assert record["messages"] == [{"role": "user", "content": "changing runtime prompt"}]


def test_anthropic_direct_caches_end_of_a_growing_conversation_without_mutating_history():
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)
    history_block = {"type": "text", "text": "second question"}
    messages = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": [history_block]},
    ]

    client.chat.completions.create(model="claude-sonnet-5-5", messages=messages)

    assert record["messages"][0] == {"role": "user", "content": "first question"}
    assert record["messages"][-1]["content"] == [
        {"type": "text", "text": "second question", "cache_control": {"type": "ephemeral"}}
    ]
    assert "cache_control" not in history_block


def _cache_marks(record: dict) -> int:
    """Every cache_control in the request, wherever it sits."""
    return str(record).count("'cache_control'")


@pytest.mark.parametrize(
    "base_url",
    [
        None,
        "https://api.anthropic.com",
        "https://api.anthropic.com/",
        "https://api.anthropic.com:443/",
        "https://api.anthropic.com/v1/",
        "api.anthropic.com",
    ],
)
def test_anthropic_direct_marks_sit_on_system_and_last_block_for_any_spelling_of_the_host(base_url):
    client = AnthropicCompatibleClient(api_key="test-key", base_url=base_url)
    record: dict = {}
    client._client = _fake_anthropic(record)

    client.chat.completions.create(
        model="claude-sonnet-5-5",
        messages=[
            {"role": "system", "content": "prompt"},
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": [{"type": "text", "text": "c1"}, {"type": "text", "text": "c2"}]},
        ],
    )

    assert record["system"][-1]["cache_control"] == {"type": "ephemeral"}
    last_blocks = record["messages"][-1]["content"]
    assert "cache_control" not in last_blocks[0]
    assert last_blocks[-1]["cache_control"] == {"type": "ephemeral"}
    assert _cache_marks(record) == 2


def test_anthropic_gateway_endpoint_gets_no_cache_breakpoints():
    client = AnthropicCompatibleClient(api_key="test-key", base_url="https://gateway.example.com")
    record: dict = {}
    client._client = _fake_anthropic(record)

    client.chat.completions.create(
        model="claude-sonnet-5-5",
        messages=[
            {"role": "system", "content": "prompt"},
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},
        ],
    )

    assert record["system"] == "prompt"
    assert "cache_control" not in str(record["messages"])


# ── config persistence ──────────────────────────────────────────────────────


def test_reasoning_effort_round_trips_through_user_config(tmp_path):
    path = tmp_path / "config.json"
    assert get_saved_reasoning_effort(path) == "medium"
    save_reasoning_effort("XHigh", path)
    assert get_saved_reasoning_effort(path) == "xhigh"


def test_effort_from_the_environment_wins_over_the_saved_one(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    save_reasoning_effort("high", path)
    monkeypatch.setenv("KVIST_REASONING_EFFORT", " Low ")
    assert get_saved_reasoning_effort(path) == "low"
    monkeypatch.setenv("KVIST_REASONING_EFFORT", "")
    assert get_saved_reasoning_effort(path) == "high"


def test_agent_config_defaults_to_medium():
    assert AgentConfig().reasoning_effort == "medium"


# ── runtime injection + fallback ────────────────────────────────────────────


def test_create_json_completion_injects_the_level(agent_factory):
    agent = agent_factory(stream=False, reasoning_effort="high")
    client = FakeLLMClient(content='{"thought":"ok"}')
    agent.client = client

    agent._call_model("gpt-test", _conversation("system", "user"))

    assert client.requests[0]["reasoning_effort"] == "high"


def test_reasoning_rejection_retries_without_it_and_keeps_warning(agent_factory, monkeypatch):
    from kernel.agent import agent_model

    monkeypatch.setattr(agent_model, "_REASONING_UNSUPPORTED", set())

    class Rejecting(FakeLLMClient):
        def create(self, **kwargs):
            self.requests.append(kwargs)
            if "reasoning_effort" in kwargs:
                raise RuntimeError("400: Unsupported parameter: 'reasoning_effort'")
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content='{"thought":"ok"}'))
                ]
            )

    agent = agent_factory(stream=False, reasoning_effort="high", cache_enabled=False)
    agent.client = Rejecting()
    notices: list[str] = []
    agent._ui.print_notice = lambda message, level="info": notices.append(message)

    out = agent._call_model("gpt-test", _conversation("system", "user"))

    assert out == '{"thought":"ok"}'
    assert len(agent.client.requests) == 2
    assert "reasoning_effort" not in agent.client.requests[1]
    assert notices and "Модель не приняла" in notices[0]


def test_openai_max_is_retried_as_xhigh(agent_factory, monkeypatch):
    from kernel.agent import agent_model

    monkeypatch.setattr(agent_model, "_REASONING_UNSUPPORTED", set())

    class MaxRejecting(FakeLLMClient):
        def create(self, **kwargs):
            self.requests.append(kwargs)
            if kwargs.get("reasoning_effort") == "max":
                raise RuntimeError(
                    "Error code: 400 - {'error': {'message': \"Unsupported value: "
                    "'reasoning_effort' does not support 'max' with this model.\", "
                    "'param': 'reasoning_effort', 'code': 'unsupported_value'}}"
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"thought":"ok"}'))]
            )

    agent = agent_factory(stream=False, reasoning_effort="max", cache_enabled=False)
    agent.client = MaxRejecting()
    notices: list[str] = []
    agent._ui.print_notice = lambda message, level="info": notices.append(message)

    assert agent._call_model("gpt-test", _conversation("system", "user")) == '{"thought":"ok"}'
    assert [r.get("reasoning_effort") for r in agent.client.requests] == ["max", "xhigh"]

    assert agent._call_model("gpt-test", _conversation("system", "user")) == '{"thought":"ok"}'
    assert [r.get("reasoning_effort") for r in agent.client.requests] == ["max", "xhigh", "max", "xhigh"]
    assert notices == []


def test_openai_max_drops_reasoning_when_xhigh_is_rejected_too(agent_factory, monkeypatch):
    from kernel.agent import agent_model

    monkeypatch.setattr(agent_model, "_REASONING_UNSUPPORTED", set())

    class Rejecting(FakeLLMClient):
        def create(self, **kwargs):
            self.requests.append(kwargs)
            if "reasoning_effort" in kwargs:
                raise RuntimeError("400: Unsupported parameter: 'reasoning_effort'")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"thought":"ok"}'))]
            )

    agent = agent_factory(stream=False, reasoning_effort="max", cache_enabled=False)
    agent.client = Rejecting()
    notices: list[str] = []
    agent._ui.print_notice = lambda message, level="info": notices.append(message)

    assert agent._call_model("gpt-test", _conversation("system", "user")) == '{"thought":"ok"}'
    assert [r.get("reasoning_effort") for r in agent.client.requests] == ["max", "xhigh", None]
    assert notices and "Модель не приняла" in notices[0]


# ── other form of thinking before giving effort up ──────────────────────────


class _FormRejectingClient(FakeLLMClient):
    """Accepts only one form of thinking, like an Anthropic model the name list got wrong."""

    def __init__(self, accepts: str):
        super().__init__()
        self._accepts = accepts

    def create(self, **kwargs):
        self.requests.append(kwargs)
        form = kwargs.get("thinking_style")
        if "reasoning_effort" in kwargs and form != self._accepts:
            raise RuntimeError("400: thinking.budget_tokens is not supported for this model")
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"thought":"ok"}'))]
        )


def _anthropic_agent(agent_factory, monkeypatch, accepts):
    from kernel.agent import agent_model

    monkeypatch.setattr(agent_model, "_REASONING_UNSUPPORTED", set())
    monkeypatch.setattr(agent_model, "_ANTHROPIC_THINKING_STYLE", {})
    agent = agent_factory(
        stream=False, provider="anthropic", reasoning_effort="low", cache_enabled=False
    )
    agent.client = _FormRejectingClient(accepts)
    return agent


def test_rejected_thinking_form_is_answered_with_the_other_form_and_keeps_effort(
    agent_factory, monkeypatch
):
    agent = _anthropic_agent(agent_factory, monkeypatch, accepts="adaptive")
    notices: list[str] = []
    agent._ui.print_notice = lambda message, level="info": notices.append(message)

    # The name list calls this model old, so the first request carries the budget form.
    assert agent._call_model("claude-haiku-4-5", _conversation("system", "user")) == '{"thought":"ok"}'
    assert agent._call_model("claude-haiku-4-5", _conversation("system", "user")) == '{"thought":"ok"}'

    requests = agent.client.requests
    # First guess (no style), the other form, then the remembered form at once.
    assert [r.get("thinking_style") for r in requests] == [None, "adaptive", "adaptive"]
    assert all(r["reasoning_effort"] == "low" for r in requests)
    assert notices == []


def test_effort_is_dropped_only_when_both_forms_are_rejected(agent_factory, monkeypatch):
    agent = _anthropic_agent(agent_factory, monkeypatch, accepts="neither")
    agent._ui.print_notice = lambda message, level="info": None

    assert agent._call_model("claude-haiku-4-5", _conversation("system", "user")) == '{"thought":"ok"}'

    requests = agent.client.requests
    assert [r.get("thinking_style") for r in requests] == [None, "adaptive", None]
    assert "reasoning_effort" not in requests[2]


def test_wrapper_uses_the_requested_thinking_form_over_the_name_guess():
    client = AnthropicCompatibleClient(api_key="test-key")
    record: dict = {}
    client._client = _fake_anthropic(record)
    client.chat.completions.create(
        model="claude-sonnet-4-5",
        messages=[{"role": "user", "content": "hi"}],
        reasoning_effort="low",
        thinking_style="adaptive",
    )
    assert record["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert record["output_config"] == {"effort": "low"}
    assert "thinking_style" not in record


def test_history_signature_error_is_not_answered_by_dropping_effort(agent_factory, monkeypatch):
    class BadSignature(FakeLLMClient):
        def create(self, **kwargs):
            self.requests.append(kwargs)
            raise RuntimeError(
                "Anthropic bad request: 400 - messages.3.content.0.thinking.signature: "
                "Invalid signature in thinking block"
            )

    agent = _anthropic_agent(agent_factory, monkeypatch, accepts="adaptive")
    agent.client = BadSignature()

    with pytest.raises(RuntimeError):
        agent._call_model("claude-haiku-5-5", _conversation("system", "user"))

    # Every attempt kept its effort and the other thinking form was never tried.
    assert agent.client.requests
    assert all("reasoning_effort" in r and "thinking_style" not in r for r in agent.client.requests)


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("http://localhost:11434/v1", "none"),
        ("https://ollama.example/v1", "none"),
        ("https://api.example.com/v1", "minimal"),
    ],
)
def test_false_turns_thinking_off_on_ollama(monkeypatch, base_url, expected):
    from kernel.config import user_config

    monkeypatch.setattr(
        user_config,
        "get_custom_provider_by_name",
        lambda name: {"base_url": base_url, "protocol": "openai"},
    )
    assert reasoning_request_kwargs("custom:local", "false") == {"reasoning_effort": expected}
    assert reasoning_request_kwargs("custom:local", "low") == {"reasoning_effort": "low"}


@pytest.mark.parametrize(
    ("model", "level", "expected"),
    [
        ("deepseek-v4.1-flash", "false", "none"),
        ("deepseek-v4.1-flash", "low", "low"),
        ("glm-5", "false", "minimal"),
    ],
)
def test_false_turns_thinking_off_for_deepseek_on_opencode_go(model, level, expected):
    assert reasoning_request_kwargs("opencode-go", level, model) == {"reasoning_effort": expected}
