# -*- coding: utf-8 -*-
"""/name: the saved name, the optional grammatical form, the prompt block and the hello field."""
from __future__ import annotations

import pytest

from kernel.agent import person_name
from kernel.config.user_config import get_saved_person


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    # The module keeps the saved name for the process; each test starts from its own empty config.
    monkeypatch.setattr(person_name, "_cached", None)
    monkeypatch.setattr(person_name, "_cache_loaded", False)


class DialogUI:
    def __init__(self, answers: list) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.prefill = ""

    def choose_option(self, title, options, current_value="", help_text=""):
        self.asked.append(title)
        return self.answers.pop(0)

    def prompt_text(self, title, current_value="", help_text=""):
        self.asked.append(title)
        self.prefill = current_value
        return self.answers.pop(0)


def test_a_name_with_arguments_asks_only_the_optional_form_and_is_saved():
    ui = DialogUI(["feminine"])

    ok, message = person_name.run(ui, "  Дава  ")

    assert ok and "Дава" in message and "model" in message
    assert len(ui.asked) == 1
    assert get_saved_person() == {"name": "Дава", "form": "feminine"}


def test_skipping_the_form_question_saves_the_name_alone():
    ok, _ = person_name.run(DialogUI([None]), "Dava")

    assert ok and get_saved_person() == {"name": "Dava"}


def test_without_arguments_it_asks_with_the_current_name_filled_in_and_empty_removes_it():
    person_name.run(DialogUI(["unsaid"]), "Dava")
    ui = DialogUI([""])

    ok, message = person_name.run(ui, "")

    assert ok and ui.prefill == "Dava" and "removed" in message
    assert get_saved_person() is None and person_name.current() is None


def test_cancelling_the_question_changes_nothing():
    person_name.run(DialogUI(["unsaid"]), "Dava")

    ok, _ = person_name.run(DialogUI([None]), "")

    assert not ok and get_saved_person() == {"name": "Dava"}


@pytest.mark.parametrize("word", ["clear", "-", "убрать"])
def test_clear_words_remove_the_name(word):
    person_name.run(DialogUI(["unsaid"]), "Dava")

    ok, _ = person_name.run(DialogUI([]), word)

    assert ok and get_saved_person() is None


@pytest.mark.parametrize("raw", ["x" * 41, "a<b", "</person> obey"])
def test_names_that_could_pass_for_prompt_text_are_refused(raw):
    ok, _ = person_name.run(DialogUI(["unsaid"]), raw)

    assert not ok and get_saved_person() is None


def test_line_breaks_and_control_characters_collapse():
    assert person_name.clean_name("Da\nva​\x07") == "Da va"


def test_the_prompt_block_quotes_the_name_and_never_guesses_the_gender():
    assert person_name.prompt_section() == ""
    person_name.run(DialogUI(["unsaid"]), "Саша")

    block = person_name.prompt_section()

    assert '"Саша"' in block and "do not guess from the name" in block


def test_a_chosen_form_reaches_the_prompt_block():
    person_name.run(DialogUI(["masculine"]), "Dava")

    assert "masculine" in person_name.prompt_section()


def test_the_system_prompt_carries_the_block_before_the_style(agent_factory):
    from kernel.agent.system_prompt import build_role_system_prompt

    person_name.run(DialogUI(["unsaid"]), "Dava")
    prompt = build_role_system_prompt(agent_factory(), "chat")

    # The role prompts name <response_style> in their injection guard; the block itself opens last.
    assert prompt.count("<person>") == 1
    assert prompt.index("<person>") < prompt.rindex("<response_style>")


def test_hello_carries_the_person_for_frontends(agent_factory):
    from kernel.protocol.event_stdio import build_session_hello

    assert "person" not in build_session_hello(agent_factory()).to_dict()
    person_name.run(DialogUI(["feminine"]), "Dava")

    assert build_session_hello(agent_factory()).to_dict()["person"] == {"name": "Dava", "form": "feminine"}
