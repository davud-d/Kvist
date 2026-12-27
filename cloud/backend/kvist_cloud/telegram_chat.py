# -*- coding: utf-8 -*-
"""The person's own chat with Kvist in Telegram: tasks from there, answers and errands' reports to there.

Not to be confused with Telegram Business (delivery.py), where Kvist answers other people in the person's name: here
the bot talks to the person alone. The account is joined by a one-time link opened from the signed-in page.

A message goes on with the task the chat is at; a reply to one of the bot's messages goes to that message's task;
``/new`` begins another. What a task does is unchanged: the same limits, hours and refusals as on the pages.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
from datetime import timedelta

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .auth import app_http_client, ban_active, current_user
from .db import get_db, lock_account, releases_lock, session_scope, utcnow
from .errors import ApiError
from .models import Task, TaskStatus, TelegramLink, TelegramNote, User

log = logging.getLogger("kvist_cloud.telegram")
router = APIRouter()

LINK_LIFE = timedelta(minutes=15)
# Replies to older messages begin nothing wrong: they go on with the current task.
NOTES_KEPT = timedelta(days=60)
# Telegram takes 4096 characters; a long answer goes in several messages, and past these it is read on the page.
PIECE = 3900
MAX_PIECES = 4
SEND_SECONDS = 15.0

WORDS = {
    "joined": ("This chat now belongs to the Kvist Cloud account {who}. Write what to do, as you would to a "
               "colleague. Reports of your errands come here too.\n\n/new begins a new task\n/stop disconnects "
               "this chat (do that if the account is not yours)",
               "Этот чат подключён к аккаунту Kvist Cloud: {who}. Напишите, что нужно сделать, как написали бы "
               "коллеге. Сюда же будут приходить отчёты по поручениям.\n\n/new — начать новую задачу\n/stop — "
               "отключить чат (сделайте это, если аккаунт не ваш)"),
    "stranger": ("Open Kvist Cloud, then Settings → Telegram, and press “Connect”.",
                 "Откройте Kvist Cloud, затем «Настройки» → Telegram, и нажмите «Подключить»."),
    "bad_code": ("The link is out of date. Get a new one in Settings → Telegram.",
                 "Ссылка устарела. Возьмите новую: «Настройки» → Telegram."),
    "left": ("Disconnected. Nothing more comes here.", "Отключено. Больше сюда ничего не придёт."),
    "new": ("A new task. What shall I do?", "Новая задача. Что сделать?"),
    "text_only": ("I can only read text here so far. Files and photos can be sent on the site: {url}",
                  "Здесь я пока читаю только текст. Файлы и фото можно отправить на сайте: {url}"),
    "taken": ("On it.", "Принято, делаю."),
    "asks": ("I have a question about “{title}”, answer here: {url}",
             "У меня вопрос по задаче «{title}», ответить можно здесь: {url}"),
    "paused": ("“{title}” is paused. What to do: {url}", "Задача «{title}» на паузе. Что делать: {url}"),
    "failed": ("“{title}” did not work out. Details: {url}", "С задачей «{title}» не получилось. Подробности: {url}"),
    "errand_skipped": ("“{title}” did not run: it could not start, most often because the hours are used up. {url}",
                       "Поручение «{title}» не выполнено: запустить не получилось, чаще всего потому, что закончились "
                       "часы. {url}"),
    "errand_stopped": ("“{title}” failed three times in a row, so I have paused it. Look at it here: {url}",
                       "Поручение «{title}» не получилось три раза подряд, поэтому оно на паузе. Посмотрите здесь: "
                       "{url}"),
    "files": ("Files and the whole conversation: {url}", "Файлы и весь разговор: {url}"),
    "more": ("The rest is here: {url}", "Продолжение здесь: {url}"),
}


def word(user: User | None, key: str, language: str = "", **values: str) -> str:
    russian = (user.locale if user is not None else language[:2]) == "ru"
    return WORDS[key][1 if russian else 0].format(**values)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _bot_ready(settings) -> bool:
    return bool(settings.telegram_bot_token and settings.telegram_webhook_secret and settings.telegram_bot_name)


# -- joining the account ---------------------------------------------------------------------


@router.get("/api/telegram")
def state(request: Request, user: User = Depends(current_user)) -> dict[str, bool]:
    return {"available": _bot_ready(request.app.state.settings), "connected": user.telegram_chat_id is not None}


@router.post("/api/telegram/link")
@releases_lock
def make_link(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, str]:
    settings = request.app.state.settings
    if not _bot_ready(settings):
        raise ApiError(503, "telegram_off", "Telegram is not set up on this server. / Telegram здесь не настроен.")
    lock_account(db, user.id)
    db.execute(delete(TelegramLink).where((TelegramLink.user_id == user.id) | (TelegramLink.expires_at <= utcnow())))
    code = secrets.token_urlsafe(24)
    db.add(TelegramLink(code_hash=_hash(code), user_id=user.id, expires_at=utcnow() + LINK_LIFE))
    db.commit()
    return {"url": f"https://t.me/{settings.telegram_bot_name}?start={code}"}


@router.delete("/api/telegram")
@releases_lock
def leave(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, bool]:
    lock_account(db, user.id)
    db.refresh(user)
    disconnect(db, user)
    db.commit()
    return {"ok": True}


def disconnect(db: Session, user: User) -> None:
    if user.telegram_chat_id is not None:
        db.execute(delete(TelegramNote).where(TelegramNote.chat_id == user.telegram_chat_id))
    user.telegram_chat_id = user.telegram_task_id = None


def _join(db: Session, chat_id: int, code: str) -> User | None:
    user_id = db.scalar(delete(TelegramLink).where(
        TelegramLink.code_hash == _hash(code), TelegramLink.expires_at > utcnow()).returning(TelegramLink.user_id))
    if user_id is None:
        return None
    lock_account(db, user_id)
    for before in db.scalars(select(User).where(User.telegram_chat_id == chat_id, User.id != user_id)):
        disconnect(db, before)  # one chat speaks for one account: the one it was joined to last
    db.flush()
    user = db.get(User, user_id, populate_existing=True)
    user.telegram_chat_id, user.telegram_task_id = chat_id, None
    return user


# -- what the person writes --------------------------------------------------------------------


async def on_message(app: FastAPI, update_id: int, message: dict) -> None:
    """One private message to the bot. Telegram repeats an update it got no answer to, so each is taken once."""
    chat, sender = message.get("chat") or {}, message.get("from") or {}
    if chat.get("type") != "private" or sender.get("id") != chat.get("id") or sender.get("is_bot"):
        return
    chat_id, text = int(chat["id"]), str(message.get("text") or "").strip()
    command, _, argument = text.partition(" ")
    language = str(sender.get("language_code") or "")
    task_id = None
    with session_scope(app.state.session_factory) as db:
        if command == "/start" and argument:
            user = _join(db, chat_id, argument.strip())
            answer = (word(user, "joined", who=user.email or user.name or user.github_login) if user is not None
                      else word(None, "bad_code", language))
        else:
            user = db.scalars(select(User).where(User.telegram_chat_id == chat_id)).first()
            if user is None or ban_active(user) or user.deleted_at or user.delete_requested_at:
                answer = word(None, "stranger", language)
            else:
                lock_account(db, user.id)
                db.refresh(user)
                if update_id <= user.telegram_update:
                    return
                user.telegram_update = update_id
                answer, task_id = await _carry_out(app, db, user, command, text, message)
    await send(app, chat_id, answer, task_id)


async def _carry_out(app: FastAPI, db: Session, user: User, command: str, text: str,
                     message: dict) -> tuple[str, int | None]:
    if command == "/stop":
        disconnect(db, user)
        return word(user, "left"), None
    if command == "/new" and text == command:
        user.telegram_task_id = None
        return word(user, "new"), None
    if command == "/start":
        return word(user, "joined", who=user.email or user.name or user.github_login), None
    if command == "/new":
        user.telegram_task_id, text = None, text.partition(" ")[2].strip()
    if not text:
        return word(user, "text_only", url=app.state.settings.public_url), None
    db.commit()  # the update is taken, whatever becomes of the task: a refusal below must not have it repeated
    try:
        task_id = await _work(app, db, user.id, text, message.get("reply_to_message") or {})
    except ApiError as error:
        db.rollback()
        english, _, russian = error.message.partition(" / ")
        return (russian or english) if user.locale == "ru" else english, None
    return word(user, "taken"), task_id


async def _work(app: FastAPI, db: Session, user_id: int, text: str, replied: dict) -> int:
    """The message as the pages would send it: into the task it belongs to, or as a new one."""
    from . import projects, tasks

    lock_account(db, user_id)
    user = db.get(User, user_id, populate_existing=True)
    noted = db.get(TelegramNote, (user.telegram_chat_id, int(replied.get("message_id") or 0)))
    task = db.get(Task, noted.task_id if noted is not None else user.telegram_task_id or 0)
    prepared = tasks.prepare_text(text)
    if task is not None and task.user_id == user.id:
        task.telegram, user.telegram_task_id = True, task.id
        await tasks.deliver(app, db, user, task, prepared)
        return task.id
    tasks.can_run(db, user, app.state.settings)
    project = projects.default_project(db, user)
    machine = tasks.task_machine(app, db, user)
    task = Task(user_id=user.id, machine_id=machine.id, project_id=project.id, repo_url=project.repo_url,
                goal=prepared.shown, telegram=True)
    db.add(task)
    db.flush()
    user.telegram_task_id = task_id = task.id
    await tasks.launch(app, db, user, task, prepared.stored)
    return task_id


# -- what the person is told -------------------------------------------------------------------


def plain(markdown: str) -> str:
    """An answer without the marks Telegram would show as they are; links keep their address."""
    text = re.sub(r"^#{1,6}\s+", "", markdown, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = re.sub(r"^(\s*)[*-]\s+", r"\1• ", text, flags=re.MULTILINE)
    return re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text).strip()


def pieces(text: str) -> list[str]:
    """Cut at line ends where there are any, so that a list is not broken in the middle of a word."""
    found = []
    while len(text) > PIECE:
        cut = max(text.rfind("\n", PIECE // 2, PIECE), text.rfind(" ", PIECE // 2, PIECE))
        cut = cut if cut > 0 else PIECE
        found.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*found, text] if text else found


def on_status(app: FastAPI, db: Session, task: Task, before: str) -> tuple[int, list[str], int] | None:
    """What to say about a task that has just changed its status: (chat, messages, task), or None."""
    if task.status == before or before not in {TaskStatus.QUEUED, *TaskStatus.ACTIVE}:
        return None
    user = db.get(User, task.user_id)
    if user is None or user.telegram_chat_id is None or ban_active(user) or user.delete_requested_at:
        return None
    if not (task.telegram or task.errand):
        return None
    url = f"{app.state.settings.public_url}/m/s/{task.public_id}"
    if task.status == TaskStatus.DONE and task.final_message:
        said = pieces(plain(task.final_message))
        if len(said) > MAX_PIECES:
            said = [*said[:MAX_PIECES], word(user, "more", url=url)]
        elif task.files_made:
            said.append(word(user, "files", url=url))
    elif task.status in STOPS:
        said = [word(user, STOPS[task.status], title=task.title or task.goal[:60], url=url)]
    else:
        return None
    return user.telegram_chat_id, said, task.id


STOPS = {TaskStatus.WAITING_FOR_USER: "asks", TaskStatus.PAUSED: "paused", TaskStatus.FAILED: "failed"}


async def tell(app: FastAPI, chat_id: int, said: list[str], task_id: int | None) -> None:
    for text in said:
        if not await send(app, chat_id, text, task_id):
            return


async def send(app: FastAPI, chat_id: int, text: str, task_id: int | None = None) -> bool:
    """One message, once: a send whose fate is unknown is not repeated."""
    url = f"https://api.telegram.org/bot{app.state.settings.telegram_bot_token}/sendMessage"
    body = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
    try:
        async with app_http_client(app) as client:
            response = await client.post(url, json=body, timeout=SEND_SECONDS)
        if response.status_code == 403:
            _forget(app, chat_id)  # the person blocked the bot
            return False
        message_id = response.raise_for_status().json().get("result", {}).get("message_id")
    except (httpx.HTTPError, ValueError) as error:
        # The type only: the address in the message of an HTTP error holds the bot's token.
        log.warning("Telegram did not take a message: %s", type(error).__name__)
        return False
    if task_id is not None and isinstance(message_id, int):
        with session_scope(app.state.session_factory) as db:
            db.execute(delete(TelegramNote).where(TelegramNote.created_at < utcnow() - NOTES_KEPT))
            db.merge(TelegramNote(chat_id=chat_id, message_id=message_id, task_id=task_id, created_at=utcnow()))
    return True


def _forget(app: FastAPI, chat_id: int) -> None:
    with session_scope(app.state.session_factory) as db:
        user = db.scalars(select(User).where(User.telegram_chat_id == chat_id)).first()
        if user is not None:
            disconnect(db, user)
