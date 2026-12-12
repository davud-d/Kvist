# -*- coding: utf-8 -*-
"""API errors: a stable code the frontend translates, a bilingual fallback, never a traceback."""
from __future__ import annotations

import logging
import secrets

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger("kvist_cloud")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: object) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def support_code() -> str:
    return "K-" + secrets.token_hex(4).upper()


async def api_error_handler(_request: Request, error: ApiError) -> JSONResponse:
    body: dict[str, object] = {"code": error.code, "message": error.message, **error.extra}
    return JSONResponse({"error": body}, status_code=error.status)


async def unhandled_error_handler(request: Request, error: Exception) -> JSONResponse:
    code = support_code()
    # The traceback goes to the log (scrubbed by its filter), the person gets a code to quote.
    log.error("unhandled error %s on %s %s", code, request.method, request.url.path, exc_info=error)
    return JSONResponse(
        {
            "error": {
                "code": "internal",
                "message": "Something went wrong on our side. / Что-то сломалось на нашей стороне.",
                "support_code": code,
            }
        },
        status_code=500,
    )


async def validation_error_handler(_request: Request, error: RequestValidationError) -> JSONResponse:
    """Field names only: FastAPI's default answer echoes the input, which may be a key."""
    fields = [".".join(str(part) for part in item.get("loc", ())[1:]) for item in error.errors()]
    return JSONResponse(
        {"error": {"code": "bad_request", "message": "Check the form. / Проверьте форму.", "fields": fields}},
        status_code=422,
    )


def not_signed_in() -> ApiError:
    return ApiError(401, "not_signed_in", "Sign in first. / Сначала войдите.")


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found. / Не найдено: {what}.")
