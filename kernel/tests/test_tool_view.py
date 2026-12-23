# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
import io
import json
import os

import pytest

from kernel.protocol import tool_view
from kernel.protocol.tool_view import present


def _step(action_type: str, args: dict | None = None, **extra) -> dict:
    event = {"type": "step", "call_id": "c1", "action_type": action_type}
    if args is not None:
        event["action_args"] = args
    event.update(extra)
    return event


def _tool(action_type: str, args: dict | None = None, **extra) -> dict:
    return present(_step(action_type, args, **extra))["tool"]


def _names(en: str, ru: str) -> dict:
    return {"en": en, "ru": ru}


CASES: list[dict] = [
    _step("run_shell", {"command": "ls -la", "background": True}, purpose="list files"),
    _step("run_shell", {"command": ["git", "status"]}),
    _step("run_shell", {"command": "  echo hi  "}, purpose=""),
    _step("run_shell", {}),
    _step("job_output", {"job_id": "j7"}),
    _step("job_stop", {"job_id": "j7"}, purpose="stop it"),
    _step("read_file", {"path": "a.py", "start_line": 1, "end_line": 20}),
    _step("read_file", {"path": "a.py", "start_line": None}),
    _step("read_multiple_files", {"paths": ["a.py", "b.py"]}),
    _step("write_file", {"path": "n.txt", "content": "hello"}),
    _step("append_file", {"path": "n.txt", "content": "more"}),
    _step("replace_in_file", {"path": "n.txt", "old_text": "a", "new_text": "b"}),
    _step("delete_file", {"path": "old.txt"}),
    _step("list_dir", {"path": "src"}),
    _step("list_dir", {"path": ""}),
    _step("list_tree", {}),
    _step("find_files", {"pattern": "*.py", "path": "src"}),
    _step("search_code", {"query": "TODO", "path": "src"}),
    _step("search_code", {"query": ""}),
    _step("git_status", {}),
    _step("git_diff", {"path": "a.py"}),
    _step("web_search", {"query": "rust serde"}),
    _step("fetch_url", {"url": "https://example.com"}),
    _step("delegate_task", {"target_role": "coder", "task": "x"}),
    _step("generate_image", {"prompt": "a squirrel", "path": "art/squirrel"}),
    _step("generate_image", {"prompt": "a squirrel", "path": "art/run", "animated": True}),
    _step("run_shell", {"command": "npm run dev", "background": True}),
    _step("run_shell", {"command": "ls", "background": False}),
    _step("job_output", {"job_id": "job_2", "wait": 5}, view={"target": "npm run dev"}),
    _step("job_stop", {"job_id": "job_2"}),
    _step("wait", {"seconds": 90, "reason": "rate limit"}),
    _step("wait", {"seconds": 7322.9}),
    _step("wait", {"seconds": 0}),
    _step("wait", {"seconds": "soon"}),
    _step("wait", {}),
    _step("executor", {"op": "wait", "executor_id": "e2"}),
    _step("executor", {"op": "set_check", "command": "pytest"}),
    _step("skills", {"op": "read", "skill": "browser", "reference": "references/forms.md"}),
    _step("feedback", {"title": "Crash on start", "body": "x"}),
    _step("ask_user", {"question": "Which one?"}),
    _step("wait", {"seconds": 5}),
    _step("feedback", {"text": "hm"}),
    _step("tasks", {"items": [{"title": "Read", "status": "done"}, {"title": " Write ", "status": "in_progress"}]}),
    _step("tasks", {"items": [{"title": "Read", "status": "done"}, "x", {"status": "in_progress"}]}),
    _step("tasks", {"items": "none"}),
    _step("offer_plan", {}),
    _step("propose_plan", {"plan": "p"}),
    _step("edit_plan", {}),
    _step("cancel_plan", {}),
    _step("offer_best_of", {}),
    _step("executor", {"executor_id": "ex1"}),
    _step("verdict", {}),
    _step("end_session", {}),
    _step("final_answer", {"text": "done"}),
    _step("refuse", {}),
    _step("final_answer", {}, user_message="Готово, тесты проходят."),
    _step("report_to_user", {}, user_message="  "),
    {"type": "action_result", "call_id": "c9", "action_type": "end_session", "ok": True},
    {"type": "helper_activity", "agent_id": "h1", "phase": "step", "action_type": "final_answer", "label": "answers"},
    {"type": "call_begin", "call_id": "k1", "tool": "write_file", "path": "src/a.py", "description": ""},
    {"type": "call_begin", "call_id": "k2", "tool": "run_shell", "path": "", "description": "run the tests"},
    {"type": "call_begin", "call_id": "k3", "tool": "browser__open_page", "path": "", "description": ""},
    {"type": "call_begin", "call_id": "k4", "tool": "browser__open_page", "path": "",
     "view": {"skill": {"en": "Browser", "ru": "Браузер"}, "name": {"en": "Open page", "ru": "Открытие страницы"}}},
    {"type": "call_begin", "call_id": "k5", "tool": "skill_tool", "path": "", "description": ""},
    {"type": "call_begin", "call_id": "k10", "tool": "mcp__files__read_file", "path": "", "description": ""},
    {"type": "call_begin", "call_id": "k11", "tool": "mcp__files", "path": "", "description": ""},
    {"type": "helper_activity", "agent_id": "h1", "phase": "step", "call_id": "x", "action_type": "skill_call",
     "label": "skill browser.open_page", "action_args": {"skill": "browser", "tool": "open_page"}, "purpose": "",
     "view": {"skill": {"en": "Browser", "ru": "Браузер"}, "name": {"en": "Open page", "ru": "Открытие страницы"},
              "target": "https://x.org"}},
    {"type": "executor_activity", "run_id": "r", "executor_id": "e1", "phase": "step", "call_id": "y",
     "action_type": "run_shell", "label": "runs", "action_args": {"command": "pytest"}, "purpose": "проверка",
     "view": {}},
    {"type": "call_begin", "call_id": "k6", "tool": "end_session", "path": "", "description": ""},
    {"type": "call_stream", "call_id": "k7", "tool": "append_file", "path": "a.md", "field": "content", "line": 0,
     "text": "hi ", "done": False},
    {"type": "call_stream", "call_id": "k8", "tool": "replace_in_file", "path": "a.md", "field": "old_text", "line": 3,
     "text": "x", "done": True},
    {"type": "call_stream", "call_id": "k9", "tool": "final_answer", "path": "", "field": "text", "line": 0,
     "text": "x", "done": True},
    _step("skill_call", {"skill": "browser", "tool": "open_page", "url": "u"}),
    _step(
        "skill_call",
        {"skill": "browser", "tool": "open_page"},
        view={"name": _names("Open page", "Открытие страницы"), "target": " https://x.org ",
              "skill": _names("Browser", "Браузер")},
    ),
    _step("skills", {"op": "attach", "skill": "browser"}),
    _step("skills", {"op": "attach", "skill": "browser"}, view={"skill": _names("Browser", "Браузер")}),
    _step("skills", {"op": "list", "query": "video"}),
    _step("skills", {"op": "status"}),
    _step("skills", {"op": "bogus", "skill": "x"}),
    _step("memory", {"op": "search", "query": "cats"}),
    _step("memory", {"op": "forget", "id": "m1"}),
    _step("memory", {}),
    _step("sessions", {"op": "read", "session": "s1"}),
    _step("sessions", {"op": "search", "query": "bug"}),
    _step("helper", {"op": "start", "task": "build it"}),
    _step("helper", {"op": "stop", "agent_id": "h2"}),
    _step("helper", {"op": "status"}),
    _step("schedule", {"op": "add", "task": "daily"}),
    _step("schedule", {"op": "cancel", "id": "sch1"}),
    _step("schedule", {"op": "list"}),
    _step("unknown_action", {"path": "x"}),
    _step("write_file", None, action_description="d", label="l"),
    {"type": "action_result", "call_id": "c1", "action_type": "replace_in_file", "ok": True},
    {"type": "action_result", "call_id": "c2", "action_type": "nope"},
    {"type": "helper_activity", "agent_id": "h1", "action_type": "read_file",
     "action_args": {"path": "z.py"}, "label": "Reading"},
    {"type": "helper_activity", "agent_id": "h1", "action_type": "run_shell", "label": "Running"},
    {"type": "executor_activity", "executor_id": "e1", "action_type": "search_code",
     "action_args": {"query": "q"}, "label": "Searching"},
    {"type": "manifest", "name": "kvist", "action_types": ["run_shell"], "version": 3},
    {"type": "message", "text": "hi"},
    {"type": "step", "call_id": "c9"},
]


def test_every_kind_in_table_is_listed():
    table = tool_view._TABLE
    kinds = set(table["kinds"])
    used = {entry["kind"] for entry in table["actions"].values()} | {table["fallback"]["kind"]}
    assert used <= kinds


def test_every_target_rule_in_table_is_implemented():
    table = tool_view._TABLE
    entries = list(table["actions"].values()) + [table["fallback"]]
    rules = {entry["target"] for entry in entries}
    for entry in entries:
        rules |= {op["target"] for op in entry.get("ops", {}).values() if "target" in op}
    assert rules <= set(tool_view._TARGET_RULES)


@pytest.mark.parametrize(
    ("action_type", "args", "target"),
    [
        ("git_status", {"path": "x"}, ""),
        ("read_file", {"path": "  a.py \n"}, "a.py"),
        ("list_dir", {"path": "src"}, "src"),
        ("list_dir", {"path": "  "}, "."),
        ("list_dir", {}, "."),
        ("read_multiple_files", {"paths": ["a", "b"]}, "a, b"),
        ("run_shell", {"command": ["git", "log"]}, "git log"),
        ("run_shell", {"command": "  make  "}, "make"),
        ("search_code", {"query": " foo "}, '"foo"'),
        ("search_code", {"query": ""}, ""),
        ("find_files", {"pattern": "*.rs"}, "*.rs"),
        ("fetch_url", {"url": "http://a"}, "http://a"),
        ("job_output", {"job_id": "j1"}, "j1"),
        ("ask_user", {"question": "Why?"}, "Why?"),
        ("generate_image", {"prompt": "cat", "path": "art/cat"}, "art/cat"),
        ("delegate_task", {"target_role": "coder", "task": "fix it"}, "fix it"),
        ("feedback", {"title": "Crash", "body": "x"}, "Crash"),
        ("executor", {"executor_id": "e3"}, "e3"),
        ("read_file", {"path": 5}, ""),
        ("read_file", {}, ""),
    ],
)
def test_target_rules(action_type, args, target):
    assert _tool(action_type, args)["target"] == target


def test_target_rules_task_session_agent_schedule():
    assert _tool("helper", {"op": "start", "task": "t"})["target"] == "t"
    assert _tool("helper", {"agent_id": "h1"})["target"] == "h1"
    assert _tool("sessions", {"op": "read", "session": "s9"})["target"] == "s9"
    assert _tool("schedule", {"id": "i1"})["target"] == "i1"


def test_the_skill_a_call_is_about_is_named_in_the_calls_name():
    view = {"skill": _names("Browser", "Браузер")}
    tool = _tool("skills", {"op": "attach", "skill": "browser"}, view=view)
    assert tool["name"] == _names("Load skill Browser", "Подключение навыка Браузер")
    assert tool["target"] == "" and "skill" not in tool
    # Before the core knows the skill's own name (an old journal), its id stands in.
    assert _tool("skills", {"op": "attach", "skill": "browser"})["name"] == _names(
        "Load skill browser", "Подключение навыка browser")
    assert _tool("skills", {"op": "attach"})["name"] == _names("Load skill", "Подключение навыка")


def test_ops_override_name_and_target():
    tool = _tool("memory", {"op": "search", "query": "cats"})
    assert tool["name"] == _names("Search memory", "Поиск в памяти")
    assert tool["target"] == '"cats"'
    tool = _tool("memory", {"op": "forget", "query": "cats"})
    assert tool["name"] == _names("Forget", "Удаление воспоминания")
    assert tool["target"] == ""


def test_op_without_target_keeps_entry_rule():
    tool = _tool("helper", {"op": "stop", "agent_id": "h2"})
    assert tool["name"] == _names("Stop helper", "Остановка помощницы")
    assert tool["target"] == "h2"


def test_unknown_op_falls_back_to_action():
    tool = _tool("schedule", {"op": "bogus", "id": "s1"})
    assert tool["name"] == _names("Schedule", "Расписание")
    assert tool["target"] == "s1"
    assert _tool("memory", {"op": 5})["name"] == _names("Memory", "Память")


def test_op_overrides_target_to_none():
    assert _tool("helper", {"op": "status", "agent_id": "h"})["target"] == ""


def test_skill_call_without_view():
    tool = _tool("skill_call", {"skill": "browser", "tool": "open_page"})
    assert tool["name"] == _names("Open page", "Open page")
    assert tool["skill"] == _names("Browser", "Browser")
    assert tool["target"] == ""
    assert tool["input"] == {}


def test_skill_call_made_readable():
    tool = _tool("skill_call", {"skill": "app-screen", "tool": "take_shot"})
    assert tool["name"]["en"] == "Take shot"
    assert tool["skill"]["en"] == "App screen"


def test_skill_call_with_view():
    view = {"name": _names("Open page", "Открытие страницы"), "target": "  https://x.org ",
            "skill": _names("Browser", "Браузер")}
    tool = _tool("skill_call", {"skill": "browser", "tool": "open_page"}, view=view)
    assert tool["name"] == _names("Open page", "Открытие страницы")
    assert tool["skill"] == _names("Browser", "Браузер")
    assert tool["target"] == "https://x.org"


def test_skill_call_without_skill_has_no_skill_key():
    assert "skill" not in _tool("skill_call", {"tool": "t"})


def test_skills_attach_without_view_has_no_skill():
    assert "skill" not in _tool("skills", {"op": "attach", "skill": "browser"})


def test_only_a_skills_own_tool_carries_the_skill_apart():
    view = {"skill": _names("Browser", "Браузер"), "name": _names("Open page", "Открытие страницы")}
    assert _tool("skill_call", {"skill": "browser", "tool": "open_page"}, view=view)["skill"] == view["skill"]
    assert "skill" not in _tool("skills", {"op": "detach", "skill": "browser"}, view={"skill": view["skill"]})


def test_run_shell_with_and_without_purpose():
    args = {"command": "ls"}
    assert _tool("run_shell", args, purpose="why")["purpose"] == "why"
    assert "purpose" not in _tool("run_shell", args)
    assert "purpose" not in _tool("run_shell", args, purpose="")
    assert "purpose" not in _tool("run_shell", args, purpose=None)


def test_purpose_ignored_for_non_terminal_kinds():
    assert "purpose" not in _tool("read_file", {"path": "a"}, purpose="why")
    assert _tool("job_stop", {"job_id": "1"}, purpose="why")["purpose"] == "why"


def test_append_file_maps_content_to_new_text():
    tool = _tool("append_file", {"path": "a", "content": "tail"})
    assert tool["kind"] == "edit"
    assert tool["input"] == {"path": "a", "new_text": "tail"}


def test_replace_in_file_input():
    tool = _tool("replace_in_file", {"path": "a", "old_text": "x", "new_text": "y", "extra": 1})
    assert tool["input"] == {"path": "a", "old_text": "x", "new_text": "y"}


def test_input_skips_missing_and_null_but_keeps_falsy():
    tool = _tool("read_file", {"path": "a", "start_line": None, "end_line": 0})
    assert tool["input"] == {"path": "a", "end_line": 0}
    assert _tool("git_status", {"x": 1})["input"] == {}
    assert _tool("run_shell", {"command": "x", "background": False})["input"] == {
        "command": "x", "background": False}


def test_command_list_joined_in_input():
    tool = _tool("run_shell", {"command": ["npm", "test"]})
    assert tool["input"]["command"] == "npm test"


def test_unknown_action_uses_fallback():
    tool = _tool("mystery", {"path": "x"})
    assert tool == {"kind": "other", "name": _names("Action", "Действие"), "target": "", "input": {}}


def test_missing_action_args_is_empty():
    tool = _tool("read_file")
    assert tool["target"] == ""
    assert tool["input"] == {}


def test_action_result_trimmed_to_kind_and_name():
    event = {"type": "action_result", "call_id": "c", "action_type": "run_shell", "ok": True}
    out = present(event)
    assert out == {"type": "action_result", "call_id": "c",
                   "tool": {"kind": "terminal", "name": _names("Terminal", "Терминал")}, "ok": True}
    assert list(out["tool"]) == ["kind", "name"]


def test_helper_activity_with_and_without_args():
    event = {"type": "helper_activity", "agent_id": "h", "action_type": "read_file",
             "action_args": {"path": "z.py"}, "label": "Reading z.py"}
    out = present(event)
    assert out["tool"]["target"] == "z.py"
    assert "label" not in out
    assert "action_args" not in out
    event = {"type": "helper_activity", "agent_id": "h", "action_type": "read_file", "label": "L"}
    assert present(event)["tool"]["target"] == ""


def test_executor_activity_removes_internal_fields():
    event = {"type": "executor_activity", "action_type": "search_code",
             "action_args": {"query": "q"}, "label": "L", "n": 1}
    out = present(event)
    assert out == {"type": "executor_activity", "tool": out["tool"], "n": 1}
    assert out["tool"]["target"] == '"q"'


def test_step_removes_internal_fields():
    event = _step("run_shell", {"command": "ls"}, action_description="d", purpose="p", view={"a": 1}, extra=2)
    out = present(event)
    for gone in ("action_type", "action_args", "action_description", "purpose", "view"):
        assert gone not in out
    assert out["extra"] == 2


def test_manifest_drops_action_types():
    event = {"type": "manifest", "name": "k", "action_types": ["a"], "v": 1}
    out = present(event)
    assert out == {"type": "manifest", "name": "k", "v": 1}
    assert "action_types" in event


def test_other_events_unchanged_but_new_dict():
    event = {"type": "message", "action_type": "x", "text": "t"}
    out = present(event)
    assert out == event
    assert out is not event
    no_type = {"type": "step", "call_id": "1"}
    assert present(no_type) == no_type


def test_tool_replaces_action_type_in_place():
    event = {"type": "step", "a": 1, "action_type": "wait", "action_args": {}, "b": 2, "purpose": "p", "c": 3}
    assert list(present(event)) == ["type", "a", "tool", "b", "c"]


def test_tool_key_order():
    full = _tool("run_shell", {"command": "ls"}, purpose="p")
    assert list(full) == ["kind", "name", "target", "purpose", "input"]
    skill = _tool("skill_call", {"skill": "a", "tool": "b"})
    assert list(skill) == ["kind", "name", "target", "skill", "input"]
    assert list(skill["name"]) == ["en", "ru"]
    assert list(skill["skill"]) == ["en", "ru"]
    assert list(_tool("write_file", {"path": "p", "content": "c"})["input"]) == ["path", "content"]


@pytest.mark.parametrize("event", CASES, ids=range(len(CASES)))
def test_cases_idempotent_and_input_untouched(event):
    snapshot = copy.deepcopy(event)
    once = present(event)
    assert event == snapshot
    assert once is None or present(once) == once
    assert json.dumps(present(copy.deepcopy(event))) == json.dumps(once)


def test_cases_cover_every_action():
    seen = {case.get("action_type") for case in CASES}
    assert set(tool_view._TABLE["actions"]) <= seen


def test_a_flag_argument_picks_the_name():
    assert _tool("run_shell", {"command": "npm run dev", "background": True})["name"] == _names(
        "Background command", "Фоновая команда")
    assert _tool("run_shell", {"command": "ls", "background": False})["name"] == _names("Terminal", "Терминал")
    assert _tool("generate_image", {"prompt": "x", "path": "a", "animated": True})["name"] == _names(
        "Generate animation", "Создание анимации")


@pytest.mark.parametrize(
    "seconds, en, ru",
    [
        (90, "Wait 1 min 30 s", "Ожидание 1 мин 30 с"),
        (7322.9, "Wait 2 h 2 min", "Ожидание 2 ч 2 мин"),
        (300, "Wait 5 min", "Ожидание 5 мин"),
        (0, "Wait 0 s", "Ожидание 0 с"),
        ("soon", "Wait", "Ожидание"),
        (True, "Wait", "Ожидание"),
        (-5, "Wait", "Ожидание"),
    ],
)
def test_a_wait_says_how_long(seconds, en, ru):
    assert _tool("wait", {"seconds": seconds})["name"] == _names(en, ru)


def test_the_core_given_target_wins_over_the_arguments():
    tool = present(_step("job_output", {"job_id": "job_2"}, view={"target": " npm run dev "}))["tool"]
    assert tool["target"] == "npm run dev"
    assert present(_step("job_output", {"job_id": "job_2"}))["tool"]["target"] == "job_2"


def test_a_hidden_call_never_reaches_the_person_but_its_words_do():
    assert present(_step("end_session", {"message_id": 4})) is None
    assert present(_step("refuse", {}, user_message=" ")) is None
    words = present(_step("final_answer", {}, user_message="Готово", action_description="answers"))
    assert words == {"type": "step", "call_id": "c1", "user_message": "Готово"}
    assert present({"type": "action_result", "action_type": "end_session", "ok": True}) is None
    assert present({"type": "call_begin", "call_id": "k", "tool": "end_session", "path": "", "description": ""}) is None


def test_a_call_being_written_is_named_like_its_step():
    begun = present({"type": "call_begin", "call_id": "k", "tool": "run_shell", "path": "", "description": "run tests"})
    assert begun == {"type": "call_begin", "call_id": "k", "tool": {
        "kind": "terminal", "name": _names("Terminal", "Терминал"), "target": "", "purpose": "run tests", "input": {}}}
    skill = present({"type": "call_begin", "call_id": "k", "tool": "browser__open_page", "path": "", "description": ""})
    assert skill["tool"]["name"] == _names("Open page", "Open page")
    assert skill["tool"]["skill"] == _names("Browser", "Browser")
    streamed = present({"type": "call_stream", "call_id": "k", "tool": "append_file", "path": "a.md",
                        "field": "content", "line": 0, "text": "hi", "done": False})
    assert streamed == {"type": "call_stream", "call_id": "k", "tool": {"kind": "edit", "name": _names("Edit", "Изменения")},
                        "path": "a.md", "field": "new_text", "line": 0, "text": "hi", "done": False}


def test_the_output_is_translated_unless_the_gateway_does_it(monkeypatch):
    raw = json.dumps(_step("final_answer", {})) + "\n" + json.dumps(_step("delete_file", {"path": "a"})) + "\n"
    out = io.StringIO()
    writer = tool_view.frontend_stream(out)
    writer.write(raw[:30])
    writer.write(raw[30:])
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines == [present(_step("delete_file", {"path": "a"}))]

    monkeypatch.setenv(tool_view.NATIVE_ENV, "native")
    assert tool_view.frontend_stream(out) is out
    assert tool_view.NATIVE_ENV not in os.environ
