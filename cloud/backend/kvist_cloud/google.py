# -*- coding: utf-8 -*-
"""Google sign-in and separate, optional Gmail consent: sending, and reading if the person grants it."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import regions
from .auth import (
    OAUTH_MAX_AGE,
    _serializer,
    app_http_client,
    cancel_pending_deletion,
    http_client,
    landing_after_sign_in,
    optional_user,
    request_locale,
    safe_next,
    set_session,
)
from .billing import backfill_preview_hash, preview_fingerprint, spent_preview_at
from .db import get_db, lock_account, releases_lock
from .errors import ApiError
from .models import User

log = logging.getLogger("kvist_cloud.google")
router = APIRouter()
TOKEN = "https://oauth2.googleapis.com/token"
SEND = "https://www.googleapis.com/auth/gmail.send"
READ = "https://www.googleapis.com/auth/gmail.readonly"
REVOKE = "https://oauth2.googleapis.com/revoke"
COOKIE = "kc_google"

# Google's branding guidelines: the four-colour mark on white, a grey border, one of their approved labels.
MARK = (
    '<svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">'
    '<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 '
    '5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>'
    '<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 '
    '7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>'
    '<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 '
    '20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>'
    '<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 '
    '0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg>'
)
BUTTON_STYLE = (
    "display:flex;align-items:center;justify-content:center;gap:10px;"
    "background:#fff;color:#1f1f1f;border:1px solid #747775;text-transform:none;letter-spacing:normal"
)


CHOOSE_STYLE = """
:root{color-scheme:light dark}
body{margin:0;min-height:100vh;display:grid;place-items:center;font:17px/1.4 system-ui,sans-serif;
background:light-dark(#fff,#000);color:light-dark(#1c1c1e,#f2f2f7)}
main{box-sizing:border-box;width:100%;max-width:380px;padding:24px}
img{border-radius:14px}h1{margin:20px 0 28px;font-size:26px;line-height:1.2;letter-spacing:-.02em}
a{box-sizing:border-box;min-height:50px;margin-top:12px;border-radius:12px;font-weight:500;text-decoration:none}
.github{display:flex;align-items:center;justify-content:center;background:light-dark(#1c1c1e,#2c2c2e);color:#fff}
a:focus-visible{outline:2px solid currentColor;outline-offset:3px}
"""


def button(query: str, ru: bool, css_class: str = "") -> str:
    label = "Продолжить с Google" if ru else "Continue with Google"
    href = "/auth/google/login?" + query
    return f'<a class="{css_class}" href="{href}" style="{BUTTON_STYLE}">{MARK}{label}</a>'


def credentials(settings):
    if not settings.google_client_id or not settings.google_client_secret:
        raise ApiError(503, "google_disabled", "Google is unavailable. / Google недоступен.")
    return {"client_id": settings.google_client_id, "client_secret": settings.google_client_secret}


def grant_to_revoke(db: Session, user: User) -> str:
    """The sealed Gmail token to revoke when this account lets go of it; "" when there is nothing to revoke.

    Google revokes the whole grant of a Google identity, so another account sending from the same address keeps it.
    """
    if not user.gmail_token_enc:
        return ""
    shared = db.scalar(select(User.id).where(User.id != user.id, User.gmail_address == user.gmail_address))
    return "" if shared else user.gmail_token_enc


async def revoke(app: FastAPI, sealed: str) -> None:
    """Failures are logged: disconnecting and account deletion go on regardless."""
    if not sealed:
        return
    token = app.state.vault.decrypt(sealed)
    async with app_http_client(app) as client:
        try:
            response = await client.post(REVOKE, data={"token": token})
        except httpx.HTTPError as error:
            log.error("Google token not revoked, Google unreachable: %s", error)
            return
    if response.status_code != 200:
        log.error("Google token not revoked: %s", response.status_code)


@router.get("/auth/choose")
def choose(request: Request, next: str = "/workspace/"):
    query = urlencode({"next": safe_next(next)})
    settings = request.app.state.settings
    if not settings.google_client_id or not settings.google_client_secret:
        return RedirectResponse("/auth/github/login?" + query, 302)
    ru = request_locale(request) == "ru"
    title = "Войти в Kvist Cloud" if ru else "Sign in to Kvist Cloud"
    github = "Продолжить через GitHub" if ru else "Continue with GitHub"
    return HTMLResponse(f"""<!doctype html><html lang="{"ru" if ru else "en"}"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
        <link rel="icon" href="/m/icon.svg" type="image/svg+xml"><style>{CHOOSE_STYLE}</style>
        <main><img src="/m/icon.svg" width="56" height="56" alt=""><h1>{title}</h1>{button(query, ru)}
        <a class="github" href="/auth/github/login?{query}">{github}</a></main></html>""")


@router.get("/auth/google/login")
def login(
    request: Request,
    db: Session = Depends(get_db),
    next: str = "/workspace/",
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
        params.update(scope=f"openid email {SEND} {READ}", access_type="offline", prompt="consent select_account")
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


async def access_token(client: httpx.AsyncClient, app: FastAPI, sealed: str) -> str:
    response = await client.post(TOKEN, data={**credentials(app.state.settings), "grant_type": "refresh_token",
                                              "refresh_token": app.state.vault.decrypt(sealed)})
    return response.raise_for_status().json()["access_token"]


def google_user(db, request, info):
    sub = info["sub"]
    user = db.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        fingerprint = preview_fingerprint("google", sub)
        user = User(
            google_sub=sub,
            github_login="",
            name=info.get("name", "")[:200],
            email=info["email"][:320],
            locale=request_locale(request),
            preview_hash=fingerprint,
            preview_at=spent_preview_at(db, fingerprint),
        )
        db.add(user)
        db.flush()
    backfill_preview_hash(user)
    cancel_pending_deletion(db, user)
    return user


def gmail_declined() -> RedirectResponse:
    response = RedirectResponse("/settings?gmail=declined#gmail", 302)
    response.delete_cookie(COOKIE, path="/auth/google")
    return response


@router.get("/auth/google/callback")
@releases_lock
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
        # Google lets the person untick reading and still connect sending.
        user.gmail_read = READ in tokens["scope"].split()
    else:
        from .billing import upgrade_preview

        user = google_user(db, request, info)
        upgrade_preview(db, user)
        regions.record_login(db, request, user.id)
        hook = request.app.state.on_signed_in
        if hook:
            await hook(request, db, user, "")
        response.headers["location"] = landing_after_sign_in(user, saved["next"])
        set_session(response, settings, user)
    db.commit()
    return response
