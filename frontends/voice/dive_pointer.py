# -*- coding: utf-8 -*-
"""A dedicated XInput2 master pair for Dive, scoped to one X connection."""

from __future__ import annotations

import secrets
import struct
from time import monotonic
import sys
from pathlib import Path

from PIL import Image
from Xlib.ext import composite

# Import the same motion generator as the browser MCP from the checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kernel.browser_mcp import motion  # noqa: E402

from Xlib import X, display, error
from Xlib.ext import xinput
from Xlib.protocol import rq


# python-xlib exposes device queries but not XIChangeHierarchy or XISetClientPointer.
class Hierarchy(rq.Request):
    _request = rq.Struct(
        rq.Card8("opcode"),
        rq.Opcode(43),
        rq.RequestLength(),
        rq.Card8("count"),
        rq.Pad(3),
        rq.Binary("change"),
    )


class SetPointer(rq.Request):
    _request = rq.Struct(
        rq.Card8("opcode"),
        rq.Opcode(44),
        rq.RequestLength(),
        rq.Card32("window"),
        rq.Card16("device"),
        rq.Pad(2),
    )


class Pointer:
    def __init__(self):
        self.conn = display.Display()
        self.device = None
        self.name = "Kvist-" + secrets.token_hex(5)
        self.root = self.conn.screen().root

    def request(self, kind, **fields):
        dpy = self.conn.display
        handler = error.CatchError()
        kind(
            display=dpy,
            opcode=dpy.get_extension_major(xinput.extname),
            onerror=handler,
            **fields,
        )
        self.conn.sync()
        if handler.get_error():
            raise OSError("XI2")

    def devices(self):
        return self.conn.xinput_query_device(xinput.AllMasterDevices).devices

    def open(self):
        if not all(self.conn.has_extension(ext) for ext in (xinput.extname, "XTEST")):
            raise OSError("XI2/XTEST")
        self.conn.xinput_query_version()
        name = self.name.encode()
        change = struct.pack("=HHHBB16s", xinput.AddMaster, 6, len(name), 1, 1, name)
        self.request(Hierarchy, count=1, change=change)
        self.device = next(
            (d.deviceid for d in self.devices() if d.name == self.name + " pointer"),
            None,
        )
        if self.device is None:
            raise OSError("XI2")
        self.request(SetPointer, window=0, device=self.device)

    def make_cursor(self):
        # Keep the hot spot at the tip, with a dark outline for light surfaces.
        arrow = [(2, 2), (23, 17), (14, 17), (19, 27), (14, 29), (9, 19), (2, 26)]
        source = self.root.create_pixmap(28, 32, 1)
        mask = self.root.create_pixmap(28, 32, 1)
        gc = source.create_gc(foreground=0, line_width=3, join_style=X.JoinRound)
        for layer in (mask, source):
            layer.fill_rectangle(gc, 0, 0, 28, 32)
        gc.change(foreground=1)
        for layer in (mask, source):
            layer.fill_poly(gc, X.Complex, X.CoordModeOrigin, arrow)
        mask.poly_line(gc, X.CoordModeOrigin, arrow + [arrow[0]])
        return source.create_cursor(
            mask, (65535, 49920, 33792), (5500, 4800, 4400), 2, 2
        )

    def attach(self, window, bounds):
        self.client = self.conn.create_resource_object("window", int(window))
        cursor = self.make_cursor()
        self.request(
            ChangeCursor, window=int(window), cursor=cursor.id, device=self.device
        )
        self.bounds = bounds
        self.move(bounds.center())
        self.composite = False

    def check_target(self, point):
        node = self.root
        while node and node.id != self.client.id:
            node = node.translate_coords(self.root, *point).child
        if not node:
            raise ValueError("Target obscured / Окно перекрыто")

    def patch(self, region, rect):
        left, top, right, bottom = rect
        w, h = right - left, bottom - top
        if self.composite:
            x = region.x - self.bounds.x + left
            y = region.y - self.bounds.y + top
            return self.snapshot().crop((x, y, x + w, y + h)).tobytes()
        data = self.root.get_image(
            region.x + left, region.y + top, w, h, X.ZPixmap, 0xFFFFFFFF
        )
        return Image.frombytes("RGB", (w, h), data.data, "raw", "BGRX").tobytes()

    def snapshot(self):
        if not self.conn.has_extension("Composite"):
            raise OSError("Composite")
        if not self.composite:
            self.conn.composite_query_version()
            handler = error.CatchError()
            self.client.composite_redirect_window(
                composite.RedirectAutomatic, onerror=handler
            )
            self.conn.sync()
            if handler.get_error():
                raise OSError("Composite")
            self.composite = True
        pixmap = self.client.composite_name_window_pixmap()
        try:
            w, h = self.bounds.w, self.bounds.h
            data = pixmap.get_image(0, 0, w, h, X.ZPixmap, 0xFFFFFFFF)
            if data.depth not in (24, 32):
                raise OSError("depth")
            return Image.frombytes("RGB", (w, h), data.data, "raw", "BGRX")
        finally:
            pixmap.free()

    def visible(self):
        geo = self.client.get_geometry()
        pos = self.root.translate_coords(self.client, 0, 0)
        b = self.bounds
        return self.client.get_attributes().map_state == X.IsViewable and (
            pos.x,
            pos.y,
            geo.width,
            geo.height,
        ) == (b.x, b.y, b.w, b.h)

    def glide(self, root, end, valid):
        b = self.bounds
        points = [self.position, *motion.path(self.position, end)]
        start = monotonic()

        def tick():
            if not valid():
                return
            progress = (monotonic() - start) * 1000 / motion.STEP_MS
            if progress >= len(points) - 1:
                self.move(end)
                return
            index = int(progress)
            fraction = progress - index
            x, y = (
                round(a + (z - a) * fraction)
                for a, z in zip(points[index], points[index + 1])
            )
            point = max(b.x, min(x, b.x + b.w - 1)), max(b.y, min(y, b.y + b.h - 1))
            if point != self.position:
                self.move(point)
            root.after(self.frame_ms, tick)

        tick()

    def move(self, point):
        if not any(
            d.deviceid == self.device and d.name == self.name + " pointer"
            for d in self.devices()
        ):
            raise OSError("XI2")
        self.position = point
        self.root.warp_pointer(*point)
        self.conn.sync()

    def click(self, button):
        point = self.root.query_pointer()
        if (point.root_x, point.root_y) != self.position or not self.visible():
            raise ValueError("Pointer moved / Курсор переместился")
        self.conn.xtest_fake_input(X.ButtonPress, button)
        self.conn.xtest_fake_input(X.ButtonRelease, button)
        self.conn.sync()

    def close(self):
        try:
            if self.device and any(
                d.deviceid == self.device and d.name == self.name + " pointer"
                for d in self.devices()
            ):
                change = struct.pack(
                    "=HHHBBHH",
                    xinput.RemoveMaster,
                    3,
                    self.device,
                    xinput.Floating,
                    0,
                    0,
                    0,
                )
                self.request(Hierarchy, count=1, change=change)
        finally:
            self.conn.close()


class ChangeCursor(rq.Request):
    _request = rq.Struct(
        rq.Card8("opcode"),
        rq.Opcode(42),
        rq.RequestLength(),
        rq.Card32("window"),
        rq.Card32("cursor"),
        rq.Card16("device"),
        rq.Pad(2),
    )
