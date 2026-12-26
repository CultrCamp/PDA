"""Regression tests for PostgresChat.worker_lock session advisory lock handling."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from pda_persistence import postgres as postgres_module
from pda_persistence.chat import ChatUnavailable
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.settings import ChatCipher


def _cipher() -> ChatCipher:
    return ChatCipher({1: bytes(range(32))}, 1)


async def _warm_pool(engine: AsyncEngine, count: int) -> None:
    connections = []
    try:
        for _ in range(count):
            connection = await engine.connect()
            connections.append(connection)
            await connection.execute(select(1))
            await connection.commit()
    finally:
        for connection in reversed(connections):
            await connection.close()


def _is_advisory_statement(statement: str) -> bool:
    return "advisory_lock" in statement or "advisory_unlock" in statement


def test_worker_lock_uses_one_connection_for_acquire_and_unlock(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_single_connection(postgres_dsn))


async def _exercise_single_connection(dsn: str) -> None:
    engine = create_engine(dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    chat = PostgresChat(sessions, _cipher())
    checkouts: list[int] = []
    lock_connections: list[tuple[str, int]] = []

    def on_checkout(dbapi_connection, connection_record, connection_proxy) -> None:
        checkouts.append(id(dbapi_connection))

    def on_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if _is_advisory_statement(statement):
            lock_connections.append((statement, id(conn.connection.dbapi_connection)))

    event.listen(engine.sync_engine, "checkout", on_checkout)
    event.listen(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
    try:
        await _warm_pool(engine, 2)
        checkouts.clear()
        lock_connections.clear()
        async with chat.worker_lock() as acquired:
            assert acquired is True
        assert len(checkouts) == 1
        assert len(lock_connections) == 2
        assert "pg_try_advisory_lock" in lock_connections[0][0]
        assert "pg_advisory_unlock" in lock_connections[1][0]
        assert lock_connections[0][1] == lock_connections[1][1] == checkouts[0]
    finally:
        event.remove(engine.sync_engine, "checkout", on_checkout)
        event.remove(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
        await engine.dispose()


def test_worker_lock_repeated_cycles_with_concurrent_pool_activity(
    postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio.run(_exercise_repeated_cycles(postgres_dsn, caplog))


async def _exercise_repeated_cycles(dsn: str, caplog: pytest.LogCaptureFixture) -> None:
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    chat = PostgresChat(sessions, _cipher())
    stop = asyncio.Event()
    lock_connections: list[tuple[str, int]] = []

    def on_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if _is_advisory_statement(statement):
            lock_connections.append((statement, id(conn.connection.dbapi_connection)))

    async def background_queries() -> None:
        while not stop.is_set():
            async with sessions() as session, session.begin():
                await session.execute(select(1))
            await asyncio.sleep(0)

    event.listen(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
    task = asyncio.create_task(background_queries())
    try:
        with caplog.at_level(logging.WARNING, logger="pda_persistence.postgres"):
            for _ in range(8):
                start = len(lock_connections)
                async with chat.worker_lock() as acquired:
                    assert acquired is True
                    # Interleave a query on another pooled connection while the
                    # session advisory lock is held.
                    async with sessions() as session, session.begin():
                        await session.execute(select(1))
                    await asyncio.sleep(0)
                cycle_locks = lock_connections[start:]
                assert len(cycle_locks) == 2
                assert "pg_try_advisory_lock" in cycle_locks[0][0]
                assert "pg_advisory_unlock" in cycle_locks[1][0]
                assert cycle_locks[0][1] == cycle_locks[1][1]
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
        stop.set()
        await task
        await engine.dispose()
    assert "chat_worker_lock_unavailable" not in caplog.text
    assert "chat_worker_lock_release_failed" not in caplog.text


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
def test_worker_lock_unlocks_same_connection_when_body_raises(
    postgres_dsn: str, error_type: type[BaseException]
) -> None:
    asyncio.run(_exercise_body_error(postgres_dsn, error_type))


async def _exercise_body_error(dsn: str, error_type: type[BaseException]) -> None:
    engine = create_engine(dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    chat = PostgresChat(sessions, _cipher())
    checkouts: list[int] = []
    lock_connections: list[int] = []

    def on_checkout(dbapi_connection, connection_record, connection_proxy) -> None:
        checkouts.append(id(dbapi_connection))

    def on_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if _is_advisory_statement(statement):
            lock_connections.append(id(conn.connection.dbapi_connection))

    event.listen(engine.sync_engine, "checkout", on_checkout)
    event.listen(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
    try:
        await _warm_pool(engine, 2)
        checkouts.clear()
        lock_connections.clear()
        with pytest.raises(error_type, match="synthetic body failure"):
            async with chat.worker_lock() as acquired:
                assert acquired is True
                raise error_type("synthetic body failure")
        assert len(checkouts) == 1
        assert len(lock_connections) == 2
        assert lock_connections[0] == lock_connections[1] == checkouts[0]
        async with chat.worker_lock() as acquired:
            assert acquired is True
    finally:
        event.remove(engine.sync_engine, "checkout", on_checkout)
        event.remove(engine.sync_engine, "before_cursor_execute", on_cursor_execute)
        await engine.dispose()


@pytest.mark.parametrize("error_type", [TimeoutError, OSError])
def test_worker_lock_propagates_body_connection_errors(
    postgres_dsn: str, error_type: type[BaseException]
) -> None:
    asyncio.run(_exercise_body_error(postgres_dsn, error_type))


class _FakeConnection:
    def __init__(
        self,
        *,
        acquired: bool = True,
        unlock_result: bool = True,
        fail_on: str | None = None,
        failure: BaseException | None = None,
        fail_commit_on: int | None = None,
    ) -> None:
        self.acquired = acquired
        self.unlock_result = unlock_result
        self.fail_on = fail_on
        self.failure = failure
        self.fail_commit_on = fail_commit_on
        self.scalar_calls = 0
        self.commits = 0
        self.invalidated = False

    async def scalar(self, statement: object) -> bool:
        self.scalar_calls += 1
        if self.scalar_calls == 1:
            return self.acquired
        if self.fail_on == "unlock":
            assert self.failure is not None
            raise self.failure
        return self.unlock_result

    async def commit(self) -> None:
        self.commits += 1
        if self.fail_on == "commit" and self.commits == 2:
            assert self.failure is not None
            raise self.failure
        if self.fail_commit_on == self.commits:
            assert self.failure is not None
            raise self.failure

    async def invalidate(self) -> None:
        self.invalidated = True


def _patch_connection(
    monkeypatch: pytest.MonkeyPatch, connection: _FakeConnection
) -> None:
    @asynccontextmanager
    async def fake_scope(factory: Any) -> AsyncGenerator[_FakeConnection]:
        yield connection

    monkeypatch.setattr(postgres_module, "connection_scope", fake_scope)


@pytest.mark.parametrize(
    ("fail_on", "failure"),
    [
        ("unlock", RuntimeError("synthetic unlock failure")),
        ("commit", RuntimeError("synthetic commit failure")),
        ("unlock", asyncio.CancelledError()),
    ],
)
def test_worker_lock_invalidates_connection_when_unlock_fails(
    monkeypatch: pytest.MonkeyPatch, fail_on: str, failure: BaseException
) -> None:
    asyncio.run(_exercise_unlock_failure(monkeypatch, fail_on, failure))


async def _exercise_unlock_failure(
    monkeypatch: pytest.MonkeyPatch,
    fail_on: str,
    failure: BaseException,
) -> None:
    connection = _FakeConnection(fail_on=fail_on, failure=failure)
    _patch_connection(monkeypatch, connection)
    chat = PostgresChat(cast(Any, object()), _cipher())
    with pytest.raises(type(failure)):
        async with chat.worker_lock() as acquired:
            assert acquired is True
    assert connection.invalidated is True
    assert connection.scalar_calls == 2
    assert connection.commits == (1 if fail_on == "unlock" else 2)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (RuntimeError("synthetic acquire commit failure"), RuntimeError),
        (SQLAlchemyError("synthetic acquire commit failure"), ChatUnavailable),
    ],
)
def test_worker_lock_invalidates_connection_when_acquire_commit_fails(
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    expected: type[BaseException],
) -> None:
    asyncio.run(_exercise_acquire_commit_failure(monkeypatch, failure, expected))


async def _exercise_acquire_commit_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    expected: type[BaseException],
) -> None:
    connection = _FakeConnection(fail_commit_on=1, failure=failure)
    _patch_connection(monkeypatch, connection)
    chat = PostgresChat(cast(Any, object()), _cipher())
    with pytest.raises(expected):
        async with chat.worker_lock() as acquired:
            assert acquired is True
    assert connection.invalidated is True
    assert connection.scalar_calls == 1
    assert connection.commits == 1


def test_worker_lock_logs_when_unlock_reports_not_held(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio.run(_exercise_falsy_unlock(monkeypatch, caplog))


async def _exercise_falsy_unlock(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    connection = _FakeConnection(unlock_result=False)
    _patch_connection(monkeypatch, connection)
    chat = PostgresChat(cast(Any, object()), _cipher())
    with caplog.at_level(logging.WARNING, logger="pda_persistence.postgres"):
        async with chat.worker_lock() as acquired:
            assert acquired is True
    assert connection.invalidated is False
    assert connection.commits == 2
    assert "chat_worker_lock_release_failed lock=8162291" in caplog.text


def test_worker_lock_skips_unlock_when_not_acquired(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio.run(_exercise_not_acquired(monkeypatch, caplog))


async def _exercise_not_acquired(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    connection = _FakeConnection(acquired=False)
    _patch_connection(monkeypatch, connection)
    chat = PostgresChat(cast(Any, object()), _cipher())
    with caplog.at_level(logging.WARNING, logger="pda_persistence.postgres"):
        async with chat.worker_lock() as acquired:
            assert acquired is False
    assert connection.scalar_calls == 1
    assert connection.commits == 1
    assert connection.invalidated is False
    assert "chat_worker_lock_unavailable lock=8162291" in caplog.text
