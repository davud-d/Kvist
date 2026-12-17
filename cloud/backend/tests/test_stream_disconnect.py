# -*- coding: utf-8 -*-
"""A browser that is already gone must not turn into a traceback when the server closes its socket."""
from __future__ import annotations

from conftest import dev_login, make_machine, make_task
from starlette.websockets import WebSocketDisconnect

from kvist_cloud import tasks
from kvist_cloud.db import session_scope
from kvist_cloud.models import User


class GoneBrowser:
    """What Starlette hands the endpoint once the other side has vanished: every call says code 1006."""

    def __init__(self, app, cookie: str) -> None:
        self.app, self.headers, self.cookies = app, {}, {"kc_session": cookie}
        self.closed_calls = 0

    async def accept(self) -> None:
        return None

    async def send_json(self, _message) -> None:
        raise WebSocketDisconnect(code=1006)

    async def receive_text(self) -> str:
        raise WebSocketDisconnect(code=1006)

    async def close(self, code: int = 1000) -> None:
        self.closed_calls += 1
        raise WebSocketDisconnect(code=1006)


def test_stream_to_a_vanished_browser_ends_quietly(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        task_id = make_task(db, user, make_machine(db, user)).id
    socket = GoneBrowser(client.app, client.cookies.get("kc_session"))
    client.portal.call(tasks.stream, socket, task_id, 0)  # raised before the fix
    assert socket.closed_calls == 1
    # And nothing is left subscribed to the task.
    assert not client.app.state.hub._subscribers.get(task_id)


def piece(text: str, stream_id: str = "s1") -> dict:
    return {"type": "stream_chunk", "stream_id": stream_id, "text": text, "append": True}


class JoiningBrowser(GoneBrowser):
    """Joins a task; ``meanwhile`` happens on the server while the first message is on its way to it."""

    def __init__(self, app, cookie: str, meanwhile=lambda: None) -> None:
        super().__init__(app, cookie)
        self.got: list[dict] = []
        self.meanwhile = meanwhile

    async def send_json(self, message) -> None:
        self.got.append(message)
        if len(self.got) == 1:
            self.meanwhile()

    async def close(self, code: int = 1000) -> None:
        self.closed_calls += 1


def joined(client, task_id: int, meanwhile: list[dict] | None = None) -> list[dict]:
    """The live pieces a browser is given when it joins now."""
    cookie = client.cookies.get("kc_session")
    socket = JoiningBrowser(client.app, cookie, lambda: say(client, task_id, *meanwhile or []))
    client.portal.call(tasks.stream, socket, task_id, 0)
    return [m["event"] for m in socket.got if m["type"] == "event" and m["event"]["type"] == "stream_chunk"]


def say(client, task_id: int, *events: dict) -> None:
    for event in events:
        with session_scope(client.app.state.session_factory) as db:
            tasks.ingest_event(client.app, db, db.get(tasks.Task, task_id), event)


def test_a_browser_that_joins_mid_answer_gets_the_text_so_far(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    with session_scope(client.app.state.session_factory) as db:
        user = db.get(User, 1)
        task_id = make_task(db, user, make_machine(db, user)).id
    whole = {"type": "stream_chunk", "stream_id": "s1", "text": "I read both"}
    commit = {"type": "stream_commit", "stream_id": "s1", "text": "I read both files."}

    say(client, task_id, piece("I read"), piece(" both"))
    assert joined(client, task_id) == [whole]
    # It ended while the browser was joining: the history already has its end, so no second copy of it.
    assert joined(client, task_id, meanwhile=[commit]) == []
    # The same stream id in a later turn is a new text; the old end in the history does not hide it.
    say(client, task_id, piece("I read both"))
    assert joined(client, task_id) == [whole]
    say(client, task_id, {"type": "turn_end"})
    assert joined(client, task_id) == []
