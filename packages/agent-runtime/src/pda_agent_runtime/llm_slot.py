import errno
import os
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_SCHEMA_VERSION = 2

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
    started_at: str | None
    updated_at: str | None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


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


class _LockedSlot:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def claim(self, request_id: UUID) -> int | None:
        now = _utc_now()
        row = self._connection.execute(
            """
            UPDATE slot
               SET request_id = ?,
                   owner_epoch = owner_epoch + 1,
                   lifecycle_state = 'active',
                   unknown_reason = NULL,
                   started_at = ?,
                   updated_at = ?
             WHERE singleton = 1
               AND request_id IS NULL
               AND lifecycle_state = 'idle'
            RETURNING owner_epoch
            """,
            (str(request_id), now, now),
        ).fetchone()
        return int(row[0]) if row is not None else None

    def mark_unknown(
        self,
        request_id: UUID,
        reason: str,
        *,
        expected_epoch: int | None = None,
    ) -> None:
        now = _utc_now()
        clean_reason = reason.strip()[:120] or "unknown"
        if expected_epoch is not None:
            changed = self._connection.execute(
                """
                UPDATE slot
                   SET lifecycle_state = 'unknown',
                       unknown_reason = ?,
                       updated_at = ?
                 WHERE singleton = 1
                   AND request_id = ?
                   AND owner_epoch = ?
                """,
                (clean_reason, now, str(request_id), expected_epoch),
            )
        else:
            changed = self._connection.execute(
                """
                UPDATE slot
                   SET lifecycle_state = 'unknown',
                       unknown_reason = ?,
                       updated_at = ?
                 WHERE singleton = 1
                   AND request_id = ?
                """,
                (clean_reason, now, str(request_id)),
            )
        if changed.rowcount != 1:
            raise LLMSlotUnavailable("The durable LLM slot has a different owner")

    def release(self, request_id: UUID, *, expected_epoch: int | None = None) -> None:
        now = _utc_now()
        if expected_epoch is not None:
            changed = self._connection.execute(
                """
                UPDATE slot
                   SET request_id = NULL,
                       lifecycle_state = 'idle',
                       unknown_reason = NULL,
                       started_at = NULL,
                       updated_at = ?
                 WHERE singleton = 1
                   AND request_id = ?
                   AND owner_epoch = ?
                """,
                (now, str(request_id), expected_epoch),
            )
        else:
            changed = self._connection.execute(
                """
                UPDATE slot
                   SET request_id = NULL,
                       lifecycle_state = 'idle',
                       unknown_reason = NULL,
                       started_at = NULL,
                       updated_at = ?
                 WHERE singleton = 1
                   AND request_id = ?
                """,
                (now, str(request_id)),
            )
        if changed.rowcount != 1:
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
        changed = self._connection.execute(
            """
            UPDATE slot
               SET request_id = NULL,
                   owner_epoch = owner_epoch + 1,
                   lifecycle_state = 'idle',
                   unknown_reason = NULL,
                   started_at = NULL,
                   updated_at = ?
             WHERE singleton = 1
               AND request_id = ?
               AND owner_epoch = ?
               AND lifecycle_state IN ('unknown', 'active')
            """,
            (now, str(request_id), expected_epoch),
        )
        if changed.rowcount != 1:
            raise LLMSlotUnavailable(
                "Slot request ID or owner epoch does not match for operator release"
            )
        return self.state()

    def request_id(self) -> UUID | None:
        return self.state().request_id

    def state(self) -> SlotState:
        row = self._connection.execute(
            """
            SELECT subscription_id, request_id, owner_epoch, lifecycle_state,
                   unknown_reason, started_at, updated_at
              FROM slot
             WHERE singleton = 1
            """
        ).fetchone()
        if row is None:
            raise LLMSlotUnavailable("The durable LLM slot record is missing")
        lifecycle = row[3]
        if lifecycle not in ("idle", "active", "unknown"):
            raise LLMSlotUnavailable("Unsupported LLM slot lifecycle state")
        return SlotState(
            subscription_id=UUID(row[0]),
            request_id=UUID(row[1]) if row[1] is not None else None,
            owner_epoch=int(row[2]),
            lifecycle_state=lifecycle,
            unknown_reason=row[4],
            started_at=row[5],
            updated_at=row[6],
        )


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    now = _utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "ALTER TABLE slot ADD COLUMN owner_epoch INTEGER NOT NULL DEFAULT 0"
        )
        connection.execute(
            "ALTER TABLE slot ADD COLUMN lifecycle_state TEXT NOT NULL DEFAULT 'idle'"
        )
        connection.execute("ALTER TABLE slot ADD COLUMN unknown_reason TEXT")
        connection.execute("ALTER TABLE slot ADD COLUMN started_at TEXT")
        connection.execute("ALTER TABLE slot ADD COLUMN updated_at TEXT")
        connection.execute(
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
                   updated_at = ?
             WHERE singleton = 1
            """,
            (now,),
        )
        connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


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

    @classmethod
    def initialize(cls, directory: Path, *, subscription_id: UUID) -> LLMSlotStore:
        """Provision a new directory once, before this subscription starts work."""
        store = cls(directory, subscription_id=subscription_id)
        store._directory.mkdir(mode=0o700)
        store._lock_path.touch(mode=0o600, exist_ok=False)
        now = _utc_now()
        with closing(sqlite3.connect(store._db_path, autocommit=True)) as connection:
            connection.execute("PRAGMA synchronous = EXTRA")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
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
                """)
            connection.execute(
                """
                INSERT INTO slot (singleton, subscription_id, owner_epoch, lifecycle_state, updated_at)
                VALUES (1, ?, 0, 'idle', ?)
                """,
                (str(subscription_id), now),
            )
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            connection.execute("COMMIT")
        return store

    @contextmanager
    def _open(self) -> Generator[_LockedSlot]:
        # Read/write mode allows SQLite to recover a hot journal. It never
        # creates an empty database when existing state is unavailable.
        uri = f"{self._db_path.as_uri()}?mode=rw"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=0, autocommit=True)
        ) as connection:
            connection.execute("PRAGMA synchronous = EXTRA")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                _migrate_v1_to_v2(connection)
            elif version != _SCHEMA_VERSION:
                raise LLMSlotUnavailable("Unsupported LLM slot schema version")
            identity = connection.execute(
                "SELECT subscription_id FROM slot WHERE singleton = 1"
            ).fetchone()
            if identity != (str(self._subscription_id),):
                raise LLMSlotUnavailable("The LLM slot subscription does not match")
            yield _LockedSlot(connection)

    def request_id(self) -> UUID | None:
        with self._open() as slot:
            return slot.request_id()

    def state(self) -> SlotState:
        with self._open() as slot:
            return slot.state()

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
    def locked(self) -> Generator[_LockedSlot | None]:
        """Hold exclusive access during submission or termination confirmation."""
        with (
            self._lock_path.open("r+b", buffering=0) as lock_file,
            _exclusive_lock(lock_file.fileno()) as acquired,
        ):
            if not acquired:
                yield None
                return
            with self._open() as slot:
                yield slot
