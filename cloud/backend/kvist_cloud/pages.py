# -*- coding: utf-8 -*-
"""Kvist's order page as the cloud shows it: its owner sees it and acts on it, and nobody else.

On the machine the page is served on a loopback address behind a secret token. That address never comes here (the
runner strips it), and neither does the page: the cloud's frontends draw their own copy of it and only DATA crosses.

* Each request of the owner goes to their machine (``page_call``) and waits for its ``page_answer``.
* What comes back is from a customer's machine and is shown on our origin, so it is rebuilt from a whitelist
  (``clean_state``, ``clean_reply``): known keys, bounded lengths, pictures and the map only from the shop's own hosts.
* Which pages are open lives in this process's memory only: not in the database, not in task_events, not in logs,
  not in exports.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .auth import current_user
from .db import get_db
from .errors import ApiError, not_found
from .models import User
from .validation import RowId

log = logging.getLogger("kvist_cloud.pages")
router = APIRouter()

PAGE_ID = re.compile(r"[a-z0-9_-]{1,32}")
ACTIONS = ("pay", "wrong", "close", "address", "quantity", "offer", "suggest", "gone")
MAX_PAGES = 8
MAX_BODY_BYTES = 8 * 1024
# A little over the runner's own wait for the page (30 s).
ANSWER_SECONDS = 35.0

PHASES = ("confirm", "signin", "paying", "ordered", "wrong", "expired", "changing", "failed", "unknown")
LANGUAGES = ("ru", "en", "ky", "uz")
TEXT_KEYS = ("restaurant", "address", "currency", "minutes", "total", "budget", "dishes")
MAP_PREFIX = "https://yandex.com/maps/"
# Where Yandex keeps the pictures of dishes and goods. The pages' Content-Security-Policy names them too (web.py).
PICTURE_HOSTS = ("eda.yandex.ru", "eda.yandex.kz", "eda.yandex.by", "eda.yandex.uz", "eda.yandex.kg",
                 "eats.yandex.com", "avatars.mds.yandex.net")
MAX_TEXT, MAX_URL = 300, 1000
REFUSED = re.compile(r"[a-z_]{0,40}")


def public_view(task_id: int, event: dict) -> dict | None:
    """The ``order_page`` event as a browser may get it: our own address in place of the machine's."""
    page_id = str(event.get("page_id") or "")
    state = event.get("state")
    if not PAGE_ID.fullmatch(page_id) or state not in ("open", "closed"):
        return None
    return {"type": "order_page", "page_id": page_id, "state": state,
            "address": f"/api/tasks/{task_id}/pages/{page_id}/" if state == "open" else ""}


class PageStore:
    """The open order pages of each task, in memory."""

    def __init__(self) -> None:
        self._views: dict[int, dict[str, dict]] = {}

    def apply(self, task_id: int, event: dict) -> dict | None:
        """Take an ``order_page`` event; returns what may be shown (None: not a usable event)."""
        view = public_view(task_id, event)
        if view is None:
            return None
        pages = self._views.get(task_id, {})
        if view["state"] == "closed":
            pages.pop(view["page_id"], None)
        elif view["page_id"] in pages or len(pages) < MAX_PAGES:
            self._views.setdefault(task_id, {})[view["page_id"]] = view
        else:
            return None
        return view

    def views(self, task_id: int) -> list[dict]:
        return list(self._views.get(task_id, {}).values())

    def knows(self, task_id: int, page_id: str) -> bool:
        return page_id in self._views.get(task_id, {})

    def task_ids(self) -> set[int]:
        return set(self._views)

    def forget_task(self, task_id: int) -> None:
        self._views.pop(task_id, None)


# -- what the machine says ---------------------------------------------------------------


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # A lone surrogate could not be written into the answer.
    return value[:MAX_TEXT].encode("utf-8", "replace").decode("utf-8")


def _texts(value: object, count: int) -> list[str]:
    """In their places, whatever they are: the page answers with a position in this list."""
    return [_text(item) for item in value[:count]] if isinstance(value, list) else []


def _number(value: object, top: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= top else 0


def _plain_url(value: object) -> str:
    """An https address with nothing a browser would read differently from us; else ""."""
    if not isinstance(value, str) or len(value) > MAX_URL or not value.isascii() or not value.startswith("https://"):
        return ""
    return value if all(" " < char < "\x7f" and char not in '\\"<>' for char in value) else ""


def _picture(value: object) -> str:
    url = _plain_url(value)
    try:
        # The whole authority must be the host: no name before an "@", no port.
        return url if url and urlsplit(url).netloc in PICTURE_HOSTS else ""
    except ValueError:
        return ""


def _map(value: object) -> str:
    url = _plain_url(value)
    return url if url.startswith(MAP_PREFIX) else ""


def _fees(value: object) -> list[list[str]]:
    pairs = value[:10] if isinstance(value, list) else []
    return [[_text(pair[0]), _text(pair[1])] for pair in pairs if isinstance(pair, list) and len(pair) == 2]


def _line(item: dict) -> dict:
    return {"id": _text(item.get("id")), "name": _text(item.get("name")), "options": _texts(item.get("options"), 40),
            "quantity": _number(item.get("quantity"), 1000), "price": _text(item.get("price")),
            "weight": _text(item.get("weight")), "picture": _picture(item.get("picture")),
            "contents": _text(item.get("contents"))}


def _offer(item: dict) -> dict:
    return {"id": _text(item.get("id")), "name": _text(item.get("name")), "to": _text(item.get("to")),
            "price": _text(item.get("price")), "on": item.get("on") is True}


def _rows(value: object, count: int, row) -> list[dict]:
    return [row(item) for item in value[:count] if isinstance(item, dict)] if isinstance(value, list) else []


CLEANERS = {
    "signed_in": lambda value: value is True,
    "map": _map,
    "saved": lambda value: _texts(value, 20),
    "fees": _fees,
    "lines": lambda value: _rows(value, 100, _line),
    "offers": lambda value: _rows(value, 40, _offer),
    **{name: _text for name in TEXT_KEYS},
}


def clean_state(raw: dict) -> dict:
    """The page's state (kernel/food/order.py) from a whitelist; a key the page did not send stays away."""
    phase, language = raw.get("phase"), raw.get("language")
    state = {"phase": phase if phase in PHASES else "changing",
             "language": language if language in LANGUAGES else "ru",
             "round": _number(raw.get("round"), 10**9)}
    state.update({name: clean(raw[name]) for name, clean in CLEANERS.items() if name in raw})
    return state


def clean_reply(raw: dict) -> dict:
    """What an action answered: why it was refused ("" when it was not), or the addresses found."""
    reply: dict = {}
    if "refused" in raw:
        refused = raw["refused"]
        reply["refused"] = refused if isinstance(refused, str) and REFUSED.fullmatch(refused) else "failed"
    if "found" in raw:
        reply["found"] = _texts(raw["found"], 10)
    return reply


# -- asking the machine ------------------------------------------------------------------


def _offline() -> ApiError:
    return ApiError(503, "machine_offline", "The machine is not connected. / Машина не на связи.")


def _closed() -> ApiError:
    return ApiError(409, "page_closed", "This page is closed. / Эта страница уже закрыта.")


def on_page_answer(app: FastAPI, machine_id: int, message: dict) -> None:
    waiting = app.state.gateway.page_waiters.get(str(message.get("call_id") or ""))
    # Only the machine that was asked, about the task it was asked about.
    if waiting is None or waiting[:2] != (machine_id, message.get("task_id")) or waiting[2].done():
        log.info("machine %s answered a page call nobody waits for", machine_id)
        return
    waiting[2].set_result(message)


async def _call(app: FastAPI, machine_id: int, task_id: int, page_id: str, name: str, body: dict | None) -> dict | None:
    """The page's answer from the owner's machine; None when the machine says there is no such page."""
    gateway = app.state.gateway
    call_id = secrets.token_hex(16)
    waiter = asyncio.get_running_loop().create_future()
    gateway.page_waiters[call_id] = (machine_id, task_id, waiter)
    try:
        message = {"type": "page_call", "task_id": task_id, "page_id": page_id, "call_id": call_id, "name": name,
                   "body": body}
        if not await gateway.send(machine_id, message):
            raise _offline()
        try:
            async with asyncio.timeout(ANSWER_SECONDS):
                answer = await waiter
        except TimeoutError as error:
            raise ApiError(504, "page_slow", "The page did not answer in time. "
                                             "/ Страница не ответила вовремя.") from error
    finally:
        gateway.page_waiters.pop(call_id, None)
    if answer is None:  # the machine disconnected (gateway.detach)
        raise _offline()
    status, data = answer.get("status"), answer.get("data")
    if status == 404:
        return None
    if status != 200 or not isinstance(data, dict):
        raise ApiError(502, "page_failed", "The page on the machine did not answer. / Страница на машине не ответила.")
    return data


# -- API: the owner's own view -------------------------------------------------------------


def _require_client(request: Request) -> None:
    # Another site can neither set this header nor read the answer; asked of reads too, which reach the machine.
    if request.headers.get("x-kvist-client") != "1":
        raise ApiError(403, "csrf", "Reload the page. / Обновите страницу.")


def _private() -> dict[str, str]:
    return {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


@router.get("/api/tasks/{task_id}/pages")
def list_pages(
    task_id: RowId, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    from .tasks import owned_task

    owned_task(db, user, task_id)
    _require_client(request)
    return JSONResponse(request.app.state.pages.views(task_id), headers=_private())


@router.get("/api/tasks/{task_id}/pages/{page_id}/state")
async def page_state(
    task_id: RowId, page_id: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    from .tasks import owned_task

    # Ownership first: whoever else asks learns nothing, not even whether the page exists.
    task = owned_task(db, user, task_id)
    _require_client(request)
    if not request.app.state.pages.knows(task_id, page_id):
        return Response(status_code=204, headers=_private())
    machine_id = task.machine_id
    db.commit()  # no database connection is held while the machine answers
    state = await _call(request.app, machine_id, task_id, page_id, "state", None)
    if state is None:
        return Response(status_code=204, headers=_private())
    return JSONResponse(clean_state(state), headers=_private())


async def _body(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise ApiError(413, "too_large", "The request is too large. / Запрос слишком большой.")
    try:
        body = json.loads(raw)
        # It goes on to the machine as it is, so it must be writable again (a lone surrogate is not).
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise ApiError(400, "bad_input", "Send a JSON object. / Нужен JSON-объект.")
    return body


@router.post("/api/tasks/{task_id}/pages/{page_id}/{name}")
async def page_action(
    task_id: RowId,
    page_id: str,
    name: str,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    from .tasks import owned_task

    task = owned_task(db, user, task_id)
    _require_client(request)
    if name not in ACTIONS:
        raise not_found("page action")
    machine_id = task.machine_id
    db.commit()
    body = await _body(request)
    if not request.app.state.pages.knows(task_id, page_id):
        raise _closed()
    reply = await _call(request.app, machine_id, task_id, page_id, name, body)
    if reply is None:
        raise _closed()
    return JSONResponse(clean_reply(reply), headers=_private())
