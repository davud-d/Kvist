# -*- coding: utf-8 -*-
"""The runner keeps an order page's address on this machine and passes only its data, both ways."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fake_kvist import SCREEN_TOKEN, FakeOrder
from test_task import Recorder, config, make, run

from kvist_runner import guard, pages
from kvist_runner.pages import PageRelay
from kvist_runner.runner import Runner


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    monkeypatch.setattr(guard, "_systemd", False)


def announce(url: str, state: str = "open", page_id: str = "food") -> dict:
    return {"type": "order_page", "page_id": page_id, "state": state, "url": url}


@pytest.fixture
def order():
    made = FakeOrder()
    yield made
    made.close()


class Server:
    """Answers every request with what it was given; remembers what it was asked."""

    def __init__(self, status: int = 200, body: bytes = b"{}", headers: dict | None = None) -> None:
        self.seen: list[tuple[str, str, dict, bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                return

            def answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                outer.seen.append((self.command, self.path, dict(self.headers), self.rfile.read(length)))
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = answer  # noqa: N815

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        self.url = f"http://{self.host}/secret/"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def server():
    made: list[Server] = []

    def make_server(*args, **kwargs) -> Server:
        made.append(Server(*args, **kwargs))
        return made[-1]

    yield make_server
    for item in made:
        item.close()


def test_the_event_loses_its_address_and_everything_else_of_the_machines():
    relay = PageRelay(1)
    clean = relay.sanitize({**announce(f"http://127.0.0.1:4100/{SCREEN_TOKEN}/"), "extra": SCREEN_TOKEN})
    assert clean == {"type": "order_page", "page_id": "food", "state": "open", "url": ""}
    assert relay.open_events() == [clean]
    assert relay.sanitize(announce("", state="closed"))["state"] == "closed"
    assert relay.open_events() == []


@pytest.mark.parametrize(
    "url", ["", "http://example.com/x/", "https://127.0.0.1:1/x/", "http://127.0.0.1/x/", "file:///etc/passwd",
            "http://169.254.169.254:80/", "http://127.0.0.1.evil.example:80/", "http://127.0.0.1:80@evil.example:1/",
            "http://127.0.0.1:port/", "http://[::1/"],
)
async def test_only_a_page_on_this_machine_is_ever_asked(url):
    relay = PageRelay(1)
    assert relay.sanitize(announce(url))["state"] == "closed"
    assert await relay.call("food", "state", None) == (404, None)


async def test_the_state_is_read_and_a_change_is_sent_as_the_page_itself_would(order):
    relay = PageRelay(1)
    relay.sanitize(announce(order.url))
    status, state = await relay.call("food", "state", None)
    assert status == 200 and state["phase"] == "confirm" and state["currency"] == "KGS"
    # The page's server refuses a change without its own Origin, so this answer says the header was right.
    body = {"round": state["round"], "line": "2", "quantity": 3}
    assert await relay.call("food", "quantity", body) == (200, {"refused": ""})
    assert (await relay.call("food", "state", None))[1]["round"] == state["round"] + 1
    assert await relay.call("food", "quantity", body) == (200, {"refused": "late"})
    found = {"found": ["Киевская, 1", "Киевская, 2"]}
    assert await relay.call("food", "suggest", {"words": "Киевская"}) == (200, found)
    assert await relay.call("food", "gone", {}) == (200, {})


async def test_a_change_goes_with_the_loopback_origin_and_json(server):
    page = server(body=b'{"refused": ""}')
    relay = PageRelay(1)
    relay.sanitize(announce(page.url))
    await relay.call("food", "pay", {"round": 1})
    await relay.call("food", "state", None)
    method, path, headers, body = page.seen[0]
    assert (method, path, json.loads(body)) == ("POST", "/secret/pay", {"round": 1})
    assert headers["Origin"] == f"http://{page.host}" and headers["Host"] == page.host
    assert headers["Content-Type"] == "application/json"
    assert page.seen[1][:2] == ("GET", "/secret/state") and "Origin" not in page.seen[1][2]


def test_the_fake_page_refuses_another_origin(order):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", int(order.url.split(":")[2].split("/")[0]), timeout=5)
    connection.request("POST", f"/{SCREEN_TOKEN}/pay", b'{"round": 1}', {"Origin": "http://evil.example"})
    assert connection.getresponse().status == 403
    connection.close()
    assert order.answer == ""


@pytest.mark.parametrize("page_id, name, body, status", [
    ("other", "state", None, 404),
    ("food", "../state", {}, 404),
    ("food", "style.css", {}, 404),
    ("food", "pay", None, 400),
    ("food", "pay", [1], 400),
])
async def test_what_the_page_does_not_have_is_never_asked_for(server, page_id, name, body, status):
    page = server()
    relay = PageRelay(1)
    relay.sanitize(announce(page.url))
    assert await relay.call(page_id, name, body) == (status, None)
    assert page.seen == []


@pytest.mark.parametrize("kwargs, status", [
    ({"body": b"<html>a page</html>"}, 0),
    ({"body": b"[1, 2]"}, 0),
    ({"body": b'{"a": "' + b"x" * pages.MAX_REPLY_BYTES + b'"}'}, 0),
    ({"body": b"[" * 200_000}, 0),
    ({"status": 403}, 403),
    ({"status": 302, "headers": {"Location": "http://example.com/"}}, 302),
], ids=["not json", "not an object", "too big", "too deep", "refused", "redirect"])
async def test_only_a_small_json_object_comes_back_and_redirects_are_not_followed(server, kwargs, status):
    page = server(**kwargs)
    relay = PageRelay(1)
    relay.sanitize(announce(page.url))
    assert await relay.call("food", "state", None) == (status, None)
    assert len(page.seen) == 1


async def test_a_page_that_is_gone_answers_nothing(server):
    page = server()
    relay = PageRelay(1)
    relay.sanitize(announce(page.url))
    page.close()
    assert await relay.call("food", "state", None) == (0, None)
    relay.stop()
    assert await relay.call("food", "state", None) == (404, None)


async def test_a_line_from_kvist_reaches_the_server_without_the_address(tmp_path):
    recorder = Recorder()
    task = make(tmp_path, "quick", recorder)
    await task._handle_line(json.dumps(announce(f"http://127.0.0.1:4100/{SCREEN_TOKEN}/")).encode())
    assert SCREEN_TOKEN not in json.dumps(recorder.messages)
    assert recorder.events("order_page") == [{"type": "order_page", "page_id": "food", "state": "open", "url": ""}]


async def test_a_call_for_a_task_that_is_not_here_is_answered(tmp_path):
    runner = Runner(config(tmp_path))
    await runner.handle({"type": "page_call", "task_id": 9, "page_id": "food", "call_id": "c1", "name": "state"})
    await asyncio.gather(*runner._jobs)
    assert list(runner._outbox) == [{"type": "page_answer", "task_id": 9, "call_id": "c1", "status": 404, "data": None}]


async def test_a_slow_page_does_not_hold_up_the_other_messages(tmp_path, monkeypatch):
    release = threading.Event()

    def slow(*_args):
        release.wait(5)
        return 200, {"phase": "confirm"}

    monkeypatch.setattr(pages, "_ask", slow)
    runner = Runner(config(tmp_path))
    task = make(tmp_path, "quick", Recorder())
    task.pages.sanitize(announce("http://127.0.0.1:4100/x/"))
    runner.tasks[5] = task
    call = {"type": "page_call", "task_id": 5, "page_id": "food", "call_id": "c2", "name": "state"}
    await asyncio.wait_for(runner.handle(call), 1)
    await asyncio.wait_for(runner.handle({"type": "migration_ping", "nonce": "n"}), 1)
    assert [message["type"] for message in runner._outbox] == ["migration_pong"]
    release.set()
    await asyncio.gather(*runner._jobs)
    assert runner._outbox[-1] == {"type": "page_answer", "task_id": 5, "call_id": "c2", "status": 200,
                                  "data": {"phase": "confirm"}}


async def until(check, timeout: float = 10.0):
    async with asyncio.timeout(timeout):
        while not (value := check()):
            await asyncio.sleep(0.02)
    return value


async def test_an_order_of_the_fake_kvist_is_paid_through_the_relay(tmp_path):
    recorder = Recorder()
    task = make(tmp_path, "order 20", recorder)
    running = asyncio.create_task(run(task, 40))
    await until(lambda: recorder.events("order_page"))
    status, state = await task.pages.call("food", "state", None)
    assert status == 200 and len(state["lines"]) == 2 and len(state["offers"]) == 2
    assert await task.pages.call("food", "pay", {"round": state["round"]}) == (200, {"refused": ""})
    window = await until(lambda: [e for e in recorder.events("screen") if e["state"] == "running"])
    assert window[0]["purpose"] == "pay" and window[0]["control"] == "person" and window[0]["frame_url"] == ""
    await until(lambda: recorder.events("screen")[-1]["state"] == "closed")

    async def ordered() -> bool:
        return (await task.pages.call("food", "state", None))[1]["phase"] == "ordered"

    async with asyncio.timeout(10):
        while not await ordered():
            await asyncio.sleep(0.05)
    assert await task.pages.call("food", "close", {}) == (200, {"refused": ""})
    await running
    assert [event["state"] for event in recorder.events("order_page")] == ["open", "closed"]
    assert SCREEN_TOKEN not in json.dumps(recorder.messages)
    assert task.pages.open_events() == []
