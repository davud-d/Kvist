# -*- coding: utf-8 -*-
"""Retake a clean run's typing on a quiet machine, to stand in for the recording's own.

    REC_DISPLAY=:97 KVIST_CONFIG_DIR=<dir> python3 retype.py <frontend> <workspace> <out-dir> <prompt-key> [en|ru]

Kitty draws in software on a private X server. With other recordings running beside it,
the interface redrew every few hundred milliseconds and the request appeared in chunks of
three or four letters, though the keys went in one by one. Only the typing is retaken:
the run's workspace steps aside, a fresh copy of its starting folder takes the same path
(the path is on screen), the same interface gets the same request at the same rhythm, and
the recording stops before Enter. build.py then cuts the typing from <out-dir>/typing.mp4
and everything from Enter on from the run's own raw.mp4.

Writes <out-dir>/typing.mp4 and <out-dir>/typing.json (seconds from the start of that video).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import record

HERE = Path(__file__).resolve().parent


def typed_request(workspace: Path) -> str:
    """The request as the run received it: what the retake must type, letter for letter."""
    for item in record.journal(workspace):
        if item["event"]["type"] == "user":
            return item["event"]["text"]
    raise SystemExit(f"{workspace}: no request in the session journal")


def main() -> int:
    frontend, workspace, out, key = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]), sys.argv[4]
    lang = sys.argv[5] if len(sys.argv) > 5 else "en"
    prompt = typed_request(workspace)
    aside = workspace.with_name(workspace.name + ".run")
    workspace.rename(aside)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, str(HERE / "fixtures.py"), tmp], check=True)
            shutil.move(str(Path(tmp) / key), str(workspace))
        rec = record.Session(frontend, workspace, out, lang, "typing.mp4")
        marks = {"type_start": rec.mark()}
        record.type_into(rec.keys, prompt)
        marks["type_end"] = rec.mark()
        # Where the run pressed Enter, 0.6 s after its last key; the cut joins the run there.
        marks["enter"] = round(marks["type_end"] + 0.6, 2)
        time.sleep(1.2)
        marks["end"] = rec.mark()
        rec.stop()
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        aside.rename(workspace)
    (out / "typing.json").write_text(json.dumps(marks, indent=1))
    print(json.dumps(marks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
