# -*- coding: utf-8 -*-
"""kvist-session's find_files walk finds what Python's walk finds, and Python walks when it fails."""
from __future__ import annotations

import os

import pytest

from kernel.sandbox.executor import SafeExecutor
from kernel.session.native import bundled_session_binary

pytestmark = pytest.mark.skipif(
    os.name == "nt" or bundled_session_binary() is None, reason="kvist-session is not built"
)
# Taken at import: the suite's fixture switches the native walk off for every other test.
_NATIVE = SafeExecutor._native_find_files

FILES = (
    "a.py", "b.txt", "src/main.rs", "src/lib.rs", "src/deep/x.py", "src/deep/(y)+.py", "docs/a.txt",
    "ключи/файл.py", ".hidden/c.py", "node_modules/skip.py", "[!a]b.txt", "ab.txt",
)


def _executor(root):
    executor = SafeExecutor(root)
    return executor


def _tree(tmp_path):
    root = tmp_path.resolve()
    for name in FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    os.symlink(root / "a.py", root / "link.py")
    os.symlink(root / "missing.py", root / "dangling.py")
    os.symlink(root / "src", root / "srclink.py")
    return root


def _find(executor, pattern, native):
    SafeExecutor._native_find_files = _NATIVE if native else (lambda self, base_dir, patterns: None)
    try:
        return executor._find_files(pattern).data
    finally:
        SafeExecutor._native_find_files = _NATIVE


@pytest.fixture(autouse=True)
def _restore():
    yield
    SafeExecutor._native_find_files = _NATIVE


@pytest.mark.parametrize("pattern", ["**/*.py", "*", "src/*.rs", "[!a]*.txt", "*.TXT", "?.py", "src/**/x.py", "*(y)+*", "[a-b]?.txt", "a[b"])
def test_native_and_python_find_the_same_files(tmp_path, pattern):
    executor = _executor(_tree(tmp_path))
    native = _find(executor, pattern, True)
    python = _find(executor, pattern, False)
    assert native["skips_gitignored_files"] is True and python["skips_gitignored_files"] is False
    assert sorted(native["matches"]) == sorted(python["matches"])
    assert native["truncated"] == python["truncated"]


def test_both_truncate_alike(tmp_path):
    executor = _executor(_tree(tmp_path))
    executor.max_find_results = 3
    native = _find(executor, "*", True)
    python = _find(executor, "*", False)
    assert native["truncated"] is python["truncated"] is True
    assert len(native["matches"]) == len(python["matches"]) == 3


def test_a_gitignored_folder_is_skipped(tmp_path):
    root = _tree(tmp_path)
    (root / ".git").mkdir()
    (root / ".gitignore").write_text("docs/\n", encoding="utf-8")
    data = _find(_executor(root), "*.txt", True)
    assert data["skips_gitignored_files"] is True
    assert "docs/a.txt" not in data["matches"] and "b.txt" in data["matches"]


def test_a_failing_program_leaves_the_walk_to_python(tmp_path, monkeypatch):
    root = _tree(tmp_path)
    fake = tmp_path.parent / (tmp_path.name + "-bin")
    fake.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("KVIST_SESSION_BIN", str(fake))
    data = _find(_executor(root), "*.txt", True)
    assert data["skips_gitignored_files"] is False
    assert "docs/a.txt" in data["matches"]
