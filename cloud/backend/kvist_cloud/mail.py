# -*- coding: utf-8 -*-
"""Read-only Gmail for Kvist on customers' machines; the Google token never leaves this server.

A task whose owner allowed reading gets a token naming that task (``task_environment``), and Kvist's ``gmail``
tools (``kernel/cloud_mail_mcp.py``) call the two endpoints here.

A chat either reads mail or sends its answers on automatically, never both: a message with instructions planted
in it could otherwise have the mailbox forwarded to the chat's recipient.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
from html.parser import HTMLParser

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .auth import app_http_client, ban_active
from .config import Settings
from .db import lock_account, session_scope
from .errors import ApiError
from .google import access_token
from .models import Machine, MachineStatus, Task, TaskStatus, User

log = logging.getLogger("kvist_cloud.mail")
router = APIRouter()
API = "https://gmail.googleapis.com/gmail/v1/users/me"
PAGE = 10
HEADERS = ("From", "To", "Cc", "Date", "Subject")


class Search(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    page_token: str = Field(default="", max_length=500)


class Thread(BaseModel):
    thread_id: str = Field(pattern=r"^[0-9a-fA-F]{1,32}$")


def mail_token(settings: Settings, task_id: int) -> str:
    message = f"kvist-mail:{task_id}".encode()
    return f"{task_id}.{hmac.new(settings.session_secret.encode(), message, hashlib.sha256).hexdigest()}"


def task_environment(settings: Settings, user: User, task: Task) -> dict[str, str]:
    if not (user.gmail_read and user.gmail_token_enc) or task.delivery:
        return {}
    return {
        "KVIST_CLOUD_MAIL_URL": f"{settings.public_url}/gateway/mail",
        "KVIST_CLOUD_MAIL_API_KEY": mail_token(settings, task.id),
    }


def _task_id(settings: Settings, token: str) -> int | None:
    task_part = token.partition(".")[0]
    # isascii: "²" is a digit to isdigit() and a ValueError to int().
    if not (task_part.isascii() and task_part.isdigit()):
        return None
    expected = mail_token(settings, int(task_part))
    return int(task_part) if hmac.compare_digest(token.encode(), expected.encode()) else None


def _reader(db: Session, task_id: int, queued_turn: bool) -> str:
    """The sealed Google token of the task's owner; marks the task as one that has read mail."""
    task = db.get(Task, task_id)
    if task is None:
        raise ApiError(403, "forbidden", "Not allowed.")
    lock_account(db, task.user_id)
    db.refresh(task)
    # The token is as old as the task and never changes: it reads only while Kvist can be working on the task.
    working = task.status in TaskStatus.ACTIVE or (queued_turn and task.status == TaskStatus.DONE)
    machine = db.get(Machine, task.machine_id)
    # Stopping a machine pauses its unfinished tasks; a queued message's turn belongs to a finished one.
    if not working or machine.suspended or machine.status == MachineStatus.DELETED:
        raise ApiError(403, "forbidden", "Not allowed.")
    user = db.get(User, task.user_id)
    if ban_active(user) or user.delete_requested_at or not (user.gmail_read and user.gmail_token_enc):
        raise ApiError(403, "mail_off", "Gmail reading is not connected. / Чтение Gmail не подключено.")
    if task.delivery:
        raise ApiError(403, "mail_delivery", "This chat sends its answers automatically, so it cannot read mail. "
                                             "/ Этот чат отправляет ответы автоматически и не читает почту.")
    task.mail_read = True
    return user.gmail_token_enc


async def _get(client: httpx.AsyncClient, access: str, path: str, params: dict) -> dict:
    response = await client.get(API + path, params=params, headers={"Authorization": "Bearer " + access})
    return response.raise_for_status().json()


async def _with_gmail(request: Request, work):
    app = request.app
    header = request.headers.get("authorization", "")
    task_id = _task_id(app.state.settings, header.removeprefix("Bearer ").strip())
    if task_id is None:
        raise ApiError(403, "forbidden", "Not allowed.")
    with session_scope(app.state.session_factory) as db:
        sealed = _reader(db, task_id, task_id in app.state.queued_turns)
    try:
        async with app_http_client(app) as client:
            access = await access_token(client, app, sealed)
            return await work(client, access)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
        log.warning("Gmail did not answer task %s: %s", task_id, status)
        raise ApiError(502, "mail_failed", f"Gmail did not answer ({status}). If it persists, reconnect Gmail in "
                                           "settings. / Gmail не ответил; переподключите его в настройках.") from error


def _headers(message: dict) -> dict[str, str]:
    found = {item["name"].lower(): item["value"] for item in message["payload"].get("headers", [])}
    return {name.lower(): found[name.lower()] for name in HEADERS if name.lower() in found}


@router.post("/gateway/mail/search")
async def search(body: Search, request: Request) -> dict:
    async def work(client, access):
        params = {"q": body.query, "maxResults": PAGE, **({"pageToken": body.page_token} if body.page_token else {})}
        page = await _get(client, access, "/messages", params)
        metadata = {"format": "metadata", "metadataHeaders": list(HEADERS)}
        found = await asyncio.gather(*(_get(client, access, "/messages/" + item["id"], metadata)
                                       for item in page.get("messages", [])))
        return {
            "messages": [{"thread_id": m["threadId"], "snippet": m.get("snippet", ""), **_headers(m)} for m in found],
            "next_page_token": page.get("nextPageToken", ""),
        }

    return await _with_gmail(request, work)


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in ("script", "style")

    def handle_endtag(self, tag):
        self.hidden -= tag in ("script", "style")

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def _parts(part: dict):
    yield part
    for child in part.get("parts", []):
        yield from _parts(child)


def _decoded(part: dict) -> str:
    data = part.get("body", {}).get("data", "")
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _body(payload: dict) -> str:
    """The plain text of a message, or the visible text of its HTML when it has no plain one."""
    texts = {"text/plain": [], "text/html": []}
    for part in _parts(payload):
        if not part.get("filename") and part.get("mimeType") in texts:
            texts[part["mimeType"]].append(_decoded(part))
    if plain := "\n".join(filter(None, texts["text/plain"])):
        return plain
    parser = _Text()
    parser.feed("\n".join(texts["text/html"]))
    return "\n".join(parser.parts)


def _message(raw: dict) -> dict:
    files = [part["filename"] for part in _parts(raw["payload"]) if part.get("filename")]
    return {**_headers(raw), "body": _body(raw["payload"]), **({"attachments": files} if files else {})}


@router.post("/gateway/mail/thread")
async def thread(body: Thread, request: Request) -> dict:
    async def work(client, access):
        raw = await _get(client, access, "/threads/" + body.thread_id, {"format": "full"})
        return {"messages": [_message(message) for message in raw["messages"]]}

    return await _with_gmail(request, work)
