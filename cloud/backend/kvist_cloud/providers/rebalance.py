# -*- coding: utf-8 -*-
"""One pre-copy at a time. Commit the route only after both helpers agree on the live domain."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass

from sqlalchemy import select, text
from starlette.concurrency import run_in_threadpool

from ..db import session_scope
from ..models import Machine, MachineStatus
from .base import MachineSpec, ProviderError
from .fleet import Capacity, Fleet, reservations, split_ref
from .libvirt import reference

log = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class Move:
    spec: MachineSpec
    source: str
    destination: str
    uuid: str = ""


def candidate(row: Machine, destination: str) -> Move:
    spec = MachineSpec(row.id, row.vcpu, row.memory_gb, row.disk_gb, "", "")
    return Move(spec, split_ref(row.provider_ref)[0], destination, row.migration_uuid)


def location(host: str, machine_id: int) -> str:
    return (host + ":" if host else "") + reference(machine_id)


class Rebalancer:
    def __init__(self, fleet: Fleet, gateway):
        self.gateway = gateway
        self.paused = False
        self.fleet = fleet
        self.cooldown: dict[int, float] = {}
        self.config = fleet.directory.parent / "migration.json"

    async def run(self) -> None:
        while True:
            try:
                await self.once()
            except Exception:
                log.exception("live migration sweep failed")
            await asyncio.sleep(30)

    def _pending(self) -> list[Move]:
        with session_scope(self.fleet.sessions) as db:
            rows = db.scalars(select(Machine).where(Machine.migration_ref != ""))
            return [candidate(row, split_ref(row.migration_ref)[0]) for row in rows]

    async def _load(self, host: str, expected: str) -> float | None:
        try:
            raw = await self.fleet._node(host)._call({"op": "pressure", "host": host or "@local"}, 10)
            name, load = json.loads(raw)
            if name == expected and type(load) in (int, float) and load >= 0:
                return load
        except (ProviderError, ValueError, TypeError) as error:
            log.warning("cannot measure %s: %s", host or "@local", error)
        return None

    async def once(self) -> None:
        pending = await run_in_threadpool(self._pending)
        if pending:
            for move in pending:
                await self._confirm(move, False)
            return
        if not self.config.exists():
            self.fleet.hot.clear()
            return
        names = json.loads(self.config.read_text())
        budgets = await self.fleet._snapshot()
        hosts = [h for h in budgets if (h or "@local") in names]
        values = await asyncio.gather(*(self._load(h, names[h or "@local"]) for h in hosts))
        loads = {h: v for h, v in zip(hosts, values, strict=True) if v is not None}
        hot = {h for h, load in loads.items() if load >= 0.90 or budgets[h].available_ram <= 0}
        self.fleet.hot = hot
        free = {h: budgets[h] for h, load in loads.items() if load < 0.60 and h not in hot}
        if self.paused or not hot or not free:
            return
        now = time.monotonic()
        self.cooldown = {k: v for k, v in self.cooldown.items() if v > now}
        move = await run_in_threadpool(self._pick, hot, free, loads)
        if move:
            try:
                await self._move(move, names[move.destination or "@local"], free[move.destination])
            finally:
                self.cooldown[move.spec.machine_id] = time.monotonic() + 600

    def _pick(self, hot, free, loads) -> Move | None:
        with session_scope(self.fleet.sessions) as db:
            used = reservations(db)
            machines = db.scalars(select(Machine).where(
                Machine.provider == "libvirt", Machine.provider_ref != "", Machine.connected.is_(True),
                Machine.suspended.is_(False), Machine.status == MachineStatus.AWAKE))
            choices = []
            for row in machines:
                source = split_ref(row.provider_ref)[0]
                if source not in hot or row.id in self.cooldown:
                    continue
                for dest, budget in free.items():
                    move = candidate(row, dest)
                    score = budget.score(used[dest], move.spec)
                    if score is not None:
                        choices.append(((-loads[source], loads[dest], score, row.id), move))
            return min(choices, key=lambda item: item[0])[1] if choices else None

    def _claim(self, move: Move, budget: Capacity) -> bool:
        with session_scope(self.fleet.sessions) as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(81754023)"))
            row = db.get(Machine, move.spec.machine_id, with_for_update=True)
            if not row or row.status != MachineStatus.AWAKE or row.suspended or not row.connected:
                return False
            if row.provider_ref != location(move.source, row.id) or row.migration_ref:
                return False
            if budget.score(reservations(db)[move.destination], move.spec) is None:
                return False
            row.migration_ref = location(move.destination, row.id)
            row.migration_uuid = move.uuid
            return True

    async def _identity(self, host: str, machine_id: int) -> str:
        return await self.fleet._node(host)._call({"op": "identity", "machine_id": machine_id}, 15)

    async def _move(self, move: Move, hostname: str, budget: Capacity) -> None:
        machine_id = move.spec.machine_id
        async with self.fleet.lock(machine_id):
            uuid = await self._identity(move.source, machine_id)
            if not re.fullmatch("[a-f0-9-]{36}", uuid):
                return
            if not await self.fleet._ready(self.fleet._node(move.destination), move.spec):
                return
            if not await self.gateway.responsive(machine_id):
                log.warning("machine %s did not answer before migration", machine_id)
                return
            move = Move(move.spec, move.source, move.destination, uuid)
            async with self.fleet.placement:
                if not await run_in_threadpool(self._claim, move, budget):
                    return
            request = {"op": "migrate", "machine_id": machine_id, "uuid": uuid,
                       "target": move.destination or "@local", "hostname": hostname}
            done = asyncio.Event()
            monitor = asyncio.create_task(self._monitor(machine_id, done))
            try:
                result = await self.fleet._node(move.source)._call(request, 1350)
            finally:
                done.set()
                await monitor
            await self._confirm(move, result in ("failed", "declined"))

    async def _monitor(self, machine_id: int, done: asyncio.Event) -> None:
        # A slow runner must not cancel a copy during cutover or start another risky migration.
        peak = 0.0
        while True:
            final = done.is_set()
            started = time.monotonic()
            responsive = await self.gateway.responsive(machine_id)
            peak = max(peak, time.monotonic() - started)
            if not responsive or peak > 5:
                log.error("machine %s lost contact or exceeded 5s, automatic moves paused", machine_id)
                self.paused = True
                return
            if final:
                log.info("machine %s peak sampled runner round trip %.3fs", machine_id, peak)
                return
            await asyncio.sleep(0.5)

    async def _confirm(self, move: Move, failed: bool) -> None:
        machine_id = move.spec.machine_id
        source, target = await asyncio.gather(self._identity(move.source, machine_id),
                                              self._identity(move.destination, machine_id))
        if source == "missing" and target == move.uuid:
            await run_in_threadpool(self._finish, move, True)
        elif failed and target == "missing" and source == move.uuid:
            await run_in_threadpool(self._finish, move, False)
        else:
            log.error("machine %s: migration ownership unresolved, both reservations retained", machine_id)

    def _finish(self, move: Move, moved: bool) -> None:
        with session_scope(self.fleet.sessions) as db:
            row = db.get(Machine, move.spec.machine_id, with_for_update=True)
            if (not row or row.migration_uuid != move.uuid or row.provider_ref != location(move.source, row.id)
                    or row.migration_ref != location(move.destination, row.id)):
                raise ProviderError("migration record changed")
            if moved:
                row.provider_ref = row.migration_ref
            row.migration_ref = row.migration_uuid = ""
            log.info("machine %s migration completed=%s, owner %s", row.id, moved, row.provider_ref)
