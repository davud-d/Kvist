from __future__ import annotations

from kernel.agent import system_prompt

import json
import time
from types import SimpleNamespace
from typing import get_args

import pytest

from kernel.agent import agent_model
from kernel.agent.native_tools import (
    decode_arguments,
    ACTION_TOOLS,
    ELIDED_OUTPUT,
    OPENING_NOTE,
    announce_tools,
    request_messages,
    NativeTurn,
    READONLY_TOOLS,
    ToolCall,
    assistant_message,
    calls_from_turn,
    close_open_calls,
    compact_history,
    native_role_prompt,
    opening_note,
    tools_for_role,
)
from kernel.llm.anthropic_wire import THINKING_KEY, history_to_anthropic
from kernel.providers.chatgpt_client import _input
from kernel.protocol.parser import CommandValidationError, build_command
from kernel.protocol.protocol import ActionType


def _call(call_id: str, name: str, **args) -> SimpleNamespace:
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _response(content: str = "", calls: list | None = None, reasoning: str | None = None) -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=calls or None, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _probe_answer(request: dict) -> SimpleNamespace:
    """The ping call, then plain words once its result came back."""
    if request["messages"][-1]["role"] == "tool":
        return _response("ok")
    return _response(calls=[_call("probe", "ping", ok=True)])


class ScriptedClient:
    """Answers the probe with a ping call, then plays scripted native turns."""

    def __init__(self, turns: list):
        self.turns = list(turns)
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        if kwargs["tools"][0]["function"]["name"] == "ping":
            return _probe_answer(kwargs)
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
    monkeypatch.setattr(agent_model, "_NATIVE_TOOL_SUPPORT", {})
    monkeypatch.delenv("AGENT_NATIVE_TOOLS", raising=False)


def _native_agent(agent_factory, turns: list):
    agent = agent_factory(max_steps=10, stream=False)
    agent.client = ScriptedClient(turns)
    agent._state.response_language = "en"
    return agent


def test_native_plan_tools_update_then_cancel_preserving_file_edits(agent_factory):
    agent = _native_agent(agent_factory, [
        _response(calls=[_call("edit", "edit_plan", plan="Revised working plan")]),
        _response(calls=[_call("cancel", "cancel_plan", reason="The person asked to cancel")]),
    ])
    path = agent.executor.workspace / "existing.py"
    path.write_text("existing edits\n")
    agent._state.files_changed = ["existing.py"]
    agent._state.current_agent_role = "coder"
    agent._save_checkpoint("Fix existing.py", 2)

    assert agent.run("Cancel the current task", routed_role="universal") == "Task cancelled. The person asked to cancel"
    assert agent._state.approved_plan == "Revised working plan"
    assert agent._state.files_changed == ["existing.py"]
    assert path.read_text() == "existing edits\n"
    assert agent._peek_checkpoint() is None
    requests = [r for r in agent.client.requests if r["tools"][0]["function"]["name"] != "ping"]
    names = {t["function"]["name"] for t in requests[0]["tools"]}
    assert {"edit_plan", "cancel_plan"} <= names
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "edit" for m in requests[1]["messages"])


def test_silent_thinking_counts_only_when_it_is_long_enough():
    assert agent_model._thinking_seconds(20.0, reasoning_shown=False) == 20.0
    assert agent_model._thinking_seconds(1.2, reasoning_shown=False) == 0.0
    assert agent_model._thinking_seconds(1.2, reasoning_shown=True) == 1.2


def test_every_action_has_a_tool_definition():
    from kernel.agent.native_tools import INTERNAL_ACTIONS

    assert set(ACTION_TOOLS) == set(get_args(ActionType)) - INTERNAL_ACTIONS


def test_tools_follow_the_role_prompt_allowed_actions():
    coder = {tool["function"]["name"] for tool in tools_for_role(system_prompt._load_role_prompt("coder"))}
    reader = {tool["function"]["name"] for tool in tools_for_role(system_prompt._load_role_prompt("reader"))}

    assert {"write_file", "replace_in_file", "run_shell", "refuse"} <= coder
    # Plain text ends the turn; there is no finishing tool.
    assert not coder & {"final_answer", "report_to_user"}
    assert not reader & {"write_file", "append_file", "replace_in_file"}
    assert "read_file" in reader


@pytest.mark.parametrize("role", ["coder", "devops", "reader"])
def test_native_role_prompt_drops_the_json_protocol(role):
    original = system_prompt._load_role_prompt(role)
    native = native_role_prompt(original, system_prompt._load_native_channel_section())

    assert "response channel: tool calls" in native
    assert "Return only one valid JSON object" not in native
    assert "No chat" not in native
    assert "RESPONSE FORMAT ==" not in native
    assert "EXAMPLES ==" not in native
    assert "ARGS SCHEMAS ==" not in native
    assert "allowed actions ==" in native
    assert "UNTRUSTED" in native  # the rest of the prompt survives


def _commands(turn: NativeTurn) -> list:
    return [
        build_command(call, text=turn.content, batch_id="b", plan_step="inspect", language="en")
        for call in calls_from_turn(turn)
    ]


def test_calls_become_call_requests_in_order():
    turn = NativeTurn(
        content="Reading the installer",
        tool_calls=[
            ToolCall("c1", "read_file", json.dumps({"path": "installer/install.py"})),
            ToolCall("c2", "search_code", json.dumps({"query": "vsix"})),
        ],
    )

    commands = _commands(turn)

    assert [command.action.type for command in commands] == ["read_file", "search_code"]
    assert [command.call_id for command in commands] == ["c1", "c2"]
    assert commands[0].text == "Reading the installer"
    assert [command.action.description for command in commands] == [
        "Read file installer/install.py",
        'Search in files "vsix"',
    ]


def test_read_file_offers_a_line_range_and_passes_it_on():
    tools = {tool["function"]["name"]: tool["function"] for tool in tools_for_role(system_prompt._load_role_prompt("coder"))}
    parameters = tools["read_file"]["parameters"]

    assert set(parameters["properties"]) == {"path", "start_line", "end_line", "stage"}
    assert parameters["required"] == ["path"]

    turn = NativeTurn(
        "", tool_calls=[ToolCall("c1", "read_file", json.dumps({"path": "a.py", "start_line": 5, "end_line": 9}))]
    )

    assert _commands(turn)[0].action.args == {"path": "a.py", "start_line": 5, "end_line": 9}


def test_argumentless_tools_ask_for_a_purpose_and_drop_it_before_running():
    tools = {tool["function"]["name"]: tool["function"] for tool in tools_for_role(system_prompt._load_role_prompt("coder"))}

    assert tools["git_status"]["parameters"]["required"] == ["purpose"]
    assert tools["git_diff"]["parameters"]["required"] == ["purpose"]
    assert "purpose" not in tools["read_file"]["parameters"]["properties"]

    turn = NativeTurn("", tool_calls=[ToolCall("c1", "git_status", json.dumps({"purpose": "see what changed"}))])

    assert _commands(turn)[0].action.args == {}


def test_shell_asks_for_a_purpose_that_becomes_its_label():
    tools = {tool["function"]["name"]: tool["function"] for tool in tools_for_role(system_prompt._load_role_prompt("coder"))}

    assert tools["run_shell"]["parameters"]["required"] == ["command", "purpose"]
    turn = NativeTurn("", tool_calls=[ToolCall("c1", "run_shell", json.dumps({"command": ["pytest"], "purpose": "run the parser tests"}))])

    (command,) = _commands(turn)
    assert command.action.args == {"command": ["pytest"]}
    assert command.action.description == "run the parser tests"


def test_bad_arguments_cost_only_their_own_call():
    calls = calls_from_turn(
        NativeTurn(
            "",
            tool_calls=[
                ToolCall("c1", "read_file", "{not json"),
                ToolCall("c2", "read_file", json.dumps({"path": "a.py"})),
            ],
        )
    )

    assert "not valid JSON" in calls[0].error and calls[0].arguments is None
    assert (calls[1].arguments, calls[1].error) == ({"path": "a.py"}, "")
    with pytest.raises(CommandValidationError):
        build_command(calls[0], text="", batch_id="b", plan_step="inspect", language="en")


def test_registry_marks_only_side_effect_free_tools_readonly():
    assert READONLY_TOOLS == {
        "read_file", "read_multiple_files", "list_dir", "list_tree",
        "find_files", "search_code", "web_search", "fetch_url",
    }


def test_compaction_elides_oldest_tool_output_first():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {"role": "tool", "tool_call_id": "a", "content": "x " * 500},
        {"role": "tool", "tool_call_id": "b", "content": "y " * 500},
    ]

    elided = compact_history(messages, lambda text: len(text.split()), budget=600)

    assert elided == 1
    assert messages[2]["content"] == ELIDED_OUTPUT
    assert messages[3]["content"].startswith("y")


def test_elision_frees_headroom_so_the_next_steps_only_append():
    messages: list[dict] = [{"role": "system", "content": "s"}]
    for index in range(10):
        messages.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": str(index), "type": "function", "function": {"name": "f", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": str(index), "content": "x " * 100})
    count = lambda text: len(text.split())

    assert compact_history(messages, count, budget=900) == 4
    messages.append({"role": "tool", "tool_call_id": "next", "content": "y " * 100})

    assert compact_history(messages, count, budget=900) == 0


_HELD = {"provider": "anthropic", "model": "claude-sonnet-5-5", "blocks": [{"type": "redacted_thinking", "data": "x"}]}


def _messages_with_blocks() -> list[dict]:
    return [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}], THINKING_KEY: _HELD},
        {"role": "tool", "tool_call_id": "a", "content": "x " * 500},
    ]


def test_eliding_an_output_drops_every_stored_thinking_block():
    messages = _messages_with_blocks()

    assert compact_history(messages, lambda text: len(text.split()), budget=100) == 1

    assert all(THINKING_KEY not in message for message in messages)


def test_a_conversation_that_fits_keeps_its_thinking_blocks():
    messages = _messages_with_blocks()

    assert compact_history(messages, lambda text: len(text.split()), budget=10_000) == 0

    assert messages[2][THINKING_KEY] == _HELD


def test_a_turn_with_blocks_puts_them_on_its_message_under_the_key_with_their_origin():
    turn = NativeTurn(content="", thinking_blocks=_HELD["blocks"], thinking_origin=("anthropic", "claude-sonnet-5-5"))

    assert assistant_message(turn)[THINKING_KEY] == _HELD
    assert THINKING_KEY not in assistant_message(NativeTurn(content="", thinking_blocks=_HELD["blocks"]))
    assert THINKING_KEY not in assistant_message(NativeTurn(content=""))


def test_open_calls_of_the_last_turn_are_answered_and_answered_ones_are_left():
    calls = [{"id": name, "type": "function", "function": {"name": "f", "arguments": "{}"}} for name in ("a", "b", "c")]
    messages = [
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": "b", "content": "done"},
    ]

    assert close_open_calls(messages, "lost") == 2
    assert [(m["tool_call_id"], m["content"]) for m in messages[2:]] == [("b", "done"), ("a", "lost"), ("c", "lost")]
    assert close_open_calls(messages, "lost") == 0


def test_probe_decides_support_once_per_process(agent_factory):
    agent = _native_agent(agent_factory, [])

    assert agent_model.native_tools_supported(agent, "m") is True
    assert agent_model.native_tools_supported(agent, "m") is True
    assert len(agent.client.requests) == 2  # the call, then its result sent back


def test_probe_answered_in_prose_means_no_support(agent_factory):
    agent = agent_factory(max_steps=1)  # FakeLLMClient answers with text

    assert agent_model.native_tools_supported(agent, "m") is False


def test_kill_switch_skips_the_probe(agent_factory, monkeypatch):
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    agent = _native_agent(agent_factory, [])

    assert agent_model.native_tools_supported(agent, "m") is False
    assert agent.client.requests == []


def test_opening_note_gives_the_russian_example_only_to_a_russian_request():
    assert opening_note("en") == OPENING_NOTE
    assert not any("\u0400" <= ch <= "\u04ff" for ch in opening_note("en"))
    assert opening_note("ru").startswith(OPENING_NOTE)
    assert "я прочитала" in opening_note("ru")


def test_native_run_keeps_one_conversation_and_answers_every_call(agent_factory):
    turns = [
        _response("Reading a.py", [_call("c1", "read_file", path="a.py")], reasoning="think one"),
        _response("Done reading.", []),
    ]
    agent = _native_agent(agent_factory, turns)
    (agent.executor.workspace / "a.py").write_text("MARKER = 1\n", encoding="utf-8")

    result = agent._run_loop("read a.py", start_step=1)

    assert result == "Done reading."
    second_call = agent.client.requests[-1]["messages"]
    assert second_call[0]["role"] == "system" and "<response_channel_tool_calls>" in second_call[0]["content"]
    assert second_call[1]["content"].endswith(OPENING_NOTE)
    assert second_call[2]["tool_calls"][0]["id"] == "c1"
    assert second_call[2]["reasoning_content"] == "think one"
    assert second_call[3]["role"] == "tool" and second_call[3]["tool_call_id"] == "c1"
    assert "MARKER = 1" in second_call[3]["content"]
    assert "response_format" not in agent.client.requests[-1]


def test_a_failed_read_does_not_stop_the_next_one(agent_factory):
    turns = [
        _response("", [_call("c1", "read_file", path="missing.py"), _call("c2", "read_file", path="b.py")]),
        _response("Stopping.", []),
    ]
    agent = _native_agent(agent_factory, turns)
    (agent.executor.workspace / "b.py").write_text("B = 2\n", encoding="utf-8")

    agent._run_loop("read files", start_step=1)

    answers = [m for m in agent.client.requests[-1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in answers] == ["c1", "c2"]
    assert 'call_id="c1"' in answers[0]["content"] and '"ok": false' in answers[0]["content"]
    assert 'call_id="c2"' in answers[1]["content"] and "B = 2" in answers[1]["content"]


def test_rejected_tools_fall_back_to_the_json_protocol(agent_factory):
    agent = _native_agent(agent_factory, [RuntimeError("Error code: 400 - tools is not supported for this model")])
    json_answer = {
        "thought": "t", "plan_step": "done", "user_message": "m",
        "actions": [{"type": "final_answer", "args": {"message": "Fell back.", "outcome": "incomplete"}}],
    }
    agent._call_action_model = lambda prompt: json.dumps(json_answer)

    result = agent._run_loop("anything", start_step=1)

    assert result == "Fell back."
    assert agent._state.native_tools is False
    assert agent_model.native_tools_supported(agent, agent._state.selected_action_model) is False


def test_streamed_tool_call_fragments_are_reassembled(agent_factory):
    agent = agent_factory(max_steps=1)

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    def fragment(index, call_id=None, name=None, arguments=None):
        return SimpleNamespace(index=index, id=call_id, function=SimpleNamespace(name=name, arguments=arguments))

    stream = [
        chunk(reasoning_content="let me look", content=None, tool_calls=None),
        chunk(content="Looking", tool_calls=None),
        chunk(content=None, tool_calls=[fragment(0, "c1", "read_file", '{"pa')]),
        chunk(content=None, tool_calls=[fragment(0, None, "read_file", 'th": "a.py"}')]),
        chunk(content=None, tool_calls=[fragment(1, "c2", "git_status", "{}")]),
    ]

    shown: list[str] = []
    agent._ui.update_live = lambda **kwargs: shown.append(kwargs["user_message"])
    agent._state.response_language = "ru"

    started = time.monotonic() - 40

    turn = agent_model._native_turn_from_stream(agent, iter(stream), started)

    assert shown and shown[0].startswith("Пишет read_file")
    # Thinking is timed from the request, not from the first reasoning fragment.
    assert agent._last_reasoning_seconds >= 40
    agent._state.response_language = "en"
    shown.clear()
    agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())
    assert shown and shown[0].startswith("Writing read_file")
    assert turn.content == "Looking"
    assert turn.echo_reasoning and turn.reasoning == "let me look"
    assert [(c.call_id, c.name, c.arguments) for c in turn.tool_calls] == [
        ("c1", "read_file", '{"path": "a.py"}'),
        ("c2", "git_status", "{}"),
    ]


@pytest.mark.parametrize("streaming", [False, True])
def test_native_usage_prefers_provider_totals_including_reasoning(agent_factory, streaming):
    usage = SimpleNamespace(
        prompt_tokens=1234, completion_tokens=567,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=500),
    )
    response = _response("Done", reasoning="visible reasoning")
    response.usage = usage
    if streaming:
        response = iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                reasoning_content="visible reasoning", content=None, tool_calls=None))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content="Done", tool_calls=None))]),
            # Usage commonly arrives after the last content chunk, with no choices.
            SimpleNamespace(choices=[], usage=usage),
        ])
    agent = _native_agent(agent_factory, [response])
    agent.config.stream = streaming
    records = []
    agent._ui.print_usage = records.append

    agent_model.call_native_action_model(agent, [{"role": "user", "content": "task"}], tools_for_role(
        system_prompt._load_role_prompt("coder")))

    assert len(records) == 1
    assert records[0]["input_tokens"] == 1234
    assert records[0]["output_tokens"] == 567  # already includes the 500 reasoning tokens


def test_native_usage_fallback_counts_reasoning_and_tool_definitions(agent_factory):
    response = _response("Done", reasoning="analysis " * 100)
    agent = _native_agent(agent_factory, [response])
    agent._count_tokens = len  # deterministic local estimate for this fixture
    records = []
    agent._ui.print_usage = records.append
    messages = [{"role": "user", "content": "task"}]
    tools = tools_for_role(system_prompt._load_role_prompt("coder"))

    agent_model.call_native_action_model(agent, messages, tools)

    assert records[0]["output_tokens"] == len("analysis " * 100 + "Done")
    assert records[0]["input_tokens"] == sum(len(json.dumps(m, ensure_ascii=False)) for m in messages) + len(
        json.dumps(tools, ensure_ascii=False))


@pytest.mark.parametrize("value", [None, -1, True, "123", 1.5])
def test_invalid_provider_usage_falls_back_to_local_count(value):
    turn = agent_model._native_turn_from_message(_response("Done").choices[0].message,
                                               {"prompt_tokens": value, "completion_tokens": 0})
    assert turn.input_tokens is None
    assert turn.output_tokens == 0  # a reported zero is valid, not missing usage


# Provider usage blocks as recorded fixtures: (usage, input, cache_read, cache_write).
_CACHE_USAGE_FIXTURES = {
    "openai": (
        SimpleNamespace(
            prompt_tokens=2006, completion_tokens=30, prompt_tokens_details=SimpleNamespace(cached_tokens=1920)
        ),
        2006, 1920, None,
    ),
    "openai-dict": (
        {"prompt_tokens": 2006, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 1920}},
        2006, 1920, None,
    ),
    "deepseek": (
        {"prompt_tokens": 1500, "completion_tokens": 30, "prompt_cache_hit_tokens": 1280, "prompt_cache_miss_tokens": 220},
        1500, 1280, None,
    ),
    "anthropic-adapter": (
        SimpleNamespace(
            prompt_tokens=360, completion_tokens=20,
            prompt_tokens_details=SimpleNamespace(cached_tokens=300), cache_write_tokens=50,
        ),
        360, 300, 50,
    ),
    "gateway-cache-write": (
        {"prompt_tokens": 900, "completion_tokens": 5,
         "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 600}},
        900, 0, 600,
    ),
    "no-cache-fields": ({"prompt_tokens": 100, "completion_tokens": 5}, 100, None, None),
    "cache-exceeds-prompt-gateway-excludes-cache": (
        {"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 400}},
        500, 400, None,
    ),
}


@pytest.mark.parametrize("name", sorted(_CACHE_USAGE_FIXTURES))
def test_native_turn_reads_cache_counts_from_each_provider_shape(name):
    usage, input_tokens, cache_read, cache_write = _CACHE_USAGE_FIXTURES[name]
    turn = agent_model._native_turn_from_message(_response("Done").choices[0].message, usage)

    assert (turn.input_tokens, turn.cache_read_tokens, turn.cache_write_tokens) == (
        input_tokens, cache_read, cache_write,
    )
    # prompt_tokens already includes the cache, so it is never adjusted.
    assert turn.input_tokens >= (turn.cache_read_tokens or 0) + (turn.cache_write_tokens or 0)


@pytest.mark.parametrize("name", sorted(_CACHE_USAGE_FIXTURES))
def test_streamed_native_turn_reads_the_same_cache_counts(agent_factory, name):
    usage, input_tokens, cache_read, cache_write = _CACHE_USAGE_FIXTURES[name]
    agent = _native_agent(agent_factory, [])
    stream = iter([
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Done", tool_calls=None))]),
        SimpleNamespace(choices=[], usage=usage),
    ])

    turn = agent_model._native_turn_from_stream(agent, stream, time.monotonic())

    assert (turn.input_tokens, turn.cache_read_tokens, turn.cache_write_tokens) == (
        input_tokens, cache_read, cache_write,
    )


@pytest.mark.parametrize("value", [None, -1, True, "5", 1.5])
def test_invalid_cache_counts_are_unknown_not_zero(value):
    usage = {"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": value}}
    turn = agent_model._native_turn_from_message(_response("Done").choices[0].message, usage)

    assert turn.cache_read_tokens is None


def _native_usage_records(agent_factory, usage) -> list[dict]:
    response = _response("Done")
    response.usage = usage
    agent = _native_agent(agent_factory, [response])
    agent._count_tokens = len  # deterministic local estimate
    records: list[dict] = []
    agent._ui.print_usage = records.append
    agent_model.call_native_action_model(
        agent, [{"role": "user", "content": "task"}], tools_for_role(system_prompt._load_role_prompt("coder"))
    )
    return records


def test_native_usage_with_both_counts_from_the_provider_is_marked_provider(agent_factory):
    usage = SimpleNamespace(
        prompt_tokens=2006, completion_tokens=30, prompt_tokens_details=SimpleNamespace(cached_tokens=1920)
    )
    (record,) = _native_usage_records(agent_factory, usage)

    assert record["usage_source"] == "provider"
    assert (record["input_tokens"], record["cache_read_tokens"]) == (2006, 1920)
    assert "cache_write_tokens" not in record  # unreported, not zero
    assert record["input_tokens"] >= record["cache_read_tokens"]


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {"prompt_tokens": 100},  # output missing: only one of the two is estimated
        {"completion_tokens": 7},  # input missing
    ],
)
def test_native_usage_is_estimated_when_either_count_is_local(agent_factory, usage):
    (record,) = _native_usage_records(agent_factory, usage)

    assert record["usage_source"] == "estimated"


def test_native_usage_keeps_a_provider_count_next_to_an_estimated_one(agent_factory):
    (record,) = _native_usage_records(agent_factory, {"prompt_tokens": 100})

    assert record["input_tokens"] == 100
    assert record["output_tokens"] == len("Done")


class _FlakyProbeClient:
    """Fails the first probe with ``error``, then answers it with a ping call."""

    def __init__(self, error: Exception):
        self.error = error
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if len(self.requests) == 1:
            raise self.error
        return _probe_answer(kwargs)


@pytest.mark.parametrize(
    "error",
    [TimeoutError("Request timed out."), ConnectionError("Connection reset by peer"), RuntimeError("Error code: 503 - upstream unavailable")],
)
def test_a_probe_lost_to_the_network_is_asked_again_next_run(agent_factory, error):
    agent = agent_factory(max_steps=1)
    agent.client = _FlakyProbeClient(error)

    assert agent_model.native_tools_supported(agent, "m") is None
    assert not agent_model._NATIVE_TOOL_SUPPORT
    assert agent_model.native_tools_supported(agent, "m") is True
    assert len(agent.client.requests) == 3


def test_a_provider_that_refuses_a_result_sent_back_is_rejected(agent_factory):
    agent = agent_factory(max_steps=1)

    def create(**kwargs):
        if kwargs["messages"][-1]["role"] == "tool":
            raise RuntimeError("Error code: 400 - input/2/output: must be string")
        return _response(calls=[_call("probe", "ping", ok=True)])

    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    assert agent_model.native_tools_verdict(agent, "m") == (False, "provider_rejected")


def test_an_explicit_refusal_of_tools_is_remembered(agent_factory):
    agent = agent_factory(max_steps=1)
    requests: list[dict] = []

    def refuse(**kwargs):
        requests.append(kwargs)
        raise RuntimeError("Error code: 400 - tools is not supported for this model")

    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=refuse)))

    assert agent_model.native_tools_supported(agent, "m") is False
    assert agent_model.native_tools_supported(agent, "m") is False
    assert len(requests) == 2  # forced, then without tool_choice; nothing on the second ask


@pytest.mark.parametrize(
    ("model", "sends"),
    [("gpt-6-astra", False), ("openai/gpt-6-astra", False), ("gpt-5.6-luna", False), ("o3-mini", False), ("mock-model", True)],
)
def test_native_turns_send_no_temperature_to_reasoning_models(agent_factory, model, sends):
    agent = _native_agent(agent_factory, [_response("Done.")])
    agent._state.selected_action_model = model
    agent._state.selected_action_role = "smart"

    agent._run_loop("say done", start_step=1)

    turn_request = agent.client.requests[-1]
    assert ("temperature" in turn_request) is sends


def test_a_temperature_refusal_is_learned_and_the_turn_asked_again(agent_factory, monkeypatch):
    monkeypatch.setattr(agent_model, "_TEMPERATURE_UNSUPPORTED", set())
    refusal = RuntimeError("Unsupported value: 'temperature' does not support 0.1 with this model.")
    agent = _native_agent(agent_factory, [refusal, _response("Done."), _response("Done.")])
    agent._state.selected_action_model = "custom-thinker"
    agent._state.selected_action_role = "smart"

    agent._run_loop("say done", start_step=1)

    turns = [request for request in agent.client.requests if request["tools"][0]["function"]["name"] != "ping"]
    assert "temperature" in turns[0]
    assert all("temperature" not in turn for turn in turns[1:])
    # The refusal cost a retry of the same turn, not a failed step.
    assert not any("temperature" in error for error in agent._state.error_history)
    assert not any(log.get("status") == "model_error" for log in agent._state.step_logs)


def test_text_streamed_after_a_call_began_is_kept_out_of_the_turn_content(agent_factory):
    agent = agent_factory(max_steps=1)
    notes: list[str] = []
    agent._ui.debug_print = notes.append

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    stream = [
        chunk(content="Creating the page.", tool_calls=None),
        chunk(content=None, tool_calls=[
            SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="write_file", arguments="{}"))
        ]),
        chunk(content="Done! The page is ready.", tool_calls=None),
    ]

    turn = agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())

    assert turn.content == "Creating the page."
    assert turn.text_after_calls == "Done! The page is ready."
    assert [c.call_id for c in turn.tool_calls] == ["c1"]
    assert any("after its tool call began" in note for note in notes)


def test_decode_arguments_accepts_an_object_the_gateway_wrote_twice():
    assert decode_arguments('{"ok":true}{"ok":true}') == {"ok": True}


def test_decode_arguments_rejects_other_text_after_the_object():
    with pytest.raises(json.JSONDecodeError):
        decode_arguments('{"ok":true}{"ok":false}')


def test_words_before_a_call_stream_to_a_ui_that_takes_them_and_the_call_stays_out(agent_factory):
    agent = agent_factory(max_steps=1)
    agent._ui.streams_words = True
    shown: list[str] = []

    class _Live:
        def __enter__(self):
            return shown.append

        def __exit__(self, *exc):
            return False

    agent._ui.live_markdown = lambda: _Live()

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    stream = [
        chunk(content="Reading the file.", tool_calls=None),
        chunk(content=None, tool_calls=[
            SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="read_file", arguments="{}"))
        ]),
        chunk(content="Done!", tool_calls=None),
    ]

    agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())

    assert shown and shown[-1] == "Reading the file."


def test_the_last_words_before_a_call_are_shown_when_the_call_begins_not_when_the_response_ends(agent_factory, monkeypatch):
    agent = agent_factory(max_steps=1)
    shown = _live_words(agent)
    seen_as_the_call_begins: list[str] = []
    announce = agent_model._announce_finished_calls

    def watching(self, calls, announced):
        if calls and not seen_as_the_call_begins:
            seen_as_the_call_begins.append(shown[-1])
        announce(self, calls, announced)

    monkeypatch.setattr(agent_model, "_announce_finished_calls", watching)

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    stream = [
        # Two pieces of words inside one throttle window: the second is held back by the throttle.
        chunk(content="Built and checked. I am removing", tool_calls=None),
        chunk(content=" the temporary scripts.", tool_calls=None),
        chunk(content=None, tool_calls=[
            SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="write_file", arguments='{"path": "a"'))
        ]),
    ]

    agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())

    assert seen_as_the_call_begins == ["Built and checked. I am removing the temporary scripts."]


def _live_words(agent) -> list[str]:
    shown: list[str] = []

    class _Live:
        def __enter__(self):
            return shown.append

        def __exit__(self, *exc):
            return False

    agent._ui.streams_words = True
    agent._ui.live_markdown = lambda: _Live()
    return shown


def test_words_stream_where_end_session_is_offered(agent_factory):
    agent = agent_factory(max_steps=1)
    agent.config.end_session_enabled = True
    shown = _live_words(agent)

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    agent_model._native_turn_from_stream(
        agent, iter([chunk(content="Hello there", tool_calls=None)]), time.monotonic()
    )

    assert shown and shown[-1] == "Hello there"


def test_words_of_a_response_that_ends_in_end_session_are_taken_back(agent_factory):
    agent = agent_factory(max_steps=1)
    agent.config.end_session_enabled = True
    shown = _live_words(agent)

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    stream = [
        chunk(content="I will not continue this.", tool_calls=None),
        chunk(content=None, tool_calls=[
            SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="end_session", arguments='{"message_id": 1}'))
        ]),
    ]

    agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())

    assert shown[0] == "I will not continue this."
    assert shown[-1] == ""


def test_a_text_protocol_response_that_ends_in_end_session_takes_its_words_back(agent_factory):
    agent = agent_factory(max_steps=1)
    agent.config.end_session_enabled = True
    shown = _live_words(agent)
    text = 'Enough.\n<tool_call>{"name": "end_session", "arguments": {"message_id": 1}}</tool_call>'
    pieces = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part))]) for part in (text[:7], text[7:])]
    agent._create_json_completion = lambda **kwargs: iter(pieces)

    agent_model.call_model_streaming(agent, "m", [], json_mode=False)

    assert shown[0] == "Enough."
    assert shown[-1] == ""


def _stream_events(agent, stream) -> list[tuple[str, str, bool | None]]:
    from kernel.protocol.event_stream_ui import EventStreamUI
    from kernel.protocol.frontend_protocol import FrontendChannel

    channel = FrontendChannel()
    agent._ui = EventStreamUI(channel)
    agent_model._native_turn_from_stream(agent, iter(stream), time.monotonic())
    return [
        (event.type, event.text, getattr(event, "append", None))
        for event in channel.drain()
        if event.type in ("stream_chunk", "stream_commit")
    ]


def test_an_interactive_frontend_receives_the_words_of_an_action_response_as_they_arrive(agent_factory):
    agent = agent_factory(max_steps=1)
    agent.config.end_session_enabled = True

    def chunk(text):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=None))])

    events = _stream_events(agent, [chunk("Hello"), chunk(" there, "), chunk("friend.")])

    assert events[-1] == ("stream_commit", "Hello there, friend.", None)
    pieces = [text for kind, text, append in events if kind == "stream_chunk" and append]
    assert "".join(pieces) == "Hello there, friend."


def test_an_interactive_frontend_is_told_to_drop_words_that_end_in_end_session(agent_factory):
    agent = agent_factory(max_steps=1)
    agent.config.end_session_enabled = True
    call = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="end_session", arguments='{"message_id": 1}'))
    stream = [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Enough.", tool_calls=None))]),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[call]))]),
    ]

    events = _stream_events(agent, stream)

    assert ("stream_chunk", "Enough.", True) in events
    assert events[-2:] == [("stream_chunk", "", False), ("stream_commit", "", None)]


def test_a_ui_without_streams_words_gets_no_live_stream(agent_factory):
    agent = agent_factory(max_steps=1)
    opened: list[str] = []
    agent._ui.live_markdown = lambda: opened.append("open")

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    agent_model._native_turn_from_stream(
        agent, iter([chunk(content="Hello", tool_calls=None)]), time.monotonic()
    )

    assert opened == []


def test_native_build_and_repeated_checks_do_not_require_source_edits(agent_factory):
    turns = [
        _response("", [_call("read-a", "read_file", path="a.py"), _call("read-b", "read_file", path="b.py")]),
        *[_response("", [_call(f"build-{i}", "run_shell", command=["make"])]) for i in range(5)],
        _response("Built app.bin."),
    ]
    agent = _native_agent(agent_factory, turns)
    agent.config.repeat_action_limit = 1
    workspace = agent.executor.workspace
    for path in ("a.py", "b.py"):
        (workspace / path).write_text("# existing code\n", encoding="utf-8")
    execute = agent._execute_command
    builds = []

    def build(command):
        if command.action.type != "run_shell":
            return execute(command)
        builds.append(command.action.args["command"])
        (workspace / "app.bin").write_bytes(b"artifact")
        return {"ok": True, "data": {"command": builds[-1], "returncode": 0, "stdout": "Built app.bin"}}

    agent._execute_command = build

    assert agent._run_loop("Build the binary and check it as needed", 1) == "Built app.bin."
    assert builds == [["make"]] * 5
    assert agent._state.files_changed == []
    assert agent._state.run_status == "completed"
    assert not any(log.get("status") in {"repeat_blocked", "blocked_final_answer"} for log in agent._state.step_logs)


def test_a_stream_of_bare_call_headers_is_asked_again_without_streaming(agent_factory, monkeypatch):
    monkeypatch.setattr(agent_model, "_STREAM_LOSES_ARGUMENTS", set())
    agent = agent_factory(max_steps=1)
    agent.config.stream = True

    def header(index, call_id, name):
        fragment = SimpleNamespace(index=index, id=call_id, function=SimpleNamespace(name=name, arguments=""))
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[fragment]))])

    whole = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(
            content="", tool_calls=[SimpleNamespace(
                id="c1", function=SimpleNamespace(name="find_files", arguments='{"pattern": "*.py"}'))],
        ))],
        usage=None,
    )
    sent: list[bool] = []

    def create(_agent, request):
        sent.append(bool(request.get("stream")))
        return iter([header(0, "c1", "find_files"), header(1, "c2", "list_tree")]) if request.get("stream") else whole

    monkeypatch.setattr(agent_model, "_create_completion_with_reasoning_fallback", create)

    turn = agent_model._request_native_turn(agent, "m", [{"role": "user", "content": "x"}], [])

    assert sent == [True, False]
    assert [(c.name, c.arguments) for c in turn.tool_calls] == [("find_files", '{"pattern": "*.py"}')]

    agent_model._request_native_turn(agent, "m", [{"role": "user", "content": "x"}], [])

    assert sent == [True, False, False]


@pytest.mark.parametrize(("stage", "expected"), [(1, 1), ("0", 0), ("1", 1)])
def test_a_call_names_its_stage_and_the_stage_never_reaches_the_action_arguments(stage, expected):
    turn = NativeTurn("", tool_calls=[
        ToolCall("c1", "read_file", json.dumps({"path": "a.py", "stage": stage})),
        ToolCall("c2", "read_file", json.dumps({"path": "b.py"})),
    ])

    first, second = calls_from_turn(turn)

    assert (first.stage, first.arguments) == (expected, {"path": "a.py"})
    assert (second.stage, second.arguments) == (None, {"path": "b.py"})


@pytest.mark.parametrize("stage", [-1, 1.5, "-1", "1.5", "later", True])
def test_a_stage_that_is_not_a_whole_number_from_zero_is_an_error_of_that_call(stage):
    turn = NativeTurn("", tool_calls=[ToolCall("c1", "read_file", json.dumps({"path": "a.py", "stage": stage}))])

    (request,) = calls_from_turn(turn)

    assert request.arguments is None
    assert "stage of read_file must be a whole number from 0" in request.error


def test_every_tool_offers_the_stage():
    tools = tools_for_role(system_prompt._load_role_prompt("coder"))

    assert tools and all("stage" in tool["function"]["parameters"]["properties"] for tool in tools)
    assert all("stage" not in tool["function"]["parameters"]["required"] for tool in tools)


def test_a_skill_tool_call_runs_under_the_inner_name_and_never_reaches_a_built_in():
    def request(arguments):
        turn = NativeTurn(content="", tool_calls=[ToolCall("c1", "skill_tool", json.dumps(arguments))])
        return calls_from_turn(turn)[0]

    wrapped = request({"name": "echo__say", "arguments": {"text": "hi"}, "stage": 1})
    assert (wrapped.name, wrapped.arguments, wrapped.stage, wrapped.error) == ("echo__say", {"text": "hi"}, 1, "")
    assert request({"name": "echo__say", "arguments": "{}"}).arguments == {}
    assert request({"name": "write_file", "arguments": {"path": "a", "content": "b"}}).error


def test_an_attach_answer_survives_elision():
    def call(call_id, name, arguments):
        return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}

    messages = [
        {"role": "assistant", "content": "", "tool_calls": [
            call("c1", "skills", '{"op": "attach", "skill": "echo"}'), call("c2", "read_file", '{"path": "a"}')]},
        {"role": "tool", "tool_call_id": "c1", "content": "schemas " * 50},
        {"role": "tool", "tool_call_id": "c2", "content": "file " * 50},
        {"role": "assistant", "content": "done"},
    ]

    assert compact_history(messages, len, 1) == 1
    assert messages[1]["content"].startswith("schemas") and messages[2]["content"] == ELIDED_OUTPUT


def _added_conversation():
    tool = {"type": "function", "function": {"name": "echo__say", "description": "Say.",
                                             "parameters": {"type": "object", "properties": {}}}}
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    announce_tools(messages, [tool])
    announce_tools(messages, [tool])
    return messages, tool


def test_a_late_tool_is_recorded_once_and_sent_only_where_it_is_understood():
    messages, tool = _added_conversation()
    assert len(messages) == 3

    def sent(wire):
        return request_messages(messages, origin=("p", "m"), send_blocks=False, late_tools=wire)

    assert len(sent(None)) == 2
    assert sent("tools_field")[2] == {"role": "system", "tools": [tool]}
    assert history_to_anthropic(sent("anthropic")[1:])[-1]["content"][0]["tool"]["definition"]["name"] == "echo__say"
    assert _input(sent("chatgpt"))[-1]["type"] == "additional_tools"


def test_a_fast_stream_shows_its_words_a_few_times_and_ends_with_all_of_them(agent_factory):
    agent = agent_factory(max_steps=1)
    shown = _live_words(agent)

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    words = [f"w{i} " for i in range(2000)]
    agent_model._native_turn_from_stream(
        agent, iter([chunk(content=word, tool_calls=None) for word in words]), time.monotonic()
    )

    assert len(shown) < 200
    assert shown[-1].strip() == "".join(words).strip()


def test_words_held_back_by_the_pace_are_shown_when_the_stream_pauses(agent_factory):
    import threading

    agent = agent_factory(max_steps=1)
    shown = _live_words(agent)
    pause = threading.Event()

    def chunk(**delta):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))])

    def stream():
        yield chunk(content="first ", tool_calls=None)
        yield chunk(content="second", tool_calls=None)  # inside the pace of the first: held
        pause.wait(5)

    worker = threading.Thread(
        target=agent_model._native_turn_from_stream, args=(agent, stream(), time.monotonic()), daemon=True
    )
    worker.start()
    deadline = time.monotonic() + 2
    while "first second" not in shown and time.monotonic() < deadline:
        time.sleep(0.005)
    pause.set()
    worker.join(2)

    assert "first second" in shown
