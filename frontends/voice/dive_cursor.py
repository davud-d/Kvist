# -*- coding: utf-8 -*-
"""Kvist's own pointer, rendered as an input-transparent X11 overlay sprite."""

from __future__ import annotations

from PIL import Image, ImageDraw
from Xlib import X, Xatom
from Xlib.ext import shape

_CACHE = None
FILL, OUTLINE = "#43d3ff", "#0c1c24"
HOTSPOT = 6
SIZE = (24, 32)


def artwork():
    """A 22 px arrow with a solid 2 px outline, its tip on the (6, 6) hotspot."""
    scale = 4
    arrow = [(0, 0), (0, 19.6), (4.6, 15.4), (8, 22.5), (13, 20.4), (9.8, 13.8), (15.5, 13.8)]
    points = [((x + HOTSPOT) * scale, (y + HOTSPOT) * scale) for x, y in arrow]
    size = (SIZE[0] * scale, SIZE[1] * scale)
    outer = Image.new("L", size)
    ImageDraw.Draw(outer).polygon(points, fill=255)
    inner = outer.copy()
    # Half of a line along the edge falls inside: that half is the outline.
    ImageDraw.Draw(inner).line(
        points + points[:2], fill=0, width=4 * scale, joint="curve"
    )
    art = Image.new("RGB", size, OUTLINE)
    art.paste(FILL, mask=inner)
    art = art.resize(SIZE, Image.Resampling.BOX).convert("RGBA")
    # X11 masks are one bit: threshold here, so every edge pixel is pure outline.
    coverage = outer.resize(SIZE, Image.Resampling.BOX)
    art.putalpha(coverage.point(lambda a: 255 if a >= 128 else 0))
    return art


def _raster(byte_order=0):
    global _CACHE
    if _CACHE is not None and _CACHE[0] == byte_order:
        return _CACHE[1:]
    art = artwork()
    w, h = art.size
    fmt = "XRGB" if byte_order else "BGRX"
    pixels = art.convert("RGB").tobytes("raw", fmt)
    alpha = art.getchannel("A")

    def solid(x, y):
        # Exclude the hotspot so XTranslateCoordinates always hits the client window.
        return alpha.getpixel((x, y)) and (x, y) != (HOTSPOT, HOTSPOT)

    rects = []
    for y in range(h):
        x = 0
        while x < w:
            if solid(x, y):
                start = x
                while x < w and solid(x, y):
                    x += 1
                rects.append((start, y, x - start, 1))
            else:
                x += 1
    _CACHE = (byte_order, w, h, pixels, rects)
    return _CACHE[1:]


def blank_cursor(root):
    # An all-zero 1x1 mask sets emptyMask=TRUE in Xorg so miSprite stays inactive.
    pixmap = root.create_pixmap(1, 1, 1)
    gc = pixmap.create_gc(foreground=0, background=0)
    try:
        pixmap.fill_rectangle(gc, 0, 0, 1, 1)
        return pixmap.create_cursor(pixmap, (0, 0, 0), (0, 0, 0), 0, 0)
    finally:
        gc.free()
        pixmap.free()


class Sprite:
    def __init__(self, conn):
        self.conn = conn
        self.win = None
        self.pos = None
        self.origin = (0, 0)
        self.size = (0, 0)
        depth = conn.screen().root_depth
        if not conn.has_extension("SHAPE") or depth not in (24, 32):
            return
        root = conn.screen().root
        geo = root.get_geometry()
        byte_order = conn.display.info.image_byte_order
        self.w, self.h, pixels, self.rects = _raster(byte_order)
        self.origin = (0, 0)
        self.size = (min(geo.width, 1), min(geo.height, 1))
        self.pix = root.create_pixmap(self.w, self.h, depth)
        pgc = self.pix.create_gc()
        try:
            self.pix.put_image(pgc, 0, 0, self.w, self.h, X.ZPixmap, depth, 0, pixels)
        finally:
            pgc.free()
        self.win = root.create_window(
            0,
            0,
            self.size[0],
            self.size[1],
            0,
            depth,
            X.InputOutput,
            X.CopyFromParent,
            override_redirect=True,
        )
        # Splash type keeps full opacity and skips inactive-dim on user picom configs.
        self.win.change_property(
            conn.intern_atom("_NET_WM_WINDOW_TYPE"),
            Xatom.ATOM,
            32,
            [conn.intern_atom("_NET_WM_WINDOW_TYPE_SPLASH")],
        )
        self.win.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
        self.win.shape_rectangles(shape.SO.Set, shape.SK.Bounding, X.Unsorted, 0, 0, [])
        self.gc = self.win.create_gc(graphics_exposures=False)
        self.win.map()
        conn.flush()

    def bind(self, bounds):
        if not self.win:
            return
        # Scope the overlay window to the pinned client to avoid multi-monitor VRAM overhead.
        origin = (bounds.x - HOTSPOT, bounds.y - HOTSPOT)
        size = (bounds.w + self.w, bounds.h + self.h)
        if origin != self.origin or size != self.size:
            self.hide()
            self.origin = origin
            self.size = size
            self.win.configure(
                x=origin[0], y=origin[1], width=size[0], height=size[1]
            )
            self.conn.flush()

    def move(self, x, y):
        if not self.win:
            return
        lx = x - HOTSPOT - self.origin[0]
        ly = y - HOTSPOT - self.origin[1]
        if self.pos is None:
            self.win.shape_rectangles(
                shape.SO.Set, shape.SK.Bounding, X.YXBanded, lx, ly, self.rects
            )
            self.win.configure(stack_mode=X.Above)
        else:
            dx, dy = lx - self.pos[0], ly - self.pos[1]
            if not dx and not dy:
                return
            self.win.shape_offset(shape.SK.Bounding, dx, dy)
        self.pos = (lx, ly)
        self.win.copy_area(self.gc, self.pix, 0, 0, self.w, self.h, lx, ly)
        self.conn.flush()

    def raise_above(self):
        if self.win and self.pos is not None:
            self.win.configure(stack_mode=X.Above)
            self.conn.flush()

    def hide(self):
        if not self.win or self.pos is None:
            return
        self.pos = None
        self.win.shape_rectangles(shape.SO.Set, shape.SK.Bounding, X.Unsorted, 0, 0, [])
        self.conn.flush()

    def close(self):
        if not self.win:
            return
        self.gc.free()
        self.pix.free()
        self.win.destroy()
        self.win = None
