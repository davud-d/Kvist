# -*- coding: utf-8 -*-
"""What only the core knows about a call reaches the person (docs/TOOL_VIEW.md): names of skills, a job's command."""
from __future__ import annotations

import time
from types import SimpleNamespace

from kernel.agent.background_jobs import BackgroundJob, BackgroundJobs
from kernel.agent.call_view import add_call_view
from kernel.plugins.manifest import ToolDef
from kernel.plugins.skills import ResolvedTool
from kernel.protocol.parser import build_command
from kernel.protocol.protocol import Action, AgentCommand, ToolCallRequest
from kernel.protocol.tool_view import present

BROWSER = {"en": "Browser", "ru": "Браузер"}


def _command(action_type: str, args: dict) -> AgentCommand:
    return AgentCommand(plan_step="inspect", action=Action(type=action_type, args=args))  # type: ignore[arg-type]


def _agent(skills: dict[str, dict[str, str]], jobs: BackgroundJobs | None = None) -> SimpleNamespace:
    return SimpleNamespace(skills=SimpleNamespace(display_name=skills.get), executor=SimpleNamespace(jobs=jobs),
                           _state=SimpleNamespace(response_language="ru"))


def _open_page(view: dict | None) -> ResolvedTool:
    tool = ToolDef("open_page", "Open a URL.", {"type": "object", "properties": {"url": {"type": "string"}}},
                   None, True, 60.0, 1024, view)
    return ResolvedTool("browser", tool, "browser__open_page", BROWSER)


def test_loading_a_skill_names_it_as_the_person_knows_it():
    command = _command("skills", {"op": "attach", "skill": "browser"})
    add_call_view(_agent({"browser": BROWSER}), command)
    assert command.action.view == {"skill": BROWSER}
    # The status line says it in the same words as the card.
    assert command.action.description == "Подключение навыка Браузер"
    unknown = _command("skills", {"op": "attach", "skill": "ghost"})
    add_call_view(_agent({}), unknown)
    assert unknown.action.view == {}


def test_a_background_job_is_named_by_its_command():
    jobs = BackgroundJobs()
    job = BackgroundJob("job_1", ["npm", "run", "dev"], "dev server", "c1", time.time())
    jobs._jobs[job.job_id] = job
    command = _command("job_output", {"job_id": "job_1"})
    add_call_view(_agent({}, jobs), command)
    assert command.action.view == {"target": "npm run dev"}
    assert command.action.description == "Вывод фоновой команды npm run dev"
    missing = _command("job_stop", {"job_id": "job_9"})
    add_call_view(_agent({}, jobs), missing)
    assert missing.action.view == {}


def test_a_skill_tool_call_carries_its_names_and_rendered_target():
    view = {"name": {"en": "Open page", "ru": "Открытие страницы"}, "target": " {url} "}
    command = build_command(ToolCallRequest("c1", "browser__open_page", {"url": "https://x.org"}), text="",
                            batch_id="b", plan_step="inspect", language="ru",
                            resolve_skill_tool=lambda name: _open_page(view))
    assert command.action.view == {"skill": BROWSER, "name": view["name"], "target": "https://x.org"}
    # A skill written before views is still named by its own name.
    bare = build_command(ToolCallRequest("c2", "browser__open_page", {"url": "https://x.org"}), text="",
                         batch_id="b", plan_step="inspect", language="ru",
                         resolve_skill_tool=lambda name: _open_page(None))
    assert bare.action.view == {"skill": BROWSER}


def test_a_commands_reason_reaches_the_terminal_card():
    command = build_command(ToolCallRequest("c1", "run_shell", {"command": "pytest -q", "purpose": "проверяю тесты"}),
                            text="", batch_id="b", plan_step="verify", language="ru")
    assert command.action.purpose == "проверяю тесты"
    event = {"type": "step", "action_type": "run_shell", "action_args": command.action.args,
             "purpose": command.action.purpose, "view": command.action.view}
    assert present(event)["tool"]["purpose"] == "проверяю тесты"
