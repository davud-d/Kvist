# -*- coding: utf-8 -*-
"""Requests to the delivery site and the person's sign-in for them.

There is no token to ask the service for, so the sign-in is the cookies of its site: they open the whole Yandex
account. They stay in a file only this user can read, go to this one host over https and nowhere else, and no part of
them reaches the model, a log or an error message.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from kernel.lazy import lazy_import
from kernel.plugins.paths import private_data_dir
from kernel.plugins.service_browser import private_json

httpx = lazy_import("httpx")

TIMEOUT = 25.0


class SiteError(Exception):
    """The site did not answer."""


class Site:
    def __init__(self, host: str, language: str) -> None:
        self.host = host
        self.language = language
        self._file = session_file(host)
        kept = _read(self._file)
        self.device = str(kept.get("device") or uuid.uuid4())
        self.signed_in = bool(kept.get("signed_in"))
        self._client = self._new_client(kept.get("cookies") or [])
        self._saved = self._cookies()

    def _new_client(self, cookies: list[dict[str, Any]]) -> Any:
        client = httpx.Client(base_url=f"https://{self.host}", timeout=TIMEOUT, follow_redirects=False)
        for cookie in cookies:
            if cookie.get("name") and _serves(str(cookie.get("domain") or ""), self.host):
                client.cookies.set(cookie["name"], str(cookie.get("value") or ""), domain=cookie["domain"], path=cookie.get("path") or "/")
        return client

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, str]:
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("a path of the site is expected")
        headers = {"Accept": "application/json", "Accept-Language": self.language, "User-Agent": "Kvist",
                   "X-Platform": "desktop_web", "X-Device-Id": self.device}
        try:
            reply = self._client.request(method, path, headers=headers, json=body) if body is not None else \
                self._client.request(method, path, headers=headers)
        except httpx.HTTPError as error:
            raise SiteError(type(error).__name__) from None
        if self.signed_in:
            self._keep_renewed()
        return reply.status_code, reply.text

    def adopt(self, cookies: list[dict[str, Any]]) -> None:
        """Take over the sign-in of a browser; ``save`` keeps it once it is known to work."""
        self._client.close()
        self._client = self._new_client(cookies)
        # The cart belongs to the browser's device id as well: with the same one the browser shows it at the payment.
        self.device = _device(cookies) or self.device

    def save(self) -> None:
        self.signed_in = True
        self._saved = self._cookies()
        private_json(self._file, {"device": self.device, "signed_in": True, "cookies": self._saved})

    def forget(self) -> None:
        self.signed_in = False
        self._file.unlink(missing_ok=True)
        self._client.close()
        self._client = self._new_client([])

    def close(self) -> None:
        self._client.close()

    def cookies(self) -> list[dict[str, Any]]:
        return self._cookies()

    def _keep_renewed(self) -> None:
        # A file that is gone was deleted by the person meanwhile: writing it again would undo that.
        if self._cookies() != self._saved and self._file.exists():
            self.save()

    def _cookies(self) -> list[dict[str, Any]]:
        return [{"name": cookie.name, "value": cookie.value, "domain": cookie.domain, "path": cookie.path}
                for cookie in self._client.cookies.jar]


def session_file(host: str) -> Path:
    return private_data_dir("food", f"session-{host}.json")


def _read(path: Path) -> dict[str, Any]:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _serves(domain: str, host: str) -> bool:
    bare = domain.lstrip(".")
    return host == bare or (domain.startswith(".") and host.endswith("." + bare))


def _device(cookies: list[dict[str, Any]]) -> str:
    kept = next((str(cookie.get("value") or "") for cookie in cookies if cookie.get("name") == "eda_web"), "")
    try:
        return str(json.loads(unquote(kept))["app"]["xDeviceId"] or "")
    except (ValueError, KeyError, TypeError):
        return ""
