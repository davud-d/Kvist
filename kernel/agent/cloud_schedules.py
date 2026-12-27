# -*- coding: utf-8 -*-
"""Schedules of a Kvist Cloud task: kept by the cloud's server, which is awake when this machine sleeps.

Here a process ends with its answer and the machine is put to sleep soon after, so a timer in this process would
never fire. The server keeps the schedule (``cloud/backend/kvist_cloud/errands.py``), wakes the machine when it
comes due and starts Kvist in the errand's own chat with ``scheduled-run <id>``; ``claim`` then fetches what to do.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kernel.agent.scheduler import RECURRING, Fired, ScheduleError, Scheduler

URL_ENV = "KVIST_CLOUD_SCHEDULE_URL"
# Named *_API_KEY so the runner scrubs it from everything the task prints.
KEY_ENV = "KVIST_CLOUD_SCHEDULE_API_KEY"
TIMEOUT_SECONDS = 30.0
TIMING = ("at", "time", "weekdays", "every_days", "every_minutes")


class CloudSchedules(Scheduler):
    """The ``schedule`` tool's operations, carried out by the server. No timer runs here."""

    def add(self, task: str, args: dict[str, Any], origin: str = "") -> dict[str, Any]:
        return self._ask({"op": "add", "task": task, **_timing(args)})

    def update(self, schedule_id: str, args: dict[str, Any]) -> dict[str, Any]:
        changes = {key: args[key] for key in ("task", "paused") if args.get(key) is not None}
        return self._ask({"op": "update", "id": schedule_id, **changes, **_timing(args)})

    def cancel(self, schedule_id: str) -> dict[str, Any]:
        return self._ask({"op": "cancel", "id": schedule_id})

    def list(self) -> dict[str, Any]:
        return self._ask({"op": "list"})

    def start_wait(self, seconds: float, reason: str) -> dict[str, Any]:
        raise ScheduleError("in Kvist Cloud nothing wakes you in this conversation once you have answered; use "
                            "job_output with wait on a background command, or a one-time schedule ('at')")

    def claim(self, schedule_id: str) -> Fired:
        """What the server started this process for."""
        given = self._ask({"op": "claim", "id": schedule_id})
        return Fired(schedule_id, RECURRING, str(given["task"]), float(given["due_at"]), late=bool(given["late"]),
                     isolated=True, run=int(given["run"]))

    def now(self) -> datetime:
        return self._clock_of(self._clock())

    def _claim_schedules(self, now: float) -> list[Fired]:
        return []

    def _stored(self) -> list:
        return []

    @staticmethod
    def _clock_of(moment: float) -> datetime:
        """The person's wall clock: the machine's own stands wherever the server does."""
        try:
            zone = ZoneInfo(os.environ.get("KVIST_USER_TZ") or "UTC")
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        return datetime.fromtimestamp(moment, zone).replace(tzinfo=None)

    @staticmethod
    def _local(moment: float) -> str:
        return CloudSchedules._clock_of(moment).strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def _ask(body: dict[str, Any]) -> dict[str, Any]:
        url, key = os.environ.get(URL_ENV), os.environ.get(KEY_ENV)
        if not url or not key:
            raise ScheduleError("schedules are not available on this machine; tell the person so")
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "kvist"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise ScheduleError(_refusal(error)) from error
        except (OSError, ValueError) as error:
            raise ScheduleError(f"the schedule server did not answer ({type(error).__name__}); nothing was changed "
                                "for certain, so check with list") from error


def _timing(args: dict[str, Any]) -> dict[str, Any]:
    return {key: args[key] for key in TIMING if args.get(key) is not None}


def _refusal(error: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(error.read())["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return f"the schedule server answered HTTP {error.code}"


def make_scheduler(workspace: Any) -> Scheduler:
    """The one that can really wake this Kvist: the server's in the cloud, the process's own timer elsewhere."""
    return CloudSchedules(workspace) if os.environ.get("KVIST_CLOUD_WORKSPACE") == "1" else Scheduler(workspace)
