# -*- coding: utf-8 -*-
"""The runner keeps a screen's address and token on this machine and relays only pictures."""
from __future__ import annotations

import asyncio
import base64
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kvist_runner import screens
from kvist_runner.screens import ScreenRelay, is_loopback

TOKEN = "SCREEN-TOKEN-0123456789abcdef"
JPEG = b"\xff\xd8\xff\xe0" + b"a frame" * 10


class Viewer:
    """A stand-in for Kvist's loopback viewer: records what it was asked for, and streams ``body`` as MJPEG
    parts every 20 ms on /stream.mjpeg until the reader goes away."""

    def __init__(self, body: bytes = JPEG, content_type: str = "image/jpeg", status: int = 200) -> None:
        self.requests: list[str] = []
        self.posts: list[tuple[str, bytes]] = []
        self.streaming = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append(self.path)
                if self.path.startswith("/stream.mjpeg"):
                    return self.stream()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def stream(self) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=kvistframe")
                self.end_headers()
                outer.streaming += 1
                try:
                    for _ in range(500):
                        head = f"--kvistframe\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n\r\n"
                        self.wfile.write(head.encode() + body + b"\r\n")
                        self.wfile.flush()
                        time.sleep(0.02)
                except OSError:
                    return
                finally:
                    outer.streaming -= 1

            def do_POST(self) -> None:  # noqa: N802
                outer.posts.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def frame_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/frame.jpg?t={TOKEN}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def viewer():
    made: list[Viewer] = []

    def make(**kwargs) -> Viewer:
        made.append(Viewer(**kwargs))
        return made[-1]

    yield make
    for item in made:
        item.close()


def announce(frame_url: str, state: str = "running") -> dict:
    return {"type": "screen", "screen_id": "browser", "skill": "browser", "title": "Browser", "state": state,
            "url": frame_url.replace("frame.jpg", ""), "stream_url": frame_url, "frame_url": frame_url}


def test_the_event_loses_its_address_and_token():
    relay = ScreenRelay(1, lambda _m: True)
    clean = relay.sanitize(announce(f"http://127.0.0.1:4100/frame.jpg?t={TOKEN}"))
    assert clean["url"] == clean["stream_url"] == clean["frame_url"] == ""
    assert TOKEN not in str(clean)
    assert (clean["screen_id"], clean["state"], clean["title"]) == ("browser", "running", "Browser")


@pytest.mark.parametrize(
    "url", ["http://example.com/frame.jpg", "https://127.0.0.1:1/x", "http://127.0.0.1/x", "file:///etc/passwd",
            "http://169.254.169.254:80/latest", "http://127.0.0.1.evil.example:80/x"],
)
def test_only_a_loopback_viewer_is_ever_fetched(url):
    assert not is_loopback(url)
    sent: list[dict] = []
    relay = ScreenRelay(1, sent.append)
    relay.sanitize(announce(url))
    relay.watch("browser", 5)
    assert not relay._pumps and sent == []


async def test_pictures_flow_only_while_someone_watches(viewer, monkeypatch):
    server = viewer()
    sent: list[dict] = []
    relay = ScreenRelay(7, lambda message: sent.append(message) or True)
    relay.sanitize(announce(server.frame_url))
    await asyncio.sleep(0.15)
    assert sent == [] and server.requests == []  # nobody asked: nothing is read

    relay.watch("browser", 1.0)
    for _ in range(100):
        if sent:
            break
        await asyncio.sleep(0.02)
    assert sent[0]["type"] == "screen_frame" and (sent[0]["task_id"], sent[0]["screen_id"]) == (7, "browser")
    assert base64.b64decode(sent[0]["jpeg"]) == JPEG
    # The viewer's own stream, smaller and at a polling page's rate; the same frame is not sent twice.
    assert server.requests[0].startswith("/stream.mjpeg?t=")
    assert all(part in server.requests[0] for part in ("w=960", "q=65", "fps=2"))
    await asyncio.sleep(0.15)
    assert len(sent) == 1
    # A new watcher also gets an idle page after the server's old frame expires.
    monkeypatch.setattr(screens, "REFRESH_STATIC_SECONDS", 0.1)
    for _ in range(50):
        if len(sent) > 1:
            break
        await asyncio.sleep(0.02)
    assert sent[1] == sent[0]
    await relay.stop()


async def test_the_pump_stops_when_the_lease_runs_out(viewer, monkeypatch):
    monkeypatch.setattr(screens, "MAX_LEASE_SECONDS", 0.2)
    server = viewer()
    relay = ScreenRelay(1, lambda _m: True)
    relay.sanitize(announce(server.frame_url))
    relay._leases["browser"] = 0.0
    relay.watch("browser", 0.01)  # raised to the 1 s floor, capped at the 0.2 s maximum
    await asyncio.sleep(0.6)
    seen = len(server.requests)
    await asyncio.sleep(0.2)
    assert len(server.requests) == seen
    assert server.streaming == 0, "the stream is closed with the lease"
    await relay.stop()


async def test_a_faster_connection_gets_the_stream_opened_again_at_its_rate(viewer):
    server = viewer()
    sent: list[dict] = []
    relay = ScreenRelay(2, lambda message: sent.append(message) or True)
    relay.sanitize(announce(server.frame_url))
    relay.watch("browser", 5, fps=30)
    for _ in range(100):
        if sent:
            break
        await asyncio.sleep(0.02)
    relay.watch("browser", 5, fps=60)
    for _ in range(100):
        if any("fps=60" in request for request in server.requests):
            break
        await asyncio.sleep(0.02)
    assert ["fps=30" in server.requests[0], "fps=60" in server.requests[-1]] == [True, True]
    await relay.stop()


async def test_a_closed_screen_stops_everything(viewer):
    server = viewer()
    relay = ScreenRelay(1, lambda _m: True)
    relay.sanitize(announce(server.frame_url))
    relay.watch("browser", 5)
    relay.sanitize(announce("", state="closed"))
    await asyncio.sleep(0.1)
    assert not relay._frame_urls and not relay._pumps


@pytest.mark.parametrize("kwargs", [{"content_type": "text/html"}, {"body": b"x" * (screens.MAX_FRAME_BYTES + 5)}])
async def test_anything_but_a_small_picture_is_not_relayed(viewer, kwargs):
    server = viewer(**({"body": b"<html>not a picture</html>"} if "content_type" in kwargs else kwargs))
    stop = threading.Event()

    def first_three() -> list[bytes]:
        frames = []
        for frame in screens.mjpeg_frames(screens.stream_address(server.frame_url, 15), stop):
            frames.append(frame)
            if len(frames) == 3:
                break
        return frames

    reader = asyncio.create_task(asyncio.to_thread(first_three))
    await asyncio.sleep(0.3)
    stop.set()
    assert await reader == []


async def test_a_line_from_kvist_reaches_the_server_without_the_address(tmp_path):
    import json

    from test_task import Recorder, make

    recorder = Recorder()
    task = make(tmp_path, "quick", recorder)
    line = json.dumps(announce(f"http://127.0.0.1:4100/frame.jpg?t={TOKEN}")).encode()
    await task._handle_line(line)
    assert TOKEN not in json.dumps(recorder.messages)
    assert recorder.events("screen")[0]["frame_url"] == ""
    assert task.screens._frame_urls["browser"].endswith(TOKEN)  # kept here, on this machine, to fetch frames


async def test_a_cancel_for_a_task_this_runner_does_not_have_is_answered(tmp_path):
    from test_task import config

    from kvist_runner.runner import Runner

    runner = Runner(config(tmp_path))
    await runner.handle({"type": "control", "task_id": 9, "action": "cancel"})
    await runner.handle({"type": "control", "task_id": 9, "action": "pause"})
    assert list(runner._outbox) == [{"type": "task_exit", "task_id": 9, "exit_code": None, "reason": "cancelled"}]


async def test_the_owners_input_goes_to_the_viewer_only_while_the_browser_is_theirs(viewer):
    server = viewer()
    relay = ScreenRelay(3, lambda _m: True)
    base = server.frame_url.split("/frame.jpg")[0]
    relay.sanitize(announce(server.frame_url))
    assert not await relay.send_input("browser", [{"t": "key", "key": "a", "down": True}])

    handed = {**announce(server.frame_url), "control": "person", "input_url": f"{base}/input?t={TOKEN}",
              "done_url": f"{base}/done?t={TOKEN}"}
    clean = relay.sanitize(handed)
    assert clean["input_url"] == clean["done_url"] == "" and TOKEN not in str(clean)
    assert await relay.send_input("browser", [{"t": "key", "key": "a", "down": True}])
    assert await relay.send_done("browser")
    assert [path for path, _ in server.posts] == [f"/input?t={TOKEN}", f"/done?t={TOKEN}"]
    assert b'"key": "a"' in server.posts[0][1]

    relay.sanitize(announce(server.frame_url))
    assert not await relay.send_done("browser"), "taken back: nothing more is posted"
    assert len(server.posts) == 2


def test_control_addresses_off_this_machine_are_never_used():
    relay = ScreenRelay(3, lambda _m: True)
    relay.sanitize({**announce(f"http://127.0.0.1:4100/frame.jpg?t={TOKEN}"), "control": "person",
                    "input_url": "http://example.com/input", "done_url": "http://example.com/done"})
    assert relay._control_urls == {}


def test_one_picture_per_screen_waits_to_be_sent_the_newest(tmp_path):
    from kvist_runner.config import RunnerConfig
    from kvist_runner.runner import Runner

    runner = Runner(RunnerConfig(machine_id=1, gateway_url="ws://unused", token="t" * 20, root=tmp_path))
    runner._connected = True
    frame = lambda n, screen="browser": {"type": "screen_frame", "task_id": 1, "screen_id": screen, "jpeg": str(n)}  # noqa: E731
    runner.emit({"type": "event", "task_id": 1})
    for n in range(5):
        assert runner.emit_frame(frame(n))
    assert runner.emit_frame(frame(9, "desktop"))
    assert [m.get("jpeg") for m in runner._outbox] == [None, "4", "9"], "a slow link shows the newest, never a queue"


def test_the_open_screens_are_said_again_without_their_addresses():
    relay = ScreenRelay(1, lambda _m: True)
    relay.sanitize(announce(f"http://127.0.0.1:4100/frame.jpg?t={TOKEN}"))
    again = relay.open_events()
    assert [event["state"] for event in again] == ["running"]
    assert TOKEN not in str(again)
    relay.sanitize(announce("", state="closed"))
    assert relay.open_events() == []


@pytest.mark.parametrize("asked, width, quality", [
    (100, 640, 65), (700, 800, 65), (960, 960, 65), (961, 1120, 72), (1600, 1600, 72), (90_000, 1600, 72),
])
async def test_the_stream_is_as_wide_as_the_page_draws_it_in_steps(viewer, asked, width, quality):
    server = viewer()
    relay = ScreenRelay(1, lambda _m: True)
    relay.sanitize(announce(server.frame_url))
    relay.watch("browser", 5, fps=30, width=asked)
    for _ in range(100):
        if server.requests:
            break
        await asyncio.sleep(0.02)
    assert f"w={width}&q={quality}&fps=30" in server.requests[0]
    await relay.stop()


async def test_another_width_opens_the_stream_again(viewer):
    server = viewer()
    sent: list[dict] = []
    relay = ScreenRelay(2, lambda message: sent.append(message) or True)
    relay.sanitize(announce(server.frame_url))
    relay.watch("browser", 5, fps=30)
    for _ in range(100):
        if sent:
            break
        await asyncio.sleep(0.02)
    relay.watch("browser", 5, fps=30, width=1440)
    for _ in range(100):
        if any("w=1440" in request for request in server.requests):
            break
        await asyncio.sleep(0.02)
    assert ["w=960" in server.requests[0], "w=1440" in server.requests[-1]] == [True, True]
    await relay.stop()


@pytest.mark.parametrize("message, width", [({}, 960), ({"width": 1280}, 1280)], ids=["old server", "new server"])
async def test_the_width_comes_with_the_watch(tmp_path, message, width):
    from test_task import Recorder, config, make

    from kvist_runner.runner import Runner

    runner = Runner(config(tmp_path))
    task = make(tmp_path, "quick", Recorder())
    task.screens.sanitize(announce(f"http://127.0.0.1:9/frame.jpg?t={TOKEN}"))
    runner.tasks[5] = task
    await runner.handle({"type": "screen_watch", "task_id": 5, "screen_id": "browser", "lease_seconds": 1, **message})
    assert task.screens._widths["browser"] == width
    await task.screens.stop()


async def test_the_windows_of_the_fake_kvist_work_as_the_core_hands_them_over(tmp_path, monkeypatch):
    import json

    from test_task import Recorder, make, run

    from kvist_runner import guard

    monkeypatch.setattr(guard, "_systemd", False)
    recorder = Recorder()
    task = make(tmp_path, "signin 20", recorder)
    running = asyncio.create_task(run(task, 30))
    async with asyncio.timeout(10):
        while not any(e["state"] == "running" for e in recorder.events("screen")):
            await asyncio.sleep(0.02)
    states = [event["state"] for event in recorder.events("screen")]
    window = recorder.events("screen")[-1]
    assert states == ["starting", "running"] and window["screen_id"] == "window-eda"
    assert (window["purpose"], window["service"], window["control"]) == ("sign_in", "eda", "person")
    assert [field["kind"] for field in window["fields"]] == ["tel", "code"]
    assert await task.screens.send_input("window-eda", [{"t": "text", "text": "+996"}])
    assert await task.screens.send_done("window-eda")
    await running
    assert "typed '+996'" in recorder.events("final")[0]["message"]
    assert recorder.events("screen")[-1]["state"] == "closed"
    assert "fake-screen-token" not in json.dumps(recorder.messages)
