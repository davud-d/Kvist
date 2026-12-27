# -*- coding: utf-8 -*-
"""Tell a provider's safety stop from any other end of a reply, whichever provider it is.

There is no common form for it: Anthropic has a stop reason, OpenAI-compatible APIs a finish reason or an
error code, and gateways, custom ones included, often only a sentence in a 400.
"""
from __future__ import annotations

from typing import Any

from kernel.llm.llm_clients import ModelRefused

# "sensitive" is Zhipu's word; the upper-case Gemini reasons reach us through gateways that do not translate them.
_FINISH_REASONS = frozenset({
    "content_filter", "content_filtered", "refusal", "safety", "prohibited_content", "blocklist", "sensitive",
})
_ERROR_MARKERS = (
    "content_filter", "content filter", "content_policy", "content policy", "content management policy",
    "usage policy", "usage policies", "safety system", "safety filter", "policy_violation",
    "cyber_policy", "bio_policy", "invalid_prompt", "prohibited_content",
    "content exists risk",  # DeepSeek
    "data_inspection_failed", "datainspectionfailed",  # Alibaba
)


def raise_if_filtered(choices: Any) -> None:
    """Raise ``ModelRefused`` when a reply or a stream chunk says that a filter ended it."""
    reason = getattr(choices[0], "finish_reason", None) if choices else None
    if isinstance(reason, str) and reason.casefold() in _FINISH_REASONS:
        raise ModelRefused(None, vendor=None)


def as_safety_stop(error: BaseException | None) -> ModelRefused | None:
    """The error as a safety stop, or ``None`` when it is something else."""
    if error is None or isinstance(error, ModelRefused):
        return error
    text = str(error).casefold()
    return ModelRefused(None, vendor=None) if any(marker in text for marker in _ERROR_MARKERS) else None


def raise_if_safety_stop(error: Exception) -> None:
    stopped = as_safety_stop(error)
    if stopped is error:
        raise error
    if stopped is not None:
        raise stopped from error
