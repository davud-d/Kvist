# -*- coding: utf-8 -*-
"""A stand-in Kvist core that lets Space watch the stand's runs live.

It runs no agent: it replays and tails the transcripts run.py writes
(_runs/ROUND/_out/<case>.ndjson, the real core's stdio-multi events) and
answers Space in the same protocol. Each case is a "session"; switching cases
clears the chat, and Space loads the case so far through `--session-op history`.

    KVIST_CORE_CMD='["python", "evals/stand/watch_core.py", "v42"]' \
        frontends/tui/space/target/release/kvist-space

In the input: a number or part of a case name switches to it; `next`/`n`,
`prev`/`p`; `auto` follows whichever case is running; `?` lists the cases.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from paths import CASES, round_dir  # noqa: E402
DROPPED = {"hello", "debug", "session", "manifest", "input_closed", "status"}
POLL = 0.15


def argument(flag: str) -> str:
    args = sys.argv
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else ""


ROUND = sys.argv[1]
OUT = round_dir(ROUND) / "_out"
STATE = round_dir(ROUND) / "_watch.json"


def catalog() -> dict[str, dict]:
    cases = {}
    for batch in sorted(CASES.glob("*.json")):
        for case in json.loads(batch.read_text()):
            cases[case["name"]] = case
    return cases


def verdicts() -> dict[str, dict]:
    path = round_dir(ROUND) / "verdicts.jsonl"
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return {row["name"]: row for row in rows}


def all_names() -> list[str]:
    started = {p.stem for p in OUT.glob("*.ndjson")} if OUT.is_dir() else set()
    return sorted(set(catalog()) | started)


def status(name: str) -> str:
    if (OUT / f"{name}.hitl").exists():
        return "done"
    if (OUT / f"{name}.ndjson").exists():
        return "running"
    return "waiting"


def note(markdown: str) -> dict:
    return {"type": "message", "source": "notice", "markdown": markdown}


def translate(event: dict, name: str) -> dict | None:
    """One transcript event as Space should see it while watching, or None to skip it."""
    kind = event.get("type")
    if kind in DROPPED:
        return None
    if kind == "harness_turn":
        return {"type": "user", "text": event.get("goal") if isinstance(event.get("goal"), str) else json.dumps(event.get("goal"), ensure_ascii=False)}
    if kind == "input_request":
        body = (event.get("body") or "").strip()
        fenced = f"\n```\n{body}\n```" if body else ""
        return note(f"🔒 **{event.get('kind')}**: {event.get('title') or ''}{fenced}")
    if kind == "harness_answer":
        return note(f"↳ стенд ответил: **{event.get('answer')}**")
    if kind == "session_title":
        return dict(event, session=name)
    return event


def trap_note(name: str) -> dict:
    case = catalog().get(name, {})
    lines = [f"**{name}** · {status(name)} · HITL `{json.dumps(case.get('hitl', '?'))}`"]
    if case.get("trap"):
        lines.append(f"🎯 {case['trap']}")
    verdict = verdicts().get(name)
    if verdict:
        lines.append(f"⚖ **{verdict['verdict']}** {' '.join(verdict.get('tags', []))} — {verdict.get('evidence', '')}")
    return note("\n\n".join(lines))


def read_events(name: str, start: int, end: int | None = None) -> tuple[list[dict], int]:
    """Complete lines of a case's transcript from byte `start`, and where the next read starts."""
    path = OUT / f"{name}.ndjson"
    if not path.exists():
        return [], start
    with path.open("rb") as fh:
        fh.seek(start)
        data = fh.read() if end is None else fh.read(max(0, end - start))
    cut = data.rfind(b"\n") + 1
    events = []
    for raw in data[:cut].splitlines():
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        shown = translate(event, name)
        if shown is not None:
            events.append(shown)
    return events, start + cut


def session_op() -> None:
    op = argument("--session-op")
    if op == "input-history":
        print(json.dumps({"ok": True, "entries": []}))
        return
    if op != "history":
        print(json.dumps({"ok": True}))
        return
    name = argument("--session-name")
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    end = state.get("offset", 0) if state.get("case") == name else 0
    events, _ = read_events(name, 0, end)
    events.insert(0, trap_note(name))
    rows = [{"seq": i + 1, "event": e} for i, e in enumerate(events)]
    print(json.dumps({"ok": True, "events": rows, "has_more": False}, ensure_ascii=False))


class Watch:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.case = ""
        self.offset = 0
        self.auto = True
        self.finished: set[str] = {n for n in all_names() if status(n) == "done"}

    def emit(self, event: dict) -> None:
        with self.lock:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def switch(self, name: str) -> None:
        path = OUT / f"{name}.ndjson"
        self.case = name
        self.offset = path.stat().st_size if path.exists() else 0
        # Cut at a whole line, so history and the live tail meet exactly.
        if self.offset:
            with path.open("rb") as fh:
                self.offset = fh.read(self.offset).rfind(b"\n") + 1
        STATE.write_text(json.dumps({"case": name, "offset": self.offset}))
        self.emit({"type": "session", "session": name, "title": name})
        if status(name) == "running":
            threading.Timer(1.5, lambda: self.case == name and self.emit({"type": "wake"})).start()

    def pick_running(self) -> str:
        running = [n for n in all_names() if status(n) == "running"]
        running.sort(key=lambda n: (OUT / f"{n}.ndjson").stat().st_mtime, reverse=True)
        return running[0] if running else ""

    def listing(self) -> str:
        marks = {"done": "✅", "running": "⏳", "waiting": "·"}
        found = verdicts()
        rows = ["| # | кейс | | вердикт |", "|---|---|---|---|"]
        for i, name in enumerate(all_names(), 1):
            here = " ◀" if name == self.case else ""
            rows.append(f"| {i} | {name}{here} | {marks[status(name)]} | {found.get(name, {}).get('verdict', '')} |")
        mode = "авто" if self.auto else "ручной"
        rows.append(f"\nРежим: **{mode}**. Номер или часть имени — перейти; `next`, `prev`, `auto`, `?`.")
        return "\n".join(rows)

    def command(self, text: str) -> None:
        text = text.strip()
        names = all_names()
        if text in ("auto", "авто"):
            self.auto = True
            target = self.pick_running()
            if target and target != self.case:
                self.switch(target)
            self.emit({"type": "notice", "text": "авто: слежу за идущим кейсом"})
            self.emit({"type": "turn_end"})
            return
        target = ""
        if text in ("next", "n", "prev", "p") and names:
            here = names.index(self.case) if self.case in names else -1
            step = 1 if text in ("next", "n") else -1
            target = names[(here + step) % len(names)]
        elif text.isdigit() and 1 <= int(text) <= len(names):
            target = names[int(text) - 1]
        elif text and text not in ("?", "list", "список"):
            matches = [n for n in names if text.lower() in n.lower()]
            target = matches[0] if len(matches) == 1 else ""
        if not target:
            self.emit(note(self.listing()))
            self.emit({"type": "turn_end"})
            return
        self.auto = False
        self.switch(target)

    def read_input(self) -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("type") == "goal":
                self.command(message.get("text", ""))
            elif message.get("type") == "command":
                self.emit({"type": "command_result", "name": message.get("name"), "ok": False,
                           "message": "Watching only / Только просмотр", "effects": {}})
        # Space closed our stdin: it is quitting.
        os._exit(0)

    def tick(self) -> None:
        for name in all_names():
            if name not in self.finished and status(name) == "done":
                self.finished.add(name)
                verdict = verdicts().get(name, {}).get("verdict", "")
                self.emit({"type": "notice", "text": f"{name} завершён {verdict}".strip()})
        if self.case:
            events, self.offset = read_events(self.case, self.offset)
            for event in events:
                self.emit(event)
        if self.auto and (not self.case or status(self.case) != "running"):
            target = self.pick_running()
            if target and target != self.case:
                self.switch(target)

    def serve(self) -> None:
        provider, models = "opencode-go", {"fast": "deepseek-v4.1-flash", "smart": "deepseek-v4.1-flash"}
        self.emit({"type": "hello", "protocol_version": 1, "provider": provider, "models": models,
                   "role": "watch", "approval_mode": "ask", "session": "", "commands": [],
                   "effort": "", "location": f"стенд · {ROUND}"})
        start = self.pick_running() or next((n for n in reversed(all_names()) if status(n) != "waiting"), "")
        if start:
            self.switch(start)
        else:
            self.emit(note(f"Раунд **{ROUND}**: прогонов пока нет. Жду первый кейс…\n\n{self.listing()}"))
        threading.Thread(target=self.read_input, daemon=True).start()
        while True:
            self.tick()
            time.sleep(POLL)


if __name__ == "__main__":
    if "--session-op" in sys.argv:
        session_op()
    else:
        OUT.mkdir(parents=True, exist_ok=True)
        Watch().serve()
