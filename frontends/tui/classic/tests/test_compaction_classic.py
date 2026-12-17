from __future__ import annotations

from types import SimpleNamespace

from prompt_toolkit import PromptSession
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

import compaction_view
from interactive_screen import InteractiveScreen
from kernel.agent.agent_state import AgentConfig
from terminal_banner import TerminalBannerUI as AgentUI

FINISHED = {
    "id": "c2", "state": "finished", "reason": "command", "message": "Conversation compacted: ~90k → ~30k tokens, 2 items changed.",
    "tokens_before": 90_000, "tokens_after": 30_000, "changed": 2, "cost_usd": None, "seconds": 41.0,
    "items": [
        {"number": 1, "kind": "person", "label": "fix the build", "state": "kept", "tokens_before": 40, "tokens_after": 40, "note": "", "archive": ""},
        {"number": 2, "kind": "call", "label": "read_file f1.py", "state": "dropped", "tokens_before": 3100, "tokens_after": 0,
         "note": "stale read", "archive": ".kvist/compact/default/c2/2.txt"},
    ],
}


def test_the_terminal_says_each_step_in_one_line_and_progress_only_when_a_part_changes(capsys):
    ui = AgentUI(console=Console(force_terminal=False), verbose=False)

    ui.print_compaction({"id": "c1", "state": "started", "message": "Compacting the conversation: ..."})
    for part in (1, 1, 2):
        ui.print_compaction({"id": "c1", "state": "progress", "part": part, "parts": 2, "message": f"part {part} of 2"})
    ui.print_compaction({"id": "c1", "state": "progress", "part": 1, "parts": 1, "message": "never printed"})
    ui.print_compaction({"id": "c1", "state": "failed", "message": "could not"})
    ui.print_compaction(FINISHED)

    assert capsys.readouterr().out.splitlines() == [
        "Compacting the conversation: ...", "part 1 of 2", "part 2 of 2", "[error] could not", FINISHED["message"],
    ]
    assert ui.last_compaction is FINISHED


def test_the_list_shows_every_item_with_what_became_of_it():
    text = compaction_view.items_text(FINISHED)

    assert "kept    person" in text and "dropped call" in text and "3.1k → 0" in text and "— stale read" in text
    assert text.index("fix the build") < text.index("read_file f1.py")


def test_compact_typed_during_a_turn_goes_to_the_turn_and_not_to_the_next_line():
    asked: list[str] = []
    with create_pipe_input() as pipe_input:
        session = PromptSession(history=InMemoryHistory(), input=pipe_input, output=DummyOutput())
        screen = InteractiveScreen(session, AgentConfig(fast_model="f", smart_model="s"))
        screen.compact_handler = lambda: asked.append("asked") or "queued"
        buffer = SimpleNamespace(document=SimpleNamespace(text="/compact"))

        screen._awaiting_input.clear()
        screen._accept_input(buffer)  # the REPL is away running a turn: nobody waits for input
        assert asked == ["asked"] and screen._input_queue.empty()

        screen._awaiting_input.set()
        screen._accept_input(buffer)  # at the prompt it is an ordinary command line
        assert asked == ["asked"] and screen._input_queue.get_nowait() == "/compact"

        screen._awaiting_input.clear()
        screen.compact_handler = lambda: "idle"  # the turn ended meanwhile: the line waits for the prompt
        screen._accept_input(buffer)
        assert screen._input_queue.get_nowait() == "/compact"


def test_the_context_is_read_through_the_core_and_a_bad_id_is_said_plainly(tmp_path):
    folder = tmp_path / ".kvist" / "compact" / "default" / "c1"
    folder.mkdir(parents=True)
    (folder / "context.txt").write_text("── AGENT ──\nhello\n", encoding="utf-8", newline="\n")
    agent = SimpleNamespace(executor=SimpleNamespace(workspace=tmp_path), current_session="default")

    assert compaction_view.context_text(agent, "c1") == (True, "── AGENT ──\nhello\n")
    shown, why = compaction_view.context_text(agent, "../c1")
    assert not shown and "not a compaction id" in why
