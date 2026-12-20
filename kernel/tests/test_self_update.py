# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import sys

import pytest

from kernel.config import self_update


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def core(tmp_path):
    path = tmp_path / "kvist-core"
    path.write_bytes(b"old")
    return path


def _serve(monkeypatch, payload: bytes, runs: bool = True):
    def download(asset, target):
        target.write_bytes(payload)

    monkeypatch.setattr(self_update, "_download", download)
    monkeypatch.setattr(self_update, "_runs", lambda binary: runs)


def test_same_digest_changes_nothing(core, monkeypatch):
    _serve(monkeypatch, b"new")
    assert self_update.update_core(core, "a", {"a": _digest(b"old")}) is False
    assert core.read_bytes() == b"old"


def test_new_digest_replaces_the_file(core, monkeypatch):
    _serve(monkeypatch, b"new")
    assert self_update.update_core(core, "a", {"a": _digest(b"new")}) is True
    assert core.read_bytes() == b"new"
    assert not list(core.parent.glob(".*update"))


def test_digest_mismatch_keeps_old_binary(core, monkeypatch):
    _serve(monkeypatch, b"tampered")
    with pytest.raises(self_update.UpdateError):
        self_update.update_core(core, "a", {"a": _digest(b"new")})
    assert core.read_bytes() == b"old"
    assert not list(core.parent.glob(".*update"))


def test_build_that_does_not_start_is_not_installed(core, monkeypatch):
    _serve(monkeypatch, b"new", runs=False)
    with pytest.raises(self_update.UpdateError):
        self_update.update_core(core, "a", {"a": _digest(b"new")})
    assert core.read_bytes() == b"old"


def test_missing_asset_is_ignored(core):
    assert self_update.update_core(core, "a", {}) is False


def test_source_checkout_is_never_updatable(monkeypatch):
    # Tests run from source (any branch): there is nothing to replace.
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert self_update.installed_core() is None


def test_only_the_installers_binary_name_is_updatable(tmp_path, monkeypatch):
    other = tmp_path / "kvist"
    other.write_bytes(b"x")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(other))
    assert self_update.installed_core() is None


def test_switches(monkeypatch, tmp_path):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv(self_update.DISABLE_ENV, raising=False)
    assert self_update.auto_update_enabled() is True
    (tmp_path / "config.json").write_text('{"auto_update": false}', encoding="utf-8")
    assert self_update.auto_update_enabled() is False
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv(self_update.DISABLE_ENV, "0")
    assert self_update.auto_update_enabled() is False


def test_fetch_keeps_only_sha256_digests(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"assets": [{"name": "a", "digest": "sha256:abc"}, {"name": "b"}, {"name": "c", "digest": "md5:1"}]}

    monkeypatch.setattr(self_update.httpx, "get", lambda *a, **k: Response())
    assert self_update.fetch_release_digests() == {"a": "abc"}


def test_update_available_compares_digests_without_touching_the_file(core):
    assert self_update.update_available(core, "a", {"a": _digest(b"new")}) is True
    assert self_update.update_available(core, "a", {"a": _digest(b"old")}) is False
    assert self_update.update_available(core, "a", {}) is False
    assert core.read_bytes() == b"old"


@pytest.fixture
def one_pass(monkeypatch):
    """The background loop with nothing to wait for; it ends by itself once it has spoken."""
    told = []
    monkeypatch.setattr(self_update, "_listeners", (told.append, told.append))
    monkeypatch.setattr(self_update, "_last_check", lambda: 0.0)
    monkeypatch.setattr(self_update, "_remember_check", lambda: None)
    monkeypatch.setattr(self_update, "_russian", lambda: False)
    monkeypatch.setattr(self_update.restart, "in_process", True)
    return told


def test_background_update_installs_and_says_how_to_get_onto_it(core, monkeypatch, one_pass):
    _serve(monkeypatch, b"new")
    monkeypatch.setattr(self_update.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(self_update, "fetch_release_digests", lambda: {"a": _digest(b"new")})

    self_update._loop(core, "a")

    assert core.read_bytes() == b"new"
    assert one_pass == [self_update.installed_notice(False)]
    assert "/restart" in one_pass[0]


def test_a_kvist_that_another_one_updated_says_so_without_downloading(core, monkeypatch, one_pass):
    monkeypatch.setattr(self_update, "_last_check", lambda: self_update.time.time())

    def another_kvist_installs(seconds):
        replacement = core.with_name("replacement")
        replacement.write_bytes(b"new")
        replacement.replace(core)

    def forbidden(*args, **kwargs):
        raise AssertionError("the release was checked within the hour: no request is due")

    monkeypatch.setattr(self_update.time, "sleep", another_kvist_installs)
    monkeypatch.setattr(self_update, "fetch_release_digests", forbidden)

    self_update._loop(core, "a")

    assert one_pass == [self_update.installed_notice(False)]


def test_a_failed_background_update_is_a_debug_line_and_the_loop_goes_on(core, monkeypatch, one_pass):
    _serve(monkeypatch, b"tampered")
    passes = []

    def sleep(seconds):
        passes.append(seconds)
        if len(passes) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(self_update.time, "sleep", sleep)
    monkeypatch.setattr(self_update, "fetch_release_digests", lambda: {"a": _digest(b"new")})

    with pytest.raises(KeyboardInterrupt):
        self_update._loop(core, "a")

    assert core.read_bytes() == b"old"
    assert len(one_pass) == 1 and "SHA-256" in one_pass[0], "one check, then the six-hour gap"


def test_two_cores_updating_at_once_download_to_files_of_their_own(core, monkeypatch):
    seen = []
    monkeypatch.setattr(self_update, "_download", lambda asset, target: (seen.append(target.name), target.write_bytes(b"new")))
    monkeypatch.setattr(self_update, "_runs", lambda binary: True)

    self_update.update_core(core, "a", {"a": _digest(b"new")})

    assert seen == [f".kvist-core.{self_update.os.getpid()}.update"]


def test_run_update_installs_and_asks_for_a_restart(core, monkeypatch):
    _serve(monkeypatch, b"new")
    monkeypatch.setattr(self_update, "installed_core", lambda: core)
    monkeypatch.setattr(self_update, "release_asset_name", lambda: "a")
    monkeypatch.setattr(self_update, "fetch_release_digests", lambda: {"a": _digest(b"new")})

    ok, text = self_update.run_update(False)

    assert ok and text == self_update.installed_notice(False)
    assert core.read_bytes() == b"new"
    assert self_update.run_update(True) == (True, "Уже последняя версия.")


def test_run_update_reports_a_failed_download_and_keeps_the_binary(core, monkeypatch):
    _serve(monkeypatch, b"tampered")
    monkeypatch.setattr(self_update, "installed_core", lambda: core)
    monkeypatch.setattr(self_update, "release_asset_name", lambda: "a")
    monkeypatch.setattr(self_update, "fetch_release_digests", lambda: {"a": _digest(b"new")})

    ok, text = self_update.run_update(False)

    assert not ok and "SHA-256" in text
    assert core.read_bytes() == b"old"


def test_run_update_refuses_a_source_checkout(monkeypatch):
    monkeypatch.setattr(self_update, "installed_core", lambda: None)
    ok, text = self_update.run_update(False)
    assert not ok and "git" in text
