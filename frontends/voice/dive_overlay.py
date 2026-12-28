# -*- coding: utf-8 -*-
"""Input-transparent X11 strips. The Rust surface owns the single stop control."""

from __future__ import annotations

from Xlib import X, Xatom
from Xlib.ext import shape


class Overlay:
    def __init__(self, loop, conn, box):
        self.conn = conn
        self.windows = []
        root = conn.screen().root
        window_type = conn.intern_atom("_NET_WM_WINDOW_TYPE")
        dnd_type = [conn.intern_atom("_NET_WM_WINDOW_TYPE_DND")]
        x, y, w, h = box.x, box.y, box.w, box.h
        for left, top, width, height in (
            (x, y, w, 2),
            (x + w - 2, y, 2, h),
            (x, y + h - 2, w, 2),
            (x, y, 2, h),
        ):
            win = root.create_window(
                left,
                top,
                width,
                height,
                0,
                X.CopyFromParent,
                X.InputOutput,
                X.CopyFromParent,
                # The server fills the strip itself: nothing to repaint.
                background_pixel=0x43D3FF,
                override_redirect=True,
            )
            win.change_property(window_type, Xatom.ATOM, 32, dnd_type)
            if conn.has_extension("SHAPE"):
                win.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
            win.map()
            self.windows.append(win)
        conn.flush()

    def close(self):
        for win in self.windows:
            win.destroy()
        self.conn.flush()
