# -*- coding: utf-8 -*-
"""Changing the model or the effort of an agent that is working.

The effort is one word of the config, read when a request is built. A model is more: the client, the provider
and the shape of the conversation go with it, so the change waits here and the run takes it between two of its
requests. The request in flight always ends on the model it was sent to.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from kernel.context.system_context import identity_fact


@dataclass(frozen=True, slots=True)
class ModelSwitch:
    provider: str
    fast_model: str
    smart_model: str
    client: Any
    stream: bool
    stream_unsettled: bool = False


# Between the command's thread, which leaves a switch, and the run's, which takes it.
_LOCK = threading.Lock()


def request(agent: Any, switch: ModelSwitch) -> None:
    """Leave *switch* for the run's next request; a later one replaces it."""
    with _LOCK:
        agent.pending_model_switch = switch


def change_effort(agent: Any, level: str) -> None:
    """The next request is built with *level*, and the running model is told so."""
    agent.config.reasoning_effort = level
    agent.settings_moved = True


def apply_pending(agent: Any) -> bool:
    """Put the waiting switch in place; True when the provider or the run's model is another one now.

    Called by the thread that owns the agent: the run between two requests, or the transport after a turn.
    """
    with _LOCK:
        # Transports drive test doubles too, which have no such field.
        switch = getattr(agent, "pending_model_switch", None)
        if switch is None:
            return False
        agent.pending_model_switch = None
    config, state = agent.config, agent._state
    before = (config.provider, state.selected_action_model)
    if config.provider == "claude-agent" and agent.client is not switch.client:
        agent.client.close_idle_sessions()
    config.provider = switch.provider
    config.fast_model = switch.fast_model
    config.smart_model = switch.smart_model
    config.stream = switch.stream
    config.stream_unsettled = switch.stream_unsettled
    agent.client = switch.client
    # The tier (fast or smart) the run works on is kept; only the model behind it changes.
    if state.selected_action_role:
        agent._select_action_model_for_run()
    agent.model_switched = True
    if (config.provider, state.selected_action_model) == before:
        return False
    agent.settings_moved = True
    return True


def take_note(agent: Any) -> str:
    """What the model is told after a change: its opening message names the model and the effort it began with."""
    if not agent.settings_moved:
        return ""
    agent.settings_moved = False
    config = agent.config
    model = agent._state.selected_action_model or config.fast_model
    return (
        "The person changed the model or the effort while you work; the task goes on as it was. From this request on: "
        + identity_fact(config.provider, model, config.reasoning_effort)
    )
