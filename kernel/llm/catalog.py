# -*- coding: utf-8 -*-
"""The provider, model, reasoning-effort and API-setting tables, read from ``catalog.json``.

The tables are data, not Python: ``kernel/session-rs`` builds the same file into the
native program that answers ``--config-op`` without starting the core, so the two
read one source and cannot drift apart. Kept free of imports beyond the standard
library: ``provider_registry`` (which Kvist Cloud reads without the SDK) loads it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).with_name("catalog.json")

CATALOG: dict[str, Any] = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
