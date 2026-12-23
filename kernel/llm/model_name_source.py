# -*- coding: utf-8 -*-
"""Model names from models.dev, the public catalog OpenCode takes its names from.

A provider can move an id to a new release without renaming it: ``deepseek-flash`` answered with
1017 one day and with 1214 the next. No rule over the id can say that, so a running Kvist asks
models.dev for its catalog once a day, in the background, and keeps the names of the providers it
knows in ``model-names.json`` beside the user config. ``model_names`` (and its native twin) reads
that small file from disk, so nothing the person waits for waits for the network.

The request is a plain GET of a public file and carries nothing of the person's. "Model names
online" in ``/settings-api`` turns it off, and so does what turns every background request off
(``auto_update: false``, ``KVIST_AUTO_UPDATE=0``). The kept file is then removed too: it would
only grow old, while the build's own names come with every update.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from kernel.lazy import lazy_import
from kernel.llm.catalog import CATALOG

httpx = lazy_import("httpx")

SOURCE_URL = "https://models.dev/api.json"
MAX_AGE_SECONDS = 24 * 3600
# The answer names some two thousand models of the providers Kvist knows. One with far fewer is a
# cut or reshaped file, and must not replace names that work.
_MIN_NAMES = 500
_MAX_NAME_LENGTH = 80

# Kvist's provider id -> the id models.dev has for the same service.
_PROVIDERS: dict[str, str] = CATALOG["model_names"]["models_dev"]
# Remarks of the catalog, not parts of a name.
_REMARK = re.compile(r"\s*\((?:latest|new)\)", re.IGNORECASE)

_log = logging.getLogger(__name__)
# One refresh per process; a rebuilt agent (new provider) must not start another.
_started = False


def _name(entry: object, model_id: str) -> str:
    """The name of one catalog entry, or "" when it has none worth showing."""
    raw = entry.get("name") if isinstance(entry, dict) else None
    if not isinstance(raw, str):
        return ""
    name = " ".join(_REMARK.sub("", raw).split())
    # The name is drawn in terminals: text from the network must not carry control characters there.
    if not name.isprintable() or len(name) > _MAX_NAME_LENGTH or name == model_id:
        return ""
    return name


def convert(source: dict[str, Any]) -> dict[str, dict[str, str]]:
    """``{Kvist provider: {model id: name}}`` of the catalog, for the providers Kvist knows."""
    providers: dict[str, dict[str, str]] = {}
    for provider, source_id in _PROVIDERS.items():
        entry = source.get(source_id)
        models = entry.get("models") if isinstance(entry, dict) else None
        if not isinstance(models, dict):
            continue
        names = {model_id: _name(model, model_id) for model_id, model in models.items()}
        providers[provider] = {model_id: name for model_id, name in names.items() if name}
    return providers


def _download(etag: str) -> tuple[dict[str, Any] | None, str]:
    """The catalog and its tag; no catalog when it is still the one ``etag`` names."""
    headers = {"If-None-Match": etag} if etag else {}
    response = httpx.get(SOURCE_URL, timeout=30, follow_redirects=True, headers=headers)
    if response.status_code == httpx.codes.NOT_MODIFIED:
        return None, etag
    response.raise_for_status()
    source = response.json()
    if not isinstance(source, dict):
        raise ValueError("the model catalog is not a JSON object")
    return source, response.headers.get("etag", "")


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def refresh() -> bool:
    """Fetch the catalog and keep its names when the kept ones are older than a day. True when kept."""
    from kernel.config import user_config
    from kernel.llm import model_names
    from kernel.session.durable_json import JsonStorageError, write_json_object

    try:
        path, boundary = user_config.beside_user_config(model_names.KEPT_FILENAME)
        if _age(path) < MAX_AGE_SECONDS:
            return False
        source, etag = _download(str(model_names.kept_document().get("etag") or ""))
        if source is None:
            os.utime(path)
            return False
        providers = convert(source)
        found = sum(len(names) for names in providers.values())
        if found < _MIN_NAMES:
            raise ValueError(f"only {found} model names in the answer")
        write_json_object(path, {"source": SOURCE_URL, "etag": etag, "providers": providers}, boundary=boundary,
                          backup_existing=False)
    except (httpx.HTTPError, ValueError, JsonStorageError, RuntimeError, OSError) as error:
        # No network is the ordinary case here: the names kept earlier, or the build's, stay in use.
        _log.debug("model names were not refreshed: %s", error)
        return False
    model_names.forget_kept()
    return True


def _forget() -> None:
    from kernel.config import user_config
    from kernel.llm import model_names

    try:
        user_config.beside_user_config(model_names.KEPT_FILENAME)[0].unlink(missing_ok=True)
    except (RuntimeError, OSError) as error:
        _log.debug("kept model names were not removed: %s", error)
    model_names.forget_kept()


def allowed() -> bool:
    from kernel.config.self_update import auto_update_enabled
    from kernel.llm.api_settings import load_api_settings

    return auto_update_enabled() and bool(load_api_settings()["online_model_names"])


def _refresh_or_forget() -> None:
    if allowed():
        refresh()
    else:
        _forget()


def start() -> None:
    """Refresh in a daemon thread, once per process: nothing the person waits for waits for it."""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_refresh_or_forget, name="kvist-model-names", daemon=True).start()
