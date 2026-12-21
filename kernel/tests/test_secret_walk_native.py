# -*- coding: utf-8 -*-
"""kvist-session's secret walk answers exactly as the Python one, or leaves the tree to Python."""
from __future__ import annotations

import os

import pytest

from kernel.sandbox import secret_paths
from kernel.session.native import bundled_session_binary

pytestmark = pytest.mark.skipif(
    os.name == "nt" or bundled_session_binary() is None, reason="kvist-session is not built"
)
# Taken at import: the suite's fixture switches the program off for every other test.
_NATIVE_TARGETS = secret_paths._native_targets


@pytest.fixture(autouse=True)
def _use_the_program(monkeypatch):
    monkeypatch.setattr(secret_paths, "_native_targets", _NATIVE_TARGETS)


def _put(root, name: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name, encoding="utf-8")


def test_both_walks_find_the_same_targets(tmp_path):
    root = tmp_path.resolve()
    for name in (
        ".env", "a/.ENV.local", "a/env", "a/.environment", "a/key.PEM", "a/server.key", "a/x.keys",
        "a/id_rsa", "a/Credentials", "a/.git-credentials", ".ssh/config", ".ssh/deep/known", "b/.AWS/plain",
        "a/.kvist/x.md", "a/b/.KVIST/y.md", ".Kvist/z.md",
        ".kvist/.env", "node_modules/c.pem", "a/.venv/d.pem", ".git/e.key", ".ssh/node_modules/f",
        "ключи/секрет.pem", "a/weekly\nreport.txt", "a/line\nbreak.key", "ключи/заметка.txt", "plain.txt",
    ):
        _put(root, name)
    os.link(root / ".env", root / "innocent.txt")
    os.link(root / ".ssh" / "config", root / "a" / "alias")
    _put(tmp_path.parent, f"{tmp_path.name}-outside")
    os.link(tmp_path.parent / f"{tmp_path.name}-outside", root / "from-outside")
    os.symlink(root / "plain.txt", root / "ordinary-link")

    native = secret_paths._native_targets(root)

    assert native is not None
    assert native == secret_paths._walk_secret_targets(root)


@pytest.mark.parametrize("name", [".env", "id_rſa", ".env\n"])
def test_what_it_cannot_classify_exactly_is_left_to_python(tmp_path, name):
    root = tmp_path.resolve()
    _put(root, "real.txt")
    if name == ".env":
        os.symlink(root / "real.txt", root / name)
    else:
        _put(root, name)

    assert secret_paths._native_targets(root) is None


def test_a_program_inside_the_workspace_is_not_trusted(tmp_path, monkeypatch):
    planted = tmp_path / "kvist-session"
    planted.write_text('#!/bin/sh\necho \'{"files": [], "dirs": []}\'\n', encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.setenv("KVIST_SESSION_BIN", str(planted))

    assert secret_paths._native_targets(tmp_path.resolve()) is None
