import errno
import os
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_SCHEMA_VERSION = 1


class LLMSlotUnavailable(RuntimeError):
    """The durable slot is missing, invalid, or belongs to another subscription."""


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

    def claim(self, request_id: UUID) -> bool:
        changed = self._connection.execute(
            "UPDATE slot SET request_id = ? WHERE singleton = 1 AND request_id IS NULL",
            (str(request_id),),
        )
        return changed.rowcount == 1

    def release(self, request_id: UUID) -> None:
        changed = self._connection.execute(
            "UPDATE slot SET request_id = NULL WHERE singleton = 1 AND request_id = ?",
            (str(request_id),),
        )
        if changed.rowcount != 1:
            raise LLMSlotUnavailable("The durable LLM slot has a different owner")

    def request_id(self) -> UUID | None:
        row = self._connection.execute(
            "SELECT request_id FROM slot WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise LLMSlotUnavailable("The durable LLM slot record is missing")
        return UUID(row[0]) if row[0] is not None else None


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
        with closing(sqlite3.connect(store._db_path, autocommit=True)) as connection:
            connection.execute("PRAGMA synchronous = EXTRA")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                CREATE TABLE slot (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    subscription_id TEXT NOT NULL,
                    request_id TEXT
                ) STRICT
                """)
            connection.execute(
                "INSERT INTO slot (singleton, subscription_id) VALUES (1, ?)",
                (str(subscription_id),),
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
            if version != _SCHEMA_VERSION:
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
