# -*- coding: utf-8 -*-
"""Splits the whole suite between machines: ``KVIST_TEST_PART=2/3`` runs the second of three parts, file by file."""
from __future__ import annotations

import os
import zlib


def pytest_collection_modifyitems(config, items) -> None:
    chosen = os.environ.get("KVIST_TEST_PART")
    if not chosen:
        return
    part, parts = map(int, chosen.split("/"))
    mine, others = [], []
    for item in items:
        file = item.nodeid.split("::")[0]
        (mine if zlib.crc32(file.encode()) % parts == part - 1 else others).append(item)
    items[:] = mine
    config.hook.pytest_deselected(items=others)
