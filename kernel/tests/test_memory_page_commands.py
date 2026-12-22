# -*- coding: utf-8 -*-
"""``/memory page``, ``undo``, ``meet`` and the status line: what the person reads and what gets taken back."""
from __future__ import annotations

import io
import json
import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace

import pytest

from kernel import main
from kernel.agent import agent_tools
from kernel.config.user_config import save_memory_processing_allowed
from kernel.memory.commands import run_slash
from kernel.memory.extractor import ModelAccess
from kernel.memory.page import Page, Said
from kernel.memory.told import Listener
from kernel.session_import.model import ImportedSession, ImportedTurn, SessionSummary, Source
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

    def run_dialog(workspace, ui, confirm, ru, *, model, stoppable):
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


def _agent(workspace, told=None, **fields) -> SimpleNamespace:
    """What the two terminals need of an agent for ``/memory``."""
    listener = Listener(workspace, None, lambda news: told is not None and told.append((news.state, news.message(False))), str)
    return SimpleNamespace(**{
        "executor": SimpleNamespace(workspace=workspace), "current_session": "now",
        "undo_remembered": lambda line_id="": listener.undo(line_id) is not None,
        "_state": SimpleNamespace(response_language="en"), "stoppable": lambda: nullcontext(lambda: False), **fields})


def _command(workspace, *args, told=None, ru=False):
    agent = _agent(workspace, told, _state=SimpleNamespace(response_language="ru" if ru else "en"))
    ui = SimpleNamespace(confirm=lambda *_: True)
    return main._stdio_memory(main.CommandContext(SimpleNamespace(agent=agent), ui, None, None, list(args)))


def _classic(workspace, monkeypatch, inputs, ui=None, **fields) -> str:
    """What the classic terminal prints for the lines typed."""
    agent = _agent(workspace, current_session="default", start_fresh_session=lambda: ("default", True),
                   _ui=ui or _ShutdownUI(), save_session=lambda: None, **fields)
    recorded = _run_main_with_agent(workspace, monkeypatch, agent, [*inputs, "/bye"])
    main.main()
    return recorded.export_text()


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


def test_undo_takes_back_the_last_change_and_with_an_id_that_line(workspace):
    first = _keep(workspace, "Name the full path", "the full path please", at=900.0)
    _keep(workspace, "Answer briefly", "shorter please", at=500.0)
    _keep(workspace, "Ask first", "ask me first", at=100.0)
    told: list = []

    results = [_command(workspace, "undo", told=told), _command(workspace, "undo", first.id, told=told)]

    # The event is the answer: with words of its own the command would say it twice.
    assert [(result.ok, result.message) for result in results] == [(True, "")] * 2
    assert told == [("undone", "forgot: Ask first"), ("undone", "forgot: Name the full path")]
    assert [line.text for line in Page(workspace).lines()] == ["Answer briefly"]


def test_a_line_that_is_gone_already_is_what_undo_wanted(workspace):
    line = _keep(workspace, "Name the full path", "the full path please")
    told: list = []

    result = _command(workspace, "undo", "w_nothing", told=told)

    assert result.ok and told == [("undone", "that line is no longer on the page")]
    assert [found.id for found in Page(workspace).lines()] == [line.id]


def test_undo_with_nothing_to_take_back_is_not_a_failure(workspace):
    told: list = []
    result = _command(workspace, "undo", told=told)

    assert result.ok and "/memory" in result.message and told == []


def test_undo_in_the_classic_terminal_goes_through_the_agent_and_is_said_once(workspace, monkeypatch):
    _keep(workspace, "Name the full path", "the full path please")

    text = _classic(workspace, monkeypatch, ["/memory undo", "/memory undo"])

    # The line that tells of it is the event's; the command itself speaks only when there is nothing to take back.
    assert "Name the full path" not in text and "nothing to take back" in text
    assert Page(workspace).lines() == []


def test_status_counts_the_lines_and_says_whether_she_listens(workspace):
    empty = _slash(workspace)[1].splitlines()
    _keep(workspace, "Name the full path", "the full path please")
    _keep(workspace, "Answer briefly", "shorter please", everywhere=True)
    two = _slash(workspace, "status")[1].splitlines()
    _slash(workspace, "processing", "off")
    refused = _slash(workspace, "status")[1].splitlines()

    assert "lines on the page: 0" in empty[-1] and "lines on the page: 2" in two[-1]
    assert "picked up from your messages" in two[-1] and "nothing new is noted" in refused[-1]


def test_meet_without_a_dialog_to_ask_in_is_refused(workspace):
    ok, text = _slash(workspace, "meet")

    assert not ok and text


def test_memory_meet_in_a_frontend_runs_the_acquaintance_with_its_dialogs(workspace, meet_calls):
    result = _command(workspace, "meet", ru=True)

    assert result.ok and result.message == "2 lines kept"
    [call] = meet_calls.made
    assert call["workspace"] == workspace and call["ru"] is True and call["model"] == "the fast model"
    assert hasattr(call["ui"], "confirm")


def test_memory_meet_left_by_the_person_is_a_cancelled_command(workspace, meet_calls):
    meet_calls.answer = ""

    assert _command(workspace, "meet").effects == {"cancelled": True}


def test_memory_meet_in_the_classic_terminal_prints_what_it_answers(workspace, monkeypatch, meet_calls):
    assert "2 lines kept" in _classic(workspace, monkeypatch, ["/memory meet"])
    [call] = meet_calls.made
    assert hasattr(call["ui"], "choose_option") and call["ru"] is False


@pytest.mark.parametrize("consent", [["up", "enter"], ["enter"]])
def test_the_acquaintance_asks_and_keeps_in_the_real_classic_terminal(workspace, monkeypatch, consent):
    """The whole way with the terminal's own dialogs: its consent question used to end Kvist with a traceback."""
    import terminal_banner

    from kernel.memory import meet
    from kernel.session.session_events import JournalingUI, SessionJournal

    source = Source("codex", "Codex", "cx", lambda *_: [SessionSummary("codex", "one", "one", "/srv/shop", 1000.0, "")],
                    lambda summary: ImportedSession(summary, [ImportedTurn("ask me first, then do it", ts=1000.0)]))
    reply = {"lines": [{"kind": "rule", "text": "Ask first", "when": "", "quote": "ask me first", "messages": ["m1"]}]}
    monkeypatch.setattr(meet, "SOURCES", (source,))
    monkeypatch.setattr(agent_tools, "memory_model", lambda agent: ModelAccess("fake", lambda _: json.dumps(reply), len))
    # Tick the only place, go down to "read", answer the question, then take everything that was found.
    keys = iter(["enter", "down", "enter", *consent, "enter"])
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(terminal_banner.TerminalBannerUI, "_read_menu_key", lambda self: next(keys))
    ui = terminal_banner.TerminalBannerUI(console=main.Console(file=io.StringIO(), force_terminal=True, width=100))
    journal = SessionJournal(workspace, lambda: workspace / ".kvist" / "sessions" / "s.events.jsonl", lambda _: None)

    text = _classic(workspace, monkeypatch, ["/memory meet"], ui=JournalingUI(ui, journal))

    kept = [line.text for line in Page(workspace).lines()]
    assert (kept, "Lines kept" in text) == ((["Ask first"], True) if len(consent) > 1 else ([], False))


def test_a_refusal_to_be_read_is_kept_and_never_having_been_asked_is_not_one(workspace):
    from kernel.memory.told import listening

    assert listening()
    save_memory_processing_allowed(False)
    assert not listening()
    save_memory_processing_allowed(True)
    assert listening()


def test_ctrl_c_during_a_reading_ends_the_command_and_not_kvist(workspace, meet_calls, monkeypatch):
    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(sys.modules["kernel.memory.meet"], "run_dialog", interrupted)
    text = _classic(workspace, monkeypatch, ["/memory meet", "/memory undo"])

    assert "Request cancelled" in text or "Запрос отменён" in text
    assert "nothing to take back" in text or "Отменять нечего" in text


def test_the_screen_is_back_while_she_reads_because_only_it_hears_the_stop(agent_factory):
    agent, calls = agent_factory(), []
    screen = SimpleNamespace(pause_handler="of the last turn", resume=lambda: calls.append("back"),
                             suspend=lambda: calls.append("away"))

    with main.stoppable_on_screen(screen, agent) as stopped:
        assert calls == ["back"] and not stopped()
        screen.pause_handler()
        assert stopped()

    assert calls == ["back", "away"] and screen.pause_handler == "of the last turn"
