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
    window = conn.create_resource_object("window", widget.winfo_id())
    if widget is widget.winfo_toplevel():
        window = window.query_tree().parent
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
        self.header = 60
        self.thought_timer = None
        self.tail = None
        self.edit_timer = None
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
        self.input_font = Font(family="Sans", size=-19)
        self.line = self.input_font.metrics("linespace")
        self.thought_font = Font(family="Sans", size=-14)
        self.thought_line = self.thought_font.metrics("linespace")
        self.thought = tk.Canvas(root, highlightthickness=0, bg=BG)
        app.entry = tk.Text(
            root,
            font=self.input_font,
            wrap="word",
            height=1,
            padx=0,
            pady=0,
            undo=True,
            autoseparators=True,
            bg=BG,
            fg=INK,
            insertbackground=INK,
            bd=0,
            highlightthickness=0,
            selectbackground="#686664",
        )
        self.prompt = tr("Ask Kvist anything…", "Попросите Квист о чём-нибудь…")
        app.entry.bind("<<Modified>>", self.edited)
        app.entry.bind("<Return>", self.send)
        app.entry.bind("<Shift-Return>", lambda _: None)
        app.entry.bind("<Control-Return>", lambda _: (app.execute(), "break")[1])
        app.entry.bind("<Tab>", lambda _: "break")
        for number, amount in ((4, -2), (5, 2)):
            app.entry.bind(
                f"<Button-{number}>", lambda _, n=amount: self.scroll_entry(n)
            )
        # Tk entries have opaque backgrounds. Keep native editing and let
        # pointer events pass through a painted copy of the field.
        self.paint_timer = None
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
            app.entry.configure(yscrollcommand=self.redraw_entry)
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
        for button in (self.allow, self.deny, app.confirm):
            button.configure(activebackground="#cdcac6", activeforeground=BG)
            button.bind("<Map>", lambda event: rounded(self.conn, event.widget, 14))
        root.bind("<Mod4-space>", self.fold)
        root.bind("<Control-comma>", self.toggle_menu)
        root.bind("<Button-3>", self.toggle_menu)
        root.bind("<Control-g>", lambda _: self.toggle_grid())
        root.protocol("WM_DELETE_WINDOW", app.close)
        if not self.resident:
            self.show()

    def toggle_menu(self, event):
        self.menu = not self.menu
        self.layout()
        return "break"

    def click(self, event):
        if event.y >= self.header:
            return
        if event.x <= self.width - 52:
            self.app.entry.focus_force()
        elif self.app.busy:
            self.app.stop()
        else:
            self.app.microphone()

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
            self.app.entry.delete("1.0", "end")
            self.app.entry.edit_reset()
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
        if self.field and self.surface and not self.paint_timer:
            self.paint_timer = self.root.after_idle(self.paint_entry)

    def send(self, event):
        self.app.submit(event)
        return "break"

    def scroll_entry(self, lines):
        entry = self.app.entry
        if entry.yview() != (0.0, 1.0):
            entry.yview_scroll(lines, "units")
            return "break"

    def edited(self, event):
        entry = self.app.entry
        if not entry.edit_modified():
            return
        entry.edit_modified(False)
        if self.surface and not self.edit_timer:
            self.edit_timer = self.root.after_idle(self.reflow)

    def reflow(self):
        self.edit_timer = None
        if not self.surface:
            return
        entry = self.app.entry
        entry.see("insert")
        self.layout()
        self.paint_entry()

    def paint_entry(self):
        if self.paint_timer:
            self.root.after_cancel(self.paint_timer)
            self.paint_timer = None
        if not self.field or not self.surface:
            return
        entry = self.app.entry
        field = self.field
        field.delete("all")
        field.create_image(-22, -self.top, image=self.surface, anchor="nw")
        if entry.compare("end-1c", "==", "1.0"):
            field.create_text(
                6,
                self.line // 2,
                text=self.prompt,
                anchor="w",
                font=self.input_font,
                fill="#e6e4e2",
            )
        index = entry.index("@0,0")
        selection = entry.tag_ranges("sel")
        for _ in range(7):
            info = entry.dlineinfo(index)
            if not info:
                break
            x, y, _, height, _ = info
            end = entry.index(index + " display lineend")
            if (
                selection
                and entry.compare(selection[0], "<", end)
                and entry.compare(selection[1], ">", index)
            ):
                left = 0
                if entry.compare(selection[0], ">", index):
                    left = entry.bbox(selection[0])[0]
                right = (
                    entry.winfo_width()
                    if entry.compare(selection[1], ">=", end)
                    else entry.bbox(selection[1])[0]
                )
                field.create_rectangle(
                    left, y, right, y + height, fill="#636b7f", outline=""
                )
            field.create_text(
                x,
                y + height // 2,
                anchor="w",
                text=entry.get(index, end),
                font=self.input_font,
                fill=INK,
            )
            index = entry.index(index + " +1 display lines")
            if entry.compare(index, ">=", "end"):
                break
        cursor = entry.bbox("insert")
        if cursor:
            x, y, _, height = cursor
            field.create_line(x + 1, y + 1, x + 1, y + height - 1, width=2, fill=INK)
        first, last = entry.yview()
        if last - first < 0.999:
            h = entry.winfo_height()
            x = entry.winfo_width() - 2
            field.create_line(x, first * h, x, last * h, width=2, fill=DIM)

    def place_entry(self):
        entry = self.app.entry
        count = entry.count("1.0", "end-1c", "displaylines")
        rows = min(6, 1 + (count[0] if count else 0))
        self.header = 60 + self.line * (rows - 1)
        self.top = (60 - self.line) // 2
        entry.place(x=22, y=self.top, width=self.width - 92, height=rows * self.line)
        self.redraw_entry()

    def key(self, fd, _mask):
        if not os.read(fd, 1):
            self.app.close()
            return
        if not self.root.winfo_viewable():
            self.show()

    def fold(self, event):
        if self.app.overlay and not self.app.question:
            self.hide()
        return "break"

    def hide(self):
        if self.render:
            self.root.after_cancel(self.render)
            self.render = None
        if self.animation:
            self.root.after_cancel(self.animation)
            self.animation = None
        if self.thought_timer:
            self.root.after_cancel(self.thought_timer)
            self.thought_timer = None
        self.tail = None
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
        if self.app.overlay:
            self.app.overlay.windows[-1].deiconify()
            self.app.overlay.windows[-1].lift()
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
            self.app.overlay.windows[-1].withdraw()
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
        if h > self.header:
            draw.line(
                (19, self.header - 1, w - 19, self.header - 1), fill=(255, 255, 255, 47)
            )
        self.surface = ImageTk.PhotoImage(img)
        self.paint_entry()
        self.paint_thought_bg()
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
        elif not self.app.typing and not self.app.overlay:
            self.show()

    def decision(self):
        app = self.app
        if app.requesting_live:
            return self.tr("Enable Vision", "Включить Vision"), app.allow_live
        if app.question and app.question["kind"] == "confirm":
            return self.tr("Allow", "Разрешить"), lambda: app.guarded(app.respond, True)
        return None

    def step_label(self, text):
        name = text.split()[-1] if text.strip() else ""
        return {
            "dive.observe": self.tr("Inspecting the window", "Просмотр окна"),
            "dive.interact": self.tr("Window input", "Действие в окне"),
            "dive.windows": self.tr("Checking open windows", "Поиск окна"),
            "dive.focus": self.tr("Switching windows", "Переключение окна"),
        }.get(name, text)

    def lines(self):
        app = self.app
        if not (
            app.question or app.pending or app.draft or self.grid or app.requesting_live
        ):
            for row in app.activity.rows:
                if row.kind != "thought":
                    mark = {"step": "…", "done": "✓", "failed": "×"}[row.kind]
                    yield (
                        f"{mark}   {self.step_label(row.text)}",
                        14,
                        INK if row.kind != "failed" else "#ffd0bf",
                    )
        if app.question and app.question["kind"] == "confirm":
            title, _, body = self.status_text.partition("\n")
            yield title, 18, INK
            if body:
                yield body, 15, "#eceae8"
            return
        if app.description:
            yield app.description, 14, DIM
        if self.status_text and not (
            self.tail and self.status_text == self.tr("Thinking…", "Думаю…")
        ):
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
        y = self.header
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
        if app.question and app.question["kind"] == "confirm":
            buttons.append(self.deny)
        return buttons

    def paint_thought_bg(self):
        if self.surface and self.tail:
            self.thought.delete("glass")
            self.thought.create_image(
                -22, -self.thought_y, image=self.surface, anchor="nw", tags="glass"
            )
            self.thought.tag_lower("glass")

    def roll(self, start):
        t = min(1, (monotonic() - start) / 0.13)
        self.roll_offset = offset = round(self.thought_line * (1 - t) ** 3)
        self.thought.coords("text", 0, self.thought_base + offset)
        self.thought_timer = (
            self.root.after(self.frame_ms, self.roll, start) if t < 1 else None
        )

    def place_thought(self, y):
        app = self.app
        row = next(
            (r for r in reversed(app.activity.rows) if r.kind == "thought" and r.text),
            None,
        )
        if (
            not row
            or not row.text
            or app.question
            or app.pending
            or self.grid
            or app.requesting_live
        ):
            self.thought.place_forget()
            self.tail = None
            return y
        self.thought_y = y + 12
        n = self.thought_line
        height = 6 * n
        self.thought.place(x=22, y=self.thought_y, width=self.width - 44, height=height)
        prev = self.tail
        self.tail = (row.text, self.width, y)
        if prev == self.tail:
            return self.thought_y + height
        self.paint_thought_bg()
        c = self.thought
        c.delete("text")
        c.create_text(
            0,
            0,
            text=row.text,
            width=self.width - 48,
            anchor="nw",
            font=self.thought_font,
            fill="#d0cecc",
            tags="text",
        )
        # Tk wraps the text itself. Clip to six actual display lines.
        line = self.thought_font.metrics("linespace")
        count = round((c.bbox("text")[3] - 1) / line)
        self.thought_base = -max(0, count - 6) * line
        if prev and self.thought_base < self.old_base:
            if self.thought_timer:
                self.root.after_cancel(self.thought_timer)
            self.roll(monotonic())
        elif not self.thought_timer:
            c.coords("text", 0, self.thought_base)
        else:
            c.coords("text", 0, self.thought_base + self.roll_offset)
        self.old_base = self.thought_base
        return self.thought_y + height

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
        y = self.place_thought(y)
        y = self.place_content(y, space)
        for i, button in enumerate(buttons):
            width = min(195, (self.width - 44) // len(buttons))
            button.place(
                x=self.width - 20 - (i + 1) * width,
                y=y + 12,
                width=width - 7,
                height=34,
            )
        goal = y + space + (18 if y > self.header else 0)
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
