# -*- coding: utf-8 -*-
"""Unified-diff text from the overwrite approval gate, as rows for display.

``SafeExecutor._confirm_overwrite`` hands frontends a ``difflib`` unified diff.
Frontends show removed lines opposite added lines; this module turns the text
into rows and pairs them. The Ink app has the same parser in
``frontends/tui/ink/diff.ts``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# How ``_confirm_overwrite`` opens its body: the only approval whose body is a diff.
OVERWRITE_INTRO = "The agent wants to overwrite "

# Stands for the core's "\\ patch truncated" line, so a cut change never reads as a whole one.
CUT_ROW = "[patch truncated: the rest is not shown / остальное не показано]"


@dataclass(slots=True)
class DiffRow:
    kind: str  # "ctx" | "del" | "add"
    text: str
    old_no: int | None
    new_no: int | None


def parse_unified_diff(text: str) -> list[DiffRow]:
    """Rows of the hunks in ``text``; file-naming lines before the first hunk are dropped."""
    rows: list[DiffRow] = []
    old_no = new_no = 0
    in_hunk = False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        header = _HUNK.match(line)
        if header:
            old_no, new_no = int(header.group(1)), int(header.group(2))
            in_hunk = True
        elif not in_hunk:
            continue
        elif line.startswith("+"):
            rows.append(DiffRow("add", line[1:], None, new_no))
            new_no += 1
        elif line.startswith("-"):
            rows.append(DiffRow("del", line[1:], old_no, None))
            old_no += 1
        elif line.startswith(" "):
            rows.append(DiffRow("ctx", line[1:], old_no, new_no))
            old_no += 1
            new_no += 1
        elif line.startswith("\\") and "truncated" in line:
            rows.append(DiffRow("ctx", CUT_ROW, None, None))
    return rows


def pair_rows(rows: list[DiffRow]) -> list[tuple[DiffRow | None, DiffRow | None]]:
    """Side-by-side pairs: a run of removals sits opposite the run of additions after it."""
    pairs: list[tuple[DiffRow | None, DiffRow | None]] = []
    index = 0
    while index < len(rows):
        row = rows[index]
        if row.kind == "ctx":
            pairs.append((row, row))
            index += 1
            continue
        removed: list[DiffRow] = []
        added: list[DiffRow] = []
        while index < len(rows) and rows[index].kind != "ctx":
            (removed if rows[index].kind == "del" else added).append(rows[index])
            index += 1
        for offset in range(max(len(removed), len(added))):
            pairs.append(
                (
                    removed[offset] if offset < len(removed) else None,
                    added[offset] if offset < len(added) else None,
                )
            )
    return pairs


def old_and_new_text(rows: list[DiffRow]) -> tuple[str, str]:
    """The old and the new side of the shown hunks, one line per row."""
    old = [row.text for row in rows if row.kind != "add"]
    new = [row.text for row in rows if row.kind != "del"]
    return "\n".join(old), "\n".join(new)


# The panel's border and padding, the deadline line and the line the cursor moves to after the answer.
FRAME_ROWS = 6
SPLIT_MIN_COLUMNS = 100


def cut_rows(lines: list, room: int, more: bool = False) -> tuple[list, int]:
    """The rows that fit ``room``, one of it left for the mark, and how many were dropped.

    ``more`` says that rows are already missing, so the mark is due anyway.
    """
    if len(lines) <= room and not more:
        return lines, 0
    kept = lines[:room - 1]
    return kept, len(lines) - len(kept)


def confirmation_renderable(body: str, columns: int, fit: bool = True):
    """Rich renderable for an approval body: the diff as removed/added columns, else plain text.

    ``body`` is "<intro>\\n\\n<unified diff>" as built by ``_confirm_overwrite``;
    any other body is shown as it is, because a file to be deleted may itself hold a line that
    looks like a hunk header. ``fit`` cuts the diff to the window's height.
    """
    from rich.console import Group
    from rich.text import Text

    from kernel.sandbox.redaction import sanitize_display_text

    intro, _, diff = body.partition("\n\n")
    rows = parse_unified_diff(diff) if intro.startswith(OVERWRITE_INTRO) else []
    if not rows:
        return Text(sanitize_display_text(body))

    split = columns >= SPLIT_MIN_COLUMNS
    return _FittedDiff(sanitize_display_text(intro), pair_rows(rows) if split else rows, rows, split, fit)


@dataclass(slots=True)
class _FittedDiff:
    """The preview cut to the window: its screen has no scrollback, so what overflows is lost without a word."""

    intro: str
    shown: list  # DiffRow, or a (left, right) pair of them in the split layout
    rows: list[DiffRow]
    split: bool
    fit: bool
    cut: bool = False  # set while drawing: whether rows were left out

    def __rich_console__(self, console, options):
        from rich.segment import Segment
        from rich.text import Text

        free = options.update(height=None)
        head = console.render_lines(Text(self.intro + "\n"), free, pad=False)
        # The question under the panel names the file as the intro does, so it takes about as many rows.
        room = max(2, console.height - FRAME_ROWS - len(head) - (len(head) - 1)) if self.fit else None
        # A diff row takes at least one screen row, so no more than ``room`` of them can fit.
        body = console.render_lines(self._table(self.shown[:room]), free, pad=False)
        hidden = 0
        if room is not None:
            hidden = max(0, len(self.shown) - room)
            body, dropped = cut_rows(body, room, more=hidden > 0)
            hidden += dropped
        self.cut = hidden > 0
        for line in head + body:
            yield from line
            yield Segment.line()
        if hidden:
            yield Text(f"… {hidden} more lines, f = all / f — всё", style="dim")

    def _table(self, shown: list):
        from rich.table import Table
        from rich.text import Text

        from kernel.sandbox.redaction import sanitize_display_text

        number_width = len(str(max([row.old_no or 0 for row in self.rows] + [row.new_no or 0 for row in self.rows])))

        def cell(row: DiffRow | None, number: int | None) -> tuple[Text, Text]:
            if row is None:
                return Text(""), Text("")
            style = {"del": "red", "add": "green", "ctx": "dim"}[row.kind]
            sign = {"del": "- ", "add": "+ ", "ctx": "  "}[row.kind]
            return (
                Text("" if number is None else str(number), style="dim", justify="right"),
                Text(sign + sanitize_display_text(row.text), style=style, overflow="fold"),
            )

        table = Table.grid(padding=(0, 1), expand=True)
        for _ in range(2 if self.split else 1):
            table.add_column(width=number_width)
            table.add_column(ratio=1, overflow="fold")
        for item in shown:
            if self.split:
                left, right = item
                table.add_row(*cell(left, left.old_no if left else None), *cell(right, right.new_no if right else None))
            else:
                table.add_row(*cell(item, item.new_no if item.kind != "del" else item.old_no))
        return table
