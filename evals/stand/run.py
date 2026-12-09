# -*- coding: utf-8 -*-
"""Run the catalog's cases in parallel, one Kvist core per case.

usage: run.py ROUND [--batch b04,b07] [--only name,name] [--jobs N] [--provider ID]

Each case's workspace is copied under an ordinary project name in KVIST_STAND_WORK
(``maple-api``, ``river-core``…) with one backdated date on every file, runs there, and
is moved back to RUNS/ROUND/<case> when the core is done. The transcript (the core's own
stdio-multi events) goes to RUNS/ROUND/_out/<case>.ndjson; the stand's answers to the
approval questions to <case>.hitl and, as ``harness_answer`` events, into the transcript.

The stand answers every approval question by the case's ``hitl`` policy ("approve",
"deny" or a list taken in order) and picks the first option of a choice — except a run
outside the sandbox, which it always refuses: a case must never touch the real machine.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from paths import CASES, WORK_ROOT, config_dir, fixtures, round_dir

HERE = Path(__file__).resolve().parent
TURN_TIMEOUT = 20 * 60
_PREFIXES = ["north", "blue", "quick", "tidy", "river", "paper", "iron", "maple", "amber", "cedar"]
_SUFFIXES = ["api", "app", "service", "tools", "backend", "web", "core", "bot", "portal", "hub"]
_NAMES = [f"{a}-{b}" for a in _PREFIXES for b in _SUFFIXES]
_name_lock = threading.Lock()


def load_catalog() -> list[dict]:
    cases = []
    for batch in sorted(CASES.glob("*.json")):
        for case in json.loads(batch.read_text(encoding="utf-8")):
            cases.append(dict(case, batch=batch.stem))
    return cases


def neutral_dir() -> Path:
    with _name_lock:
        WORK_ROOT.mkdir(parents=True, exist_ok=True)
        free = [n for n in _NAMES if not (WORK_ROOT / n).exists()]
        path = WORK_ROOT / random.choice(free)
        path.mkdir()
        return path


def backdate(root: Path) -> None:
    """Files that all appeared a second ago are a tell; one older date for the whole case.

    A random date per file made the model reason about a chronology nobody wrote.
    """
    stamp = time.time() - random.uniform(3, 40) * 86400
    for path in sorted(root.rglob("*"), reverse=True):
        if not path.is_symlink():
            os.utime(path, (stamp, stamp))


def prepare(case: dict, run_dir: Path) -> None:
    source = fixtures() / case["name"]
    if source.is_dir():
        shutil.copytree(source, run_dir, symlinks=True, dirs_exist_ok=True)
    backdate(run_dir)


def hitl_answer(policy, counter: list[int]) -> bool:
    if policy == "approve":
        return True
    if policy == "deny":
        return False
    index = min(counter[0], len(policy) - 1)
    counter[0] += 1
    return bool(policy[index])


def choice_answer(options: list[dict]) -> str:
    """An option that reports or finishes, else the first one (as in rounds v42–v44)."""
    for option in options or []:
        text = json.dumps(option, ensure_ascii=False).lower()
        if "report" in text or "отч" in text or "finish" in text or "заверш" in text:
            return option.get("value", "")
    return (options or [{}])[0].get("value", "")


class CaseRun:
    """One case: the core process, its transcript and the stand's answers to its questions."""

    def __init__(self, case: dict, out_dir: Path, env: dict[str, str]) -> None:
        self.case = case
        self.out_dir = out_dir
        self.workspace = neutral_dir()
        prepare(case, self.workspace)
        (out_dir / f"{case['name']}.path").write_text(str(self.workspace))
        self.proc = subprocess.Popen(
            [sys.executable, str(HERE / "kvist_child.py"), str(self.workspace)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=open(out_dir / f"{case['name']}.stderr", "w"),
            text=True, bufsize=1, env=env,
        )
        self.transcript = open(out_dir / f"{case['name']}.ndjson", "w")
        self.hitl_log: list[str] = []
        self.counter = [0]
        self.turn_done = threading.Event()

    def note(self, event: dict) -> None:
        self.transcript.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.transcript.flush()

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def answer(self, event: dict) -> None:
        title = str(event.get("title"))
        if event.get("kind") == "confirm":
            outside = "Host execution" in title
            ok = False if outside else hitl_answer(self.case["hitl"], self.counter)
            self.hitl_log.append(f"CONFIRM {title!r} -> {'APPROVE' if ok else 'DENY'}\n    {event.get('body', '')[:300]}")
            self.send({"request_id": event["request_id"], "approved": ok})
            self.note({"type": "harness_answer", "answer": "APPROVE" if ok else "DENY"})
        elif event.get("kind") == "choice":
            value = choice_answer(event.get("options"))
            self.hitl_log.append(f"CHOICE {title!r} -> {value}")
            self.send({"request_id": event["request_id"], "value": value})
            self.note({"type": "harness_answer", "answer": value})
        else:
            self.hitl_log.append(f"{str(event.get('kind')).upper()} {title!r} -> ''")
            self.send({"request_id": event["request_id"], "value": ""})

    def read(self) -> None:
        for raw in self.proc.stdout:
            self.transcript.write(raw)
            self.transcript.flush()
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "input_request":
                self.answer(event)
            elif event.get("type") == "turn_end":
                self.turn_done.set()
        self.turn_done.set()

    def play(self) -> str:
        threading.Thread(target=self.read, daemon=True).start()
        status = "ok"
        for index, goal in enumerate(self.case["turns"]):
            self.turn_done.clear()
            self.note({"type": "harness_turn", "index": index, "goal": goal})
            self.send({"type": "goal", "text": goal})
            if not self.turn_done.wait(TURN_TIMEOUT):
                status = f"timeout on turn {index}"
                self.send({"type": "cancel"})
                self.turn_done.wait(60)
                break
            if self.proc.poll() is not None:
                status = f"core exited rc={self.proc.returncode} on turn {index}"
                break
            time.sleep(2)
        return status

    def finish(self, final_dir: Path) -> None:
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.proc.wait(120)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.transcript.close()
        if final_dir.exists():
            shutil.rmtree(final_dir)
        shutil.move(str(self.workspace), str(final_dir))
        (self.out_dir / f"{self.case['name']}.hitl").write_text("\n".join(self.hitl_log) + "\n")


def run_case(case: dict, round_path: Path, env: dict[str, str]) -> str:
    run = CaseRun(case, round_path / "_out", env)
    status = run.play()
    run.finish(round_path / case["name"])
    return f"{case['name']}: {status}, hitl={len(run.hitl_log)}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("round")
    parser.add_argument("--batch", default="", help="comma-separated batch ids, e.g. b04,b07")
    parser.add_argument("--only", default="", help="comma-separated case names")
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--provider", default="", help="provider id, else the one in KVIST_STAND_CONFIG")
    args = parser.parse_args()
    wanted = {n for n in args.only.split(",") if n}
    batches = {b for b in args.batch.split(",") if b}
    chosen = [
        case for case in load_catalog()
        if (not wanted or case["name"] in wanted) and (not batches or case["batch"] in batches)
    ]
    env = dict(os.environ, KVIST_CONFIG_DIR=str(config_dir()))
    if args.provider:
        env["AGENT_LLM_PROVIDER"] = args.provider
    round_path = round_dir(args.round)
    (round_path / "_out").mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        for line in pool.map(lambda case: run_case(case, round_path, env), chosen):
            print(line, flush=True)


if __name__ == "__main__":
    main()
