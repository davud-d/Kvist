# -*- coding: utf-8 -*-
"""Google sign-in and separate, optional Gmail send consent."""

from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import (
    OAUTH_MAX_AGE,
    _serializer,
    cancel_pending_deletion,
    http_client,
    optional_user,
    request_locale,
    safe_next,
    set_session,
)
from .db import get_db, lock_account
from .errors import ApiError
from .models import User

router = APIRouter()
TOKEN = "https://oauth2.googleapis.com/token"
SEND = "https://www.googleapis.com/auth/gmail.send"
COOKIE = "kc_google"


def credentials(settings):
    if not settings.google_client_id or not settings.google_client_secret:
        raise ApiError(503, "google_disabled", "Google is unavailable. / Google недоступен.")
    return {"client_id": settings.google_client_id, "client_secret": settings.google_client_secret}


@router.get("/auth/choose")
def choose(request: Request, next: str = "/start"):
    query = urlencode({"next": safe_next(next)})
    settings = request.app.state.settings
    if not settings.google_client_id or not settings.google_client_secret:
        return RedirectResponse("/auth/github/login?" + query, 302)
    ru = request_locale(request) == "ru"
    title = "Войти в Kvist Cloud" if ru else "Sign in to Kvist Cloud"
    return HTMLResponse(f"""<!doctype html><html lang="{"ru" if ru else "en"}"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
        <style>body{{font:16px system-ui;max-width:22rem;margin:15vh auto;padding:1rem;color:#20221e}}
        a{{display:block;text-align:center;border:1px solid #858680;border-radius:12px;padding:1rem;
        color:inherit;margin:1rem 0;text-decoration:none}}a:hover{{background:#eee}}</style>
        <h1>{title}</h1><a href="/auth/google/login?{query}">Google</a>
        <a href="/auth/github/login?{query}">GitHub</a></html>""")


@router.get("/auth/google/login")
def login(
    request: Request,
    db: Session = Depends(get_db),
    next: str = "/start",
    gmail: bool = False,
    user: User | None = Depends(optional_user),
):
    settings = request.app.state.settings
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    saved = {"state": state, "next": safe_next(next), "verifier": verifier}
    params = {
        "client_id": credentials(settings)["client_id"],
        "response_type": "code",
        "state": state,
        "redirect_uri": settings.public_url + "/auth/google/callback",
        "scope": "openid email profile",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if gmail:
        from .auth import current_user, signed_user

        user = current_user(request, signed_user(user), db=db)
        saved["link"] = [user.id, user.session_version]
        params.update(scope="openid email " + SEND, access_type="offline", prompt="consent select_account")
    response = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), 302)
    response.set_cookie(
        COOKIE,
        _serializer(settings, "google").dumps(saved),
        max_age=OAUTH_MAX_AGE,
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
        path="/auth/google",
    )
    return response


async def exchange(request, code, verifier):
    settings = request.app.state.settings
    async with http_client(request) as client:
        try:
            response = await client.post(
                TOKEN,
                data={
                    **credentials(settings),
                    "code": code,
                    "grant_type": "authorization_code",
                    "code_verifier": verifier,
                    "redirect_uri": settings.public_url + "/auth/google/callback",
                },
            )
            tokens = response.raise_for_status().json()
            profile = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": "Bearer " + tokens["access_token"]},
            )
            info = profile.raise_for_status().json()
            if not info["sub"] or not info["email"] or info["email_verified"] is not True:
                raise ValueError("unverified")
            return tokens, info
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise ApiError(400, "google_failed", "Google sign-in failed. / Не удалось войти через Google.") from error


def google_user(db, request, info):
    sub = info["sub"]
    user = db.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        fingerprint = hashlib.sha256(sub.encode()).hexdigest()
        spent = db.scalar(
            select(User).where(
                User.preview_hash == fingerprint, (User.preview_at.is_not(None) | User.trial_used_at.is_not(None))
            )
        )
        user = User(
            google_sub=sub,
            github_login="",
            name=info.get("name", "")[:200],
            email=info["email"][:320],
            locale=request_locale(request),
            preview_hash=fingerprint,
            preview_at=(spent.preview_at or spent.trial_used_at) if spent else None,
        )
        db.add(user)
        db.flush()
    cancel_pending_deletion(db, user)
    return user


def gmail_declined() -> RedirectResponse:
    response = RedirectResponse("/settings?gmail=declined#gmail", 302)
    response.delete_cookie(COOKIE, path="/auth/google")
    return response


@router.get("/auth/google/callback")
async def callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    db: Session = Depends(get_db),
    user: User | None = Depends(optional_user),
):
    settings = request.app.state.settings
    expired = ApiError(400, "oauth_state", "Restart sign-in. / Начни вход заново.")
    try:
        saved = _serializer(settings, "google").loads(request.cookies.get(COOKIE, ""), max_age=OAUTH_MAX_AGE)
    except BadSignature as exc:
        raise expired from exc
    if not secrets.compare_digest(saved["state"].encode(), state.encode()):
        raise expired
    if "link" in saved and error == "access_denied":
        return gmail_declined()
    if not code:
        raise expired
    tokens, info = await exchange(request, code, saved["verifier"])
    response = RedirectResponse(safe_next(saved["next"]), 302)
    response.delete_cookie(COOKIE, path="/auth/google")
    if "link" in saved:
        if user is None:
            raise expired
        lock_account(db, user.id)
        db.refresh(user)
        if saved["link"] != [user.id, user.session_version]:
            raise expired
        if not tokens.get("refresh_token") or SEND not in tokens.get("scope", "").split():
            return gmail_declined()
        if user.gmail_address and user.gmail_address != info["email"]:
            raise ApiError(409, "gmail_connected", "Disconnect Gmail first. / Сначала отключи Gmail.")
        user.gmail_token_enc = request.app.state.vault.encrypt(tokens["refresh_token"])
        user.gmail_address = info["email"]
    else:
        from .billing import upgrade_preview

        user = google_user(db, request, info)
        upgrade_preview(db, user)
        hook = request.app.state.on_signed_in
        if hook:
            await hook(request, db, user, "")
        set_session(response, settings, user)
    db.commit()
    return response
