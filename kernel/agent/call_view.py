# -*- coding: utf-8 -*-
"""What only the running agent knows about a call, for the person (docs/TOOL_VIEW.md).

A call's arguments name a skill by its id and a background job by its number; the person knows the skill
by its name and the job by the command it runs. The translation to the frontend reads these from the
step's ``view``. A skill tool's view is made where the call is parsed (``ResolvedTool.view``).
"""
from __future__ import annotations

from typing import Any

from kernel.agent.background_jobs import UnknownJobError
from kernel.agent.call_labels import call_label
from kernel.protocol.protocol import AgentCommand


def add_call_view(agent: Any, command: AgentCommand) -> None:
    """Add what only the agent knows to the call's view, and say the call in those words."""
    action = command.action
    known = _known(agent, action.type, action.args)
    if not known:
        return
    action.view = {**action.view, **known}
    # The label was made from the arguments alone; the person reads the skill's name, the job's command.
    action.description = call_label(action.type, action.args, agent._state.response_language or "en",
                                    action.purpose, action.view)


def _known(agent: Any, action_type: str, args: dict[str, Any]) -> dict[str, Any]:
    if action_type == "skills" and isinstance(args.get("skill"), str):
        name = agent.skills.display_name(args["skill"])
        return {"skill": name} if name is not None else {}
    if action_type in {"job_output", "job_stop"}:
        shown = _job_command(agent, args.get("job_id"))
        return {"target": shown} if shown else {}
    return {}


def _job_command(agent: Any, job_id: Any) -> str:
    jobs = getattr(agent.executor, "jobs", None)
    if jobs is None or not isinstance(job_id, str):
        return ""
    try:
        return " ".join(jobs.get(job_id).command)
    except UnknownJobError:
        # The model named a job this run never started; the call fails and the person sees its id.
        return ""
