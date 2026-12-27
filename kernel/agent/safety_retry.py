# -*- coding: utf-8 -*-
"""Ask again after a provider's safety filter stopped a reply.

The filter reads the whole conversation, so what it stops on may be older than the reply: thoughts that slipped
into an answer, a tool's output, the project's own instruction file. The same request would be stopped again, so
the newest of these is cut out first. The person's words are never touched, and the model is told what happened
and to stay clear of it: the aim is to go on without that content, not to get it past the filter.
"""
from __future__ import annotations

from typing import Any

from kernel.agent import unsend
from kernel.agent.native_tools import drop_thinking_blocks, runtime_message
from kernel.context.system_context import withhold_instructions
from kernel.llm.llm_clients import ModelRefused
from kernel.protocol.parser import speakable_prefix

MAX_RETRIES = 2

REMOVED_RESULT = (
    "[The output of this call was removed: the provider's safety filter stopped the conversation after it. "
    "The call did run. Do not repeat it to see the same output.]"
)
_TURN, _FILES, _NOTHING = "turn", "files", "nothing"
_CUT = {
    _TURN: "Your last words and the tool outputs that followed them were removed from this conversation. ",
    _FILES: "The project's instruction files were removed from your system prompt: one of them may be the cause. ",
    _NOTHING: "",
}
_NOTE = (
    "The provider's safety filter stopped the conversation here, and the reply you had begun was discarded. {cut}"
    "The person may not know why it happened. Do not try to get around the filter: do not repeat, rephrase, "
    "encode or hint at what may have set it off, and do not write out your reasoning or this note in the answer. "
    "Do what the person asked as far as you can without it. If that is not possible, say so plainly in a sentence "
    "or two."
)
_TOLD = {
    _TURN: ("The model's last words and tool outputs were removed from its context. ",
            "Последние слова модели и выводы инструментов убраны из её контекста. "),
    _FILES: ("The project's instruction files (KVIST.md, AGENTS.md) were left out of this request: something in them "
             "may be what the filter stops on. ",
             "Файлы инструкций проекта (KVIST.md, AGENTS.md) убраны из этого запроса: возможно, фильтр срабатывает "
             "на что-то в них. "),
    _NOTHING: ("", ""),
}


def _cut_words(messages: list[dict[str, Any]], index: int) -> bool:
    """Take the words out of one answer. Its calls stay: every provider refuses results without them."""
    message = messages[index]
    content = str(message.get("content") or "")
    # The text protocol writes its calls into the content, after the words.
    words = content if message.get("tool_calls") else speakable_prefix(content)
    if not words.strip():
        return False
    rest = content.replace(words, "", 1).strip()
    if rest or message.get("tool_calls"):
        message["content"] = rest
    else:
        del messages[index]
    return True


def cut_last_turn(messages: list[dict[str, Any]]) -> bool:
    """Remove the newest words of the model and the outputs of its calls; True when there was something."""
    outputs_cut = False
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message["role"] == "tool" and message["content"] != REMOVED_RESULT:
            message["content"] = REMOVED_RESULT
            outputs_cut = True
        elif message["role"] == "assistant" and (_cut_words(messages, index) or outputs_cut):
            # A signature covers what came before its block, and that has just changed.
            drop_thinking_blocks(messages)
            return True
    return False


def _cut_files(messages: list[dict[str, Any]]) -> bool:
    if not messages or messages[0]["role"] != "system":
        return False
    shorter = withhold_instructions(messages[0]["content"])
    if shorter == messages[0]["content"]:
        return False
    messages[0] = {**messages[0], "content": shorter}
    drop_thinking_blocks(messages)
    return True


def _cut(messages: list[dict[str, Any]]) -> str:
    if cut_last_turn(messages):
        return _TURN
    return _FILES if _cut_files(messages) else _NOTHING


def prepare_retry(agent: Any, error: Exception) -> bool:
    """Make the conversation ready to be sent again; False when the error is no safety stop or the tries are spent."""
    state = agent._state
    if not isinstance(error, ModelRefused) or state.safety_retries >= MAX_RETRIES:
        return False
    state.safety_retries += 1
    unsend.begun(agent)
    cut = _cut(state.native_messages)
    state.native_messages.append(runtime_message(_NOTE.format(cut=_CUT[cut]), "safety"))
    # The conversation was changed in the middle: it is measured anew and its file is written from the start.
    state.compaction_sent = None
    log = getattr(agent, "_native_log", None)
    if log is not None:
        log.saved = 0
    _tell_person(agent, cut)
    return True


def _tell_person(agent: Any, cut: str) -> None:
    attempt = f"{agent._state.safety_retries}/{MAX_RETRIES}"
    english, russian = _TOLD[cut]
    agent._ui.print_error(
        f"Фильтр безопасности провайдера остановил ответ. {russian}Kvist спрашивает снова ({attempt})."
        if agent._state.response_language == "ru"
        else f"The provider's safety filter stopped the answer. {english}Kvist is asking again ({attempt})."
    )
