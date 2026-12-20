# -*- coding: utf-8 -*-
"""Placement with real machine rows and in-memory VM helpers."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import make_machine, make_user

from kvist_cloud.db import make_session_factory, session_scope
from kvist_cloud.models import Machine, MachineStatus
from kvist_cloud.providers import MachineSpec, ProviderError
from kvist_cloud.providers.fleet import Capacity, Fleet, SSHProvider, split_ref
from kvist_cloud.providers.libvirt import LibvirtProvider, reference

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/add_worker.sh"


class Node(LibvirtProvider):
    def __init__(self):
        self.calls = []
        self.fail = ""
        self.capacity = [4, 8, 20, 8, 20]

    async def _send(self, request):
        op = request["op"]
        self.calls.append((op, request.get("machine_id")))
        if op == self.fail:
            raise OSError("offline")
        states = {"capacity": json.dumps(self.capacity), "state": "missing", "check": "missing", "create": "running"}
        if op == "check" and self.fail == "full":
            states["check"] = "full"
        await asyncio.sleep(0)
        return json.dumps({"ok": True, "state": states.get(op, "stopped")}).encode()


@pytest.fixture
def fleet(engine, tmp_path):
    pool = Fleet(make_session_factory(engine), tmp_path)
    (tmp_path / "east.ssh").touch()
    nodes = {"": Node(), "east": Node()}
    pool._node = nodes.__getitem__
    return pool, nodes


def reserve(pool, count):
    with session_scope(pool.sessions) as db:
        specs = []
        for i in range(count):
            row = make_machine(db, make_user(db, str(i), i + 1))
            row.provider = "libvirt"
            specs.append(MachineSpec(row.id, 2, 4, 10, "wss://example.test", "private-runner-token"))
        return specs


async def test_parallel_spillover_and_release(fleet):
    pool, nodes = fleet
    specs = reserve(pool, 5)
    results = await asyncio.gather(*(pool.create(spec) for spec in specs), return_exceptions=True)
    assert sum(isinstance(result, ProviderError) for result in results) == 1
    for node in nodes.values():
        assert sum(op == "create" for op, _ in node.calls) == 2
        assert node.calls.count(("capacity", None)) == 1
    with session_scope(pool.sessions) as db:
        rows = db.query(Machine).order_by(Machine.id).all()
        unassigned = next(r for r in rows if not r.provider_ref)
        assigned = [r for r in rows if r.provider_ref]
        for row in assigned:
            row.status = MachineStatus.ASLEEP
        retry = specs[unassigned.id - 1]
        released = assigned[0]
    with pytest.raises(ProviderError, match="capacity"):
        await pool.create(retry)
    with session_scope(pool.sessions) as db:
        db.get(Machine, released.id).status = MachineStatus.DELETED
    assert split_ref(await pool.create(retry))[0] == split_ref(released.provider_ref)[0]


@pytest.mark.parametrize("fail", ["capacity", "check", "full"])
async def test_failover_before_create_and_sticky_routes(fleet, fail):
    pool, nodes = fleet
    nodes[""].fail = fail
    spec, = reserve(pool, 1)
    ref = await pool.create(spec)
    assert ref == "east:kvist-1"
    restarted = Fleet(pool.sessions, pool.directory)
    restarted._node = nodes.__getitem__
    await restarted.wake(ref)
    await restarted.sleep(ref)
    await restarted.status(ref)
    await restarted.delete(ref)
    assert nodes["east"].calls[-4:] == [("start", 1), ("stop", 1), ("state", 1), ("delete", 1)]
    await restarted.sleep("kvist-2")
    assert nodes[""].calls[-1] == ("stop", 2)


async def test_lost_create_response_never_duplicates_vm(fleet):
    pool, nodes = fleet
    nodes[""].fail = "create"
    spec, = reserve(pool, 1)
    with pytest.raises(ProviderError):
        await pool.create(spec)
    with session_scope(pool.sessions) as db:
        assert db.get(Machine, spec.machine_id).provider_ref == reference(spec.machine_id)
    assert nodes["east"].calls == [("capacity", None)]


@pytest.mark.parametrize("capacity", [
    [1, 8, 20, 8, 20], [4, 3, 20, 8, 20], [4, 8, 9, 8, 20], [4, 8, 20, 3, 20], [4, 8, 20, 8, 9],
])
def test_capacity_checks_each_resource(capacity):
    assert Capacity(*capacity).score([0, 0, 0], MachineSpec(1, 2, 4, 10, "", "")) is None


async def test_ssh_transport_uses_stdin_only(tmp_path, monkeypatch):
    executable = tmp_path / "ssh"
    executable.write_text("""#!/bin/sh
case "$*" in *private-runner-token*) exit 2;; esac
read -r request
case "$request" in *private-runner-token*) echo '{"ok":true,"state":"running"}';; esac
""")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    ssh = SSHProvider(tmp_path / "east.ssh")
    assert await ssh.create(MachineSpec(1, 2, 4, 10, "wss://example.test", "private-runner-token")) == "kvist-1"


def test_bootstrap_rejects_bad_target_without_ssh(tmp_path):
    for args in ([], ["-oProxyCommand=bad"], ["../host"], ["x", "x"], ["a", "b;echo"]):
        result = subprocess.run(["/bin/bash", str(SCRIPT), *args], capture_output=True, env={"PATH": str(tmp_path)})
        assert result.returncode == 1 and b"not found" not in result.stderr


def test_bootstrap_uses_live_release_and_publishes_last(tmp_path):
    ssh = tmp_path / "ssh"
    ssh.write_text("""#!/bin/bash
if [[ $1 == -G ]]; then printf 'hostname 192.0.2.1\\nport 22\\n'; exit; fi
echo "$*" >> "$TRACE"
case "$*" in
    *mktemp*) echo /var/tmp/kvist-worker.abcdefgh ;;
    *"tar -cf"*) echo archive ;;
    *"tar --no"*) read -r data; test "$data" = archive ;;
    *"bash -se"*)
        script=$(cat)
        bash -n <<<"$script" || exit 1
        echo "$script" >> "$TRACE"
        if [[ $script == *ssh_host_ed25519* || $script == *ssh-keygen* ]]; then echo ssh-ed25519 abc; fi
        ;;
esac
""")
    ssh.chmod(0o755)
    trace = tmp_path / "trace"
    env = {**os.environ, "PATH": f"{tmp_path}:/bin:/usr/bin", "TRACE": str(trace)}
    subprocess.run([str(SCRIPT), "east"], env=env, check=True, capture_output=True)
    log = trace.read_text()
    assert "kvcloud" in log and "192.0.2.1 22" in log
    assert log.index("tar -cf") < log.index("bash scripts/install_vm_host.sh") < log.index("mv -f")

async def test_hundred_simultaneous_requests_fit_two_hosts(fleet):
    pool, nodes = fleet
    for node in nodes.values():
        node.capacity = [100, 200, 500, 200, 500]
    specs = reserve(pool, 100)
    refs = await asyncio.gather(*(pool.create(spec) for spec in specs))
    assert len(set(refs)) == 100
    assert sum(ref.startswith("east:") for ref in refs) == 50
