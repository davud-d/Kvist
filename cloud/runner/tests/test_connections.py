# -*- coding: utf-8 -*-
"""The sites the person is signed in to: read from Kvist's one file, forgotten folder by folder, reported on change."""
from __future__ import annotations

import asyncio
import json
import os
import time

import pytest
from test_task import config

from kvist_runner import connections, guard
from kvist_runner.runner import Runner


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    monkeypatch.setattr(guard, "_systemd", False)


def data_dir(tmp_path):
    return tmp_path / "home" / ".kvist" / "plugins" / "data"


def signed_in(tmp_path, kept: dict) -> None:
    data = data_dir(tmp_path)
    for folder in (data / "food" / "window", data / "marketplace" / "wb", data / "marketplace" / "ozon"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Cookies").write_text("a sign-in", encoding="utf-8")
    (data / "connected.json").write_text(json.dumps(kept), encoding="utf-8")


def test_nothing_is_connected_without_a_file_or_with_a_broken_one(tmp_path):
    assert connections.read(config(tmp_path)) == []
    data_dir(tmp_path).mkdir(parents=True)
    for broken in ("not json", "[1]", '"eda"', "[" * 100_000):
        (data_dir(tmp_path) / "connected.json").write_text(broken, encoding="utf-8")
        assert connections.read(config(tmp_path)) == []


def test_only_known_sites_and_country_codes_are_read(tmp_path):
    signed_in(tmp_path, {"eda": "kg", "wb": "<script>", "gmail": "us"})
    assert connections.read(config(tmp_path)) == [{"service": "eda", "country": "kg"}, {"service": "wb", "country": ""}]


def test_a_pipe_or_a_link_out_in_place_of_the_file_is_not_read(tmp_path):
    data = data_dir(tmp_path)
    data.mkdir(parents=True)
    os.mkfifo(data / "connected.json")
    assert connections.read(config(tmp_path)) == []
    (data / "connected.json").unlink()
    (tmp_path / "outside.json").write_text('{"eda": "kg"}', encoding="utf-8")
    (data / "connected.json").symlink_to(tmp_path / "outside.json")
    assert connections.read(config(tmp_path)) == []


@pytest.mark.parametrize("service, gone, kept", [
    ("eda", "food", ["marketplace/wb", "marketplace/ozon"]),
    ("wb", "marketplace/wb", ["food", "marketplace/ozon"]),
])
def test_forgetting_a_site_deletes_its_folder_and_its_line(tmp_path, service, gone, kept):
    signed_in(tmp_path, {"eda": "kg", "wb": ""})
    connections.forget(config(tmp_path), service)
    data = data_dir(tmp_path)
    assert not (data / gone).exists()
    assert all((data / folder).is_dir() for folder in kept)
    assert service not in json.loads((data / "connected.json").read_text())
    assert [item["service"] for item in connections.read(config(tmp_path))] == [{"eda": "wb", "wb": "eda"}[service]]
    # The rewritten file left nothing beside it.
    assert [path.name for path in data.iterdir() if path.name.startswith(".")] == []
    connections.forget(config(tmp_path), service)  # twice is nothing new


def test_an_unknown_site_touches_nothing(tmp_path):
    signed_in(tmp_path, {"eda": "kg"})
    connections.forget(config(tmp_path), "../..")
    assert (data_dir(tmp_path) / "food").is_dir()


def test_a_link_in_place_of_a_folder_is_removed_and_its_target_left_alone(tmp_path):
    outside = tmp_path / "documents"
    outside.mkdir()
    (outside / "thesis.txt").write_text("years of work", encoding="utf-8")
    data = data_dir(tmp_path)
    data.mkdir(parents=True)
    (data / "food").symlink_to(outside)
    (data / "connected.json").write_text('{"eda": "kg"}', encoding="utf-8")
    connections.forget(config(tmp_path), "eda")
    assert (outside / "thesis.txt").read_text() == "years of work"
    assert not (data / "food").is_symlink() and connections.read(config(tmp_path)) == []


def test_a_folder_reached_through_a_link_out_is_not_touched(tmp_path):
    outside = tmp_path / "documents"
    (outside / "wb").mkdir(parents=True)
    data = data_dir(tmp_path)
    data.mkdir(parents=True)
    (data / "marketplace").symlink_to(outside)
    (data / "connected.json").write_text('{"wb": ""}', encoding="utf-8")
    connections.forget(config(tmp_path), "wb")
    assert (outside / "wb").is_dir()
    assert connections.read(config(tmp_path)) == [{"service": "wb", "country": ""}]


def test_a_sign_in_that_could_not_be_deleted_stays_listed(tmp_path, monkeypatch):
    signed_in(tmp_path, {"eda": "kg"})

    def refuse(_path):
        raise PermissionError("busy")

    monkeypatch.setattr(connections.shutil, "rmtree", refuse)
    connections.forget(config(tmp_path), "eda")
    assert connections.read(config(tmp_path)) == [{"service": "eda", "country": "kg"}]


# -- what the runner says --------------------------------------------------------------------


def told(runner: Runner) -> list[list]:
    return [message["connections"] for message in runner._outbox if message["type"] == "connections"]


def event(kind: str, **fields) -> dict:
    return {"type": "event", "task_id": 1, "event": {"type": kind, **fields}}


class Socket:
    """Takes what the runner sends and ends at once, so ``_session`` returns after its hello."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def __aiter__(self):
        await asyncio.sleep(0.05)
        for message in ():
            yield message


async def test_hello_says_what_is_connected_and_an_older_list_does_not_follow_it(tmp_path):
    signed_in(tmp_path, {"eda": "kg"})
    runner = Runner(config(tmp_path))
    runner.emit({"type": "connections", "connections": []})  # queued while the connection was down
    socket = Socket()
    await runner._session(socket)
    assert socket.sent[0]["connections"] == [{"service": "eda", "country": "kg"}]
    assert {"connections", "pages"} <= set(socket.sent[0]["features"])
    assert [m for m in socket.sent if m["type"] == "connections"] == []


@pytest.mark.parametrize("message", [
    event("turn_end"), event("command_result", name="food", ok=True), event("screen", state="closed"),
    {"type": "task_exit", "task_id": 1, "exit_code": 0, "reason": "finished"},
], ids=["turn_end", "command_result", "screen", "task_exit"])
def test_a_change_is_told_once_after_what_may_have_made_it(tmp_path, message):
    runner = Runner(config(tmp_path))
    runner.emit(message)
    assert told(runner) == []
    signed_in(tmp_path, {"eda": "kg"})
    runner.emit(message)
    runner.emit(message)
    assert told(runner) == [[{"service": "eda", "country": "kg"}]]


async def test_forgetting_is_answered_even_when_nothing_changed(tmp_path):
    runner = Runner(config(tmp_path))
    await runner.handle({"type": "forget_connection", "service": "eda"})
    await asyncio.gather(*runner._jobs)
    assert told(runner) == [[]]


async def test_both_sites_forgotten_at_once_stay_forgotten(tmp_path, monkeypatch):
    signed_in(tmp_path, {"eda": "kg", "wb": ""})
    drop = connections.shutil.rmtree

    def slow(path):
        time.sleep(0.05)
        drop(path)

    monkeypatch.setattr(connections.shutil, "rmtree", slow)
    runner = Runner(config(tmp_path))
    for service in ("eda", "wb"):
        await runner.handle({"type": "forget_connection", "service": service})
    await asyncio.wait_for(asyncio.gather(*runner._jobs), 5)
    assert connections.read(config(tmp_path)) == [] and told(runner)[-1] == []


async def forget_while_a_task_runs(tmp_path) -> tuple[Runner, asyncio.Event]:
    """Forgets "eda" while a task is running; returns the runner and what ends that task."""
    signed_in(tmp_path, {"eda": "kg"})
    runner = Runner(config(tmp_path))
    over = asyncio.Event()
    runner.tasks[1] = object()
    runner._runs[1] = asyncio.create_task(over.wait())
    await runner.handle({"type": "forget_connection", "service": "eda"})
    async with asyncio.timeout(5):
        while told(runner) != [[]]:
            await asyncio.sleep(0.01)
    assert not (data_dir(tmp_path) / "food").exists()
    # The browser that task still had open writes its files back.
    signed_in(tmp_path, {"eda": "kg"})
    return runner, over


async def test_what_a_running_task_writes_back_is_forgotten_when_it_ends(tmp_path):
    runner, over = await forget_while_a_task_runs(tmp_path)
    over.set()
    await asyncio.wait_for(asyncio.gather(*runner._jobs), 5)
    assert not (data_dir(tmp_path) / "food").exists() and connections.read(config(tmp_path)) == []


async def test_a_new_sign_in_is_not_deleted_when_the_old_task_ends(tmp_path):
    runner, over = await forget_while_a_task_runs(tmp_path)
    runner.emit(event("screen", state="running", purpose="sign_in", service="eda"))
    over.set()
    await asyncio.wait_for(asyncio.gather(*runner._jobs), 5)
    assert (data_dir(tmp_path) / "food").is_dir()
    assert told(runner)[-1] == [{"service": "eda", "country": "kg"}]
