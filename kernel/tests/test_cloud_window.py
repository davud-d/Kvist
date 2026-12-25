# -*- coding: utf-8 -*-
"""The window of Kvist Cloud: what is said of it to the page, and once for real where Xvfb and Chromium are installed."""
from __future__ import annotations

import http.server
import json
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from kernel.browser_mcp.drivers import DriverError
from kernel.food.connected import note_connection
from kernel.plugins.screen import ScreenViewer, clean_input

PAGE = b"""<!doctype html><meta name=viewport content="width=device-width"><title>Sign in</title>
<style>body{margin:0;height:3000px}input{position:absolute;left:42px;width:336px;height:50px;border:0}</style>
<input id=phone type=tel style="top:76px"><input id=code autocomplete=one-time-code style="top:152px">
<input type=checkbox style="top:300px"><input hidden>
<script>phone.oninput = () => document.cookie = "typed=" + phone.value</script>"""


class Ui:
    def __init__(self):
        self.shown, self.asked = [], []

    def print_screen(self, payload):
        self.shown.append(payload)

    def person_is_asked(self, waiting):
        self.asked.append(waiting)


def until(true, seconds=15.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.02)
    pytest.fail("it did not happen in time")


def post(url, body):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(request, timeout=5).read())


def test_a_finger_scrolls_by_pixels_only_where_that_is_played():
    turned = {"t": "wheel", "x": 0.5, "y": 0.5, "dx": 0, "dy": 260, "px": True}
    assert clean_input(turned, takes_pixels=True) == {**turned}
    assert clean_input(turned) == {"t": "wheel", "x": 0.5, "y": 0.5, "dx": 0, "dy": 3}
    assert clean_input({**turned, "dy": 9e9}, takes_pixels=True)["dy"] == 2000
    assert clean_input({**turned, "px": "yes"})["dy"] == 20
    assert ScreenViewer.__init__ and not ScreenViewer(".").takes_pixels


def test_the_settings_page_learns_what_is_connected_and_only_in_the_cloud(tmp_path, monkeypatch):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    file = tmp_path / "plugins" / "data" / "connected.json"
    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    note_connection("eda", "kg")
    assert not file.exists()

    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    note_connection("eda", "kg")
    note_connection("wb", "")
    assert json.loads(file.read_text()) == {"eda": "kg", "wb": ""}
    note_connection("eda", None)
    note_connection("eda", None)
    assert json.loads(file.read_text()) == {"wb": ""}


@pytest.fixture
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://localhost:{server.server_port}/"
    server.shutdown()


real = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("Xvfb")
                          or not (shutil.which("chromium") or shutil.which("google-chrome")), reason="needs Xvfb and Chromium")


@real
def test_the_person_types_into_the_window_and_closes_it(site, tmp_path, monkeypatch):
    from kernel.food.cloud_window import PHONE, food_window

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    ui = Ui()
    window = food_window(PHONE, ui, "ru")
    try:
        with pytest.raises(DriverError, match="another task"):
            food_window(PHONE, ui, "ru")
        window.navigate(window.front(), site)
        window.show("sign_in", "localhost")
        assert ui.shown[0]["state"] == "starting" and ui.asked == [True]
        until(lambda: ui.shown[-1]["state"] == "running")
        shown = ui.shown[-1]
        assert (shown["purpose"], shown["service"], shown["address"], shown["control"]) == ("sign_in", "eda", "localhost", "person")
        phone, code = shown["fields"]
        assert (phone["kind"], code["kind"]) == ("tel", "code")
        assert phone["x"] == pytest.approx(0.1, abs=0.01) and phone["y"] == pytest.approx(0.1, abs=0.01)

        at = {"x": phone["x"] + phone["w"] / 2, "y": phone["y"] + phone["h"] / 2}
        post(shown["input_url"], {"events": [{"t": "down", "button": 1, **at}, {"t": "up", "button": 1, **at},
                                             *({"t": "key", "key": key, "down": down} for key in "12" for down in (True, False)),
                                             {"t": "text", "text": "345"}, {"t": "key", "key": "Backspace", "down": True}]})
        until(lambda: window.evaluate(window.front(), "phone.value") == "1234")
        assert {"name": "typed", "value": "1234"}.items() <= window.cookies("localhost")[0].items() or window.cookies("localhost") == []
        post(shown["input_url"], {"events": [{"t": "wheel", "dx": 0, "dy": 150, "px": True, **at}]})
        until(lambda: float(window.evaluate(window.front(), "String(scrollY)")) == 150)

        post(shown["done_url"], {})
        until(lambda: window.given_up)
    finally:
        window.close()
    assert ui.shown[-1]["state"] == "closed" and not ui.shown[-1]["input_url"] and ui.asked == [True, False]
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(shown["frame_url"], timeout=2)
    # The profile is free again, for the payment.
    food_window(PHONE, ui, "ru").close()
