# -*- coding: utf-8 -*-
"""Send completed answers to a destination the owner fixed outside the agent."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from datetime import timedelta
from email.message import EmailMessage
from typing import Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, load_only

from . import telegram_chat
from .auth import app_http_client, ban_active, current_user
from .db import get_db, lock_account, releases_lock, session_scope, utcnow
from .errors import ApiError, not_found
from .google import access_token, grant_to_revoke, revoke
from .models import Task, TelegramPair, User
from .validation import InputModel, RowId

router = APIRouter()
EMAIL = re.compile(r"[A-Za-z0-9_+.-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def bot(settings):
    if settings.telegram_bot_token and settings.telegram_webhook_secret:
        return settings.telegram_bot_name
    return ""


def chats(user):
    return {
        key: item for key, item in json.loads(user.telegram_chats or "{}").items() if item["date"] > time.time() - 86400
    }


@router.get("/api/connections")
def connections(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    settings = request.app.state.settings
    fields = load_only(Task.id, Task.title, Task.goal, Task.public_id, Task.delivery, Task.delivery_status)
    tasks = db.scalars(select(Task).options(fields).where(Task.user_id == user.id).order_by(Task.id.desc()))
    return {
        "gmail": user.gmail_address,
        "gmail_read": user.gmail_read,
        "google": bool(settings.google_client_id and settings.google_client_secret),
        "bot": bot(settings),
        "telegram": bool(user.telegram_connection),
        "chats": chats(user),
        "tasks": [
            {
                "id": t.id,
                "title": t.title or t.goal[:60],
                "public_id": t.public_id,
                "target": t.delivery,
                "status": t.delivery_status,
            }
            for t in tasks
        ],
    }


class Route(InputModel):
    target: str


@router.put("/api/connections/{task_id}")
@releases_lock
def configure(task_id: RowId, payload: Route, user: User = Depends(current_user), db: Session = Depends(get_db)):
    lock_account(db, user.id)
    db.refresh(user)
    task = db.scalar(select(Task).where(Task.id == task_id, Task.user_id == user.id))
    if not task:
        raise not_found("task")
    dest = payload.target.strip()
    email = user.gmail_token_enc and len(dest) <= 254 and EMAIL.fullmatch(dest)
    telegram = user.telegram_connection and dest in chats(user)
    if dest and not (email or telegram):
        raise ApiError(422, "recipient", "Check the recipient. / Проверь получателя.")
    if dest and task.mail_read:
        raise ApiError(409, "mail_read", "This chat has read mail; pick another one. / Этот чат читал почту, "
                                         "выберите другой.")
    task.delivery = dest
    task.delivery_status = ""
    db.commit()
    return {"target": dest}


def clear(db, user, service):
    email = Task.delivery.contains("@")
    db.execute(
        update(Task)
        .where(Task.user_id == user.id, email if service == "gmail" else ~email)
        .values(delivery="", delivery_status="")
    )
    if service == "gmail":
        user.gmail_address = user.gmail_token_enc = ""
        user.gmail_read = False
    else:
        user.telegram_connection = None
        user.telegram_chats = ""


@router.delete("/api/connections/{service}")
@releases_lock
def disconnect(
    service: Literal["gmail", "telegram"],
    request: Request,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    lock_account(db, user.id)
    db.refresh(user)
    sealed = grant_to_revoke(db, user) if service == "gmail" else ""
    clear(db, user, service)
    db.commit()
    background.add_task(revoke, request.app, sealed)
    return {"ok": True}


async def telegram(app, data):
    token = app.state.settings.telegram_bot_token
    async with app_http_client(app) as client:
        result = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=data)
        if not result.raise_for_status().json()["ok"]:
            raise ValueError("Telegram refused delivery")


@router.post("/hooks/telegram")
async def webhook(request: Request, db: Session = Depends(get_db)):
    settings = request.app.state.settings
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not bot(settings) or not secrets.compare_digest(secret.encode(), settings.telegram_webhook_secret.encode()):
        raise ApiError(403, "telegram", "Forbidden / Нет доступа")
    event = await request.json()
    connection = event.get("business_connection")
    message = event.get("business_message", {})
    if "message" in event:
        db.close()  # the chat opens its own; two at once would wait for each other's lock
        await telegram_chat.on_message(request.app, int(event.get("update_id") or 0), event["message"])
        return {"ok": True}
    cid = connection["id"] if connection else message.get("business_connection_id")
    if not cid:
        return {"ok": True}
    user = db.scalar(select(User).where(User.telegram_connection == cid).with_for_update())
    if connection:
        db.execute(delete(TelegramPair).where((TelegramPair.connection == cid) | (TelegramPair.expires_at <= utcnow())))
        enabled = connection["is_enabled"] and connection.get("rights", {}).get("can_reply")
        if user and not enabled:
            clear(db, user, "telegram")
        elif enabled and not user:
            code = secrets.token_urlsafe(16)
            db.add(
                TelegramPair(
                    connection=cid,
                    code_hash=hashlib.sha256(code.encode()).hexdigest(),
                    expires_at=utcnow() + timedelta(minutes=10),
                )
            )
            db.commit()
            await telegram(
                request.app,
                {
                    "chat_id": connection["user_chat_id"],
                    "text": "Kvist Cloud · Private code / Личный код (10 min)\n" + code,
                },
            )
    elif user and message["chat"]["type"] == "private" and message.get("from", {}).get("id") == message["chat"]["id"]:
        recent = chats(user)
        chat = message["chat"]
        recent[str(chat["id"])] = {"name": chat.get("username") or chat.get("first_name"), "date": message["date"]}
        user.telegram_chats = json.dumps(recent)
    db.commit()
    return {"ok": True}


class Pair(InputModel):
    code: str


@router.post("/api/connections/telegram")
@releases_lock
def pair(payload: Pair, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    settings = request.app.state.settings
    digest = hashlib.sha256(payload.code.strip().encode()).hexdigest()
    lock_account(db, user.id)
    db.refresh(user)
    cid = db.scalar(
        delete(TelegramPair)
        .where(TelegramPair.code_hash == digest, TelegramPair.expires_at > utcnow())
        .returning(TelegramPair.connection)
    )
    if not cid:
        raise ApiError(400, "telegram_code", "Invalid code. / Неверный код.")
    if (
        not bot(settings)
        or user.telegram_connection
        or db.scalar(select(User.id).where(User.telegram_connection == cid))
    ):
        raise ApiError(409, "telegram_linked", "Check connection. / Проверь подключение.")
    user.telegram_connection = cid
    db.commit()
    return {"ok": True}


async def gmail(app, user, dest, text):
    msg = EmailMessage()
    msg["From"] = user.gmail_address
    msg["To"] = dest
    msg["Subject"] = "Kvist"
    msg.set_content(text)
    async with app_http_client(app) as client:
        access = await access_token(client, app, user.gmail_token_enc)
        response = await client.post(
            GMAIL,
            headers={"Authorization": "Bearer " + access},
            json={"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()},
        )
        response.raise_for_status()


async def deliver(app, task_id, dest, text):
    with session_scope(app.state.session_factory) as db:
        task = db.get(Task, task_id)
        if not task or task.delivery != dest:
            return
        user = db.get(User, task.user_id)
        if ban_active(user) or user.delete_requested_at:
            return
    try:
        if "@" in dest and user.gmail_token_enc:
            await gmail(app, user, dest, text)
        elif user.telegram_connection and dest in chats(user) and bot(app.state.settings):
            await telegram(
                app, {"business_connection_id": user.telegram_connection, "chat_id": int(dest), "text": text}
            )
        else:
            raise ValueError("unavailable")
        status = "sent"
    except (httpx.HTTPError, ValueError, KeyError, TypeError, ApiError):
        # Never retry an ambiguous send: the service may already have accepted it.
        status = "failed"
    with session_scope(app.state.session_factory) as db:
        db.execute(update(Task).where(Task.id == task_id, Task.delivery == dest).values(delivery_status=status))
