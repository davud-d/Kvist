# -*- coding: utf-8 -*-
"""Turn the squirrel's PNG frames into the cells Kvist Space draws in its side panel.

    python3 frontends/tui/space/mascot/make_squirrel.py [--rows 12]

(a Python whose ``unicodedata`` knows Unicode 16, 3.14 or newer: the octants are found by name)

The pictures and the way a block of pixels becomes a cell are the Claude-style skin's
(frontends/tui/ink/mascot/make_mascot_frames.py, imported here), so this squirrel is the same
animal; only the size and the glyph sets differ. Writes ``frontends/tui/space/assets/squirrel.json``:

* ``octants``: 2x4 pixels a cell (Unicode 16), the sharpest text, for fonts that have them;
* ``quadrants``: 2x2 pixels a cell, drawn by every modern font;
* ``halves``: 1x2 pixels a cell (``▀`` ``▄`` ``█``), the only blocks every console font has,
  for the Linux TTY.

Each set holds ``plain`` (the greeting), ``heist`` (19 November), ``winter`` (the loop of
December to the end of February, scenery included) and ``thinking`` (the idle squirrel). A cell is
``[char, fg, bg]`` with ``null`` for the panel's own background. Needs Pillow and numpy
(dev-time only; the generated file is what ships).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

SPACE = Path(__file__).resolve().parent.parent
INK = SPACE.parent / "ink"
sys.path.insert(0, str(INK / "mascot"))

import make_mascot_frames as skin  # noqa: E402

# A half-block cell is one pixel wide and two tall: bit 0 the top, bit 1 the bottom.
HALF_GLYPHS = {0b01: "▀", 0b10: "▄", 0b11: "█"}


def half_cells(frame: Image.Image, box: tuple[int, int, int, int], rows: int) -> list[list[skin.Cell]]:
    """Rows x 2*rows cells of 1 x 2 pixels each, square like the skin's frames."""
    columns = 2 * rows
    small = skin.dominant_colours(frame, box, columns, 2 * rows)
    return [[skin.cell_of([small[2 * r, c], small[2 * r + 1, c]], HALF_GLYPHS) for c in range(columns)] for r in range(rows)]


def cells(frame: Image.Image, box: tuple[int, int, int, int], rows: int, kind: str) -> list[list[skin.Cell]]:
    if kind == "halves":
        return half_cells(frame, box, rows)
    if kind == "quadrants":
        return skin.frame_cells(frame, box, rows, 2, skin.QUADRANT_GLYPHS)
    return skin.frame_cells(frame, box, rows, 4, skin.octant_glyphs())


def frames_of(folder: str, opaque: bool) -> tuple[list[Image.Image], tuple[int, int, int, int]]:
    paths = sorted((INK / folder).glob("frame_*.png"), key=lambda p: int(p.stem.split("_")[1]))
    if not paths:
        raise SystemExit(f"no frame_*.png in {INK / folder}")
    if opaque:
        frames = [Image.open(path).convert("RGBA") for path in paths]
        return frames, (0, 0, *frames[0].size)
    frames = [skin.transparent_background(path) for path in paths]
    return frames, skin.shared_box(frames)


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the side panel's squirrel cells.")
    parser.add_argument("--rows", type=int, default=12, help="text rows tall (twice as many columns wide)")
    args = parser.parse_args()
    sources = {
        "plain": frames_of("mascot/frames", opaque=False),
        "heist": frames_of("mascot/frames-heist", opaque=False),
        "winter": frames_of("mascot/frames-winter", opaque=True),
    }
    thinking = skin.transparent_background(INK / skin.THINKING_SOURCE, skin.THINKING_BUBBLE)
    sources["thinking"] = ([thinking], skin.square_box(skin.shared_box([thinking])))
    out: dict[str, object] = {"rows": args.rows, "columns": 2 * args.rows}
    for kind in ("octants", "quadrants", "halves"):
        out[kind] = {name: [cells(frame, box, args.rows, kind) for frame in frames] for name, (frames, box) in sources.items()}
    target = SPACE / "assets" / "squirrel.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{args.rows} rows x {2 * args.rows} columns -> {target.relative_to(SPACE)}")


if __name__ == "__main__":
    main()
