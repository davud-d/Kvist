# -*- coding: utf-8 -*-
"""Keep the modules of a frozen core readable after an update replaced its file.

PyInstaller opens the program by its path again for every module imported later on and reads at the
offsets of the build that is running. Once an update (``kernel/config/self_update.py``) put another
build under that path, each import not made yet failed with "Error -5 while decompressing data", and the
session ended in "too many consecutive errors". The file is mapped here at the start instead: the mapping
stays with the build this process started from, whatever happens to the path.
"""
from __future__ import annotations

import builtins
import mmap
import os
import sys
from typing import Any


class _MappedFile:
    """The part of a file object PyInstaller's reader uses; one per read, so threads do not share a position."""

    def __init__(self, data: mmap.mmap) -> None:
        self._data = data
        self._position = 0

    def __enter__(self) -> _MappedFile:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def seek(self, offset: int) -> int:
        self._position = offset
        return offset

    def read(self, size: int) -> bytes:
        chunk = self._data[self._position : self._position + size]
        self._position += len(chunk)
        return chunk


def _open_shared(path: str) -> int:
    """A read-only descriptor that does not stop the file from being renamed or replaced."""
    if sys.platform != "win32":
        return os.open(path, os.O_RDONLY)
    import _winapi
    import msvcrt

    # open() on Windows does not share deletion, and an update could no longer rename the program away.
    share_read_write_delete = 0x1 | 0x2 | 0x4
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, share_read_write_delete, 0, _winapi.OPEN_EXISTING, 0, 0)
    return msvcrt.open_osfhandle(handle, os.O_RDONLY)


def _map_file(path: str) -> mmap.mmap:
    descriptor = _open_shared(path)
    try:
        return mmap.mmap(descriptor, 0, access=mmap.ACCESS_READ)
    finally:
        os.close(descriptor)


def hold() -> None:
    """Make later imports read the build this process started from. Does nothing outside a frozen build."""
    if not getattr(sys, "frozen", False):
        return
    reader_module: Any = sys.modules["pyimod01_archive"]
    path = sys.modules["pyimod02_importers"].pyz_archive._filename
    data = _map_file(path)

    def open_archive(name: str, mode: str = "r") -> Any:
        return _MappedFile(data) if name == path else builtins.open(name, mode)

    # The reader calls the builtin open(); a module global of that name takes its place there only.
    reader_module.open = open_archive
