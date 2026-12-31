"""Shared PostgreSQL engine and session factory boundary (ADR-023)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

_ASYNC_PREFIX = "postgresql+asyncpg://"


_LIBPQ_ONLY_PARAMS = frozenset({"sslmode", "channel_binding", "gssencmode"})


def asyncpg_url(dsn: str) -> str:
    """Return a SQLAlchemy asyncpg URL for a libpq/asyncpg style DSN.

    libpq-only query parameters (for example ``sslmode=disable`` used by the
    PGlite test server) are stripped because SQLAlchemy forwards URL query
    values to asyncpg as keyword arguments.
    """
    if dsn.startswith("postgresql+asyncpg://"):
        url = dsn
    elif dsn.startswith("postgresql://"):
        url = _ASYNC_PREFIX + dsn.removeprefix("postgresql://")
    elif dsn.startswith("postgres://"):
        url = _ASYNC_PREFIX + dsn.removeprefix("postgres://")
    else:
        raise ValueError("PostgreSQL DSN must start with postgresql:// or postgres://")
    if "?" not in url:
        return url
    base, _, query = url.partition("?")
    kept = [
        part
        for part in query.split("&")
        if part and part.split("=", 1)[0] not in _LIBPQ_ONLY_PARAMS
    ]
    return f"{base}?{'&'.join(kept)}" if kept else base


def asyncpg_connect_args(dsn: str) -> dict[str, Any]:
    """Convert libpq-only query parameters (``sslmode`` etc.) to asyncpg args.

    PGlite requires ``sslmode=disable`` in the DSN while asyncpg rejects it as a
    keyword argument and instead expects ``ssl=False``.
    """
    if "?" not in dsn:
        return {}
    _, _, query = dsn.partition("?")
    params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
    sslmode = params.pop("sslmode", None)
    args: dict[str, Any] = {}
    if sslmode is not None:
        args["ssl"] = False if sslmode == "disable" else sslmode
    return args


def create_engine(
    dsn: str,
    *,
    pool_size: int = 8,
    pool_timeout: float = 3.0,
    command_timeout: float = 3.0,
    utc: bool = True,
) -> AsyncEngine:
    """Create the shared async engine with the previous pool limits and timeouts."""
    connect_args: dict[str, Any] = {"timeout": pool_timeout}
    connect_args.update(asyncpg_connect_args(dsn))
    if command_timeout is not None:
        connect_args["command_timeout"] = command_timeout
    if utc:
        connect_args["server_settings"] = {"timezone": "UTC"}
    return create_async_engine(
        asyncpg_url(dsn),
        pool_size=pool_size,
        max_overflow=0,
        pool_timeout=pool_timeout,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def create_null_pool_engine(
    dsn: str, *, timeout: float = 3.0, command_timeout: float | None = 30.0
) -> AsyncEngine:
    """Engine for one-shot tooling such as migrations or bootstrap."""
    connect_args: dict[str, Any] = {"timeout": timeout}
    connect_args.update(asyncpg_connect_args(dsn))
    if command_timeout is not None:
        connect_args["command_timeout"] = command_timeout
    return create_async_engine(
        asyncpg_url(dsn),
        poolclass=NullPool,
        connect_args=connect_args,
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    """One session per operation; transaction boundaries stay explicit."""
    session = factory()
    try:
        yield session
    finally:
        await session.close()


@asynccontextmanager
async def connection_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncConnection]:
    """Hold one pooled connection across an operation.

    Session-level PostgreSQL advisory locks belong to the underlying database
    connection and survive COMMIT/ROLLBACK, so acquiring and releasing them
    must use the same checked-out connection rather than separate sessions.
    """
    bind = factory.kw.get("bind")
    if not isinstance(bind, AsyncEngine):
        raise TypeError("connection_scope requires an AsyncEngine-bound factory")
    async with bind.connect() as connection:
        yield connection


def affected_rows(result: Any) -> int:
    """Return the row count for a DML result without relying on result typing."""
    count = getattr(result, "rowcount", None)
    return int(count) if count is not None else 0


def is_unique_violation(error: BaseException) -> bool:
    orig = getattr(error, "orig", error)
    return _sqlstate(orig) == "23505"


def is_check_violation(error: BaseException) -> bool:
    return _sqlstate(getattr(error, "orig", error)) == "23514"


def is_foreign_key_violation(error: BaseException) -> bool:
    return _sqlstate(getattr(error, "orig", error)) == "23503"


def constraint_name(error: BaseException) -> str:
    orig = getattr(error, "orig", error)
    name = getattr(orig, "constraint_name", None)
    if name:
        return str(name)
    message = str(orig)
    for marker in ('unique constraint "', 'check constraint "', 'constraint "'):
        index = message.find(marker)
        if index != -1:
            rest = message[index + len(marker) :]
            end = rest.find('"')
            if end != -1:
                return rest[:end]
    return ""


def _sqlstate(error: BaseException) -> str | None:
    for attr in ("sqlstate", "pgcode"):
        value = getattr(error, attr, None)
        if value:
            return str(value)
    return None
