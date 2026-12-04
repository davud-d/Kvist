from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest
from prompt_toolkit import PromptSession
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size
from prompt_toolkit.shortcuts import CompleteStyle

import banner
import interactive_screen as interactive_screen_module
from kernel.agent.agent_state import AgentConfig
from interactive_screen import InteractiveScreen
from kernel.protocol.slash_commands import (
    SLASH_COMMAND_KEY_BINDINGS,
    SLASH_COMMAND_LEXER,
    SLASH_COMMAND_MENU_HEIGHT,
    SlashCommandCompleter,
)


class ResizableDummyOutput(DummyOutput):
    """A prompt_toolkit test output whose terminal size can change."""

    def __init__(self, *, columns: int = 120, rows: int = 40) -> None:
        self.columns = columns
        self.rows = rows

    def get_size(self) -> Size:
        return Size(rows=self.rows, columns=self.columns)

    def get_rows_below_cursor_position(self) -> int:
        return self.rows


def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("prompt_toolkit did not render the expected state")


def _rendered_lines(runtime) -> list[str]:
    if runtime.screen._run_error is not None:
        raise runtime.screen._run_error
    app = runtime.screen.app
    assert app is not None
    rendered = app.renderer.last_rendered_screen
    if rendered is None:
        return [""] * runtime.output.rows
    lines: list[str] = []
    for row in range(runtime.output.rows):
        # Screen buffers are nested defaultdicts. Indexing missing cells from
        # this test thread mutates the renderer's live structures and races
        # prompt_toolkit's UI thread. Read only existing cells instead.
        row_data = rendered.data_buffer.get(row, {})
        lines.append(
            "".join(
                cell.char if (cell := row_data.get(column)) is not None else " "
                for column in range(runtime.output.columns)
            ).rstrip()
        )
    return lines


def _rendered_text(runtime) -> str:
    return "\n".join(_rendered_lines(runtime))


def _transcript_fragments(screen) -> list[tuple[str, str]]:
    """Flatten the transcript lines into one fragment list.

    The banner is pinned in its own window now, so the transcript no longer
    carries banner rows and starts at line 0.
    """
    _, lines, _ = screen._transcript_content()
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(lines):
        if index:
            fragments.append(("", "\n"))
        fragments.extend(line)
    return fragments


@pytest.fixture
def screen_runtime(monkeypatch):
    monkeypatch.setattr(banner, "get_saved_role", lambda: "auto")
    output = ResizableDummyOutput()

    with create_pipe_input() as pipe_input:
        session = PromptSession(
            history=InMemoryHistory(),
            completer=SlashCommandCompleter(),
            complete_while_typing=True,
            complete_style=CompleteStyle.COLUMN,
            reserve_space_for_menu=SLASH_COMMAND_MENU_HEIGHT + 1,
            key_bindings=SLASH_COMMAND_KEY_BINDINGS,
            lexer=SLASH_COMMAND_LEXER,
            input=pipe_input,
            output=output,
        )
        original_stdout = sys.stdout
        original_stderr = sys.stderr
        original_app = session.app
        original_layout = session.layout
        config = AgentConfig(
            fast_model="old-fast",
            smart_model="old-smart",
        )
        screen = InteractiveScreen(session, config)

        def fail_on_loop_error(app, loop, context):
            # The default handler opens an interactive "Press ENTER" prompt.
            # With test input at EOF that prompt can recursively fail forever.
            error = context.get("exception") or RuntimeError(context.get("message", "UI event loop failed"))
            if not app.is_done:
                app.exit(exception=error)
            screen._input_queue.put(interactive_screen_module._STOP)

        monkeypatch.setattr(interactive_screen_module.Application, "_handle_exception", fail_on_loop_error)
        screen.start()
        runtime = SimpleNamespace(
            screen=screen,
            session=session,
            input=pipe_input,
            output=output,
            original_stdout=original_stdout,
            original_stderr=original_stderr,
            original_app=original_app,
            original_layout=original_layout,
        )

        try:
            _wait_until(lambda: _rendered_lines(runtime)[0].startswith("╭"))
            yield runtime
        finally:
            screen.stop()
            if screen._run_error is not None:
                raise screen._run_error

        assert sys.stdout is original_stdout
        assert sys.stderr is original_stderr


def test_banner_is_fixed_at_top_and_prompt_is_below_it(screen_runtime):
    lines = _rendered_lines(screen_runtime)

    assert lines[0].startswith("╭")
    assert lines[16].startswith("╰")
    assert not any("❯" in line for line in lines[:17])
    assert any("❯" in line for line in lines[17:])


def test_running_status_pins_under_banner_and_hides_input(screen_runtime):
    screen = screen_runtime.screen
    buffer = screen.session.default_buffer

    # Idle: input is visible and editable.
    assert any("❯" in line for line in _rendered_lines(screen_runtime))
    assert not buffer.read_only()

    screen.set_status("WORKING-STATUS")
    _wait_until(lambda: "WORKING-STATUS" in _rendered_text(screen_runtime))
    lines = _rendered_lines(screen_runtime)

    # The status panel sits directly under the pinned banner (row 16 is its
    # bottom border), not down by the input.
    status_row = next(i for i, line in enumerate(lines) if "WORKING-STATUS" in line)
    assert status_row > 16
    # Input is hidden and locked while the run is live.
    assert not any("❯" in line for line in lines)
    assert buffer.read_only()

    screen.set_status(None)
    _wait_until(
        lambda: any("❯" in line for line in _rendered_lines(screen_runtime))
    )
    assert not buffer.read_only()


def test_slash_menu_opens_below_pinned_banner(screen_runtime):
    # A long transcript must not steal a row from the fixed command menu, and
    # the pinned banner keeps its rows at the top the whole time.
    screen_runtime.screen._append_output("old output\n" * 30, "stdout")
    screen_runtime.screen.invalidate()
    screen_runtime.input.send_text("/")

    _wait_until(
        lambda: "List all available slash commands"
        in _rendered_text(screen_runtime)
    )
    lines = _rendered_lines(screen_runtime)
    command_row = next(
        index
        for index, line in enumerate(lines)
        if "List all available slash commands" in line
    )

    # The banner is pinned at the top; the menu opens well below it.
    assert lines[0].startswith("╭")
    assert command_row > 17


def test_five_submissions_do_not_duplicate_banner(screen_runtime):
    submitted = [f"task number {index}" for index in range(5)]
    for value in submitted:
        screen_runtime.input.send_text(value + "\r")
        assert screen_runtime.screen.read_input() == value

    _wait_until(lambda: submitted[-1] in _rendered_text(screen_runtime))
    lines = _rendered_lines(screen_runtime)
    text = "\n".join(lines)

    for value in submitted:
        assert text.count(f"❯ {value}") == 1
    assert not any("▀" in line or "╭" in line for line in lines[17:])
    assert screen_runtime.session.history.get_strings() == submitted
    assert screen_runtime.session.default_buffer.text == ""


_NOTICE = "conversation over · Enter — new session"


def test_a_closed_session_shows_the_notice_in_place_of_the_input(screen_runtime):
    screen = screen_runtime.screen
    _wait_until(lambda: "❯" in _rendered_text(screen_runtime))
    input_rows = [row for row, line in enumerate(_rendered_lines(screen_runtime)) if line.startswith("❯")]

    screen.set_closed(_NOTICE)
    _wait_until(lambda: _NOTICE in _rendered_text(screen_runtime))

    lines = _rendered_lines(screen_runtime)
    assert not any(line.startswith("❯") for line in lines)
    # The notice sits on the input's own row, so the layout does not move.
    assert [row for row, line in enumerate(lines) if _NOTICE in line] == input_rows


def test_a_closed_session_takes_no_typing_and_enter_opens_a_new_session(screen_runtime):
    screen = screen_runtime.screen
    screen.set_closed(_NOTICE)
    _wait_until(lambda: _NOTICE in _rendered_text(screen_runtime))
    bells: list[int] = []
    screen_runtime.output.bell = lambda: bells.append(1)

    screen_runtime.input.send_text("hello")
    screen_runtime.input.send_text("\x1b[200~pasted text\x1b[201~")
    screen_runtime.input.send_text("\x1b")
    screen_runtime.input.send_text("\x1b[A")
    time.sleep(0.2)
    assert screen_runtime.session.default_buffer.text == ""
    assert screen._input_queue.empty()
    assert bells == []

    screen_runtime.input.send_text("\r")
    assert screen.read_input() == "/new"


def test_leaving_a_closed_session_brings_the_input_back(screen_runtime):
    screen = screen_runtime.screen
    screen.set_closed(_NOTICE)
    _wait_until(lambda: _NOTICE in _rendered_text(screen_runtime))

    screen.set_closed(None)
    _wait_until(lambda: _NOTICE not in _rendered_text(screen_runtime))
    screen_runtime.input.send_text("next task\r")
    assert screen.read_input() == "next task"


def test_history_navigation_and_multiline_submission(screen_runtime):
    for value in ("first history entry", "second history entry"):
        screen_runtime.input.send_text(value + "\r")
        assert screen_runtime.screen.read_input() == value

    # Buffer history is loaded into its working deque in an application task.
    # A real key press cannot race this sub-millisecond handoff, but PipeInput
    # can, so wait for prompt_toolkit's history view before sending Up.
    _wait_until(
        lambda: len(screen_runtime.session.default_buffer._working_lines) >= 3
    )
    screen_runtime.input.send_text("\x1b[A")
    _wait_until(
        lambda: screen_runtime.session.default_buffer.text
        == "second history entry"
    )
    screen_runtime.session.default_buffer.reset()

    screen_runtime.input.send_text("line one\x1b\r")
    _wait_until(
        lambda: screen_runtime.session.default_buffer.text == "line one\n"
    )
    screen_runtime.input.send_text("line two\x1b\r")

    assert screen_runtime.screen.read_input() == "line one\nline two"
    assert screen_runtime.session.history.get_strings()[-1] == "line one\nline two"
    assert screen_runtime.session.default_buffer.text == ""


def test_large_paste_shows_a_label_and_submits_the_full_text(screen_runtime):
    pasted = "\n".join(f"line {i}" for i in range(34))
    screen_runtime.input.send_text("look: \x1b[200~" + pasted + "\x1b[201~")
    _wait_until(
        lambda: screen_runtime.session.default_buffer.text
        == "look: [Pasted text #1 +33 lines]"
    )

    screen_runtime.input.send_text("\r")

    assert screen_runtime.screen.read_input() == "look: " + pasted


def test_pasting_the_same_text_again_shows_it(screen_runtime):
    pasted = "\n".join(f"line {i}" for i in range(6))
    for _ in range(2):
        screen_runtime.input.send_text("\x1b[200~" + pasted + "\x1b[201~")
        _wait_until(lambda: screen_runtime.session.default_buffer.text != "")
    _wait_until(lambda: screen_runtime.session.default_buffer.text == pasted)


def test_small_paste_stays_in_the_buffer_and_backspace_removes_a_label(
    screen_runtime,
):
    screen_runtime.input.send_text("\x1b[200~a\r\nb\x1b[201~")
    _wait_until(lambda: screen_runtime.session.default_buffer.text == "a\nb")
    screen_runtime.session.default_buffer.reset()

    big = "x" * 900
    screen_runtime.input.send_text("\x1b[200~" + big + "\x1b[201~")
    _wait_until(
        lambda: screen_runtime.session.default_buffer.text
        == "[Pasted text #1 900 chars]"
    )
    screen_runtime.input.send_text("\x7f")
    _wait_until(lambda: screen_runtime.session.default_buffer.text == "")


def _submit_two(screen_runtime, first, second):
    for value in (first, second):
        screen_runtime.input.send_text(value + "\r")
        assert screen_runtime.screen.read_input() == value
    _wait_until(
        lambda: len(screen_runtime.session.default_buffer._working_lines) >= 3
    )


def test_up_in_typed_text_jumps_to_start_then_recalls_and_down_restores(
    screen_runtime,
):
    _submit_two(screen_runtime, "older entry", "newer entry")
    buffer = screen_runtime.session.default_buffer

    screen_runtime.input.send_text("draft")
    _wait_until(lambda: buffer.text == "draft")
    screen_runtime.input.send_text("\x1b[A")
    _wait_until(lambda: buffer.cursor_position == 0)
    assert buffer.text == "draft"

    screen_runtime.input.send_text("\x1b[A")
    _wait_until(lambda: buffer.text == "newer entry")
    screen_runtime.input.send_text("\x1b[B")
    _wait_until(lambda: buffer.text == "draft")
    # History puts the text in first and moves the cursor after it, on the screen's own thread.
    _wait_until(lambda: buffer.cursor_position == len("draft"))


def test_up_walks_past_a_recalled_slash_command(screen_runtime):
    _submit_two(screen_runtime, "plain entry", "/help")
    buffer = screen_runtime.session.default_buffer

    screen_runtime.input.send_text("\x1b[A")
    _wait_until(lambda: buffer.text == "/help")
    screen_runtime.input.send_text("\x1b[A")
    _wait_until(lambda: buffer.text == "plain entry")


def test_config_replacement_clears_long_model_tail(screen_runtime):
    long_model = "openrouter/anthropic/claude-sonnet-4.5"
    screen_runtime.screen.set_config(
        AgentConfig(
            fast_model=long_model,
            smart_model=long_model,
        )
    )
    _wait_until(lambda: "claude-sonnet-4.5" in _rendered_text(screen_runtime))

    replacement = AgentConfig(
        fast_model="x",
        smart_model="x",
    )
    screen_runtime.screen.set_config(replacement)
    _wait_until(lambda: "Fast:     [x]" in _rendered_text(screen_runtime))
    text = _rendered_text(screen_runtime)

    assert "claude-sonnet-4.5" not in text
    assert "Smart:    [x]" in text


def test_stream_slot_commits_once_beside_pinned_status(screen_runtime):
    # Status is pinned in its own slot under the banner; a stream renders in the
    # separate bottom slot, so both stay visible at once.
    screen_runtime.screen.set_status("STATUS-ONLY")
    _wait_until(lambda: "STATUS-ONLY" in _rendered_text(screen_runtime))

    screen_runtime.screen.set_stream("PARTIAL-STREAM")
    _wait_until(lambda: "PARTIAL-STREAM" in _rendered_text(screen_runtime))
    assert "STATUS-ONLY" in _rendered_text(screen_runtime)

    screen_runtime.screen.set_stream("FINAL-STREAM")
    screen_runtime.screen.commit_stream()
    screen_runtime.screen.commit_stream()
    _wait_until(
        lambda: (
            "FINAL-STREAM" in _rendered_text(screen_runtime)
            and "STATUS-ONLY" in _rendered_text(screen_runtime)
        )
    )
    text = _rendered_text(screen_runtime)

    assert text.count("FINAL-STREAM") == 1
    assert "PARTIAL-STREAM" not in text
    assert "STATUS-ONLY" in text


@pytest.mark.parametrize("shown", [[], ["\n\n"], ["   "]])
def test_an_empty_stream_commit_draws_nothing(screen_runtime, shown):
    """A hidden reply (chat's end_session tag) leaves no empty block behind."""
    from terminal_banner import TerminalBannerUI

    screen = screen_runtime.screen
    screen.suspend()
    ui = TerminalBannerUI(verbose=False)
    ui.attach_screen(screen)
    before = list(screen._transcript_entries)

    with ui.live_markdown() as update:
        update.reasoning("weighing the tag")
        for text in shown:
            update(text)

    assert list(screen._transcript_entries) == before
    assert screen._stream is None


def test_flush_stream_moves_settled_text_into_the_transcript(screen_runtime):
    """A settled block leaves the height-capped slot for the scrollable log."""
    screen = screen_runtime.screen
    screen.suspend()

    screen.set_stream("FIRST-BLOCK\n\nTAIL")
    screen.flush_stream("FIRST-BLOCK\n\n", "TAIL")

    # The settled part is transcript now, and the slot only holds the tail.
    assert "FIRST-BLOCK" in screen._transcript_plain
    assert "TAIL" not in screen._transcript_plain
    assert screen._stream == "TAIL"

    screen.commit_stream()
    assert screen._transcript_plain.count("FIRST-BLOCK") == 1
    assert screen._transcript_plain.count("TAIL") == 1
    assert screen._stream is None


def test_flush_stream_without_a_live_slot_is_ignored(screen_runtime):
    """Nothing to flush after the commit closed the slot."""
    screen = screen_runtime.screen
    screen.suspend()

    screen.flush_stream("ORPHAN", "TAIL")

    assert "ORPHAN" not in screen._transcript_plain
    assert screen._stream is None


def test_dynamic_control_cursor_uses_same_snapshot_as_rendered_content(
    screen_runtime,
):
    screen = screen_runtime.screen
    screen.suspend()

    generation, lines, cursor = screen._transcript_content()
    assert cursor.y == len(lines) - 1

    screen._append_formatted([("", "new transcript line\n")])
    new_generation, new_lines, new_cursor = screen._transcript_content()
    assert new_generation != generation
    assert new_cursor.y == len(new_lines) - 1 == cursor.y + 1

    screen.set_stream("one line")
    screen._get_transient()
    transient_cursor = screen._transient_cursor()
    screen.set_stream("first\nsecond")
    assert screen._transient_cursor() == transient_cursor
    screen._get_transient()
    assert screen._transient_cursor().y == 1


def test_status_slot_reanimates_on_a_time_tick(screen_runtime, monkeypatch):
    screen = screen_runtime.screen
    screen.suspend()  # stop the background render thread for a deterministic count

    now = [1000.0]
    monkeypatch.setattr(
        interactive_screen_module, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    renders = []
    real_format = screen._format_content
    monkeypatch.setattr(
        screen,
        "_format_content",
        lambda content, width: (renders.append(1), real_format(content, width))[1],
    )

    screen.set_status("working on the task")
    screen._get_status()
    after_first = len(renders)
    screen._get_status()
    assert len(renders) == after_first  # same tick -> cached, spinner slot reused

    now[0] += 0.2  # advance past one 1/12s animation tick
    screen._get_status()
    assert len(renders) > after_first  # re-rendered so the spinner can advance


def test_split_ansi_does_not_corrupt_plain_cursor_state(screen_runtime):
    screen = screen_runtime.screen
    screen.suspend()

    screen._append_output("\x1b[", "stdout")
    screen._append_output("31mcolored\x1b[0m\n", "stdout")

    assert screen._transcript_plain == "colored\n"
    assert screen._last_transcript_line_locked() == 1
    fragments = _transcript_fragments(screen)
    assert "".join(fragment[1] for fragment in fragments) == "colored\n"
    assert fragments[0][0] == "ansired"


def _fill_past_the_banner(screen) -> None:
    screen._append_output(
        "".join(f"scrolling line {index:03d}\n" for index in range(200)),
        "stdout",
    )


def test_banner_stays_pinned_when_output_scrolls(screen_runtime):
    """The pinned banner keeps its top rows even as the transcript scrolls."""
    screen = screen_runtime.screen
    _fill_past_the_banner(screen)

    _wait_until(lambda: "scrolling line 199" in _rendered_text(screen_runtime))

    lines = _rendered_lines(screen_runtime)
    assert lines[0].startswith("╭")
    assert lines[16].startswith("╰")
    assert any("▀" in line for line in lines[:17])
    # The banner is no longer part of the transcript body.
    assert "▀" not in _rendered_text(screen_runtime).split("╰", 1)[-1]


def test_set_live_snapshot_reaches_the_banner(screen_runtime):
    # The live panel only renders once the banner is wide enough for it.
    screen_runtime.output.columns = 200
    screen = screen_runtime.screen
    screen.invalidate()
    snapshot = banner.LivePanelState(
        running=True,
        state_label="working",
        step=4,
        tokens_in=8000,
        tokens_out=1000,
    )
    screen.set_live(snapshot)

    _wait_until(lambda: "Σ 9.0k" in _rendered_text(screen_runtime))
    assert "working" in _rendered_text(screen_runtime)


def _transcript_scroll(runtime):
    render_info = runtime.screen._transcript_window.render_info
    return None if render_info is None else render_info.vertical_scroll


def test_page_up_steps_by_visible_lines_not_screen_rows(screen_runtime):
    screen = screen_runtime.screen
    # Long enough that every logical line wraps across several screen rows.
    long_line = "wrapped " * 60
    for index in range(60):
        screen._append_output(f"{index:03d} {long_line}\n", "stdout")

    _wait_until(lambda: (_transcript_scroll(screen_runtime) or 0) > 0)
    before = _transcript_scroll(screen_runtime)

    screen._page_up()
    _wait_until(lambda: _transcript_scroll(screen_runtime) != before)
    after = _transcript_scroll(screen_runtime)

    assert after < before
    # A page is the handful of wrapped lines actually on screen, not the ~20
    # screen rows the transcript window is tall.
    assert before - after <= 10


def test_small_scroll_down_steps_do_not_stall(screen_runtime):
    """Mouse-wheel-sized downward steps must keep advancing, not stick.

    A step smaller than the viewport height never pushes the cursor past the
    window's bottom edge, so prompt_toolkit's own cursor-follow scroll leaves
    ``vertical_scroll`` untouched; recomputing the next target from that
    unmoved value repeats the same target forever. Regression for that stall.
    """
    screen = screen_runtime.screen
    screen._append_output(
        "".join(f"line {index:04d}\n" for index in range(200)), "stdout"
    )
    _wait_until(lambda: "line 0199" in _rendered_text(screen_runtime))

    for _ in range(5):
        screen._page_up()
        time.sleep(0.05)
    top_after_up = _transcript_scroll(screen_runtime)

    seen = {top_after_up}
    small_step = 3
    for _ in range(8):
        screen._scroll_down(small_step)
        time.sleep(0.05)
        seen.add(_transcript_scroll(screen_runtime))

    # Every one of the 8 small steps must have moved the viewport; a stalled
    # implementation collapses most of these into one repeated value.
    assert len(seen) >= 7


def test_transcript_lines_merge_across_entry_boundaries(screen_runtime):
    screen = screen_runtime.screen
    screen.suspend()

    # Entries are cut where a write happened, not where a line ended.
    screen._append_output("first ", "stdout")
    screen._append_formatted([("", "second\n")])
    screen._append_output("third\n", "stdout")

    _, lines, _ = screen._transcript_content()
    text = "\n".join("".join(item[1] for item in line) for line in lines)

    assert text == "first second\nthird\n"
    assert screen._transcript_prefix_entries == 2


def test_transcript_memory_and_entry_count_are_bounded(
    screen_runtime,
    monkeypatch,
):
    screen = screen_runtime.screen
    screen.suspend()
    monkeypatch.setattr(interactive_screen_module, "_MAX_TRANSCRIPT_CHARS", 240)
    monkeypatch.setattr(interactive_screen_module, "_TRANSCRIPT_RETAIN_CHARS", 180)
    monkeypatch.setattr(interactive_screen_module, "_MAX_TRANSCRIPT_ENTRIES", 12)

    for index in range(40):
        screen._append_formatted([("", f"bounded line {index:03d}\n")])

    assert len(screen._transcript_plain) <= 240
    assert len(screen._transcript_entries) <= 12
    assert screen._transcript_plain.startswith(
        interactive_screen_module._TRANSCRIPT_TRUNCATION_MARKER
    )
    assert "bounded line 039" in screen._transcript_plain
    assert "bounded line 000" not in screen._transcript_plain


def test_split_osc_is_hidden_without_delaying_following_text(screen_runtime):
    screen = screen_runtime.screen
    screen.suspend()

    screen._append_output("\x1b]0;hidden title", "stdout")
    screen._append_output("\x1b", "stdout")
    screen._append_output("\\visible text\n", "stdout")

    assert screen._transcript_plain == "visible text\n"
    rendered = "".join(
        fragment[1] for fragment in _transcript_fragments(screen)
    )
    assert rendered == "visible text\n"


def test_invisible_ansi_storage_and_small_write_latency_are_bounded(
    screen_runtime,
    monkeypatch,
):
    screen = screen_runtime.screen
    screen.suspend()
    monkeypatch.setattr(interactive_screen_module, "_MAX_TRANSCRIPT_CHARS", 240)
    monkeypatch.setattr(interactive_screen_module, "_TRANSCRIPT_RETAIN_CHARS", 180)

    invisible = "\x1b]0;" + ("x" * 40) + "\x07"
    for _ in range(40):
        screen._append_output(invisible, "stdout")

    assert screen._transcript_storage_chars <= 240
    assert len(screen._transcript_plain) <= 240
    assert "x" * 40 not in screen._transcript_plain

    monkeypatch.setattr(interactive_screen_module, "_MAX_TRANSCRIPT_CHARS", 500_000)
    monkeypatch.setattr(
        interactive_screen_module,
        "_TRANSCRIPT_RETAIN_CHARS",
        400_000,
    )
    started = time.monotonic()
    for index in range(5_000):
        screen._append_output(
            f"small write {index:05d} " + ("x" * 88) + "\n",
            "stdout",
        )
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert screen._transcript_storage_chars <= 500_000


def test_suspend_resume_restores_streams_and_prompt_session(screen_runtime):
    screen_runtime.screen.suspend()

    assert screen_runtime.screen.is_running is False
    assert sys.stdout is screen_runtime.original_stdout
    assert sys.stderr is screen_runtime.original_stderr
    assert screen_runtime.session.app is screen_runtime.original_app
    assert screen_runtime.session.layout is screen_runtime.original_layout

    screen_runtime.screen.resume()
    _wait_until(lambda: screen_runtime.screen.is_running)

    assert sys.stdout is not screen_runtime.original_stdout
    assert sys.stderr is not screen_runtime.original_stderr
    assert screen_runtime.session.app is screen_runtime.screen.app
    assert screen_runtime.session.layout is screen_runtime.screen.layout


@pytest.mark.parametrize(
    ("columns", "rows"),
    [
        (86, 40),
        (120, 30),
    ],
)
def test_resize_hides_banner_atomically_and_restores_it(
    screen_runtime,
    columns,
    rows,
):
    screen_runtime.output.columns = columns
    screen_runtime.output.rows = rows
    screen_runtime.screen.invalidate()

    # An unrendered screen reads as blank lines, which has no banner either: wait for a frame that
    # shows the prompt, or a slow first render satisfied "no banner" before anything was drawn.
    def prompt_without_banner() -> bool:
        lines = _rendered_lines(screen_runtime)
        return any("❯" in line for line in lines) and not any("╭" in line for line in lines)

    _wait_until(prompt_without_banner, timeout=5.0)

    narrow_lines = _rendered_lines(screen_runtime)
    assert not any("▀" in line or "╭" in line for line in narrow_lines)
    assert any("❯" in line for line in narrow_lines)

    screen_runtime.output.columns = 120
    screen_runtime.output.rows = 40
    screen_runtime.screen.invalidate()
    _wait_until(lambda: _rendered_lines(screen_runtime)[0].startswith("╭"))

    restored = _rendered_lines(screen_runtime)
    assert restored[0].startswith("╭")
    assert restored[16].startswith("╰")


def test_page_keys_scroll_transcript_without_recalling_input_history(
    screen_runtime,
):
    screen_runtime.screen._append_output(
        "".join(f"scroll line {index:03d}\n" for index in range(100)),
        "stdout",
    )
    _wait_until(lambda: "scroll line 099" in _rendered_text(screen_runtime))

    screen_runtime.input.send_text("\x1b[5~")
    _wait_until(lambda: not screen_runtime.screen._follow_tail)
    _wait_until(lambda: "scroll line 099" not in _rendered_text(screen_runtime))

    assert screen_runtime.session.default_buffer.text == ""

    screen_runtime.input.send_text("\x1b[6~")
    _wait_until(lambda: screen_runtime.screen._follow_tail)
    _wait_until(lambda: "scroll line 099" in _rendered_text(screen_runtime))

    assert screen_runtime.session.default_buffer.text == ""


# ── Draft restore: a rejected or cancelled prompt returns to the input ──────


def test_set_input_text_places_the_draft_with_the_cursor_at_the_end():
    from unittest.mock import MagicMock

    from interactive_screen import InteractiveScreen

    screen = MagicMock()
    buffer = MagicMock()
    screen.session.default_buffer = buffer
    screen._app = None

    InteractiveScreen.set_input_text(screen, "почини reader")

    assert buffer.document.text == "почини reader"
    assert buffer.document.cursor_position == len("почини reader")


def test_set_input_text_ignores_empty_text():
    from unittest.mock import MagicMock

    from interactive_screen import InteractiveScreen

    screen = MagicMock()
    screen.session.default_buffer = MagicMock()
    screen._app = None

    InteractiveScreen.set_input_text(screen, "")

    screen.invalidate.assert_not_called()


def test_set_input_text_schedules_on_the_running_loop():
    """The main thread must not mutate the buffer the render thread owns."""
    from unittest.mock import MagicMock

    from interactive_screen import InteractiveScreen

    scheduled = []
    screen = MagicMock()
    screen.session.default_buffer = MagicMock()
    screen._app.loop.is_running.return_value = True
    screen._app.loop.call_soon_threadsafe = scheduled.append

    InteractiveScreen.set_input_text(screen, "текст")

    assert len(scheduled) == 1


def test_restore_input_draft_skips_nothing_worth_restoring():
    from unittest.mock import MagicMock

    from kernel.main import restore_input_draft

    restored = []
    screen = MagicMock()
    screen.set_input_text = restored.append

    restore_input_draft(None, "текст")
    restore_input_draft(screen, "")
    restore_input_draft(screen, "/bye")
    restore_input_draft(screen, "почини reader")

    assert restored == ["почини reader"]


def test_restore_input_draft_never_breaks_the_loop():
    from unittest.mock import MagicMock

    from kernel.main import restore_input_draft

    screen = MagicMock()
    screen.set_input_text = MagicMock(side_effect=RuntimeError("loop closed"))

    restore_input_draft(screen, "текст")


def test_ask_choice_returns_the_selected_value(screen_runtime):
    """The question is answered by the UI thread while the worker blocks."""
    screen = screen_runtime.screen
    answer: list[str | None] = []

    def worker() -> None:
        answer.append(
            screen.ask_choice(
                "Продолжить?", [("more", "ещё 150 шагов"), ("stop", "завершить")]
            )
        )

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        _wait_until(screen._has_choice)
        _wait_until(lambda: "ещё 150 шагов" in _rendered_text(screen_runtime))

        screen._move_choice(1)
        assert screen._choice["index"] == 1
        screen._close_choice(screen._choice["options"][1][0])
    finally:
        thread.join(timeout=3)

    assert answer == ["stop"]
    assert not screen._has_choice()


def test_choice_renders_under_the_banner(screen_runtime):
    screen = screen_runtime.screen
    thread = threading.Thread(
        target=lambda: screen.ask_choice("Продолжить?", [("more", "ещё 150 шагов")])
    )
    thread.start()
    try:
        _wait_until(lambda: "ещё 150 шагов" in _rendered_text(screen_runtime))
        lines = _rendered_lines(screen_runtime)
        banner_close = next(i for i, line in enumerate(lines) if line.startswith("╰"))
        question = next(i for i, line in enumerate(lines) if "ещё 150 шагов" in line)
        assert question > banner_close
    finally:
        screen._close_choice(None)
        thread.join(timeout=3)


def test_shutdown_releases_a_pending_choice(screen_runtime):
    """A screen going down must not leave the agent thread blocked forever."""
    screen = screen_runtime.screen
    answer: list[str | None] = ["unset"]

    def worker() -> None:
        answer[0] = screen.ask_choice("Продолжить?", [("more", "ещё")])

    thread = threading.Thread(target=worker)
    thread.start()
    _wait_until(screen._has_choice)

    screen.stop()
    thread.join(timeout=3)
    assert answer[0] is None


def test_escape_stop_arming_expires(screen_runtime, monkeypatch):
    """A lone Escape must not stay armed until some later accidental press."""
    screen = screen_runtime.screen
    now = [100.0]
    monkeypatch.setattr(interactive_screen_module, "time", SimpleNamespace(monotonic=lambda: now[0]))

    assert not screen._stop_armed()
    screen._stop_armed_at = now[0]
    assert screen._stop_armed()
    now[0] += interactive_screen_module._STOP_CONFIRM_SECONDS + 0.1
    assert not screen._stop_armed()


def test_stop_hint_follows_the_turn_language(screen_runtime):
    screen = screen_runtime.screen
    screen.set_language("ru")
    assert "Esc ещё раз" in screen._get_stop_hint()[0][1]
    screen.set_language("en")
    assert "Press Esc again" in screen._get_stop_hint()[0][1]


def test_ui_loop_error_is_reported_without_waiting_for_enter(screen_runtime):
    """A failed callback must fail the test, not start an interactive dialog."""
    screen = screen_runtime.screen
    app = screen.app
    error = RuntimeError("test UI callback failed")

    def fail():
        raise error

    try:
        app.loop.call_soon_threadsafe(fail)
        _wait_until(lambda: screen._run_error is not None)
        assert screen._run_error is error
        screen.stop()
        assert not screen.is_running
    finally:
        # This test deliberately caused and checked the error; teardown should
        # still stop the screen, but must not report the expected error twice.
        screen._run_error = None
