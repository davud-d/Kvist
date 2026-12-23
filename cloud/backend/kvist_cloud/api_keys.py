# -*- coding: utf-8 -*-
"""Personal API keys (kvk_...) for using the cloud's models from the person's own tools.

Only the sha256 of a key is stored; the key itself is shown once, in the answer that creates it. Cross-site requests
are stopped by the app-wide X-Kvist-Client check on every non-safe /api/ call (main.py).
"""
from __future__ import annotations

import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import current_user
from .db import get_db, lock_account, releases_lock, utcnow
from .errors import ApiError, not_found
from .llm_auth import KEY_PREFIX, account_allows_sdk, key_hash
from .models import ApiKey, User
from .validation import InputModel, RowId

router = APIRouter()

MAX_ACTIVE_KEYS = 5
SHOWN_PREFIX = 12


class NewKey(InputModel):
    name: str = Field(min_length=1, max_length=60)


def _view(key: ApiKey, now: datetime) -> dict[str, object]:
    frozen = key.frozen_until is not None and key.frozen_until > now
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "created_at": key.created_at,
        "last_used_at": key.last_used_at,
        "revoked": key.revoked_at is not None,
        "frozen": frozen,
        "frozen_reason": key.frozen_reason if frozen else "",
    }


@router.get("/api/sdk-keys")
def list_keys(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    base = request.app.state.settings.public_url
    keys = db.scalars(select(ApiKey).where(ApiKey.user_id == user.id, ApiKey.machine_id.is_(None))
                      .order_by(ApiKey.id.desc())).all()
    now = utcnow()
    return {
        "keys": [_view(key, now) for key in keys],
        "base_urls": {"anthropic": f"{base}/gateway/llm/anthropic", "openai": f"{base}/gateway/llm/openai"},
        "plan_allows_sdk": account_allows_sdk(db, user.id),
        "max_active_keys": MAX_ACTIVE_KEYS,
    }


@router.post("/api/sdk-keys")
@releases_lock
def create_key(payload: NewKey, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    lock_account(db, user.id)
    if not account_allows_sdk(db, user.id):
        raise ApiError(403, "sdk_not_on_plan", "API keys come with the paid plans (Start, Pro and Max).")
    active = db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.user_id == user.id,
                                                                      ApiKey.machine_id.is_(None),
                                                                      ApiKey.revoked_at.is_(None)))
    if active >= MAX_ACTIVE_KEYS:
        raise ApiError(409, "too_many_keys", f"You already have {MAX_ACTIVE_KEYS} active keys. Revoke one first.")
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    key = ApiKey(user_id=user.id, name=payload.name.strip(), prefix=raw[:SHOWN_PREFIX], key_hash=key_hash(raw))
    db.add(key)
    db.commit()
    return {**_view(key, utcnow()), "key": raw}


@router.delete("/api/sdk-keys/{key_id}")
def revoke_key(key_id: RowId, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, object]:
    key = db.get(ApiKey, key_id)
    # A machine's key is the service's to manage, not the person's to revoke here.
    if key is None or key.user_id != user.id or key.machine_id is not None:
        raise not_found("key")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.commit()
    return _view(key, utcnow())
