# -*- coding: utf-8 -*-
"""A floating command bar and X11 shortcuts independent of i3's layout."""

from __future__ import annotations

import math
from time import monotonic
import tkinter as tk
from tkinter.font import Font
import os
import sys

from PIL import Image, ImageTk, ImageDraw, ImageFilter
from Xlib import X, display, error
from Xlib.ext import shape

BG = "#1b1a19"
INK = "#faf7f1"
DIM = "#ddd9d4"
ACCENT = "#f2ede4"


def frosted(image):
    # Keep hue and broad edges. Compress highlights so light text stays legible.
    small = image.reduce(4).filter(ImageFilter.GaussianBlur(2.5))
    glass = Image.blend(Image.new("RGB", small.size, "#393837"), small, 0.6)
    tones = [i if i <= 82 else round(82 + (i - 82) * 0.32) for i in range(256)]
    return glass.point(tones * 3).resize(image.size, Image.Resampling.BILINEAR)


def rounded(conn, widget, radius, size=None):
    if not conn.has_extension("SHAPE"):
        return
    widget.update_idletasks()
    window = (
        conn.create_resource_object("window", widget.winfo_id()).query_tree().parent
    )
    w, h = size or (widget.winfo_width(), widget.winfo_height())
    rows = [(0, radius, w, h - 2 * radius)] if h > 2 * radius else []
    for y in range(radius):
        dx = round(radius - math.sqrt(radius**2 - (radius - y - 0.5) ** 2))
        rows.extend([(dx, y, w - 2 * dx, 1), (dx, h - 1 - y, w - 2 * dx, 1)])
    window.shape_rectangles(shape.SO.Set, shape.SK.Bounding, X.Unsorted, 0, 0, rows)
    conn.flush()


def emblem(size):
    # Soft, interleaved rings stay legible on a non-composited X11 desktop.
    image = Image.new("RGBA", (240, 240))
    pen = ImageDraw.Draw(image)
    for i in range(24):
        t = math.pi * i / 24
        points = []
        for j in range(101):
            u = math.tau * j / 100
            x = 105 * math.cos(u)
            y = 53 * math.sin(u)
            points.append(
                (
                    120 + x * math.cos(t) - y * math.sin(t),
                    120 + x * math.sin(t) + y * math.cos(t),
                )
            )
        pen.line(points, fill=(252, 174 + i * 3, 110 + i * 5, 255), width=4)
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))


def icon(kind, size=32):
    im = Image.new("RGBA", (128, 128))
    draw = ImageDraw.Draw(im)
    if kind == "stop":
        draw.ellipse((10, 10, 118, 118), outline=INK, width=7)
        draw.rounded_rectangle((44, 44, 84, 84), 5, fill=INK)
    elif kind == "search":
        draw.ellipse((17, 17, 88, 88), outline=INK, width=10)
        draw.line((78, 78, 110, 110), fill=INK, width=11)
    else:
        draw.rounded_rectangle((48, 22, 80, 76), 16, outline=INK, width=7)
        draw.arc((33, 32, 95, 94), 0, 180, fill=INK, width=7)
        draw.line((64, 91, 64, 108), fill=INK, width=7)
    return ImageTk.PhotoImage(im.resize((size, size), Image.Resampling.LANCZOS))


class Palette:
    def __init__(self, app, tr):
        self.app = app
        self.root = root = app.root
        self.conn = display.Display()
        self.tr = tr
        self.grid = False
        self.animation = None
        self.frame_ms = 8
        self.monitor = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
        self.resident = "--resident" in sys.argv
        root.withdraw()
        if self.resident:
            root.createfilehandler(sys.stdin.fileno(), tk.READABLE, self.key)
        root.overrideredirect(True)
        self.desktop_atoms = [
            self.conn.intern_atom(k)
            for k in ("_NET_CURRENT_DESKTOP", "_NET_DESKTOP_NAMES")
        ]
        self.desktop = self.workspace()
        self.previous_focus = None
        self.logo = emblem(24)
        self.search = icon("search", 28)
        self.stop_icon = icon("stop", 28)
        self.audio = icon("mic", 28)
        self.backdrop = self.surface = None
        self.height = 60
        self.scroll = 0
        self.menu = False
        self.render = None
        self.sheet = tk.Canvas(root, bg=BG, highlightthickness=0)
        self.content = tk.Canvas(root, bg=BG, highlightthickness=0)
        self.overflow = self.content_y = 0
        self.sheet.pack(fill="both", expand=True)
        self.sheet.bind("<Button-1>", self.click)
        root.bind("<Button-4>", lambda _: self.wheel(56))
        root.bind("<Button-5>", lambda _: self.wheel(-56))
        self.bar = bar = tk.Frame(root, bg=BG)
        self.target = self.button(bar, tr("Select window", "Выбрать окно"), app.arm)
        self.button(bar, tr("Grid", "Сетка"), self.toggle_grid)
        app.vision = self.button(bar, "Vision", app.toggle_live)
        self.button(bar, "?", self.hints)
        self.button(bar, tr("Quit Dive", "Выйти из Dive"), app.close, side="right")
        self.mic = self.sheet.create_text(
            0, 30, anchor="e", fill=ACCENT, font=("Sans", -12)
        )
        app.entry = tk.Entry(
            root,
            font=("Sans", -19),
            bg=BG,
            fg=INK,
            insertbackground=ACCENT,
            bd=0,
            highlightthickness=0,
            selectbackground="#686664",
        )
        self.input_font = Font(family="Sans", size=-19)
        self.prompt = tr("Ask Kvist anything…", "Попросите Квист о чём-нибудь…")
        self.hint = self.sheet.create_text(
            58,
            30,
            anchor="w",
            text=self.prompt,
            font=self.input_font,
            fill="#eceae7",
        )
        self.empty = True
        self.input = tk.StringVar()
        app.entry.configure(textvariable=self.input)
        self.input.trace_add("write", self.placeholder)
        app.entry.bind("<Return>", app.submit)
        # Tk entries have opaque backgrounds. Keep native editing and let
        # pointer events pass through a painted copy of the field.
        self.field = None
        if self.conn.has_extension("SHAPE"):
            self.field = tk.Canvas(app.entry, highlightthickness=0, bd=0)
            self.field.place(x=0, y=0, relwidth=1, relheight=1)
            self.field.bind("<Map>", self.pass_input)
            for sequence in (
                "<KeyRelease>",
                "<ButtonPress-1>",
                "<B1-Motion>",
                "<ButtonRelease-1>",
                "<Configure>",
                "<<Selection>>",
            ):
                app.entry.bind(sequence, self.redraw_entry, add="+")
            app.entry.configure(xscrollcommand=self.redraw_entry)
        app.canvas = tk.Canvas(root, width=400, height=245, bg=BG, highlightthickness=0)
        app.canvas.bind("<Button-1>", app.point)
        self.status_text = ""
        self.allow = tk.Button(
            root,
            bg=ACCENT,
            fg=BG,
            relief="flat",
            highlightthickness=0,
            bd=0,
            font=("Sans", -14, "bold"),
            pady=5,
            cursor="hand2",
        )
        self.deny = tk.Button(
            root,
            text=tr("Decline", "Отказать"),
            command=lambda: app.guarded(app.deny),
            bg="#484746",
            fg=INK,
            relief="flat",
            highlightthickness=0,
            bd=0,
            font=("Sans", -14),
            pady=5,
            cursor="hand2",
        )
        app.confirm = tk.Button(
            root,
            command=app.execute,
            bg=ACCENT,
            activebackground=DIM,
            fg=BG,
            relief="flat",
            highlightthickness=0,
            bd=0,
            font=("Sans", -14, "bold"),
            pady=5,
            cursor="hand2",
        )
        root.bind("<Escape>", lambda _: self.dismiss())
        root.bind("<ButtonPress-1>", self.outside, add="+")
        root.bind("<Control-Return>", lambda _: app.execute())
        root.bind("<Control-g>", lambda _: self.toggle_grid())
        root.protocol("WM_DELETE_WINDOW", app.close)
        if not self.resident:
            self.show()

    def click(self, event):
        if event.y >= 60:
            return
        if event.x < 52:
            self.menu = not self.menu
            self.layout()
        elif event.x > self.width - 52:
            if self.app.busy:
                self.app.stop()
            else:
                self.app.microphone()
        else:
            self.app.entry.focus_force()

    def wheel(self, delta):
        self.scroll = min(self.overflow, max(0, self.scroll + delta))
        self.position_text()

    def workspace(self):
        root = self.conn.screen().root
        props = [
            root.get_full_property(key, X.AnyPropertyType) for key in self.desktop_atoms
        ]
        index, names = [p.value if p else None for p in props]
        if index is None:
            return None
        # i3 renumbers desktops when an empty workspace disappears.
        labels = names.split(b"\0") if names else []
        return labels[index[0]] if index[0] < len(labels) else index[0]

    def workspace_changed(self):
        if not self.app.pointer and not self.root.winfo_viewable():
            return False
        current = self.workspace()
        changed = current != self.desktop
        self.desktop = current
        if changed and self.root.winfo_viewable():
            self.previous_focus = None
            self.hide()
            self.show()
        return changed

    def hints(self):
        if self.app.busy:
            return
        self.app.message(
            self.tr(
                "Ask Kvist in your own words. Local shortcuts include /type Hello, /scroll down and /grid. Esc stops the session.",
                "Напиши Квист своими словами. Локальные команды — /введи Привет, /вниз и /сетка. Esc завершает сеанс.",
            )
        )

    def dismiss(self):
        if self.app.window or self.app.core or self.app.ears:
            self.app.stop()
        elif self.resident:
            self.app.clear()
            self.app.entry.delete(0, "end")
            self.set_status("")
            self.hide()
        else:
            self.app.close()

    def button(self, parent, text, fn, side="left", size=13, fg=DIM, **kwargs):
        button = tk.Button(
            parent,
            text=text,
            command=fn,
            bg=BG,
            activebackground="#35322f",
            fg=fg,
            activeforeground=INK,
            font=("Sans", -size),
            bd=0,
            relief="flat",
            highlightthickness=0,
            padx=7,
            pady=2,
            cursor="hand2",
            **kwargs,
        )
        button.pack(side=side, padx=2)
        button.bind("<Enter>", lambda _: button.configure(fg=INK))
        button.bind("<Leave>", lambda _: button.configure(fg=fg))
        return button

    def set_mic(self, text):
        self.sheet.itemconfigure(self.mic, text=text)

    def pass_input(self, event):
        layer = self.conn.create_resource_object("window", event.widget.winfo_id())
        layer.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
        self.conn.flush()

    def redraw_entry(self, *_):
        if self.field and self.surface:
            self.root.after_idle(self.paint_entry)

    def paint_entry(self):
        if not self.field or not self.surface:
            return
        entry = self.app.entry
        field = self.field
        field.delete("all")
        field.create_image(-52, -15, image=self.surface, anchor="nw")
        first = entry.index("@0")
        last = entry.index(f"@{entry.winfo_width()}") + 1
        value = entry.get()[first:last]

        def offset(index):
            count = max(0, entry.index(index) - first)
            return self.input_font.measure(value[:count])

        if entry.selection_present():
            field.create_rectangle(
                offset("sel.first"),
                2,
                offset("sel.last"),
                28,
                fill="#696f80",
                outline="",
            )
        field.create_text(0, 15, anchor="w", text=value, font=self.input_font, fill=INK)
        cursor = offset("insert")
        field.create_line(cursor, 4, cursor, 26, width=2, fill=INK)

    def placeholder(self, *_):
        self.redraw_entry()
        empty = not self.input.get()
        if empty != self.empty:
            self.empty = empty
            if self.surface:
                self.place_entry()

    def prompt_text(self):
        if self.app.question or not self.app.busy:
            return self.prompt
        value = self.app.activity.goal or self.app.draft or self.prompt
        value = " ".join(value[:160].split())
        if self.input_font.measure(value) <= self.width - 134:
            return value
        while value and self.input_font.measure(value + "…") > self.width - 134:
            value = value[:-1]
        return value + "…"

    def place_entry(self):
        self.sheet.itemconfigure(self.hint, text=self.prompt_text())
        self.sheet.itemconfigure(self.hint, state="normal" if self.empty else "hidden")
        self.app.entry.place(
            x=52,
            y=30,
            anchor="w",
            width=2 if self.empty else self.width - 124,
            height=30,
        )

    def key(self, fd, _mask):
        if not os.read(fd, 1):
            self.app.close()
            return
        if not self.root.winfo_viewable():
            self.show()

    def outside(self, event):
        if not self.app.overlay:
            return
        pill = self.app.overlay.windows[-1]
        px = event.x_root - pill.winfo_rootx()
        py = event.y_root - pill.winfo_rooty()
        if 0 <= py < pill.winfo_height() and 0 <= px < pill.winfo_width():
            if px >= 100:
                self.app.stop()

    def hide(self):
        if self.render:
            self.root.after_cancel(self.render)
            self.render = None
        if self.animation:
            self.root.after_cancel(self.animation)
            self.animation = None
        self.root.attributes("-alpha", 1)
        self.root.grab_release()
        if self.previous_focus is not None and self.root.winfo_viewable():
            handler = error.CatchError(error.BadWindow, error.BadMatch)
            self.conn.set_input_focus(
                self.previous_focus,
                X.RevertToPointerRoot,
                X.CurrentTime,
                onerror=handler,
            )
            self.conn.sync()
            self.previous_focus = None
        self.menu = False
        self.backdrop = self.surface = None
        self.root.withdraw()
        self.root.update_idletasks()

    def toggle(self):
        self.show()

    def toggle_grid(self):
        if self.app.busy:
            return
        if self.grid:
            self.grid = False
            self.layout()
        else:
            self.app.guarded(self.app.command, "grid")

    def frame_interval(self, monitor):
        try:
            resources = self.conn.screen().root.xrandr_get_screen_resources_current()
            for crtc in resources.crtcs:
                active = self.conn.xrandr_get_crtc_info(
                    crtc, resources.config_timestamp
                )
                if (active.x, active.y) != (monitor.x, monitor.y):
                    continue
                mode = next((m for m in resources.modes if m.id == active.mode), None)
                if mode and mode.dot_clock:
                    return max(
                        1, round(1000 * mode.h_total * mode.v_total / mode.dot_clock)
                    )
        except error.XError:
            return 8
        return 8

    def current_monitor(self):
        screen = self.conn.screen().root
        point = screen.query_pointer()
        if self.conn.has_extension("RANDR"):
            try:
                monitors = screen.xrandr_get_monitors().monitors
            except error.XError:
                monitors = []
            for m in monitors:
                w, h = m.width_in_pixels, m.height_in_pixels
                if m.x <= point.root_x < m.x + w and m.y <= point.root_y < m.y + h:
                    self.frame_ms = self.frame_interval(m)
                    return m.x, m.y, w, h
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def show(self):
        opening = not self.root.winfo_viewable()
        if opening:
            self.previous_focus = self.conn.get_input_focus().focus
            self.desktop = self.workspace()
            self.monitor = self.current_monitor()
            self.frost()
            self.root.attributes("-alpha", 0.4)
        self.layout()
        self.root.deiconify()
        self.root.lift()
        self.root.update_idletasks()
        if self.app.overlay:
            self.app.overlay.windows[-1].lift()
        self.app.entry.focus_force()
        if opening:
            self.animate(monotonic(), self.height, True)
        self.lock()

    def lock(self):
        if not self.root.winfo_viewable() or self.root.grab_current() is self.root:
            return
        try:
            self.root.grab_set_global()
        except tk.TclError:
            # The passive shortcut grab is still held until Space is released.
            self.root.after(20, self.lock)

    def frost(self):
        # Cache only a blurred strip locally. Never feed the desktop to Vision.
        mx, my, mw, mh = self.monitor
        self.width = w = min(640, mw - 24)
        self.x = mx + (mw - w) // 2
        size = (w, mh)
        base = Image.new("RGB", size, "#302f2e")
        self.backdrop = base
        try:
            raw = self.conn.screen().root.get_image(
                self.x, my, w, mh, X.ZPixmap, 0xFFFFFFFF
            )
            if raw.depth in (24, 32) and len(raw.data) == w * mh * 4:
                image = Image.frombytes("RGB", size, raw.data, "raw", "BGRX")
                self.backdrop = frosted(image)
        except error.BadMatch:
            self.backdrop = base
        if not self.field:
            color = self.backdrop.resize((1, 1)).getpixel((0, 0))
            self.app.entry.configure(bg="#%02x%02x%02x" % color)

    def animate(self, start, initial, opening=False):
        t = min(1, (monotonic() - start) / 0.15)
        ease = (1 - t) ** 3
        h = round(self.goal + (initial - self.goal) * ease)
        if self.height != h:
            self.resize(h)
        if opening:
            self.root.attributes("-alpha", 1 - 0.6 * ease)
        self.animation = (
            self.root.after(self.frame_ms, self.animate, start, initial, opening)
            if t < 1
            else None
        )

    def resize(self, h):
        self.height = h
        _, my, _, mh = self.monitor
        y = min((mh - 60) // 2, mh - h - 12)
        w = self.width
        self.root.geometry(f"{w}x{h}+{self.x}+{my + y}")
        radius = 30 if h == 60 else 23
        img = self.backdrop.crop((0, y, w, y + h))
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rounded_rectangle(
            (0, 0, w - 1, h - 1), radius, outline=(255, 255, 255, 95)
        )
        if h > 60:
            draw.line((19, 59, w - 19, 59), fill=(255, 255, 255, 47))
        self.surface = ImageTk.PhotoImage(img)
        self.paint_entry()
        self.content.delete("glass")
        self.content.create_image(
            -5, -self.content_y, image=self.surface, anchor="nw", tags="glass"
        )
        self.content.tag_lower("glass")
        self.sheet.delete("glass")
        self.sheet.create_image(0, 0, image=self.surface, anchor="nw", tags="glass")
        self.sheet.tag_lower("glass")
        rounded(self.conn, self.root, radius, (w, h))

    def set_status(self, text):
        self.status_text = text
        if not self.app.busy:
            self.menu = False

    def schedule(self):
        if self.render is None:
            self.render = self.root.after_idle(self.flush)

    def flush(self):
        self.render = None
        if self.root.winfo_viewable():
            self.layout()
        elif not self.app.typing:
            self.show()

    def decision(self):
        app = self.app
        if app.requesting_live:
            return self.tr("Enable Vision", "Включить Vision"), app.allow_live
        if app.draft and not app.busy:
            return self.tr("Send to Kvist", "Отправить в Kvist"), lambda: app.guarded(
                app.connect
            )
        if not app.question:
            return None
        if app.question.get("purpose") == "dive":
            if not app.pending and not app.typing:
                return self.tr("Share frame", "Передать кадр"), lambda: app.guarded(
                    app.share_frame
                )
        elif app.question["kind"] == "confirm":
            return self.tr("Allow", "Разрешить"), lambda: app.guarded(app.respond, True)
        return None

    def lines(self):
        app = self.app
        if not (
            app.question or app.pending or app.draft or self.grid or app.requesting_live
        ):
            for row in app.activity.rows:
                if row.kind == "thought":
                    label = self.tr("Reasoning", "Рассуждения")
                    if row.duration is not None:
                        label += self.tr(
                            f" · {row.duration:.1f} s", f" · {row.duration:.1f} с"
                        )
                    yield label, 13, INK
                    if row.text:
                        yield row.text, 14, DIM
                else:
                    mark = {"step": "…", "done": "✓", "failed": "×"}[row.kind]
                    yield (
                        f"{mark}   {row.text}",
                        14,
                        INK if row.kind != "failed" else "#ffd0bf",
                    )
        if app.description:
            yield app.description, 14, DIM
        if self.status_text:
            yield self.status_text, 16, INK

    def position_text(self):
        bounds = self.content.bbox("content")
        if bounds:
            self.content.move(
                "content", 0, 10 - bounds[1] + self.scroll - self.overflow
            )

    def place_header(self):
        app = self.app
        w = self.width
        self.place_entry()
        self.sheet.coords(self.mic, w - 55, 30)
        self.sheet.delete("icons")
        self.sheet.create_image(29, 30, image=self.search, tags="icons")
        self.sheet.create_image(
            w - 30, 30, image=self.stop_icon if app.busy else self.audio, tags="icons"
        )
        self.target.configure(
            text=self.tr("Change window", "Сменить окно")
            if app.window
            else self.tr("Select window", "Выбрать окно")
        )
        for widget in (self.bar, app.canvas, app.confirm, self.allow, self.deny):
            widget.place_forget()
        y = 60
        for widget, visible in (
            (self.bar, self.menu),
            (app.canvas, self.grid and app.window),
        ):
            if visible:
                widget.place(x=w // 2, y=y + 6, anchor="n")
                y += widget.winfo_reqheight() + 8
        return y

    def actions(self):
        app = self.app
        decision = self.decision()
        buttons = []
        if decision:
            self.allow.configure(text=decision[0], command=decision[1])
            buttons.append(self.allow)
        if app.pending:
            buttons.append(app.confirm)
        if app.question and (
            app.question["kind"] == "confirm" or app.question.get("purpose") == "dive"
        ):
            buttons.append(self.deny)
        return buttons

    def place_content(self, y, space):
        w = self.width
        self.content.delete("content")
        bottom = 0
        for text, size, color in self.lines():
            item = self.content.create_text(
                18,
                bottom + 10,
                text=text,
                font=("Sans", -size),
                fill=color,
                width=w - 46,
                anchor="nw",
                tags="content",
            )
            bottom = self.content.bbox(item)[3]
        limit = max(32, min(420, self.monitor[3] - y - space - 48))
        length = bottom
        previous = self.overflow
        self.overflow = max(0, length - limit)
        if self.scroll and self.content_y == y:
            self.scroll = max(0, self.scroll + self.overflow - previous)
        self.scroll = min(self.scroll, self.overflow)
        self.position_text()
        self.content_y = y
        if length:
            self.content.place(x=5, y=y, width=w - 10, height=min(length, limit))
        else:
            self.content.place_forget()
        return y + min(length, limit)

    def layout(self):
        if self.backdrop is None:
            return
        y = self.place_header()
        buttons = self.actions()
        space = 46 if buttons else 0
        y = self.place_content(y, space)
        for i, button in enumerate(buttons):
            width = (self.width - 44) // len(buttons)
            button.place(x=22 + i * width, y=y + 12, width=width - 4, height=34)
        goal = y + space + (18 if y > 60 else 0)
        if self.surface and self.goal == goal:
            return
        self.goal = goal
        if self.animation:
            self.root.after_cancel(self.animation)
            self.animation = None
        if self.surface:
            self.root.attributes("-alpha", 1)
            self.animate(monotonic(), self.height)
        else:
            self.resize(goal)

    def close(self):
        self.hide()
        if self.resident:
            self.root.deletefilehandler(sys.stdin.fileno())
        self.conn.close()
