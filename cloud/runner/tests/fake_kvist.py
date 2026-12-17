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


def start_viewer() -> ThreadingHTTPServer:
    """A stand-in for Kvist's screen viewer: loopback only, a token in the URL, two alternating pictures,
    as single frames on /frame.jpg and as the MJPEG stream on /stream.mjpeg the runner reads."""
    frames = [base64.b64decode(item) for item in json.loads(Path(__file__).with_name("screen_frames.json").read_text())]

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

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def screen_event(server: ThreadingHTTPServer, state: str) -> dict:
    base = f"http://127.0.0.1:{server.server_address[1]}"
    closed = state == "closed"
    return {"type": "screen", "screen_id": "desktop", "skill": "desktop", "title": "Desktop", "state": state,
            "url": "" if closed else f"{base}/?t={SCREEN_TOKEN}",
            "stream_url": "" if closed else f"{base}/stream.mjpeg?t={SCREEN_TOKEN}",
            "frame_url": "" if closed else f"{base}/frame.jpg?t={SCREEN_TOKEN}"}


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
