# -*- coding: utf-8 -*-
"""Tool-call markup that leaks into a model's plain text.

A model asked for words alone, with no tools in the request, still sometimes
answers with a call in its own chat-template syntax: DeepSeek's
``<｜DSML｜function_calls>``, or ``<|tool_call|>`` and chat-template tokens.
The provider turns that into ``tool_calls`` only when tools were offered, so
otherwise it arrives as ``content`` and would be shown as if it were words.
"""
from __future__ import annotations

import re

# Plain ``<|`` is not matched: Haskell and Elixir use it as an operator.
TOOL_MARKUP_PATTERN = r"</?｜|<\|(?:DSML|tool_call|im_start|im_end)"
TOOL_MARKUP_RE = re.compile(TOOL_MARKUP_PATTERN)


def before_tool_markup(text: str) -> str:
    """The text up to the first piece of tool-call markup."""
    match = TOOL_MARKUP_RE.search(text)
    return text[:match.start()] if match else text
