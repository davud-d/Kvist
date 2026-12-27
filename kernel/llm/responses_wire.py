# -*- coding: utf-8 -*-
"""Kvist's chat-completion requests and replies carried over the Responses API.

The agent builds every request and reads every reply in the chat-completion
shape; this is the only place that knows the other one. The ChatGPT client and
every OpenAI-compatible provider found to take ``/responses`` share it.
"""
from __future__ import annotations

from types import SimpleNamespace as NS
from typing import Any

from kernel.llm.anthropic_wire import THINKING_KEY

CHAT = "chat"
RESPONSES = "responses"
# A private key of a request: which channel it must take (the probe asks for each in turn).
WIRE_KEY = "kvist_wire"


def input_items(messages: list[dict], *, system_role: str, namespace: str | None) -> list[dict]:
    items: list[dict] = []
    for message in messages:
        role = message.get("role", "user")
        content = message.get("content") or ""
        if "added_tools" in message:
            items.append({"type": "additional_tools", "role": "developer",
                          "tools": [{"type": "function", "strict": False, **tool["function"]}
                                    for tool in message["added_tools"]]})
            continue
        if role in {"system", "developer"}:
            items.append({"role": system_role, "content": str(content)})
            continue
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": content})
            continue
        # The model's own reasoning goes back ahead of the answer it led to.
        held = message.get(THINKING_KEY) or {}
        items.extend(block for block in held.get("blocks", ()) if block.get("type") == "reasoning")
        if content:
            if isinstance(content, list):
                content = [_content_part(part, role) for part in content]
            items.append({"role": role, "content": content})
        for call in message.get("tool_calls", []):
            items.append(_call_item(call, namespace))
    return items


def _call_item(call: dict, namespace: str | None) -> dict:
    name = call["function"]["name"]
    # A skill's own tool ("__") was offered mid-conversation, outside our namespace.
    spaced = {"namespace": namespace} if namespace and "__" not in name else {}
    return {"type": "function_call", "call_id": call["id"], **spaced,
            "name": name, "arguments": call["function"]["arguments"]}


_AUDIO_FORMAT_MIME: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/mp4",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "opus": "audio/opus",
    "aiff": "audio/aiff",
    "aif": "audio/aiff",
    "webm": "audio/webm",
    "wma": "audio/x-ms-wma",
}


def _content_part(part: dict, role: str) -> dict:
    kind = part.get("type")
    if kind == "text":
        return {"type": "output_text" if role == "assistant" else "input_text", "text": part["text"]}
    if kind == "image_url":
        image = part["image_url"]
        return {"type": "input_image", "image_url": image["url"], "detail": image.get("detail", "auto")}
    if kind == "input_audio":
        if part.get("audio_url"):
            return {"type": "input_audio", "audio_url": part["audio_url"]}
        if part.get("file_id"):
            return {"type": "input_audio", "file_id": part["file_id"]}
        audio = part.get("input_audio")
        if isinstance(audio, dict) and audio.get("data") and audio.get("format"):
            fmt = str(audio["format"]).lower()
            mime = _AUDIO_FORMAT_MIME.get(fmt, f"audio/{fmt}")
            return {"type": "input_audio", "audio_url": f"data:{mime};base64,{audio['data']}"}
    raise ValueError("The Responses API does not support this message content type")


def usage_of(response: Any) -> NS | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    details = getattr(usage, "input_tokens_details", None)
    # No details object means the cache count is unknown, not zero: None keeps it out of the cost maths.
    return NS(prompt_tokens=usage.input_tokens, completion_tokens=usage.output_tokens,
              total_tokens=usage.total_tokens,
              prompt_tokens_details=NS(cached_tokens=getattr(details, "cached_tokens", None)),
              completion_tokens_details=getattr(usage, "output_tokens_details", None))


def incomplete_reason(response: Any) -> str:
    """Why a response is incomplete, as a chat finish reason: the filter, or the output cap."""
    reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
    return "content_filter" if reason == "content_filter" else "length"


def chunk(content: str = "", calls: list | None = None, usage: Any = None, reasoning: str = "") -> NS:
    return NS(choices=[NS(delta=NS(content=content, tool_calls=calls or [], reasoning_content=reasoning),
                          finish_reason=None)], usage=usage)


def _tool_call(item: Any, index: int, arguments: str | None = None) -> NS:
    if getattr(item, "namespace", None) not in (None, "kvist"):
        raise RuntimeError("The provider returned an unexpected tool namespace")
    return NS(index=index, id=item.call_id, type="function",
              function=NS(name=item.name, arguments=item.arguments if arguments is None else arguments))


def _argument_piece(index: int, arguments: str) -> NS:
    return NS(index=index, id=None, type="function", function=NS(name=None, arguments=arguments))


def _finished_call(event: Any, open_calls: dict[int, list]):
    """What a finished call adds to what its stream already sent: the call itself if it never
    opened, its arguments if none streamed (a call without parameters may send no deltas)."""
    call = open_calls.get(event.output_index)
    if call is None:
        open_calls[event.output_index] = [len(open_calls), True]
        yield chunk(calls=[_tool_call(event.item, open_calls[event.output_index][0])])
        return
    if not call[1]:
        call[1] = True
        yield chunk(calls=[_argument_piece(call[0], event.item.arguments)])


def merged_calls(pieces: list) -> list:
    """The whole calls of a stream that sent each call's arguments in pieces."""
    calls: dict[int, NS] = {}
    for piece in pieces:
        call = calls.get(piece.index)
        if call is None:
            calls[piece.index] = NS(index=piece.index, id=piece.id, type="function",
                                    function=NS(name=piece.function.name, arguments=piece.function.arguments or ""))
            continue
        call.function.arguments += piece.function.arguments or ""
    return [calls[index] for index in sorted(calls)]


def event_chunks(event: Any, open_calls: dict[int, list]):
    """The chat-completion chunks one Responses stream event stands for; failures are the caller's."""
    if event.type == "response.output_text.delta":
        yield chunk(content=event.delta)
    elif event.type == "response.reasoning_summary_text.delta":
        yield chunk(reasoning=event.delta)
    elif event.type == "response.output_item.added" and event.item.type == "function_call":
        open_calls[event.output_index] = [len(open_calls), False]
        yield chunk(calls=[_tool_call(event.item, open_calls[event.output_index][0], "")])
    elif event.type == "response.function_call_arguments.delta" and event.delta:
        call = open_calls[event.output_index]
        call[1] = True
        yield chunk(calls=[_argument_piece(call[0], event.delta)])
    elif event.type == "response.output_item.done" and event.item.type == "function_call":
        yield from _finished_call(event, open_calls)
    elif event.type == "response.completed":
        yield chunk(usage=usage_of(event.response))


def collect(chunks: Any) -> NS:
    """A streamed reply as the whole reply a request without streaming returns."""
    text, reasoning, pieces, blocks, usage, finish = [], [], [], [], None, None
    for part in chunks:
        delta = part.choices[0].delta
        text.append(delta.content or "")
        reasoning.append(getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or "")
        pieces.extend(delta.tool_calls or [])
        blocks = getattr(part, "thinking_blocks", None) or blocks
        finish = part.choices[0].finish_reason or finish
        usage = part.usage or usage
    calls = merged_calls(pieces)
    message = NS(content="".join(text), reasoning="".join(reasoning), tool_calls=calls, thinking_blocks=blocks)
    finish = finish or ("tool_calls" if calls else "stop")
    return NS(choices=[NS(message=message, finish_reason=finish)], usage=usage)


def _request(kwargs: dict) -> dict:
    """A chat-completion request as ``responses.create`` takes it, for an OpenAI-compatible provider."""
    request = {key: value for key, value in kwargs.items()
               if key in ("model", "timeout", "extra_body", "extra_headers", "prompt_cache_key")}
    request["input"] = input_items(kwargs["messages"], system_role="system", namespace=None)
    # Kvist keeps the conversation itself; the reasoning comes back encrypted so it can be replayed.
    request["store"] = False
    request["include"] = ["reasoning.encrypted_content"]
    if kwargs.get("reasoning_effort"):
        request["reasoning"] = {"effort": kwargs["reasoning_effort"], "summary": "auto"}
    if kwargs.get("response_format"):
        request["text"] = {"format": kwargs["response_format"]}
    max_output = kwargs.get("max_tokens") or kwargs.get("max_completion_tokens")
    if max_output:
        request["max_output_tokens"] = max_output
    if kwargs.get("tools"):
        request["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in kwargs["tools"]]
    choice = kwargs.get("tool_choice")
    if isinstance(choice, dict):
        choice = {"type": "function", "name": choice["function"]["name"]}
    if choice:
        request["tool_choice"] = choice
    return request


def _reasoning_block(item: Any) -> dict | None:
    """A reasoning item worth replaying: one that carries the thought itself, sealed (OpenAI) or as a
    summary, which gateways hand to DeepSeek and Kimi. A bare id of an unstored item points nowhere."""
    if getattr(item, "type", None) != "reasoning":
        return None
    if not (getattr(item, "encrypted_content", None) or getattr(item, "summary", None)):
        return None
    return item.model_dump(exclude_none=True)


def _failure(event: Any) -> RuntimeError:
    error = getattr(getattr(event, "response", None), "error", None) or getattr(event, "error", None)
    code = getattr(error, "code", None) or getattr(event, "code", None) or event.type
    # Server error text can echo inputs; expose only the structured code.
    return RuntimeError(f"Response failed ({code}) / Ответ не завершён.")


def _stream(events: Any):
    open_calls: dict[int, list] = {}
    blocks: list[dict] = []
    completed = False
    try:
        for event in events:
            if event.type in {"response.failed", "error"}:
                raise _failure(event)
            if event.type == "response.output_item.done":
                block = _reasoning_block(event.item)
                if block:
                    blocks.append(block)
            if event.type == "response.incomplete":
                # The output cap: keep what was produced, as for any cut-off answer.
                last = chunk(usage=usage_of(event.response))
                last.choices[0].finish_reason = incomplete_reason(event.response)
            elif event.type == "response.completed":
                last = chunk(usage=usage_of(event.response))
            else:
                for part in event_chunks(event, open_calls):
                    # The name "reasoning", unlike "reasoning_content", is never echoed back to a chat endpoint.
                    delta = part.choices[0].delta
                    delta.reasoning, delta.reasoning_content = delta.reasoning_content, None
                    yield part
                continue
            completed = True
            last.thinking_blocks = blocks
            yield last
    finally:
        close = getattr(events, "close", None)
        if close is not None:
            close()
    if not completed:
        raise RuntimeError("The response stream ended before completion / Поток ответа прерван до завершения.")


def _whole(response: Any) -> NS:
    status = getattr(response, "status", None)
    if status == "failed":
        raise _failure(NS(response=response, type="response.failed"))
    text, reasoning, calls, blocks = [], [], [], []
    # A provider without the endpoint may answer 200 with some other shape: that is an empty reply.
    for item in getattr(response, "output", None) or []:
        if item.type == "message":
            text.extend(part.text for part in item.content if part.type == "output_text")
        elif item.type == "reasoning":
            reasoning.extend(part.text for part in item.summary or [])
            block = _reasoning_block(item)
            if block:
                blocks.append(block)
        elif item.type == "function_call":
            calls.append(_tool_call(item, len(calls)))
    message = NS(content="".join(text), reasoning="".join(reasoning), tool_calls=calls, thinking_blocks=blocks)
    finish = incomplete_reason(response) if status == "incomplete" else "tool_calls" if calls else "stop"
    return NS(choices=[NS(message=message, finish_reason=finish)], usage=usage_of(response))


def create(client: Any, kwargs: dict) -> Any:
    """Send a chat-completion request to ``/responses`` and answer in the chat-completion shape."""
    request = _request(kwargs)
    if kwargs.get("stream"):
        # Opened here, not on first iteration, so a refusal raises where the caller can retry it.
        return _stream(client.responses.create(**request, stream=True))
    return _whole(client.responses.create(**request))
