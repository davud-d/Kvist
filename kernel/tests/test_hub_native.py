# -*- coding: utf-8 -*-
"""The hub (``kvist-session --hub``): several windows on one session, and the live list of all of them.

A stand-in core takes the place of the real one; the hub, the gateways and their sockets are the real programs. Each
test has a runtime folder and a config folder of its own, so it never meets the hub of the person who runs it.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

BINARY = Path(__file__).resolve().parents[1] / "session-rs" / "target" / "release" / "kvist-session"
pytestmark = [
    pytest.mark.skipif(not BINARY.is_file(), reason="kvist-session is not built"),
    pytest.mark.skipif(os.name != "posix", reason="the hub listens on a Unix socket"),
]

FAKE_CORE = """
import json, os, sys

def say(**event):
    print(json.dumps(event), flush=True)

arguments = sys.argv[1:]
session = arguments[arguments.index("--open-session") + 1]
journal = os.path.join(arguments[arguments.index("--workspace") + 1], ".kvist", "sessions", session + ".events.jsonl")
turn = 0
with open(os.environ["FAKE_STARTS"], "a") as starts:
    starts.write(session + "\\n")

def record(event):
    with open(journal, "a") as out:
        out.write(json.dumps({"seq": record.seq, "turn": turn, "ts": 1.0, "event": event}) + "\\n")
    record.seq += 1
record.seq = 1

say(type="hello", protocol_version=1, session=session, has_checkpoint=False, effort="medium", window=os.environ.get("WINDOW", ""))
say(type="manifest", roles=["coder"])
print("a word on stderr", file=sys.stderr, flush=True)

def end():
    record({"type": "turn_end"})
    say(type="turn_end")

for line in sys.stdin:
    message = json.loads(line)
    if "request_id" in message:
        say(type="answered", approved=message.get("approved"))
        if message["request_id"] == "d1":
            say(type="command_result", name="theme", ok=True, message="", effects={"cancelled": True})
        else:
            end()
        continue
    if message["type"] == "command" and message["name"] == "effort":
        say(type="command_result", name="effort", ok=True, message="set", effects={"effort": message["args"][0]})
        continue
    if message["type"] == "command" and message["name"] == "worktree":
        copy = None if message["args"] == ["drop"] else {"path": "/copy", "branch": "b"}
        say(type="command_result", name="worktree", ok=True, message="", effects={"worktree": copy})
        continue
    if message["type"] == "command" and message["name"] == "restart":
        say(type="command_result", name="restart", ok=True, message="", effects={"restart": {"switch": "@restart"}})
        continue
    if message["type"] == "command":
        say(type="input_request", request_id="d1", kind="choice", title="Pick", body="", options=[])
        continue
    if message["type"] == "cancel":
        end()
        continue
    turn += 1
    record({"type": "user", "text": message["text"]})
    say(type="task_state", state="running", reason="")
    say(type="step", call_id="c1", action_type="run_shell", action_args={"command": ["npm", "test"]}, purpose="Check the tests")
    if message["text"] == "ask":
        say(type="input_request", request_id="q1", kind="confirm", title="Run it?", body="", options=None)
    elif message["text"] != "long":
        record({"type": "final", "message": "done " + message["text"]})
        say(type="final", message="done " + message["text"])
        end()
"""


class Program:
    """A gateway or a list of agents: its lines arrive on a thread, so a wait can time out."""

    def __init__(self, command: list[str], env: dict[str, str]) -> None:
        self.process = subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        self.events: queue.Queue[dict] = queue.Queue()
        self.seen: list[dict] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.events.put(json.loads(line))

    def send(self, **message) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def until(self, wanted, seconds: float = 10.0) -> dict:
        """The next event that fits (a type, or a test of the event)."""
        fits = (lambda event: event.get("type") == wanted) if isinstance(wanted, str) else wanted
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self.events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"never came; seen: {self.seen[-8:]}") from None
            self.seen.append(event)
            if fits(event):
                return event

    def quiet(self, seconds: float = 0.4) -> list[dict]:
        """Everything that comes within a while."""
        time.sleep(seconds)
        found = []
        while not self.events.empty():
            found.append(self.events.get())
        return found

    def close(self) -> int:
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        return self.process.wait(10)


class Place:
    def __init__(self, tmp_path: Path, runtime: Path) -> None:
        self.workspace = tmp_path / "workspace"
        self.workspace.mkdir()
        self.starts = tmp_path / "starts"
        self.starts.touch()
        self.core = tmp_path / "core.py"
        self.core.write_text(FAKE_CORE, encoding="utf-8")
        self.runtime = runtime
        self.env = {
            **{name: value for name, value in os.environ.items() if not name.startswith(("KVIST_", "AGENT_"))},
            "KVIST_CONFIG_DIR": str(tmp_path / "config"), "XDG_RUNTIME_DIR": str(runtime), "KVIST_ZYGOTE": "0",
            "FAKE_STARTS": str(self.starts), "KVIST_HUB_IDLE_SECONDS": "2",
        }
        self.programs: list[Program] = []

    def _start(self, flag: str, extra: list[str], env: dict[str, str]) -> Program:
        command = [str(BINARY), flag, "--core-cmd", json.dumps([sys.executable, str(self.core)]),
                   "--workspace", str(self.workspace), "--frontend", "stdio-multi", *extra]
        self.programs.append(Program(command, {**self.env, **env}))
        return self.programs[-1]

    def window(self, session: str | None = None, **env: str) -> Program:
        return self._start("--gateway", ["--agents", *(["--open-session", session] if session else [])], env)

    def agents(self) -> Program:
        return self._start("--agents", [], {})

    def cores_started(self) -> list[str]:
        return self.starts.read_text(encoding="utf-8").split()

    def sockets(self) -> list[Path]:
        return list((self.runtime / "kvist").glob("hub*.sock"))


@pytest.fixture
def place(tmp_path):
    # A socket's path is at most about a hundred bytes, which pytest's own folders can pass.
    runtime = Path(tempfile.mkdtemp(prefix="kvh-", dir="/tmp"))
    made = Place(tmp_path, runtime)
    yield made
    for program in made.programs:
        program.close()
    deadline = time.monotonic() + 15
    while made.sockets() and time.monotonic() < deadline:
        time.sleep(0.05)
    left = made.sockets()
    shutil.rmtree(runtime)
    assert not left, "the hub did not leave after its last session"


def row_of(session: str, **fields):
    def fits(event: dict) -> bool:
        rows = [row for row in event.get("agents", []) if row["session"] == session]
        return bool(rows) and all(rows[0][key] == value for key, value in fields.items())
    return fits


def row(event: dict, session: str) -> dict:
    return next(row for row in event["agents"] if row["session"] == session)


def test_two_windows_at_once_get_two_sessions(place):
    one, two = place.window(), place.window()
    first, second = one.until("hello")["session"], two.until("hello")["session"]
    assert first != second
    assert sorted(place.cores_started()) == sorted([first, second])


def test_a_second_window_joins_the_running_core_and_both_see_everything(place):
    one = place.window()
    session = one.until("hello")["session"]
    one.send(type="goal", text="first")
    one.until("turn_end")
    one.send(type="goal", text="ask")
    one.until("input_request")

    two = place.window(session)
    two.until("hello")
    history = two.until("history")["events"]
    # The finished turn comes from the journal, the running one from the hub: nothing twice.
    assert [event.get("text") or event.get("message") for event in history] == ["first", "done first", None]
    assert two.until("user") == {"type": "user", "text": "ask", "live": True}
    assert two.until("step")["tool"]["purpose"] == "Check the tests"
    assert two.until("input_request")["request_id"] == "q1"

    two.send(request_id="q1", approved=True)
    assert one.until("input_closed")["reason"] == "answered"
    for window in (one, two):
        assert window.until("answered")["approved"] is True
        window.until("turn_end")
    # The slower answer goes nowhere.
    one.send(request_id="q1", approved=False)
    assert one.quiet() == []

    two.send(type="goal", text="from two")
    assert one.until("user")["text"] == "from two"
    assert one.until("final")["message"] == "done from two"
    assert two.until("final")["message"] == "done from two"
    assert "user" not in [event["type"] for event in two.seen[-3:]]
    assert place.cores_started() == [session]


def test_the_work_goes_on_without_its_window_and_the_list_says_so(place):
    agents = place.agents()
    agents.until("agents")
    one = place.window()
    session = one.until("hello")["session"]
    one.send(type="goal", text="ask")
    asking = row(agents.until(row_of(session, state="needs_you")), session)
    assert asking["question"] == "Run it?" and asking["windows"] == 1
    # Nobody has named it yet: its first message stands for a title.
    assert asking["title"] == "ask"
    assert asking["doing"]["purpose"] == "Check the tests" and "input" not in asking["doing"]
    one.close()
    agents.until(row_of(session, windows=0, state="needs_you"))

    # Answered from the list, with no window at all.
    agents.send(op="send", workspace=str(place.workspace), session=session, message={"request_id": "q1", "approved": True})
    assert row(agents.until(row_of(session, state="ready")), session)["unseen"] is True

    two = place.window(session)
    two.until("history")
    agents.until(row_of(session, unseen=False, windows=1))
    assert place.cores_started() == [session]


def test_a_message_from_the_list_reaches_the_window_and_the_preview(place):
    one = place.window()
    session = one.until("hello")["session"]
    agents = place.agents()
    agents.until(row_of(session, state="ready"))
    agents.send(op="watch", workspace=str(place.workspace), session=session)
    agents.until("watching")
    agents.send(op="send", workspace=str(place.workspace), session=session, message={"type": "goal", "text": "hello"})
    assert one.until("user")["text"] == "hello"
    assert one.until("final")["message"] == "done hello"
    final = agents.until(lambda event: event.get("type") == "watched" and event["event"]["type"] == "final")
    assert final["session"] == session and final["event"]["message"] == "done hello"
    # A preview is nobody's window.
    assert row(agents.until(row_of(session, state="ready")), session)["windows"] == 1


def test_a_commands_dialog_is_its_windows_and_its_effect_everybodys(place):
    one = place.window()
    session = one.until("hello")["session"]
    two = place.window(session)
    two.until("manifest")
    one.send(type="command", name="theme", args=[])
    one.until("input_request")
    assert two.quiet() == []
    # Its window goes away with the question open: the core hears a "no".
    one.close()
    assert two.until("answered")["approved"] is False
    three = place.window(session)
    three.until("manifest")
    three.send(type="command", name="effort", args=["high"])
    three.until("command_result")
    corrected = two.until("hello")
    assert corrected["effort"] == "high" and "command_result" not in [event["type"] for event in two.seen]


def test_a_copy_of_the_project_is_told_to_every_window_and_the_list(place):
    one = place.window()
    session = one.until("hello")["session"]
    two = place.window(session)
    two.until("manifest")
    agents = place.agents()
    agents.until(row_of(session, worktree=False, used=False))
    one.send(type="command", name="worktree", args=["on"])
    assert two.until("hello")["worktree"]["path"] == "/copy"
    # Nothing was said in it, but there is something to come back to.
    agents.until(row_of(session, worktree=True, used=True))
    one.send(type="command", name="worktree", args=["drop"])
    assert two.until("hello")["worktree"] is None
    agents.until(row_of(session, worktree=False))


def test_moving_to_another_session_is_the_windows_own_business(place):
    one = place.window()
    session = one.until("hello")["session"]
    for command, effects in (
        ({"name": "new", "args": []}, {"open": {"session": None}}),
        ({"name": "session", "args": ["switch", "other"]}, {"open": {"session": "other"}}),
        ({"name": "session", "args": []}, {"agents": True}),
        ({"name": "resume", "args": []}, {"agents": True}),
    ):
        one.send(type="command", **command)
        assert one.until("command_result")["effects"] == effects
    assert place.cores_started() == [session]


def test_a_restart_in_one_window_keeps_the_other(place):
    one = place.window()
    session = one.until("hello")["session"]
    one.send(type="goal", text="first")
    one.until("turn_end")
    two = place.window(session)
    two.until("history")
    one.send(type="command", name="restart", args=[])
    one.until("command_result")
    assert one.process.wait(10) == 0
    two.send(type="goal", text="again")
    assert two.until("final")["message"] == "done again"
    # The conversation is already on its screen: only the first join told it.
    assert [event["type"] for event in two.seen].count("history") == 1
    assert place.cores_started() == [session, session]


def test_a_pinned_session_stays_pinned_for_the_next_list(place):
    one = place.window()
    session = one.until("hello")["session"]
    agents = place.agents()
    agents.until(row_of(session, pinned=False))
    agents.send(op="pin", workspace=str(place.workspace), session=session, on=True)
    agents.until(row_of(session, pinned=True))
    place.agents().until(row_of(session, pinned=True))


def test_a_session_on_the_disk_is_listed_and_an_untouched_one_is_not(place):
    one = place.window()
    untouched = one.until("hello")["session"]
    one.close()
    document = {"version": 1, "session": "older", "updated_at": 5.0, "title": "An older one", "session_history": [{"goal": "g"}]}
    folder = place.workspace / ".kvist" / "sessions"
    (folder / "older.json").write_text(json.dumps(document), encoding="utf-8")
    agents = place.agents()
    listed = agents.until(row_of("older", state="inactive", title="An older one"))
    if untouched in [row["session"] for row in listed["agents"]]:
        agents.until(lambda event: untouched not in [row["session"] for row in event.get("agents", [])])
    assert not (folder / f"{untouched}.json").exists()


def test_an_unknown_session_is_said_and_a_new_one_opened(place):
    one = place.window("nothere")
    assert "nothere" in one.until("error")["message"]
    assert one.until("hello")["session"] != "nothere"


def test_the_core_gets_the_environment_of_its_window(place):
    one, two = place.window(WINDOW="one"), place.window(WINDOW="two")
    assert one.until("hello")["window"] == "one"
    assert two.until("hello")["window"] == "two"


def test_without_a_hub_the_window_runs_its_own_core(place):
    (place.runtime / "kvist").mkdir(mode=0o755)
    (place.runtime / "kvist").chmod(0o755)
    folder = place.workspace / ".kvist" / "sessions"
    subprocess.run([str(BINARY), "--workspace", str(place.workspace), "--session-op", "launch"], env=place.env, check=True, capture_output=True)
    session = next(folder.glob("chat-*.json")).stem
    one = place.window(session)
    assert one.until("hello")["session"] == session
    one.send(type="goal", text="alone")
    assert one.until("final")["message"] == "done alone"
    # A new window gets a session of its own here too, not the folder's last one.
    assert place.window().until("hello")["session"] != session
