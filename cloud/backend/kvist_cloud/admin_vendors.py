# -*- coding: utf-8 -*-
"""The admin panel's "Model vendors": paste, replace, delete and check the API keys the built-in models call with.

A key goes in and never comes out: the answers carry a four-character tail at most, the check result is a short
fixed phrase, and nothing here logs more than the vendor's id.
"""
from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import llm_openrouter, llm_routes, vendor_keys
from .auth import admin_user, app_http_client
from .db import get_db, utcnow
from .errors import ApiError
from .models import AdminAction, User, VendorKey
from .validation import InputModel

router = APIRouter()
log = logging.getLogger("kvist_cloud.admin_vendors")
MIN_KEY = 8
MAX_KEY = 500
ANTHROPIC_VERSION = "2023-06-01"


class KeyIn(InputModel):
    vendor: str = Field(max_length=40)
    key: str = Field(max_length=MAX_KEY + 100)


class KeysIn(InputModel):
    # "" leaves a vendor as it is, null deletes its key.
    keys: dict[str, str | None] = Field(max_length=64)


class VendorIn(InputModel):
    vendor: str = Field(max_length=40)


def _bad(message: str) -> ApiError:
    return ApiError(400, "bad_request", message)


def _known(vendor: str) -> str:
    if vendor not in vendor_keys.vendor_ids():
        raise _bad("Unknown vendor. / Неизвестный вендор.")
    return vendor


def _clean(key: str) -> str:
    """A pasted key: surrounding whitespace is dropped (a paste brings a newline), anything odd inside is refused."""
    key = key.strip()
    if not MIN_KEY <= len(key) <= MAX_KEY or not key.isascii() or not key.isprintable() or " " in key:
        raise _bad("That does not look like an API key. / Это не похоже на API-ключ.")
    return key


def _record(db: Session, admin: User, vendor: str, op: str) -> None:
    # The action table is about people; a vendor change is filed under the admin who made it. No key goes in.
    db.add(AdminAction(admin_id=admin.id, user_id=admin.id, action="vendor_key", detail={"vendor": vendor, "op": op}))


def _store(db: Session, request: Request, admin: User, vendor: str, key: str) -> None:
    row = db.scalar(select(VendorKey).where(VendorKey.vendor == vendor))
    sealed = request.app.state.vault.encrypt(key)
    if row is None:
        row = VendorKey(vendor=vendor, key_enc=sealed)
        db.add(row)
    row.key_enc = sealed
    row.updated_at = utcnow()
    row.updated_by = admin.id
    row.last_check_at, row.last_check_ok, row.last_check_message = None, None, ""
    llm_routes.wake(vendor)
    if vendor == vendor_keys.OPENROUTER:
        llm_openrouter.ask()
    _record(db, admin, vendor, "set")


def _delete(db: Session, admin: User, vendor: str) -> None:
    row = db.scalar(select(VendorKey).where(VendorKey.vendor == vendor))
    if row is None:
        return
    db.delete(row)
    _record(db, admin, vendor, "delete")


def _view(db: Session, request: Request) -> list[dict[str, object]]:
    settings, vault = request.app.state.settings, request.app.state.vault
    rows = {row.vendor: row for row in db.scalars(select(VendorKey))}
    out = []
    for vendor in vendor_keys.vendor_ids():
        panel = vendor_keys.saved_key(db, vault, vendor) if vendor in rows else ""
        env = vendor_keys.env_key(settings, vendor)
        row = rows.get(vendor)
        checked = row is not None and row.last_check_at is not None
        out.append({
            "vendor": vendor,
            "name": vendor_keys.vendor_name(vendor),
            "has_key": bool(panel or env),
            "source": "panel" if panel else "env" if env else "none",
            "tail": vendor_keys.tail(panel or env),
            "checked_at": row.last_check_at.isoformat() if checked else None,
            "check_ok": row.last_check_ok if checked else None,
            "check_message": row.last_check_message if checked else "",
        })
    return out


def _answer(db: Session, request: Request) -> dict[str, object]:
    state = request.app.state.openrouter
    return {"vendors": _view(db, request),
            # What OpenRouter's list brought, and the models whose price looks odd and waits three days.
            "openrouter": {"models": len(state.models), "waiting": sorted(state.waiting)}}


@router.get("/api/admin/vendors")
def list_vendors(request: Request, _admin: User = Depends(admin_user),
                 db: Session = Depends(get_db)) -> dict[str, object]:
    return _answer(db, request)


@router.put("/api/admin/vendors")
def save_one(payload: KeyIn, request: Request, admin: User = Depends(admin_user),
             db: Session = Depends(get_db)) -> dict[str, object]:
    _store(db, request, admin, _known(payload.vendor), _clean(payload.key))
    db.commit()
    return _answer(db, request)


@router.put("/api/admin/vendors/all")
def save_many(payload: KeysIn, request: Request, admin: User = Depends(admin_user),
              db: Session = Depends(get_db)) -> dict[str, object]:
    """Everything is checked before anything is written, and one commit makes it all or nothing."""
    plan: list[tuple[str, str | None]] = []
    for vendor, key in payload.keys.items():
        _known(vendor)
        if key is None or key.strip():
            plan.append((vendor, None if key is None else _clean(key)))
    for vendor, key in plan:
        if key is None:
            _delete(db, admin, vendor)
        else:
            _store(db, request, admin, vendor, key)
    db.commit()
    return _answer(db, request)


@router.delete("/api/admin/vendors/{vendor}")
def delete_one(vendor: str, request: Request, admin: User = Depends(admin_user),
               db: Session = Depends(get_db)) -> dict[str, object]:
    _delete(db, admin, _known(vendor))
    db.commit()
    return _answer(db, request)


def _probe_request(vendor: str, key: str) -> tuple[str, dict[str, str]]:
    point = vendor_keys.endpoint(vendor)
    if point is None:
        raise _bad("No address to check this vendor against. / Нет адреса для проверки этого вендора.")
    base = point.base_url.rstrip("/")
    if vendor == vendor_keys.OPENROUTER:
        # Its list of models is public and would accept any key.
        return f"{base}/key", {"Authorization": f"Bearer {key}"}
    if point.wire == "anthropic":
        return f"{base}/v1/models", {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    return f"{base}/models", {"Authorization": f"Bearer {key}"}


def _verdict(status: int) -> tuple[bool, str]:
    if 200 <= status < 300:
        return True, "key accepted"
    if status in (401, 403):
        return False, f"key rejected (HTTP {status})"
    if status == 429:
        return False, "rate limited (HTTP 429)"
    return False, f"vendor answered HTTP {status}"


@router.post("/api/admin/vendors/check")
async def check(payload: VendorIn, request: Request, _admin: User = Depends(admin_user),
                db: Session = Depends(get_db)) -> dict[str, object]:
    vendor = _known(payload.vendor)
    key = vendor_keys.key_for(db, request.app.state.vault, request.app.state.settings, vendor)
    if not key:
        raise _bad("There is no key for this vendor yet. / Для этого вендора ещё нет ключа.")
    url, headers = _probe_request(vendor, key)
    try:
        async with app_http_client(request.app) as client:
            answer = await client.get(url, headers=headers)
        ok, message = _verdict(answer.status_code)
    except httpx.HTTPError as error:
        # Only the exception's class: its text can carry the request, and the request carries the key.
        log.warning("vendor %s check failed: %s", vendor, type(error).__name__)
        ok, message = False, "no answer from the vendor"
    row = db.scalar(select(VendorKey).where(VendorKey.vendor == vendor))
    if row is not None:
        row.last_check_at, row.last_check_ok, row.last_check_message = utcnow(), ok, message
        db.commit()
    return {"vendor": vendor, "ok": ok, "message": message}
