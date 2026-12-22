# -*- coding: utf-8 -*-
"""The ``/memory`` dialog: what it shows about a record and what its actions store."""
from __future__ import annotations

import sys
import time
from contextlib import nullcontext
from types import ModuleType

import pytest

from kernel.memory import MemoryService
from kernel.memory.dialog import run_dialog
from kernel.memory.page import Page, Said
from kernel.memory.store import PERSON


class ScriptedUI:
    """Answers ``choose_option`` and ``prompt_text`` from queues and keeps what each dialog showed."""

    def __init__(self, choices: list, texts: list | None = None) -> None:
        self.choices = list(choices)
        self.texts = list(texts or [])
        self.shown: list[dict] = []

    def choose_option(self, title, options, current_value="", help_text=""):
        self.shown.append({"title": title, "options": options, "help": help_text})
        return self.choices.pop(0)

    def prompt_text(self, title, current_value="", help_text=""):
        return self.texts.pop(0)


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    (tmp_path / "project").mkdir()
    return MemoryService(tmp_path / "project", with_user_scope=True)


def _dialog(tmp_path, ui, confirm=lambda *_: True):
    return run_dialog(tmp_path / "project", ui, confirm, ru=False, model=None, session="",
                      stoppable=lambda: nullcontext(lambda: False))


def test_the_card_says_where_who_and_when_a_record_was_kept(tmp_path, memory):
    record = memory.remember("Run tests with -x", kind="decision", trust=PERSON, actor=PERSON)["record"]
    ui = ScriptedUI(["all", record["id"], "back", None, None])

    _dialog(tmp_path, ui)

    card = ui.shown[2]["help"]
    assert "this project only" in card
    assert "Written by: you" in card
    assert "Created " in card and "Sources:" in card


def test_a_preference_for_every_project_is_labelled_everywhere(tmp_path, memory):
    record = memory.remember("Answer in Russian", kind="preference", trust=PERSON, actor=PERSON, scope="user")["record"]
    ui = ScriptedUI(["user", record["id"], None, None, None])

    _dialog(tmp_path, ui)

    assert "everywhere" in ui.shown[2]["help"]
    assert ui.shown[1]["options"][0]["description"].count("everywhere") == 1


def test_the_background_list_holds_recaps_and_what_the_extractor_wrote(tmp_path, memory):
    manual = memory.remember("A fact I stated", kind="project_fact", trust=PERSON, actor=PERSON)["record"]
    store = memory.workspace
    store.remember("A fact it found", kind="project_fact", trust="inferred", actor="extractor")
    ui = ScriptedUI(["background", None, None])

    _dialog(tmp_path, ui)

    listed = [option["value"] for option in ui.shown[1]["options"]]
    assert manual["id"] not in listed and len(listed) == 1


def test_editing_through_the_dialog_makes_the_record_the_persons(tmp_path, memory):
    record = memory.workspace.remember("Uses pytest", kind="project_fact", trust="inferred", actor="extractor")[1]
    ui = ScriptedUI(["all", record.id, "edit", None, None, None], texts=["Uses pytest -x"])

    _dialog(tmp_path, ui)

    stored = memory.get(record.id)
    assert stored["content"] == "Uses pytest -x" and stored["trust"] == "person" and stored["version"] == 2


def test_forgetting_asks_and_a_no_keeps_the_record(tmp_path, memory):
    record = memory.remember("Keep me", kind="decision", trust=PERSON, actor=PERSON)["record"]
    ui = ScriptedUI(["all", record["id"], "forget", None, None, None])

    _dialog(tmp_path, ui, confirm=lambda *_: False)

    assert memory.get(record["id"])["content"] == "Keep me"


def test_marking_stale_needs_a_reason(tmp_path, memory):
    record = memory.remember("Old build command", kind="decision", trust=PERSON, actor=PERSON)["record"]
    ui = ScriptedUI(["all", record["id"], "stale", None, None, None], texts=["   "])

    _dialog(tmp_path, ui)

    assert memory.get(record["id"])["status"] == "active"


def test_adding_a_record_lands_in_the_chosen_scope(tmp_path, memory):
    ui = ScriptedUI(["add", "user", None], texts=["Prefer short answers"])

    _dialog(tmp_path, ui)

    assert [r.content for r in memory.user.list()] == ["Prefer short answers"]
    assert memory.workspace.list() == []


def test_leaving_the_dialog_prints_nothing(tmp_path, memory):
    assert _dialog(tmp_path, ScriptedUI([None])) == ""


def test_show_everything_returns_the_full_explanation(tmp_path, memory):
    record = memory.remember("Explain me", kind="decision", trust=PERSON, actor=PERSON)["record"]
    ui = ScriptedUI(["all", record["id"], "full"])

    text = _dialog(tmp_path, ui)

    assert record["id"] in text and "History:" in text


def _page(tmp_path, text="Name the full path", quote="you never say the full path", sessions=("a",), **extra):
    page = Page(tmp_path / "project")
    for session in sessions:
        _outcome, line = page.keep(Said("rule", text, quote, **extra), origin="told", session=session,
                                   at=1_766_000_000.0)
    return page, line


def test_the_main_menu_starts_with_the_page_and_getting_acquainted(tmp_path, memory):
    _page(tmp_path)
    ui = ScriptedUI([None])

    _dialog(tmp_path, ui)

    first, second = ui.shown[0]["options"][:2]
    assert (first["value"], second["value"]) == ("page", "meet")
    assert first["label"].endswith("(1)")


def test_a_line_card_is_readable_where_help_text_is_not_drawn(tmp_path, memory):
    _, line = _page(tmp_path, sessions=("a", "b"), everywhere=True, when="for reports")
    ui = ScriptedUI(["page", line.id, "back", None, None])

    _dialog(tmp_path, ui)

    [row] = ui.shown[1]["options"]
    assert row["label"] == line.text and line.quote in row["description"] and "2" in row["description"]
    card = ui.shown[2]
    shown = " ".join([card["title"], *[option["description"] for option in card["options"]]])
    day = time.strftime("%Y-%m-%d", time.localtime(line.said_at))
    assert card["title"] == line.text
    for fact in (line.quote, day, "in 2 conversations", "every project", "for reports"):
        assert fact in shown


def test_rewording_a_line_keeps_the_words_it_rests_on(tmp_path, memory):
    page, line = _page(tmp_path)
    ui = ScriptedUI(["page", line.id, "edit", None, None], texts=["Always give the path from the root"])

    _dialog(tmp_path, ui)

    [changed] = page.lines()
    assert changed.text == "Always give the path from the root" and changed.quote == line.quote


def test_a_refused_rewording_is_answered_and_changes_nothing(tmp_path, memory):
    page, line = _page(tmp_path)
    ui = ScriptedUI(["page", line.id, "edit"], texts=["x" * 500])

    text = _dialog(tmp_path, ui)

    assert text and page.lines()[0].text == line.text


def test_removing_a_line_does_not_ask(tmp_path, memory):
    page, line = _page(tmp_path)
    _page(tmp_path, "Answer briefly", "shorter please")
    ui = ScriptedUI(["page", line.id, "drop", None, None])

    _dialog(tmp_path, ui, confirm=lambda *_: pytest.fail("it can be said again"))

    assert [found.text for found in page.lines()] == ["Answer briefly"]


def test_an_empty_page_is_answered_rather_than_listed(tmp_path, memory):
    ui = ScriptedUI(["page"])

    text = _dialog(tmp_path, ui)

    assert text and len(ui.shown) == 1


def test_getting_acquainted_runs_from_the_menu_and_leaving_it_returns_there(tmp_path, memory, monkeypatch):
    calls, answers = [], ["", "2 lines kept"]
    stand_in = ModuleType("kernel.memory.meet")
    stand_in.run_dialog = lambda workspace, ui, confirm, ru, *, model, stoppable: (
        calls.append((workspace, ui, ru, model)) or answers.pop(0))
    monkeypatch.setitem(sys.modules, "kernel.memory.meet", stand_in)
    ui = ScriptedUI(["meet", "meet"])

    text = _dialog(tmp_path, ui)

    assert text == "2 lines kept"
    assert calls == [(tmp_path / "project", ui, False, None)] * 2
