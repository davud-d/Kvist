# -*- coding: utf-8 -*-
"""Which of a folder's ``.kvist`` files Kvist wrote itself, and so may be obeyed.

``.kvist/permissions.json`` (rules that run commands outside the sandbox and skip approvals),
``.kvist/schedules.json`` (turns the model starts on its own) and ``.kvist/memory/page.json`` (how the person wants
the work done, in their words) are the person's decisions. The model cannot write them, but a folder arrives with its own ``.kvist`` through ``git clone`` or a zip, and then they would be someone
else's decisions obeyed as the person's.

So every write Kvist makes to one of them records the SHA-256 of the file it produced in a trust store beside
``config.json`` (``trusted_files.json``, keyed by the folder's resolved path and the file's relative path). A file
whose hash is not there is not applied. ``/permissions trust`` shows such a file and records its hash.

The record is made under the file's own lock and before the new file replaces the old one, so another core
reading the folder never sees a file that is not yet recorded. The store has a lock of its own, always taken
second, so two cores each add their hash and neither drops the other's.

A file Kvist changes in place, the memory database, has no hash that holds. It carries a random mark
instead, written inside it and recorded here (``marks``, ``record_mark``; ``kernel.memory.store``).
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from kernel.config.user_config import config_sibling
from kernel.session.durable_json import (
    JsonStorageError,
    exclusive_storage_lock,
    read_backup_bytes,
    read_json_object,
    read_private_bytes,
    update_json_object,
)

SCHEDULES_RELATIVE_PATH = ".kvist/schedules.json"
# How the person works in this project (``kernel.memory.page``): lines read as their own words.
PAGE_RELATIVE_PATH = ".kvist/memory/page.json"
TRUST_STORE_FILENAME = "trusted_files.json"
# A file changes with every claimed schedule; the newest versions are the ones another core may still hold.
_KEPT_HASHES = 64

MISSING = "missing"
TRUSTED = "trusted"
UNTRUSTED = "untrusted"


class UntrustedFileError(ValueError):
    """The file holds something Kvist did not write; the message tells the person how to review it."""


@dataclass(frozen=True, slots=True)
class Inspection:
    status: str
    raw: bytes = b""


def untrusted_message(relative_path: str) -> str:
    return (
        f"{relative_path} in this folder holds content that Kvist did not write, so it is ignored. It may have come "
        "with a downloaded or cloned project, or be your own older file from before Kvist checked this. "
        "To read it and trust it, type /permissions trust. / "
        f"В этой папке {relative_path} содержит то, что Kvist не записывала, поэтому он игнорируется. Он мог прийти "
        "вместе со скачанным или клонированным проектом или быть вашим старым файлом, который появился до этой "
        "проверки. Прочитать его и довериться ему: /permissions trust."
    )


def inspect(workspace: Path, relative_path: str) -> Inspection:
    root = workspace.resolve()
    path = root / relative_path
    raw = read_private_bytes(path, boundary=root)
    if not raw:
        return Inspection(MISSING)
    if _digest(raw) in _recorded(root, relative_path):
        return Inspection(TRUSTED, raw)
    if _is_json_object(raw) or not _backup_is_ours(root, relative_path):
        return Inspection(UNTRUSTED, raw)
    # A damaged file whose recovery copy is one Kvist wrote: restore it, as storage does for any such file.
    read_json_object(path, boundary=root, empty_as_missing=True)
    restored = read_private_bytes(path, boundary=root) or b""
    if _digest(restored) in _recorded(root, relative_path):
        return Inspection(TRUSTED, restored)
    return Inspection(UNTRUSTED, raw)


def untrusted_note(workspace: Path, relative_path: str) -> str:
    """The warning for a file Kvist did not write; empty when the file is absent, ours, or cannot be read at all."""
    try:
        inspection = inspect(workspace, relative_path)
    except JsonStorageError:
        return ""
    return untrusted_message(relative_path) if inspection.status == UNTRUSTED else ""


def update_trusted_json(
    workspace: Path,
    relative_path: str,
    change: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """``update_json_object`` that refuses an untrusted file (adding to it would vouch for its content) and
    records the hash of what it writes."""
    root = workspace.resolve()
    key = str(root)

    def refuse_untrusted(raw: bytes | None) -> None:
        if not raw or _digest(raw) in _recorded(root, relative_path):
            return
        # Storage reads a damaged file from its recovery copy, so that copy has to be ours.
        if not _is_json_object(raw) and _backup_is_ours(root, relative_path):
            return
        raise UntrustedFileError(untrusted_message(relative_path))

    return update_json_object(
        root / relative_path,
        change,
        boundary=root,
        empty_as_missing=True,
        before_update=refuse_untrusted,
        before_replace=lambda encoded: _record(key, relative_path, _digest(encoded)),
    )


def trust(workspace: Path, relative_path: str) -> None:
    """Record the file as it is now; only a readable JSON object is trusted."""
    root = workspace.resolve()
    path = root / relative_path
    with exclusive_storage_lock(path, boundary=root):
        raw = read_private_bytes(path, boundary=root)
        if not raw:
            return
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(
                f"{relative_path} is not valid JSON, so it cannot be trusted; fix or delete it / "
                f"{relative_path} не является корректным JSON, довериться ему нельзя; исправьте или удалите файл"
            ) from error
        if not isinstance(document, dict):
            raise ValueError(
                f"{relative_path} must hold a JSON object / {relative_path} должен содержать JSON-объект"
            )
        _record(str(root), relative_path, _digest(raw))


def marks(workspace: Path, relative_path: str) -> list[str]:
    """The marks recorded for a file that is judged by what it carries, not by its hash."""
    return _recorded(workspace.resolve(), relative_path)


def record_mark(workspace: Path, relative_path: str, mark: str) -> None:
    _record(str(workspace.resolve()), relative_path, mark)


def _is_json_object(raw: bytes) -> bool:
    try:
        return isinstance(json.loads(raw.decode("utf-8")), dict)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False


def _backup_is_ours(root: Path, relative_path: str) -> bool:
    backup = read_backup_bytes(root / relative_path, boundary=root)
    return backup is not None and _digest(backup) in _recorded(root, relative_path)


def _digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _store() -> tuple[Path, Path]:
    return config_sibling(TRUST_STORE_FILENAME)


def _recorded(root: Path, relative_path: str) -> list[str]:
    path, boundary = _store()
    document = read_json_object(path, boundary=boundary, empty_as_missing=True)
    return _hashes_of(document, str(root), relative_path)


def _hashes_of(document: dict[str, Any], key: str, relative_path: str) -> list[str]:
    files = document.get("files")
    folder = files.get(key) if isinstance(files, dict) else None
    hashes = folder.get(relative_path) if isinstance(folder, dict) else None
    return [item for item in hashes if isinstance(item, str)] if isinstance(hashes, list) else []


def _record(key: str, relative_path: str, digest: str) -> None:
    # A schedule's timer rewrites an unchanged file every tick; a hash already kept needs no write.
    if digest in _recorded(Path(key), relative_path):
        return
    path, boundary = _store()

    def add(document: dict[str, Any]) -> dict[str, Any]:
        files = document.get("files") if isinstance(document.get("files"), dict) else {}
        folder = files.get(key) if isinstance(files.get(key), dict) else {}
        hashes = [item for item in _hashes_of(document, key, relative_path) if item != digest]
        folder = {**folder, relative_path: [*hashes, digest][-_KEPT_HASHES:]}
        return {"version": 1, "files": {**files, key: folder}}

    update_json_object(path, add, boundary=boundary, empty_as_missing=True)
