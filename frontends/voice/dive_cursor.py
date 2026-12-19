# -*- coding: utf-8 -*-
"""The browser MCP pointer, rendered as an input-transparent X11 overlay sprite."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from Xlib import X, Xatom
from Xlib.ext import shape

_CACHE = None


def artwork():
    # Same path, gradient and (2,2) tip as buildCursor in kvist_page.js.
    arrow = [
        (2, 2),
        (2, 22.5),
        (7.4, 17.4),
        (11.2, 25.8),
        (15, 24.1),
        (11.3, 15.9),
        (18.6, 15.9),
    ]
    points = [(round((x + 4) * 4), round((y + 4) * 4)) for x, y in arrow]
    size = (72 * 4, 48 * 4)
    mask = Image.new("L", size)
    pen = ImageDraw.Draw(mask)
    pen.polygon(points, fill=255)
    pen.rounded_rectangle((92, 108, 272, 180), radius=28, fill=255)
    layer = Image.new("RGBA", size, "#38bdf8")
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(10)))
    fill = Image.new("RGB", size)
    pen = ImageDraw.Draw(fill)
    for y in range(size[1]):
        t = min(y / 100, 1)
        pen.line(
            (0, y, size[0], y),
            fill=(round(125 - 88 * t), round(211 - 112 * t), round(252 - 17 * t)),
        )
    layer.paste(fill, mask=mask)
    pen = ImageDraw.Draw(layer)
    pen.line(points + [points[0]], fill="white", width=6, joint="curve")
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 42)
    except OSError:
        font = ImageFont.load_default(size=42)
    pen.text(
        (182, 144),
        "Kvist",
        font=font,
        anchor="mm",
        fill="white",
    )
    return layer.resize((72, 48), Image.Resampling.LANCZOS)


def _raster(byte_order=0):
    global _CACHE
    if _CACHE is not None and _CACHE[0] == byte_order:
        return _CACHE[1:]
    art = artwork()
    w, h = art.size
    bg = Image.new("RGBA", art.size, (37, 99, 235, 255))
    ImageDraw.Draw(bg).rectangle((0, 0, 24, 30), fill=(255, 255, 255, 255))
    bg.alpha_composite(art)
    fmt = "XRGB" if byte_order else "BGRX"
    pixels = bg.convert("RGB").tobytes("raw", fmt)
    alpha = art.getchannel("A")
    rects = []
    for y in range(h):
        x = 0
        while x < w:
            # Exclude hotspot (6, 6) so XTranslateCoordinates always hits the client window.
            if alpha.getpixel((x, y)) >= 128 and (x, y) != (6, 6):
                start = x
                while x < w and alpha.getpixel((x, y)) >= 128 and (x, y) != (6, 6):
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
        origin = (bounds.x - 6, bounds.y - 6)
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
        lx = x - 6 - self.origin[0]
        ly = y - 6 - self.origin[1]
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
