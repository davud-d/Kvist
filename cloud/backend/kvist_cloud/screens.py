# -*- coding: utf-8 -*-
"""The agent's screens (browser skill, desktop skill): what the owner sees, and nobody else.

What the person's agent does on its screen is as private as their files. The rules:

* A screen's address on the machine (a loopback URL with a secret token) never reaches this server:
  the runner strips it. Whatever arrives is stripped again here (``public_view``).
* Pictures come from the machine over its authenticated socket and live in this process's memory
  only: not in the database, not in task_events, not in logs, not in exports.
* The one way out is ``GET /api/tasks/{id}/screens/{screen}/frame.jpg``. It answers the signed-in
  owner of the task and no one else: another account, an admin and a signed-out visitor all get
  the same answer as for a task that does not exist.
* A picture is served ``private, no-store`` and goes stale in seconds; nothing is kept once the
  screen closes or the task ends.
* A live page gets pictures over ``/api/tasks/{id}/screens/{screen}/live`` (a WebSocket, owner only,
  same Origin): each one as soon as it arrives, at 60, 30 or 15 frames a second, whichever the
  owner's connection carries (``Pace``). The page acknowledges each picture it drew; pictures it
  could not take in time are what slows the rate down. Polling ``frame.jpg`` stays for older pages.
* A live page also says how wide it draws the picture (``width:<px>``), so a large window gets a sharper one.
* While Kvist has handed its browser to the person (``control: "person"``, to sign in to their own
  account), the owner's pointer and keys go the same way back: ``POST .../input`` and ``.../done``
  answer the owner alone, only while control is theirs, and are relayed, never stored or logged.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable

from fastapi import APIRouter, Depends, Request, Response, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from .auth import ban_active, current_user, session_value, user_from_cookie
from .db import get_db, session_scope
from .errors import ApiError
from .models import Task, User
from .validation import SERVICES, RowId

router = APIRouter()

SCREEN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
STATES = frozenset({"starting", "running", "paused", "unavailable", "closed"})
# What a window Kvist shows the person is for, and the site's host name shown above the picture.
PURPOSES = ("sign_in", "pay")
HOST_NAME = re.compile(r"[a-z0-9.-]{1,100}")
# Where the page takes words, so that a phone opens the right keyboard at the touch.
FIELD_KINDS = ("text", "tel", "email", "number", "password", "search", "code")
MAX_FIELDS = 40
MAX_FRAME_BYTES = 1024 * 1024
# One owner watching two screens of two tasks is the normal worst case; a bigger set is evicted oldest first.
MAX_FRAMES = 64
FRESH_SECONDS = 10.0
LEASE_SECONDS = 10.0
RENEW_EVERY_SECONDS = 4.0
JPEG_MAGIC = b"\xff\xd8\xff"
# One batch of pointer moves and keys from the page; Kvist checks every event again on the machine.
MAX_INPUT_EVENTS = 200
MAX_INPUT_BYTES = 64 * 1024
INPUT_KINDS = frozenset({"move", "down", "up", "wheel", "key", "text"})
# Frames a second a page that polls gets: a couple, more while the person drives the browser.
POLL_FPS = 2
POLL_CONTROL_FPS = 7
TIERS = (15, 30, 60)
START_FPS = 30
# How wide the machine is asked to make its pictures: in steps, so a window being resized does not reopen the stream
# at every pixel.
DEFAULT_WIDTH = 960
MIN_WIDTH, MAX_WIDTH = 640, 1600
WIDTH_STEP = 160
WIDTH_TEXT = re.compile(r"width:([0-9]{1,5})")
# Pictures sent and not yet drawn may stand for at most this much time: beyond it the link is behind.
MAX_LAG_SECONDS = 0.25


class Pace:
    """Which of 60, 30 or 15 frames a second one page's connection carries.

    Evidence comes in windows of ``WINDOW`` seconds: a picture the page could not take before a newer
    one replaced it (every allowed picture still undrawn) is one the link could not carry. A window
    that lost more than ``DOWN_SHARE`` of its pictures steps down. A rate held without loss for
    ``hold`` seconds steps up as a probe; a probe that fails doubles the wait before the next one, so
    a link that cannot carry 60 is not asked again every few seconds.
    """

    WINDOW = 2.0
    DOWN_SHARE = 0.2
    MIN_EVIDENCE = 8
    PROBE_AFTER = 6.0
    MAX_HOLD = 120.0

    def __init__(self, now: float, fps: int = START_FPS) -> None:
        self.fps = fps
        self._window_start = now
        self._offered = 0
        self._skipped = 0
        self._steady_since = now
        self._hold = self.PROBE_AFTER
        self._probing = False

    def offered(self, skipped: bool = False) -> None:
        self._offered += 1
        self._skipped += int(skipped)

    def tick(self, now: float) -> bool:
        """Closes a window that has ended; True when the rate changed."""
        if now - self._window_start < self.WINDOW:
            return False
        offered, skipped = self._offered, self._skipped
        self._window_start, self._offered, self._skipped = now, 0, 0
        if offered >= self.MIN_EVIDENCE and skipped / offered > self.DOWN_SHARE:
            if self._probing:
                self._hold = min(self._hold * 2, self.MAX_HOLD)
            self._probing = False
            self._steady_since = now
            return self._step(-1)
        if self._probing and offered >= self.MIN_EVIDENCE:
            # A busy window at the new rate without loss: the probe held.
            self._probing = False
            self._hold = self.PROBE_AFTER
        if now - self._steady_since >= self._hold and self.fps < TIERS[-1]:
            self._probing = True
            self._steady_since = now
            return self._step(1)
        return False

    def lag_limit(self) -> int:
        return max(2, math.ceil(self.fps * MAX_LAG_SECONDS))

    def _step(self, direction: int) -> bool:
        index = min(max(TIERS.index(self.fps) + direction, 0), len(TIERS) - 1)
        changed = TIERS[index] != self.fps
        self.fps = TIERS[index]
        return changed


def frame_path(task_id: int, screen_id: str) -> str:
    return f"/api/tasks/{task_id}/screens/{screen_id}/frame.jpg"


def public_view(task_id: int, event: dict) -> dict | None:
    """The ``screen`` event as a browser may get it: a whitelist, with our own address in place of the machine's."""
    screen_id = str(event.get("screen_id") or "")
    state = str(event.get("state") or "")
    if not SCREEN_ID.match(screen_id) or state not in STATES:
        return None
    return {
        "type": "screen",
        "screen_id": screen_id,
        "skill": str(event.get("skill") or "")[:64],
        "title": str(event.get("title") or "")[:120],
        "state": state,
        "url": "",
        "stream_url": "",
        "frame_url": frame_path(task_id, screen_id) if state != "closed" else "",
        "control": "person" if state != "closed" and event.get("control") == "person" else "agent",
        "purpose": _one_of(event.get("purpose"), PURPOSES, ""),
        "service": _one_of(event.get("service"), SERVICES, ""),
        "address": _host_name(event.get("address")),
        "fields": _fields(event.get("fields")),
    }


def _one_of(value: object, allowed: tuple[str, ...], otherwise: str) -> str:
    return value if isinstance(value, str) and value in allowed else otherwise


def _host_name(value: object) -> str:
    return value if isinstance(value, str) and HOST_NAME.fullmatch(value) else ""


def _fields(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    return [field for field in map(_field, raw[:MAX_FIELDS]) if field is not None]


def _field(item: object) -> dict | None:
    """One input of the page as fractions of the picture, cut to the part that is on it; None when it is nonsense."""
    if not isinstance(item, dict):
        return None
    box = [item.get(name) for name in ("x", "y", "w", "h")]
    # The range also refuses NaN, infinity and numbers too big to add up.
    if not all(isinstance(value, int | float) and not isinstance(value, bool) and -1 <= value <= 2 for value in box):
        return None
    x, y, width, height = box
    left, top, right, bottom = max(x, 0), max(y, 0), min(x + width, 1), min(y + height, 1)
    if right <= left or bottom <= top:
        return None
    return {"x": round(left, 4), "y": round(top, 4), "w": round(right - left, 4), "h": round(bottom - top, 4),
            "kind": _one_of(item.get("kind"), FIELD_KINDS, "text")}


class ScreenStore:
    """Current screens and their latest picture, per task, in memory."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._views: dict[int, dict[str, dict]] = {}
        self._frames: OrderedDict[tuple[int, str], tuple[float, bytes]] = OrderedDict()
        self._renewed: dict[tuple[int, str], float] = {}
        self._seq: dict[tuple[int, str], int] = {}
        self._arrived: dict[tuple[int, str], asyncio.Event] = {}
        # Rate each live page asked for, by connection; the machine is asked for the highest.
        self._live: dict[tuple[int, str], dict[int, int]] = {}
        # And the width each one draws at, for those that said.
        self._widths: dict[tuple[int, str], dict[int, int]] = {}

    def apply(self, task_id: int, event: dict) -> dict | None:
        """Take a ``screen`` event; returns what may be shown (None: not a usable event)."""
        view = public_view(task_id, event)
        if view is None:
            return None
        if view["state"] == "closed":
            self._views.get(task_id, {}).pop(view["screen_id"], None)
            self._drop_frame(task_id, view["screen_id"])
        else:
            self._views.setdefault(task_id, {})[view["screen_id"]] = view
        return view

    def views(self, task_id: int) -> list[dict]:
        return list(self._views.get(task_id, {}).values())

    def knows(self, task_id: int, screen_id: str) -> bool:
        return screen_id in self._views.get(task_id, {})

    def person_controls(self, task_id: int, screen_id: str) -> bool:
        view = self._views.get(task_id, {}).get(screen_id)
        return view is not None and view["control"] == "person"

    def put_frame(self, task_id: int, screen_id: str, jpeg: bytes) -> bool:
        if not self.knows(task_id, screen_id) or len(jpeg) > MAX_FRAME_BYTES or not jpeg.startswith(JPEG_MAGIC):
            return False
        key = (task_id, screen_id)
        self._frames[key] = (self._clock(), jpeg)
        self._frames.move_to_end(key)
        while len(self._frames) > MAX_FRAMES:
            self._frames.popitem(last=False)
        self._seq[key] = self._seq.get(key, 0) + 1
        arrived = self._arrived.pop(key, None)
        if arrived is not None:
            arrived.set()
        return True

    def latest(self, task_id: int, screen_id: str) -> tuple[int, bytes] | None:
        """The newest picture with its number, fresh or not: a live page shows whatever came last."""
        key = (task_id, screen_id)
        entry = self._frames.get(key)
        return (self._seq[key], entry[1]) if entry is not None else None

    async def wait_frame(self, task_id: int, screen_id: str, after: int, timeout: float) -> None:
        """Returns once a picture newer than ``after`` is here, or after ``timeout``."""
        key = (task_id, screen_id)
        if self._seq.get(key, 0) > after:
            return
        arrived = self._arrived.setdefault(key, asyncio.Event())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(arrived.wait(), timeout)

    def set_live(self, task_id: int, screen_id: str, connection: int, fps: int | None) -> None:
        pages = self._live.setdefault((task_id, screen_id), {})
        if fps is None:
            pages.pop(connection, None)
            self._widths.get((task_id, screen_id), {}).pop(connection, None)
        else:
            pages[connection] = fps

    def set_width(self, task_id: int, screen_id: str, connection: int, width: int) -> None:
        stepped = math.ceil(min(max(width, MIN_WIDTH), MAX_WIDTH) / WIDTH_STEP) * WIDTH_STEP
        self._widths.setdefault((task_id, screen_id), {})[connection] = stepped

    def wanted_width(self, task_id: int, screen_id: str) -> int:
        """The widest any live page draws; a page that never said draws the usual width."""
        said = self._widths.get((task_id, screen_id), {})
        pages = self._live.get((task_id, screen_id), {})
        return max((said.get(connection, DEFAULT_WIDTH) for connection in pages), default=DEFAULT_WIDTH)

    def wanted_fps(self, task_id: int, screen_id: str) -> int:
        live = self._live.get((task_id, screen_id))
        if live:
            return max(live.values())
        view = self._views.get(task_id, {}).get(screen_id)
        return POLL_CONTROL_FPS if view is not None and view["control"] == "person" else POLL_FPS

    def frame(self, task_id: int, screen_id: str) -> bytes | None:
        entry = self._frames.get((task_id, screen_id))
        if entry is None or self._clock() - entry[0] > FRESH_SECONDS:
            return None
        return entry[1]

    def renew_due(self, task_id: int, screen_id: str, *, force: bool = False) -> bool:
        """True when the machine should be told again that someone is watching (``force``: the rate changed)."""
        now = self._clock()
        key = (task_id, screen_id)
        if not force and now - self._renewed.get(key, -RENEW_EVERY_SECONDS) < RENEW_EVERY_SECONDS:
            return False
        self._renewed[key] = now
        return True

    def task_ids(self) -> set[int]:
        return set(self._views)

    def forget_task(self, task_id: int) -> None:
        self._views.pop(task_id, None)
        for mapping in (self._seq, self._live, self._widths):
            for key in [key for key in mapping if key[0] == task_id]:
                del mapping[key]
        for key in [key for key in self._frames if key[0] == task_id]:
            del self._frames[key]
        for key in [key for key in self._renewed if key[0] == task_id]:
            del self._renewed[key]

    def _drop_frame(self, task_id: int, screen_id: str) -> None:
        self._frames.pop((task_id, screen_id), None)
        self._seq.pop((task_id, screen_id), None)
        arrived = self._arrived.pop((task_id, screen_id), None)
        if arrived is not None:
            arrived.set()
        self._renewed.pop((task_id, screen_id), None)


def decode_frame(message: dict) -> bytes | None:
    raw = message.get("jpeg")
    if not isinstance(raw, str) or len(raw) > MAX_FRAME_BYTES * 4 // 3 + 8:
        return None
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None


# -- API: the owner's own view -------------------------------------------------------------


@router.get("/api/tasks/{task_id}/screens")
def list_screens(
    task_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict]:
    from .tasks import owned_task

    owned_task(db, user, task_id)
    return request.app.state.screens.views(task_id)


@router.get("/api/tasks/{task_id}/screens/{screen_id}/frame.jpg")
async def get_frame(
    task_id: RowId,
    screen_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    from .tasks import owned_task

    # Ownership first: whoever else asks learns nothing, not even whether the screen exists.
    task = owned_task(db, user, task_id)
    # A hot-linked <img> on another site cannot set this header (and has no cookie either).
    if request.headers.get("x-kvist-client") != "1":
        raise ApiError(403, "csrf", "Reload the page. / Обновите страницу.")
    store: ScreenStore = request.app.state.screens
    if not SCREEN_ID.match(screen_id) or not store.knows(task_id, screen_id):
        return Response(status_code=204, headers=_private())
    if store.renew_due(task_id, screen_id):
        await _watch(request.app, task.machine_id, task_id, screen_id)
    frame = store.frame(task_id, screen_id)
    if frame is None:
        return Response(status_code=204, headers=_private())
    return Response(content=frame, media_type="image/jpeg", headers=_private())


async def _relay_control(
    request: Request, task_id: int, screen_id: str, user: User, db: Session, message: dict
) -> dict:
    from .tasks import owned_task

    task = owned_task(db, user, task_id)
    store: ScreenStore = request.app.state.screens
    if not SCREEN_ID.match(screen_id) or not store.person_controls(task_id, screen_id):
        raise ApiError(409, "not_yours", "Kvist controls this browser now. / Сейчас браузером управляет Kvist.")
    sent = await request.app.state.gateway.send(
        task.machine_id, {"type": message["type"], "task_id": task_id, "screen_id": screen_id, **message["body"]}
    )
    if not sent:
        raise ApiError(503, "machine_offline", "The machine is not connected. / Машина не на связи.")
    return {"ok": True}


def clean_events(body: object) -> list[dict]:
    """The page's batch, shape-checked; anything else is refused whole."""
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list) or not events or len(events) > MAX_INPUT_EVENTS:
        raise ApiError(
            400, "bad_input", f"Send 1..{MAX_INPUT_EVENTS} events. / Нужно от 1 до {MAX_INPUT_EVENTS} событий."
        )
    if not all(isinstance(event, dict) and event.get("t") in INPUT_KINDS for event in events):
        raise ApiError(400, "bad_input", "Unknown input event. / Непонятное событие ввода.")
    return events


@router.post("/api/tasks/{task_id}/screens/{screen_id}/input")
async def post_input(
    task_id: RowId, screen_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    from .tasks import owned_task

    # Ownership first, as everywhere here: whoever else asks learns nothing from how the body is judged.
    owned_task(db, user, task_id)
    raw = await request.body()
    if len(raw) > MAX_INPUT_BYTES:
        raise ApiError(413, "too_large", "Too much input at once. / Слишком много ввода за раз.")
    try:
        body = json.loads(raw)
    except ValueError:
        raise ApiError(400, "bad_input", "Send JSON. / Нужен JSON.") from None
    events = clean_events(body)
    message = {"type": "screen_input", "body": {"events": events}}
    return await _relay_control(request, task_id, screen_id, user, db, message)


@router.post("/api/tasks/{task_id}/screens/{screen_id}/done")
async def post_done(
    task_id: RowId, screen_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    return await _relay_control(request, task_id, screen_id, user, db, {"type": "screen_done", "body": {}})


async def _watch(app, machine_id: int, task_id: int, screen_id: str) -> int:
    """Tells the machine someone looks, at which rate and how large; returns the width it was told."""
    fps = app.state.screens.wanted_fps(task_id, screen_id)
    width = app.state.screens.wanted_width(task_id, screen_id)
    await app.state.gateway.send(
        machine_id,
        {"type": "screen_watch", "task_id": task_id, "screen_id": screen_id, "lease_seconds": LEASE_SECONDS,
         "fps": fps, "width": width},
    )
    return width


def _same_origin(socket: WebSocket, public_url: str) -> bool:
    origin = socket.headers.get("origin")
    return origin is None or origin.rstrip("/") == public_url


@router.websocket("/api/tasks/{task_id}/screens/{screen_id}/live")
async def live(socket: WebSocket, task_id: RowId, screen_id: str) -> None:
    """Pictures of one screen as they come, at the rate the owner's connection carries."""
    app = socket.app
    settings = app.state.settings
    if not _same_origin(socket, settings.public_url):
        await socket.close(code=4403)
        return
    with session_scope(app.state.session_factory) as db:
        user = user_from_cookie(db, settings, session_value(socket.cookies))
        task = db.get(Task, task_id)
        allowed = user is not None and not ban_active(user) and task is not None and task.user_id == user.id
        machine_id = task.machine_id if allowed else 0
    store: ScreenStore = app.state.screens
    # The same answer for someone else's task and for a screen that does not exist.
    if not allowed or not SCREEN_ID.match(screen_id) or not store.knows(task_id, screen_id):
        await socket.close(code=4401)
        return
    await socket.accept()
    connection = id(socket)
    try:
        await _feed(socket, app, store, machine_id, task_id, screen_id, connection)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        store.set_live(task_id, screen_id, connection, None)
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await socket.close()


async def _feed(socket: WebSocket, app, store: ScreenStore, machine_id: int, task_id: int, screen_id: str,
                connection: int) -> None:
    pace = Pace(time.monotonic())
    undrawn = 0
    drawn = asyncio.Event()

    async def acknowledgements() -> None:
        nonlocal undrawn
        # The page leaving ends this task, and with it the feed.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            while True:
                said = await socket.receive_text()
                if said == "ack":
                    undrawn = max(0, undrawn - 1)
                elif found := WIDTH_TEXT.fullmatch(said):
                    store.set_width(task_id, screen_id, connection, int(found[1]))
                drawn.set()

    receiver = asyncio.create_task(acknowledgements())
    try:
        store.set_live(task_id, screen_id, connection, pace.fps)
        store.renew_due(task_id, screen_id, force=True)
        width = await _watch(app, machine_id, task_id, screen_id)
        await socket.send_json({"type": "pace", "fps": pace.fps})
        seen = sent = 0
        next_send = 0.0
        while not receiver.done():
            if not store.knows(task_id, screen_id):
                await socket.send_json({"type": "closed"})
                return
            now = time.monotonic()
            latest = store.latest(task_id, screen_id)
            if latest is not None and latest[0] > seen:
                count_offered(pace, new=latest[0] - seen, replaced=latest[0] - seen - 1 + int(sent < seen),
                              blocked=undrawn >= pace.lag_limit())
                seen = latest[0]
            if latest is not None and sent < seen and undrawn < pace.lag_limit() and now >= next_send:
                await socket.send_bytes(latest[1])
                sent, undrawn = seen, undrawn + 1
                next_send = now + 0.9 / pace.fps
            if pace.tick(now):
                store.set_live(task_id, screen_id, connection, pace.fps)
                store.renew_due(task_id, screen_id, force=True)
                width = await _watch(app, machine_id, task_id, screen_id)
                await socket.send_json({"type": "pace", "fps": pace.fps})
            elif store.renew_due(task_id, screen_id, force=store.wanted_width(task_id, screen_id) != width):
                width = await _watch(app, machine_id, task_id, screen_id)
            # Ready to send but early: wake at the next slot. Otherwise a new picture or a drawn one wakes it.
            ready = sent < seen and undrawn < pace.lag_limit()
            wait = max(0.002, next_send - time.monotonic()) if ready else 0.5
            arrival = asyncio.create_task(store.wait_frame(task_id, screen_id, seen, wait))
            acked = asyncio.create_task(drawn.wait())
            await asyncio.wait({arrival, acked, receiver}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
            for waiter in (arrival, acked):
                waiter.cancel()
            drawn.clear()
    finally:
        receiver.cancel()


def count_offered(pace: Pace, *, new: int, replaced: int, blocked: bool) -> None:
    """``new`` pictures arrived; ``replaced`` of them (or of the one waiting before) were overtaken unsent. Overtaken
    while every allowed picture was still undrawn, they are what the link could not carry; overtaken only because
    the next slot had not come, they cost nothing."""
    new = min(new, 120)
    lost = min(replaced, new) if blocked else 0
    for index in range(new):
        pace.offered(skipped=index < lost)


def _private() -> dict[str, str]:
    return {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    }
