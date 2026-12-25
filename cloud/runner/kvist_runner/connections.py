# -*- coding: utf-8 -*-
"""The sites the person has signed in to on this machine (Yandex Eda, Wildberries), and forgetting one.

Kvist keeps ``plugins/data/connected.json`` (service id -> country code or "") beside each sign-in's own folder. Only
that file is read, for the cloud's settings page; what is inside the folders is never read or logged.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

from .config import RunnerConfig

log = logging.getLogger("kvist_runner.connections")

# Each service's own folder under plugins/data: the sign-in lives there.
FOLDERS = {"eda": ("food",), "wb": ("marketplace", "wb")}
COUNTRY = re.compile(r"[a-z]{0,2}")
MAX_FILE_BYTES = 64 * 1024


def _data_dir(config: RunnerConfig) -> Path:
    home = config.kvist_env.get("KVIST_CONFIG_DIR") or config.home_dir / ".kvist"
    return Path(home) / "plugins" / "data"


def _inside(data: Path, path: Path) -> bool:
    """Whether ``path`` is still under ``data`` once every link on the way is followed."""
    return path.resolve().is_relative_to(data.resolve())


def _kept(data: Path) -> dict:
    path = data / "connected.json"
    try:
        # A pipe in its place would hold the runner for ever, a link could lead anywhere.
        if not path.is_file() or not _inside(data, path):
            return {}
        with path.open("rb") as file:
            kept = json.loads(file.read(MAX_FILE_BYTES))
    except (OSError, ValueError, RecursionError) as error:
        log.warning("connected.json was not read: %s", type(error).__name__)
        return {}
    return kept if isinstance(kept, dict) else {}


def read(config: RunnerConfig) -> list[dict]:
    kept = _kept(_data_dir(config))
    found = [(service, kept[service]) for service in FOLDERS if service in kept]
    return [{"service": service, "country": country if isinstance(country, str) and COUNTRY.fullmatch(country) else ""}
            for service, country in found]


def forget(config: RunnerConfig, service: str) -> None:
    """Deletes the service's sign-in, then its line. A folder that could not be deleted keeps its line: it is
    still signed in."""
    if service not in FOLDERS:
        return
    data = _data_dir(config)
    folder = data.joinpath(*FOLDERS[service])
    try:
        if not _inside(data, folder.parent):
            log.warning("the folder of %s leads out of Kvist's data, not touched", service)
            return
        if folder.is_symlink():
            folder.unlink()  # the link itself; what it points to is not ours to delete
        elif folder.exists():
            shutil.rmtree(folder)
        _drop_line(data, service)
    except OSError as error:
        log.warning("%s was not forgotten: %s", service, type(error).__name__)


def _drop_line(data: Path, service: str) -> None:
    kept = _kept(data)
    if service not in kept:
        return
    del kept[service]
    handle, fresh = tempfile.mkstemp(dir=data, prefix=".connected-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(kept, file)
        os.replace(fresh, data / "connected.json")
    finally:
        Path(fresh).unlink(missing_ok=True)
