# -*- coding: utf-8 -*-
"""The installer's log: a fixed name in the shared temporary folder, so whatever already lies there is checked."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "installer"))

import _common  # noqa: E402

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="owners and modes are POSIX")


@pytest.fixture(autouse=True)
def no_log_yet(monkeypatch):
    monkeypatch.setattr(_common, "_log_file", None)
    monkeypatch.setattr(_common, "_log_path", None)


def test_a_log_left_readable_is_made_private(tmp_path):
    path = tmp_path / "kvist-install.log"
    path.write_text("the last run\n", encoding="utf-8")
    path.chmod(0o644)

    _common.open_log(path).close()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("planted", ["another user's file", "a link", "a pipe"])
def test_an_unusable_log_is_left_alone_and_the_install_goes_on(tmp_path, monkeypatch, capsys, planted):
    path = tmp_path / "kvist-install.log"
    target = tmp_path / "theirs"
    target.write_text("keep me\n", encoding="utf-8")
    if planted == "a link":
        path.symlink_to(target)
    elif planted == "a pipe":
        os.mkfifo(path)
    else:
        path = target
        other = os.geteuid() + 1
        monkeypatch.setattr(_common.os, "geteuid", lambda: other)

    _common.begin_quiet_mode(path)

    assert _common._log_file is None and _common._log_path is None
    assert target.read_text(encoding="utf-8") == "keep me\n"
    assert "full output" in capsys.readouterr().err
