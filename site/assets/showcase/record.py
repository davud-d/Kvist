# -*- coding: utf-8 -*-
"""Record one real Kvist run in Glass or Space on a private X server.

    REC_DISPLAY=:97 KVIST_CONFIG_DIR=<dir> python3 record.py <space|glass> <workspace> <prompt> <out-dir>

Writes <out-dir>/raw.mp4 and <out-dir>/timeline.json (seconds from the start of
the video). KVIST_CONFIG_DIR must be a config made for recording: a model key
and nothing of the person's own (name, memory, sessions).
"""
from __future__ import annotations

import glob
import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
W, H = 1600, 1000
BIN = {
    "space": ("KVIST_SPACE", REPO / "frontends/tui/space/target/release/kvist-space"),
    "glass": ("KVIST_GLASS", REPO / "frontends/tui/glass/target/release/kvist-glass"),
}


def env() -> dict[str, str]:
    e = dict(os.environ)
    e.pop("WAYLAND_DISPLAY", None)  # wl-paste would read the real desktop's clipboard
    # notify-send ("Kvist waiting your approval") would reach the person's real desktop.
    e["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
    e["DISPLAY"] = os.environ.get("REC_DISPLAY", ":97")
    e["AGENT_REASONING_EFFORT"] = "max"
    e["AGENT_SANDBOX_NET"] = "allow"
    # Kvist knows the hour; a run recorded at night says so. Record in a morning time zone.
    e["TZ"] = os.environ.get("REC_TZ", "Pacific/Auckland")
    if "KVIST_CONFIG_DIR" not in e:
        raise SystemExit("KVIST_CONFIG_DIR: point it at a config made for recording, never ~/.kvist")
    return e


def xdo(*args: str) -> str:
    return subprocess.run(["xdotool", *args], env=env(), capture_output=True, text=True).stdout.strip()


class Keys:
    """kitty's remote control spoken on its socket directly: a `kitty @` process per key took
    about 0.1 s, slower than the typist the film is meant to show."""

    def __init__(self, path: Path) -> None:
        self.conn = socket.socket(socket.AF_UNIX)
        self.conn.connect(str(path))

    def send(self, text: str) -> None:
        message = {"cmd": "send-text", "version": [0, 50, 0], "no_response": True, "payload": {"data": "text:" + text}}
        self.conn.sendall(b"\x1bP@kitty-cmd" + json.dumps(message).encode() + b"\x1b\\")


def key_gap(previous: str, rng: random.Random) -> float:
    """Seconds before the next key, as a quick typist's hands go: even inside a word, slower after one."""
    gap = rng.lognormvariate(-2.95, 0.35)  # about 55 ms
    if previous == " ":
        gap += rng.uniform(0.02, 0.09)
    elif previous in ".,:;—–(":
        gap += rng.uniform(0.12, 0.3)
    if rng.random() < 0.02:
        gap += rng.uniform(0.3, 0.7)  # a look back at what was written
    return gap


def type_into(keys: Keys, prompt: str) -> None:
    """Type key by key through kitty's remote control, at a person's pace, with one slip put right.

    Through kitty the bytes reach the pty as typed, whatever the X keymap: xdotool remaps a
    spare keycode for every letter the keymap lacks, and under load it loses Cyrillic letters
    wholesale. The film shows this typing as it was, so it has to look like hands.
    """
    rng = random.Random(prompt)
    words = [i for i, ch in enumerate(prompt) if ch == " " and 20 < i < len(prompt) - 20]
    slip = rng.choice(words) + 2 if words else -1
    previous = ""
    for index, ch in enumerate(prompt):
        started = time.monotonic()
        if index == slip and ch.isalpha():
            keys.send(rng.choice("aeoisntr" if ch.isascii() else "аеоинтср"))
            time.sleep(rng.uniform(0.18, 0.3))
            keys.send("\x7f")
            time.sleep(rng.uniform(0.08, 0.14))
        keys.send(ch)
        time.sleep(max(0.0, key_gap(previous, rng) - (time.monotonic() - started)))
        previous = ch


# A turn can end while work it started is still running (generate_image, a job); Kvist is
# woken for another turn when it finishes. Done means: the last turn ended and nothing
# new has come for this long.
QUIET = 90.0


def journal(workspace: Path) -> list[dict]:
    """The interactive frontends write no run log; the session journal has every event, with ts."""
    records = []
    for path in glob.glob(str(workspace / ".kvist/sessions/*.events.jsonl")):
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # the line being written right now
            records.append(record)
    return records


# Silence this long in the middle of a turn means Kvist is waiting for an answer nobody
# will give (an approval dialog): the attempt is over.
STUCK = 300.0


def last_turn_end(workspace: Path) -> float | None:
    """When the run's last turn ended (wall clock), once it has stayed quiet for QUIET seconds."""
    records = journal(workspace)
    if not records or records[-1].get("event", {}).get("type") != "turn_end":
        return None
    ended = records[-1]["ts"]
    return ended if time.time() - ended >= QUIET else None


def stumbles(workspace: Path) -> int:
    """Failed actions and nonzero exits so far."""
    return sum(
        1 for record in journal(workspace)
        if record.get("event", {}).get("type") == "action_result"
        and (not record["event"].get("ok") or record["event"].get("exit_code") not in (None, 0))
    )


def stuck(workspace: Path) -> bool:
    records = journal(workspace)
    return bool(records) and time.time() - records[-1]["ts"] >= STUCK


class Session:
    """Kvist in kitty on the private display, with ffmpeg recording that screen into `video`."""

    def __init__(self, frontend: str, workspace: Path, out: Path, video: str) -> None:
        out.mkdir(parents=True, exist_ok=True)
        key, binary = BIN[frontend]
        self.sock = Path(tempfile.gettempdir()) / f"kvrec-{os.getpid()}.sock"
        e = env()
        # The interfaces are shown in English, as they are made; what the core and the model
        # say follows the request's own language. No ru_RU locale either: one the machine
        # lacks breaks LibreOffice and every tool that calls setlocale.
        e.pop("LC_ALL", None)
        e.pop("KVIST_LANG", None)
        e["LANG"] = "C.UTF-8"
        e[key] = str(binary)
        self.kitty = subprocess.Popen(
            [
                "kitty", "--config", "NONE", "--class", "kvrec",
                "-o", "allow_remote_control=socket-only", "--listen-on", f"unix:{self.sock}",
                "-o", "font_family=JetBrains Mono", "-o", "font_size=15",
                "-o", f"initial_window_width={W}", "-o", f"initial_window_height={H}",
                "-o", "remember_window_size=no", "-o", "window_padding_width=0",
                "-o", "cursor_blink_interval=0", "-o", "confirm_os_window_close=0",
                "-o", "background=#0b0b0d", "-o", "foreground=#e8e8ea",
                "--directory", str(workspace), "--",
                str(REPO / ".venv/bin/python"), "-m", "kernel", "--workspace", str(workspace),
                "--frontend", frontend,
            ],
            env=e, stdout=open(out / "kitty.log", "w"), stderr=subprocess.STDOUT,
        )
        (out / "kitty.pid").write_text(str(self.kitty.pid))
        time.sleep(2.5)
        win = xdo("search", "--class", "kvrec").splitlines()
        if win:
            xdo("windowmove", win[0], "0", "0")
            xdo("windowsize", win[0], str(W), str(H))
            xdo("windowfocus", win[0])
        self.ffmpeg = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0", "-framerate", "30",
             "-video_size", f"{W}x{H}", "-i", f"{os.environ.get('REC_DISPLAY', ':97')}+0,0",
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-threads", "2", "-pix_fmt", "yuv420p", str(out / video)],
            env=e, stdin=subprocess.PIPE,
        )
        self.t0 = time.time()
        time.sleep(12)  # the first screen has to be drawn and listening before the first key
        if win:
            xdo("mousemove", "1599", "999")
        self.keys = Keys(self.sock)

    def mark(self) -> float:
        return round(time.time() - self.t0, 2)

    def stop(self) -> None:
        self.ffmpeg.stdin.write(b"q")
        self.ffmpeg.stdin.flush()
        self.ffmpeg.wait(timeout=30)
        self.kitty.send_signal(signal.SIGTERM)
        try:
            self.kitty.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.kitty.kill()


def main() -> int:
    frontend, workspace, prompt, out = sys.argv[1], Path(sys.argv[2]).resolve(), sys.argv[3], Path(sys.argv[4])
    out.mkdir(parents=True, exist_ok=True)
    (out / "rec.pid").write_text(str(os.getpid()))
    rec = Session(frontend, workspace, out, "raw.mp4")
    timeline: dict[str, float | str] = {"frontend": frontend, "prompt": prompt, "t0_wall": rec.t0, "pointer_hidden": True}
    timeline["type_start"] = rec.mark()
    type_into(rec.keys, prompt)
    timeline["type_end"] = rec.mark()
    time.sleep(0.6)
    rec.keys.send("\r")
    timeline["enter"] = rec.mark()
    deadline = time.time() + 1800
    ended = None
    waiting = False
    # retry.py passes how many slips a showcase run may have; past that, recording on is waste.
    limit = int(os.environ.get("REC_MAX_STUMBLES", "1000"))
    over = False
    while time.time() < deadline and ended is None and not waiting and not over:
        time.sleep(2)
        ended = last_turn_end(workspace)
        waiting = ended is None and stuck(workspace)
        over = stumbles(workspace) > limit
    timeline["done"] = round(ended - rec.t0, 2) if ended else rec.mark()
    timeline["status"] = "ended" if ended else ("stuck" if waiting else ("over" if over else "timeout"))
    time.sleep(6)
    timeline["end"] = rec.mark()
    rec.stop()
    (out / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=1))
    print(json.dumps(timeline, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
