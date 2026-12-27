# -*- coding: utf-8 -*-
"""The person's own chat with the bot: joined by a link, takes tasks, gets answers and reports."""
from __future__ import annotations

import json
from datetime import timedelta
from itertools import count
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import dev_login, eventually, make_subscription, make_user, settle
from sqlalchemy import select, update
from test_errands import ends, in_db, make_due, spend_everything, sweep, tool
from test_pages import received
from test_tasks_api import KEY, deepseek_ok, relay, runner

from kvist_cloud import telegram_chat
from kvist_cloud.db import utcnow
from kvist_cloud.models import TaskStatus, TelegramLink, User

ME = 77
HOOK = {"X-Telegram-Bot-Api-Secret-Token": "hook"}


class Bot:
    """Telegram's side: what the bot sent, and the person's messages to it."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.blocked = False
        self.updates = count(1)
        self.ids = count(500)
        self.client = None

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "api.telegram.org":
            return deepseek_ok(request)
        if self.blocked:
            return httpx.Response(403, json={"ok": False})
        body = {**json.loads(request.content), "message_id": next(self.ids)}
        self.sent.append(body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": body["message_id"]}})

    def says(self, text: str, sender: int = ME, update_id: int | None = None, **extra) -> str:
        """The person writes; the bot's direct answer."""
        before = len(self.sent)
        message = {"chat": {"id": sender, "type": "private"}, "from": {"id": sender, "language_code": "ru"},
                   "text": text, **extra}
        body = {"update_id": update_id or next(self.updates), "message": message}
        assert self.client.post("/hooks/telegram", headers=HOOK, json=body).status_code == 200
        return self.sent[-1]["text"] if len(self.sent) > before else ""

    def texts(self) -> list[str]:
        return [message["text"] for message in self.sent]


@pytest.fixture
def bot(client_factory, engine):
    bot = Bot()
    client = bot.client = client_factory(bot.answer, AUTH_DEV_LOGIN="true", TELEGRAM_BOT_NAME="kvist_bot",
                                         TELEGRAM_BOT_TOKEN="token", TELEGRAM_WEBHOOK_SECRET="hook")
    dev_login(client)
    settle(client)
    with in_db(engine) as db:
        user = db.scalars(select(User)).one()
        user.locale = "ru"
        make_subscription(db, user, "trial")
    client.post("/api/model-key", json={"provider": "deepseek", "key": KEY})
    return bot


def code(bot) -> str:
    url = bot.client.post("/api/telegram/link").json()["url"]
    assert url.startswith("https://t.me/kvist_bot?start=")
    return parse_qs(urlparse(url).query)["start"][0]


@pytest.fixture
def joined(bot, fake_provider):
    assert "подключён" in bot.says("/start " + code(bot))
    with runner(bot.client, fake_provider) as machine:
        machine.send_json({"type": "hello", "tasks": [], "features": ["errands"]})
        eventually(lambda: bot.client.app.state.gateway.features.get(1))
        yield bot, machine


def test_only_the_link_joins_a_chat_and_only_once(bot, engine):
    assert "Настройки" in bot.says("hello")  # nobody's chat
    assert "устарела" in bot.says("/start guess")
    link = code(bot)
    assert "/stop" in bot.says("/start " + link)
    assert bot.client.get("/api/telegram").json() == {"available": True, "connected": True}
    assert "устарела" in bot.says("/start " + link, sender=88)
    late = code(bot)
    with in_db(engine) as db:
        db.execute(update(TelegramLink).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert "устарела" in bot.says("/start " + late, sender=88)
    assert bot.client.post("/hooks/telegram", json={"message": {}}).status_code == 403
    assert bot.client.delete("/api/telegram").status_code == 200
    assert "Настройки" in bot.says("hello")


def test_a_chat_speaks_for_the_account_it_was_joined_to_last(bot, engine):
    with in_db(engine) as db:
        make_user(db, "before", 42).telegram_chat_id = ME
    bot.says("/start " + code(bot))
    with in_db(engine) as db:
        assert dict(db.execute(select(User.github_login, User.telegram_chat_id)).all())["before"] is None


def test_groups_and_forwarders_are_not_the_person(joined, engine):
    bot, _machine = joined
    sent = len(bot.sent)
    bot.says("do it", chat={"id": -5, "type": "group"})
    bot.says("do it", **{"from": {"id": 1}})
    assert len(bot.sent) == sent and bot.client.get("/api/tasks").json() == []


def test_a_task_from_telegram_and_its_answer(joined):
    bot, machine = joined
    assert bot.says("Сделай таблицу расходов", update_id=900) == "Принято, делаю."
    assert bot.says("Сделай таблицу расходов", update_id=900) == ""  # Telegram repeated itself
    start = received(machine, "start_task")
    task = start["task_id"]
    assert start["goal"] == "Сделай таблицу расходов" and len(bot.client.get("/api/tasks").json()) == 1
    relay(machine, task, {"type": "hello", "protocol_version": 1})
    ends(bot.client, machine, task, "## Готово\n**Таблица** лежит в `расходы.xlsx`.\n- еда\n- [дом](https://x.org)")
    eventually(lambda: len(bot.sent) == 3)
    assert bot.sent[-1]["text"] == "Готово\nТаблица лежит в расходы.xlsx.\n• еда\n• дом (https://x.org)"

    # What is written next goes on with it; /new begins another, and a reply comes back to the first.
    bot.updates = count(901)
    bot.says("добавь итог")
    again = received(machine, "start_task")
    assert (again["task_id"], again["goal"]) == (task, "добавь итог")
    relay(machine, task, {"type": "hello", "protocol_version": 1})
    ends(bot.client, machine, task, "Добавила.")
    eventually(lambda: bot.texts()[-1] == "Добавила.")
    first = bot.sent[-1]["message_id"]
    bot.says("/new найди рейсы")
    other = received(machine, "start_task")["task_id"]
    assert other != task
    bot.says("и график", reply_to_message={"message_id": first})
    with in_db(bot.client.app.state.engine) as db:
        assert db.scalars(select(User)).one().telegram_task_id == task


def test_an_errands_report_comes_by_itself(joined, engine):
    bot, machine = joined
    task = bot.client.post("/api/tasks", json={"goal": "watch the price"}).json()["id"]
    start = received(machine, "start_task")
    relay(machine, task, {"type": "hello", "protocol_version": 1})
    eventually(lambda: bot.client.get(f"/api/tasks/{task}").json()["status"] == TaskStatus.RUNNING)
    headers = {"Authorization": "Bearer " + start["env"]["KVIST_CLOUD_SCHEDULE_API_KEY"]}
    assert tool(bot.client, headers, op="add", task="Check the kettle", time="09:00").status_code == 200
    ends(bot.client, machine, task, "Поставила.")
    make_due(engine)
    sweep(bot.client)
    chat = received(machine, "start_task")["task_id"]
    relay(machine, chat, {"type": "hello", "protocol_version": 1})
    ends(bot.client, machine, chat, "1990 рублей.")
    eventually(lambda: bot.texts()[-1] == "1990 рублей.")
    assert "Поставила." not in bot.texts()  # a chat of the site's stays on the site
    sweep(bot.client)
    spend_everything(engine)
    make_due(engine)
    sweep(bot.client)
    eventually(lambda: "не выполнено" in bot.texts()[-1])


def test_a_refusal_is_said_in_words(joined, engine):
    bot, _machine = joined
    spend_everything(engine)
    assert bot.says("сделай") == "Часы закончились."
    assert "читаю только текст" in bot.says("", photo=[{"file_id": "x"}])


def test_a_blocked_bot_leaves_the_account(joined, engine):
    bot, _machine = joined
    bot.blocked = True
    bot.says("привет")
    eventually(lambda: bot.client.get("/api/telegram").json()["connected"] is False)


def test_long_answers_are_cut_at_line_ends():
    text = "\n".join(f"строка {n}" for n in range(1000))
    found = telegram_chat.pieces(text)
    assert all(len(piece) <= telegram_chat.PIECE for piece in found) and "\n".join(found) == text
    assert telegram_chat.pieces("x" * 5000) == ["x" * telegram_chat.PIECE, "x" * (5000 - telegram_chat.PIECE)]


def test_the_word_on_memory_reaches_kvist(joined):
    bot, machine = joined
    assert bot.client.get("/api/me").json()["memory"] == ""
    assert bot.client.patch("/api/me", json={"memory": "on"}).json()["memory"] == "on"
    assert bot.client.get("/api/me").json()["locale"] == "ru"
    bot.client.post("/api/tasks", json={"goal": "hi"})
    assert received(machine, "start_task")["env"]["KVIST_CLOUD_MEMORY"] == "on"
