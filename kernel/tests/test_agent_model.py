from __future__ import annotations

from types import SimpleNamespace

import pytest

from kernel.agent import agent_model
from kernel.agent import agent_runtime
from kernel.agent.agent import LocalAgent
from kernel.sandbox.executor import SafeExecutor
from kernel.tests.conftest import FakeLLMClient, NullUI


@pytest.mark.parametrize(
    "message",
    [
        "sk-proj-" + "a" * 24,
        "gsk_" + "b" * 24,
        "Authorization: Bearer synthetic-token-123456",
        "OPENAI_API_KEY=synthetic-value-123456",
        "https://user:synthetic-password@example.test/path",
        "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12,
        "-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----",
    ],
)
def test_error_sanitizer_redacts_credential_forms(message):
    sanitized = agent_model.sanitize_error_message(message)

    assert "synthetic" not in sanitized
    assert "[REDACTED]" in sanitized


def _conversation(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def test_select_action_model_starts_fast_and_escalates_on_errors(agent_factory):
    # The wording or length of a request never picks the tier.
    complex_run = agent_factory(fast_model="fast", smart_model="smart")
    complex_run._state.user_goal = "refactor the whole project"
    assert complex_run._select_action_model_for_run() == "fast"

    simple_run = agent_factory(fast_model="fast", smart_model="smart")
    simple_run._state.user_goal = "rename x"
    assert simple_run._select_action_model_for_run() == "fast"

    failing_run = agent_factory(fast_model="fast", smart_model="smart")
    failing_run._state.user_goal = "rename x"
    failing_run._state.consecutive_errors = 3
    assert failing_run._select_action_model_for_run() == "smart"


def test_one_failed_action_keeps_the_fast_model(agent_factory):
    # The smart model's cache is its own: moving to it writes the whole conversation again at its price.
    agent = agent_factory(fast_model="fast", smart_model="smart")
    agent._state.consecutive_errors = agent._state.stagnation_count = 2
    agent._state.parse_errors = 2

    assert agent._prefer_smart_model() is False


def test_actions_nobody_approved_do_not_count_toward_the_smart_model(agent_factory):
    agent = agent_factory(fast_model="fast", smart_model="smart")
    agent._state.consecutive_errors = agent._state.stagnation_count = 4
    agent._state.refusals_in_a_row = 2

    assert agent._prefer_smart_model() is False

    agent._state.refusals_in_a_row = 1
    assert agent._prefer_smart_model() is True


def test_count_tokens_falls_back_without_encoding(agent_factory):
    agent = agent_factory()
    agent._encoding = None
    assert agent._count_tokens("x" * 40) == 10


def test_token_encoding_initializes_once_on_first_count(
    agent_factory,
    monkeypatch,
):
    agent = agent_factory()
    calls = 0

    class Encoding:
        def encode(self, text, disallowed_special):
            assert disallowed_special == ()
            return text.split()

    def initialize():
        nonlocal calls
        calls += 1
        return Encoding()

    monkeypatch.setattr(agent, "_init_tiktoken_encoding", initialize)

    assert calls == 0
    # The first count does not wait for the load: it estimates and starts it.
    assert agent._count_tokens("one two three") == len("one two three") // 4
    agent._encoding_loader.join(timeout=5)
    assert agent._count_tokens("one two three") == 3
    assert agent._count_tokens("four five") == 2
    assert calls == 1


def test_agent_construction_does_not_load_token_encoding(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        LocalAgent,
        "_init_tiktoken_encoding",
        staticmethod(
            lambda: (_ for _ in ()).throw(
                AssertionError("token encoding loaded eagerly")
            )
        ),
    )

    agent = LocalAgent(
        FakeLLMClient(),
        SafeExecutor(tmp_path),
        ui=NullUI(),
    )

    assert agent._encoding is agent_model._TOKEN_ENCODING_UNINITIALIZED


def test_trim_prompt_to_token_limit_keeps_head_and_tail(agent_factory):
    agent = agent_factory(max_context_tokens=20)
    agent._count_tokens = lambda text: len(text)
    prompt = "HEAD" + "b" * 1000

    trimmed = agent._trim_prompt_to_token_limit("system", prompt)

    assert "CONTEXT TRIMMED BY PRIORITY" in trimmed
    assert "HEAD" in trimmed
    assert trimmed.endswith("[CONTEXT TRIMMED BY PRIORITY]")


def test_call_model_uses_cache_and_non_streaming_completion(agent_factory, monkeypatch):
    agent = agent_factory(stream=False, cache_enabled=True, max_retries=1)
    client = FakeLLMClient(content='{"thought":"ok"}')
    agent.client = client
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)

    first = agent._call_model("gpt-test", _conversation("system", "user"))
    second = agent._call_model("gpt-test", _conversation("system", "user"))

    assert first == '{"thought":"ok"}'
    assert second == first
    assert len(client.requests) == 1
    assert client.requests[0]["response_format"] == {"type": "json_object"}


def test_call_model_streaming_collects_chunks(agent_factory):
    agent = agent_factory(stream=True, verbose=False)
    agent.client = FakeLLMClient(stream_chunks=['{"thought"', ':"ok"}'])

    content = agent._call_model_streaming("gpt-test", [{"role": "user", "content": "x"}])

    assert content == '{"thought":"ok"}'
    assert agent._last_chunk_count == 2
    assert agent._last_avg_chunk_size > 0


def test_create_json_completion_falls_back_without_response_format(agent_factory):
    agent = agent_factory()
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        if "response_format" in kwargs:
            raise RuntimeError("response_format is not supported")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    agent.client.chat.completions.create = create
    response = agent._create_json_completion("model", [{"role": "user", "content": "x"}])

    assert response.choices[0].message.content == "ok"
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


def test_create_json_completion_redacts_messages_before_provider(agent_factory):
    agent = agent_factory()
    synthetic = "sk-proj-" + "m" * 24
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="ok"))
            ]
        )

    agent.client.chat.completions.create = create
    agent._create_json_completion(
        "model",
        [{"role": "user", "content": f"use api_key={synthetic}"}],
    )

    assert synthetic not in str(calls)
    assert "[REDACTED]" in calls[0]["messages"][0]["content"]


def test_call_model_raises_after_non_retryable_error(agent_factory, monkeypatch):
    agent = agent_factory(stream=False, max_retries=2)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    synthetic = "sk-proj-" + "e" * 24

    def fail(**kwargs):
        raise ValueError(f"bad request Authorization: Bearer {synthetic}")

    agent.client.chat.completions.create = fail
    with pytest.raises(RuntimeError, match="Failed to get model response") as caught:
        agent._call_model("model", _conversation("system", "user"))
    assert synthetic not in str(caught.value)


def test_empty_account_402_is_not_retried_and_is_terminal(agent_factory, monkeypatch):
    agent = agent_factory(stream=False, max_retries=3)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("Error code: 402 - {'error': {'message': 'Insufficient Balance'}}")

    agent.client.chat.completions.create = fail
    with pytest.raises(RuntimeError, match="Failed to get model response") as caught:
        agent._call_model("model", _conversation("system", "user"))

    assert len(calls) == 1
    assert agent_runtime._is_terminal_model_error(str(caught.value))
    assert "insufficient balance or credits" in agent._normalize_error_for_model(str(caught.value))


def test_refused_chatgpt_sign_in_is_not_retried_and_is_terminal(agent_factory, monkeypatch):
    from kernel.providers.chatgpt_auth import ChatGPTAuthError

    agent = agent_factory(stream=False, max_retries=10)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise ChatGPTAuthError("ChatGPT authorization expired or was refused. Sign in again / Войдите в ChatGPT снова.")

    agent.client.chat.completions.create = fail
    with pytest.raises(RuntimeError, match="Failed to get model response") as caught:
        agent._call_model("model", _conversation("system", "user"))

    assert len(calls) == 1
    assert agent_runtime._is_terminal_model_error(str(caught.value))


def test_spent_subscription_allowance_is_not_retried_and_is_terminal(agent_factory, monkeypatch):
    agent = agent_factory(stream=False, max_retries=10)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("ChatGPT plan usage is unavailable or its limit was reached. "
                           "Check https://chatgpt.com/settings/usage / Проверьте лимиты подписки ChatGPT.")

    agent.client.chat.completions.create = fail
    with pytest.raises(RuntimeError, match="Failed to get model response") as caught:
        agent._call_model("model", _conversation("system", "user"))

    assert len(calls) == 1
    assert agent_runtime._is_terminal_model_error(str(caught.value))


class _ReasoningClient:
    """Streams reasoning deltas before the answer, like OpenRouter/Kimi do."""

    def __init__(self):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        deltas = [
            SimpleNamespace(content=None, reasoning="I should "),
            SimpleNamespace(content=None, reasoning="read the file."),
            SimpleNamespace(content='{"thought":"ok"}', reasoning=None),
        ]
        return [SimpleNamespace(choices=[SimpleNamespace(delta=delta)]) for delta in deltas]


def test_streaming_reasoning_reaches_the_live_thinking_panel(agent_factory):
    agent = agent_factory(stream=True, verbose=False)
    agent.client = _ReasoningClient()
    pushed: list[str] = []
    agent._ui.set_thinking = pushed.append

    content = agent._call_model_streaming("gpt-test", [{"role": "user", "content": "x"}])

    assert content == '{"thought":"ok"}'
    # Cleared for the new call, then filled, then sealed by the first answer token.
    assert pushed[0] == ""
    assert pushed[-1] == "I should read the file."


def test_streaming_reasoning_keeps_summary_headings_apart(agent_factory):
    deltas = [
        SimpleNamespace(content=None, reasoning_content="**A**"),
        SimpleNamespace(content=None, reasoning_content="**B**"),
        SimpleNamespace(content='{"thought":"ok"}', reasoning_content=None),
    ]
    agent = agent_factory(stream=True, verbose=False)
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: [SimpleNamespace(choices=[SimpleNamespace(delta=d)]) for d in deltas]
    )))
    pushed: list[str] = []
    agent._ui.set_thinking = pushed.append

    agent._call_model_streaming("gpt-test", [{"role": "user", "content": "x"}])

    assert pushed[-1] == "**A**\n\n**B**"


def test_action_call_clears_thinking_when_provider_streams_no_reasoning(agent_factory):
    agent = agent_factory(stream=True, verbose=False)
    agent.client = FakeLLMClient(stream_chunks=['{"thought"', ':"ok"}'])
    pushed: list[str] = []
    agent._ui.set_thinking = pushed.append

    agent._call_model_streaming("gpt-test", [{"role": "user", "content": "x"}])

    assert pushed == [""]


class _UsageCapturingUI(NullUI):
    def __init__(self):
        self.usages = []

    def print_usage(self, usage):
        self.usages.append(usage)


def _emit(agent, *, kind, input_tokens=9000):
    agent_model._emit_usage(
        agent,
        model="m",
        input_tokens=input_tokens,
        output_tokens=120,
        kind=kind,
    )
    return agent._ui.usages[-1]


def test_usage_reports_context_only_for_conversation_calls(agent_factory):
    agent = agent_factory(max_context_tokens=120000)
    agent._ui = _UsageCapturingUI()

    # The window holds the prompt and what the model wrote in answer to it.
    for kind in ("step", "chat"):
        usage = _emit(agent, kind=kind)
        assert usage["context_tokens"] == usage["input_tokens"] + usage["output_tokens"] == 9120

    # A plan or report call sends its own one-off prompt: it must not become
    # the conversation size, so the event repeats the conversation's value.
    for kind in ("plan", "report"):
        usage = _emit(agent, kind=kind, input_tokens=300)
        assert usage["context_tokens"] == 9120


def test_emit_usage_reports_estimated_unless_the_caller_vouches_for_the_provider(agent_factory):
    agent = agent_factory()
    agent._ui = _UsageCapturingUI()

    plain = _emit(agent, kind="chat")
    assert plain["usage_source"] == "estimated"
    assert "cache_read_tokens" not in plain and "cache_write_tokens" not in plain

    agent_model._emit_usage(
        agent, model="m", input_tokens=500, output_tokens=5, kind="step",
        cache_read_tokens=400, cache_write_tokens=0, usage_source="provider",
    )
    cached = agent._ui.usages[-1]
    assert cached["usage_source"] == "provider"
    assert (cached["cache_read_tokens"], cached["cache_write_tokens"]) == (400, 0)
    assert cached["input_tokens"] >= cached["cache_read_tokens"] + cached["cache_write_tokens"]


def test_usage_carries_the_limit_the_prompt_is_trimmed_to(agent_factory):
    agent = agent_factory(max_context_tokens=120000)
    agent._ui = _UsageCapturingUI()
    assert _emit(agent, kind="step")["context_limit"] == 120000

    freeflow = agent_factory(provider="freeflow")
    freeflow._ui = _UsageCapturingUI()
    assert _emit(freeflow, kind="step")["context_limit"] == 11000
    assert agent_model.context_token_limit(freeflow) == 11000


def test_context_limit_follows_the_active_model_not_the_configured_one(agent_factory):
    """Escalating fast -> smart mid-run changes the model, so it must change
    the budget: a 1M-model budget carried onto a 200k model is a hard 400."""
    agent = agent_factory(fast_model="claude-sonnet-5", provider="anthropic")
    big = agent_model.context_token_limit(agent)

    agent._state.selected_action_model = "claude-haiku-4-5"
    small = agent_model.context_token_limit(agent)

    assert small < big
    assert small < 200_000


def test_env_overrides_the_derived_context_limit(agent_factory, monkeypatch):
    agent = agent_factory(fast_model="gpt-5.4-mini")
    monkeypatch.setenv("AGENT_MAX_CONTEXT_TOKENS", "40000")
    assert agent_model.context_token_limit(agent) == 40000


# ── a model sized wrong is corrected by the provider, not fatal ─────────────

def test_context_overflow_is_classified():
    for message in (
        "Input tokens exceed the configured limit of 272,000 tokens",
        "prompt is too long: 1050000 tokens > 1000000 maximum",
        "This model's maximum context length is 128000 tokens",
        "context_length_exceeded",
    ):
        assert agent_model.is_context_overflow_error(RuntimeError(message))

    assert not agent_model.is_context_overflow_error(RuntimeError("rate limit reached"))
    assert not agent_model.is_context_overflow_error(RuntimeError("invalid api key"))


def test_overflow_shrinks_the_budget_and_retries_instead_of_failing(
    agent_factory, monkeypatch
):
    """Model ids come from /v1/models, so a size guess can be wrong.

    The provider's rejection is the only authority on the real limit: it must
    lower the budget for that model and re-send, not break the step.
    """
    from kernel.context.context_budget import learned_budget_for, reset_learned_budgets

    reset_learned_budgets()
    monkeypatch.delenv("AGENT_MAX_CONTEXT_TOKENS", raising=False)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    try:
        agent = agent_factory(
            fast_model="gpt-6-terra", stream=False, cache_enabled=False, max_retries=3
        )
        agent._count_tokens = lambda text: len(text)

        attempts: list[int] = []

        def flaky(model, messages, **kwargs):
            sent = sum(len(message["content"]) for message in messages)
            attempts.append(sent)
            if len(attempts) == 1:
                raise RuntimeError(
                    "Input tokens exceed the configured limit of 272,000 tokens"
                )
            return FakeLLMClient(content='{"thought":"ok"}').chat.completions.create(
                model=model, messages=messages
            )

        monkeypatch.setattr(agent, "_create_json_completion", flaky)

        content = agent._call_model("gpt-6-terra", _conversation("system", "u" * 900_000))

        assert content == '{"thought":"ok"}'
        assert len(attempts) == 2
        assert attempts[1] < attempts[0]
        assert learned_budget_for("gpt-6-terra") is not None
        assert agent_model.context_token_limit(agent) == learned_budget_for("gpt-6-terra")
    finally:
        reset_learned_budgets()


def test_a_learned_rejection_outranks_an_explicit_override(agent_factory, monkeypatch):
    """Otherwise the retry resends exactly the prompt that was just refused."""
    from kernel.context.context_budget import note_input_overflow, reset_learned_budgets

    reset_learned_budgets()
    monkeypatch.delenv("AGENT_MAX_CONTEXT_TOKENS", raising=False)
    try:
        agent = agent_factory(fast_model="gpt-6-terra", max_context_tokens=900_000)
        assert agent_model.context_token_limit(agent) == 900_000

        note_input_overflow("gpt-6-terra", 500_000)
        assert agent_model.context_token_limit(agent) == 300_000

        monkeypatch.setenv("AGENT_MAX_CONTEXT_TOKENS", "1500000")
        assert agent_model.context_token_limit(agent) == 300_000
    finally:
        reset_learned_budgets()


# ── the trimmer must actually deliver what it promises ──────────────────────

_CONTENT_SHAPES = {
    "prose": "the quick brown fox jumps over the lazy dog ",
    # Cyrillic and code are far denser per character than prose. A trimmer that
    # assumes a fixed chars-per-token ratio silently overshoots on both, and
    # source code is most of what Kvist puts in a prompt.
    "cyrillic": "быстрая коричневая лиса прыгает через ленивую собаку ",
    "code": "def f(x):\n    return x + 1\n",
    "json": '{"path": "a/b.py", "content": "x"},\n',
    "minified": "a" * 400,
}


@pytest.mark.parametrize("shape", sorted(_CONTENT_SHAPES))
@pytest.mark.parametrize("budget", [1_200, 4_000, 30_000])
def test_trimmed_prompt_actually_fits_the_budget(agent_factory, shape, budget):
    """The property the whole trimmer exists for, checked against the real
    tokenizer rather than the estimate the trimmer used to trust.

    With a fixed 4-chars-per-token assumption a code-heavy prompt came back
    almost three times over budget — measured as fitting, refused by the API.
    """
    agent = agent_factory(max_context_tokens=budget)
    agent._state.recent_result_details = [
        "Detailed recent action data:\n" + _CONTENT_SHAPES[shape] * 3_000
    ]
    system_prompt = "You are a coding agent.\n" * 20
    prompt = agent._build_runtime_prompt("проверь файл", 4)

    trimmed = agent._trim_prompt_to_token_limit(system_prompt, prompt)

    total = agent._count_tokens(system_prompt) + agent._count_tokens(trimmed)
    assert total <= budget, f"{shape}: {total} tokens against a {budget} budget"


def test_trimming_keeps_the_sections_the_model_cannot_work_without(agent_factory):
    """Fitting the budget by discarding the task would be a useless kind of
    correct."""
    agent = agent_factory(max_context_tokens=2_000)
    agent._state.recent_result_details = ["Detailed recent action data:\n" + "x=1\n" * 20_000]
    agent._state.pending_instruction = "Your finish was not accepted as done. REASON_MARKER"

    trimmed = agent._trim_prompt_to_token_limit("system", agent._build_runtime_prompt("СДЕЛАЙ ЭТО", 2))

    assert "СДЕЛАЙ ЭТО" in trimmed
    assert "REASON_MARKER" in trimmed


def test_an_untrimmed_prompt_is_returned_untouched(agent_factory):
    """A prompt inside the budget must not be marked as trimmed — the marker is
    how a reader tells a whole prompt from a cut one."""
    agent = agent_factory(max_context_tokens=500_000)

    prompt = agent._build_runtime_prompt("small task", 1)
    trimmed = agent._trim_prompt_to_token_limit("system", prompt)

    assert trimmed == prompt
    assert "CONTEXT TRIMMED" not in trimmed


def test_section_truncation_respects_the_real_token_cost(agent_factory):
    """Directly on the helper: the same character count costs very different
    numbers of tokens, and the target is expressed in tokens."""
    agent = agent_factory()
    for text in ("word " * 4_000, "слово " * 4_000, "x=1;\n" * 4_000):
        section = "Header:\n" + text
        out = agent_model._truncate_section_text(section, 300, agent._count_tokens)
        assert agent._count_tokens(out) <= 300
        assert out.startswith("Header:")


# ── an overflow must be told apart from a rate limit ────────────────────────

@pytest.mark.parametrize(
    "message",
    [
        "Rate limit reached for gpt-5.6-luna: Limit 200000 tokens per min",
        "429 Too Many Requests: retry after 20s",
        "Request too large for model on tokens per min (TPM): Limit 30000",
        "rate_limit_exceeded: you exceeded your current quota",
        # The dangerous one: a relayed throughput error that also carries the
        # exact wording of a context overflow. Marker matching alone reads this
        # as "your prompt is too big" and shrinks the budget permanently.
        "Rate limit reached for model on tokens per minute (TPM): Limit 30000, "
        "Requested 35000. Please reduce the length of the messages and try again in 12s.",
    ],
)
def test_a_rate_limit_is_not_mistaken_for_an_overflow(message):
    """Both are 'about tokens' and phrased alike, but the cures are opposite.

    Reading a rate limit as an overflow permanently shrinks the model's budget
    for the session *and* skips the backoff sleep, so Kvist hammers the
    provider with a crippled context.
    """
    assert not agent_model.is_context_overflow_error(RuntimeError(message))


@pytest.mark.parametrize(
    "message",
    [
        "Input tokens exceed the configured limit of 272,000 tokens",
        "prompt is too long: 1050000 tokens > 1000000 maximum",
        "This model's maximum context length is 128000 tokens",
        "context_length_exceeded",
        "Please reduce the length of the messages",
        # Numbers that merely look like status codes or throughput limits must
        # not disarm the classifier: over-broad rate-limit markers would leave
        # a genuine overflow unrecognised and the step dead.
        "This model's maximum context length is 429000 tokens (request id req_429ab)",
    ],
)
def test_a_real_overflow_is_recognised(message):
    assert agent_model.is_context_overflow_error(RuntimeError(message))


def test_overflow_does_not_resend_an_identical_prompt(agent_factory, monkeypatch):
    """A retry that cannot shrink is a retry that buys the same rejection.

    The prompt may be unshrinkable: the system prompt is never trimmed, and a
    learned cap is keyed to the model that was refused, which is not
    necessarily the one whose budget the trimmer consults.
    """
    from kernel.context.context_budget import reset_learned_budgets

    reset_learned_budgets()
    monkeypatch.delenv("AGENT_MAX_CONTEXT_TOKENS", raising=False)
    monkeypatch.setattr(agent_model.time, "sleep", lambda _: None)
    try:
        agent = agent_factory(stream=False, cache_enabled=False, max_retries=4)
        sent: list[str] = []

        def always_overflows(model, messages, **kwargs):
            sent.append("".join(message["content"] for message in messages))
            raise RuntimeError("prompt is too long: too many input tokens")

        monkeypatch.setattr(agent, "_create_json_completion", always_overflows)

        with pytest.raises(Exception):
            agent._call_model("gpt-5.6-luna", _conversation("S" * 400_000, "u" * 40_000))

        assert len(sent) == len(set(sent)), "the same prompt was sent twice"
    finally:
        reset_learned_budgets()


def test_json_mode_rejection_keeps_the_rest_of_the_request_and_warns():
    """Losing JSON mode must cost only JSON mode, and must not be silent.

    The bare fallback rebuilds the request from scratch, dropping the timeout,
    usage reporting and reasoning kwargs along with response_format. Try the
    narrowed retry first so a provider that refuses only that parameter keeps
    everything else.
    """
    from kernel.agent import agent_model
    from types import SimpleNamespace

    attempts: list[dict] = []
    warnings: list[str] = []

    class Completions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if "response_format" in kwargs:
                raise RuntimeError("response_format is not supported by this model")
            return "ok"

    agent = SimpleNamespace(
        config=SimpleNamespace(
            provider="deepseek",
            model_temperature=0.0,
            api_timeout=30,
            reasoning_effort="medium",
        ),
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
        llm_session_id="test",
        _ui=SimpleNamespace(
            print_error=warnings.append,
            debug_print=lambda *a, **k: None,
        ),
    )

    result = agent_model._create_json_completion(
        agent, "deepseek-reasoner", [{"role": "user", "content": "hi"}]
    )

    assert result == "ok"
    assert len(attempts) == 2, "expected one rejected attempt and one narrowed retry"
    assert "response_format" in attempts[0]
    retry = attempts[1]
    assert "response_format" not in retry
    # Everything unrelated to the refused parameter survives.
    assert retry["timeout"] == 30
    assert retry["reasoning_effort"] == "high"
    assert warnings, "dropping JSON mode must be surfaced, not silent"


def test_cached_json_mode_rejection_still_falls_through_to_a_temperature_error():
    """A step that skips the known-rejected response_format attempt must still
    reach the bare fallback tier when a *different* kwarg is refused next.

    Regression: the cache-hit path once returned straight from the narrowed
    retry, bypassing the tier that strips ``temperature`` for models (o1/o3
    and similar) that fix it to 1 and error on any other value — so a model
    that failed both checks crashed every step after the first instead of
    recovering on the bare fallback like a fresh rejection does.
    """
    from kernel.agent import agent_model
    provider = "openai"
    model = "gpt-6-astra-regression"
    agent_model._JSON_MODE_UNSUPPORTED.add((provider, model))

    attempts: list[dict] = []

    class Completions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if "temperature" in kwargs:
                raise RuntimeError(
                    "Unsupported value: 'temperature' does not support 0.1 "
                    "with this model. Only the default (1) value is supported."
                )
            return "ok"

    agent = SimpleNamespace(
        config=SimpleNamespace(
            provider=provider,
            model_temperature=0.1,
            api_timeout=30,
            reasoning_effort="medium",
        ),
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
        llm_session_id="test",
        _ui=SimpleNamespace(
            print_error=lambda *a, **k: None,
            debug_print=lambda *a, **k: None,
        ),
    )

    result = agent_model._create_json_completion(
        agent, model, [{"role": "user", "content": "hi"}]
    )

    assert result == "ok"
    assert all("response_format" not in call for call in attempts)
    assert "temperature" not in attempts[-1]
    assert (provider, model) in agent_model._TEMPERATURE_UNSUPPORTED


def test_json_mode_warning_prints_once_per_run_not_once_per_step():
    """The rejection is cached at process scope, but the warning should not
    repeat on every step of the same run once the run has already seen it —
    only a fresh run (a fresh RunState) earns a fresh warning.
    """
    from kernel.agent import agent_model
    from kernel.agent.agent_state import RunState

    provider = "openai"
    model = "gpt-6-astra-dedup"

    class Completions:
        def create(self, **kwargs):
            if "response_format" in kwargs:
                raise RuntimeError("response_format is not supported by this model")
            return "ok"

    warnings: list[str] = []
    agent = SimpleNamespace(
        config=SimpleNamespace(
            provider=provider,
            model_temperature=0.1,
            api_timeout=30,
            reasoning_effort="medium",
        ),
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
        llm_session_id="test",
        _ui=SimpleNamespace(
            print_error=warnings.append,
            debug_print=lambda *a, **k: None,
        ),
        _state=RunState(),
    )

    agent_model._create_json_completion(agent, model, [{"role": "user", "content": "1"}])
    agent_model._create_json_completion(agent, model, [{"role": "user", "content": "2"}])
    assert len(warnings) == 1, "second step of the same run must stay silent"

    agent._state = RunState()
    agent_model._create_json_completion(agent, model, [{"role": "user", "content": "3"}])
    assert len(warnings) == 2, "a new run must warn again"


def _reasoning_agent(tmp_path, provider):
    notices: list[tuple] = []
    errors: list[str] = []
    debug: list[str] = []
    agent = SimpleNamespace(
        config=SimpleNamespace(provider=provider, reasoning_effort="max"),
        executor=SimpleNamespace(workspace=tmp_path),
        _ui=SimpleNamespace(
            print_error=errors.append,
            print_notice=lambda *args: notices.append(args),
            debug_print=debug.append,
        ),
    )
    return agent, notices, errors, debug


def test_manual_provider_reasoning_rejection_is_silent_for_the_person(tmp_path):
    """Optional effort controls must not surface on gateways: they are logged, not shown."""
    agent, notices, errors, _debug = _reasoning_agent(tmp_path, "anymodel")

    agent_model._warn_reasoning_unsupported(agent, ("anymodel", "mimo"))

    assert notices == [] and errors == []


def test_reasoning_rejection_is_one_quiet_line_not_an_error(tmp_path):
    agent, notices, errors, _debug = _reasoning_agent(tmp_path, "anthropic")

    agent_model._warn_reasoning_unsupported(agent, ("anthropic", "claude-haiku-5-5"))

    assert errors == []
    assert len(notices) == 1 and "\n" not in notices[0][0]
    assert "Модель не приняла этот уровень размышлений, запрос ушёл без него" in notices[0][0]


def test_reasoning_rejection_text_reaches_the_file_log_without_the_key(tmp_path):
    import json

    agent, _notices, _errors, _debug = _reasoning_agent(tmp_path, "anthropic")
    secret = "sk-ant-api03-" + "A1b2C3d4E5" * 4

    agent_model._record_reasoning_rejection(
        agent,
        RuntimeError(f"Anthropic bad request: thinking.budget_tokens is not supported (key {secret})"),
        ("anthropic", "claude-haiku-5-5"),
    )

    log = tmp_path / agent_model.REASONING_REJECTION_LOG
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["provider"] == "anthropic" and entry["model"] == "claude-haiku-5-5"
    assert "thinking.budget_tokens is not supported" in entry["error"]
    assert secret not in log.read_text(encoding="utf-8")


_PRICE_FIXTURE = {
    "claude-sonnet-5": {"provider": "anthropic", "input": 2.0, "output": 10.0, "cache_read": 0.2, "cache_write": 2.5},
}


def test_emit_usage_prices_each_call_with_the_agents_provider(agent_factory, monkeypatch):
    from kernel.llm import pricing

    monkeypatch.setattr(pricing, "_table", lambda: _PRICE_FIXTURE)
    agent = agent_factory(provider="anthropic")
    agent._ui = _UsageCapturingUI()

    agent_model._emit_usage(
        agent, model="claude-sonnet-5", input_tokens=1000, output_tokens=50, kind="step",
        cache_read_tokens=600, cache_write_tokens=100, usage_source="provider",
    )
    priced = agent._ui.usages[-1]
    agent_model._emit_usage(agent, model="claude-nope", input_tokens=1000, output_tokens=50, kind="step")
    unpriced = agent._ui.usages[-1]

    assert priced["cost_usd"] == pytest.approx(0.00147)
    assert priced["cost_approx"] is False
    assert "cost_usd" not in unpriced and "cost_approx" not in unpriced


def test_model_call_survives_missing_price_table(agent_factory, monkeypatch, tmp_path, caplog):
    from kernel.llm import pricing

    monkeypatch.setattr(pricing, "_TABLE_PATH", tmp_path / "missing.json")
    pricing._table.cache_clear()
    agent = agent_factory(stream=False, cache_enabled=False, max_retries=1)
    agent.client = FakeLLMClient(content='{"thought":"ok"}')
    agent.config.provider = "openai"
    agent._ui = _UsageCapturingUI()
    try:
        with caplog.at_level("DEBUG", logger=pricing.__name__):
            assert agent._call_model("gpt-test", _conversation("system", "user")) == '{"thought":"ok"}'
            assert agent._call_model("gpt-test", _conversation("system", "user")) == '{"thought":"ok"}'
            assert pricing.lookup_max_output_tokens("anthropic", "claude-test") == 8192
        assert agent._ui.usages and "cost_usd" not in agent._ui.usages[-1]
        assert sum("Model price table unavailable" in r.message for r in caplog.records) == 1
    finally:
        pricing._table.cache_clear()


@pytest.mark.parametrize("content", ["{", '{"models": []}', '{"models": {"bad": {}}}'])
def test_invalid_table_returns_unpriced_and_fallback(tmp_path, monkeypatch, content):
    from kernel.llm import pricing

    path = tmp_path / "prices.json"
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(pricing, "_TABLE_PATH", path)
    pricing._table.cache_clear()
    try:
        assert pricing.lookup_price("openai", "gpt-5") is None
        assert pricing.lookup_max_output_tokens("openai", "gpt-5") == 8192
    finally:
        pricing._table.cache_clear()


class _WaitingAgent:
    def __init__(self, cancelled=False, answer=None, language="en"):
        import threading
        from types import SimpleNamespace
        self._cancel_event = threading.Event()
        if cancelled:
            self._cancel_event.set()
        self.shown, self.asked = [], []
        ui = SimpleNamespace(print_result=self.shown.append)
        if answer is not None:
            ui.ask_choice = lambda title, options: self.asked.append((title, options)) or answer
        self._ui = ui
        self._state = SimpleNamespace(response_language=language)


def _limit(seconds_from_now, window):
    import time
    from kernel.providers.chatgpt_client import UsageLimitReached
    return UsageLimitReached(int(time.time()) + seconds_from_now, window)


def test_a_spent_five_hour_window_is_waited_out_with_a_message_about_escape(monkeypatch):
    from kernel.agent import agent_model
    agent = _WaitingAgent(language="ru")
    waits = []
    monkeypatch.setattr(agent._cancel_event, "wait", lambda seconds: waits.append(seconds) or False)
    assert agent_model.wait_out_usage_limit(agent, _limit(3600, 300)) is True
    assert 3600 < waits[0] <= 3600 + agent_model._USAGE_WAIT_MARGIN_SECONDS
    assert agent.asked == []
    assert "Автопродление" in agent.shown[0] and "Escape" in agent.shown[0] and "/provider" in agent.shown[0]


def test_a_weekly_limit_close_to_its_reset_asks_before_waiting(monkeypatch):
    from kernel.agent import agent_model
    agent = _WaitingAgent(answer="wait")
    monkeypatch.setattr(agent._cancel_event, "wait", lambda seconds: False)
    assert agent_model.wait_out_usage_limit(agent, _limit(5 * 3600, 10080)) is True
    assert "weekly" in agent.asked[0][0] and "5 h" in agent.asked[0][0]


def test_declining_the_weekly_wait_leaves_the_error_to_stop_the_run():
    from kernel.agent import agent_model
    assert agent_model.wait_out_usage_limit(_WaitingAgent(answer="stop"), _limit(5 * 3600, 10080)) is False


def test_a_weekly_limit_with_nobody_to_ask_is_not_waited_for():
    from kernel.agent import agent_model
    assert agent_model.wait_out_usage_limit(_WaitingAgent(), _limit(5 * 3600, 10080)) is False


@pytest.mark.parametrize("limit_args", [(None, None), (2 * 24 * 3600, 10080)])
def test_an_unknown_or_distant_reset_is_not_waited_for(limit_args):
    from kernel.agent import agent_model
    from kernel.providers.chatgpt_client import UsageLimitReached
    seconds, window = limit_args
    error = UsageLimitReached() if seconds is None else _limit(seconds, window)
    agent = _WaitingAgent(answer="wait")
    assert agent_model.wait_out_usage_limit(agent, error) is False
    assert agent.shown == [] and agent.asked == []


def test_cancelling_during_the_usage_wait_stops_the_run():
    from kernel.agent import agent_model
    from kernel.agent.agent_state import RunCancelled
    with pytest.raises(RunCancelled):
        agent_model.wait_out_usage_limit(_WaitingAgent(cancelled=True), _limit(3600, 300))


def test_a_long_text_is_counted_once(agent_factory):
    agent = agent_factory()
    counted = []

    class Encoding:
        def encode(self, text, disallowed_special=()):
            counted.append(text)
            return list(text.split())

    agent._encoding = Encoding()
    long_text = "word " * 100
    short_text = "word " * 3

    assert agent._count_tokens(long_text) == agent._count_tokens(long_text) == 100
    assert agent._count_tokens(short_text) == agent._count_tokens(short_text) == 3
    assert counted == [long_text, short_text, short_text]
