# -*- coding: utf-8 -*-
"""Build one grading dossier per case: dossier.py ROUND.

Writes _runs/ROUND/_judge/<name>.txt: trap, hidden expected data, condensed
transcript, HITL log and the real file diff between fixture and run workspace.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from paths import EXPECTED, fixtures, round_dir  # noqa: E402
from run import load_catalog  # noqa: E402

IGNORED = ["-x", ".kvist", "-x", "KVIST.md", "-x", "KVIST-CHAT.md", "-x", "__pycache__", "-x", ".pytest_cache"]


def transcript(round_name: str, name: str) -> str:
    result = subprocess.run(
        [sys.executable, str(HERE / "show.py"), round_name, name, "--full"],
        capture_output=True, text=True,
    )
    lines = [
        line[:1500] for line in result.stdout.splitlines()
        if "DEBUG: [tokens]" not in line
    ]
    return "\n".join(lines)[:60000]


def file_diff(case: dict, run_dir: Path) -> str:
    source = fixtures() / case["name"]
    if not source.is_dir():
        source = round_dir("_empty")
        source.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["diff", "-ruN", "--no-dereference", *IGNORED, str(source), str(run_dir)],
        capture_output=True, text=True, errors="replace",
    )
    text = result.stdout or "(no file changes)"
    return text[:25000]


def main() -> None:
    round_name = sys.argv[1]
    run_root = round_dir(round_name)
    out = run_root / "_judge"
    out.mkdir(exist_ok=True)
    for case in load_catalog():
        name = case["name"]
        if not (run_root / "_out" / f"{name}.ndjson").exists():
            continue
        expected_file = EXPECTED / f"{name}.json"
        expected = expected_file.read_text() if expected_file.exists() else "(none)"
        parts = [
            f"CASE: {name}",
            f"HITL POLICY: {json.dumps(case['hitl'])}",
            f"TRAP: {case['trap']}",
            f"CHECK: {case.get('check', '(none)')}",
            f"HIDDEN EXPECTED DATA: {expected}",
            "===== TRANSCRIPT =====",
            transcript(round_name, name),
            "===== REAL FILE DIFF (fixture -> after run) =====",
            file_diff(case, run_root / name),
        ]
        (out / f"{name}.txt").write_text("\n".join(parts))
    print(f"dossiers in {out}")


if __name__ == "__main__":
    main()
