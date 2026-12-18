# -*- coding: utf-8 -*-
"""A floating command bar and X11 shortcuts independent of i3's layout."""

from __future__ import annotations

import math
from time import monotonic
import tkinter as tk
import os
import sys

from PIL import Image, ImageTk, ImageDraw
from Xlib import X, display, error
from Xlib.ext import shape

BG = "#1b1a19"
INK = "#faf7f1"
DIM = "#bdb8b1"
ACCENT = "#f2ede4"


def rounded(conn, widget, radius):
    if not conn.has_extension("SHAPE"):
        return
    widget.update_idletasks()
    window = (
        conn.create_resource_object("window", widget.winfo_id()).query_tree().parent
    )
    w, h = widget.winfo_width(), widget.winfo_height()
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
    scale = 4
    im = Image.new("RGBA", (size * scale, size * scale))
    draw = ImageDraw.Draw(im)
    if kind == "send":
        draw.ellipse((0, 0, 127, 127), fill=ACCENT)
        draw.line((64, 96, 64, 33), fill=BG, width=9)
        draw.line((35, 63, 64, 34, 93, 63), fill=BG, width=9, joint="curve")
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
        root.configure(bg="#57534e", padx=1, pady=1)
        body = tk.Frame(root, bg=BG, padx=22, pady=16)
        body.pack(fill="both", expand=True)
        header = tk.Frame(body, bg=BG)
        header.pack(fill="x")
        tk.Label(header, text="Kvist", fg=INK, bg=BG, font=("Sans", -16, "bold")).pack(
            side="left"
        )
        self.button(header, "×", app.close, side="right", size=19)
        self.short = tk.Label(header, bg=BG, fg=DIM, font=("Sans", -13))
        self.short.pack(side="right")
        self.previous_focus = None
        self.logo = emblem(24)
        self.hero = emblem(64)
        self.hero_label = tk.Label(body, image=self.hero, bg=BG, bd=0, cursor="hand2")
        self.hero_label.bind("<Button-1>", lambda _: app.microphone())
        self.line = line = tk.Frame(body, bg=BG)
        line.pack(fill="x", pady=(8, 0))
        self.send = icon("send")
        self.audio = icon("mic")
        self.button(line, "", lambda: app.submit(None), image=self.send, side="right")
        self.button(line, "", app.microphone, image=self.audio, side="right")
        app.mic = tk.Label(line, text="", fg=ACCENT, bg=BG, font=("Sans", -12))
        app.mic.pack(side="right")
        app.entry = tk.Entry(
            line,
            font=("Sans", -19),
            bg=BG,
            fg=INK,
            insertbackground=ACCENT,
            bd=0,
            highlightthickness=0,
            selectbackground="#695442",
        )
        app.entry.pack(fill="x", expand=True, side="left", ipady=6)
        self.hint = tk.Label(
            app.entry,
            text=tr("Type or ask Kvist…", "Напиши или спроси Квист…"),
            font=("Sans", -18),
            fg="#a39e97",
            bg=BG,
            cursor="xterm",
            bd=0,
        )
        self.hint.bind("<Button-1>", lambda _: app.entry.focus_force())
        self.input = tk.StringVar()
        app.entry.configure(textvariable=self.input)
        self.input.trace_add("write", self.placeholder)
        self.placeholder()
        app.entry.bind("<Return>", app.submit)
        tk.Frame(body, height=1, bg="#373532").pack(fill="x", pady=(10, 7))
        bar = tk.Frame(body, bg=BG)
        bar.pack(fill="x")
        self.target = self.button(
            bar, tr("Select window", "Выбрать окно"), app.arm, fg=ACCENT
        )
        self.button(bar, tr("Grid", "Сетка"), self.toggle_grid)
        app.vision = self.button(bar, "Vision", app.toggle_live)
        self.button(bar, "?", self.hints, side="right", size=16)
        self.extra = tk.Frame(body, bg=BG)
        self.extra.pack(fill="x")
        app.canvas = tk.Canvas(
            self.extra, width=400, height=245, bg=BG, highlightthickness=0
        )
        app.canvas.bind("<Button-1>", app.point)
        app.description = tk.Label(
            self.extra,
            bg=BG,
            fg=ACCENT,
            font=("Sans", -14),
            wraplength=420,
            justify="left",
        )
        self.status_text = ""
        app.status = tk.Text(
            self.extra,
            bg=BG,
            fg=INK,
            font=("Sans", -14),
            wrap="word",
            width=1,
            bd=0,
            highlightthickness=0,
            state="disabled",
            height=2,
            selectbackground="#695442",
        )
        self.allow = tk.Button(
            self.extra,
            bg=ACCENT,
            fg=BG,
            relief="flat",
            bd=0,
            font=("Sans", -14, "bold"),
            pady=5,
            cursor="hand2",
        )
        self.deny = tk.Button(
            self.extra,
            text=tr("Decline", "Отказать"),
            command=lambda: app.guarded(app.deny),
            bg="#45332e",
            fg=INK,
            relief="flat",
            bd=0,
            font=("Sans", -14),
            pady=5,
            cursor="hand2",
        )
        app.confirm = tk.Button(
            self.extra,
            command=app.execute,
            bg=ACCENT,
            activebackground="#aceaff",
            fg=BG,
            relief="flat",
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

    def placeholder(self, *_):
        if self.input.get():
            self.hint.place_forget()
        else:
            self.hint.place(x=3, rely=0.5, anchor="w")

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
            self.monitor = self.current_monitor()
            self.root.attributes("-alpha", 0.4)
        self.layout()
        self.root.deiconify()
        self.root.lift()
        self.root.update_idletasks()
        if self.app.overlay:
            self.app.overlay.windows[-1].lift()
        self.app.entry.focus_force()
        if opening:
            self.animate(monotonic())
        self.lock()

    def lock(self):
        if not self.root.winfo_viewable() or self.root.grab_current() is self.root:
            return
        try:
            self.root.grab_set_global()
        except tk.TclError:
            # The passive shortcut grab is still held until Space is released.
            self.root.after(20, self.lock)

    def animate(self, start):
        t = min(1, (monotonic() - start) / 0.15)
        x, y = self.origin
        self.root.geometry(f"+{x}+{y + round(12 * (1 - t) ** 3)}")
        self.root.attributes("-alpha", 1 - 0.6 * (1 - t) ** 3)
        self.animation = (
            self.root.after(self.frame_ms, self.animate, start) if t < 1 else None
        )

    def set_status(self, text):
        self.status_text = text
        box = self.app.status
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        rows = sum(1 + len(line) // 44 for line in text.splitlines())
        available = 3 if self.grid else 8
        box.configure(state="disabled", height=min(available, max(2, rows + 1)))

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

    def layout(self):
        app = self.app
        decision = self.decision()
        if decision:
            self.allow.configure(text=decision[0], command=decision[1])
        compact = bool(self.grid or self.status_text or app.description["text"])
        self.hero_label.pack_forget()
        if not compact:
            self.hero_label.pack(before=self.line, pady=(9, 17))
        for widget, visible in [
            (app.canvas, self.grid and app.window),
            (app.description, app.description["text"]),
            (app.status, self.status_text),
            (app.confirm, app.pending),
            (self.allow, decision),
            (
                self.deny,
                app.question
                and (
                    app.question["kind"] == "confirm"
                    or app.question.get("purpose") == "dive"
                ),
            ),
        ]:
            widget.pack_forget()
            if visible:
                widget.pack(pady=(8, 0), fill="none" if widget is app.canvas else "x")
        self.target.configure(
            text=self.tr("Change window", "Сменить окно")
            if app.window
            else self.tr("Select window", "Выбрать окно")
        )
        self.short.configure(
            text=self.tr("Esc to stop", "Esc для остановки")
            if app.window
            else ("Super + Space" if self.resident else "Dive")
        )
        r = self.root
        r.update_idletasks()
        mx, my, mw, mh = self.monitor
        w = min(480, mw - 24)
        h = r.winfo_reqheight() if compact else round(w * 9 / 16)
        x, y = (
            mx + (mw - w) // 2,
            my + max(0, (mh - h) // 2),
        )
        self.origin = (x, y)
        r.geometry(f"{w}x{h}+{x}+{y}")
        rounded(self.conn, r, 19)

    def close(self):
        self.hide()
        if self.resident:
            self.root.deletefilehandler(sys.stdin.fileno())
        self.conn.close()
