# -*- coding: utf-8 -*-
"""The order page's server: what Kvist has put together, and what the person does with it.

Served on the loopback address under a random path, for one browser tab. The page asks for the state every second; the
way back is a POST that is accepted only from the page itself. Its files are in ``page_files``.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from kernel.food.eda import COUNTRIES

_FOLDER = Path(__file__).with_name("page_files")
_FILES = {"": ("index.html", "text/html; charset=utf-8"), "style.css": ("style.css", "text/css; charset=utf-8"),
          "app.js": ("app.js", "text/javascript; charset=utf-8"), "texts.js": ("texts.js", "text/javascript; charset=utf-8"),
          "GolosText.woff2": ("GolosText.woff2", "font/woff2"),
          "SofiaSansCondensed-Black.woff2": ("SofiaSansCondensed-Black.woff2", "font/woff2")}
_POLICY = ("default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self'; "
           "img-src " + " ".join(f"https://{country.host}" for country in COUNTRIES.values()) + " https://avatars.mds.yandex.net; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
_ACTIONS = frozenset({"pay", "wrong", "close", "address", "quantity", "offer", "suggest"})
_MAX_BODY = 8192
# A tab in the background is let ask only about once a minute.
_WATCHED_SECONDS = 75.0


class OrderPage:
    def __init__(self, act: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        """``act(name, body)`` carries out one of ``_ACTIONS`` and gives the reply for the page."""
        self._act = act
        self._state: dict[str, Any] = {"phase": "changing"}
        self._asked_at = 0.0
        self._path = "/" + secrets.token_urlsafe(24) + "/"
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._host = f"127.0.0.1:{self._server.server_port}"
        self.url = f"http://{self._host}{self._path}"
        threading.Thread(target=self._server.serve_forever, name="kvist-food-page", daemon=True).start()

    def show(self, state: dict[str, Any]) -> None:
        self._state = state

    def is_watched(self) -> bool:
        """Whether a tab still shows the page."""
        return time.monotonic() - self._asked_at < _WATCHED_SECONDS if self._asked_at else False

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        page = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.headers.get("Host") != page._host:
                    self.send_error(403)
                    return
                name = self.path.removeprefix(page._path) if self.path.startswith(page._path) else None
                if name == "state":
                    page._asked_at = time.monotonic()
                    self._reply("application/json", json.dumps(page._state, ensure_ascii=False).encode("utf-8"))
                elif name in _FILES:
                    file, kind = _FILES[name]
                    self._reply(kind, (_FOLDER / file).read_bytes())
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                name = self.path.removeprefix(page._path) if self.path.startswith(page._path) else ""
                if self.headers.get("Host") != page._host or self.headers.get("Origin") != f"http://{page._host}":
                    self.send_error(403)
                    return
                if name == "gone":
                    page._asked_at = 0.0
                    self._reply("application/json", b"{}")
                    return
                length = self.headers.get("Content-Length") or ""
                if name not in _ACTIONS or not length.isdigit() or int(length) > _MAX_BODY:
                    self.send_error(400)
                    return
                try:
                    reply = page._act(name, json.loads(self.rfile.read(int(length))))
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                    return
                self._reply("application/json", json.dumps(reply, ensure_ascii=False).encode("utf-8"))

            def _reply(self, kind: str, data: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                # Not "no-referrer": that would make the browser send "Origin: null" with the page's own requests.
                self.send_header("Referrer-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", _POLICY)
                self.end_headers()
                self.wfile.write(data)

        return Handler
