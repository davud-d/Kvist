# -*- coding: utf-8 -*-
"""What ``/btw`` needs to ask the model about a conversation without this process.

``/btw <question>`` is answered by the native program (``kernel/session-rs/src/btw``), beside the agent and
never through it: it reads the conversation from the session's files and sends one request of its own. The
messages of a run are already there (``<session>.native.jsonl``). This card, ``<session>.btw.json``, holds the
rest of what the agent's own request is made of: the provider and model, the protocol, the tools and the
settings, so that the question finds the conversation in the provider's prompt cache.

Neither an address nor a key is written: a ``.kvist`` folder can come with someone else's repository, and a card
that said where to send the person's key would be a way to steal it. The program takes both from the person's own
config by the provider's name.
"""
from __future__ import annotations

import json
from typing import Any

from kernel.llm.responses_wire import RESPONSES
from kernel.sandbox.redaction import redact_text, redact_value
from kernel.session.durable_json import JsonStorageError, update_private_bytes
from kernel.session.session_events import digest_of

VERSION = 1


def note_run(agent: Any) -> None:
    """The run's conversation is on disk: keep the card that goes with it, rewritten only when it changed."""
    state = agent._state
    system = str(state.native_messages[0].get("content") or "")
    _keep(agent, {
        "kind": "run",
        "run_id": agent._run_id,
        "native": bool(state.native_tools),
        "tools": state.native_tool_defs if state.native_tools else [],
        **_destination(agent, state.selected_action_model, system),
    })


def note_chat(agent: Any, messages: list[dict[str, Any]]) -> None:
    """A chat turn has no conversation file of its own, so its card carries the messages."""
    _keep(agent, {
        "kind": "chat", "native": False, "tools": [], "messages": redact_value(messages),
        **_destination(agent, agent.config.fast_model, str(messages[0].get("content") or "")),
    })


def _keep(agent: Any, card: dict[str, Any]) -> None:
    from kernel.session.agent_logging import get_btw_path, session_root

    card = {"version": VERSION, "language": agent._state.response_language or "", **card}
    noted = (agent.current_session, digest_of(card))
    if getattr(agent, "_btw_noted", None) == noted:
        return
    data = json.dumps(card, ensure_ascii=False).encode("utf-8")
    try:
        update_private_bytes(get_btw_path(agent, agent.current_session), lambda _current: data, boundary=session_root(agent))
    except (JsonStorageError, OSError) as error:
        # Only /btw is poorer for it; the run goes on.
        agent._ui.debug_print(f"[btw] the card was not saved: {redact_text(str(error))}")
        return
    agent._btw_noted = noted


def _destination(agent: Any, model: str, system: str) -> dict[str, Any]:
    from kernel.agent.agent_model import wire_protocol
    from kernel.llm.reasoning_effort import uses_anthropic_protocol

    provider = agent.config.provider
    if provider == "chatgpt":
        protocol = "chatgpt"
    elif uses_anthropic_protocol(provider):
        protocol = "anthropic"
    else:
        protocol = "responses" if wire_protocol(agent, model) == RESPONSES else "chat"
    return {
        "provider": provider,
        "model": model,
        "protocol": protocol,
        "session_id": agent.llm_session_id,
        "timeout": agent.config.api_timeout,
        "stream": agent.config.stream,
        "params": _params(agent, model, protocol),
        "late_tools": _late_tools(agent, model, protocol),
        **(_plan_routing(agent, model, system) if protocol == "chatgpt" else {}),
    }


def _plan_routing(agent: Any, model: str, system: str) -> dict[str, str]:
    """The ids the ChatGPT backend finds the conversation's cached prompt by."""
    from kernel.providers.chatgpt_client import _prompt_cache_key, _session_headers

    first = {"role": "developer", "content": system}
    key = _prompt_cache_key(agent.client.account_id, {"model": model, "input": [first]})
    return {"cache_key": key, "thread": _session_headers(key)["thread-id"]}


def _late_tools(agent: Any, model: str, protocol: str) -> str:
    """How the run's requests carry tools attached midway; empty when they leave them out."""
    from kernel.agent.agent_model import _LATE_TOOLS_REFUSED
    from kernel.agent.native_tools import late_tool_wire

    provider = agent.config.provider
    if protocol == "responses" or (provider, model) in _LATE_TOOLS_REFUSED:
        return ""
    return late_tool_wire(provider, anthropic=protocol == "anthropic") or ""


def _params(agent: Any, model: str, protocol: str) -> dict[str, Any]:
    """The request's settings beside its messages and tools, as the protocol spells them.

    The effort is the run's own, though a side question could do with less: it is part of what a provider's cache is
    matched by (measured on OpenCode Go's DeepSeek: another level, and none of the conversation was read from it).
    """
    from kernel.agent.agent_model import _sends_temperature
    from kernel.llm.llm_clients import _output_ceiling
    from kernel.llm.reasoning_effort import anthropic_request_config, reasoning_request_kwargs

    config = agent.config
    if protocol == "anthropic":
        params = {"max_tokens": _output_ceiling(model, stream=True),
                  **anthropic_request_config(model, config.reasoning_effort)}
        budget = (params.get("thinking") or {}).get("budget_tokens", 0)
        params["max_tokens"] = max(params["max_tokens"], budget + 4096)
        return params
    controls = reasoning_request_kwargs(config.provider, config.reasoning_effort, model)
    if protocol != "chat":
        return {"reasoning": {"effort": controls["reasoning_effort"], "summary": "auto"}}
    params = {key: value for key, value in controls.items() if key != "extra_body"}
    params.update(controls.get("extra_body") or {})
    if _sends_temperature(agent, model):
        params["temperature"] = config.model_temperature
    return params
