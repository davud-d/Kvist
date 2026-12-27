# -*- coding: utf-8 -*-
"""Funnel steps in their own table, and the admin's view of conversion between them.

First-party only: no third-party tracker, no analytics script. Before sign-in a person is a random
id in the kc_visitor cookie; the github_login step carries both ids, which joins the two.
"""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import ledger
from .auth import admin_user, current_user
from .db import get_db, lock_account, releases_lock, utcnow
from .errors import ApiError, not_found
from .models import Dispute, FunnelEvent, User
from .validation import InputModel, RowId

STEPS = (
    "pricing_view",
    "signed_in",
    "terms_accepted",
    "trial_started",
    "starter_used",
    "first_task_started",
    "first_task_done",
    "key_valid",
    "paywall_shown",
    "checkout_open",
    "paid",
    "resumed_after_pay",
)
# The step an older caller still writes, and the one it is now: the sign-in hook says "github_login" for every
# sign-in, and the detail (which way) is worked out here from the account.
LEGACY = {"github_login": "signed_in"}
# The page may report these two: it alone knows when the sheet opened and which starter line was used. Every other
# step is written by the server from what it did, so the page cannot paint a conversion.
PAGE_STEPS = ("paywall_shown", "starter_used")
DETAIL_MAX = 40
PAYWALL_REASONS = ("trial_out", "hours_out", "trial_days")
OCCUPATIONS = ("accounting", "clinic", "shop", "study", "business", "home")
# A person's page reports a handful of events a day; more is a script filling the table.
PAGE_STEPS_PER_DAY = 200
VISITOR_COOKIE = "kc_visitor"
router = APIRouter()


def _sign_in_way(db: Session, user_id: int | None) -> str:
    user = db.get(User, user_id) if user_id is not None else None
    if user is None:
        return ""
    return "google" if user.google_sub else "apple" if user.apple_sub else "github"


def record_step(db: Session, step: str, user_id: int | None = None, visitor_id: str = "", detail: str = "") -> None:
    step = LEGACY.get(step, step)
    if step not in STEPS:
        raise ValueError(f"unknown funnel step: {step}")
    if step == "signed_in" and not detail:
        detail = _sign_in_way(db, user_id)
    db.add(FunnelEvent(step=step, user_id=user_id, visitor_id=visitor_id[:64], detail=detail[:DETAIL_MAX]))


def record_pricing_view(db: Session, request: Request, response: Response) -> None:
    """Once per visitor; sets the visitor cookie if there is none."""
    visitor = request.cookies.get(VISITOR_COOKIE, "")
    if not visitor or len(visitor) > 64:
        visitor = secrets.token_urlsafe(16)
        response.set_cookie(VISITOR_COOKIE, visitor, max_age=365 * 24 * 3600, httponly=True, samesite="lax", path="/")
    seen = db.scalar(
        select(FunnelEvent.id).where(FunnelEvent.step == "pricing_view", FunnelEvent.visitor_id == visitor)
    )
    if seen is None:
        record_step(db, "pricing_view", visitor_id=visitor)
        db.commit()


def conversion(db: Session, days: int | None = None) -> list[dict[str, object]]:
    """Distinct people per step and the share of the previous step's people who got here."""
    query = select(FunnelEvent)
    if days:
        query = query.where(FunnelEvent.created_at >= utcnow() - timedelta(days=days))
    events = list(db.scalars(query))
    visitor_to_user = {e.visitor_id: e.user_id for e in events if e.visitor_id and e.user_id is not None}

    def person(event: FunnelEvent) -> str:
        user_id = event.user_id if event.user_id is not None else visitor_to_user.get(event.visitor_id)
        return f"u{user_id}" if user_id is not None else f"v{event.visitor_id}"

    people: dict[str, set[str]] = {step: set() for step in STEPS}
    for event in events:
        step = LEGACY.get(event.step, event.step)  # rows from before the step was renamed
        if step in people:
            people[step].add(person(event))
    rows: list[dict[str, object]] = []
    previous: int | None = None
    for step in STEPS:
        count = len(people[step])
        share = None if previous is None else (round(count / previous, 4) if previous else 0.0)
        rows.append({"step": step, "people": count, "from_previous": share})
        previous = count
    return rows


class StepIn(InputModel):
    step: Literal["paywall_shown", "starter_used"]
    # A sheet's reason or a starter line ("accounting.2"): a label, never text of the person's.
    detail: str = Field(max_length=DETAIL_MAX, pattern=r"^[a-z_]+(\.[0-9]{1,2})?$")

    @model_validator(mode="after")
    def _detail_fits_step(self):
        # A fixed vocabulary: whatever else is written here would be the person's own text in an analytics table.
        if self.step == "paywall_shown" and self.detail not in PAYWALL_REASONS:
            raise ValueError("unknown paywall reason")
        if self.step == "starter_used" and self.detail.partition(".")[0] not in OCCUPATIONS:
            raise ValueError("unknown starter")
        return self


@router.post("/api/funnel/step")
def page_step(payload: StepIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """The page reports what only it sees; the same report within a minute is one row (a redraw is no new event)."""
    seen = db.scalar(select(FunnelEvent.id).where(
        FunnelEvent.user_id == user.id, FunnelEvent.step == payload.step, FunnelEvent.detail == payload.detail,
        FunnelEvent.created_at >= utcnow() - timedelta(minutes=1)).limit(1))
    today = db.scalar(select(func.count()).select_from(FunnelEvent).where(
        FunnelEvent.user_id == user.id, FunnelEvent.step == payload.step,
        FunnelEvent.created_at >= utcnow() - timedelta(days=1)))
    if seen is None and today < PAGE_STEPS_PER_DAY:
        record_step(db, payload.step, user_id=user.id, detail=payload.detail)
        db.commit()
    return {"ok": True}


@router.get("/api/admin/funnel")
def admin_funnel(days: int | None = None, _admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {"steps": conversion(db, days), "days": days}


class RefundIn(InputModel):
    minutes: int = Field(gt=0, le=100_000)
    note: str = Field(min_length=3, max_length=300)


@router.get("/api/admin/disputes")
def admin_disputes(_admin: User = Depends(admin_user), db: Session = Depends(get_db)) -> list[dict[str, object]]:
    rows = db.scalars(select(Dispute).where(Dispute.status == "open").order_by(Dispute.id))
    return [
        {
            "id": row.id,
            "user": (db.get(User, row.user_id) or User(github_login="?")).github_login,
            "task_id": row.task_id,
            "message": row.message,
            "charged_seconds": ledger.task_used_seconds(db, row.task_id) if row.task_id else 0,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]


def _open_dispute(db: Session, dispute_id: int) -> Dispute:
    """The dispute, read again under its account's lock: two clicks at once must not both find it open and both pay."""
    owner = db.scalar(select(Dispute.user_id).where(Dispute.id == dispute_id))
    if owner is None:
        raise not_found("dispute")
    lock_account(db, owner)
    dispute = db.get(Dispute, dispute_id, populate_existing=True)
    if dispute is None or dispute.status != "open":
        raise not_found("dispute")
    return dispute


@router.post("/api/admin/disputes/{dispute_id}/refund")
@releases_lock
def admin_refund(dispute_id: RowId, payload: RefundIn, admin: User = Depends(admin_user),
                 db: Session = Depends(get_db)):
    """The correction is a new refund row with the reason; the charge itself is never edited."""
    dispute = _open_dispute(db, dispute_id)
    try:
        entry = ledger.refund(db, dispute.user_id, payload.minutes * 60, f"dispute #{dispute.id}: {payload.note}",
                              task_id=dispute.task_id)
    except ledger.LedgerError as error:
        raise ApiError(409, "refund_refused", str(error)) from error
    dispute.status = "refunded"
    dispute.resolution = f"{payload.minutes} min by {admin.github_login}: {payload.note}"
    db.commit()
    return {"ok": True, "refund_id": entry.id}


@router.post("/api/admin/disputes/{dispute_id}/close")
@releases_lock
def admin_close(dispute_id: RowId, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    dispute = _open_dispute(db, dispute_id)
    dispute.status = "closed"
    dispute.resolution = f"closed by {admin.github_login}"
    db.commit()
    return {"ok": True}
