# -*- coding: utf-8 -*-
"""The provider, the models and the effort a session works with, kept in its own document.

The config holds one choice for the whole computer: what a new session starts with. Sessions that work side by side
need their own, or a model picked in one window would be another window's at its next start. So a session writes down
what it runs with, and opening it again brings that back; the config stays the default for new ones.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kernel.session import agent_logging
from kernel.session.durable_json import update_json_object

_KEY = agent_logging.MODEL_CHOICE_KEY


@dataclass(frozen=True, slots=True)
class ModelChoice:
    provider: str
    fast: str
    smart: str
    effort: str

    @property
    def models(self) -> dict[str, str]:
        return {"fast": self.fast, "smart": self.smart}


def read(document: dict[str, Any]) -> ModelChoice | None:
    """The choice a session document holds; None for a session from before it was kept, or a damaged one."""
    stored = document.get(_KEY)
    if not isinstance(stored, dict):
        return None
    values = [stored.get(name) for name in ("provider", "fast", "smart", "effort")]
    if not all(isinstance(value, str) and value for value in values):
        return None
    return ModelChoice(*values)


def remember(agent: Any, config: Any) -> None:
    """Write down a choice the person has just made, without waiting for the session's next save."""
    session = agent.current_session
    fields = agent_logging.model_choice_fields(config)

    def update(document: dict[str, Any]) -> dict[str, Any]:
        # A session nobody has written to yet gets its document with the first message.
        return {**document, **fields} if document else document

    path = agent_logging.get_state_path(agent, session)
    if path.is_file():
        update_json_object(path, update, boundary=agent_logging.session_root(agent))
