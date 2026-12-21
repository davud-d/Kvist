# -*- coding: utf-8 -*-
"""The browser MCP server: pointer paths, key chords, the WebSocket client, finding the browser, batches, Stop."""
from __future__ import annotations

import base64
import hashlib
import json
import queue
import random
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kernel.browser_mcp import endpoint
from kernel.browser_mcp.controller import STOPPED, Controller, ToolError, normalize_url
from kernel.browser_mcp.drivers import Tab
from kernel.browser_mcp.keys import parse_chord
from kernel.browser_mcp.motion import path, travel_ms
from kernel.browser_mcp.server import TOOLS, Server
from kernel.browser_mcp.websocket import WebSocket
from kernel.tests.conftest import requires_posix


def test_the_pointer_ends_exactly_on_the_target_and_long_reaches_take_longer():
    points = path((10, 10), (900, 500), random.Random(1))

    assert points[-1] == (900, 500)
    assert len(points) > len(path((10, 10), (60, 40), random.Random(1)))
    assert travel_ms(1000) < 1100 and travel_ms(1000) > travel_ms(50)
    assert path((5, 5), (6, 5)) == [(6, 5)]
    assert points != path((10, 10), (900, 500), random.Random(2))


def test_chords_name_the_key_not_the_letter_it_would_type():
    chord = parse_chord("Ctrl+A")
    assert chord.modifiers == ("ctrl",) and chord.key.key == "a" and chord.key.code == "KeyA"
    assert parse_chord("ctrl+shift+t").key.key == "T"
    assert parse_chord("Esc").key.key == "Escape" and parse_chord("enter").key.text == "\r"
    assert parse_chord("Cmd+L").modifiers == ("meta",)
    with pytest.raises(ValueError):
        parse_chord("Hyper+X")
    with pytest.raises(ValueError):
        parse_chord("NoSuchKey")


def _serve_websocket(sock: socket.socket, frames: list[bytes]) -> None:
    connection, _ = sock.accept()
    request = b""
    while b"\r\n\r\n" not in request:
        request += connection.recv(4096)
    key = re.search(rb"Sec-WebSocket-Key: (\S+)", request).group(1)
    accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n" + b"".join(frames))
    time.sleep(0.5)
    connection.close()


def test_the_websocket_client_joins_fragments_and_answers_pings():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    text = json.dumps({"id": 1, "result": {"word": "привет" * 30}}).encode()
    frames = [bytes([0x89, 2]) + b"hi", bytes([0x01, 126]) + struct.pack("!H", 100) + text[:100],
              bytes([0x80, 126]) + struct.pack("!H", len(text) - 100) + text[100:]]
    thread = threading.Thread(target=_serve_websocket, args=(server, frames), daemon=True)
    thread.start()

    ws = WebSocket(f"ws://127.0.0.1:{server.getsockname()[1]}/devtools/browser/x")

    assert json.loads(ws.recv())["result"]["word"] == "привет" * 30
    ws.close()


def test_the_endpoint_spec_and_the_port_file(tmp_path):
    assert endpoint.parse_spec("9333") == endpoint.Candidate("127.0.0.1", 9333, "")
    assert endpoint.parse_spec("ws://127.0.0.1:9222/session").ws_path == "/session"
    port_file = tmp_path / "DevToolsActivePort"
    port_file.write_text("40123\n/devtools/browser/abc\n")
    assert endpoint.read_port_file(port_file) == endpoint.Candidate("127.0.0.1", 40123, "/devtools/browser/abc")


def test_an_app_on_the_debugging_port_is_not_taken_for_the_browser(monkeypatch):
    monkeypatch.setattr(endpoint, "_cdp_version", lambda _candidate: {
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/x",
        "User-Agent": "Mozilla/5.0 Chrome/151.0 Spotify/1.3.8 Safari/537.36"})

    with pytest.raises(endpoint.EndpointError, match="Spotify"):
        endpoint.connect_candidate(endpoint.Candidate("127.0.0.1", 9222, ""))


def test_only_web_addresses_open():
    assert normalize_url("example.org/a") == "https://example.org/a"
    assert normalize_url("localhost:8080/x") == "https://localhost:8080/x"
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "chrome://settings"):
        with pytest.raises(ToolError):
            normalize_url(bad)


class FakeDriver:
    """Answers the page helpers' calls the way the page would; records the input it gets."""

    protocol = "cdp"
    product = "Fake/1"

    def __init__(self) -> None:
        self.input: list[tuple] = []
        self.stopped = False
        self.page: dict[str, object] = {"k.info()": {"w": 1000, "h": 700, "url": "http://site/", "title": "Site",
                                                     "ready": "complete", "mac": False}}

    def tabs(self):
        return [Tab("T1", "http://site/", "Site")]

    def activate(self, tab):
        pass

    def add_preload(self, tab, source):
        return "p1"

    def remove_preload(self, tab, handle):
        self.input.append(("unpreload",))

    def evaluate(self, tab, source, timeout=15.0):
        if not source.startswith("(async"):
            return "3"
        expression = source.rsplit("return JSON.stringify(await (", 1)[1].rsplit("));", 1)[0]
        if expression == "k.stopped":
            return json.dumps(self.stopped)
        if expression.startswith("k.target("):
            ref = json.loads(expression[len("k.target("):-1])
            return json.dumps({"x": 100, "y": 200, "label": f"button {ref}"} if ref != "e9" else {"error": "e9 is gone"})
        if expression.startswith("k.at("):
            return json.dumps("div")
        return json.dumps(self.page.get(expression))

    def move(self, tab, points, cancelled):
        self.input.append(("move", points[-1]))

    def button(self, tab, x, y, pressed, button, clicks):
        self.input.append(("down" if pressed else "up", button, clicks))

    def press(self, tab, chord, hold=0.0):
        self.input.append(("press", chord.modifiers, chord.key.key, hold))

    def type_text(self, tab, text, pauses):
        self.input.append(("type", text))

    def insert_text(self, tab, text):
        self.input.append(("insert", text))

    def wheel(self, tab, x, y, dx, dy):
        self.input.append(("wheel", dx, dy))

    def screenshot(self, tab):
        return b"\xff\xd8jpeg"

    def close(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr("kernel.browser_mcp.controller._pause", lambda low, high: None)
    driver = FakeDriver()
    return driver, Controller(connect=lambda _spec: driver)


def test_a_batch_runs_in_order_with_held_keys_and_buttons(fake):
    driver, control = fake

    report, ok = control.act([{"click": "e1", "count": 2}, {"press": "Ctrl+Shift+T", "hold_ms": 300},
                              {"type": "привет", "into": [50, 60]}, {"click": "e2", "hold_ms": 10}])

    assert ok, report
    downs = [item for item in driver.input if item[0] == "down"]
    assert downs[:2] == [("down", "left", 1), ("down", "left", 2)]
    assert ("press", ("ctrl", "shift"), "T", 0.3) in driver.input
    assert ("type", "привет") in driver.input
    assert "double-clicked button e1" in report and "held 10 ms" in report


@pytest.mark.parametrize("stop_on_page", [False, True])
def test_a_long_left_hold_twitches_near_the_anchor_and_releases_when_stopped(fake, monkeypatch, stop_on_page):
    driver, control = fake
    original_move = driver.move
    twitches = []

    def move(tab, points, cancelled):
        original_move(tab, points, cancelled)
        if driver.input[-2:-1] != [("down", "left", 1)]:
            return
        twitches.extend(points)
        if stop_on_page:
            driver.stopped = True
        else:
            control.cancel.set()

    monkeypatch.setattr(driver, "move", move)
    step = {"click": [0, 0], "hold_ms": 30000}
    if stop_on_page:
        with pytest.raises(ToolError, match="pressed Stop"):
            control.act([step])
    else:
        report, ok = control.act([step])
        assert not ok and "cancelled" in report

    assert twitches[-1] == (0, 0)
    assert any(point != (0, 0) for point in twitches)
    assert all(0 <= x <= 1 and 0 <= y <= 1 for x, y in twitches)
    assert driver.input[-1] == ("up", "left", 1)


def test_server_shutdown_releases_an_active_left_hold_before_closing_the_driver(fake, monkeypatch):
    driver, control = fake
    pressed = threading.Event()
    original_button = driver.button

    def button(tab, x, y, down, name, clicks):
        original_button(tab, x, y, down, name, clicks)
        if down:
            pressed.set()

    monkeypatch.setattr(driver, "button", button)
    monkeypatch.setattr(driver, "close", lambda: driver.input.append(("closed",)))
    server = Server(control, lambda _message: None)
    server.handle({"id": 1, "method": "tools/call", "params": {
        "name": "browser_act", "arguments": {"steps": [{"click": "e1", "hold_ms": 30000}]},
    }})
    assert pressed.wait(2)
    server.shutdown()
    assert driver.input.index(("up", "left", 1)) < driver.input.index(("closed",))


def test_a_batch_stops_at_the_first_failure_and_says_what_was_not_run(fake):
    driver, control = fake

    report, ok = control.act([{"click": "e1"}, {"click": "e9"}, {"press": "Enter"}])

    assert not ok
    assert "2. FAILED: e9 is gone; steps 3–3 were not run" in report
    assert not any(item[0] == "press" for item in driver.input)


def test_a_long_text_is_inserted_at_once_and_bad_steps_are_explained(fake):
    driver, control = fake

    control.act([{"type": "x" * 500}])
    report, ok = control.act([{"click": "e1", "press": "Enter"}])

    assert ("insert", "x" * 500) in driver.input
    assert not ok and "exactly one of" in report


def test_after_stop_every_tool_refuses(fake):
    driver, control = fake
    control.snapshot(False)
    driver.stopped = True

    with pytest.raises(ToolError, match="pressed Stop"):
        control.act([{"click": "e1"}])
    with pytest.raises(ToolError, match="pressed Stop"):
        control.open_tab("example.org")
    assert ("unpreload",) in driver.input


def test_stop_lasts_for_the_turn_and_the_next_turn_takes_the_tab_back(monkeypatch):
    monkeypatch.setattr("kernel.browser_mcp.controller._pause", lambda low, high: None)
    driver = FakeDriver()
    driver.stopped = True  # pressed in an earlier turn; that turn's server is gone
    asked = []
    original = driver.evaluate
    driver.evaluate = lambda tab, source, timeout=15.0: asked.append(source) or original(tab, source, timeout)

    Controller(connect=lambda _spec: driver).list_tabs()

    assert any("k.resume()" in source for source in asked)
    assert "ask them what went wrong" in STOPPED and "Do not try to get around it" in STOPPED


def test_the_server_returns_a_look_after_the_batch(fake):
    driver, control = fake
    replies = []
    server = Server(control, replies.append)

    result = server.call("browser_act", {"steps": [{"click": "e1"}], "look": "screenshot"})

    assert result["content"][1] == {"type": "image", "mimeType": "image/jpeg",
                                    "data": base64.b64encode(b"\xff\xd8jpeg").decode()}
    assert {tool["name"] for tool in TOOLS} >= {"browser_act", "browser_snapshot", "browser_open_tab", "browser_close_tab"}
    assert STOPPED.startswith("The person pressed Stop")


def test_the_server_asks_which_browser_to_use_and_retries_with_the_selected_id(fake, monkeypatch):
    driver, _control = fake
    bridge = FakeDriver()
    bridge.product = "Waterfox 140"
    bridge.close = lambda: None
    zen = endpoint.Candidate("127.0.0.1", 9444, "/session")
    connections = []
    monkeypatch.setattr(endpoint, "_bridge", lambda _errors: bridge)
    monkeypatch.setattr(endpoint, "_debug_browsers", lambda: [endpoint.Browser("bidi:9444", "Zen", zen)])
    monkeypatch.setattr(endpoint, "connect_candidate", lambda candidate: connections.append(candidate) or driver)
    replies = queue.Queue()
    server = Server(Controller(), replies.put)
    try:
        server.handle({"method": "tools/call", "id": 1, "params": {"name": "browser_tabs"}})
        result = replies.get(timeout=2)["result"]
        message = result["content"][0]["text"]
        assert result["isError"] and "Ask the user which browser" in message
        assert 'Zen (browser: "bidi:9444")' in message and "Waterfox 140" in message
        assert not connections and not bridge.input
        assert all("browser" in tool["inputSchema"]["properties"] for tool in TOOLS)

        server.handle({"method": "tools/call", "id": 2, "params": {
            "name": "browser_tabs", "arguments": {"browser": "bidi:9444"},
        }})
        assert not replies.get(timeout=2)["result"]["isError"]
        assert not server.call("browser_snapshot", {})["isError"]
        assert connections == [zen]
    finally:
        server.shutdown()


def test_discovery_reads_zen_profiles_and_ignores_stale_bidi_endpoints(tmp_path, monkeypatch):
    config = tmp_path / "zen"
    config.mkdir()
    (config / "profiles.ini").write_text("[Profile0]\nPath=active\n[Profile1]\nPath=closed\n", encoding="utf-8")
    for name, port in (("active", 9444), ("closed", 9555)):
        profile = config / name
        profile.mkdir()
        (profile / "WebDriverBiDiServer.json").write_text(
            json.dumps({"ws_host": "127.0.0.1", "ws_port": port}), encoding="utf-8")
    monkeypatch.setattr(endpoint, "_config_root", lambda: tmp_path)
    monkeypatch.setattr(endpoint.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(endpoint.sys, "platform", "linux")
    monkeypatch.setattr(endpoint, "_listening", lambda candidate: candidate.port == 9444)
    monkeypatch.setattr(endpoint, "_bidi_listening", lambda candidate: candidate.port == 9444)

    assert endpoint._debug_browsers() == [
        endpoint.Browser("bidi:9444", "Zen", endpoint.Candidate("127.0.0.1", 9444, "/session"))]


# --- the real thing ---------------------------------------------------------------------

PAGE = """<!doctype html><meta charset="utf-8"><title>Form</title>
<label>Name <input id="name"></label> <button onclick="log('next')">Next</button>
<div style="height:2000px"></div><button onclick="log('far')">Far</button><pre id="log"></pre>
<script>function log(m){document.getElementById('log').textContent += m + '\\n'}
addEventListener('mousedown', e => log('down ' + e.isTrusted));
addEventListener('mouseup', e => log('up ' + e.isTrusted));
addEventListener('mousemove', e => e.buttons === 1 && log('held move ' + e.isTrusted));
addEventListener('keydown', e => e.key === 'Enter' && log('enter ' + e.isTrusted));</script>"""


@pytest.mark.slow
def test_a_real_chromium_gets_trusted_input_and_scrolls_by_wheel(tmp_path):
    binary = shutil.which("chromium") or shutil.which("google-chrome")
    if binary is None:
        pytest.skip("no Chromium here")
    (tmp_path / "index.html").write_text(PAGE, encoding="utf-8")
    site = ThreadingHTTPServer(("127.0.0.1", 0), lambda *args: SimpleHTTPRequestHandler(*args, directory=str(tmp_path)))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    chromium_log = tmp_path / "chromium.log"
    # --password-store=basic: on a CI runner with no desktop session Chromium can wait on a keyring over D-Bus.
    with chromium_log.open("wb") as log_file:
        browser = subprocess.Popen([binary, "--headless=new", f"--remote-debugging-port={port}",
                                    f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run",
                                    "--password-store=basic", "about:blank"],
                                   stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        # A cold first start on a shared CI runner took over 20 s.
        deadline = time.monotonic() + 60
        while endpoint._cdp_version(endpoint.Candidate("127.0.0.1", port, "")) is None:
            started = browser.poll() is None and time.monotonic() < deadline
            assert started, "Chromium did not open its debugging port:\n" + chromium_log.read_text(errors="replace")[-4000:]
            time.sleep(0.2)
        control = Controller(str(port))
        control.navigate(f"http://127.0.0.1:{site.server_address[1]}/", "")
        snapshot = control.snapshot(True)
        refs = dict(re.findall(r"\[(e\d+)\] \w+ \"(\w+)\"", snapshot))
        by_name = {name: ref for ref, name in refs.items()}

        report, ok = control.act([{"type": "Kvist\n", "into": by_name["Name"]}, {"click": by_name["Next"]},
                                  {"click": by_name["Far"]}])

        assert ok, report
        log = control.page_text(5000)
        assert "enter true" in log and "next" in log and "far" in log and "down false" not in log
        assert control._work("scrollY") > 0
        control._work("""(() => {
            const mark = globalThis.holdCheck = {first: null, last: null, angles: new Set()};
            const set = CSSStyleDeclaration.prototype.setProperty;
            CSSStyleDeclaration.prototype.setProperty = function(name, value, priority) {
                if (name === 'transform' && value.startsWith('scale(.84) rotate(')) {
                    mark.first ??= performance.now();
                    mark.last = performance.now();
                    mark.angles.add(value);
                    mark.style = this;
                }
                return set.call(this, name, value, priority);
            };
        })()""")
        before = time.monotonic()
        report, ok = control.act([{"click": by_name["Far"], "hold_ms": 20000}])
        assert ok and "held 20000 ms" in report
        assert time.monotonic() - before >= 20
        assert "held move true" in control.page_text(5000)
        span, angles, released = control._work(
            "[holdCheck.last - holdCheck.first, holdCheck.angles.size, holdCheck.style?.transform === 'none']")
        assert span >= 18500 and angles > 10 and released
        control.shutdown()
    finally:
        browser.terminate()
        try:
            browser.wait(10)
        except subprocess.TimeoutExpired:
            # A hung Chromium must not replace the test's own failure with a teardown timeout.
            browser.kill()
            browser.wait(10)
        site.shutdown()


class FakeBrowser:
    """A browser end of the relay's WebSocket: answers every command and remembers it."""

    def __init__(self, url: str) -> None:
        self.sent: list[dict] = []
        self.sessions = 0
        self._inbox: "queue.Queue[str]" = queue.Queue()
        FakeBrowser.last = self

    def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        result = {"script": f"s{len(self.sent)}"} if message["method"] == "script.addPreloadScript" else {}
        if message["method"] == "session.new":
            self.sessions += 1
            result = {"sessionId": "x", "capabilities": {"browserName": "waterfox", "browserVersion": "140"}}
        self._inbox.put(json.dumps({"id": message["id"], "type": "success", "result": result}))

    def recv(self) -> str:
        return self._inbox.get()

    def close(self) -> None:
        pass


def test_the_relay_shares_one_session_and_cleans_up_after_a_server_that_died():
    from kernel.browser_mcp.drivers import BidiDriver
    from kernel.browser_mcp.relay import Relay

    relay = Relay("ws://127.0.0.1:1/session", connect=FakeBrowser)

    def server():
        ours, theirs = socket.socketpair()
        threading.Thread(target=relay.serve_client, args=(theirs,), daemon=True).start()
        return ours, BidiDriver(_SocketLines(ours))

    first, driver = server()
    assert driver.product == "waterfox 140"
    assert driver.add_preload("T1", "1") == "s2"
    driver._call("input.performActions", {"context": "T1", "actions": []})
    first.shutdown(socket.SHUT_RDWR)  # killed: no session.end, no cleanup of its own
    deadline = time.monotonic() + 5
    while not any(m["method"] == "input.releaseActions" for m in FakeBrowser.last.sent):
        assert time.monotonic() < deadline, FakeBrowser.last.sent
        time.sleep(0.05)

    _second, again = server()

    methods = [m["method"] for m in FakeBrowser.last.sent]
    assert {"method": "script.removePreloadScript", "params": {"script": "s2"}}.items() <= {
        k: v for k, v in next(m for m in FakeBrowser.last.sent if m["method"] == "script.removePreloadScript").items()
        if k != "id"}.items()
    assert methods.count("session.new") == 1 and again.product == "waterfox 140"


class _SocketLines:
    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._reader = sock.makefile("rb")

    def send(self, text: str) -> None:
        self._sock.sendall(text.encode() + b"\n")

    def recv(self) -> str:
        from kernel.browser_mcp.websocket import WebSocketError

        line = self._reader.readline()
        if not line:
            raise WebSocketError("closed")
        return line.decode()

    def close(self) -> None:
        self._sock.close()


@requires_posix
def test_the_relay_drops_a_client_whose_line_never_ends(monkeypatch):
    from kernel.browser_mcp import relay

    monkeypatch.setattr(relay, "MAX_LINE", 64)
    ours, theirs = socket.socketpair()
    server = threading.Thread(target=relay.Relay("ws://127.0.0.1:1/session").serve_client, args=(theirs,), daemon=True)
    server.start()
    with ours:
        ours.settimeout(5)
        ours.sendall(b"x" * 65)
        assert ours.recv(1) == b""
    server.join(5)
    assert not server.is_alive()


def test_the_bridge_driver_speaks_the_bridge_protocol_and_reports_refused_pages():
    from kernel.browser_mcp.drivers import BridgeDriver, PageRefused

    ours, theirs = socket.socketpair()
    calls: list[dict] = []

    def bridge() -> None:
        for line in theirs.makefile("rb"):
            request = json.loads(line)
            calls.append(request)
            method = request["method"]
            reply: dict = {"id": request["id"], "result": None}
            if method == "hello":
                reply["result"] = {"product": "Waterfox 140.6.0", "version": 1}
            elif method == "tabs":
                reply["result"] = [{"id": "w1", "url": "about:welcome", "title": "Welcome", "active": True}]
            elif method == "focused":
                reply["result"] = "w1"
            elif method == "evaluate":
                reply = {"id": request["id"], "error": "the browser's own page", "code": "page_refused"}
            theirs.sendall(json.dumps(reply).encode() + b"\n")

    threading.Thread(target=bridge, daemon=True).start()
    driver = BridgeDriver(_SocketLines(ours))

    assert driver.product == "Waterfox 140.6.0" and driver.focused() == "w1"
    assert [tab.url for tab in driver.tabs()] == ["about:welcome"]
    with pytest.raises(PageRefused):
        driver.evaluate("w1", "1")
    driver.press("w1", parse_chord("Ctrl+A"), 0.0)
    keys = [(c["params"]["type"], c["params"]["key"]) for c in calls if c["method"] == "key"]
    assert keys == [("down", "Control"), ("down", "a"), ("up", "a"), ("up", "Control")]
    driver.close()


def test_an_installed_bridge_without_a_restarted_browser_says_restart_and_skips_apps_on_the_port(tmp_path, monkeypatch):
    folder = tmp_path / "browser-bridge"
    folder.mkdir()
    (folder / "bridge.js").write_text("// bridge")
    monkeypatch.setattr(endpoint, "bridge_folder", lambda: folder)
    monkeypatch.setattr(endpoint, "bridge_sockets", lambda: [tmp_path / "missing.sock"])
    monkeypatch.setattr(endpoint, "port_files", lambda: [])
    monkeypatch.setattr(endpoint, "_listening", lambda _candidate: True)
    monkeypatch.setattr(endpoint, "_cdp_version", lambda _candidate: {
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/x",
        "User-Agent": "Mozilla/5.0 Chrome/151.0 Spotify/1.3.8 Safari/537.36"})

    with pytest.raises(endpoint.EndpointError) as raised:
        endpoint.connect()

    assert "restart" in str(raised.value) and "Spotify" not in str(raised.value)

    (folder / "bridge.js").unlink()
    with pytest.raises(endpoint.EndpointError, match="found no browser it can use"):
        endpoint.connect()


# --- the bridge and relay sockets: never a path another user can create first ------------------------------


def _short_socket(tmp_dir: Path, name: str = "s.sock") -> socket.socket:
    """A listening unix socket under a short path (the OS limit is about 104 bytes)."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(tmp_dir / name))
    server.listen(1)
    return server


@pytest.fixture
def short_dir():
    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="kv"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@requires_posix
def test_a_socket_is_trusted_only_when_it_is_a_socket_of_this_user(short_dir, monkeypatch):
    import os

    from kernel.browser_mcp.relay import owned_socket

    server = _short_socket(short_dir)
    (short_dir / "plain").write_text("x")
    (short_dir / "link").symlink_to(short_dir / "s.sock")

    assert owned_socket(short_dir / "s.sock") is True
    assert owned_socket(short_dir / "plain") is False
    assert owned_socket(short_dir / "link") is False
    assert owned_socket(short_dir / "missing") is False
    monkeypatch.setattr(os, "getuid", lambda: os.geteuid() + 1)
    assert owned_socket(short_dir / "s.sock") is False
    server.close()


def test_the_bridge_is_looked_for_in_the_runtime_dir_and_the_private_folder_never_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))

    assert endpoint.bridge_sockets() == [
        tmp_path / "run" / "kvist-browser-bridge.sock",
        tmp_path / "home" / ".kvist" / "browser-bridge" / "bridge.sock",
    ]


@requires_posix
def test_a_bridge_socket_of_another_user_is_skipped_without_connecting(short_dir, monkeypatch):
    import os

    server = _short_socket(short_dir)
    server.settimeout(0.3)
    monkeypatch.setattr(endpoint, "bridge_sockets", lambda: [short_dir / "s.sock"])
    monkeypatch.setattr(os, "getuid", lambda: os.geteuid() + 1)
    errors: list[str] = []

    assert endpoint._bridge(errors) is None

    with pytest.raises(socket.timeout):
        server.accept()
    assert errors and "not a socket of yours" in errors[0]
    server.close()


@requires_posix
def test_the_relay_socket_falls_back_to_the_private_folder_not_tmp(tmp_path, monkeypatch):
    import os

    from kernel.browser_mcp import relay

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(os, "getuid", lambda: 4_000_000_000)  # no /run/user/<uid> there

    path = relay.socket_path(9223)

    assert path == tmp_path / "home" / ".kvist" / "browser-bridge" / "kvist-browser-relay-9223.sock"


@requires_posix
def test_listening_in_the_private_folder_makes_it_0700_and_a_too_long_path_is_refused(tmp_path, monkeypatch):
    import stat

    from kernel.browser_mcp import relay

    home = Path(__import__("tempfile").mkdtemp(prefix="kv"))
    try:
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        folder = home / ".kvist" / "browser-bridge"
        folder.mkdir(parents=True, mode=0o755)
        server = relay.listen(folder / "r.sock")
        server.close()
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700

        long_home = tmp_path / ("h" * 120)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: long_home))
        with pytest.raises(SystemExit, match="too long"):
            relay.listen(long_home / ".kvist" / "browser-bridge" / "r.sock")
    finally:
        shutil.rmtree(home, ignore_errors=True)
