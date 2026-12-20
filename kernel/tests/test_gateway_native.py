# -*- coding: utf-8 -*-
"""The native gateway (``kvist-session --gateway``) in front of a stand-in core.

The stand-in waits, then sends ``hello`` and ``manifest`` as the real core does, and echoes each line it is sent.
Skipped when the crate is not built.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

BINARY = Path(__file__).resolve().parents[1] / "session-rs" / "target" / "release" / "kvist-session"
pytestmark = pytest.mark.skipif(not BINARY.is_file(), reason="kvist-session is not built")

FAKE_CORE = """
import json, os, sys, time
time.sleep(float(os.environ["FAKE_DELAY"]))
hello = {"type": "hello", "protocol_version": 1, "session": os.environ["FAKE_SESSION"], "has_checkpoint": False,
         "role": os.environ.get("FAKE_ROLE", "coder")}
print(json.dumps(hello), flush=True)
print(json.dumps({"type": "manifest", "roles": ["coder"]}), flush=True)
for line in sys.stdin:
    if line.strip() == "steps":
        print(json.dumps({"type": "step", "call_id": "c1", "action_type": "replace_in_file",
                          "action_args": {"path": "a.py", "old_text": "x", "new_text": "y"}}), flush=True)
        print(json.dumps({"type": "step", "action_type": "end_session", "action_args": {}, "user_message": ""}), flush=True)
        print(json.dumps({"type": "echo", "text": os.environ.get("KVIST_TOOL_VIEW", "")}), flush=True)
        continue
    print(json.dumps({"type": "echo", "text": line.strip()}), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    config = tmp_path / "config"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(config))
    # A start creates the folder's own .kvist with its owner mark, as Space's `launch` does.
    launched = subprocess.run(
        [str(BINARY), "--workspace", str(workspace), "--session-op", "launch"], capture_output=True, text=True, check=True
    )
    session = json.loads(launched.stdout)["active_session"]
    core = tmp_path / "core.py"
    core.write_text(FAKE_CORE, encoding="utf-8")
    return {"config": config, "workspace": workspace, "session": session, "core": core}


def _run(home, *, role="coder", extra=(), delay=0.6, send="ping"):
    env = {**os.environ, "FAKE_DELAY": str(delay), "FAKE_SESSION": home["session"], "FAKE_ROLE": role}
    command = [
        str(BINARY), "--gateway", "--core-cmd", json.dumps([sys.executable, str(home["core"])]),
        "--workspace", str(home["workspace"]), "--frontend", "stdio-multi", *extra,
    ]
    started = time.perf_counter()
    process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    events: list[tuple[float, dict]] = []

    def read() -> None:
        for line in process.stdout:
            events.append((time.perf_counter() - started, json.loads(line)))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    process.stdin.write(send + "\n")
    process.stdin.flush()
    time.sleep(delay + 0.8)
    process.stdin.close()
    assert process.wait(10) == 0
    reader.join(5)
    return events


def test_the_first_start_passes_the_core_through_and_the_next_answers_at_once(home):
    first = _run(home)
    assert [event["type"] for _, event in first] == ["hello", "manifest", "echo"]
    assert first[0][0] > 0.5

    second = _run(home)
    # The core's own identical hello and manifest are dropped; what the frontend typed reached it before it was ready.
    assert [event["type"] for _, event in second] == ["hello", "manifest", "echo"]
    assert second[0][0] < 0.3
    assert second[0][1]["session"] == home["session"] and second[2][1]["text"] == "ping"


def test_a_core_that_answers_differently_corrects_the_early_hello(home):
    _run(home)
    events = _run(home, role="reader")
    types = [event["type"] for _, event in events]
    assert types == ["hello", "manifest", "hello", "echo"]
    assert events[0][1]["role"] == "coder" and events[2][1]["role"] == "reader"
    # The correction is what the next start says.
    assert _run(home, role="reader")[0][1]["role"] == "reader"


def test_a_resume_is_never_answered_early(home):
    _run(home, extra=("--wake",))
    events = _run(home, extra=("--wake", "--resume"))
    assert events[0][0] > 0.5


def test_a_foreign_folder_is_never_answered_early(home):
    _run(home)
    (home["workspace"] / ".kvist" / "owner").write_text("kvist-owner-v1 0 0\n", encoding="utf-8")
    events = _run(home)
    assert events[0][0] > 0.5


def test_tool_calls_reach_the_frontend_in_the_persons_words(home):
    events = [event for _, event in _run(home, send="steps")]
    step, echo = events[2], events[3]
    assert step == {"type": "step", "call_id": "c1", "tool": {
        "kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "a.py",
        "input": {"path": "a.py", "old_text": "x", "new_text": "y"}}}
    # The hidden end_session call never arrives, and the core was told the gateway translates.
    assert echo == {"type": "echo", "text": "native"}
    assert len(events) == 4
