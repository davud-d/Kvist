# -*- coding: utf-8 -*-
"""Finik hosted QR payments. Only the signed webhook can grant a purchase."""
from __future__ import annotations

import base64
import json
import time
import uuid
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import billing, limits, regions
from .auth import app_http_client, current_user
from .config import FinikSettings
from .db import get_db, lock_account, releases_lock, session_scope, utcnow
from .errors import ApiError
from .models import BillingCheckout, CheckoutStatus, User
from .validation import InputModel

router = APIRouter()
CALLBACK = "/billing/finik/result"
# https://www.finik.kg/en/documentation/web-sdk/reference/
PROD_KEY = serialization.load_pem_public_key(b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAuF/PUmhMPPidcMxhZBPb
BSGJoSphmCI+h6ru8fG8guAlcPMVlhs+ThTjw2LHABvciwtpj51ebJ4EqhlySPyT
hqSfXI6Jp5dPGJNDguxfocohaz98wvT+WAF86DEglZ8dEsfoumojFUy5sTOBdHEu
g94B4BbrJvjmBa1YIx9Azse4HFlWhzZoYPgyQpArhokeHOHIN2QFzJqeriANO+wV
aUMta2AhRVZHbfyJ36XPhGO6A5FYQWgjzkI65cxZs5LaNFmRx6pjnhjIeVKKgF99
4OoYCzhuR9QmWkPl7tL4Kd68qa/xHLz0Psnuhm0CStWOYUu3J7ZpzRK8GoEXRcr8
tQIDAQAB
-----END PUBLIC KEY-----""")
BETA_KEY = serialization.load_pem_public_key(b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAwlrlKz/8gLWd1ARWGA/8
o3a3Qy8G+hPifyqiPosiTY6nCHovANMIJXk6DH4qAqqZeLu8pLGxudkPbv8dSyG7
F9PZEAryMPzjoB/9P/F6g0W46K/FHDtwTM3YIVvstbEbL19m8yddv/xCT9JPPJTb
LsSTVZq5zCqvKzpupwlGS3Q3oPyLAYe+ZUn4Bx2J1WQrBu3b08fNaR3E8pAkCK27
JqFnP0eFfa817VCtyVKcFHb5ij/D0eUP519Qr/pgn+gsoG63W4pPHN/pKwQUUiAy
uLSHqL5S2yu1dffyMcMVi9E/Q2HCTcez5OvOllgOtkNYHSv9pnrMRuws3u87+hNT
ZwIDAQAB
-----END PUBLIC KEY-----""")


class CheckoutIn(InputModel):
    plan: Literal["start", "pro", "max", "hours", "searches"]
    mobile: bool = False


def canonical(path: str, host: str, headers, body: dict) -> bytes:
    # @mancho.devs/authorizer sorts only top-level keys. Nested insertion order is signed.
    parts = [f"host:{host}", *(f"{k}:{headers[k]}" for k in sorted(headers) if k.startswith("x-api-"))]
    ordered = dict(sorted(body.items(), key=lambda pair: pair[0].lower()))
    data = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return f"post\n{path}\n{'&'.join(parts)}\n{data}".encode()


@releases_lock
def _prepare(db: Session, user: User, fp: FinikSettings, plan: str) -> BillingCheckout | str:
    lock_account(db, user.id)
    db.refresh(user)
    billing._check_purchase_allowed(db, user, plan)
    link = billing._new_checkout_allowed(db, user, plan, billing.FINIK_METHOD)
    if link:
        return link
    row = BillingCheckout(user_id=user.id, kind=plan, amount=str(fp.prices[plan]), currency="KGS",
                          payment_method=billing.FINIK_METHOD, token=str(uuid.uuid4()))
    db.add(row)
    db.commit()
    return row


async def _payment(request: Request, fp: FinikSettings, row: BillingCheckout, mobile: bool) -> str:
    public = request.app.state.settings.public_url
    page = "/m/" if mobile else "/workspace/"
    host = ("beta." if fp.beta else "") + "api.acquiring.averspay.kg"
    amount = Decimal(row.amount)
    body = {"Amount": int(amount) if amount == int(amount) else float(amount), "Currency": "KGS",
            "CardType": "FINIK_QR", "PaymentId": row.token, "RedirectUrl": public + page,
            "Data": {"accountId": fp.account_id, "name_en": f"Kvist Cloud {row.kind}", "webhookUrl": public + CALLBACK}}
    headers = {"x-api-key": fp.api_key, "x-api-timestamp": str(time.time_ns() // 1_000_000)}
    message = canonical("/v1/payment", host, headers, body)
    signature = fp.private_key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    headers["signature"] = base64.b64encode(signature).decode()
    unavailable = ApiError(502, "billing_unavailable", "Finik unavailable. / Finik недоступен.")
    try:
        async with app_http_client(request.app) as client:
            response = await client.post(f"https://{host}/v1/payment", headers=headers, json=body,
                                         follow_redirects=False)
        url = response.headers.get("location", "")
        parsed = urlsplit(url)
    except (httpx.HTTPError, ValueError) as error:
        raise unavailable from error
    if response.status_code != 302 or parsed.scheme != "https" or not parsed.hostname or len(url) > 500:
        raise unavailable
    return url


@router.post("/api/finik/checkout")
async def checkout(payload: CheckoutIn, request: Request, user: User = Depends(current_user),
                   db: Session = Depends(get_db)) -> dict[str, str]:
    fp = request.app.state.settings.finik
    if not fp or payload.plan not in fp.prices:
        raise ApiError(503, "billing_unavailable", "Finik unavailable. / Finik недоступен.")
    row = await run_in_threadpool(_prepare, db, user, fp, payload.plan)
    if isinstance(row, str):
        return {"redirect": row}
    try:
        link = await _payment(request, fp, row, payload.mobile)
    except ApiError:
        await run_in_threadpool(billing._drop_checkout, db, row)
        raise
    await run_in_threadpool(billing._checkout_created, db, row, row.token, link, request.cookies.get("kc_visitor", ""))
    return {"redirect": link}


def _apply(app, body: dict) -> int | None:
    """Credit a signed, matching payment; the paying person's id when it was credited, so the caller can resume."""
    fields, data = body.get("fields"), body.get("data")
    if (not isinstance(fields, dict) or not isinstance(data, dict)
            or data.get("accountId") != app.state.settings.finik.account_id):
        raise ApiError(400, "bad_payload", "Missing or wrong account. / Неверный счёт.")
    token, transaction = fields.get("paymentId"), body.get("transactionId")
    if not isinstance(token, str) or not isinstance(transaction, str) or not 1 <= len(transaction) <= 36:
        raise ApiError(400, "bad_payload", "Invalid payment ID. / Неверный идентификатор платежа.")
    with session_scope(app.state.session_factory) as db:
        row = db.scalar(select(BillingCheckout).where(BillingCheckout.token == token,
                        BillingCheckout.payment_method == billing.FINIK_METHOD))
        if row is None:
            return
        lock_account(db, row.user_id)
        db.refresh(row)
        if row.status != CheckoutStatus.PENDING:
            return
        if not row.transaction_id:
            raise ApiError(409, "checkout_pending", "Checkout pending. / Оплата подготавливается.")
        amount = body.get("amount")
        if (type(amount) not in (int, float) or Decimal(str(amount)) != Decimal(row.amount)
                or fields.get("amount", amount) != amount or body.get("currency", "KGS") != "KGS"):
            row.status = CheckoutStatus.MISMATCH
            return
        row.transaction_id = transaction
        billing.fulfill(db, row, utcnow())
        if row.status != CheckoutStatus.PAID:
            return None
        regions.record_payment(db, row.user_id, regions.FINIK_COUNTRY, "finik", utcnow())
        return row.user_id


@router.post(CALLBACK)
async def result(request: Request) -> dict:
    settings = request.app.state.settings
    if not settings.finik:
        raise ApiError(404, "not_found", "Not found. / Не найдено.")
    raw = await request.body()
    if len(raw) > 64000 or request.url.query:
        raise ApiError(400, "bad_payload", "Invalid request. / Неверный запрос.")
    try:
        body = json.loads(raw)
        stamp = int(request.headers.get("x-api-timestamp", "0"))
        if not isinstance(body, dict) or abs(time.time_ns() // 1_000_000 - stamp) > 300000:
            raise InvalidSignature
        signature = base64.b64decode(request.headers.get("signature", ""), validate=True)
        message = canonical(CALLBACK, urlsplit(settings.public_url).netloc, request.headers, body)
        key = BETA_KEY if settings.finik.beta else PROD_KEY
        key.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError, RecursionError) as error:
        raise ApiError(401, "bad_signature", "Access denied. / Доступ запрещён.") from error
    if str(body.get("status")).lower() == "succeeded":
        paid_user = await run_in_threadpool(_apply, request.app, body)
        if paid_user is not None:
            await limits.resume_after_payment(request.app, paid_user)
    return {"ok": True}
