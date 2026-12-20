# -*- coding: utf-8 -*-
"""Signing in from the phone apps.

GitHub's page (and Google's behind "sign in with Google") will not run inside an app's web view, so the apps open it in
the system browser's own sign-in session (ASWebAuthenticationSession on iOS, a Custom Tab on Android). That browser has
its own cookies: it finishes the usual GitHub sign-in there, and the app's web view still knows nothing. The handover:

1. the app opens ``/auth/app/start?nonce=N`` in the system browser (N is random, made by the app), with
   ``&provider=google`` or ``github`` when the person has picked one;
2. not signed in yet: on to GitHub and back to this same address; signed in: a short-lived signed code, bound to N, is
   handed to the app by redirecting to ``kvistcloud://signed-in?code=C``;
3. the app loads ``/auth/app/exchange?code=C&nonce=N`` in its own web view: the code must be valid, fresh and made for
   N, and then the web view gets the session cookie. An app that only saw the code (another app may register the same
   scheme) lacks N and gets nothing.

The IDE plugins (the cloud page framed in the VS Code / JetBrains panel) do the same with ``&port=P``: the code goes to
their own loopback listener, ``http://127.0.0.1:P/signed-in`` (RFC 8252), and the exchange gives the framed page the
IDE's cookie (``auth.set_ide_session``) instead of the site's.
"""
from __future__ import annotations

import re
import secrets
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from itsdangerous import BadSignature
from sqlalchemy.orm import Session

from . import regions
from .auth import _serializer, ban_active, optional_user, safe_next, set_ide_session, set_session
from .config import Settings
from .db import get_db
from .errors import ApiError
from .models import User

router = APIRouter()
APP_SCHEME = "kvistcloud"
CODE_MAX_AGE = 120
NONCE = re.compile(r"[A-Za-z0-9_-]{32,128}")


def _nonce(raw: str) -> str:
    if not NONCE.fullmatch(raw):
        raise ApiError(400, "bad_nonce", "Not a sign-in request from the app. / Это не запрос входа из приложения.")
    return raw


def _port(raw: str) -> int | None:
    """An IDE's loopback listener; none for the phone apps."""
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or not 1024 <= int(raw) <= 65535:
        raise ApiError(400, "bad_port", "Not a sign-in request from the IDE. / Это не запрос входа из IDE.")
    return int(raw)


@router.get("/auth/app/start")
def start(request: Request, nonce: str = "", port: str = "", provider: Literal["", "google", "github"] = "",
          user: User | None = Depends(optional_user)) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    nonce = _nonce(nonce)
    listener = _port(port)
    if user is None or ban_active(user):
        query = {"nonce": nonce, **({"port": listener} if listener else {})}
        back = f"/auth/app/start?{urlencode(query)}"
        google = bool(settings.google_client_id and settings.google_client_secret)
        # The page's own button already said which; an app that does not send it asks the person here.
        login = f"{provider}/login" if provider and (google or provider == "github") else \
            "choose" if google else "github/login"
        return RedirectResponse(f"/auth/{login}?{urlencode({'next': back})}", status_code=302)
    code = _serializer(settings, "appcode").dumps(
        {"u": user.id, "v": user.session_version, "n": nonce, "ide": listener is not None})
    if listener:
        return RedirectResponse(f"http://127.0.0.1:{listener}/signed-in?{urlencode({'code': code})}", status_code=302)
    return RedirectResponse(f"{APP_SCHEME}://signed-in?{urlencode({'code': code})}", status_code=302)


@router.get("/auth/app/exchange")
def exchange(request: Request, code: str = "", nonce: str = "", next: str = "/m/",
             db: Session = Depends(get_db)) -> Response:
    settings: Settings = request.app.state.settings
    nonce = _nonce(nonce)
    try:
        data = _serializer(settings, "appcode").loads(code, max_age=CODE_MAX_AGE)
    except BadSignature as error:
        raise ApiError(400, "bad_code", "The sign-in expired, start again. / Вход устарел, начните заново.") from error
    user = db.get(User, data.get("u"))
    if (user is None or user.session_version != data.get("v") or ban_active(user)
            or not secrets.compare_digest(str(data.get("n", "")).encode(), nonce.encode())):
        raise ApiError(400, "bad_code", "The sign-in expired, start again. / Вход устарел, начните заново.")
    regions.record_login(db, request, user.id)
    db.commit()
    response = RedirectResponse(safe_next(next, "/m/"), status_code=302)
    if data.get("ide"):
        set_ide_session(response, settings, user)
    else:
        set_session(response, settings, user)
    return response

