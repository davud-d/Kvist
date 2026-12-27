# -*- coding: utf-8 -*-
"""The FastAPI app: settings, database, routers, error handlers and the built frontend."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import (
    account,
    admin,
    admin_vendors,
    api_keys,
    appauth,
    apple,
    auth,
    billing,
    chatgpt,
    commands,
    delivery,
    errands,
    exports,
    finik,
    freedompay,
    funnel,
    gateway,
    google,
    health,
    keys,
    ledger,
    llm_billing,
    llm_gateway,
    llm_openrouter,
    machines,
    mail,
    notifications,
    pages,
    projects,
    questions,
    review,
    screens,
    search,
    services,
    tasks,
    telegram_chat,
    updates,
    uploads,
    wallet,
    web,
)
from .bodylimit import BodyLimit
from .config import Settings, load_settings
from .db import make_engine, make_session_factory, session_scope, upgrade
from .errors import ApiError, api_error_handler, unhandled_error_handler, validation_error_handler
from .events import EventHub
from .gateway import Gateway
from .pages import PageStore
from .providers import MachineProvider, RemoteProvider, make_provider
from .providers.fleet import Fleet
from .providers.rebalance import Rebalancer
from .screens import ScreenStore
from .secrets import Vault, install_log_scrubber

log = logging.getLogger("kvist_cloud")

# State-changing API calls must carry this header. A cross-site form or <img> cannot set it,
# and a cross-site fetch() that sets it needs a CORS preflight this server never grants.
CLIENT_HEADER = "x-kvist-client"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.loop = asyncio.get_running_loop()
    with session_scope(app.state.session_factory) as db:
        llm_billing.drop_dead_reservations(db)
    loops = [
        asyncio.create_task(machines.sweep_forever(app)),
        asyncio.create_task(billing.sweep_forever(app)),
        asyncio.create_task(updates.sweep_forever(app)),
        asyncio.create_task(account.purge_forever(app)),
        asyncio.create_task(errands.sweep_forever(app)),
        asyncio.create_task(llm_openrouter.refresh_forever(app)),
    ]
    if isinstance(app.state.provider, Fleet):
        loops.append(asyncio.create_task(Rebalancer(app.state.provider, app.state.gateway).run()))
    if app.state.settings.chatgpt_signin:
        # Off, the server makes no request to OpenAI for anyone's plan.
        loops += [
            asyncio.create_task(chatgpt.check_forever(app)),
            asyncio.create_task(gateway.push_chatgpt_forever(app)),
        ]
    try:
        yield
    finally:
        # From here on a runner that reports an exit was stopped by this restart, not by a fault of its own.
        app.state.shutting_down = True
        for loop in loops:
            loop.cancel()
        for task in list(app.state.background):
            task.cancel()
        close = getattr(app.state.provider, "close", None)
        if close is not None:
            await close()
        app.state.engine.dispose()


def create_app(
    settings: Settings | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    provider: MachineProvider | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    install_log_scrubber(settings.secret_values())
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    upgrade(settings.database_url)
    engine = make_engine(settings.database_url)

    app = FastAPI(title="Kvist Cloud", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.http_transport = http_transport
    app.state.vault = Vault(settings.master_key)
    llm_openrouter.start(app)
    app.state.provider = provider or make_provider(settings, app.state.session_factory)
    app.state.remote_provider = RemoteProvider()
    app.state.background = set()
    app.state.on_signed_in = machines.on_signed_in
    app.state.gateway = Gateway()
    app.state.hub = EventHub()
    app.state.updates = updates.UpdateState()
    app.state.screens = ScreenStore()
    app.state.pages = PageStore()
    # Finished tasks whose Kvist went on to the next queued message (gateway._follow_queued_turn).
    app.state.queued_turns = set()
    # The ledger's clock; tests move it by hand.
    app.state.clock = time.time

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
    app.add_middleware(BodyLimit)

    @app.middleware("http")
    async def require_client_header(request: Request, call_next):
        if (
            request.url.path.startswith("/api/")
            and request.method not in SAFE_METHODS
            and request.headers.get(CLIENT_HEADER) != "1"
        ):
            return JSONResponse(
                {"error": {"code": "csrf", "message": "Reload the page. / Обновите страницу."}}, status_code=403
            )
        return await call_next(request)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(account.router)
    app.include_router(apple.router)
    app.include_router(google.router)
    app.include_router(delivery.router)
    app.include_router(mail.router)
    app.include_router(appauth.router)
    app.include_router(review.router)
    app.include_router(keys.router)
    app.include_router(chatgpt.router)
    app.include_router(machines.router)
    app.include_router(gateway.router)
    app.include_router(updates.router)
    app.include_router(projects.router)
    app.include_router(uploads.router)
    app.include_router(tasks.router)
    app.include_router(questions.router)
    app.include_router(commands.router)
    app.include_router(screens.router)
    app.include_router(pages.router)
    app.include_router(services.router)
    app.include_router(errands.router)
    app.include_router(telegram_chat.router)
    app.include_router(billing.router)
    app.include_router(wallet.router)
    app.include_router(finik.router)
    app.include_router(freedompay.router)
    app.include_router(ledger.router)
    app.include_router(funnel.router)
    app.include_router(admin.router)
    app.include_router(admin_vendors.router)
    app.include_router(notifications.router)
    app.include_router(exports.router)
    app.include_router(search.router)
    app.include_router(api_keys.router)
    app.include_router(llm_gateway.router)
    web.install(app)
    app.include_router(web.router)
    return app
