# -*- coding: utf-8 -*-
"""A dedicated XInput2 master pair for Dive, scoped to one X connection."""

from __future__ import annotations

import secrets
import struct
from time import monotonic
import sys
from pathlib import Path

from PIL import Image
from dive_cursor import blank_cursor
from Xlib.ext import composite

# Import the same motion generator as the browser MCP from the checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kernel.browser_mcp import motion  # noqa: E402

from Xlib import X, Xcursorfont, display, error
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
    def __init__(self, sprite=None):
        self.conn = display.Display()
        self.device = self.blank = None
        self.blanked = set()
        self.sprite = sprite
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
        if self.sprite and self.sprite.win:
            self.blank = blank_cursor(self.root)
        else:
            # Keep a small native cursor when SHAPE/depth prevents the overlay sprite.
            font = self.conn.open_font("cursor")
            try:
                self.blank = font.create_glyph_cursor(
                    font,
                    Xcursorfont.left_ptr,
                    Xcursorfont.left_ptr + 1,
                    (0x2525, 0x6363, 0xEBEB),
                    (0xFFFF, 0xFFFF, 0xFFFF),
                )
            finally:
                font.close()
        self.conn.sync()
        self.silence_cursor(self.root)

    def silence_cursor(self, win):
        if not self.blank or win.id in self.blanked:
            return
        self.blanked.add(win.id)
        ChangeCursor(
            display=self.conn.display,
            opcode=self.conn.display.get_extension_major(xinput.extname),
            onerror=error.CatchError(),
            window=win.id,
            cursor=self.blank.id,
            device=self.device,
        )

    def silence_tree(self, win, limit=512):
        queue = [win]
        seen = 0
        while queue and seen < limit:
            node = queue.pop(0)
            seen += 1
            self.silence_cursor(node)
            try:
                queue.extend(node.query_tree().children)
            except error.XError:
                continue

    def silence_under(self, point):
        if not self.blank:
            return
        node = self.root
        while node:
            self.silence_cursor(node)
            try:
                node = node.translate_coords(self.root, *point).child
            except error.XError:
                return

    def attach(self, window, bounds):
        self.client = self.conn.create_resource_object("window", int(window))
        if self.sprite:
            self.sprite.bind(bounds)
        self.silence_tree(self.client)
        self.conn.sync()
        self.bounds = bounds
        self.move(bounds.center())
        self.composite = False

    def check_target(self, point):
        node = self.root
        while node and node.id != self.client.id:
            node = node.translate_coords(self.root, *point).child
        if not node:
            raise ValueError("Target obscured / Окно перекрыто")
        self.silence_under(point)

    def patch(self, region, rect):
        left, top, right, bottom = rect
        w, h = right - left, bottom - top
        if self.composite:
            x = region.x - self.bounds.x + left
            y = region.y - self.bounds.y + top
            return self.snapshot((x, y, w, h)).tobytes()
        if self.sprite:
            self.sprite.hide()
        try:
            data = self.root.get_image(
                region.x + left, region.y + top, w, h, X.ZPixmap, 0xFFFFFFFF
            )
        finally:
            if self.sprite and hasattr(self, "position"):
                self.sprite.move(*self.position)
        return Image.frombytes("RGB", (w, h), data.data, "raw", "BGRX").tobytes()

    def snapshot(self, rect=None):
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
            x, y, w, h = rect or (0, 0, self.bounds.w, self.bounds.h)
            data = pixmap.get_image(x, y, w, h, X.ZPixmap, 0xFFFFFFFF)
            if data.depth not in (24, 32):
                raise OSError("depth")
            return Image.frombytes("RGB", (w, h), data.data, "raw", "BGRX")
        finally:
            pixmap.free()

    def focused(self, display):
        node = display.get_input_focus().focus
        while hasattr(node, "id") and node.id != self.root.id:
            if node.id == self.client.id:
                return True
            node = node.query_tree().parent
        return False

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

    def glide(self, loop, end, valid, done=None):
        b = self.bounds
        points = [self.position, *motion.path(self.position, end)]
        start = monotonic()

        def tick():
            if not valid():
                return
            progress = (monotonic() - start) * 1000 / motion.STEP_MS
            if progress >= len(points) - 1:
                self.move(end)
                if done:
                    done()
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
            loop.call_later(self.frame_ms / 1000, tick)

        tick()

    def move(self, point):
        if not any(
            d.deviceid == self.device and d.name == self.name + " pointer"
            for d in self.devices()
        ):
            raise OSError("XI2")
        self.silence_under(point)
        self.position = point
        self.root.warp_pointer(*point)
        self.conn.sync()
        if self.sprite:
            self.sprite.move(*point)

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
            if self.sprite:
                self.sprite.hide()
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
