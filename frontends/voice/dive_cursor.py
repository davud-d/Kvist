# -*- coding: utf-8 -*-
"""The browser MCP pointer, rendered once as a native ARGB X cursor."""

from __future__ import annotations

import ctypes as c

from PIL import Image, ImageDraw, ImageFilter, ImageFont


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


class CursorImage(c.Structure):
    _fields_ = [
        (name, c.c_uint)
        for name in ("version", "size", "width", "height", "xhot", "yhot", "delay")
    ] + [("pixels", c.c_void_p)]


class Cursor:
    def __init__(self):
        self.x = c.CDLL("libX11.so.6")
        lib = c.CDLL("libXcursor.so.1")
        self.x.XOpenDisplay.restype = c.c_void_p
        self.x.XCloseDisplay.argtypes = [c.c_void_p]
        self.x.XSync.argtypes = [c.c_void_p, c.c_int]
        lib.XcursorImageCreate.restype = c.POINTER(CursorImage)
        lib.XcursorImageLoadCursor.argtypes = [c.c_void_p, c.POINTER(CursorImage)]
        lib.XcursorImageLoadCursor.restype = c.c_ulong
        image = artwork().convert("RGBa")
        pixels = image.tobytes("raw", "BGRa")
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise OSError("XOpenDisplay")
        data = lib.XcursorImageCreate(*image.size)
        if not data:
            self.close()
            raise OSError("XcursorImageCreate")
        try:
            data.contents.xhot = data.contents.yhot = 6
            c.memmove(data.contents.pixels, pixels, len(pixels))
            self.id = lib.XcursorImageLoadCursor(self.display, data)
            self.x.XSync(self.display, 0)
        finally:
            lib.XcursorImageDestroy(data)
        if not self.id:
            self.close()
            raise OSError("XcursorImageLoadCursor")

    def close(self):
        self.x.XCloseDisplay(self.display)
