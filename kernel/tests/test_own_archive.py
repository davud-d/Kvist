# -*- coding: utf-8 -*-
"""A frozen core keeps importing its own modules after an update replaced its file."""
from __future__ import annotations

import os
import sys
import types

import pytest

from kernel import own_archive

_READER = """
def extract(filename, offset, length):
    with open(filename, "rb") as fp:
        fp.seek(offset)
        return fp.read(length)
"""


@pytest.fixture
def reader(tmp_path, monkeypatch):
    """PyInstaller's way of reading a module: the program is opened by its path every time."""
    program = tmp_path / "kvist-core"
    program.write_bytes(b"header" + b"old module")
    module = types.ModuleType("pyimod01_archive")
    exec(_READER, module.__dict__)
    importers = types.SimpleNamespace(pyz_archive=types.SimpleNamespace(_filename=str(program)))
    monkeypatch.setitem(sys.modules, "pyimod01_archive", module)
    monkeypatch.setitem(sys.modules, "pyimod02_importers", importers)
    return module, program


def test_modules_are_read_from_the_build_that_started(reader, monkeypatch):
    module, program = reader
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    own_archive.hold()
    # As self_update._put_in_place does on Windows: the old file is renamed away, not overwritten.
    os.replace(program, program.with_name("kvist-core.old"))
    program.write_bytes(b"new")
    assert module.extract(str(program), 6, 10) == b"old module"
    assert module.extract(str(program), 0, 6) == b"header"


def test_other_files_are_opened_as_before(reader, monkeypatch, tmp_path):
    module, _program = reader
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    own_archive.hold()
    other = tmp_path / "other"
    other.write_bytes(b"other")
    assert module.extract(str(other), 0, 5) == b"other"


def test_a_source_checkout_is_left_alone(reader, monkeypatch):
    module, _program = reader
    monkeypatch.delattr(sys, "frozen", raising=False)
    own_archive.hold()
    assert not hasattr(module, "open")
