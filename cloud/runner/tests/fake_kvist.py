# -*- coding: utf-8 -*-
"""A stand-in for ``kvist --frontend stdio-multi``: real Mode B framing, scripted turns.

The goal text picks the script:
  title        answers without tools, then names the session after turn_end
  quick        writes hello.txt, answers, done
  slow N       like quick, but works N seconds first
  ask          asks for a confirmation and waits for the answer
  question     asks its own question with described answers, says what it heard
  danger N     asks to run a command, gives up after N seconds and goes on without it
  hang         works until paused or cancelled
  stubborn     ignores pause, stops only on cancel
  long-command a shell command that never ends
  leak         prints the model key it was given in a message (the runner must scrub it)
  auth-error   the model refuses the key
  rate-limit   the model keeps answering 429 until paused
  bg N         starts a background job that runs N seconds after the answer
  say          answers with how many earlier messages of this conversation it remembers (sessions are files)
  screen N     opens a virtual desktop (a loopback viewer behind a secret token, like Kvist's own) for N seconds
  steps        thinks, reads two files and writes one, then streams its answer word by word
  files        writes three new files (one in a folder), answers, done
  code         writes a file in each language the file cards mark, and a plain one
  signin N     hands the person a sign-in window of Yandex Eda for up to N seconds, as Kvist does in the cloud: a
               `screen` event (screen_id "window-eda", skill "window", purpose "sign_in", control "person", pictures
               of 420x720) whose viewer takes /input and /done. It is `starting` for 0.8 s and then `running`, with
               the address passport.yandex.kg and a `tel` and a `code` field. The task waits for input meanwhile. After
               "done" (or N seconds) the screen closes and the answer says what was typed and clicked
  order N      a food order to check: serves a loopback order page (GET state and the POST actions, with the Host and
               Origin checks of kernel/food/page.py; two dishes, fees, two offers, soms, in Russian) and announces it
               with an `order_page` event. The turn waits up to N seconds for the person (`awaiting_input`): "pay"
               gives phase `paying`, a payment window (`screen`, purpose "pay") for two seconds, then `ordered`;
               "wrong" gives `wrong`; nothing gives `expired`. The page stays for a few seconds (or until "close"),
               then `order_page` closed and an answer

Commands (a `command` message, answered with `command_result`). Their arguments are the language of the answer
("ru" or "en", as the cloud sends it) and, for tests, the window's time limit in seconds (60):
  /food        the sign-in window above for Yandex Eda; then writes {"eda": "kg"} into
               KVIST_CONFIG_DIR/plugins/data/connected.json and a stand-in profile into plugins/data/food
  /wildberries the same for Wildberries (screen_id "window-wb", address www.wildberries.ru; {"wb": ""},
               marketplace/wb)
Never calls a model, never touches the network.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

lock = threading.Lock()
inbox: list[dict] = []
arrived = threading.Event()


def emit(event: dict) -> None:
    with lock:
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()


def read_stdin() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            message = {"type": "goal", "text": line}
        with lock:
            inbox.append(message)
        arrived.set()
    with lock:
        inbox.append({"type": "eof"})
    arrived.set()


def next_message(timeout: float | None = None) -> dict | None:
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        with lock:
            if inbox:
                return inbox.pop(0)
            arrived.clear()
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            return None
        arrived.wait(remaining)


def control_pending() -> dict | None:
    with lock:
        for index, message in enumerate(inbox):
            if message.get("type") == "eof":
                # Left in place: the main loop must see it too and exit.
                return message
            if message.get("type") in ("pause", "cancel"):
                return inbox.pop(index)
    return None


def stopped_by(control: dict) -> bool:
    if control["type"] == "pause":
        emit({"type": "task_state", "state": "paused", "reason": ""})
        emit({"type": "final", "message": "Paused.", "user_messages": [], "outcome": "incomplete", "paused": True})
    elif control["type"] == "cancel":
        emit({"type": "task_state", "state": "cancelled", "reason": ""})
        emit({"type": "final", "message": "Stopped.", "user_messages": [], "outcome": "incomplete"})
    else:
        return True
    emit({"type": "turn_end"})
    return True


def work(seconds: float) -> bool:
    """Busy for ``seconds``; True if a pause or cancel arrived meanwhile (the turn is over)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        control = control_pending()
        if control is not None:
            return stopped_by(control)
        time.sleep(0.05)
    return False


SCREEN_TOKEN = "fake-screen-token-0123456789"


class Viewer(ThreadingHTTPServer):
    """What the person did in the window: the events posted to /input, and whether /done was."""

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.inputs: list[dict] = []
        self.done = threading.Event()


def start_viewer(pictures: str = "screen_frames.json") -> Viewer:
    """A stand-in for Kvist's screen viewer: loopback only, a token in the URL, the pictures of ``pictures`` in turn,
    as single frames on /frame.jpg and as the MJPEG stream on /stream.mjpeg the runner reads, and /input and /done
    for a window handed to the person."""
    stored = json.loads(Path(__file__).with_name(pictures).read_text())
    frames = [base64.b64decode(item) for item in (stored if isinstance(stored, list) else [stored])]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            if f"t={SCREEN_TOKEN}" not in self.path:
                self.send_response(401)
                self.end_headers()
                return
            if self.path.startswith("/stream.mjpeg"):
                self.stream()
                return
            if not self.path.startswith("/frame.jpg"):
                self.send_response(404)
                self.end_headers()
                return
            body = frames[int(time.time()) % len(frames)]
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=kvistframe")
            self.end_headers()
            try:
                while True:
                    body = frames[int(time.time()) % len(frames)]
                    head = f"--kvistframe\r\nContent-Type: image/jpeg\r\nContent-Length: {len(body)}\r\n\r\n"
                    self.wfile.write(head.encode() + body + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                return  # the runner stopped watching

        def do_POST(self) -> None:  # noqa: N802
            if f"t={SCREEN_TOKEN}" not in self.path or not self.path.startswith(("/input", "/done")):
                self.send_response(401)
                self.end_headers()
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.startswith("/input"):
                self.server.inputs.extend(body["events"])
            else:
                self.server.done.set()
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = Viewer(Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def screen_event(server: ThreadingHTTPServer, state: str) -> dict:
    base = f"http://127.0.0.1:{server.server_address[1]}"
    closed = state == "closed"
    return {"type": "screen", "screen_id": "desktop", "skill": "desktop", "title": "Desktop", "state": state,
            "url": "" if closed else f"{base}/?t={SCREEN_TOKEN}",
            "stream_url": "" if closed else f"{base}/stream.mjpeg?t={SCREEN_TOKEN}",
            "frame_url": "" if closed else f"{base}/frame.jpg?t={SCREEN_TOKEN}"}


# Where the sites take words on the sign-in picture (signin_frame.json), as fractions of it.
SIGNIN_FIELDS = [{"x": 0.08, "y": 0.42, "w": 0.84, "h": 0.08, "kind": "tel"},
                 {"x": 0.08, "y": 0.55, "w": 0.84, "h": 0.08, "kind": "code"}]
WINDOW_ADDRESSES = {("eda", "sign_in"): "passport.yandex.kg", ("eda", "pay"): "eda.yandex.kg",
                    ("wb", "sign_in"): "www.wildberries.ru"}
WINDOW_SECONDS = 60.0
STARTING_SECONDS = 0.8
CONNECTED = {("eda", "ru"): "Яндекс Еда подключена.", ("eda", "en"): "Yandex Eda is connected.",
             ("wb", "ru"): "Wildberries подключён.", ("wb", "en"): "Wildberries is connected."}


def window_event(viewer: Viewer, service: str, purpose: str, state: str, fields: list[dict]) -> dict:
    """The `screen` event of kernel/food/cloud_window.py. While it is starting, no page is in it yet."""
    base = f"http://127.0.0.1:{viewer.server_address[1]}"
    shown, loaded = state != "closed", state == "running"

    def address(path: str) -> str:
        return f"{base}{path}?t={SCREEN_TOKEN}" if shown else ""

    return {"type": "screen", "screen_id": f"window-{service}", "skill": "window", "title": "Kvist", "state": state,
            "url": address("/"), "stream_url": address("/stream.mjpeg"), "frame_url": address("/frame.jpg"),
            "control": "person" if shown else "agent", "input_url": address("/input"), "done_url": address("/done"),
            "purpose": purpose, "service": service,
            "address": WINDOW_ADDRESSES[(service, purpose)] if loaded else "", "fields": fields if loaded else []}


def hand_window(service: str, purpose: str, seconds: float, fields: list[dict]) -> tuple[list[dict], bool] | None:
    """Shows the person a window until they press done or ``seconds`` pass; None: the task was stopped meanwhile."""
    viewer = start_viewer("signin_frame.json")
    emit(window_event(viewer, service, purpose, "starting", fields))
    emit({"type": "task_state", "state": "awaiting_input", "reason": ""})
    control = wait_unless_stopped(viewer.done, STARTING_SECONDS)
    if control is None:
        emit(window_event(viewer, service, purpose, "running", fields))
        control = wait_unless_stopped(viewer.done, seconds)
    emit(window_event(viewer, service, purpose, "closed", []))
    viewer.shutdown()
    viewer.server_close()
    if control is not None:
        stopped_by(control)
        return None
    emit({"type": "task_state", "state": "running", "reason": ""})
    return viewer.inputs, viewer.done.is_set()


def received(events: list[dict], done: bool) -> str:
    typed = "".join(str(event.get("text", "")) if event.get("t") == "text" else str(event.get("key", ""))
                    for event in events
                    if event.get("t") == "text" or (event.get("t") == "key" and event.get("down")
                                                    and len(str(event.get("key", ""))) == 1))
    clicks = sum(event.get("t") == "down" for event in events)
    closing = "Done was pressed." if done else "The time ran out."
    return f"Received {len(events)} input events: typed '{typed}', {clicks} clicks. {closing}"


def save_connection(workspace: Path, service: str) -> None:
    """What Kvist keeps after a sign-in: connected.json, and the browser's profile with the session."""
    data = Path(os.environ.get("KVIST_CONFIG_DIR") or workspace / ".kvist") / "plugins" / "data"
    profile = data / "food" / "window" if service == "eda" else data / "marketplace" / "wb"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("a sign-in", encoding="utf-8")
    kept = data / "connected.json"
    connected = json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else {}
    connected[service] = "kg" if service == "eda" else ""
    fresh = kept.with_suffix(".new")
    fresh.write_text(json.dumps(connected), encoding="utf-8")
    fresh.replace(kept)


def connect_command(workspace: Path, name: str, args: list[str]) -> None:
    service = "eda" if name == "food" else "wb"
    seconds = next((float(arg) for arg in args if arg.isdigit()), WINDOW_SECONDS)
    language = "ru" if "ru" in args else "en"
    emit({"type": "task_state", "state": "running", "reason": ""})
    if hand_window(service, "sign_in", seconds, SIGNIN_FIELDS) is None:
        return
    save_connection(workspace, service)
    emit({"type": "command_result", "name": name, "ok": True, "message": CONNECTED[service, language], "effects": {}})


ORDER_ACTIONS = ("pay", "wrong", "close", "address", "quantity", "offer", "suggest")


class FakeOrder:
    """The order page's server (kernel/food/page.py) with a fixed order behind it."""

    def __init__(self) -> None:
        self.answer = ""
        self.answered = threading.Event()
        self.closed = threading.Event()
        self.found: list[str] = []
        self._lock = threading.Lock()
        address = "ул. Киевская, 95"
        self.state = {
            "phase": "confirm", "language": "ru", "round": 1, "restaurant": "Навват", "address": address,
            "map": "https://yandex.com/maps/?pt=74.59,42.87&ll=74.59,42.87&z=17",
            "saved": [address, "мкр. Джал, 29"], "currency": "KGS", "minutes": "35–45", "budget": "",
            "signed_in": True, "fees": [["delivery", "99"], ["service", "29"]],
            "lines": [
                {"id": "1", "name": "Плов ферганский", "options": ["Большая порция"], "quantity": 1, "price": "420",
                 "weight": "450 г", "picture": "", "contents": "Рис, говядина, морковь"},
                {"id": "2", "name": "Лепёшка тандырная", "options": [], "quantity": 2, "price": "40",
                 "weight": "160 г", "picture": "", "contents": ""},
            ],
            "offers": [
                {"id": "option:1:sauce:hot", "name": "Острый соус", "to": "Плов ферганский", "price": "40",
                 "on": False},
                {"id": "dish::salad", "name": "Салат ачик-чучук", "to": "", "price": "150", "on": False},
            ],
        }
        self._count()
        self._path = f"/{SCREEN_TOKEN}/"
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._host = f"127.0.0.1:{self._server.server_address[1]}"
        self.url = f"http://{self._host}{self._path}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def show(self, phase: str) -> None:
        with self._lock:
            self.state = {**self.state, "phase": phase, "offers": []}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _count(self) -> None:
        dishes = sum(int(line["price"]) * line["quantity"] for line in self.state["lines"])
        dishes += sum(int(offer["price"]) for offer in self.state["offers"] if offer["on"])
        self.state["dishes"] = str(dishes)
        self.state["total"] = str(dishes + sum(int(amount) for _, amount in self.state["fees"]))

    def act(self, name: str, body: dict) -> dict:
        with self._lock:
            if name == "suggest":
                words = str(body["words"])
                self.found = [f"{words}, 1", f"{words}, 2"]
                return {"found": self.found}
            if name == "close":
                if not self.answer:
                    return {"refused": "late"}
                self.closed.set()
                return {"refused": ""}
            if self.answer or int(body["round"]) != self.state["round"]:
                return {"refused": "late"}
            if name in ("pay", "wrong"):
                self.answer = name
                self.state = {**self.state, "phase": "paying" if name == "pay" else "wrong", "offers": []}
                self.answered.set()
                return {"refused": ""}
            refused = {"quantity": self._quantity, "offer": self._offer, "address": self._address}[name](body)
            if not refused:
                self._count()
                self.state["round"] += 1
            return {"refused": refused}

    def _quantity(self, body: dict) -> str:
        line = next((line for line in self.state["lines"] if line["id"] == body["line"]), None)
        quantity = int(body["quantity"])
        if line is None or not 0 <= quantity <= 50:
            return "late"
        if not quantity and len(self.state["lines"]) == 1:
            return "last"
        line["quantity"] = quantity
        self.state["lines"] = [item for item in self.state["lines"] if item["quantity"]]
        return ""

    def _offer(self, body: dict) -> str:
        offer = next((offer for offer in self.state["offers"] if offer["id"] == body["offer"]), None)
        if offer is None:
            return "late"
        offer["on"] = not offer["on"]
        return ""

    def _address(self, body: dict) -> str:
        choices = self.state["saved"] if body["source"] == "saved" else self.found
        index = int(body["index"])
        if not 0 <= index < len(choices):
            return "late"
        self.state["address"] = choices[index]
        return ""

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        order = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Host") != order._host:
                    self.send_error(403)
                elif self.path != order._path + "state":
                    self.send_error(404)
                else:
                    self._reply(order.state)

            def do_POST(self) -> None:  # noqa: N802
                name = self.path.removeprefix(order._path) if self.path.startswith(order._path) else ""
                if self.headers.get("Host") != order._host or self.headers.get("Origin") != f"http://{order._host}":
                    self.send_error(403)
                    return
                if name == "gone":
                    self._reply({})
                    return
                length = self.headers.get("Content-Length") or ""
                if name not in ORDER_ACTIONS or not length.isdigit() or int(length) > 8192:
                    self.send_error(400)
                    return
                try:
                    reply = order.act(name, json.loads(self.rfile.read(int(length))))
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                    return
                self._reply(reply)

            def _reply(self, data: dict) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def wait_unless_stopped(event: threading.Event, seconds: float) -> dict | None:
    """Until ``event`` or ``seconds``; the pause, cancel or end of input that came first, if one did."""
    deadline = time.monotonic() + seconds
    while not event.is_set() and time.monotonic() < deadline:
        control = control_pending()
        if control is not None:
            return control
        event.wait(0.05)
    return None


def take_order(seconds: float) -> None:
    page = FakeOrder()

    def put_away() -> None:
        emit({"type": "order_page", "page_id": "food", "state": "closed", "url": ""})
        page.close()

    emit({"type": "order_page", "page_id": "food", "state": "open", "url": page.url})
    emit({"type": "task_state", "state": "awaiting_input", "reason": ""})
    control = wait_unless_stopped(page.answered, seconds)
    if control is None and page.answer == "pay":
        if hand_window("eda", "pay", 2.0, []) is None:
            put_away()
            return
        page.show("ordered")
    elif control is None:
        emit({"type": "task_state", "state": "running", "reason": ""})
        if not page.answer:
            page.show("expired")
    if control is None:
        control = wait_unless_stopped(page.closed, 8.0 if page.answer == "pay" else 3.0)
    put_away()
    if control is not None:
        stopped_by(control)
        return
    said = {"pay": "Заказ оформлен.", "wrong": "Что не так с заказом?"}
    finish(said.get(page.answer, "Ты не ответил, ничего не заказано."))


def write_result(workspace: Path, step: int, path: str = "hello.txt", text: str = "hello from the cloud\n") -> None:
    """A write_file of a new file, with the events the core sends for it."""
    target = workspace / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    emit({"type": "step", "step": step, "action_type": "write_file", "action_args": {"path": path},
          "action_description": f"writes {path}", "call_id": f"c{step}", "batch_id": "b1", "user_message": "",
          "thought": "", "plan_step": "working", "reasoning_seconds": 0})
    patch = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)
    emit({"type": "action_result", "step": step, "action_type": "write_file", "ok": True,
          "summary": f"Wrote {len(lines)} lines", "output": "", "exit_code": None, "path": path, "first_line": 1,
          "lines_added": len(lines), "lines_removed": 0, "patch": patch,
          "file_delta": {"added": len(lines), "removed": 0, "created": True, "changed": True},
          "call_id": f"c{step}", "batch_id": "b1"})


def finish(text: str = "Done: wrote hello.txt.") -> None:
    emit({"type": "usage", "input_tokens": 10, "output_tokens": 5, "context_tokens": 10, "context_limit": 1000,
          "model": "fake", "kind": "step", "step": 1})
    emit({"type": "final", "message": text, "user_messages": [], "outcome": "done"})
    emit({"type": "task_state", "state": "completed", "reason": ""})
    emit({"type": "turn_end"})


def stream_steps(workspace: Path) -> None:
    """A turn the way a real model shows it: a thought, a run of calls, then the answer arriving in pieces."""
    emit({"type": "reasoning_start", "stream_id": "t1"})
    for piece in ("Two files to read, ", "then one to write."):
        emit({"type": "reasoning_chunk", "stream_id": "t1", "text": piece, "append": True})
        time.sleep(0.05)
    emit({"type": "reasoning_commit", "stream_id": "t1", "text": "Two files to read, then one to write.",
          "duration_seconds": 1.2})
    for step, path in ((1, "README.md"), (2, "setup.py")):
        emit({"type": "step", "step": step, "action_type": "read_file", "action_args": {"path": path},
              "action_description": f"reads {path}", "call_id": f"c{step}", "batch_id": "b1", "user_message": "",
              "thought": "", "plan_step": "working", "reasoning_seconds": 0})
        emit({"type": "action_result", "step": step, "action_type": "read_file", "ok": True, "summary": "12 lines",
              "output": "", "exit_code": None, "path": path, "call_id": f"c{step}", "batch_id": "b1"})
    write_result(workspace, 3)
    answer = ""
    for word in "I read both files and wrote hello.txt with one line.".split(" "):
        piece = f" {word}" if answer else word
        answer += piece
        emit({"type": "stream_chunk", "stream_id": "s1", "text": piece, "append": True})
        if work(0.15):
            return
    emit({"type": "stream_commit", "stream_id": "s1", "text": answer})
    finish(answer)


def run_turn(goal: str, workspace: Path) -> None:
    if goal.startswith('{"type":"kvist-approved-goal"'):
        emit({"type": "task_state", "state": "running", "reason": ""})
        finish(f"Ran {json.loads(goal)['command']} as allowed.")
        return
    words = goal.split()
    script = words[0] if words else "quick"
    emit({"type": "task_state", "state": "running", "reason": ""})
    emit({"type": "route", "role": "coder", "source": "explicit"})
    if script == "slow":
        if work(float(words[1]) if len(words) > 1 else 2.0):
            return
    if script == "hang":
        while not work(3600):
            pass
        return
    if script == "stubborn":
        # Ignores pause (a command that will not stop); only cancel ends it.
        while True:
            control = control_pending()
            if control is not None and control["type"] in ("cancel", "eof"):
                stopped_by(control)
                return
            time.sleep(0.05)
    if script == "long-command":
        emit({"type": "step", "step": 1, "action_type": "run_shell", "action_args": {"command": ["make"]},
              "action_description": "builds", "call_id": "c1", "batch_id": "b1", "user_message": "",
              "thought": "", "plan_step": "working", "reasoning_seconds": 0})
        while not work(3600):
            pass
        return
    if script == "leak":
        key = next((value for name, value in os.environ.items() if name.endswith("_API_KEY")), "")
        emit({"type": "message", "markdown": f"my key is {key}", "source": "reply"})
    if script == "auth-error":
        emit({"type": "error", "message": "Authentication failed (HTTP 401): invalid api key"})
        emit({"type": "turn_end"})
        return
    if script == "rate-limit":
        while True:
            emit({"type": "status", "user_message": "Rate limit exceeded: 429", "status": "retrying", "step": 1,
                  "progress": 0, "plan_step": "working", "is_error": True})
            if work(0.2):
                return
    if script == "ask":
        emit({"type": "input_request", "request_id": "r1", "kind": "confirm", "title": "Run rm -rf build?",
              "body": "rm -rf build", "options": None, "current_value": "", "help_text": ""})
        emit({"type": "task_state", "state": "awaiting_input", "reason": ""})
        answer = next_message()
        while answer is not None and answer.get("request_id") != "r1":
            if answer.get("type") in ("pause", "cancel", "eof"):
                stopped_by(answer)
                return
            answer = next_message()
        emit({"type": "task_state", "state": "running", "reason": ""})
        if not (answer or {}).get("approved"):
            finish("You said no, so nothing was removed.")
            return
    if script == "question":
        asked = {"question": "Which bug would you fix last?", "options": [
            {"label": "The one in production", "description": "let the customers test"},
            {"label": "The one nobody can repeat", "description": "it may go by itself"}]}
        emit({"type": "step", "step": 1, "action_type": "ask_user", "action_args": asked,
              "action_description": "asks you", "call_id": "q1", "batch_id": "b1", "user_message": "",
              "thought": "", "plan_step": "working", "reasoning_seconds": 0})
        emit({"type": "task_state", "state": "awaiting_input", "reason": ""})
        options = [{"value": item["label"], **item} for item in asked["options"]]
        emit({"type": "input_request", "request_id": "q1", "kind": "choice", "purpose": "question",
              "title": asked["question"], "body": "", "current_value": "", "help_text": "", "options": [
                  *options, {"value": "__kvist_other__", "label": "Other…"},
                  {"value": "__kvist_skip__", "label": "Skip"}]})
        answer = next_message()
        while answer is not None and answer.get("request_id") != "q1":
            if answer.get("type") in ("pause", "cancel", "eof"):
                stopped_by(answer)
                return
            answer = next_message()
        said = (answer or {}).get("value") or ""
        skipped = said in ("", "__kvist_skip__")
        emit({"type": "task_state", "state": "running", "reason": ""})
        emit({"type": "action_result", "step": 1, "action_type": "ask_user", "ok": True, "call_id": "q1",
              "batch_id": "b1", "summary": "Answer: skipped" if skipped else f"Answer: {said}",
              "output": "" if skipped else said, "exit_code": None})
        finish("You skipped it." if skipped else f"I heard: {said}.")
        return
    if script == "danger":
        wait = float(words[1]) if len(words) > 1 else 2.0
        emit({"type": "task_state", "state": "awaiting_input", "reason": ""})
        emit({"type": "input_request", "request_id": "d1", "kind": "confirm", "title": "Dangerous command", "body": "",
              "options": None, "current_value": "", "help_text": "", "timeout_seconds": wait,
              "subject": {"kind": "command", "command": "rm -rf build", "reason": "it deletes a folder"}})
        answer = next_message(wait)
        if answer is None:
            emit({"type": "input_closed", "request_id": "d1", "reason": "timeout"})
        emit({"type": "task_state", "state": "running", "reason": ""})
        finish("Removed build." if (answer or {}).get("approved") else "Went on without removing build.")
        return
    if script == "screen":
        viewer = start_viewer()
        emit(screen_event(viewer, "running"))
        stopped = work(float(words[1]) if len(words) > 1 else 8.0)
        emit(screen_event(viewer, "closed"))
        viewer.shutdown()
        if stopped:
            return
    if script == "html-preview":
        first = ("The task continues in the cloud.\n\n```html\n"
                 "<style>body{background:#142741;color:white}</style><h1>Kvist Cloud</h1>")
        last = ("<p>Ready</p><script>try { parent.document.title } catch { "
                "fetch('/preview-probe').catch(() => document.querySelector('p').textContent='Isolated') }"
                "</script>\n```\n\nEnd of example.")
        emit({"type": "stream_chunk", "stream_id": "s1", "text": first, "append": True})
        if work(1.5):
            return
        emit({"type": "stream_chunk", "stream_id": "s1", "text": last, "append": True})
        emit({"type": "stream_commit", "stream_id": "s1", "text": first + last})
        finish(first + last)
        return
    if script == "signin":
        seconds = float(words[1]) if len(words) > 1 else WINDOW_SECONDS
        shown = hand_window("eda", "sign_in", seconds, SIGNIN_FIELDS)
        if shown is not None:
            finish(received(*shown))
        return
    if script == "order":
        take_order(float(words[1]) if len(words) > 1 else WINDOW_SECONDS)
        return
    if script == "steps":
        stream_steps(workspace)
        return
    if script == "code":
        sources = {"main.rs": "fn main() {}\n", "app.py": "print('hi')\n", "index.ts": "export {};\n",
                   "app.js": "console.log(1);\n", "index.html": "<p>hi</p>\n", "style.css": "p { margin: 0; }\n",
                   "main.c": "int main(void) { return 0; }\n", "Program.cs": "class P {}\n",
                   "main.cpp": "int main() {}\n", "boot.asm": "ret\n", "notes.txt": "plain\n"}
        for step, (path, text) in enumerate(sources.items(), start=1):
            write_result(workspace, step, path, text)
        finish("Made one file in each language.")
        return
    if script == "deck":
        (workspace / "Talk.pptx").write_bytes(b"invalid deck")
        finish("Talk.pptx")
        return
    if script == "files":
        write_result(workspace, 1, "notes2.txt", "hello again\n")
        write_result(workspace, 2, "notes3.txt", "hello once more\n")
        write_result(workspace, 3, "notes/plan.md", "# Plan\n\n- one\n- two\n")
        finish("Made notes2.txt, notes3.txt and notes/plan.md.")
        return
    if script == "bg":
        emit({"type": "job_started", "job_id": "job_1", "command": ["sleep", words[1] if len(words) > 1 else "2"],
              "purpose": "dev server", "call_id": "c9"})
    write_result(workspace, 1)
    finish()
    if script == "bg":
        if work(float(words[1]) if len(words) > 1 else 2.0):
            # stdin closed: Kvist kills what the answer left running and exits.
            emit({"type": "job_finished", "job_id": "job_1", "status": "stopped", "exit_code": None, "output": ""})
            return
        emit({"type": "job_finished", "job_id": "job_1", "status": "exited", "exit_code": 0, "output": ""})


def session_file(workspace: Path, name: str) -> Path:
    folder = workspace / ".fake-sessions"
    folder.mkdir(exist_ok=True)
    return folder / f"{name}.txt"


FAKE_COMMANDS = (
    ("memory", "Inspect, explain, forget or pause what Kvist remembers between sessions"),
    ("context", "Show the model's context size and how much of it is used"),
    ("changes", "Show agent file changes across all sessions"),
    ("provider", "Switch or configure the LLM provider"),
    ("models", "Select fast and smart models"),
    ("change-api", "Update the API key for the current provider"),
    ("effort", "Set the model's reasoning effort level"),
    ("rename", "Rename the current session"),
    ("full-reset", "Wipe all saved provider settings and API keys"),
    ("permissions", "Allow, ask, deny or run-outside-the-sandbox rules for commands"),
    ("session", "Create, switch or delete saved sessions"),
    ("food", "Sign in to Yandex Eda"),
    ("wildberries", "Sign in to Wildberries"),
)


def main() -> int:
    args = sys.argv[1:]
    workspace = Path(args[args.index("--workspace") + 1]) if "--workspace" in args else Path.cwd()
    threading.Thread(target=read_stdin, daemon=True).start()
    # Like Kvist: every launch begins a session of its own; `session switch NAME` goes back into an older one.
    session = f"fake-{os.getpid()}"
    emit({"type": "hello", "protocol_version": 1, "provider": os.environ.get("AGENT_LLM_PROVIDER", ""),
          "session": session, "has_checkpoint": False})
    # Like Kvist, the commands it carries out, less what the host turned off (--commands-off).
    off = args[args.index("--commands-off") + 1].split(",") if "--commands-off" in args else []
    commands = [{"name": name, "description": about, **({} if name in off else {"via": "core"})}
                for name, about in FAKE_COMMANDS]
    emit({"type": "manifest", "plugin_commands": [], "slash_commands": commands})
    while True:
        message = next_message()
        if message is None or message.get("type") == "eof":
            return 0
        if message.get("type") == "goal":
            text = str(message.get("text", ""))
            remembered = session_file(workspace, session)
            earlier = remembered.read_text(encoding="utf-8").splitlines() if remembered.exists() else []
            remembered.write_text("\n".join([*earlier, text]) + "\n", encoding="utf-8")
            if text == "title":
                emit({"type": "message", "markdown": "A bright galactic nucleus.", "source": "reply"})
                emit({"type": "turn_end"})
                time.sleep(1.5)
                emit({"type": "session_title", "session": session, "title": "About quasars"})
                continue
            if text == "launch":
                emit({"type": "task_state", "state": "running", "reason": ""})
                auto = os.environ.get("AGENT_AUTO_APPROVAL", "")
                emit({"type": "message", "markdown": f"args={' '.join(args)} auto={auto}", "source": "reply"})
                emit({"type": "task_state", "state": "completed", "reason": ""})
                emit({"type": "turn_end"})
                continue
            if text.split()[:1] == ["say"]:
                emit({"type": "task_state", "state": "running", "reason": ""})
                remembered_words = "; ".join(earlier)
                emit({"type": "message", "markdown": f"I remember {len(earlier)} earlier messages: {remembered_words}",
                      "source": "reply"})
                emit({"type": "task_state", "state": "completed", "reason": ""})
                emit({"type": "turn_end"})
                continue
            run_turn(text, workspace)
        elif message.get("type") == "command" and message.get("name") == "new":
            wanted = (message.get("args") or [""])[0]
            made = bool(wanted) and not session_file(workspace, wanted).exists()
            if made:
                session = wanted
                session_file(workspace, session).write_text("", encoding="utf-8")
                emit({"type": "session", "session": session, "has_checkpoint": False})
            emit({"type": "command_result", "name": "new", "ok": made, "message": "", "effects": {}})
        elif message.get("type") == "command" and message.get("name") == "session":
            wanted = (message.get("args") or ["", ""])[1]
            if session_file(workspace, wanted).exists():
                session = wanted
                emit({"type": "session", "session": session, "has_checkpoint": True})
            emit({"type": "command_result", "name": "session", "ok": session == wanted, "message": "", "effects": {}})
        elif message.get("type") == "command" and message.get("name") == "resume":
            run_turn("quick", workspace)
        elif message.get("type") == "command" and message.get("name") in ("food", "wildberries"):
            connect_command(workspace, message["name"], message.get("args") or [])
        elif message.get("type") == "command":
            # Any other command: carried out unless the host turned it off (--commands-off), as Kvist does.
            name = str(message.get("name", ""))
            off = args[args.index("--commands-off") + 1].split(",") if "--commands-off" in args else []
            ok = name not in off
            emit({"type": "command_result", "name": name, "ok": ok,
                  "message": f"ran {name} {' '.join(message.get('args') or [])}" if ok else f"Unknown command: {name}",
                  "effects": {}})


if __name__ == "__main__":
    sys.exit(main())
