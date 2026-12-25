# -*- coding: utf-8 -*-
"""The agent's screens (the browser skill, the desktop skill) as pictures for their owner only.

Kvist serves each virtual screen on a loopback address of this machine behind a secret token, and
announces it in a ``screen`` event. That address and token mean nothing outside this machine, and
must never leave it: the event is rewritten here to drop them, and this machine fetches the frames
itself and sends them to the server over the one authenticated socket it already has. The server
hands them only to the person who owns the task (kvist_cloud/screens.py).

Frames are pulled only while someone is watching: the server renews a short lease for as long as
the owner's page asks for pictures, and the pump stops by itself when the lease runs out. The lease
also says how many frames a second the owner's connection carries (60, 30 or 15 for a live page, a
couple for one that polls) and how wide the page draws the picture: the pump reads the viewer's own MJPEG
stream at that rate and size, so only frames that changed are made at all, and sends the newest one it has.

While Kvist has handed the browser to the person (``control: "person"``), their pointer and keys
come back from the server (``screen_input``, ``screen_done``) and are posted to the same viewer,
whose own addresses for them stay here as well.
"""
from __future__ import annotations

import asyncio
import base64
import http.client
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import urlsplit

log = logging.getLogger("kvist_runner.screens")

# A page that only polls for pictures; a live page asks for its own rate.
DEFAULT_FPS = 2.0
MAX_FPS = 60.0
# A stream that broke (Kvist restarting the screen) is opened again after this.
REOPEN_SECONDS = 1.0
# An idle page still needs a fresh frame for someone who joins (server TTL: 10 s).
REFRESH_STATIC_SECONDS = 4.0
# A smaller picture than the 1920 px one Kvist makes for a local window: this one crosses the internet.
FRAME_WIDTH = 960
FRAME_QUALITY = 65
# A page that draws the picture larger than the usual width asks for more, and gets finer letters with it.
MIN_WIDTH, MAX_WIDTH = 640, 1600
WIDTH_STEP = 160
SHARP_QUALITY = 72
# The server refuses anything bigger, so there is no point reading it.
MAX_FRAME_BYTES = 1024 * 1024
FETCH_TIMEOUT_SECONDS = 3.0
MAX_LEASE_SECONDS = 30.0
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
ADDRESS_FIELDS = ("url", "stream_url", "frame_url", "input_url", "done_url")


def is_loopback(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS and parts.port is not None
    except ValueError:  # a port that is not a number, a bracket that does not close
        return False


class ScreenRelay:
    """Screens of one task."""

    def __init__(self, task_id: int, send: Callable[[dict], bool]) -> None:
        self.task_id = task_id
        self._send = send
        self._frame_urls: dict[str, str] = {}
        # screen_id -> (input_url, done_url), only while the person controls that screen.
        self._control_urls: dict[str, tuple[str, str]] = {}
        self._leases: dict[str, float] = {}
        self._fps: dict[str, float] = {}
        self._widths: dict[str, int] = {}
        self._pumps: dict[str, asyncio.Task] = {}
        # screen_id -> the last event of each open screen, as the server got it.
        self._open: dict[str, dict] = {}

    def open_events(self) -> list[dict]:
        """What a server that restarted has forgotten: it keeps the open screens in memory only."""
        return list(self._open.values())

    def sanitize(self, event: dict) -> dict:
        """The event as the server may see it: no address, no token."""
        screen_id = str(event.get("screen_id") or "")
        frame_url = str(event.get("frame_url") or "")
        if event.get("state") == "closed":
            self._forget(screen_id)
        elif screen_id and is_loopback(frame_url):
            self._frame_urls[screen_id] = frame_url
            self._note_control(screen_id, event)
        elif screen_id:
            log.warning("task %s: screen %s has no loopback frame address, not relayed", self.task_id, screen_id)
        public = {**event, **{field: "" for field in ADDRESS_FIELDS}}
        if screen_id and event.get("state") != "closed":
            self._open[screen_id] = public
        return public

    def _note_control(self, screen_id: str, event: dict) -> None:
        urls = (str(event.get("input_url") or ""), str(event.get("done_url") or ""))
        if event.get("control") == "person" and all(is_loopback(url) for url in urls):
            self._control_urls[screen_id] = urls
        else:
            self._control_urls.pop(screen_id, None)

    async def send_input(self, screen_id: str, events: list) -> bool:
        """The owner's pointer and keys to the viewer; False when the screen is not theirs to drive now."""
        urls = self._control_urls.get(screen_id)
        if urls is None or not isinstance(events, list):
            return False
        return await asyncio.to_thread(_post, urls[0], {"events": events})

    async def send_done(self, screen_id: str) -> bool:
        urls = self._control_urls.get(screen_id)
        if urls is None:
            return False
        return await asyncio.to_thread(_post, urls[1], {})

    def watch(self, screen_id: str, lease_seconds: float, fps: float = DEFAULT_FPS, width: int = FRAME_WIDTH) -> None:
        if screen_id not in self._frame_urls:
            return
        lease = min(max(lease_seconds, 1.0), MAX_LEASE_SECONDS)
        self._leases[screen_id] = time.monotonic() + lease
        self._fps[screen_id] = min(max(fps, 1.0), MAX_FPS)
        self._widths[screen_id] = math.ceil(min(max(width, MIN_WIDTH), MAX_WIDTH) / WIDTH_STEP) * WIDTH_STEP
        pump = self._pumps.get(screen_id)
        if pump is None or pump.done():
            self._pumps[screen_id] = asyncio.create_task(self._pump(screen_id))

    async def stop(self) -> None:
        pumps = list(self._pumps.values())
        self._frame_urls.clear()
        self._control_urls.clear()
        self._leases.clear()
        self._fps.clear()
        self._widths.clear()
        self._pumps.clear()
        self._open.clear()
        for pump in pumps:
            pump.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)

    def _forget(self, screen_id: str) -> None:
        self._open.pop(screen_id, None)
        self._frame_urls.pop(screen_id, None)
        self._control_urls.pop(screen_id, None)
        self._leases.pop(screen_id, None)
        self._fps.pop(screen_id, None)
        self._widths.pop(screen_id, None)
        pump = self._pumps.pop(screen_id, None)
        if pump is not None:
            pump.cancel()

    def _watched(self, screen_id: str) -> bool:
        return screen_id in self._frame_urls and time.monotonic() < self._leases.get(screen_id, 0.0)

    async def _pump(self, screen_id: str) -> None:
        last = b""
        sent_at = 0.0
        while self._watched(screen_id):
            wanted = self._fps.get(screen_id, DEFAULT_FPS), self._widths.get(screen_id, FRAME_WIDTH)
            reader = _StreamReader(stream_address(self._frame_urls[screen_id], *wanted), asyncio.get_running_loop())
            try:
                # One stream per rate and size: when either changes, it is opened again.
                while (self._watched(screen_id) and reader.alive
                       and (self._fps.get(screen_id), self._widths.get(screen_id)) == wanted):
                    frame = await reader.next(timeout=0.5)
                    if frame is None or (frame == last and time.monotonic() - sent_at < REFRESH_STATIC_SECONDS):
                        continue
                    sent = self._send({"type": "screen_frame", "task_id": self.task_id, "screen_id": screen_id,
                                       "jpeg": base64.b64encode(frame).decode("ascii")})
                    if sent:
                        last, sent_at = frame, time.monotonic()
            finally:
                reader.stop()
            if not reader.alive and reader.error:
                log.debug("task %s: screen stream ended (%s)", self.task_id, reader.error)
                await asyncio.sleep(REOPEN_SECONDS)
        self._pumps.pop(screen_id, None)


def stream_address(frame_url: str, fps: float, width: int = FRAME_WIDTH) -> str:
    """The same viewer's MJPEG stream (same token), at the owner's size and rate."""
    base, _, query = frame_url.partition("?")
    stream = base.rsplit("/", 1)[0] + "/stream.mjpeg"
    quality = SHARP_QUALITY if width > FRAME_WIDTH else FRAME_QUALITY
    params = "&".join(part for part in (query, f"w={width}", f"q={quality}", f"fps={round(fps)}") if part)
    return f"{stream}?{params}"


class _StreamReader:
    """Reads the viewer's MJPEG stream on a thread and keeps only the newest frame for the event loop."""

    def __init__(self, url: str, loop: asyncio.AbstractEventLoop) -> None:
        self.error = ""
        self._url = url
        self._loop = loop
        self._latest: bytes | None = None
        self._ready = asyncio.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="kvist-screen-stream", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()

    async def next(self, timeout: float) -> bytes | None:
        try:
            await asyncio.wait_for(self._ready.wait(), timeout)
        except TimeoutError:
            return None
        self._ready.clear()
        frame, self._latest = self._latest, None
        return frame

    def _run(self) -> None:
        try:
            for frame in mjpeg_frames(self._url, self._stop):
                self._hand(frame)
        except (OSError, http.client.HTTPException, ValueError) as error:
            self.error = type(error).__name__
        self._hand(None)

    def _hand(self, frame: bytes | None) -> None:
        def put() -> None:
            if frame is not None:
                self._latest = frame
            self._ready.set()

        try:
            self._loop.call_soon_threadsafe(put)
        except RuntimeError:
            # The loop is closed: the runner is stopping, and nobody waits for this frame.
            self._stop.set()


def mjpeg_frames(url: str, stop: threading.Event):
    """JPEG frames of a loopback multipart stream until ``stop`` is set or the stream ends."""
    parts = urlsplit(url)
    if not is_loopback(url):
        raise ValueError("not a loopback address")
    # No proxy and no redirects: http.client follows neither.
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=FETCH_TIMEOUT_SECONDS)
    try:
        connection.request("GET", f"{parts.path}?{parts.query}")
        response = connection.getresponse()
        if response.status != 200 or not response.headers.get_content_type().startswith("multipart/"):
            raise ValueError(f"the viewer answered {response.status}")
        while not stop.is_set():
            length = _part_length(response)
            if length is None:
                return
            body = response.read(length)
            if len(body) < length:
                return
            response.read(2)
            if length <= MAX_FRAME_BYTES and body.startswith(b"\xff\xd8"):
                yield body
    finally:
        connection.close()


def _part_length(response: http.client.HTTPResponse) -> int | None:
    """Reads one part's head ("--boundary", headers, blank line); its Content-Length, None at the end."""
    length = None
    started = False
    while True:
        line = response.readline(1024)
        if not line:
            return None
        text = line.strip()
        if not started:
            started = text.startswith(b"--")
            continue
        if not text:
            return length
        name, _, value = text.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())


def _post(url: str, body: dict) -> bool:
    """One JSON post to the loopback viewer; True when it took it."""
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError, ValueError) as error:
        log.info("screen input not taken: %s", type(error).__name__)
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib's hook
        return None


_NoRedirect = _NoRedirectHandler()
