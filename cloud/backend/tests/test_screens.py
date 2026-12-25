# -*- coding: utf-8 -*-
"""The agent's screens are private: the owner sees them, nobody else does, nothing is stored."""
from __future__ import annotations

import base64
import dataclasses
import json

import pytest
from conftest import eventually
from sqlalchemy import select
from test_tasks_api import browser_headers, relay, runner, signed_in

from kvist_cloud import screens
from kvist_cloud.auth import SESSION_COOKIE, _serializer
from kvist_cloud.db import make_session_factory, session_scope, utcnow
from kvist_cloud.models import Task, TaskEvent, User

TOKEN = "SCREEN-TOKEN-0123456789abcdef"
JPEG = b"\xff\xd8\xff\xe0" + b"picture of the owner's desktop" * 20
RAW_SCREEN = {
    "type": "screen",
    "screen_id": "desktop",
    "skill": "desktop",
    "title": "Desktop",
    "state": "running",
    "url": f"http://127.0.0.1:41999/?t={TOKEN}",
    "stream_url": f"http://127.0.0.1:41999/stream.mjpeg?t={TOKEN}",
    "frame_url": f"http://127.0.0.1:41999/frame.jpg?t={TOKEN}",
}


def frame_message(task_id: int, jpeg: bytes = JPEG, screen_id: str = "desktop") -> dict:
    return {"type": "screen_frame", "task_id": task_id, "screen_id": screen_id, "jpeg": base64.b64encode(jpeg).decode()}


def sign_in_as(client, engine, login: str, github_id: int, admin: bool = False) -> int:
    """Swaps the client's session cookie for another account's; returns that account's id."""
    with session_scope(make_session_factory(engine)) as db:
        user = User(github_id=github_id, github_login=login, terms_accepted_at=utcnow())
        db.add(user)
        db.flush()
        user_id, version = user.id, user.session_version
    value = _serializer(client.app.state.settings, "session").dumps({"u": user_id, "v": version})
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, value)
    return user_id


def test_the_owner_sees_the_screen_and_the_machines_address_never_arrives(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    with runner(client, fake_provider) as machine, client.websocket_connect(
        f"/api/tasks/{task_id}/stream", headers=browser_headers(client)
    ) as browser:
        while browser.receive_json()["type"] != "history_end":
            pass
        relay(machine, task_id, RAW_SCREEN)
        seen = browser.receive_json()
        view = seen["event"]
        assert view["frame_url"] == f"/api/tasks/{task_id}/screens/desktop/frame.jpg"
        assert view["url"] == view["stream_url"] == ""
        assert TOKEN not in json.dumps(seen)

        machine.send_json(frame_message(task_id))
        frame_url = view["frame_url"]
        picture = eventually(lambda: (lambda r: r if r.status_code == 200 else None)(client.get(frame_url)))
        assert picture.content == JPEG
        assert picture.headers["content-type"] == "image/jpeg"
        assert "no-store" in picture.headers["cache-control"] and "private" in picture.headers["cache-control"]
        # Watching renews a lease on the machine: it pulls pictures only while someone looks.
        watch = next(m for m in iter(machine.receive_json, None) if m["type"] == "screen_watch")
        assert (watch["task_id"], watch["screen_id"]) == (task_id, "desktop")

    with session_scope(make_session_factory(engine)) as db:
        stored = json.dumps([row.payload for row in db.scalars(select(TaskEvent))])
    assert TOKEN not in stored and '"screen"' not in stored


@pytest.mark.parametrize("who", ["stranger", "admin", "signed-out"])
def test_nobody_but_the_owner_gets_a_picture(client_factory, engine, fake_provider, who):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    url = f"/api/tasks/{task_id}/screens/desktop/frame.jpg"
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        machine.send_json(frame_message(task_id))
        eventually(lambda: client.get(url).status_code == 200)
        eventually(lambda: client.get(f"/api/tasks/{task_id}/screens").json())

        missing = client.get(f"/api/tasks/{task_id + 1000}/screens/desktop/frame.jpg")
        if who == "signed-out":
            client.post("/auth/logout")
            expected = 401
        else:
            sign_in_as(client, engine, who, 50 if who == "stranger" else 51)
            if who == "admin":
                settings = client.app.state.settings
                client.app.state.settings = dataclasses.replace(settings, admin_logins=frozenset({"admin"}))
            expected = 404
        answer = client.get(url)
        listing = client.get(f"/api/tasks/{task_id}/screens")
        assert answer.status_code == listing.status_code == expected
        assert answer.content != JPEG
        # The refusal for the real task is the refusal for a task that does not exist.
        if who != "signed-out":
            assert answer.json() == missing.json()
        assert TOKEN not in answer.text


def test_a_stranger_cannot_watch_the_stream_of_someone_elses_screens(client_factory, engine, fake_provider):
    from starlette.websockets import WebSocketDisconnect

    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        eventually(lambda: client.get(f"/api/tasks/{task_id}/screens").json())
        sign_in_as(client, engine, "stranger", 60)
        with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect(
            f"/api/tasks/{task_id}/stream", headers=browser_headers(client)
        ) as browser:
            browser.receive_json()
        assert refused.value.code == 4401


def test_a_picture_needs_the_clients_own_header(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    url = f"/api/tasks/{task_id}/screens/desktop/frame.jpg"
    # A page on another site can embed an <img>; it cannot add this header.
    assert client.get(url, headers={"X-Kvist-Client": ""}).status_code == 403


def test_pictures_from_the_wrong_machine_or_of_the_wrong_kind_are_dropped(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    store = client.app.state.screens
    with runner(client, fake_provider) as machine:
        # No screen announced yet: nothing to attach a picture to.
        machine.send_json(frame_message(task_id))
        relay(machine, task_id, RAW_SCREEN)
        eventually(lambda: store.knows(task_id, "desktop"))
        machine.send_json(frame_message(task_id, b"<html>not a picture</html>"))
        machine.send_json(frame_message(task_id, JPEG * 100_000))
        machine.send_json({**frame_message(task_id), "jpeg": "!!! not base64 !!!"})
        machine.send_json(frame_message(task_id + 500))
        machine.send_json(frame_message(task_id, screen_id="../../etc/passwd"))
        machine.send_json(frame_message(task_id, JPEG))
        eventually(lambda: store.frame(task_id, "desktop") == JPEG)
    assert store.frame(task_id + 500, "desktop") is None


def test_a_closed_screen_and_a_finished_task_forget_their_pictures(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    store = client.app.state.screens
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        machine.send_json(frame_message(task_id))
        eventually(lambda: store.frame(task_id, "desktop"))
        relay(machine, task_id, {**RAW_SCREEN, "state": "closed", "url": "", "stream_url": "", "frame_url": ""})
        eventually(lambda: store.frame(task_id, "desktop") is None and not store.views(task_id))

        relay(machine, task_id, RAW_SCREEN)
        machine.send_json(frame_message(task_id))
        eventually(lambda: store.frame(task_id, "desktop"))
        relay(machine, task_id, {"type": "final", "message": "done", "user_messages": [], "outcome": "done"})
        eventually(lambda: client.app.state.screens.frame(task_id, "desktop") is None)
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Task, task_id).status == "done"


def test_stale_pictures_are_not_served():
    now = [100.0]
    store = screens.ScreenStore(clock=lambda: now[0])
    store.apply(1, RAW_SCREEN)
    assert store.put_frame(1, "desktop", JPEG)
    assert store.frame(1, "desktop") == JPEG
    now[0] += screens.FRESH_SECONDS + 1
    assert store.frame(1, "desktop") is None


def test_the_store_is_bounded():
    store = screens.ScreenStore()
    for task_id in range(screens.MAX_FRAMES + 20):
        store.apply(task_id, RAW_SCREEN)
        store.put_frame(task_id, "desktop", JPEG)
    assert len(store._frames) == screens.MAX_FRAMES
    assert store.frame(0, "desktop") is None and store.frame(screens.MAX_FRAMES + 19, "desktop") == JPEG


def test_the_owners_input_reaches_the_machine_only_while_the_browser_is_theirs(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    base = f"/api/tasks/{task_id}/screens/desktop"
    click = {"events": [{"t": "down", "x": 0.5, "y": 0.5, "button": 1}]}
    handed = {**RAW_SCREEN, "control": "person", "input_url": f"http://127.0.0.1:41999/input?t={TOKEN}",
              "done_url": f"http://127.0.0.1:41999/done?t={TOKEN}"}
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        eventually(lambda: client.get(f"/api/tasks/{task_id}/screens").json())
        assert client.post(f"{base}/input", json=click).status_code == 409, "view only while Kvist drives"

        relay(machine, task_id, handed)
        listed = eventually(lambda: (lambda views: views if views and views[0]["control"] == "person" else None)(
            client.get(f"/api/tasks/{task_id}/screens").json()))
        assert TOKEN not in json.dumps(listed) and "input_url" not in listed[0]
        assert client.post(f"{base}/input", json={"events": [{"t": "exec"}]}).status_code == 400
        assert client.post(f"{base}/input", json=click).status_code == 200
        assert client.post(f"{base}/done", json={}).status_code == 200
        wanted = (m for m in iter(machine.receive_json, None) if m["type"] in ("screen_input", "screen_done"))
        relayed = [next(wanted), next(wanted)]
        assert relayed[0] == {"type": "screen_input", "task_id": task_id, "screen_id": "desktop", **click}
        assert relayed[1] == {"type": "screen_done", "task_id": task_id, "screen_id": "desktop"}

        sign_in_as(client, engine, "stranger", 70)
        assert client.post(f"{base}/input", json=click).status_code == 404


def test_the_pace_probes_up_steps_down_on_loss_and_waits_longer_after_a_failed_probe():
    now = 0.0
    pace = screens.Pace(now)
    assert pace.fps == 30

    def window(sent: int, lost: int = 0) -> bool:
        nonlocal now
        for index in range(sent):
            pace.offered(skipped=index < lost)
        now += pace.WINDOW
        return pace.tick(now)

    for _ in range(3):
        window(60)
    assert pace.fps == 60, "a clean link is tried at 60"
    window(120, lost=60)
    assert pace.fps == 30, "it could not carry 60"
    for _ in range(5):
        window(60)
    assert pace.fps == 30, "after a failed probe it waits longer than the first time"
    for _ in range(2):
        window(60, lost=30)
    assert pace.fps == 15
    window(60, lost=59)
    assert pace.fps == 15, "15 is the floor"
    window(3, lost=3)
    assert pace.lag_limit() == 4 and screens.Pace(0, fps=60).lag_limit() == 15


def test_only_pictures_overtaken_behind_undrawn_ones_count_as_lost():
    pace = screens.Pace(0)
    screens.count_offered(pace, new=3, replaced=3, blocked=False)
    screens.count_offered(pace, new=3, replaced=2, blocked=True)
    assert (pace._offered, pace._skipped) == (6, 2)


def test_a_live_page_gets_each_picture_pushed_and_the_machine_is_asked_for_its_rate(
    client_factory, engine, fake_provider
):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    second = b"\xff\xd8\xff\xe0" + b"the next picture" * 20
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        eventually(lambda: client.get(f"/api/tasks/{task_id}/screens").json())
        live_url = f"/api/tasks/{task_id}/screens/desktop/live"
        with client.websocket_connect(live_url, headers=browser_headers(client)) as page:
            assert page.receive_json() == {"type": "pace", "fps": 30}
            watch = next(m for m in iter(machine.receive_json, None) if m["type"] == "screen_watch")
            assert watch["fps"] == 30 and watch["screen_id"] == "desktop" and watch["width"] == 960
            machine.send_json(frame_message(task_id))
            assert page.receive_bytes() == JPEG
            page.send_text("ack")
            machine.send_json(frame_message(task_id, second))
            assert page.receive_bytes() == second

        sign_in_as(client, engine, "stranger", 80)
        from starlette.websockets import WebSocketDisconnect

        with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect(
            f"/api/tasks/{task_id}/screens/desktop/live", headers=browser_headers(client)
        ) as page:
            page.receive_bytes()
        assert refused.value.code == 4401


WINDOW = {**RAW_SCREEN, "screen_id": "window-eda", "skill": "window", "control": "person", "purpose": "sign_in",
          "service": "eda", "address": "passport.yandex.kg"}


def test_a_window_says_what_it_is_for_and_where_it_takes_words():
    fields = [
        {"x": 0.081234, "y": 0.42, "w": 0.84, "h": 0.08, "kind": "tel", "value": TOKEN},
        {"x": -0.1, "y": 0.95, "w": 1.3, "h": 0.2, "kind": "<b>"},  # partly off the picture: cut to it
    ]
    view = screens.public_view(3, {**WINDOW, "fields": fields})
    assert (view["purpose"], view["service"], view["address"]) == ("sign_in", "eda", "passport.yandex.kg")
    assert view["fields"] == [{"x": 0.0812, "y": 0.42, "w": 0.84, "h": 0.08, "kind": "tel"},
                              {"x": 0, "y": 0.95, "w": 1, "h": 0.05, "kind": "text"}]
    assert TOKEN not in json.dumps(view)


def test_an_older_core_gives_the_new_fields_empty():
    view = screens.public_view(3, RAW_SCREEN)
    assert (view["purpose"], view["service"], view["address"], view["fields"]) == ("", "", "", [])


@pytest.mark.parametrize("name, value", [
    ("purpose", "steal"), ("purpose", ["pay"]), ("service", "gmail"), ("service", {}),
    ("address", "evil.example/path"), ("address", f"127.0.0.1:41999/?t={TOKEN}"), ("address", "a" * 101),
    ("address", "host\n"), ("address", "Passport.Yandex.ru<script>"), ("address", 7),
])
def test_what_is_not_one_of_the_known_values_is_dropped(name, value):
    assert screens.public_view(3, {**WINDOW, name: value})[name] == ""


@pytest.mark.parametrize("field", [
    "text", None, [], {}, {"x": 0.1, "y": 0.1, "w": 0.1}, {"x": "0", "y": 0, "w": 1, "h": 1},
    {"x": True, "y": 0, "w": 1, "h": 1}, {"x": float("nan"), "y": 0, "w": 1, "h": 1},
    {"x": float("inf"), "y": 0, "w": 1, "h": 1}, {"x": 10**400, "y": 0, "w": 1, "h": 1},
    {"x": 1.5, "y": 0, "w": 0.2, "h": 0.2}, {"x": 0, "y": 0, "w": 0, "h": 0.2},
    {"x": 0, "y": 0, "w": -0.5, "h": 0.2},
])
def test_a_field_that_makes_no_sense_is_dropped(field):
    assert screens.public_view(3, {**WINDOW, "fields": [field]})["fields"] == []


def test_the_fields_are_bounded():
    one = {"x": 0.1, "y": 0.1, "w": 0.1, "h": 0.1, "kind": "text"}
    assert len(screens.public_view(3, {**WINDOW, "fields": [one] * 1000})["fields"]) == screens.MAX_FIELDS
    assert screens.public_view(3, {**WINDOW, "fields": "none"})["fields"] == []


def test_the_width_is_stepped_and_the_widest_page_wins():
    store = screens.ScreenStore()
    assert store.wanted_width(1, "desktop") == 960
    store.set_live(1, "desktop", 1, 30)
    for asked, told in ((1, 640), (700, 800), (961, 1120), (1600, 1600), (99999, 1600)):
        store.set_width(1, "desktop", 1, asked)
        assert store.wanted_width(1, "desktop") == told, asked
    store.set_width(1, "desktop", 1, 640)
    assert store.wanted_width(1, "desktop") == 640
    # A page that never says draws the usual width.
    store.set_live(1, "desktop", 2, 30)
    assert store.wanted_width(1, "desktop") == 960
    store.set_width(1, "desktop", 2, 1280)
    assert store.wanted_width(1, "desktop") == 1280
    store.set_live(1, "desktop", 2, None)
    assert store.wanted_width(1, "desktop") == 640
    store.set_live(1, "desktop", 1, None)
    assert store.wanted_width(1, "desktop") == 960
    store.forget_task(1)
    assert store._widths == {}


def test_a_page_that_draws_larger_gets_the_machine_told_at_once(client_factory, engine, fake_provider):
    client = signed_in(client_factory, engine)
    task_id = client.post("/api/tasks", json={"goal": "go"}).json()["id"]
    with runner(client, fake_provider) as machine:
        relay(machine, task_id, RAW_SCREEN)
        eventually(lambda: client.get(f"/api/tasks/{task_id}/screens").json())
        url = f"/api/tasks/{task_id}/screens/desktop/live"
        with client.websocket_connect(url, headers=browser_headers(client)) as page:
            page.receive_json()

            def watched() -> int:
                return next(m for m in iter(machine.receive_json, None) if m["type"] == "screen_watch")["width"]

            assert watched() == 960
            for junk in ("width:", "width:abc", "width:-5", "width:" + "9" * 9, "width:²", "height:1000"):
                page.send_text(junk)
            page.send_text("width:1500")
            assert watched() == 1600
            page.send_text("width:400")
            assert watched() == 640
