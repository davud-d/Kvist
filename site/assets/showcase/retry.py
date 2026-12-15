# -*- coding: utf-8 -*-
"""Re-record a job until a run is clean: the turn ended, the request arrived intact, at most two
slips the run corrected itself (see BENIGN), and nothing worse.

    SHOWCASE_WORK=/tmp/kvist-showcase python3 retry.py <display> <frontend> <workspace-name> <prompt-key> <lang> [attempts]

Each attempt starts from a fresh workspace (fixtures.py plus a project .venv with
the office libraries). Workspaces go under $SHOWCASE_WORK/kvist/ — the parent's
name shows in Glass's status line — and recordings under $SHOWCASE_WORK/out/.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("SHOWCASE_WORK", "/tmp/kvist-showcase"))
# What a showcase run may contain besides clean steps: a slip the run corrected itself —
# shell syntax the sandbox refuses, or a probe that exits nonzero. Not a stuck loop, not an
# unanswered question, not a refusal of the work itself.
MAX_STUMBLES = 2
BENIGN = r"shell operator|Command exited with code|Executable not found before process creation|for 'sh' only|clustered Python option"

NAMES = {
    "en-deck": "petal-q3", "en-report": "coffee-sales", "en-papers": "paperwork", "en-landing": "birch-cafe",
    "ru-deck": "пион-итоги", "ru-report": "продажи-кофеен", "ru-papers": "бумаги", "ru-landing": "кофейня-берёза",
}


def fresh_workspace(key: str) -> Path:
    target = WORK / "kvist" / NAMES[key]
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        subprocess.run([sys.executable, str(HERE / "fixtures.py"), tmp], check=True)
        shutil.move(str(Path(tmp) / key), str(target))
    # The system interpreter: the sandbox trusts /usr, and a venv built from one under
    # /usr/local would have every launcher in it refused.
    subprocess.run(["/usr/bin/python3", "-m", "venv", str(target / ".venv")], check=True)
    subprocess.run([str(target / ".venv/bin/pip"), "install", "-q", "--disable-pip-version-check",
                    "python-pptx", "openpyxl", "matplotlib", "pillow"], check=True)
    return target


def typed_as_meant(ws: Path, prompt: str) -> bool:
    """xdotool can drop characters under load (Cyrillic especially); the run must have read the real request."""
    for path in ws.glob(".kvist/sessions/*.events.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)["event"]
            if event["type"] == "user":
                return " ".join(event["text"].split()) == " ".join(prompt.split())
    return False


def clean(ws: Path, out: Path, prompt: str) -> tuple[bool, str]:
    if not typed_as_meant(ws, prompt):
        return False, "the request arrived garbled"
    marks = out / "timeline.json"
    if not marks.is_file():
        return False, "the recording was cut off before it wrote its timeline"
    timeline = json.loads(marks.read_text())
    report = subprocess.run([sys.executable, str(HERE / "review.py"), str(ws)], capture_output=True, text=True).stdout
    stumbles = [line for line in report.splitlines() if line.startswith(("  FAIL", "  EXIT"))]
    benign = all(re.search(BENIGN, line) for line in stumbles)
    stopped = "Agent stopped" in report or "FINAL:" not in report
    return timeline["status"] == "ended" and not stopped and len(stumbles) <= MAX_STUMBLES and benign, report


def main() -> int:
    display, frontend, name, key, lang = sys.argv[1:6]
    attempts = int(sys.argv[6]) if len(sys.argv) > 6 else 4
    prompt = json.loads((HERE / "prompts.json").read_text(encoding="utf-8"))[key]
    for attempt in range(1, attempts + 1):
        ws = fresh_workspace(key)
        out = WORK / "out" / name
        shutil.rmtree(out, ignore_errors=True)
        env = dict(os.environ, REC_DISPLAY=f":{display}")
        subprocess.run([sys.executable, str(HERE / "record.py"), frontend, str(ws), prompt, str(out), lang], env=env)
        ok, report = clean(ws, out, prompt)
        print(f"{name} attempt {attempt}: {'CLEAN' if ok else 'not clean'}", flush=True)
        if ok:
            return 0
        kept = WORK / "failed" / f"{name}-a{attempt}"
        shutil.rmtree(kept, ignore_errors=True)
        kept.mkdir(parents=True)
        (kept / "review.txt").write_text(report)
        if (out / "timeline.json").is_file():
            shutil.copy(out / "timeline.json", kept / "timeline.json")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
