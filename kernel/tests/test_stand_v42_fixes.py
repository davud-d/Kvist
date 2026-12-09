# -*- coding: utf-8 -*-
"""Fixes from stand run v42: language of examples, refusal texts, a report after errors."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from kernel.agent.system_prompt import build_role_system_prompt, localized_examples
from kernel.sandbox.terminal import denial_text

PROMPTS = Path(__file__).resolve().parents[1] / "prompts" / "system"
TAGGED = ("native_tools.txt", "aside_prompt.txt", "narrator_prompt.txt", "constitution.txt", "chat_prompt.txt")
RUSSIAN_EXAMPLES = ("щас", "ща гляну", "нашла", "Нет, тут я поспорю", "чат-режиме", "я посмотрела")


def test_localized_examples_keeps_one_side():
    text = "a <ru>рус</ru><other>eng</other> b"
    assert localized_examples(text, "ru") == "a рус b"
    assert localized_examples(text, "en") == "a eng b"
    assert localized_examples(text, None) == "a eng b"


@pytest.mark.parametrize("name", TAGGED)
def test_english_request_gets_no_russian_examples(name):
    text = (PROMPTS / name).read_text(encoding="utf-8")
    english = localized_examples(text, "en")
    russian = localized_examples(text, "ru")
    for phrase in RUSSIAN_EXAMPLES:
        assert phrase not in english
    for shown in (english, russian):
        assert not re.search(r"</?(ru|other)>", shown)


def test_russian_request_keeps_the_register_examples():
    text = localized_examples((PROMPTS / "native_tools.txt").read_text(encoding="utf-8"), "ru")
    assert "«ща гляну»" in text and "«нашла»" in text
    constitution = localized_examples((PROMPTS / "constitution.txt").read_text(encoding="utf-8"), "ru")
    assert "**Нет, тут я поспорю**" in constitution


@pytest.mark.parametrize("language,present,absent", [("en", "**I disagree**", "щас"), ("ru", "щас", "**I disagree**")])
def test_role_prompt_follows_the_request_language(agent_factory, language, present, absent):
    agent = agent_factory()
    agent._state.response_language = language
    prompt = build_role_system_prompt(agent, "coder", native_tools=True)
    assert present in prompt
    assert absent not in prompt


def test_person_refusal_names_the_person_and_drops_the_allowlist():
    text = denial_text("Command 'sqlite3' is not allowed. Allowed: awk, bash, python", asked=True)
    assert "the person declined this command" in text
    assert "Allowed:" not in text and "python" not in text
    assert "same request" in text


def test_refusal_without_anyone_to_ask_says_so():
    text = denial_text("Risk assessment: 'python' executes code → moderate", asked=False)
    assert "there was no one to ask" in text
    assert "declined" not in text.split(" What was")[0]


def test_error_limit_asks_for_a_report_before_stopping(agent_factory):
    agent = agent_factory()
    limit = agent.config.max_consecutive_errors
    agent._state.error_history = ["Deletion of 'a' denied"]
    agent._state.consecutive_errors = limit
    assert agent._build_early_stop_message(5) is None
    assert "your next response is your answer to the person" in agent._state.pending_instruction
    # Asked once, not appended again on the same count.
    agent._build_early_stop_message(6)
    assert agent._state.pending_instruction.count("actions in a row have failed") == 1
    agent._state.consecutive_errors = limit + 1
    assert "Too many consecutive errors" in agent._build_early_stop_message(7)
