# -*- coding: utf-8 -*-
"""Uploaded files: written under the project's incoming folder only, never executable, never out through a link."""
from __future__ import annotations

import asyncio
import base64
import os
import stat

import pytest

from kvist_runner.incoming import MAX_FILE_BYTES, Incoming


def upload(box: Incoming, data: bytes, path: str, folder: str = "site", chunk: int = 1000, **extra) -> dict:
    meta = {"folder": folder, "incoming": "Incoming", "path": path, "size": len(data), "make_folder": True} | extra
    pieces = [data[i:i + chunk] for i in range(0, len(data), chunk)] or [b""]
    reply = None
    for seq, piece in enumerate(pieces):
        message = {"type": "upload_chunk", "upload_id": "abc123", "seq": seq, "last": seq == len(pieces) - 1,
                   "data": base64.b64encode(piece).decode()}
        if seq == 0:
            message.update(meta)
        reply = box.chunk(message)
    return reply


@pytest.fixture
def work(tmp_path):
    return tmp_path / "work"


def test_a_file_lands_in_the_incoming_folder_with_mode_0644(work):
    reply = upload(Incoming(work), b"x" * 5000, "Reports/2026/a.xlsx")
    assert reply == {"type": "upload_done", "upload_id": "abc123", "ok": True,
                     "path": "Incoming/Reports/2026/a.xlsx", "size": 5000}
    target = work / "site" / "Incoming" / "Reports" / "2026" / "a.xlsx"
    assert target.read_bytes() == b"x" * 5000
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert not list((work / ".kvist-incoming").iterdir())


def test_a_taken_name_gets_a_number_and_nothing_is_overwritten(work):
    incoming = Incoming(work)
    upload(incoming, b"one", "a.txt")
    reply = upload(incoming, b"two", "a.txt")
    assert reply["path"] == "Incoming/a (2).txt"
    assert (work / "site" / "Incoming" / "a.txt").read_bytes() == b"one"


@pytest.mark.parametrize("path", ["../x", "a/../../x", "/etc/passwd", "a\\b", "a//b", "./a", "a/./b", "", "a\0b",
                                  "/".join(["d"] * 9) + "/f", "x" * 300])
def test_a_path_that_could_leave_the_folder_is_refused(work, path):
    reply = upload(Incoming(work), b"data", path)
    assert reply["ok"] is False and reply["error"] == "bad_path"
    assert not any(p.is_file() for p in work.rglob("*") if p.name != ".kvist-incoming")


@pytest.mark.parametrize("name", ["Documents", "", "../Incoming", "incoming"])
def test_only_the_two_incoming_names_are_accepted(work, name):
    reply = upload(Incoming(work), b"d", "a.txt", incoming=name)
    assert reply["ok"] is False and reply["error"] == "bad_folder"


@pytest.mark.parametrize("folder", ["..", "a/b", ".", "", "x\\y"])
def test_a_project_folder_that_could_leave_the_work_dir_is_refused(work, folder):
    reply = upload(Incoming(work), b"d", "a.txt", folder=folder)
    assert reply["ok"] is False and reply["error"] == "bad_folder"


def test_a_symlinked_subfolder_is_refused(work, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    base = work / "site" / "Incoming"
    base.mkdir(parents=True)
    os.symlink(outside, base / "docs")
    reply = upload(Incoming(work), b"data", "docs/a.txt")
    assert reply["ok"] is False and reply["error"] == "symlink"
    assert list(outside.iterdir()) == []


def test_a_symlinked_incoming_folder_is_refused(work, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (work / "site").mkdir(parents=True)
    os.symlink(outside, work / "site" / "Incoming")
    assert upload(Incoming(work), b"data", "a.txt")["error"] == "symlink"
    assert list(outside.iterdir()) == []


def test_a_symlinked_project_folder_is_refused(work, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    work.mkdir()
    os.symlink(outside, work / "site")
    assert upload(Incoming(work), b"data", "a.txt")["error"] == "symlink"
    assert list(outside.iterdir()) == []


def test_a_symlink_where_the_file_would_go_is_not_followed(work, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    base = work / "site" / "Incoming"
    base.mkdir(parents=True)
    os.symlink(victim, base / "a.txt")
    reply = upload(Incoming(work), b"new", "a.txt")
    assert reply["path"] == "Incoming/a (2).txt"
    assert victim.read_text() == "keep"


def test_a_dangling_symlink_where_the_file_would_go_is_not_followed(work, tmp_path):
    base = work / "site" / "Incoming"
    base.mkdir(parents=True)
    os.symlink(tmp_path / "nowhere", base / "a.txt")
    assert upload(Incoming(work), b"new", "a.txt")["path"] == "Incoming/a (2).txt"
    assert not (tmp_path / "nowhere").exists()


def test_a_project_without_a_folder_waits_for_its_clone(work):
    reply = upload(Incoming(work), b"d", "a.txt", make_folder=False)
    assert reply["error"] == "no_project_folder"
    assert not (work / "site").exists()


def test_the_size_must_match_what_was_announced(work):
    incoming = Incoming(work)
    message = {"upload_id": "u1", "seq": 0, "last": True, "data": base64.b64encode(b"abc").decode(),
               "folder": "site", "incoming": "Incoming", "path": "a.txt", "size": 10, "make_folder": True}
    assert incoming.chunk(message)["error"] == "size_mismatch"
    message["upload_id"], message["size"] = "u2", 2
    assert incoming.chunk(message)["error"] == "too_large"
    assert not incoming.pending and not list((work / ".kvist-incoming").iterdir())


def test_a_size_over_the_limit_or_bad_base64_or_a_gap_is_refused(work):
    incoming = Incoming(work)
    base = {"folder": "site", "incoming": "Incoming", "path": "a.txt", "make_folder": True}
    big = {**base, "upload_id": "u1", "seq": 0, "last": False, "data": "", "size": MAX_FILE_BYTES + 1}
    assert incoming.chunk(big)["error"] == "bad_size"
    bad = {**base, "upload_id": "u2", "seq": 0, "last": True, "data": "!!!", "size": 3}
    assert incoming.chunk(bad)["error"] == "bad_data"
    first = {**base, "upload_id": "u3", "seq": 0, "last": False, "data": "", "size": 3}
    assert incoming.chunk(first) is None
    assert incoming.chunk({"upload_id": "u3", "seq": 2, "last": True, "data": ""})["error"] == "out_of_order"
    assert incoming.chunk({"upload_id": "nope", "seq": 1, "last": True, "data": ""})["error"] == "unknown_upload"
    assert not incoming.pending


@pytest.mark.parametrize("upload_id", ["../x", "a/b", "", "a b"])
def test_an_upload_id_cannot_steer_the_temporary_file(work, upload_id):
    reply = Incoming(work).chunk({"upload_id": upload_id, "seq": 0, "last": True, "data": "", "size": 0})
    assert reply["ok"] is False


def test_the_runner_answers_an_upload_and_announces_the_feature(tmp_path):
    import sys

    from kvist_runner.config import RunnerConfig
    from kvist_runner.runner import FEATURES, Runner

    config = RunnerConfig(machine_id=1, gateway_url="ws://unused", token="t" * 20, root=tmp_path,
                          kvist_command=(sys.executable,), heartbeat_seconds=1.0)
    runner = Runner(config)
    data = b"%PDF-1.4 hello"
    asyncio.run(runner.handle({"type": "upload_chunk", "upload_id": "r1", "seq": 0, "last": True,
                         "data": base64.b64encode(data).decode(), "folder": "My-files", "incoming": "Incoming",
                         "path": "a.pdf", "size": len(data), "make_folder": True}))
    (reply,) = list(runner._outbox)
    assert reply["ok"] and reply["path"] == "Incoming/a.pdf"
    assert (config.work_dir / "My-files" / "Incoming" / "a.pdf").read_bytes() == data
    assert "upload" in FEATURES
