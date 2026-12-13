# -*- coding: utf-8 -*-
"""Ship the same input menu in clients with separate static roots."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "frontends/web-local/kvist_web/client/utils/mentions.js"
CLIENTS = ("cloud/workspace/js", "cloud/mobile/js", "frontends/gui/tauri/ui/js",
           "frontends/gui/electron-legacy/renderer")

if __name__ == "__main__":
    for client in CLIENTS:
        (ROOT / client / "mentions.js").write_bytes(SOURCE.read_bytes())
