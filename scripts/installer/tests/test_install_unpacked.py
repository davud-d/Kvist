# -*- coding: utf-8 -*-
"""The unpacked build the installer from source puts beside kvist-core, which the terminal runs."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

install = importlib.import_module("install_cli")
install_app = importlib.import_module("install_app")

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows keeps the single file")


def build(folder: Path, version: str) -> Path:
    """A dist/ with the single file and the unpacked build of ``version``; returns the single file."""
    folder.mkdir(parents=True)
    single = folder / "kvist"
    single.write_text(version)
    unpacked = folder / install.UNPACKED_NAME
    (unpacked / "_internal").mkdir(parents=True)
    (unpacked / install.CORE_NAME).write_text(version)
    (unpacked / "_internal" / "data").write_text(version)
    return single


def test_the_unpacked_build_is_installed_and_launched(tmp_path):
    single = build(tmp_path / "dist", "one")
    lib, bin_dir = tmp_path / "lib", tmp_path / "bin"

    program = install.install_unpacked_build(lib, install.find_unpacked_build(single))
    wrapper = install.install(single, lib, bin_dir, program=program)

    assert program == lib / install.UNPACKED_LINK / install.CORE_NAME
    assert program.read_text() == "one" and (lib / install.UNPACKED_LINK / "_internal" / "data").read_text() == "one"
    assert str(program) in wrapper.read_text()
    assert (lib / install.CORE_NAME).read_text() == "one", "the single file stays for ssh and the other frontends"


def test_an_upgrade_keeps_the_running_version_and_drops_older_ones(tmp_path):
    lib = tmp_path / "lib"
    folders = []
    for version in ("one", "two", "three"):
        install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / version, version)))
        folders.append((lib / install.UNPACKED_LINK).resolve())

    assert (lib / install.UNPACKED_LINK / install.CORE_NAME).read_text() == "three"
    assert not folders[0].exists(), "two versions back is gone"
    assert folders[1].is_dir(), "the previous one may still be running"


def test_an_upgrade_keeps_an_older_build_a_kvist_still_runs_from(tmp_path):
    import fcntl

    lib = tmp_path / "lib"
    install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / "one", "one")))
    running = (lib / install.UNPACKED_LINK).resolve()
    with (running / install.CORE_NAME).open("rb") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_SH)  # what a running core holds, see kernel/__main__.py
        for version in ("two", "three"):
            install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / version, version)))
        assert (running / "_internal" / "data").read_text() == "one", "issue #5: its files stay"

    install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / "four", "four")))
    assert not running.exists(), "once it exits, the next install removes it"


def test_a_build_without_an_unpacked_folder_takes_the_link_away(tmp_path):
    lib, bin_dir = tmp_path / "lib", tmp_path / "bin"
    install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / "dist", "one")))
    plain = tmp_path / "plain"
    plain.write_text("two")

    program = install.install_unpacked_build(lib, install.find_unpacked_build(plain))
    wrapper = install.install(plain, lib, bin_dir, program=program)

    assert program is None and not (lib / install.UNPACKED_LINK).is_symlink()
    assert str(lib / install.CORE_NAME) in wrapper.read_text()


@pytest.mark.parametrize("pixel_first", [True, False])
def test_the_desktop_app_and_the_unpacked_build_share_a_library_folder(tmp_path, pixel_first):
    home = tmp_path / "home"
    layout = install_app.Layout("Linux", home, home / "share", home, home, home)
    lib = layout.data_home / "kvist"

    def put_pixel() -> None:
        layout.app_dir.mkdir(parents=True, exist_ok=True)
        layout.binary.write_text("pixel")

    if pixel_first:
        put_pixel()
    for version in ("one", "two", "three"):
        program = install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / version, version)))
        if not pixel_first and version == "one":
            put_pixel()

    assert program.read_text() == "three"
    assert layout.binary.read_text() == "pixel" and not layout.app_dir.is_symlink()


def test_a_folder_older_than_the_single_file_is_from_another_build(tmp_path):
    single = build(tmp_path / "dist", "one")
    later = single.stat().st_mtime + 60
    os.utime(single, (later, later))

    assert install.find_unpacked_build(single) is None
