# -*- coding: utf-8 -*-
"""View state for the native Dive surface. Only the controller can approve actions."""

from __future__ import annotations

import base64
import io
import json

from dive_cursor import Sprite
from Xlib import X, display, error

# What the controller has told before a live session says anything.
UNTOLD = dict(phase="off", level=0, heard="", hearing="", task="", note="", ask=None)


class Palette:
    # The live session: the surface is only a pill that never grabs input.
    session = False
    # Super+Space inside it: the person writes instead of speaking.
    typing = False
    # The id of the question already answered: one question, one answer.
    answered = None

    def __init__(self, app, tr, resident):
        self.app = app
        self.tr = tr
        self.conn = display.Display()
        self.sprite = Sprite(self.conn)
        self.resident = resident
        self.visible = not resident
        self.grid = False
        self.mic = self.status_text = self.indicator = ""
        self.frame_ms = 8
        self.desktop_atoms = [
            self.conn.intern_atom(k)
            for k in ("_NET_CURRENT_DESKTOP", "_NET_DESKTOP_NAMES")
        ]
        self.desktop = self.workspace()
        self.revision = self.reset = self.ticket = 0
        self.render = self.deferred = self.preview = self.sent = None
        self.told = dict(UNTOLD)
        self.note_id = 0
        self.schedule()

    def workspace(self):
        root = self.conn.screen().root
        props = [
            root.get_full_property(key, X.AnyPropertyType) for key in self.desktop_atoms
        ]
        index, names = [p.value if p else None for p in props]
        if not index:
            return None
        # i3 renumbers desktops when an empty workspace disappears.
        labels = names.split(b"\0") if names else []
        return labels[index[0]] if index[0] < len(labels) else index[0]

    def workspace_changed(self):
        if self.mode() == "hidden":
            return False
        current = self.workspace()
        if current == self.desktop:
            return False
        self.desktop = current
        self.revision += 1
        self.schedule()
        return True

    def update_rate(self):
        if not self.conn.has_extension("RANDR"):
            return
        screen = self.conn.screen().root
        point = screen.query_pointer()
        try:
            resources = screen.xrandr_get_screen_resources_current()
            for crtc in resources.crtcs:
                m = self.conn.xrandr_get_crtc_info(crtc, resources.config_timestamp)
                if not (
                    0 <= point.root_x - m.x < m.width
                    and 0 <= point.root_y - m.y < m.height
                ):
                    continue
                mode = next((i for i in resources.modes if i.id == m.mode), None)
                if mode and mode.dot_clock:
                    self.frame_ms = max(
                        1, round(1000 * mode.h_total * mode.v_total / mode.dot_clock)
                    )
                return
        except error.XError:
            self.frame_ms = 8

    def tell(self, **fields):
        """Remember what the controller says; fields it leaves out stay."""
        unknown = fields.keys() - self.told.keys()
        if unknown:
            raise TypeError(f"Unknown Dive state fields: {sorted(unknown)}")
        if "level" in fields:
            # This order also turns NaN, which JSON would carry to the panel, to 0.
            fields["level"] = min(1.0, max(0.0, fields["level"]))
        if "ask" in fields and (fields["ask"] or {}).get("id") != self.answered:
            self.answered = None
        self.told.update(fields)
        # The same answer told again is a new answer to show.
        if fields.get("note"):
            self.note_id += 1
        self.schedule()

    def live(self, on):
        self.session = bool(on)
        self.typing = False
        if not on:
            # The next session starts with nothing of this one's.
            self.told = dict(UNTOLD)
            self.answered = None
        self.schedule()

    def show(self):
        self.visible = True
        self.schedule()

    def hide(self):
        self.visible = False
        self.schedule()

    def clear_input(self):
        self.reset += 1
        self.schedule()

    def set_mic(self, text):
        self.mic = text
        self.schedule()

    def set_status(self, text):
        self.status_text = text
        self.schedule()

    def set_preview(self, frame):
        image = frame.copy()
        image.thumbnail((440, 220))
        stream = io.BytesIO()
        image.save(stream, "PNG")
        self.preview = base64.b64encode(stream.getvalue()).decode()
        self.schedule()

    def schedule(self):
        if self.render is None:
            self.render = self.app.loop.call_soon(self.flush)

    def after_release(self, fn):
        # Wait for GTK to flush its seat ungrab before XTEST can send a key.
        self.ticket += 1
        self.deferred = fn
        self.hide()

    def step_label(self, text):
        name = text.split()[-1] if text.strip() else ""
        return {
            "dive.observe": self.tr("Inspecting window", "Смотрю окно"),
            "dive.interact": self.tr("Working in window", "Работаю в окне"),
            "dive.windows": self.tr("Finding window", "Ищу окно"),
            "dive.focus": self.tr("Switching windows", "Переключаю окно"),
        }.get(name, text)

    def mode(self):
        a = self.app
        if self.session:
            return "entry" if self.typing else "pill"
        if not self.visible:
            return "pill" if a.pointer or a.busy else "hidden"
        if a.question and a.question.get("purpose") != "dive":
            return "confirm" if a.question["kind"] == "confirm" else "question"
        if a.pending:
            return "review"
        if a.requesting_live:
            return "vision"
        if a.busy:
            return "busy"
        return "entry"

    def state(self):
        a = self.app
        mode = self.mode()
        history = mode in ("busy", "entry") and not self.grid
        rows = a.activity.rows if history else ()
        thought = a.activity.tail() if mode == "busy" else ""
        steps = [[r.kind, self.step_label(r.text)] for r in rows if r.kind != "thought"]
        title = self.indicator or "Kvist"
        body = self.status_text
        if mode == "busy":
            title = (
                self.tr("Starting Kvist", "Запускаю Kvist")
                if a.draft
                else self.tr("Thinking", "Думаю")
            )
            if steps or a.reply:
                title = self.tr("Thinking", "Думаю") if thought else "Kvist"
            body = a.reply
        elif mode in ("confirm", "question"):
            title, _, body = body.partition("\n")
        elif mode == "review":
            title = self.tr("Confirm within 15 seconds", "Подтверди за 15 секунд")
        elif mode == "vision":
            title = self.tr("Enable Vision?", "Включить Vision?")
        elif mode == "pill":
            body = ""
        return dict(
            mode=mode,
            title=title,
            body=body,
            thought=thought if a.busy else "",
            steps=steps,
            busy=a.busy,
            mic=self.mic,
            description=a.description,
            live=bool(a.live),
            pinned=bool(a.window),
            ru=self.tr(False, True),
            reset=self.reset,
            desktop=self.revision,
            release=self.ticket if self.deferred else 0,
            grid=self.preview if self.grid and a.window else None,
            mark=a.mark if self.grid else None,
            generation=a.generation,
            request=str(a.question["request_id"]) if a.question else "",
            session=self.session,
            note_id=self.note_id,
            **self.told,
        )

    def flush(self):
        self.render = None
        line = json.dumps(self.state(), ensure_ascii=False)
        if line != self.sent:
            self.sent = line
            print(line, flush=True)

    def event(self, event):
        a = self.app
        op = event["op"]
        if op == "released":
            if self.deferred and event["ticket"] == self.ticket:
                fn, self.deferred = self.deferred, None
                a.guarded(fn)
            return
        if op == "stop":
            return a.stop()
        if op == "quit":
            return a.close()
        if op == "answer":
            # Consent is this click on the question that is on screen now.
            ask = self.told["ask"]
            if (
                self.session
                and ask
                and event.get("id") == ask["id"] != self.answered
            ):
                self.answered = ask["id"]
                a.on_answer(ask["id"], event.get("yes") is True)
            return
        if self.session:
            return self.write(op, event)
        if op == "open" and not self.deferred:
            return self.show()
        if op == "fold" and a.pointer and not a.question and not a.pending:
            return self.hide()
        if not self.visible or event.get("generation") != a.generation:
            return
        if event.get("request") != (
            str(a.question["request_id"]) if a.question else ""
        ):
            return
        mode = self.mode()
        if op == "submit" and mode in ("entry", "question"):
            a.submit(event["text"])
        elif op == "yes" and mode == "confirm":
            a.respond(True)
        elif op == "yes" and mode == "vision":
            a.allow_live()
        elif op == "execute" and mode == "review":
            a.execute()
        elif op == "no" and a.question:
            a.deny()
        elif op == "no" and mode in ("review", "vision"):
            a.clear()
            self.set_status("")
        elif mode == "entry":
            self.control(op, event)

    def write(self, op, event):
        """The text field of a live session: opened, sent, or left for the microphone again."""
        if op == "open" and not self.typing:
            self.typing = True
        elif op in ("fold", "mic", "submit") and self.typing:
            self.typing = False
            text = event.get("text", "").strip()
            self.clear_input()
            if text:
                self.app.on_text(text)
        self.schedule()

    def control(self, op, event):
        a = self.app
        if op == "mic":
            a.microphone()
        elif op == "arm":
            a.arm()
        elif op == "vision":
            a.toggle_live()
        elif op == "grid":
            if self.grid:
                self.grid = False
                self.set_status("")
            else:
                a.command("grid")
        elif op == "point" and self.grid and a.window:
            a.point(event["x"], event["y"])
        elif op == "help":
            a.message(
                self.tr(
                    "Ask Kvist in your own words. Try /type Hello, /scroll down or /grid. Esc ends the session.",
                    "Напиши Kvist своими словами. Попробуй /введи Привет, /вниз или /сетка. Esc завершает сеанс.",
                )
            )

    def close(self):
        if self.render:
            self.render.cancel()
        self.sprite.close()
        self.conn.close()
