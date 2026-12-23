# -*- coding: utf-8 -*-
"""Engine, sessions and schema upgrades. SQLite by default, PostgreSQL through DATABASE_URL."""
from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import Request
from sqlalchemy import DateTime, Engine, create_engine, event, update
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.types import TypeDecorator

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

# Any UPDATE or DELETE that reaches the database for the ledger, whatever produced it.
_LEDGER_WRITE = re.compile(r'^\s*(UPDATE\s+"?ledger_entries"?|DELETE\s+FROM\s+"?ledger_entries"?)\b', re.IGNORECASE)


class LedgerAppendOnlyError(RuntimeError):
    """ledger_entries only grows; a correction is a new refund row."""


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator):
    """Stores naive UTC, returns aware UTC; SQLite has no time zones."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime given to a UTC column")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


def lock_account(db: Session, user_id: int) -> None:
    """Serialize account mutations across workers, on SQLite as well as PostgreSQL.

    Call before reading admission state, and hold until commit. A no-op UPDATE also
    acquires SQLite's write lock, where SELECT FOR UPDATE would do nothing.
    """
    from .models import User

    with db.no_autoflush:
        db.execute(update(User).where(User.id == user_id).values(session_version=User.session_version)
                   .execution_options(synchronize_session=False))


def make_engine(database_url: str) -> Engine:
    if database_url.startswith("sqlite"):
        # File-backed SQLite can open a short-lived connection for background work even when all
        # request handlers are waiting for the event loop to finish their transactions.
        on_disk = database_url.startswith("sqlite:///") and ":memory:" not in database_url
        options = {"poolclass": NullPool} if on_disk else {}
        engine = create_engine(database_url, connect_args={"check_same_thread": False, "timeout": 30}, **options)

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()
    else:
        # The last line of defence: a lock somebody forgot to release costs one request ten seconds, not the server.
        engine = create_engine(database_url, pool_pre_ping=True, connect_args={"options": "-c lock_timeout=10s"})

    @event.listens_for(engine, "before_cursor_execute")
    def _guard_ledger(_conn, _cursor, statement, _params, _context, _executemany) -> None:
        if _LEDGER_WRITE.match(statement):
            raise LedgerAppendOnlyError("ledger_entries is append-only")

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def get_db(request: Request) -> AsyncIterator[Session]:
    """FastAPI dependency. Endpoints commit explicitly; anything left uncommitted is rolled back.

    A coroutine, so that a refusal lets go of the account's lock before the event loop does anything else. Rolled back
    in a worker thread, it waited for its turn on a loop that could already be waiting for that very lock.
    """
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def releases_lock(endpoint: Callable) -> Callable:
    """For what takes ``lock_account`` on the request's session and can end without a commit.

    ``get_db`` ends after the answer is sent, and a plain ``def`` ends in a worker thread with the event loop still to
    hear about it. A machine's event for the same account can come in between: handled on the loop, it would wait for
    the lock there, and nothing could release it any more. So the lock goes with the function itself.
    """
    signature = inspect.signature(endpoint, eval_str=True)

    if inspect.iscoroutinefunction(endpoint):
        @wraps(endpoint)
        async def released(*args, **kwargs):
            try:
                return await endpoint(*args, **kwargs)
            finally:
                signature.bind(*args, **kwargs).arguments["db"].rollback()
    else:
        @wraps(endpoint)
        def released(*args, **kwargs):
            try:
                return endpoint(*args, **kwargs)
            finally:
                signature.bind(*args, **kwargs).arguments["db"].rollback()

    # FastAPI reads the parameters from here: resolved, since their names mean nothing in this module.
    released.__signature__ = signature
    return released


def alembic_config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def upgrade(database_url: str) -> None:
    if database_url.startswith("sqlite:///"):
        Path(database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(database_url), "head")
