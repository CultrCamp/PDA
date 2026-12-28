"""Durable single-slot store backed by an isolated SQLAlchemy async SQLite engine.

The public API stays synchronous (the gateway is synchronous around the slot),
so each operation runs on a shared background event loop thread (ADR-023).
The OS lock file still serializes live gateway processes, and the SQLite record
survives lock release and process death.
"""

import asyncio
import errno
import logging
import os
import shutil
import threading
from collections.abc import Coroutine, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_SCHEMA_VERSION = 2
logger = logging.getLogger(__name__)

type SlotLifecycle = Literal["idle", "active", "unknown"]


class LLMSlotUnavailable(RuntimeError):
    """The durable slot is missing, invalid, or belongs to another subscription."""


@dataclass(frozen=True, slots=True)
class SlotState:
    subscription_id: UUID
    request_id: UUID | None
    owner_epoch: int
    lifecycle_state: SlotLifecycle
    unknown_reason: str | None
    started_at: datetime | None
    updated_at: datetime | None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_ts(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    return datetime.fromisoformat(raw)


def _state_from_row(row: Mapping[str, Any]) -> SlotState:
    lifecycle = row["lifecycle_state"]
    if lifecycle not in ("idle", "active", "unknown"):
        raise LLMSlotUnavailable("Unsupported LLM slot lifecycle state")
    return SlotState(
        subscription_id=UUID(row["subscription_id"]),
        request_id=(UUID(row["request_id"]) if row["request_id"] is not None else None),
        owner_epoch=int(row["owner_epoch"]),
        lifecycle_state=lifecycle,
        unknown_reason=row["unknown_reason"],
        started_at=_parse_ts(row["started_at"]),
        updated_at=_parse_ts(row["updated_at"]),
    )


@contextmanager
def _exclusive_lock(fd: int) -> Generator[bool]:
    try:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
            raise
        yield False
        return

    try:
        yield True
    finally:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)


metadata = MetaData()

slot_table = Table(
    "slot",
    metadata,
    Column("singleton", Integer, primary_key=True),
    Column("subscription_id", String, nullable=False),
    Column("request_id", String),
    Column("owner_epoch", Integer, nullable=False, server_default=text("0")),
    Column("lifecycle_state", String, nullable=False, server_default=text("'idle'")),
    Column("unknown_reason", Text),
    Column("started_at", Text),
    Column("updated_at", Text),
)


_shared_loop: asyncio.AbstractEventLoop | None = None
_shared_loop_thread: threading.Thread | None = None
_shared_loop_lock = threading.Lock()


def _event_loop() -> asyncio.AbstractEventLoop:
    """Return the process-wide background event loop for SQLite slot access."""
    global _shared_loop, _shared_loop_thread
    with _shared_loop_lock:
        if _shared_loop is not None:
            return _shared_loop
        loop = asyncio.new_event_loop()
        started = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(loop)
            started.set()
            loop.run_forever()

        thread = threading.Thread(target=run, name="llm-slot-loop", daemon=True)
        thread.start()
        started.wait()
        _shared_loop = loop
        _shared_loop_thread = thread
        return loop


class _SlotEngine:
    """Owns one aiosqlite engine for the slot, driven by a background loop."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._engine: AsyncEngine | None = None

    async def _engine_for_loop(self) -> AsyncEngine:
        if self._engine is None:
            # mode=rw never creates an empty database when state is unavailable.
            url = (
                f"sqlite+aiosqlite:///file:{self._db_path.as_posix()}"
                "?mode=rw&uri=true&timeout=0"
            )
            self._engine = create_async_engine(
                url,
                poolclass=NullPool,
                connect_args={"timeout": 0},
            )
        return self._engine

    def run(self, coroutine: Coroutine[Any, Any, Any]) -> Any:
        loop = _event_loop()
        future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        return future.result()

    async def dispose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None

    def close(self) -> None:
        if self._engine is None:
            return
        loop = _event_loop()
        try:
            asyncio.run_coroutine_threadsafe(self.dispose(), loop).result(timeout=5)
        except Exception:
            logger.warning("llm_slot_dispose_failed", exc_info=True)


class _LockedSlot:
    def __init__(self, runner: _SlotEngine) -> None:
        self._runner = runner

    @staticmethod
    def _owner_conditions(request_id: UUID, expected_epoch: int | None) -> list:
        conditions = [
            slot_table.c.singleton == 1,
            slot_table.c.request_id == str(request_id),
        ]
        if expected_epoch is not None:
            conditions.append(slot_table.c.owner_epoch == expected_epoch)
        return conditions

    async def _rowcount(self, statement) -> int:
        engine = await self._runner._engine_for_loop()
        async with engine.begin() as connection:
            result = await connection.execute(statement)
            return int(result.rowcount or 0)

    async def _claim(self, statement) -> int | None:
        engine = await self._runner._engine_for_loop()
        async with engine.begin() as connection:
            row = (await connection.execute(statement)).first()
            return int(row[0]) if row is not None else None

    def claim(self, request_id: UUID) -> int | None:
        now = _utc_now()
        statement = (
            update(slot_table)
            .where(
                slot_table.c.singleton == 1,
                slot_table.c.request_id.is_(None),
                slot_table.c.lifecycle_state == "idle",
            )
            .values(
                request_id=str(request_id),
                owner_epoch=slot_table.c.owner_epoch + 1,
                lifecycle_state="active",
                unknown_reason=None,
                started_at=now,
                updated_at=now,
            )
            .returning(slot_table.c.owner_epoch)
        )

        return self._runner.run(self._claim(statement))

    def mark_unknown(
        self,
        request_id: UUID,
        reason: str,
        *,
        expected_epoch: int | None = None,
    ) -> None:
        now = _utc_now()
        clean_reason = reason.strip()[:120] or "unknown"
        statement = (
            update(slot_table)
            .where(*self._owner_conditions(request_id, expected_epoch))
            .values(
                lifecycle_state="unknown",
                unknown_reason=clean_reason,
                updated_at=now,
            )
        )
        if self._runner.run(self._rowcount(statement)) != 1:
            raise LLMSlotUnavailable("The durable LLM slot has a different owner")

    def release(self, request_id: UUID, *, expected_epoch: int | None = None) -> None:
        now = _utc_now()
        statement = (
            update(slot_table)
            .where(*self._owner_conditions(request_id, expected_epoch))
            .values(
                request_id=None,
                lifecycle_state="idle",
                unknown_reason=None,
                started_at=None,
                updated_at=now,
            )
        )
        if self._runner.run(self._rowcount(statement)) != 1:
            raise LLMSlotUnavailable("The durable LLM slot has a different owner")

    def operator_release(
        self,
        request_id: UUID,
        *,
        expected_epoch: int,
        reason: str,
    ) -> SlotState:
        if not reason.strip():
            raise ValueError("Operator release requires a non-empty reason")
        now = _utc_now()
        statement = (
            update(slot_table)
            .where(
                slot_table.c.singleton == 1,
                slot_table.c.request_id == str(request_id),
                slot_table.c.owner_epoch == expected_epoch,
                slot_table.c.lifecycle_state.in_(("unknown", "active")),
            )
            .values(
                request_id=None,
                owner_epoch=slot_table.c.owner_epoch + 1,
                lifecycle_state="idle",
                unknown_reason=None,
                started_at=None,
                updated_at=now,
            )
        )

        if self._runner.run(self._rowcount(statement)) != 1:
            raise LLMSlotUnavailable(
                "Slot request ID or owner epoch does not match for operator release"
            )
        return self.state()

    def request_id(self) -> UUID | None:
        return self.state().request_id

    def state(self) -> SlotState:
        async def run() -> SlotState:
            engine = await self._runner._engine_for_loop()
            async with engine.connect() as connection:
                row = (
                    (
                        await connection.execute(
                            slot_table.select().where(slot_table.c.singleton == 1)
                        )
                    )
                    .mappings()
                    .first()
                )
            if row is None:
                raise LLMSlotUnavailable("The durable LLM slot record is missing")
            return _state_from_row(row)

        return self._runner.run(run())


async def _migrate_v1_to_v2(connection: AsyncConnection) -> None:
    now = _utc_now()
    await connection.execute(
        text("ALTER TABLE slot ADD COLUMN owner_epoch INTEGER NOT NULL DEFAULT 0")
    )
    await connection.execute(
        text("ALTER TABLE slot ADD COLUMN lifecycle_state TEXT NOT NULL DEFAULT 'idle'")
    )
    await connection.execute(text("ALTER TABLE slot ADD COLUMN unknown_reason TEXT"))
    await connection.execute(text("ALTER TABLE slot ADD COLUMN started_at TEXT"))
    await connection.execute(text("ALTER TABLE slot ADD COLUMN updated_at TEXT"))
    await connection.execute(
        text(
            """
            UPDATE slot
               SET lifecycle_state = CASE
                     WHEN request_id IS NULL THEN 'idle'
                     ELSE 'unknown'
                   END,
                   unknown_reason = CASE
                     WHEN request_id IS NULL THEN NULL
                     ELSE 'migrated_inflight'
                   END,
                   owner_epoch = CASE
                     WHEN request_id IS NULL THEN 0
                     ELSE 1
                   END,
                   updated_at = :now
             WHERE singleton = 1
            """
        ),
        {"now": now},
    )
    await connection.execute(text(f"PRAGMA user_version = {_SCHEMA_VERSION}"))


class LLMSlotStore:
    """One slot per subscription in a stable, assistant-local directory.

    All gateway processes for the same subscription must open this directory
    with the same subscription UUID. The OS lock serializes live operations.
    The SQLite record survives lock release and process death.
    """

    def __init__(self, directory: Path, *, subscription_id: UUID) -> None:
        self._directory = directory.resolve()
        self._db_path = self._directory / "slot.sqlite3"
        self._lock_path = self._directory / "slot.lock"
        self._subscription_id = subscription_id
        self._engine = _SlotEngine(self._db_path)

    @classmethod
    def initialize(cls, directory: Path, *, subscription_id: UUID) -> LLMSlotStore:
        """Provision a new directory once, before this subscription starts work."""
        target = directory.resolve()
        if target.exists():
            raise FileExistsError(f"LLM slot directory already exists: {target}")
        staging = target.parent / f".{target.name}.init-{uuid4().hex}"
        try:
            staging.mkdir(mode=0o700)
            staging_store = cls(staging, subscription_id=subscription_id)
            staging_store._lock_path.touch(mode=0o600, exist_ok=False)
            now = _utc_now()
            # A fresh file is created through a temporary engine that allows creation.
            create_url = f"sqlite+aiosqlite:///{staging_store._db_path.as_posix()}"
            engine = create_async_engine(create_url, poolclass=NullPool)
            try:
                staging_store._engine.run(
                    _initialize_schema(engine, subscription_id, now)
                )
            finally:
                staging_store._engine.run(engine.dispose())
            staging_store._engine.close()
            staging.rename(target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return cls(target, subscription_id=subscription_id)

    async def _ensure_schema(self, connection: AsyncConnection) -> None:
        version = int(
            (await connection.execute(text("PRAGMA user_version"))).scalar_one()
        )
        if version == _SCHEMA_VERSION:
            return
        if version != 1:
            raise LLMSlotUnavailable("Unsupported LLM slot schema version")
        await connection.rollback()
        engine = await self._engine._engine_for_loop()
        async with engine.begin() as migration:
            await _migrate_v1_to_v2(migration)

    async def _load_state(self) -> SlotState:
        # One connection reads schema version, subscription identity and row.
        # mode=rw allows SQLite to recover a hot journal. It never creates an
        # empty database when existing state is unavailable.
        engine = await self._engine._engine_for_loop()
        async with engine.connect() as connection:
            await self._ensure_schema(connection)
            row = (
                (
                    await connection.execute(
                        slot_table.select().where(slot_table.c.singleton == 1)
                    )
                )
                .mappings()
                .first()
            )
        if row is None or row["subscription_id"] != str(self._subscription_id):
            raise LLMSlotUnavailable("The LLM slot subscription does not match")
        return _state_from_row(row)

    async def _prepare(self) -> None:
        engine = await self._engine._engine_for_loop()
        async with engine.connect() as connection:
            await self._ensure_schema(connection)
            row = (
                await connection.execute(
                    text("SELECT subscription_id FROM slot WHERE singleton = 1")
                )
            ).first()
        identity = row[0] if row is not None else None
        if identity != str(self._subscription_id):
            raise LLMSlotUnavailable("The LLM slot subscription does not match")

    def request_id(self) -> UUID | None:
        return self.state().request_id

    def state(self) -> SlotState:
        return self._engine.run(self._load_state())

    def inspect(self) -> SlotState:
        """Inspect slot state and reclassify crash-orphaned active slots as unknown."""
        with self._lock() as acquired:
            if not acquired:
                # A live gateway process currently holds the exclusive OS lock.
                return self.state()
            return self._engine.run(self._inspect_locked())

    async def _inspect_locked(self) -> SlotState:
        current = await self._load_state()
        if current.lifecycle_state == "active" and current.request_id is not None:
            engine = await self._engine._engine_for_loop()
            statement = (
                update(slot_table)
                .where(
                    slot_table.c.singleton == 1,
                    slot_table.c.request_id == str(current.request_id),
                    slot_table.c.owner_epoch == current.owner_epoch,
                )
                .values(
                    lifecycle_state="unknown",
                    unknown_reason="owner_process_dead",
                    updated_at=_utc_now(),
                )
            )
            async with engine.begin() as connection:
                result = await connection.execute(statement)
                if int(result.rowcount or 0) != 1:
                    raise LLMSlotUnavailable(
                        "The durable LLM slot has a different owner"
                    )
            return await self._load_state()
        return current

    def operator_release(
        self,
        request_id: UUID,
        *,
        expected_epoch: int,
        reason: str,
    ) -> SlotState:
        """Explicitly release an unconfirmed/crashed slot when no live owner holds the OS lock."""
        with self.locked() as slot:
            if slot is None:
                raise LLMSlotUnavailable(
                    "Cannot release slot while a live gateway process owns the lock"
                )
            return slot.operator_release(
                request_id, expected_epoch=expected_epoch, reason=reason
            )

    @contextmanager
    def _lock(self) -> Generator[bool]:
        with (
            self._lock_path.open("r+b", buffering=0) as lock_file,
            _exclusive_lock(lock_file.fileno()) as acquired,
        ):
            yield acquired

    @contextmanager
    def locked(self) -> Generator[_LockedSlot | None]:
        """Hold exclusive access during submission or termination confirmation."""
        with self._lock() as acquired:
            if not acquired:
                yield None
                return
            self._engine.run(self._prepare())
            yield _LockedSlot(self._engine)

    def close(self) -> None:
        """Release the private event loop thread (used by tests and shutdown)."""
        self._engine.close()


async def _initialize_schema(
    engine: AsyncEngine, subscription_id: UUID, now: str
) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("PRAGMA synchronous = EXTRA"))
        await connection.commit()
        await connection.execute(text("BEGIN IMMEDIATE"))
        await connection.execute(
            text(
                """
                CREATE TABLE slot (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    subscription_id TEXT NOT NULL,
                    request_id TEXT,
                    owner_epoch INTEGER NOT NULL DEFAULT 0 CHECK (owner_epoch >= 0),
                    lifecycle_state TEXT NOT NULL DEFAULT 'idle'
                        CHECK (lifecycle_state IN ('idle', 'active', 'unknown')),
                    unknown_reason TEXT,
                    started_at TEXT,
                    updated_at TEXT
                ) STRICT
                """
            )
        )
        await connection.execute(
            text(
                """
                INSERT INTO slot (singleton, subscription_id, owner_epoch, lifecycle_state, updated_at)
                VALUES (1, :subscription_id, 0, 'idle', :now)
                """
            ),
            {"subscription_id": str(subscription_id), "now": now},
        )
        await connection.execute(text(f"PRAGMA user_version = {_SCHEMA_VERSION}"))
        await connection.commit()


__all__ = [
    "LLMSlotStore",
    "LLMSlotUnavailable",
    "SlotLifecycle",
    "SlotState",
]
