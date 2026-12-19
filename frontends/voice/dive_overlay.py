# -*- coding: utf-8 -*-
"""Input-transparent X11 strips. The Rust surface owns the single stop control."""

from __future__ import annotations

from time import monotonic

from Xlib import X, Xatom
from Xlib.ext import shape


class Overlay:
    def __init__(self, loop, conn, box):
        self.loop = loop
        self.conn = conn
        self.timer = None
        self.windows = []
        root = conn.screen().root
        self.depth = conn.screen().root_depth
        self.byte_order = conn.display.info.image_byte_order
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
                background_pixel=0x5384DF,
                override_redirect=True,
            )
            win.change_property(window_type, Xatom.ATOM, 32, dnd_type)
            if conn.has_extension("SHAPE"):
                win.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
            win.map()
            self.windows.append((win, width, height))
        self.gc = root.create_gc()
        # The browser MCP's two moving highlights, with a single image upload per edge.
        self.perimeter = 2 * (w + h)
        if self.depth in (24, 32):
            self.ramp = gradient(self.perimeter, byte_order=self.byte_order) * 2
            self.reverse = (
                gradient(self.perimeter, reverse=True, byte_order=self.byte_order) * 2
            )
            self.paint()

    def paint(self):
        start = int(self.perimeter * (1 - monotonic() / 6.5 % 1))
        for index, (win, width, height) in enumerate(self.windows):
            length = max(width, height)
            offset = start % self.perimeter
            if index < 2:
                pixels = self.ramp[4 * offset : 4 * (offset + length)]
            else:
                offset = (-offset - length) % self.perimeter
                pixels = self.reverse[4 * offset : 4 * (offset + length)]
            data = pixels * 2 if width > 2 else duplicate_pixels(pixels)
            win.put_image(
                self.gc,
                0,
                0,
                width,
                height,
                X.ZPixmap,
                self.conn.screen().root_depth,
                0,
                data,
            )
            start += length
        self.conn.flush()
        self.timer = self.loop.call_later(1 / 40, self.paint)

    def close(self):
        if self.timer:
            self.timer.cancel()
        self.gc.free()
        for win, _, _ in self.windows:
            win.destroy()
        self.conn.flush()


def duplicate_pixels(row):
    result = bytearray(2 * len(row))
    for channel in range(4):
        result[channel::8] = result[channel + 4 :: 8] = row[channel::4]
    return bytes(result)


def gradient(size, reverse=False, byte_order=0):
    from PIL import Image, ImageOps

    stops = [
        (0, "#1d4ed8"),
        (0.10, "#38bdf8"),
        (0.17, "#93c5fd"),
        (0.30, "#1d4ed8"),
        (0.50, "#1d4ed8"),
        (0.60, "#22d3ee"),
        (0.68, "#3b82f6"),
        (0.80, "#1d4ed8"),
        (1, "#1d4ed8"),
    ]
    image = Image.new("RGB", (size, 1))
    for (a, left), (b, right) in zip(stops, stops[1:]):
        start, end = round(a * size), round(b * size)
        ramp = Image.new("L", (end - start, 1))
        ramp.putdata([round(255 * i / (end - start)) for i in range(end - start)])
        image.paste(ImageOps.colorize(ramp, left, right), (start, 0))
    if reverse:
        image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return image.tobytes("raw", "XRGB" if byte_order else "BGRX")
