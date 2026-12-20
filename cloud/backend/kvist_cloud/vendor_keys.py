# -*- coding: utf-8 -*-
"""The vendors' API keys behind the built-in models, as the operator pasted them in the admin panel.

Owner: the ADMIN-KEYS stream replaces this placeholder (encrypted storage, admin API and page, key check).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .config import Settings


def key_for(db: Session, vault, settings: Settings, vendor: str) -> str:
    """The key to call ``vendor`` with; "" = that vendor's models are not served."""
    # Target: the key saved in the admin panel (decrypted with ``vault``), else the server's env setting.
    return {"anthropic": settings.anthropic_api_key, "deepseek": settings.deepseek_api_key}.get(vendor, "")
