# -*- coding: utf-8 -*-
from __future__ import annotations

from io import StringIO

from rich.console import Console
from rich.panel import Panel

from kernel.protocol.unified_diff import confirmation_renderable, old_and_new_text, pair_rows, parse_unified_diff

DIFF = "--- a/x.py\n+++ b/x.py\n@@ -2,3 +2,3 @@\n import os\n-DEBUG = False\n+DEBUG = True\n PORT = 1"


def test_parse_numbers_rows_from_hunk_header_and_skips_file_names():
    rows = parse_unified_diff(DIFF)
    assert [(r.kind, r.text, r.old_no, r.new_no) for r in rows] == [
        ("ctx", "import os", 2, 2),
        ("del", "DEBUG = False", 3, None),
        ("add", "DEBUG = True", None, 3),
        ("ctx", "PORT = 1", 4, 4),
    ]


def test_pairing_puts_a_removal_opposite_its_addition():
    pairs = pair_rows(parse_unified_diff(DIFF))
    left, right = pairs[1]
    assert (left.text, right.text) == ("DEBUG = False", "DEBUG = True")


def test_old_and_new_text_split_the_sides():
    assert old_and_new_text(parse_unified_diff(DIFF)) == (
        "import os\nDEBUG = False\nPORT = 1",
        "import os\nDEBUG = True\nPORT = 1",
    )


def _render(body: str, columns: int) -> str:
    console = Console(file=StringIO(), width=columns, force_terminal=False)
    console.print(confirmation_renderable(body, columns))
    return console.file.getvalue()


def test_confirmation_shows_removed_and_added_not_raw_diff():
    out = _render("The agent wants to overwrite x.py:\n\n" + DIFF, 120)
    assert "DEBUG = False" in out and "DEBUG = True" in out
    assert "@@" not in out and "+++" not in out
    same_row = next(line for line in out.splitlines() if "DEBUG = False" in line)
    assert "DEBUG = True" in same_row


def test_body_without_hunks_stays_plain_text():
    assert "just a question" in _render("just a question", 120)


def test_a_long_changed_line_wraps_in_the_approval_instead_of_being_cut():
    line = "timeout = 30" + " " * 120 + "; MARKER_CODE()"
    body = f"The agent wants to overwrite a.py:\n\n@@ -1 +1 @@\n-x\n+{line}\n"
    for columns in (80, 120):
        out = _render(body, columns)
        assert "MARKER_CODE()" in out and "…" not in out, out


def test_the_mark_of_a_cut_patch_is_a_row():
    rows = parse_unified_diff(DIFF + "\n\\ patch truncated")
    assert "patch truncated" in rows[-1].text and rows[-1].old_no is None
    assert parse_unified_diff(DIFF + "\n\\ No newline at end of file")[-1].text == "PORT = 1"


def test_the_approval_preview_fits_the_window_and_says_what_is_left_out():
    paragraph = "Kvist reads the project and asks before it changes a file. " * 6
    added = "".join(f"\n+Paragraph {i}: {paragraph}" for i in range(8))
    body = f"The agent wants to overwrite README.md:\n\n@@ -0,0 +1,8 @@{added}"
    console = Console(file=StringIO(), width=100, height=30, force_terminal=False)

    console.print(Panel(confirmation_renderable(body, 94), title="File overwrite", padding=(1, 2)))

    rows = console.file.getvalue().splitlines()
    # The question and the deadline under the panel need their rows too.
    assert len(rows) <= 27, len(rows)
    assert any("README.md" in row for row in rows[:5])
    assert any("Paragraph 0" in row for row in rows)
    assert any("more lines" in row for row in rows)


def test_a_file_to_be_deleted_is_shown_whole_even_when_it_holds_a_patch():
    text = "KEEP THIS NOTE\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\nLAST LINE"

    out = _render(f"The agent wants to delete notes.md:\n\n{text}", 80)

    assert [line for line in text.splitlines() if line not in out] == []
