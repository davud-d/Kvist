# -*- coding: utf-8 -*-
"""The order page: what Kvist has picked, what it costs in full, and the two answers a person can give.

Served on the loopback address under a random path, for the order window only. The page asks for the state every
second or so; the way back is one POST, accepted only from this page and only while Kvist is asking.
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

_HTML = Path(__file__).with_name("page.html")
_MAX_BODY = 8192
MAX_WORDS = 500


class OrderPage:
    def __init__(self, on_answer: Callable[[int, str, str], bool], suggest: Callable[[str], list[str]],
                 move: Callable[[int, str, int], str]) -> None:
        """``on_answer(round, answer, words)`` says whether the answer still counted, ``suggest(text)`` finds addresses,
        ``move(round, source, index)`` sends the order to one of them and says "" or why not."""
        self._on_answer, self._suggest, self._move = on_answer, suggest, move
        self._state: dict[str, Any] = {"phase": "gathering"}
        self._path = "/" + secrets.token_urlsafe(24)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._host = f"127.0.0.1:{self._server.server_port}"
        self.url = f"http://{self._host}{self._path}"
        threading.Thread(target=self._server.serve_forever, name="kvist-food-page", daemon=True).start()

    def show(self, state: dict[str, Any]) -> None:
        self._state = state

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _act(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        words = " ".join(str(body.get("words") or "").split())[:MAX_WORDS]
        if name == "answer" and body["answer"] in ("pay", "decline", "guest"):
            return {"counted": self._on_answer(int(body.get("round") or 0), body["answer"], words)}
        if name == "suggest" and words:
            return {"found": self._suggest(words)}
        if name == "address" and body["source"] in ("saved", "found"):
            return {"refused": self._move(int(body["round"]), body["source"], int(body["index"]))}
        raise ValueError(name)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        page = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.headers.get("Host") != page._host:
                    self.send_error(403)
                elif self.path == page._path:
                    self._reply("text/html; charset=utf-8", _HTML.read_bytes())
                elif self.path == page._path + "/state":
                    self._reply("application/json", json.dumps(page._state, ensure_ascii=False).encode("utf-8"))
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                if (self.headers.get("Host") != page._host or self.headers.get("Origin") != f"http://{page._host}"
                        or not self.path.startswith(page._path + "/")):
                    self.send_error(403)
                    return
                length = self.headers.get("Content-Length") or ""
                if not length.isdigit() or int(length) > _MAX_BODY:
                    self.send_error(413)
                    return
                try:
                    reply = page._act(self.path.removeprefix(page._path + "/"), json.loads(self.rfile.read(int(length))))
                except (ValueError, KeyError, TypeError):
                    self.send_error(400)
                    return
                self._reply("application/json", json.dumps(reply).encode("ascii"))

            def _reply(self, kind: str, data: bytes) -> None:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
                                 "img-src https://eda.yandex.kg https://eda.yandex.uz; frame-ancestors 'none'; base-uri 'none'")
                self.end_headers()
                self.wfile.write(data)

        return Handler
