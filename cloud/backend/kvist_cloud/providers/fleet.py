# -*- coding: utf-8 -*-
"""KVM placement for the single control service. The host prefix identifies the current disk owner."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakValueDictionary

from sqlalchemy import select, text
from starlette.concurrency import run_in_threadpool

from ..db import session_scope
from ..models import Machine, MachineStatus
from .base import MachineSpec, ProviderError, ProviderState
from .libvirt import LibvirtProvider, machine_id_of, reference

log = logging.getLogger(__name__)
HOSTS = Path("/etc/kvist-cloud/workers")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}")


class SSHProvider(LibvirtProvider):
    """The worker accepts this key only for a single connection to the VM socket."""

    def __init__(self, config: Path):
        self.config = config

    async def _send(self, request: dict) -> bytes:
        process = await asyncio.create_subprocess_exec(
            "ssh", "-T", "-F", str(self.config), "worker", "vm",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            process.stdin.write(json.dumps(request).encode() + b"\n")
            await process.stdin.drain()
            return await process.stdout.readline()
        finally:
            process.stdin.close()
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    log.debug("SSH already exited")
            await process.wait()


@dataclass(frozen=True, slots=True)
class Capacity:
    cpu: int
    ram: int
    disk: int
    available_ram: int
    free_disk: int

    def score(self, used: list[int], spec: MachineSpec) -> float | None:
        if spec.memory_gb > self.available_ram or spec.disk_gb > self.free_disk:
            return None
        demand = (spec.vcpu, spec.memory_gb, spec.disk_gb)
        limits = (self.cpu, self.ram, self.disk)
        totals = [a + b for a, b in zip(used, demand, strict=True)]
        if any(total > limit for total, limit in zip(totals, limits, strict=True)):
            return None
        return max(total / limit for total, limit in zip(totals, limits, strict=True))


def split_ref(ref: str) -> tuple[str, str]:
    host, _, domain = ref.rpartition(":")
    if host and not NAME.fullmatch(host):
        raise ProviderError("invalid worker name")
    machine_id_of(domain)
    return host, domain


def reservations(db, exclude: int = 0):
    used = defaultdict(lambda: [0, 0, 0])
    rows = db.execute(select(Machine.provider_ref, Machine.migration_ref, Machine.vcpu,
                             Machine.memory_gb, Machine.disk_gb).where(
        Machine.provider == "libvirt", Machine.status != MachineStatus.DELETED,
        Machine.provider_ref != "", Machine.id != exclude))
    for ref, destination, cpu, ram, disk in rows:
        for location in filter(None, (ref, destination)):
            totals = used[split_ref(location)[0]]
            totals[0] += cpu
            totals[1] += ram
            totals[2] += disk
    return used


class Fleet:
    name = "libvirt"

    def __init__(self, session_factory, directory: Path = HOSTS):
        self.sessions = session_factory
        self.directory = directory
        self.local = LibvirtProvider()
        self.operations = WeakValueDictionary()
        self.refresh = asyncio.Lock()
        self.placement = asyncio.Lock()
        self.slots = defaultdict(lambda: asyncio.Semaphore(3))
        self.budgets: dict[str, Capacity] = {}
        self.hot: set[str] = set()
        self.expires = 0.0

    def _node(self, host: str) -> LibvirtProvider:
        return SSHProvider(self.directory / f"{host}.ssh") if host else self.local

    async def _probe(self, host: str) -> Capacity | None:
        try:
            values = json.loads(await self._node(host)._call({"op": "capacity"}, 10))
            if isinstance(values, list) and len(values) == 5 and all(type(x) is int for x in values):
                return Capacity(*values)
        except (ProviderError, ValueError) as error:
            log.warning("worker %s unavailable: %s", host or "local", error)
        return None

    async def _snapshot(self) -> dict[str, Capacity]:
        async with self.refresh:
            if time.monotonic() >= self.expires:
                hosts = ["", *sorted(p.stem for p in self.directory.glob("*.ssh") if NAME.fullmatch(p.stem))]
                results = await asyncio.gather(*(self._probe(host) for host in hosts))
                self.budgets = {h: c for h, c in zip(hosts, results, strict=True) if c}
                self.expires = time.monotonic() + 3
            return self.budgets

    def _reserve(self, spec: MachineSpec, budgets: dict[str, Capacity], previous: str) -> str:
        with session_scope(self.sessions) as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(81754023)"))
            machine = db.get(Machine, spec.machine_id, with_for_update=True)
            if not machine or machine.status != MachineStatus.CREATING or machine.provider_ref != previous:
                raise ProviderError("machine no longer awaiting placement")
            used = reservations(db, spec.machine_id)
            choices = [(host in self.hot, score, host) for host, cap in budgets.items()
                       if (score := cap.score(used[host], spec)) is not None]
            if not choices:
                machine.provider_ref = ""
                return ""
            host = min(choices)[2]
            machine.provider_ref = (host + ":" if host else "") + reference(spec.machine_id)
            return machine.provider_ref

    async def create(self, spec: MachineSpec) -> str:
        if not self.directory.exists():
            return await self.local.create(spec)
        budgets = dict(await self._snapshot())
        previous = ""
        while True:
            async with self.placement:
                ref = await run_in_threadpool(self._reserve, spec, budgets, previous)
            if not ref:
                raise ProviderError("no reachable worker with enough capacity")
            host, _ = split_ref(ref)
            node = self._node(host)
            async with self.slots[host]:
                if await self._ready(node, spec):
                    # After sending create a lost reply can mean a live disk. Never retry on another host.
                    await node.create(spec)
                    return ref
            budgets.pop(host)
            previous = ref

    async def _ready(self, node: LibvirtProvider, spec: MachineSpec) -> bool:
        try:
            state = await node._call({"op": "check", "machine_id": spec.machine_id,
                                      "memory_gb": spec.memory_gb, "disk_gb": spec.disk_gb}, 10)
        except ProviderError as error:
            log.warning("worker check failed for machine %s: %s", spec.machine_id, error)
            return False
        if state == "full":
            return False
        if state != ProviderState.MISSING:
            raise ProviderError("machine already exists")
        return True

    def lock(self, machine_id: int) -> asyncio.Lock:
        return self.operations.setdefault(machine_id, asyncio.Lock())

    def _owner(self, machine_id: int, ref: str) -> str:
        with session_scope(self.sessions) as db:
            row = db.get(Machine, machine_id)
            if row and row.migration_ref:
                raise ProviderError("migration awaiting ownership confirmation")
            if row and row.provider == self.name and row.provider_ref:
                return row.provider_ref
            return ref

    async def _operate(self, ref: str, action: str):
        machine_id = machine_id_of(split_ref(ref)[1])
        async with self.lock(machine_id):
            # The caller may have read the old location before it waited for the move.
            owner = await run_in_threadpool(self._owner, machine_id, ref)
            host, domain = split_ref(owner)
            return await getattr(self._node(host), action)(domain)

    async def wake(self, ref: str) -> None:
        await self._operate(ref, "wake")

    async def sleep(self, ref: str) -> None:
        await self._operate(ref, "sleep")

    async def delete(self, ref: str) -> None:
        await self._operate(ref, "delete")

    async def status(self, ref: str) -> str:
        return await self._operate(ref, "status")
