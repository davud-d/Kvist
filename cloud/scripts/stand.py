# -*- coding: utf-8 -*-
"""The trying stand: the real server, built-in models at their real vendors, and a payment that costs nothing.

Only Platega is a stand-in: its requests never leave this process, and its payment page is ours, with a "Pay" button.
Everything after the payment (the check at "Platega", the plan, the hours, the machine) is the server's own code.
Started by stand.sh; refuses to run on anything but a loopback address.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from html import escape
from urllib.parse import parse_qs, urlparse

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from kvist_cloud.config import LOOPBACK_HOSTS, load_settings
from kvist_cloud.db import session_scope
from kvist_cloud.main import create_app
from kvist_cloud.models import VendorKey

PLATEGA_HOST = "app.platega.io"
PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Стенд: оплата</title><style>body{{font:17px/1.5 system-ui;background:#111;color:#eee;display:grid;
place-items:center;min-height:100vh;margin:0}}main{{max-width:22rem;padding:1.5rem}}button{{font:inherit;width:100%;
padding:.8rem;margin-top:.6rem;border:0;border-radius:.6rem;cursor:pointer}}.pay{{background:#fff;color:#111}}
.no{{background:#2a2a2a;color:#eee}}</style><main><h1>{amount} {currency}</h1><p>{what}</p>
<p>Это стенд: деньги не списываются.</p><form method="post"><button class="pay" name="do" value="pay">Оплатить</button>
<button class="no" name="do" value="cancel">Отказаться</button></form></main></html>"""


class StandTransport(httpx.AsyncBaseTransport):
    """Platega is answered here; every other request goes out as usual."""

    def __init__(self, public_url: str) -> None:
        self.public_url = public_url
        self.payments: dict[str, dict] = {}
        self._real = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != PLATEGA_HOST:
            return await self._real.handle_async_request(request)
        if request.method == "POST" and request.url.path == "/transaction/process":
            return self._create(json.loads(await request.aread()))
        return self._look(request.url.path.rsplit("/", 1)[-1])

    async def aclose(self) -> None:
        """The server opens a client per request and closes it; the connections here outlive each of them."""

    def _create(self, body: dict) -> httpx.Response:
        identity = str(uuid.uuid4())
        self.payments[identity] = {"body": body, "status": "PENDING"}
        return httpx.Response(200, json={"transactionId": identity, "status": "PENDING",
                                         "redirect": f"{self.public_url}/stand/pay?id={identity}"})

    def _look(self, identity: str) -> httpx.Response:
        payment = self.payments.get(identity)
        if payment is None:
            return httpx.Response(404, json={"code": "not_found"})
        body = payment["body"]
        return httpx.Response(200, json={"id": identity, "status": payment["status"], "return": body["return"],
                                         "paymentDetails": body["paymentDetails"], "payload": body["payload"]})


def add_payment_page(app: FastAPI, transport: StandTransport) -> None:
    async def pay(request: Request) -> Response:
        payment = transport.payments.get(request.query_params.get("id", ""))
        if payment is None:
            return HTMLResponse("Нет такого платежа: стенд перезапускали.", status_code=404)
        body = payment["body"]
        if request.method == "GET":
            details = body["paymentDetails"]
            return HTMLResponse(PAGE.format(amount=f"{details['amount']:g}", currency=escape(details["currency"]),
                                            what=escape(body["description"])))
        paid = parse_qs((await request.body()).decode()).get("do") == ["pay"]
        payment["status"] = "CONFIRMED" if paid else "CANCELED"
        return RedirectResponse(body["return"] if paid else body["failedUrl"], status_code=303)

    app.add_route("/stand/pay", pay, methods=["GET", "POST"])
    # Before the pages' own catch-all.
    app.router.routes.insert(0, app.router.routes.pop())


def keep_vendor_keys(old_database: str, app: FastAPI) -> None:
    """The keys pasted in the last stand's admin panel, still sealed: both stands have the same master key."""
    with closing(sqlite3.connect(old_database)) as old:
        rows = old.execute("SELECT vendor, key_enc FROM vendor_keys").fetchall()
    with session_scope(app.state.session_factory) as db:
        db.add_all(VendorKey(vendor=vendor, key_enc=sealed) for vendor, sealed in rows)


def main() -> None:
    settings = load_settings()
    address = urlparse(settings.public_url)
    if address.hostname not in LOOPBACK_HOSTS:
        raise SystemExit("The stand grants paid plans for nothing: it runs only on a loopback address.")
    transport = StandTransport(settings.public_url)
    app = create_app(settings, http_transport=transport)
    add_payment_page(app, transport)
    if os.environ.get("STAND_KEEP_KEYS"):
        keep_vendor_keys(os.environ["STAND_KEEP_KEYS"], app)
    uvicorn.run(app, host="127.0.0.1", port=address.port or 80, log_level=os.environ.get("LOG_LEVEL", "warning"))


if __name__ == "__main__":
    main()
