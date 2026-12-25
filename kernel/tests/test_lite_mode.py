# -*- coding: utf-8 -*-
"""Lite mode (KVIST_LITE=1): a request a small local model can read, over the ordinary runtime."""
from __future__ import annotations

import json

import pytest

from kernel.agent import aside, lite_mode
from kernel.agent.agent_state import PLAN_PLANNING
from kernel.agent.system_prompt import build_role_system_prompt, request_for
from kernel.context.system_context import ensure_workspace_instructions
from kernel.protocol.parser import build_command, parse_model_response, validate_action_args
from kernel.protocol.protocol import ToolCallRequest
from kernel.session.change_journal import content_digest
from kernel.tests.conftest import make_command

# The point of the mode; the ordinary request is close to 40,000.
_TOKEN_BUDGET = 2000


@pytest.fixture
def lite_agent(agent_factory):
    return agent_factory(lite_mode=True, stream=False, max_steps=5)


def _names(tools: list[dict]) -> set[str]:
    return {tool["function"]["name"] for tool in tools}


@pytest.mark.parametrize("native", [True, False])
def test_the_whole_request_fits_the_budget(lite_agent, native):
    ensure_workspace_instructions(lite_agent.executor.workspace)
    lite_agent._set_environment_facts()

    sent = request_for(lite_agent, "universal", "fix the bug in app.py", native_tools=native)

    text = "\n".join(message["content"] for message in sent["messages"]) + json.dumps(sent["tools"])
    assert lite_agent._count_tokens(text) < _TOKEN_BUDGET
    assert "fix the bug in app.py" in sent["messages"][1]["content"]
    assert bool(sent["tools"]) is native
    assert ("<tool_call>" in sent["messages"][0]["content"]) is not native


def test_the_ordinary_request_is_untouched(agent_factory):
    prompt = build_role_system_prompt(agent_factory(), "universal", native_tools=True)
    assert "<constitution>" in prompt


def test_every_lite_argument_is_one_the_parser_accepts():
    samples = {"string": "https://example.com/a", "integer": 1, "boolean": False}
    for name, (_summary, properties, required) in lite_mode._TOOLS.items():
        assert set(required) <= set(properties)
        arguments = {key: samples[spec["type"]] for key, spec in properties.items() if key != "purpose"}
        validate_action_args(name, arguments)


def test_the_text_format_examples_pass_the_parser(lite_agent):
    prompt = build_role_system_prompt(lite_agent, "universal")
    response = parse_model_response(prompt)
    assert [call.name for call in response.calls] == ["read_file", "write_file"]
    for call in response.calls:
        build_command(call, text="", batch_id="b", plan_step="inspect", language="en")
    assert response.calls[1].arguments["content"] == 'print("hello")\n'


def test_a_read_only_request_gets_no_writing_tools(lite_agent):
    assert lite_agent._choose_role("explain app.py, don't change anything", None) == "reader"
    names = _names(lite_mode.tool_definitions(lite_agent, "reader"))
    assert "read_file" in names
    assert not names & {"write_file", "replace_in_file", "delete_file"}


def test_the_role_is_chosen_without_a_model_call(lite_agent):
    def refuse(**_request):
        raise AssertionError("the router must not ask the model")

    lite_agent.client.chat.completions.create = refuse
    assert lite_agent._choose_role("hello, how are you?", None) == "universal"
    assert lite_agent._choose_role("hello", "chat") == "universal"


def test_a_network_command_gets_the_reason_approval_needs():
    call = ToolCallRequest("c", "run_shell", {"command": "pip install x", "purpose": "install x", "network": True})
    completed = lite_mode.complete_call(call, "en")
    assert completed.arguments["justification"] == "install x"
    build_command(completed, text="", batch_id="b", plan_step="inspect", language="en")
    local = ToolCallRequest("c", "run_shell", {"command": "ls"})
    assert lite_mode.complete_call(local, "en") is local


def test_project_rules_reach_the_model_and_an_empty_template_does_not(lite_agent):
    workspace = lite_agent.executor.workspace
    ensure_workspace_instructions(workspace)
    assert "PROJECT_INSTRUCTIONS" not in build_role_system_prompt(lite_agent, "universal")
    (workspace / "AGENTS.md").write_text("Run tests with make check.\n", encoding="utf-8")
    assert "Run tests with make check." in build_role_system_prompt(lite_agent, "universal")


def test_the_russian_line_goes_only_to_a_russian_request(lite_agent):
    lite_agent._state.response_language = "en"
    assert "в женском роде" not in build_role_system_prompt(lite_agent, "universal")
    lite_agent._state.response_language = "ru"
    assert "в женском роде" in build_role_system_prompt(lite_agent, "universal")


@pytest.mark.parametrize("native", [True, False])
def test_every_section_is_a_closed_tag(lite_agent, native):
    prompt = build_role_system_prompt(lite_agent, "universal", native_tools=native)
    sections = ["who_you_are", "how_to_work", "rules", "voice"] + ([] if native else ["how_to_call_a_tool", "tools"])
    for name in sections:
        assert prompt.count(f"<{name}>") == prompt.count(f"</{name}>") == 1
    for leftover in ("== ", "<ru>", "<other>"):
        assert leftover not in prompt


def test_a_session_resumed_while_planning_can_still_propose_its_plan(lite_agent):
    lite_agent._state.plan_phase = PLAN_PLANNING
    assert "propose_plan" in _names(lite_mode.tool_definitions(lite_agent, "universal"))
    assert "propose_plan" in lite_agent._build_runtime_prompt("task", 1)


def test_a_reopened_conversation_keeps_the_work_done(lite_agent):
    lite_agent._state.files_changed = ["app.py"]
    lite_agent._state.recent_result_details = ["read app.py: x = 1"]
    lite_agent._state.pending_instruction = "The previous action failed."
    prompt = lite_agent._build_runtime_prompt("the task", 3)
    for kept in ("app.py", "x = 1", "The previous action failed."):
        assert kept in prompt
    assert prompt.rstrip().endswith("the task")


def test_the_voice_note_goes_only_with_native_calls(lite_agent):
    for native in (True, False):
        lite_agent._state.native_tools = native
        assert (lite_mode._VOICE_NOTE in lite_agent._build_runtime_prompt("the task", 1)) is native


def test_the_model_sees_file_names_and_not_the_folder_name(lite_agent):
    workspace = lite_agent.executor.workspace
    (workspace / "src").mkdir()
    (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
    prompt = lite_agent._build_runtime_prompt("task", 1)
    assert "- files in the workspace: app.py, src/\n" in prompt
    assert workspace.name not in prompt


_JSON_FILE = '{\n  "kimi": 1,\n  "zai": 2\n}\n'


@pytest.mark.parametrize("old, new", [
    # The line breaks real and only the quotes escaped, then everything escaped.
    ('  \\"kimi\\": 1,\n', '  \\"kimi\\": 1,\n  \\"ollama\\": 3,\n'),
    ('  \\"kimi\\": 1,\\n', '  \\"kimi\\": 1,\\n  \\"ollama\\": 3,\\n'),
])
@pytest.mark.parametrize("in_scratchpad", [False, True])
def test_an_edit_copied_with_json_escapes_is_applied_without_them(lite_agent, old, new, in_scratchpad):
    folder = lite_agent.executor.scratchpad.path if in_scratchpad else lite_agent.executor.workspace
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "a.json"
    path.write_text(_JSON_FILE, encoding="utf-8", newline="")
    name = str(path) if in_scratchpad else "a.json"
    command = make_command("replace_in_file", {"path": name, "old_text": old, "new_text": new})
    preview = None if in_scratchpad else lite_agent.executor.preview_write(command)
    lite_agent.executor._confirm_overwrite = lambda *_args: None

    assert lite_agent.executor.execute(command).ok

    after = path.read_text(encoding="utf-8")
    assert after == '{\n  "kimi": 1,\n  "ollama": 3,\n  "zai": 2\n}\n'
    if preview is not None:
        assert preview["intended_digest"] == content_digest(after)


@pytest.mark.parametrize("original, old, new", [
    ('x = "a"\nx = "a"\n', 'x = \\"a\\"', 'x = 1'),  # two places: which one is not known
    ('x = "a"\n', 'x = \\"b\\"', 'x = 1'),  # not there even without the escapes
    ('x = \\"a\\"\n', '\\"a\\"', '\\"b\\"'),  # the file itself has the backslashes
    ('x = "a"\n', 'x = \\"a\\"', 'x = \\"a\\n\\"'),  # a line break or a "\n" of the code: not known
    ('x = "a"\n', 'x = \\"a\\"', 'x = "b"'),  # the new text was not escaped the same way
])
def test_an_unsure_repair_is_not_made(original, old, new):
    assert lite_mode.unescaped_replacement(original, old, new) is None


def test_ordinary_mode_does_not_repair(agent_factory):
    assert agent_factory().executor.repair_replacement is None


def test_no_side_remarks(lite_agent):
    aside.note_turn(lite_agent, aside.AsideStep(1, "", "text", []))
    assert getattr(lite_agent, "_aside", None) is None


def test_a_whole_run_edits_a_file(lite_agent, monkeypatch):
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    path = lite_agent.executor.workspace / "app.py"
    path.write_text("x = 1\n", encoding="utf-8")
    replies = iter([
        '<tool_call>{"name": "replace_in_file", "arguments": '
        '{"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"}}</tool_call>',
        "Done: x is 2 now.",
    ])
    requests = []

    def answer(messages):
        requests.append([dict(message) for message in messages])
        return next(replies)

    lite_agent._call_action_model = answer
    assert lite_agent.run("set x to 2 in app.py") == "Done: x is 2 now."
    assert path.read_text(encoding="utf-8") == "x = 2\n"
    assert requests[0][0]["content"].startswith("<who_you_are>\nyou are Kvist")
