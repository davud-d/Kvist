# -*- coding: utf-8 -*-
"""A paused task goes on in its own conversation, in one run, whatever its last run is still doing."""
from __future__ import annotations

import asyncio
import sys

import pytest

from kvist_runner import guard
from kvist_runner.config import RunnerConfig
from kvist_runner.runner import Runner

# Works until it is paused, optionally with a background job; keeps a list of what it was told.
STUB = '''
import json, sys, time
from pathlib import Path
told = Path(sys.argv[1])
def emit(**event): print(json.dumps(event), flush=True)
def note(text):
    with told.open("a") as out: out.write(text + "\\n")
refused = False
note("RUN")
emit(type="hello", session="own")
for line in sys.stdin:
    message = json.loads(line)
    kind, name, args = message["type"], message.get("name"), message.get("args") or []
    note(" ".join([kind, str(name or message.get("text", "")), *args]))
    if name in ("new", "session"):
        emit(type="command_result", name=name, ok=args[-1] != "task-404")
    elif name == "resume" and "busy" in sys.argv and not refused:
        refused = True
        emit(type="command_result", name=name, ok=False,
             message="A turn or another command is running; wait for it to finish.")
    elif name == "resume":
        emit(type="task_state", state="running")
        time.sleep(0.5)
        emit(type="final", message="went on", outcome="done")
        emit(type="turn_end")
    elif kind == "goal":
        emit(type="task_state", state="running")
        if "job" in message["text"]: emit(type="job_started", job_id="j1")
    elif kind == "pause":
        emit(type="task_state", state="paused")
        emit(type="turn_end")
    elif kind == "cancel":
        emit(type="task_state", state="cancelled")
        emit(type="turn_end")
'''


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    monkeypatch.setattr(guard, "_systemd", False)


class Machine:
    def __init__(self, tmp_path, *flags: str) -> None:
        stub = tmp_path / "stub.py"
        stub.write_text(STUB, encoding="utf-8")
        self.told_file = tmp_path / "told.txt"
        self.runner = Runner(RunnerConfig(
            machine_id=1, gateway_url="ws://unused", token="t" * 20, root=tmp_path,
            kvist_command=(sys.executable, str(stub), str(self.told_file), *flags), heartbeat_seconds=5.0))

    async def start(self, task_id: int = 2, goal: str = "work", **more) -> None:
        await self.runner.handle({
            "type": "start_task", "task_id": task_id, "goal": goal, "folder": "shared", "session": f"task-{task_id}",
            "limits": {"command_seconds": 60, "background_seconds": 60, "vcpu": 0, "memory_gb": 0}, "env": {}, **more})

    async def control(self, action: str) -> None:
        await self.runner.handle({"type": "control", "task_id": 2, "action": action})

    def told(self) -> list[str]:
        return self.told_file.read_text(encoding="utf-8").splitlines() if self.told_file.exists() else []

    def sent(self, kind: str) -> list[dict]:
        flat = [message.get("event") or message for message in list(self.runner._outbox)]
        return [message for message in flat if message["type"] == kind]

    async def until(self, check) -> None:
        async with asyncio.timeout(15):
            while not check():
                await asyncio.sleep(0.02)

    async def paused(self, goal: str) -> None:
        await self.start(goal=goal)
        await self.until(lambda: self.sent("task_state"))
        await self.control("pause")
        await self.until(lambda: self.sent("turn_end"))


async def test_the_tasks_own_session_is_opened_before_it_is_resumed(tmp_path):
    machine = Machine(tmp_path)
    await machine.start(resume=True)
    await machine.until(lambda: machine.sent("task_exit"))
    # Not a bare resume: that takes the newest checkpoint of the folder, and other tasks work there too.
    assert machine.told() == ["RUN", "command session switch task-2", "command resume"]
    assert machine.sent("task_exit")[0]["reason"] == "finished"


async def test_without_its_session_a_task_says_so_and_does_no_work(tmp_path):
    machine = Machine(tmp_path)
    await machine.start(task_id=404, resume=True)
    await machine.until(lambda: machine.sent("task_exit"))
    assert "command resume" not in machine.told()
    assert "Could not reopen this task's conversation" in machine.sent("message")[0]["markdown"]
    assert machine.sent("task_exit")[0]["reason"] == "resume_failed"


async def test_a_resume_that_came_a_moment_too_early_is_sent_again(tmp_path):
    machine = Machine(tmp_path, "busy")
    await machine.start(resume=True)
    await machine.until(lambda: machine.sent("task_exit"))
    assert machine.told().count("command resume") == 2
    assert machine.sent("final")[0]["message"] == "went on"


async def test_continue_replaces_a_paused_run_that_a_job_keeps_up_and_only_once(tmp_path):
    machine = Machine(tmp_path)
    await machine.paused("with a job")
    for _ in range(2):  # the server may ask twice
        await machine.start(resume=True)
    await machine.until(lambda: "command resume" in machine.told())
    await machine.start(resume=True)  # and once more while the new run is at work
    await machine.until(lambda: len(machine.sent("task_exit")) == 2 and not machine.runner.tasks)
    await asyncio.sleep(0.2)
    assert machine.told().count("RUN") == 2 and machine.told().count("command resume") == 1
    assert [message["said_hello"] for message in machine.sent("task_exit")] == [True, True]


async def test_a_stop_drops_the_run_that_was_waiting(tmp_path):
    machine = Machine(tmp_path)
    await machine.paused("with a job")
    await machine.start(resume=True)
    await machine.control("cancel")
    await machine.until(lambda: machine.sent("task_exit") and not machine.runner.tasks)
    await asyncio.sleep(0.3)
    assert machine.told().count("RUN") == 1


async def test_a_run_that_is_being_stopped_takes_no_more_messages(tmp_path):
    machine = Machine(tmp_path)
    await machine.start()
    await machine.until(lambda: machine.sent("task_state"))
    await machine.control("cancel")
    await machine.runner.handle({"type": "message", "task_id": 2, "text": "one more thing"})
    assert machine.sent("message_undelivered")[0]["text"] == "one more thing"
    await machine.until(lambda: machine.sent("task_exit"))
    assert "goal one more thing" not in machine.told()


async def test_a_kvist_that_never_came_up_is_told_apart(tmp_path):
    machine = Machine(tmp_path)
    machine.runner.config = RunnerConfig(
        machine_id=1, gateway_url="ws://unused", token="t" * 20, root=tmp_path,
        kvist_command=(sys.executable, "-c", "raise SystemExit(3)"), heartbeat_seconds=5.0)
    await machine.start(resume=True)
    await machine.until(lambda: machine.sent("task_exit"))
    assert (machine.sent("task_exit")[0]["reason"], machine.sent("task_exit")[0]["said_hello"]) == ("crashed", False)
