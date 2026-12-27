# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path

import pytest

from kvist_runner import slides


def test_discover_only_recent_decks(tmp_path):
    (tmp_path / "old.ppt").write_bytes(b"old")
    os.utime(tmp_path / "old.ppt", (1, 1))
    (tmp_path / "out").mkdir()
    (tmp_path / "out/Deck.PPTX").write_bytes(b"new")
    (tmp_path / "alias.odp").symlink_to(tmp_path / "old.ppt")
    (tmp_path / "index.html").touch()
    assert slides.recent_files(tmp_path, 2_000_000_000)[0] == ["out/Deck.PPTX"]


def test_preview_refuses_links_and_special_files(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    outside = tmp_path / "other.pptx"
    outside.write_bytes(b"private")
    (root / "link").symlink_to(tmp_path)
    (root / "file.pptx").symlink_to(outside)
    (root / "alias.pptx").hardlink_to(outside)
    os.mkfifo(root / "pipe.pptx")
    for path in ["../other.pptx", "link/other.pptx", "file.pptx", "alias.pptx", "pipe.pptx", str(outside)]:
        with pytest.raises((RuntimeError, OSError)):
            slides._snapshot(root, Path(path), io.BytesIO())


def test_no_unconfined_fallback(tmp_path, monkeypatch):
    calls = []

    def refuse(args, **kwargs):
        calls.append(args[0])
        assert "--unshare-all" in args and "--clearenv" in args
        assert str(tmp_path) not in " ".join(args)
        assert os.read(kwargs["stdin"].fileno(), 16) == b"PK\x03\x04data"
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", refuse)
    (tmp_path / "test.pptx").write_bytes(b"PK\x03\x04data")
    with pytest.raises(subprocess.CalledProcessError):
        slides.render_slides(tmp_path, Path("test.pptx"), tmp_path / "result")
    assert calls == ["bwrap"]


def test_documents_a_script_made_are_found_and_its_helpers_are_not(tmp_path):
    for name in ("Отчёт.xlsx", "Договор.docx", "счёт.pdf", "собрать.py", "~$Отчёт.xlsx"):
        (tmp_path / name).write_bytes(b"new")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "sample.csv").write_bytes(b"x")
    decks, documents = slides.recent_files(tmp_path, 0)
    assert decks == [] and sorted(documents) == ["Договор.docx", "Отчёт.xlsx", "счёт.pdf"]
