# -*- coding: utf-8 -*-
"""Kvist stdio-multi overlay and reviewed X11 input for the Dive skill."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import queue
import signal
import re
import subprocess
import sys
import threading
import tkinter as tk

from dive_pointer import Pointer
from dive_overlay import Overlay
from dive_live import Live
from dive_core import Core
from dive_activity import Activity
from dive_palette import Palette, BG
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from PIL import Image, ImageGrab, ImageTk
from Xlib import error as xerror

RU = os.environ.get("LANG", "").startswith("ru")


def tr(en, ru):
    return ru if RU else en


def x(*args):
    return subprocess.check_output(
        ["xdotool", *map(str, args)], text=True, timeout=6
    ).strip()


@dataclass(frozen=True, slots=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    def cell(self, number):
        row, col = divmod(number - 1, 3)
        left, top = self.w * col // 3, self.h * row // 3
        return Box(
            self.x + left,
            self.y + top,
            self.w * (col + 1) // 3 - left,
            self.h * (row + 1) // 3 - top,
        )

    def center(self):
        return self.x + self.w // 2, self.y + self.h // 2


def geometry(window):
    data = dict(
        line.split("=", 1)
        for line in x("getwindowgeometry", "--shell", window).splitlines()
    )
    return Box(*(int(data[k]) for k in ("X", "Y", "WIDTH", "HEIGHT")))


def capture(box):
    return ImageGrab.grab((box.x, box.y, box.x + box.w, box.y + box.h), xdisplay="")


def normalize(text):
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def locate(tsv, label):
    lines = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] != "5" or not normalize(row["text"]):
            continue
        key = tuple(row[k] for k in ("block_num", "par_num", "line_num"))
        box = Box(*(int(row[k]) for k in ("left", "top", "width", "height")))
        lines.setdefault(key, []).append((normalize(row["text"]), box))
    matches = []
    for words in lines.values():
        for i, (_, first) in enumerate(words):
            phrase = ""
            for word, last in words[i:]:
                phrase = (phrase + " " + word).strip()
                if phrase == normalize(label):
                    matches.append(
                        ((first.x + last.x + last.w) // 2, first.center()[1])
                    )
                if len(phrase) >= len(normalize(label)):
                    break
    if len(matches) != 1:
        raise ValueError(
            tr(
                "No unique match. Use the grid.",
                "Нет точного совпадения или их несколько. Используй сетку.",
            )
        )
    return matches[0]


def recognize(image, label):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    lang = "rus+eng" if re.search("[а-яё]", label.lower()) else "eng"
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", lang, "--psm", "11", "tsv"],
        input=stream.getvalue(),
        capture_output=True,
        timeout=8,
        check=True,
    )
    return locate(result.stdout.decode(), label)


DIGITS = "one two three four five six seven eight nine".split()
RUS = "один два три четыре пять шесть семь восемь девять".split()
KEYS = {
    "next tab": "ctrl+Tab",
    "следующая вкладка": "ctrl+Tab",
    "previous tab": "ctrl+shift+Tab",
    "предыдущая вкладка": "ctrl+shift+Tab",
    "undo": "ctrl+z",
    "отмени ввод": "ctrl+z",
    "tab": "Tab",
    "таб": "Tab",
}


def parse(raw):
    phrase = normalize(raw)
    for prefix in ("type ", "введи ", "напечатай "):
        if raw.lower().startswith(prefix):
            value = raw[len(prefix) :]
            if not value.isprintable() or len(value) > 500:
                raise ValueError(
                    tr(
                        "Use one line up to 500 characters",
                        "Введи одну строку до 500 символов",
                    )
                )
            return "type", value
    if phrase in KEYS:
        return "key", KEYS[phrase]
    for action, names in [
        ("stop", ("stop", "стоп")),
        ("cancel", ("cancel", "отмена")),
        ("reset", ("grid", "сетка")),
        ("click", ("click", "нажми", "клик")),
        ("up", ("scroll up", "вверх")),
        ("down", ("scroll down", "вниз")),
    ]:
        if phrase in names:
            return action, None
    head, _, tail = phrase.partition(" ")
    if head in ("click", "нажми", "найди", "find") and tail:
        return "label", tail
    number = tail if head in ("zoom", "приблизь", "ячейка", "cell") else phrase
    numbers = {
        word: i
        for words in (DIGITS, RUS, "123456789")
        for i, word in enumerate(words, 1)
    }
    path = number.split()
    if 1 <= len(path) <= 5 and all(word in numbers for word in path):
        return "zoom", [numbers[word] for word in path]
    if phrase in ("confirm", "подтвердить") or number.isdecimal():
        raise ValueError(
            tr(
                "Choose 1–9 or use the confirmation button",
                "Выбери 1–9 или нажми кнопку подтверждения",
            )
        )
    return "goal", raw


class Dive:
    def __init__(self, root):
        self.root = root
        self.window = self.pending = self.ears = None
        self.events = queue.Queue()
        self.core = self.question = self.draft = None
        self.busy = False
        self.observed = None
        self.reply = ""
        self.activity = Activity()
        self.pointer = self.overlay = self.live = self.typing = None
        self.next_check = 0
        self.generation = 0
        self.requesting_live = False
        self.description = ""
        root.title("Kvist Dive")
        self.palette = Palette(self, tr)
        self.poll()

    def message(self, text):
        self.palette.set_status(text)
        if not self.window or self.pending:
            self.palette.show()
        else:
            self.palette.layout()

    def clear(self):
        self.draft = None
        self.generation += 1
        self.requesting_live = False
        self.pending = None
        self.confirm.configure(state="disabled", text=tr("Confirm", "Подтвердить"))
        self.canvas.delete("mark")
        self.palette.layout()

    def end_live(self):
        if self.live:
            self.live.close()
            self.live = None
        self.vision.configure(bg=BG)
        self.description = ""
        self.palette.layout()

    def toggle_live(self):
        if self.busy:
            return
        if self.live:
            return self.end_live()
        if not self.window:
            self.guarded(self.pin)
            if not self.window:
                return
        self.clear()
        self.requesting_live = True
        self.message(
            tr(
                "Send changed frames of this window to your Kvist provider? Calls may cost money. Esc stops the session.",
                "Отправлять изменившиеся кадры этого окна провайдеру Kvist? Запросы могут быть платными. Esc завершает сеанс.",
            )
        )

    def allow_live(self):
        if not self.requesting_live or not self.pointer:
            return
        self.requesting_live = False
        self.palette.set_status("")
        self.guarded(self.start_live)

    def start_live(self):
        self.live = Live(self.events, "ru" if RU else "en")
        self.vision.configure(bg="#65503a")
        self.description = "Vision …"
        self.palette.layout()

    def release(self):
        self.observed = None
        self.end_live()
        if self.typing:
            self.typing.terminate()
            threading.Thread(target=self.typing.wait, daemon=True).start()
            self.typing = None
        if self.overlay:
            self.overlay.close()
            self.overlay = None
        if self.pointer:
            pointer, self.pointer = self.pointer, None
            self.guarded(pointer.close)

    def stop(self):
        self.disconnect()
        self.release()
        self.palette.grid = False
        self.root.title("Kvist Dive")
        self.clear()
        self.window = self.photo = self.frame = None
        self.canvas.delete("all")
        if self.ears:
            self.ears.terminate()
            self.ears = None
        self.mic.configure(text="")
        self.entry.delete(0, "end")
        self.palette.set_status("")
        self.palette.layout()
        self.palette.hide()
        if not self.palette.resident:
            self.root.quit()

    def close(self):
        self.stop()
        self.palette.close()
        self.root.destroy()

    def arm(self):
        if self.busy:
            return
        self.release()
        self.palette.grid = False
        self.root.title("Kvist Dive")
        self.clear()
        self.window = self.photo = self.frame = None
        self.canvas.delete("all")
        self.message(
            tr("Switch to the target window now", "Переключись на нужное окно")
        )
        self.palette.hide()
        token = self.generation

        def select():
            if token == self.generation:
                self.guarded(self.pin)
                self.palette.show()

        self.root.after(3000, select)

    def guarded(self, fn, *args):
        try:
            fn(*args)
        except BrokenPipeError:
            self.disconnect()
            self.message(tr("Kvist disconnected", "Соединение с Kvist прервано"))
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            xerror.XError,
            xerror.DisplayError,
        ) as error:
            self.clear()
            if self.question and self.question.get("purpose") == "dive":
                self.respond(json.dumps({"error": "target unavailable"}))
            self.palette.show()
            self.message(
                str(error)
                if isinstance(error, ValueError)
                else tr(
                    "Check X11, XInput2, XTEST and xdotool",
                    "Проверь X11, XInput2, XTEST и xdotool",
                )
            )

    def pin(self):
        window = x("getactivewindow")

        bounds = geometry(window)
        if min(bounds.w, bounds.h) < 9:
            raise ValueError(tr("Window too small", "Окно слишком маленькое"))
        self.target = x("getwindowname", window)[:45]
        pointer = Pointer()
        try:
            pointer.frame_ms = self.palette.frame_ms
            pointer.open()
            pointer.attach(window, bounds)
        except (OSError, xerror.XError, xerror.DisplayError):
            pointer.close()
            raise
        self.pointer = pointer
        self.overlay = Overlay(
            self.root, bounds, self.stop, tr("Stop", "Стоп"), self.palette
        )
        self.window, self.bounds = window, bounds
        self.root.title("Kvist Dive · " + self.target)
        self.region = bounds
        self.refresh()
        self.message(tr("Pinned · ", "Выбрано · ") + self.target)

    def snapshot(self):
        b = self.region
        if self.pointer.conn.has_extension("Composite"):
            image = self.pointer.snapshot()
            left, top = b.x - self.bounds.x, b.y - self.bounds.y
            return image.crop((left, top, left + b.w, top + b.h))
        visible = self.root.winfo_viewable()
        self.palette.hide()
        self.root.update_idletasks()
        try:
            return capture(b)
        finally:
            if visible:
                self.palette.show()

    def refresh(self):
        if geometry(self.window) != self.bounds:
            self.stop()
            raise ValueError(
                tr("Window moved. Pin again.", "Окно переместилось. Выбери его снова.")
            )
        if x("getactivewindow") != self.window and self.root.focus_displayof() is None:
            raise ValueError(
                tr("Focus the pinned window", "Верни фокус выбранному окну")
            )
        self.frame = self.snapshot()
        height = min(245, max(90, self.root.winfo_screenheight() - 330))
        self.canvas.configure(height=height)
        self.scale = min(400 / self.region.w, height / self.region.h)
        size = (round(self.region.w * self.scale), round(self.region.h * self.scale))
        self.photo = ImageTk.PhotoImage(
            self.frame.resize(tuple(max(1, n) for n in size))
        )
        c = self.canvas
        c.delete("all")
        c.create_image(0, 0, image=self.photo, anchor="nw")
        for i in range(1, 10):
            b = Box(0, 0, *size).cell(i)
            c.create_rectangle(b.x, b.y, b.x + b.w, b.y + b.h, outline="#60bfae")
            c.create_rectangle(b.x, b.y, b.x + 17, b.y + 18, fill="#152e35", outline="")
            c.create_text(b.x + 8, b.y + 9, text=i, fill="white")

    def point(self, event):
        if self.busy:
            return
        if (
            not self.window
            or not self.photo
            or event.x >= self.photo.width()
            or event.y >= self.photo.height()
        ):
            return
        self.clear()
        self.stage(
            "click",
            (
                event.x * self.region.w // self.photo.width(),
                event.y * self.region.h // self.photo.height(),
            ),
        )

    def stage(self, action, value):
        if action == "click":
            a, b = value
            px, py = a * self.scale, b * self.scale
            self.canvas.create_oval(
                px - 9, py - 9, px + 9, py + 9, outline="#ff775e", width=3, tags="mark"
            )
            value = self.region.x + a, self.region.y + b
        if action in ("up", "down"):
            value = (
                tr("Scroll up", "Вверх")
                if action == "up"
                else tr("Scroll down", "Вниз")
            )
        if action in ("click", "up", "down"):
            token = self.generation
            end = value if action == "click" else self.region.center()
            self.pointer.glide(self.root, end, lambda: token == self.generation)
        self.pending = (action, value, monotonic() + 15)
        name = {
            "click": tr("Click", "Клик"),
            "type": tr("Type", "Ввод"),
            "key": tr("Key", "Клавиши"),
        }.get(action, tr("Scroll", "Прокрутка"))
        self.confirm.configure(
            state="normal", text=tr("Confirm", "Подтвердить") + " · " + name
        )
        self.message(
            tr("Review and confirm within 15s", "Проверь и подтверди за 15 с")
            + f" · {value}\n{self.target}"
        )

    def submit(self, event):
        raw = self.entry.get().strip()
        if self.question:
            return self.answer_question(raw)
        if self.busy:
            return
        if not raw:
            if self.draft:
                return self.guarded(self.connect)
            if self.pending:
                return self.execute()
            return self.message(
                tr(
                    "Ask Kvist anything, or try /grid",
                    "Спроси Квист о чём-нибудь или введи /сетка",
                )
            )
        self.entry.delete(0, "end")
        self.guarded(self.route, raw)

    def route(self, raw):
        if normalize(raw) in ("стоп", "stop"):
            return self.stop()
        if self.busy or self.question or not raw:
            return
        if raw.startswith("/"):
            return self.command(raw[1:].strip())
        self.clear()
        self.offer_goal(raw)

    def offer_goal(self, value):
        self.palette.grid = False
        self.draft = value
        self.observed = None
        if self.core:
            return self.send_goal()
        self.message(
            tr(
                "Start a new Kvist session here? Requests use your provider, tools and permission settings.",
                "Начать новую сессию Kvist в этой папке? Действуют твои настройки провайдера, инструментов и разрешений.",
            )
            + f"\n{Path.cwd()}\n«{value}»"
        )
        self.palette.show()

    def command(self, raw):
        if self.busy or self.question:
            if normalize(raw) in ("stop", "стоп", "cancel", "отмена"):
                self.stop()
            return
        self.clear()
        action, value = parse(raw)
        if action == "stop":
            return self.stop()
        if action == "cancel":
            return self.message(tr("Cancelled", "Отменено"))
        if action == "goal":
            return self.offer_goal(value)
        if not self.window:
            self.pin()
        if action == "reset":
            self.region = self.bounds
        if action == "zoom":
            for number in value:
                if min(self.region.w, self.region.h) < 9:
                    break
                self.region = self.region.cell(number)
        self.refresh()
        if action in ("reset", "zoom"):
            self.palette.grid = True
            self.palette.show()
            return self.message(
                tr(
                    "1–9 to zoom · Click a target",
                    "1–9 для увеличения · Нажми на нужное место",
                )
            )
        if action == "label":
            self.message(tr("Reading labels…", "Ищу надпись…"))
            threading.Thread(
                target=self.ocr, args=(self.generation, self.frame, value), daemon=True
            ).start()
            return
        if action == "click":
            value = self.region.w // 2, self.region.h // 2
        self.stage(action, value)

    def connect(self):
        if not self.draft or self.busy:
            return
        self.core = Core(self.events)
        self.busy = True
        self.message(tr("Starting Kvist…", "Запускаю Kvist…"))

    def send_goal(self):
        self.busy = True
        self.reply = ""
        self.activity = Activity(self.draft)
        self.palette.scroll = 0
        self.core.send(type="goal", text=self.draft)
        self.draft = None
        self.message(tr("Thinking…", "Думаю…"))
        self.palette.show()

    def disconnect(self):
        if self.core:
            self.core.close()
        self.core = self.question = self.draft = None
        self.busy = False
        self.observed = None
        self.reply = ""
        self.activity = Activity()

    def on_core(self, event):
        kind = event.get("type")
        if kind == "manifest" and self.draft:
            self.core.send(type="command", name="new", args=[])
        elif kind == "command_result" and event.get("name") == "new":
            if event.get("ok") and self.draft:
                return self.send_goal()
            self.disconnect()
            self.message(event.get("message") or tr("Session failed", "Ошибка сессии"))
        elif kind == "disconnected":
            was_busy = self.busy
            self.disconnect()
            if was_busy:
                self.message(
                    tr(
                        "Kvist stopped. Check your provider in the TUI.",
                        "Ядро Kvist остановилось. Проверь провайдера в TUI.",
                    )
                )
        elif kind == "input_request":
            if self.question:
                self.core.send(
                    request_id=event["request_id"], value=None, approved=False
                )
            elif event.get("purpose") == "dive":
                self.gui_request(event)
            else:
                self.show_question(event)
        elif (
            kind == "input_closed"
            and self.question
            and self.question["request_id"] == event["request_id"]
        ):
            self.question = None
            self.clear()
            self.message(tr("Prompt closed", "Запрос закрыт"))
        elif kind == "turn_end":
            self.busy = False
            self.question = None
            self.message(self.reply or tr("Finished", "Готово"))
            self.palette.show()
        elif not self.question:
            self.on_reply(kind, event)

    def on_reply(self, kind, event):
        if self.activity.update(event):
            self.palette.schedule()
            return
        if kind == "stream_start":
            self.reply = ""
        elif kind == "stream_chunk":
            if not event.get("append"):
                self.reply = ""
            self.reply += event["text"]
        elif kind == "stream_commit":
            self.reply = event["text"]
        elif kind == "message" and event.get("source", "") in ("", "reply"):
            self.reply = event["markdown"]
        elif kind in ("final", "error") and not event.get("shown"):
            self.reply = event.get("message") or self.reply
        else:
            return
        self.palette.set_status(self.reply)
        self.palette.schedule()

    def show_question(self, event):
        if event["kind"] == "secret":
            self.disconnect()
            return self.message(
                tr(
                    "Set up credentials in the Kvist TUI first.",
                    "Сначала настрой ключи в TUI Kvist.",
                )
            )
        self.question = event
        lines = [event.get(k, "") for k in ("title", "body", "help_text")]
        for i, item in enumerate(event.get("options") or [], 1):
            lines.append(f"{i}. {item['label']} {item.get('description', '')}")
        self.entry.delete(0, "end")
        self.message("\n".join(filter(None, lines)))
        self.palette.show()

    def answer_question(self, raw):
        question = self.question
        kind = question["kind"]
        if kind == "confirm" or question.get("purpose") == "dive":
            return
        if kind == "choice":
            options = question["options"]
            if not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= len(options):
                return
            raw = options[int(raw) - 1]["value"]
        self.guarded(self.respond, raw)

    def respond(self, value):
        if not self.question:
            return
        key = "approved" if self.question["kind"] == "confirm" else "value"
        self.core.send(request_id=self.question["request_id"], **{key: value})
        self.question = None
        self.entry.delete(0, "end")
        self.message(tr("Thinking…", "Думаю…"))

    def gui_request(self, event):
        self.question = event
        request = json.loads(event["body"])
        params = request["params"]
        if request["tool"] == "observe":
            if self.window and x("getactivewindow") != self.window:
                self.release()
                self.window = None
            if not self.window:
                self.pin()
            self.region = self.bounds
            self.refresh()
            self.palette.grid = True
            if not self.pointer.composite:
                return self.respond(json.dumps({"error": "XComposite unavailable"}))
            self.message(
                tr("Share this frame with Vision?", "Передать этот кадр в Vision?")
                + "\n"
                + self.target
            )
            self.palette.show()
            return
        if (
            request["tool"] != "interact"
            or not self.window
            or self.observed != self.window
            or params.get("window") != self.window
        ):
            return self.respond(json.dumps({"error": "target changed"}))
        self.region = self.bounds
        self.refresh()
        self.observed = None
        action = params["action"]
        self.palette.grid = action == "click"
        if action == "click":
            point = tuple(
                round(params[key] * (size - 1) / 1000)
                for key, size in (("x", self.bounds.w), ("y", self.bounds.h))
            )
            return self.stage("click", point)
        if action == "type":
            return self.stage("type", params["text"])
        if action in ("scroll_up", "scroll_down"):
            return self.stage(action.split("_")[1], None)
        self.stage("key", KEYS[action.replace("_", " ")])

    def share_frame(self):
        if not self.question or self.question.get("purpose") != "dive" or self.pending:
            return
        if json.loads(self.question["body"])["tool"] != "observe":
            return
        image = self.frame.copy()
        image.thumbnail((1600, 1200))
        stream = io.BytesIO()
        image.save(stream, "JPEG", quality=90)
        self.palette.grid = False
        self.observed = self.window
        self.respond(
            json.dumps(
                {
                    "window": self.window,
                    "jpeg": base64.b64encode(stream.getvalue()).decode(),
                }
            )
        )

    def deny(self):
        if not self.question:
            return
        self.clear()
        self.palette.grid = False
        self.respond(False if self.question["kind"] == "confirm" else None)

    def input_result(self, failed):
        if self.question and self.question.get("purpose") == "dive":
            self.respond(json.dumps({"sent": not failed}))

    def ocr(self, token, image, label):
        try:
            result = recognize(image, label)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            result = error
        self.events.put((token, result))

    def execute(self):
        if self.pending and not self.typing:
            pending = self.pending
            self.clear()
            self.palette.grid = False
            self.palette.hide()
            self.root.update_idletasks()
            self.guarded(self.apply, *pending)

    def apply(self, action, value, deadline):
        if monotonic() > deadline:
            raise ValueError(tr("Expired", "Время вышло"))
        if not self.pointer.visible():
            return self.stop()
        x("windowactivate", self.window)
        x("windowfocus", self.window)
        if (
            monotonic() > deadline
            or geometry(self.window) != self.bounds
            or x("getactivewindow") != self.window
        ):
            raise ValueError(
                tr("Target changed or expired", "Цель изменилась или время вышло")
            )
        if action in ("click", "up", "down"):
            point = value if action == "click" else self.region.center()
            self.pointer.check_target(point)
            if action == "click":
                self.verify_click(point)
            self.pointer.move(point)
            self.pointer.check_target(point)
            self.pointer.click({"click": 1, "up": 4, "down": 5}[action])
        elif action == "type":
            self.typing = subprocess.Popen(
                ["xdotool", "type", "--delay", "2", "--", value]
            )
            return
        else:
            x("key", value)
        self.message(tr("Sent", "Выполнено"))
        if self.question:
            return self.input_result(False)
        self.region = self.bounds
        token = self.generation
        self.root.after(
            200,
            lambda: self.guarded(self.refresh) if token == self.generation else None,
        )

    def verify_click(self, point):
        a, b = point[0] - self.region.x, point[1] - self.region.y
        patch = (
            max(0, a - 16),
            max(0, b - 16),
            min(self.region.w, a + 17),
            min(self.region.h, b + 17),
        )
        if self.frame.crop(patch).tobytes() != self.pointer.patch(self.region, patch):
            self.refresh()
            raise ValueError(
                tr(
                    "View changed. Select again.",
                    "Изображение изменилось. Выбери снова.",
                )
            )

    def microphone(self):
        if self.ears:
            self.ears.terminate()
            self.ears = None
            self.mic.configure(text="")
            if self.overlay:
                self.overlay.title.configure(text="  Kvist")
            return
        self.ears = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("main.py"))],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
        )
        self.mic.configure(text="…")
        threading.Thread(target=self.listen, args=(self.ears,), daemon=True).start()

    def listen(self, process):
        for line in process.stdout:
            self.events.put((process, json.loads(line)))
        process.wait()
        self.events.put((process, {"event": "gone"}))

    def watch(self):
        if monotonic() < self.next_check:
            return
        self.next_check = monotonic() + 0.12
        changed = self.palette.workspace_changed()
        if not self.pointer:
            return
        if changed:
            self.release()
            self.window = self.photo = self.frame = None
            self.root.title("Kvist Dive")
            self.canvas.delete("all")
            self.palette.grid = False
            self.clear()
            if self.question and self.question.get("purpose") == "dive":
                self.guarded(self.deny)
            elif not self.question:
                self.message(self.reply or tr("Window released", "Окно отключено"))
            return
        try:
            visible = self.pointer.visible()
        except (xerror.XError, xerror.DisplayError, OSError):
            visible = False
        if not visible:
            return self.stop()
        if self.live:
            try:
                self.live.sample(self.pointer)
            except (xerror.XError, xerror.DisplayError, OSError, ValueError):
                self.vision_error()

    def vision_error(self):
        self.end_live()
        self.message(
            tr(
                "Check XComposite and Vision configuration",
                "Проверь XComposite и настройки Vision",
            )
        )

    def poll(self):
        self.watch()
        if self.typing:
            try:
                if x("getactivewindow") != self.window:
                    self.stop()
            except (OSError, subprocess.SubprocessError):
                self.stop()
        if self.typing and self.typing.poll() is not None:
            failed = self.typing.returncode
            self.typing = None
            self.guarded(self.input_result, failed)
            self.message(
                tr("Typing failed", "Ошибка ввода")
                if failed
                else tr("Sent", "Выполнено")
            )
        while not self.events.empty():
            source, result = self.events.get()
            if self.core and source is self.core:
                self.guarded(self.on_core, result)
            elif source == self.generation:
                self.finish_ocr(result)
            elif source is self.live:
                if result is None:
                    self.vision_error()
                else:
                    self.live.busy = False
                    self.description = result
                    self.palette.layout()
            elif source is self.ears:
                self.speech(result)
        if self.pending and monotonic() > self.pending[2]:
            self.clear()
            self.guarded(self.input_result, True)
            self.message(tr("Expired", "Время вышло"))
        self.root.after(25 if self.busy else 80, self.poll)

    def finish_ocr(self, result):
        if isinstance(result, ValueError):
            self.message(str(result))
        elif isinstance(result, Exception):
            self.message(
                tr("Check Tesseract and languages", "Проверь Tesseract и языки")
            )
        else:
            self.stage("click", result)

    def speech(self, event):
        if event["event"] == "text":
            self.guarded(self.route, event["text"].strip())
        elif event["event"] == "state":
            self.mic.configure(text="●" if event["state"] == "idle" else "…")
            if self.overlay:
                self.overlay.title.configure(
                    text=tr("Listening", "Слушаю")
                    if event["state"] == "idle"
                    else "Kvist …"
                )
        elif event["event"] == "gone":
            self.ears = None
            self.mic.configure(text="")
            self.palette.show()
            self.message(tr("Microphone unavailable", "Микрофон недоступен"))


if __name__ == "__main__":
    if not os.getenv("DISPLAY") or os.getenv("XDG_SESSION_TYPE") == "wayland":
        sys.exit(tr("Dive requires X11", "Для Dive нужен X11"))
    app = tk.Tk()
    panel = Dive(app)
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    try:
        app.mainloop()
    finally:
        if panel.pointer or panel.ears or panel.core:
            panel.stop()
