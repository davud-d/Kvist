# -*- coding: utf-8 -*-
"""An in-flight user process stays attached to one machine across migration and recovery."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import make_machine, make_task, make_user

from kvist_cloud.db import make_session_factory, session_scope
from kvist_cloud.models import Machine, MachineStatus, Task, TaskStatus
from kvist_cloud.providers import ProviderError
from kvist_cloud.providers.fleet import Fleet, reservations
from kvist_cloud.providers.rebalance import Rebalancer

UUID = "a8185846-d78f-4d77-a287-e4baaca2462c"


class Host:
    def __init__(self, name, load, owner):
        self.name = name
        self.load = load
        self.owner = owner
        self.calls = []
        self.budget = [8, 16, 200, 12, 180]

    async def _call(self, request, timeout):
        op = request["op"]
        self.calls.append(op)
        if op == "pressure":
            return json.dumps([self.name, self.load])
        if op == "capacity":
            return json.dumps(self.budget)
        if op == "identity":
            return self.owner
        if op == "check":
            return "missing"
        assert op == "migrate"
        assert request["hostname"] == "east.example" and request["uuid"] == UUID
        return self.migrate()

    async def sleep(self, ref):
        self.calls.append(("sleep", ref))


@pytest.fixture
def cluster(tmp_path, engine):
    directory = tmp_path / "workers"
    directory.mkdir()
    (directory / "east.ssh").touch()
    pool = Fleet(make_session_factory(engine), directory)
    balance = Rebalancer(pool, SimpleNamespace(responsive=AsyncMock(return_value=True)))
    balance.config.write_text(json.dumps({"@local": "home.example", "east": "east.example"}))
    home, east = Host("home.example", 1.2, UUID), Host("east.example", 0.1, "missing")
    pool._node = {"": home, "east": east}.__getitem__
    with session_scope(pool.sessions) as db:
        user = make_user(db)
        row = make_machine(db, user)
        row.provider, row.provider_ref = "libvirt", "kvist-1"
        row.status, row.connected = MachineStatus.AWAKE, True
        make_task(db, user, row)
    return SimpleNamespace(pool=pool, balance=balance, home=home, east=east, token=row.token_hash)


async def test_live_move_reserves_both_and_keeps_task_and_identity(cluster):
    def move():
        with session_scope(cluster.pool.sessions) as db:
            assert reservations(db) == {"": [2, 4, 10], "east": [2, 4, 10]}
            assert db.get(Machine, 1).provider_ref == "kvist-1"
        cluster.home.owner, cluster.east.owner = "missing", UUID
        return "moved"

    cluster.home.migrate = move
    await cluster.balance.once()
    with session_scope(cluster.pool.sessions) as db:
        row, task = db.get(Machine, 1), db.get(Task, 1)
        assert row.connected and row.token_hash == cluster.token and row.status == MachineStatus.AWAKE
        assert row.provider_ref == "east:kvist-1" and not row.migration_ref
        assert task.machine_id == 1 and task.status == TaskStatus.RUNNING
        assert reservations(db) == {"east": [2, 4, 10]}
    await cluster.pool.sleep("kvist-1")
    assert cluster.east.calls[-1] == ("sleep", "kvist-1")
    cluster.home.load, cluster.east.load = 0.1, 1.2
    await cluster.balance.once()
    assert "migrate" not in cluster.east.calls


async def test_unknown_result_blocks_deletion_and_recovers_without_second_copy(cluster):
    def disconnect():
        raise ProviderError("lost reply")

    cluster.home.migrate = disconnect
    with pytest.raises(ProviderError, match="lost reply"):
        await cluster.balance.once()
    with pytest.raises(ProviderError, match="ownership"):
        await cluster.pool.delete("kvist-1")
    cluster.east.owner = UUID
    restarted = Rebalancer(cluster.pool, cluster.balance.gateway)
    await restarted.once()
    with session_scope(cluster.pool.sessions) as db:
        assert db.get(Machine, 1).migration_ref == "east:kvist-1"
    cluster.home.owner = "missing"
    cluster.east.owner = "wrong"
    await restarted.once()
    with session_scope(cluster.pool.sessions) as db:
        assert db.get(Machine, 1).provider_ref == "kvist-1"
    cluster.east.owner = UUID
    await restarted.once()
    with session_scope(cluster.pool.sessions) as db:
        assert db.get(Machine, 1).provider_ref == "east:kvist-1"
    assert cluster.home.calls.count("migrate") == 1


@pytest.mark.parametrize("result", ["declined", "failed"])
async def test_known_failure_keeps_source(cluster, result):
    cluster.home.migrate = lambda: result
    await cluster.balance.once()
    with session_scope(cluster.pool.sessions) as db:
        assert reservations(db) == {"": [2, 4, 10]}
        assert db.get(Task, 1).status == TaskStatus.RUNNING


@pytest.mark.parametrize("reason", ["disabled", "no_pressure", "full", "busy", "wrong_peer", "suspended"])
async def test_no_eligible_move(cluster, reason):
    if reason == "disabled":
        cluster.balance.config.unlink()
    elif reason == "no_pressure":
        cluster.home.load = 0.45
    elif reason == "full":
        cluster.east.budget[3] = 2
    elif reason == "busy":
        cluster.east.load = 0.88
    elif reason == "wrong_peer":
        cluster.east.name = "wrong"
    else:
        with session_scope(cluster.pool.sessions) as db:
            db.get(Machine, 1).suspended = True
    await cluster.balance.once()
    assert "migrate" not in cluster.home.calls


async def test_unresponsive_runner_is_skipped(cluster):
    cluster.balance.gateway.responsive.return_value = False
    await cluster.balance.once()
    assert "migrate" not in cluster.home.calls


async def test_probe_failure_pauses_new_moves_without_rolling_back(cluster):
    def move():
        cluster.home.owner, cluster.east.owner = "missing", UUID
        return "moved"

    cluster.home.migrate = move
    cluster.balance.gateway.responsive.side_effect = [True, False]
    await cluster.balance.once()
    assert cluster.balance.paused
    with session_scope(cluster.pool.sessions) as db:
        assert db.get(Machine, 1).provider_ref == "east:kvist-1"


async def test_runner_probe_is_bound_to_machine_and_nonce():
    from kvist_cloud.gateway import Gateway, handle

    gateway = Gateway()
    app = SimpleNamespace(state=SimpleNamespace(gateway=gateway))

    async def echo(message):
        pong = {"type": "migration_pong", "nonce": message["nonce"]}
        await handle(app, 2, pong)
        await handle(app, 1, {**pong, "nonce": "wrong"})
        assert not gateway.probes[1][1].is_set()
        await handle(app, 1, pong)

    gateway.attach(1, SimpleNamespace(send_json=echo))
    assert await gateway.responsive(1)
    assert not gateway.probes
