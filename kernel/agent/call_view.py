# -*- coding: utf-8 -*-
"""What only the running agent knows about a call, for the person (docs/TOOL_VIEW.md).

A call's arguments name a skill by its id and a background job by its number; the person knows the skill
by its name and the job by the command it runs. The translation to the frontend reads these from the
step's ``view``. A skill tool's view is made where the call is parsed (``ResolvedTool.view``).
"""
from __future__ import annotations

from typing import Any

from kernel.agent.background_jobs import UnknownJobError
from kernel.protocol.protocol import AgentCommand


def add_call_view(agent: Any, command: AgentCommand) -> None:
    action = command.action
    if action.type == "skills" and isinstance(action.args.get("skill"), str):
        name = agent.skills.display_name(action.args["skill"])
        if name is not None:
            action.view = {**action.view, "skill": name}
        return
    if action.type in {"job_output", "job_stop"}:
        shown = _job_command(agent, action.args.get("job_id"))
        if shown:
            action.view = {**action.view, "target": shown}


def _job_command(agent: Any, job_id: Any) -> str:
    jobs = getattr(agent.executor, "jobs", None)
    if jobs is None or not isinstance(job_id, str):
        return ""
    try:
        return " ".join(jobs.get(job_id).command)
    except UnknownJobError:
        # The model named a job this run never started; the call fails and the person sees its id.
        return ""
