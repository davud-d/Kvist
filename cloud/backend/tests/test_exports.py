# -*- coding: utf-8 -*-
"""Archive export: through a real runner end to end, and the upload's one-time token."""
from __future__ import annotations

import asyncio
import io
import tarfile
import zipfile

import httpx
from conftest import dev_login, eventually, make_task, settle
from sqlalchemy import select
from test_gateway import _events, _start_hanging_task, _status

from kvist_cloud import exports
from kvist_cloud.db import make_session_factory, session_scope, utcnow
from kvist_cloud.models import Export, Machine, TaskStatus, User


def test_task_and_machine_archives_with_a_real_runner(live_stack):
    stack = live_stack()
    machine_id, task_id = _start_hanging_task(stack, goal="quick")
    eventually(lambda: _status(stack, task_id) == TaskStatus.DONE, timeout=30)

    started = stack.http.post(f"/api/tasks/{task_id}/export")
    assert started.status_code == 202 and started.json()["status"] == "pending"
    export_id = started.json()["id"]
    ready = eventually(lambda: (lambda body: body if body["status"] == "ready" else None)(
        stack.http.get(f"/api/exports/{export_id}").json()), timeout=30)
    download = stack.http.get(ready["download_url"])
    assert download.status_code == 200
    assert f"kvist-task-{task_id}.tar.gz" in download.headers["content-disposition"]
    with tarfile.open(fileobj=io.BytesIO(download.content)) as archive:
        names = archive.getnames()
        hello = archive.extractfile(f"task-{task_id}/hello.txt").read()
    assert f"task-{task_id}/hello.txt" in names and hello == b"hello from the cloud\n"

    whole = stack.http.post(f"/api/machines/{machine_id}/export").json()
    done = eventually(lambda: (lambda body: body if body["status"] == "ready" else None)(
        stack.http.get(f"/api/exports/{whole['id']}").json()), timeout=30)
    with tarfile.open(fileobj=io.BytesIO(stack.http.get(done["download_url"]).content)) as archive:
        assert f"work/task-{task_id}/hello.txt" in archive.getnames()


def _ready(stack, export_id):
    return eventually(lambda: (lambda body: body if body["status"] == "ready" else None)(
        stack.http.get(f"/api/exports/{export_id}").json()), timeout=30)


def test_the_files_the_agent_made_come_back_alone_with_a_real_runner(live_stack):
    stack = live_stack()
    _machine_id, task_id = _start_hanging_task(stack, goal="quick")
    eventually(lambda: _status(stack, task_id) == TaskStatus.DONE, timeout=30)

    one = stack.http.post(f"/api/tasks/{task_id}/export", json={"paths": ["hello.txt"]}).json()
    download = stack.http.get(_ready(stack, one["id"])["download_url"])
    assert 'filename="hello.txt"' in download.headers["content-disposition"]
    assert download.content == b"hello from the cloud\n"

    # Only what lies in the task's folder and still exists is packed; a path out of it is not an error, just absent.
    paths = ["hello.txt", "./hello.txt", "../../etc/passwd", "/etc/hostname", "gone.txt"]
    several = stack.http.post(f"/api/tasks/{task_id}/export", json={"paths": paths}).json()
    download = stack.http.get(_ready(stack, several["id"])["download_url"])
    assert f"kvist-task-{task_id}-files.zip" in download.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.namelist() == ["hello.txt"]

    missing = stack.http.post(f"/api/tasks/{task_id}/export", json={"paths": ["../outside.txt"]}).json()
    failed = eventually(lambda: (lambda body: body if body["status"] == "failed" else None)(
        stack.http.get(f"/api/exports/{missing['id']}").json()), timeout=30)
    assert failed["error"] == "nothing_to_export"


def test_a_list_of_files_is_checked_before_it_reaches_the_machine(client_factory):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    settle(client)
    assert client.post("/api/tasks/1/export", json={"paths": []}).status_code == 422
    assert client.post("/api/tasks/1/export", json={"paths": [""]}).status_code == 422
    assert client.post("/api/tasks/1/export", json={"paths": ["a"], "extra": 1}).status_code == 422


def test_export_of_a_task_with_no_folder_fails_plainly(live_stack):
    stack = live_stack()
    dev_login(stack.http)
    machine_id = eventually(lambda: _connected(stack))
    with stack.db() as db:
        user = db.scalars(select(User)).one()
        task_id = make_task(db, user, db.get(Machine, machine_id), status=TaskStatus.DONE).id
        db.commit()
    export_id = stack.http.post(f"/api/tasks/{task_id}/export").json()["id"]
    failed = eventually(lambda: (lambda body: body if body["status"] == "failed" else None)(
        stack.http.get(f"/api/exports/{export_id}").json()), timeout=30)
    assert failed["error"] == "nothing_to_export"


def _connected(stack):
    with stack.db() as db:
        machine = db.scalars(select(Machine)).first()
        return machine.id if machine is not None and machine.connected else None


def test_upload_needs_the_exports_own_token(client_factory, engine):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    settle(client)
    export_id = client.post("/api/machines/1/export").json()["id"]
    assert client.put(f"/gateway/exports/{export_id}", content=b"x").status_code == 403
    assert client.put(f"/gateway/exports/{export_id}", content=b"x",
                      headers={"Authorization": "Bearer guessed"}).status_code == 403
    with session_scope(make_session_factory(engine)) as db:
        assert db.get(Export, export_id).status == "pending"


def test_someone_elses_export_is_not_found(client_factory, engine):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    settle(client)
    with session_scope(make_session_factory(engine)) as db:
        stranger = User(github_id=55, github_login="stranger", terms_accepted_at=utcnow())
        db.add(stranger)
        db.flush()
        export = Export(user_id=stranger.id, machine_id=1, status="ready")
        db.add(export)
        db.flush()
        foreign = export.id
    assert client.get(f"/api/exports/{foreign}").status_code == 404
    assert client.get(f"/api/exports/{foreign}/download").status_code == 404


def _upload_with_a_rival_midway(client, export_id: int, token: str) -> tuple[int, int]:
    """PUT an archive whose second chunk waits for another PUT with the same token to be answered first."""
    headers = {"Authorization": f"Bearer {token}"}
    rival: list[int] = []

    async def body():
        yield b"first-half-"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url="http://t") as other:
            answer = await other.put(f"/gateway/exports/{export_id}", content=b"intruder", headers=headers)
            rival.append(answer.status_code)
        yield b"second-half"

    async def run() -> int:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url="http://t") as http:
            return (await http.put(f"/gateway/exports/{export_id}", content=body(), headers=headers)).status_code
    return asyncio.run(run()), rival[0]


def test_a_second_upload_with_the_same_token_is_refused_and_the_archive_stays_whole(client_factory, engine):
    client = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(client)
    settle(client)
    export_id = client.post("/api/machines/1/export").json()["id"]
    with session_scope(make_session_factory(engine)) as db:
        db.get(Export, export_id).upload_token_hash = exports._hash("one-time")
    first, rival = _upload_with_a_rival_midway(client, export_id, "one-time")
    assert (first, rival) == (200, 403)
    with session_scope(make_session_factory(engine)) as db:
        export = db.get(Export, export_id)
        assert export.status == "ready" and export.size_bytes == len(b"first-half-second-half")
        assert export.upload_token_hash == ""
    folder = client.app.state.settings.data_dir / "exports"
    assert (folder / f"{export_id}.tar.gz").read_bytes() == b"first-half-second-half"
    assert not list(folder.glob("*.part"))
    again = client.put(f"/gateway/exports/{export_id}", content=b"again", headers={"Authorization": "Bearer one-time"})
    assert again.status_code == 403


def test_script_deck_is_listed_and_preview_never_falls_back_to_original(live_stack):
    stack = live_stack()
    _, task_id = _start_hanging_task(stack, goal="deck")
    # The answer makes the task done; the end of the turn, with its presentations, comes a moment later.
    end = eventually(lambda: next((e for e in _events(stack.app.state.engine, task_id) if e.type == "turn_end"), None),
                     timeout=30)
    assert end.payload["presentations"] == ["Talk.pptx"]

    url = f"/api/tasks/{task_id}/export"
    for paths in [["Talk.pptx", "a.pptx"], ["other.html"]]:
        assert stack.http.post(url, json={"paths": paths, "slides": True}).status_code == 422
    job = stack.http.post(url, json={"paths": ["Talk.pptx"], "slides": True}).json()
    status = f"/api/exports/{job['id']}"
    eventually(lambda: stack.http.get(status).json()["status"] == "failed", timeout=30)
    assert stack.http.get(status + "/download").status_code == 404
    original = stack.http.post(url, json={"paths": ["Talk.pptx"]}).json()
    assert stack.http.get(_ready(stack, original["id"])["download_url"]).content == b"invalid deck"
