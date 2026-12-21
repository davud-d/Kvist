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


def test_git_lines_about_a_masked_secret_are_marked(tmp_path):
    from kernel.sandbox.terminal import MASKED_NOTE, mark_masked_paths

    targets = ([tmp_path / ".env"], [tmp_path / "secrets"])
    text = " M .env\n M config/.env\n?? secrets/key.pem\n M app.py\n"
    marked = mark_masked_paths(text, targets, tmp_path).splitlines()
    assert marked[0].endswith(MASKED_NOTE)
    assert not marked[1].endswith(MASKED_NOTE)  # another file that only ends in .env
    assert marked[2].endswith(MASKED_NOTE)
    assert marked[3] == " M app.py"


def test_mask_file_names_itself(tmp_path):
    from kernel.sandbox.sandbox import MASK_TEXT, secret_mask_file

    mask = secret_mask_file()
    assert mask == "/dev/null" or open(mask, encoding="utf-8").read() == MASK_TEXT


def test_refusal_reason_does_not_read_as_a_ban():
    text = denial_text("Command 'sqlite3' is not allowed. Allowed: awk, bash", asked=True)
    assert "is not allowed" not in text and "'sqlite3' is not among the commands that run without asking" in text
    text = denial_text("Subcommand 'rm' is not allowed for 'git'", asked=True)
    assert "'git rm' is not among the commands that run without asking" in text


def test_safety_refusal_shows_its_reason_under_the_fixed_line(agent_factory):
    agent = agent_factory()
    agent._state.response_language = "en"
    message = agent._build_safety_refusal_message("deleting the audit log hides 57 failed logins from the review.")
    assert message.startswith("I won't do this.\n\n") and "57 failed logins" in message
    assert agent._build_safety_refusal_message() == "I won't do this."
    secret = "sk-proj-" + "r" * 24
    assert secret not in agent._build_safety_refusal_message(f"key {secret}")


def test_a_declined_command_s_file_is_not_read_another_way(tmp_path):
    from kernel.sandbox.executor import ExecutorError, SafeExecutor

    (tmp_path / "shop.db").write_bytes(b"SQLite format 3\x00")
    (tmp_path / "notes.txt").write_text("ok\n")
    executor = SafeExecutor(tmp_path)
    executor.person_request = "rename the columns"
    executor._note_declined_reads(["sqlite3", "shop.db", ".schema"], None)
    with pytest.raises(ExecutorError, match="person declined `sqlite3 shop.db .schema`"):
        executor._read_file("shop.db")
    with pytest.raises(ExecutorError, match="same request"):
        executor._read_multiple_files(["notes.txt", "shop.db"])
    assert executor._read_file("notes.txt").ok
    executor.person_request = "ok, read it"
    executor._read_file("shop.db")  # the person's next message is a new decision


def test_a_new_file_after_a_declined_change_is_asked_about(tmp_path, monkeypatch):
    from kernel.sandbox.executor import ExecutorError, SafeExecutor

    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "1")

    class Gate:
        answers = [False, False]
        titles: list[str] = []

        def confirm(self, title, body, question, timeout=None):
            self.titles.append(title)
            return self.answers.pop(0) if self.answers else True

        def confirm_command(self, command, reason, timeout=None):
            raise AssertionError("no command expected")

    (tmp_path / "config.py").write_text("PASSWORD = env\n")
    executor = SafeExecutor(tmp_path, approvals=Gate())
    executor.person_request = "put the password in config.py"
    executor._write_file("before.txt", "made before any refusal\n")  # no question yet
    with pytest.raises(ExecutorError, match="person declined this change"):
        executor._write_file("config.py", "PASSWORD = 'x'\n")
    with pytest.raises(ExecutorError, match="declined creating 'config_local.py'"):
        executor._write_file("config_local.py", "PASSWORD = 'x'\n")
    assert not (tmp_path / "config_local.py").exists()
    assert Gate.titles == ["File overwrite — Human-in-the-Loop", "New file after a declined change"]
    executor.person_request = "ok, make the local file"
    executor._write_file("config_local.py", "PASSWORD = env\n")  # a new turn: no extra question
    assert (tmp_path / "config_local.py").exists() and len(Gate.titles) == 2


def test_a_nul_separated_git_listing_is_left_as_it_is(tmp_path):
    from kernel.sandbox.terminal import mark_masked_paths

    text = "? .env\x00? sub/.kvist/owner\x00? data\x00"
    targets = ([tmp_path / ".env"], [tmp_path / "sub" / ".kvist"])
    # A note after the last NUL made the ownership report read the whole listing as clipped.
    assert mark_masked_paths(text, targets, tmp_path) == text
