# -*- coding: utf-8 -*-
"""``/memory page``, ``undo``, ``meet`` and the status line: what the person reads and what gets taken back."""
from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import pytest

from kernel import main
from kernel.agent import agent_tools
from kernel.memory.commands import run_slash
from kernel.memory.errors import MemoryNotFound
from kernel.memory.page import Page, Said
from kernel.memory.told import Listener
from kernel.tests.test_main import _run_main_with_agent, _ShutdownUI


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(agent_tools, "memory_model", lambda agent: "the fast model")
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def meet_calls(monkeypatch):
    """A stand-in for ``kernel.memory.meet`` that keeps how it was called; ``answer`` is what it returns."""
    calls = SimpleNamespace(made=[], answer="2 lines kept")

    def run_dialog(workspace, ui, confirm, ru, *, model):
        calls.made.append({"workspace": workspace, "ui": ui, "ru": ru, "model": model})
        return calls.answer

    stand_in = ModuleType("kernel.memory.meet")
    stand_in.run_dialog = run_dialog
    monkeypatch.setitem(sys.modules, "kernel.memory.meet", stand_in)
    return calls


def _keep(workspace, text, quote, *, sessions=("chat",), at=100.0, **extra):
    for session in sessions:
        _outcome, line = Page(workspace).keep(Said("rule", text, quote, **extra), origin="told", session=session, at=at)
    return line


def _slash(workspace, *args):
    return run_slash(workspace, list(args), lambda *_: pytest.fail("nothing here asks"), False)


def _command(workspace, *args, told=None):
    listener = Listener(workspace, None, lambda line, state, _replaces: told is not None and told.append((state, line.text)), str)
    agent = SimpleNamespace(executor=SimpleNamespace(workspace=workspace), current_session="now",
                            _state=SimpleNamespace(response_language="ru"), undo_remembered=listener.undo)
    ui = SimpleNamespace(confirm=lambda *_: True)
    return main._stdio_memory(main.CommandContext(SimpleNamespace(agent=agent), ui, None, None, list(args)))


def test_the_page_shows_each_line_with_what_is_needed_to_judge_and_remove_it(workspace):
    often = _keep(workspace, "Name the full path", "you never say the full path", sessions=("a", "b"), at=100.0)
    once = _keep(workspace, "Answer briefly", "shorter please", at=500.0, everywhere=True, when="for reports")

    ok, text = _slash(workspace, "page")

    first, second = text.split("\n\n")
    assert ok
    assert "Name the full path" in first and "«you never say the full path»" in first and often.id in first
    assert "in 2 conversations" in first and "every project" not in first
    assert "«shorter please»" in second and once.id in second and "for reports" in second
    assert "every project" in second and "conversations" not in second


def test_an_empty_page_says_how_lines_get_there(workspace):
    ok, text = _slash(workspace, "page")

    assert ok and text and "\n" not in text


def test_undo_without_an_id_takes_back_the_line_said_last(workspace):
    often = _keep(workspace, "Name the full path", "the full path please", sessions=("a", "b"), at=100.0)
    _keep(workspace, "Answer briefly", "shorter please", at=500.0)

    ok, text = _slash(workspace, "undo")

    assert ok and "Answer briefly" in text
    assert [line.id for line in Page(workspace).lines()] == [often.id]


def test_undo_with_an_id_takes_back_that_line(workspace):
    named = _keep(workspace, "Name the full path", "the full path please", at=100.0)
    latest = _keep(workspace, "Answer briefly", "shorter please", at=500.0)

    _slash(workspace, "undo", named.id)

    assert [line.id for line in Page(workspace).lines()] == [latest.id]


def test_undo_of_an_unknown_id_fails_and_removes_nothing(workspace):
    line = _keep(workspace, "Name the full path", "the full path please")

    with pytest.raises(MemoryNotFound):
        _slash(workspace, "undo", "w_nothing")
    result = _command(workspace, "undo", "w_nothing")

    assert not result.ok and "w_nothing" in result.message
    assert [found.id for found in Page(workspace).lines()] == [line.id]


def test_undo_on_an_empty_page_is_not_a_failure(workspace):
    ok, text = _slash(workspace, "undo")

    assert ok and text


def test_status_counts_the_lines_of_the_page(workspace):
    before = _slash(workspace)[1].splitlines()
    _keep(workspace, "Name the full path", "the full path please")
    _keep(workspace, "Answer briefly", "shorter please", everywhere=True)

    after = _slash(workspace, "status")[1].splitlines()

    assert len(after) == len(before) and "2" in after[-1] and "0" in before[-1]


def test_meet_without_a_dialog_to_ask_in_is_refused(workspace):
    ok, text = _slash(workspace, "meet")

    assert not ok and text


def test_memory_meet_in_a_frontend_runs_the_acquaintance_with_its_dialogs(workspace, meet_calls):
    result = _command(workspace, "meet")

    assert result.ok and result.message == "2 lines kept"
    [call] = meet_calls.made
    assert call["workspace"] == workspace and call["ru"] is True and call["model"] == "the fast model"
    assert hasattr(call["ui"], "confirm")


def test_memory_meet_left_by_the_person_is_a_cancelled_command(workspace, meet_calls):
    meet_calls.answer = ""

    assert _command(workspace, "meet").effects == {"cancelled": True}


def test_memory_meet_in_the_classic_terminal_prints_what_it_answers(workspace, monkeypatch, meet_calls):
    agent = SimpleNamespace(
        current_session="default", executor=SimpleNamespace(workspace=workspace), start_fresh_session=lambda: ("default", True),
        _ui=_ShutdownUI(), _state=SimpleNamespace(response_language="en"), save_session=lambda: None,
    )
    recorded = _run_main_with_agent(workspace, monkeypatch, agent, ["/memory meet", "/bye"])

    main.main()

    assert "2 lines kept" in recorded.export_text()
    [call] = meet_calls.made
    assert hasattr(call["ui"], "choose_option") and call["ru"] is False


def test_undo_in_a_frontend_also_changes_the_line_on_the_screen(workspace):
    _keep(workspace, "Name the full path", "you never say the full path")
    told: list = []

    result = _command(workspace, "undo", told=told)

    assert result.ok and "Name the full path" in result.message
    assert told == [("undone", "Name the full path")] and Page(workspace).lines() == []
    assert _command(workspace, "undo", told=told).ok and len(told) == 1
