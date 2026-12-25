# -*- coding: utf-8 -*-
"""What Kvist Cloud is told of the sign-ins kept on the person's machine: which service, which country, nothing else.

The cloud's settings page shows it, also while the machine sleeps; its runner reads this file (cloud/runner,
``connections.py``). Outside the cloud nobody asks, and nothing is written.
"""
from __future__ import annotations

import json
import os

from kernel.plugins.paths import plugins_root
from kernel.plugins.service_browser import private_json


def in_cloud() -> bool:
    return os.environ.get("KVIST_CLOUD_WORKSPACE") == "1"


def note_connection(service: str, country: str | None) -> None:
    """``service`` is signed in to, in ``country`` ("" when it has none); None: it is no longer."""
    if not in_cloud():
        return
    path = plugins_root() / "data" / "connected.json"
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    connected = kept if isinstance(kept, dict) else {}
    if connected.get(service) == country:
        return
    connected.pop(service, None)
    if country is not None:
        connected[service] = country
    private_json(path, connected)
