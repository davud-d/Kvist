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

    assert program == lib / "app" / install.CORE_NAME
    assert program.read_text() == "one" and (lib / "app" / "_internal" / "data").read_text() == "one"
    assert str(program) in wrapper.read_text()
    assert (lib / install.CORE_NAME).read_text() == "one", "the single file stays for ssh and the other frontends"


def test_an_upgrade_keeps_the_running_version_and_drops_older_ones(tmp_path):
    lib = tmp_path / "lib"
    folders = []
    for version in ("one", "two", "three"):
        install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / version, version)))
        folders.append((lib / "app").resolve())

    assert (lib / "app" / install.CORE_NAME).read_text() == "three"
    assert not folders[0].exists(), "two versions back is gone"
    assert folders[1].is_dir(), "the previous one may still be running"


def test_a_build_without_an_unpacked_folder_takes_the_link_away(tmp_path):
    lib, bin_dir = tmp_path / "lib", tmp_path / "bin"
    install.install_unpacked_build(lib, install.find_unpacked_build(build(tmp_path / "dist", "one")))
    plain = tmp_path / "plain"
    plain.write_text("two")

    program = install.install_unpacked_build(lib, install.find_unpacked_build(plain))
    wrapper = install.install(plain, lib, bin_dir, program=program)

    assert program is None and not (lib / "app").is_symlink()
    assert str(lib / install.CORE_NAME) in wrapper.read_text()


def test_a_folder_older_than_the_single_file_is_from_another_build(tmp_path):
    single = build(tmp_path / "dist", "one")
    later = single.stat().st_mtime + 60
    os.utime(single, (later, later))

    assert install.find_unpacked_build(single) is None
