# -*- coding: utf-8 -*-
"""Browser MCP colours and rotation period on four compositor-free i3 strips."""

from __future__ import annotations

import tkinter as tk
from time import monotonic


def colour(t):
    stops = [
        (0, 0x1D4ED8),
        (0.10, 0x38BDF8),
        (0.17, 0x93C5FD),
        (0.30, 0x1D4ED8),
        (0.50, 0x1D4ED8),
        (0.60, 0x22D3EE),
        (0.68, 0x3B82F6),
        (0.80, 0x1D4ED8),
        (1, 0x1D4ED8),
    ]
    for (a, left), (b, right) in zip(stops, stops[1:]):
        if t <= b:
            f = (t - a) / (b - a)
            return "#" + "".join(
                f"{round(((left >> k) & 255) * (1 - f) + ((right >> k) & 255) * f):02x}"
                for k in (16, 8, 0)
            )


class Overlay:
    def __init__(self, root, box, stop, label):
        self.windows = []
        self.parts = []
        self.root = root
        x, y, w, h = box.x, box.y, box.w, box.h
        for left, top, width, height, reverse in (
            (x, y, w, 3, False),
            (x + w - 3, y, 3, h, False),
            (x, y + h - 3, w, 3, True),
            (x, y, 3, h, True),
        ):
            win = self.window(left, top, width, height)
            c = tk.Canvas(win, highlightthickness=0, bg="#1d4ed8")
            c.pack(fill="both", expand=True)
            for i in range(32):
                j = 31 - i if reverse else i
                dx, dy = (width / 32, 0) if width > 3 else (0, height / 32)
                item = c.create_rectangle(
                    j * dx, j * dy, (j + 1) * dx + 3, (j + 1) * dy + 3, outline=""
                )
                self.parts.append((c, item))
        pill = self.window(x + (w - 134) // 2, max(0, y - 28), 134, 28)
        button = tk.Label(
            pill,
            text="Kvist    ■  " + label,
            bg="#1d4ed8",
            fg="white",
            cursor="hand2",
            font=("sans", 10, "bold"),
        )
        button.pack(fill="both", expand=True)
        button.bind("<ButtonPress-1>", lambda _: stop())
        self.paint()

    def window(self, x, y, w, h):
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.lift()
        self.windows.append(win)
        return win

    def paint(self):
        phase = monotonic() / 6.5
        for i, (canvas, item) in enumerate(self.parts):
            canvas.itemconfigure(item, fill=colour((i / len(self.parts) - phase) % 1))
        self.timer = self.root.after(55, self.paint)

    def close(self):
        self.root.after_cancel(self.timer)
        for win in self.windows:
            win.destroy()
