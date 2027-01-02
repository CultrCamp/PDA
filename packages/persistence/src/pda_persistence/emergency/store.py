"""Encrypted local emergency SQLite store and single-writer coordination.

This module implements the local single-writer emergency store described by
FR-19/20 and ADR-008: local filesystem validation, restrictive permissions,
disk-space checks, WAL SQLite with full durability, a schema/key check, epoch
fencing, and a minimal local IPC bridge for non-owning workers.
"""

from __future__ import annotations

import errno
import hmac
import json
import os
import secrets
import shutil
import socket
import sqlite3
import stat
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.schema import (
    EMERGENCY_MIGRATIONS,
    EMERGENCY_MODES,
    EMERGENCY_SCHEMA_VERSION,
    CorruptionDetected,
    EmergencyError,
    EmergencyMeta,
    EphemeralJournalForbidden,
    KeyMismatchError,
    LowDiskError,
    OwnershipUnavailableError,
    PermissionDeniedError,
    SchemaMismatchError,
    StaleEpochError,
    UnsafeFilesystemError,
    VersionConflictError,
    read_emergency_meta,
)

# Compatibility aliases for callers that use the older descriptive names.
EmergencyStoreError = EmergencyError
IntegrityCheckError = CorruptionDetected
UnsafeStoragePathError = UnsafeFilesystemError
WriterLockError = OwnershipUnavailableError
WriterUnavailableError = OwnershipUnavailableError

DEFAULT_MIN_FREE_BYTES = 16 * 1024 * 1024
NETWORK_FILESYSTEM_TYPES = frozenset(
    {
        "nfs",
        "nfs4",
        "cifs",
        "smbfs",
        "smb3",
        "fuse.sshfs",
        "fuse.rclone",
        "9p",
        "ceph",
        "glusterfs",
        "ncpfs",
        "afs",
    }
)

_MAX_IPC_MESSAGE_BYTES = 1024 * 1024
_IPC_TIMEOUT_SECONDS = 5.0
_WINDOWS_REMOTE_DRIVE = 4
_WINDOWS_LOCK_OFFSET = 4096
_LOCK_CONTENTION_ERRNOS = frozenset(
    {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}
)

type FsTypeResolver = Callable[[Path], str | None]
type DiskUsageFn = Callable[[Path], object]
type WriteHandler = Callable[[dict[str, Any]], Any]

_META_UPDATE_COLUMNS = frozenset(
    {
        "mode",
        "owner_epoch",
        "writer_id",
        "last_snapshot_version",
        "last_snapshot_at",
        "last_snapshot_sha256",
        "last_sync_at",
        "journal_sequence",
        "key_version",
        "auth_checked_at",
        "policy_checked_at",
        "settings_checked_at",
        "secret_checked_at",
        "auth_revocation_high_water",
        "updated_at",
    }
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class FenceToken:
    """Single-writer ownership epoch token."""

    owner_epoch: int
    writer_id: str


_LOCK_REGISTRY_GUARD = threading.Lock()
_HELD_LOCK_PATHS: set[str] = set()


def _lock_registry_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=False)))


class WriterLock:
    """Non-blocking OS advisory lock for the emergency single writer."""

    def __init__(self, lock_path: Path | str, writer_id: str | None = None) -> None:
        self._lock_path = Path(lock_path)
        self._fd: int | None = None
        self._metadata: dict[str, Any] | None = None
        self._registry_key: str | None = None
        if writer_id is not None:
            self.acquire(writer_id)

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def is_held(self) -> bool:
        return self._fd is not None

    @property
    def metadata(self) -> dict[str, Any] | None:
        if self._metadata is None:
            return None
        return dict(self._metadata)

    def acquire(self, writer_id: str) -> None:
        if self._fd is not None:
            raise OwnershipUnavailableError("emergency writer lock is already held")
        if not isinstance(writer_id, str) or not writer_id.strip():
            raise ValueError("writer_id must not be empty")
        if self._lock_path.is_symlink():
            raise PermissionDeniedError("emergency lock path must not be a symlink")
        parent = self._lock_path.parent
        if not parent.exists():
            try:
                parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            except OSError as exc:
                raise PermissionDeniedError(
                    "emergency lock directory could not be created"
                ) from exc
        if not parent.is_dir():
            raise PermissionDeniedError("emergency lock parent is not a directory")
        key = _lock_registry_key(self._lock_path)
        with _LOCK_REGISTRY_GUARD:
            if key in _HELD_LOCK_PATHS:
                raise OwnershipUnavailableError("emergency writer lock is already held")
            _HELD_LOCK_PATHS.add(key)
        fd: int | None = None
        try:
            try:
                fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            except OSError as exc:
                raise OwnershipUnavailableError(
                    "emergency writer lock could not be opened"
                ) from exc
            if os.name != "nt":
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
            self._acquire_os_lock(fd)
            metadata = {
                "writer_id": writer_id,
                "pid": os.getpid(),
                "started_at": _utc_now(),
            }
            self._write_metadata(fd, metadata)
            self._fd = fd
            self._metadata = metadata
            self._registry_key = key
        except BaseException:
            if fd is not None:
                self._release_os_lock(fd)
                with suppress(OSError):
                    os.close(fd)
            with _LOCK_REGISTRY_GUARD:
                _HELD_LOCK_PATHS.discard(key)
            raise

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            self._release_os_lock(fd)
        finally:
            with suppress(OSError):
                os.close(fd)
            registry_key = self._registry_key
            self._registry_key = None
            if registry_key is not None:
                with _LOCK_REGISTRY_GUARD:
                    _HELD_LOCK_PATHS.discard(registry_key)
            self._metadata = None

    def __enter__(self) -> Self:
        if self._fd is None:
            raise OwnershipUnavailableError("emergency writer lock is not held")
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.release()

    @staticmethod
    def _acquire_os_lock(fd: int) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                # Lock a byte beyond the JSON metadata so readers can still
                # inspect writer_id/pid/started_at while the lock is held.
                os.lseek(fd, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _LOCK_CONTENTION_ERRNOS:
                raise OwnershipUnavailableError(
                    "emergency writer lock is already held"
                ) from None
            raise OwnershipUnavailableError(
                "emergency writer lock could not be acquired"
            ) from exc

    @staticmethod
    def _release_os_lock(fd: int) -> None:
        if os.name == "nt":
            import msvcrt

            with suppress(OSError):
                os.lseek(fd, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            return
        import fcntl

        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)

    @staticmethod
    def _write_metadata(fd: int, metadata: dict[str, Any]) -> None:
        payload = json.dumps(
            metadata, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, payload)
            os.fsync(fd)
        except OSError as exc:
            raise OwnershipUnavailableError(
                "emergency writer lock metadata could not be written"
            ) from exc


def _is_within_mount(path: Path, mount_point: Path) -> bool:
    path_text = str(path)
    mount_text = str(mount_point)
    if path_text == mount_text:
        return True
    if mount_text == "/":
        return path_text.startswith("/")
    return path_text.startswith(mount_text.rstrip("/") + "/")


def _unescape_mount(value: str) -> str:
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def _posix_fs_type(path: Path) -> str | None:
    resolved = path.resolve(strict=False)
    mountinfo = Path("/proc/self/mountinfo")
    if mountinfo.is_file():
        try:
            lines = mountinfo.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        best_mount: Path | None = None
        best_type: str | None = None
        for line in lines:
            if " - " not in line:
                continue
            before, after = line.split(" - ", 1)
            fields = before.split()
            after_fields = after.split()
            if len(fields) < 5 or not after_fields:
                continue
            mount_point = Path(_unescape_mount(fields[4]))
            if _is_within_mount(resolved, mount_point) and (
                best_mount is None or len(str(mount_point)) >= len(str(best_mount))
            ):
                best_mount = mount_point
                best_type = after_fields[0]
        if best_type is not None:
            return best_type
    mounts = Path("/proc/mounts")
    if not mounts.is_file():
        return None
    try:
        lines = mounts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    best_mount = None
    best_type = None
    for line in lines:
        fields = line.split()
        if len(fields) < 3:
            continue
        mount_point = Path(_unescape_mount(fields[1]))
        if _is_within_mount(resolved, mount_point) and (
            best_mount is None or len(str(mount_point)) >= len(str(best_mount))
        ):
            best_mount = mount_point
            best_type = fields[2]
    return best_type


def _windows_fs_type(path: Path) -> str | None:
    resolved = path.resolve(strict=False)
    drive, _ = os.path.splitdrive(str(resolved))
    if not drive or drive.startswith("\\\\"):
        return None
    if len(drive) < 2 or drive[1] != ":":
        return None
    try:
        import ctypes
    except ImportError:
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    kernel32 = getattr(windll, "kernel32", None)
    if kernel32 is None:
        return None
    get_drive_type = getattr(kernel32, "GetDriveTypeW", None)
    if get_drive_type is None:
        return None
    try:
        drive_type = int(get_drive_type(ctypes.c_wchar_p(f"{drive}\\")))
    except OSError, ValueError:
        return None
    if drive_type == _WINDOWS_REMOTE_DRIVE:
        return "cifs"
    return "local"


def _default_fs_type_resolver(path: Path) -> str | None:
    if os.name == "nt":
        return _windows_fs_type(path)
    return _posix_fs_type(path)


def validate_local_filesystem(
    path: Path | str, *, fs_type_resolver: FsTypeResolver | None = None
) -> None:
    """Reject UNC paths, Windows remote drives, and network filesystems."""
    target = Path(path)
    raw_text = str(target)
    if raw_text.startswith(("\\\\", "//")):
        raise UnsafeFilesystemError("emergency store must not use a UNC path")
    resolver = (
        _default_fs_type_resolver if fs_type_resolver is None else fs_type_resolver
    )
    try:
        resolved_type = resolver(target)
    except EmergencyError:
        raise
    except Exception as exc:
        raise UnsafeFilesystemError(
            "emergency store filesystem type could not be resolved"
        ) from exc
    if resolved_type is None:
        return
    if not isinstance(resolved_type, str):
        raise UnsafeFilesystemError(
            "emergency store filesystem type resolution is invalid"
        )
    normalized = resolved_type.strip().lower()
    if normalized in NETWORK_FILESYSTEM_TYPES:
        raise UnsafeFilesystemError("emergency store must use a local filesystem")


def _validate_directory_mode(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        mode = stat.S_IMODE(directory.stat().st_mode)
    except OSError as exc:
        raise PermissionDeniedError(
            "emergency directory permissions could not be checked"
        ) from exc
    if mode != 0o700:
        raise PermissionDeniedError("emergency directory permissions must be 0700")


def _validate_file_mode(file_path: Path) -> None:
    if os.name == "nt":
        return
    try:
        mode = stat.S_IMODE(file_path.stat().st_mode)
    except OSError as exc:
        raise PermissionDeniedError(
            "emergency file permissions could not be checked"
        ) from exc
    if mode != 0o600:
        raise PermissionDeniedError("emergency file permissions must be 0600")


def _validate_directory_tree(directory: Path, *, scan_children: bool) -> None:
    if directory.is_symlink():
        raise PermissionDeniedError("emergency directory must not be a symlink")
    if not directory.is_dir():
        raise PermissionDeniedError("emergency directory is not a directory")
    _validate_directory_mode(directory)
    if not scan_children:
        return
    try:
        children = list(directory.iterdir())
    except OSError as exc:
        raise PermissionDeniedError(
            "emergency directory contents could not be checked"
        ) from exc
    for child in children:
        if child.is_symlink():
            raise PermissionDeniedError("emergency files must not be symlinks")
        if child.is_dir():
            _validate_directory_tree(child, scan_children=True)
        elif child.is_file():
            _validate_file_mode(child)
        else:
            try:
                is_socket = stat.S_ISSOCK(child.lstat().st_mode)
            except OSError as exc:
                raise PermissionDeniedError(
                    "emergency directory entry could not be checked"
                ) from exc
            if is_socket:
                # A stale local IPC socket can remain after an unclean crash
                # and must not block reopening the emergency store.
                continue
            raise PermissionDeniedError(
                "emergency directory contains an unsupported entry"
            )


def validate_permissions(path: Path | str) -> None:
    """Reject symlinks and enforce 0700 directories / 0600 files on POSIX."""
    target = Path(path)
    if target.is_symlink():
        raise PermissionDeniedError("emergency path must not be a symlink")
    if target.exists():
        if target.is_dir():
            _validate_directory_tree(target, scan_children=True)
            return
        if target.is_file():
            _validate_directory_tree(target.parent, scan_children=False)
            _validate_file_mode(target)
            return
        raise PermissionDeniedError("emergency path has an unsupported type")

    parent = target.parent
    if parent.is_symlink():
        raise PermissionDeniedError("emergency directory must not be a symlink")
    parent_existed = parent.exists()
    if not parent_existed:
        try:
            parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise PermissionDeniedError(
                "emergency directory could not be created"
            ) from exc
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(parent, 0o700)
    _validate_directory_tree(parent, scan_children=False)


def _db_and_wal_bytes(path: Path) -> int:
    try:
        if path.is_file():
            total = path.stat().st_size
            wal = Path(f"{path}-wal")
            if wal.is_file():
                total += wal.stat().st_size
            return total
        if path.is_dir():
            total = 0
            for child in path.iterdir():
                if child.is_file():
                    total += child.stat().st_size
            return total
    except OSError as exc:
        raise EmergencyError("emergency store size could not be measured") from exc
    return 0


def _nearest_existing_path(path: Path) -> Path:
    candidate = path
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            return Path(".")
        candidate = parent
    return candidate


def _extract_free_bytes(usage: object) -> int:
    free = getattr(usage, "free", None)
    if (
        (isinstance(free, bool) or not isinstance(free, int))
        and isinstance(usage, tuple)
        and len(usage) >= 3
    ):
        candidate = usage[2]
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            free = candidate
    if isinstance(free, bool) or not isinstance(free, int):
        raise EmergencyError("emergency disk usage result is invalid")
    return free


def validate_disk_space(
    path: Path | str,
    *,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    disk_usage_fn: DiskUsageFn = shutil.disk_usage,
) -> None:
    """Require free space for at least ``min_free_bytes`` or 2x DB+WAL size."""
    target = Path(path)
    required = max(min_free_bytes, 2 * _db_and_wal_bytes(target))
    probe = _nearest_existing_path(target)
    try:
        usage = disk_usage_fn(probe)
    except OSError as exc:
        raise EmergencyError("emergency disk space could not be checked") from exc
    free = _extract_free_bytes(usage)
    if free < required:
        raise LowDiskError(
            f"emergency store free space {free} is below required {required}"
        )


def _fsync_file(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.fsync(fd)
    finally:
        with suppress(OSError):
            os.close(fd)


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.fsync(fd)
    finally:
        with suppress(OSError):
            os.close(fd)


def _cleanup_sqlite_files(path: Path) -> None:
    for candidate in (
        path,
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
        Path(f"{path}-journal"),
    ):
        with suppress(OSError):
            if candidate.exists() or candidate.is_symlink():
                candidate.unlink()


def _split_sql_statements(sql: str) -> tuple[str, ...]:
    statements: list[str] = []
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                statements.append(statement)
            buffer = ""
    leftover = buffer.strip()
    if leftover:
        statements.append(leftover)
    return tuple(statements)


def _is_disk_full_error(exc: sqlite3.OperationalError) -> bool:
    errorcode = getattr(exc, "sqlite_errorcode", None)
    if errorcode == sqlite3.SQLITE_FULL:
        return True
    return "database or disk is full" in str(exc).lower()


def _fetch_dict(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()
) -> dict[str, Any] | None:
    cursor = conn.execute(sql, params)
    row = cursor.fetchone()
    if row is None:
        return None
    description = cursor.description
    if description is None:
        return None
    columns = [column[0] for column in description]
    return dict(zip(columns, row, strict=True))


class EmergencyStore:
    """Encrypted local SQLite emergency store with one writer at a time."""

    def __init__(
        self,
        db_path: Path | str,
        cipher: EmergencyCipher,
        *,
        writer_id: str | None = None,
        lock_path: Path | str | None = None,
        acquire_writer_lock: bool = True,
        min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
        fs_type_resolver: FsTypeResolver | None = None,
        disk_usage_fn: DiskUsageFn = shutil.disk_usage,
    ) -> None:
        self._db_path = Path(db_path)
        self._cipher = cipher
        self._write_lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._writer_lock: WriterLock | None = None
        self._closed = True
        self._min_free_bytes = min_free_bytes
        self._fs_type_resolver = fs_type_resolver
        self._disk_usage_fn = disk_usage_fn

        validate_local_filesystem(self._db_path, fs_type_resolver=fs_type_resolver)
        validate_permissions(self._db_path)
        validate_disk_space(
            self._db_path,
            min_free_bytes=min_free_bytes,
            disk_usage_fn=disk_usage_fn,
        )

        if acquire_writer_lock:
            resolved_lock_path = (
                Path(lock_path)
                if lock_path is not None
                else self._db_path.with_name(f"{self._db_path.name}.lock")
            )
            lock = WriterLock(resolved_lock_path)
            lock.acquire(writer_id or f"pid-{os.getpid()}")
            self._writer_lock = lock

        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_main_connection()
            self._configure_main_connection(conn)
            self._check_integrity(conn)
            self._initialize_or_verify_schema(conn)
            self._harden_files()
            validate_permissions(self._db_path)
            self._connection = conn
            self._closed = False
        except BaseException:
            if conn is not None:
                with suppress(sqlite3.Error):
                    conn.close()
            if self._writer_lock is not None:
                self._writer_lock.release()
                self._writer_lock = None
            raise

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def cipher(self) -> EmergencyCipher:
        return self._cipher

    @property
    def key_id(self) -> str:
        return self._cipher.key_id

    @property
    def is_writer(self) -> bool:
        return (
            not self._closed
            and self._writer_lock is not None
            and self._writer_lock.is_held
        )

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        conn = self._connection
        self._connection = None
        if conn is not None:
            with suppress(sqlite3.Error):
                conn.close()
        lock = self._writer_lock
        self._writer_lock = None
        if lock is not None:
            lock.release()

    def __enter__(self) -> Self:
        if self._closed:
            raise EmergencyError("emergency store is closed")
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def _open_main_connection(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(
                str(self._db_path), autocommit=True, check_same_thread=False
            )
        except sqlite3.Error as exc:
            raise EmergencyError("emergency database could not be opened") from exc
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(self._db_path, 0o600)
        return conn

    @staticmethod
    def _pragma_int(conn: sqlite3.Connection, pragma: str) -> int:
        row = conn.execute(f"PRAGMA {pragma}").fetchone()
        if row is None:
            raise EmergencyError(f"emergency PRAGMA {pragma} returned no value")
        value = row[0]
        if isinstance(value, bool) or not isinstance(value, int):
            raise EmergencyError(f"emergency PRAGMA {pragma} returned invalid value")
        return value

    def _configure_main_connection(self, conn: sqlite3.Connection) -> None:
        try:
            row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if row is None or str(row[0]).lower() != "wal":
                raise UnsafeFilesystemError(
                    "emergency store could not enable SQLite WAL mode"
                )
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            if self._pragma_int(conn, "synchronous") != 2:
                raise EmergencyError("emergency synchronous pragma is not FULL")
            if self._pragma_int(conn, "foreign_keys") != 1:
                raise EmergencyError("emergency foreign_keys pragma is not enabled")
            if self._pragma_int(conn, "trusted_schema") != 0:
                raise EmergencyError("emergency trusted_schema pragma is not disabled")
            if self._pragma_int(conn, "secure_delete") != 1:
                raise EmergencyError("emergency secure_delete pragma is not enabled")
        except sqlite3.Error as exc:
            raise EmergencyError("emergency SQLite pragmas failed") from exc

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def _initialize_or_verify_schema(self, conn: sqlite3.Connection) -> None:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if not self._table_exists(conn, "emergency_schema_migrations"):
                existing = conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if existing:
                    raise SchemaMismatchError(
                        "emergency database has an unknown schema"
                    )
                now = _utc_now()
                for migration in EMERGENCY_MIGRATIONS:
                    for statement in _split_sql_statements(migration.sql):
                        conn.execute(statement)
                    conn.execute(
                        "INSERT INTO emergency_schema_migrations "
                        "(version, name, checksum, applied_at) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            migration.version,
                            migration.name,
                            migration.checksum,
                            now,
                        ),
                    )
                conn.execute(
                    "INSERT INTO emergency_meta "
                    "(id, schema_version, mode, owner_epoch, writer_id, "
                    "last_snapshot_version, journal_sequence, key_id, "
                    "key_version, auth_revocation_high_water, updated_at) "
                    "VALUES (1, ?, 'normal', 0, NULL, 0, 0, ?, ?, 0, ?)",
                    (
                        EMERGENCY_SCHEMA_VERSION,
                        self._cipher.key_id,
                        self._cipher.key_version,
                        now,
                    ),
                )
            else:
                self._verify_schema_rows(conn)
                meta = _fetch_dict(conn, "SELECT * FROM emergency_meta WHERE id = 1")
                if meta is None:
                    raise CorruptionDetected("emergency meta row is missing")
                if meta["schema_version"] != EMERGENCY_SCHEMA_VERSION:
                    raise SchemaMismatchError("emergency schema version does not match")
                if meta["key_id"] != self._cipher.key_id:
                    raise KeyMismatchError(
                        "emergency key identity does not match the database"
                    )
            conn.execute("COMMIT")
        except EmergencyError:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        except sqlite3.Error as exc:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise SchemaMismatchError("emergency schema could not be verified") from exc

    @staticmethod
    def _verify_schema_rows(conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            "SELECT version, name, checksum FROM emergency_schema_migrations "
            "ORDER BY version"
        ).fetchall()
        actual = [tuple(row) for row in rows]
        expected = [
            (migration.version, migration.name, migration.checksum)
            for migration in EMERGENCY_MIGRATIONS
        ]
        if actual != expected:
            raise SchemaMismatchError("emergency schema migrations do not match")

    def _harden_files(self) -> None:
        if os.name == "nt":
            return
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self._db_path}{suffix}")
            if candidate.exists() and not candidate.is_symlink():
                with suppress(OSError):
                    os.chmod(candidate, 0o600)

    @staticmethod
    def _check_integrity(conn: sqlite3.Connection) -> None:
        try:
            integrity_rows = [
                tuple(row) for row in conn.execute("PRAGMA integrity_check").fetchall()
            ]
            foreign_key_rows = [
                tuple(row)
                for row in conn.execute("PRAGMA foreign_key_check").fetchall()
            ]
        except sqlite3.Error as exc:
            raise CorruptionDetected(
                "emergency database integrity check failed"
            ) from exc
        if integrity_rows != [("ok",)] or foreign_key_rows:
            raise CorruptionDetected("emergency database failed integrity checks")

    def verify_integrity(self) -> None:
        with self.read_connection() as conn:
            self._check_integrity(conn)
            self._verify_schema_rows(conn)
            meta = read_emergency_meta(conn)
            if meta["schema_version"] != EMERGENCY_SCHEMA_VERSION:
                raise SchemaMismatchError("emergency schema version does not match")
            if meta["key_id"] != self._cipher.key_id:
                raise KeyMismatchError(
                    "emergency key identity does not match the database"
                )

    @contextmanager
    def read_connection(self) -> Generator[sqlite3.Connection]:
        """Open a separate query-only connection for WAL reads."""
        if self._closed or self._connection is None:
            raise EmergencyError("emergency store is closed")
        if not self._db_path.is_file():
            raise CorruptionDetected("emergency database is missing")
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(
                str(self._db_path), autocommit=True, check_same_thread=False
            )
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
        except sqlite3.Error as exc:
            if conn is not None:
                with suppress(sqlite3.Error):
                    conn.close()
            raise EmergencyError("emergency read connection failed") from exc
        try:
            yield conn
        finally:
            with suppress(sqlite3.Error):
                conn.close()

    @contextmanager
    def read_transaction(self) -> Generator[sqlite3.Connection]:
        """Alias for :meth:`read_connection` used by snapshot readers."""
        with self.read_connection() as conn:
            yield conn

    @contextmanager
    def write_transaction(self) -> Generator[sqlite3.Connection]:
        """Serialize a ``BEGIN IMMEDIATE`` write transaction."""
        if self._closed or self._connection is None:
            raise EmergencyError("emergency store is closed")
        with self._write_lock:
            conn = self._connection
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if _is_disk_full_error(exc):
                    raise LowDiskError("emergency store disk is full") from exc
                raise EmergencyError(
                    "emergency write transaction could not start"
                ) from exc
            except sqlite3.Error as exc:
                raise EmergencyError(
                    "emergency write transaction could not start"
                ) from exc
            try:
                yield conn
            except BaseException as exc:
                with suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                if isinstance(exc, sqlite3.OperationalError) and _is_disk_full_error(
                    exc
                ):
                    raise LowDiskError("emergency store disk is full") from exc
                raise
            else:
                try:
                    conn.execute("COMMIT")
                except sqlite3.OperationalError as exc:
                    with suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                    if _is_disk_full_error(exc):
                        raise LowDiskError("emergency store disk is full") from exc
                    raise EmergencyError(
                        "emergency write transaction could not commit"
                    ) from exc
                except sqlite3.Error as exc:
                    with suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                    raise EmergencyError(
                        "emergency write transaction could not commit"
                    ) from exc

    def claim_epoch(self, writer_id: str) -> FenceToken:
        """Atomically increment ownership epoch and enter emergency mode."""
        if not isinstance(writer_id, str) or not writer_id.strip():
            raise ValueError("writer_id must not be empty")
        with self.write_transaction() as conn:
            meta = _fetch_dict(
                conn, "SELECT owner_epoch FROM emergency_meta WHERE id = 1"
            )
            if meta is None:
                raise CorruptionDetected("emergency meta row is missing")
            current = meta["owner_epoch"]
            if isinstance(current, bool) or not isinstance(current, int):
                raise CorruptionDetected("emergency owner epoch is invalid")
            if current < 0:
                raise CorruptionDetected("emergency owner epoch is invalid")
            new_epoch = current + 1
            cursor = conn.execute(
                "UPDATE emergency_meta "
                "SET owner_epoch = ?, mode = 'emergency', writer_id = ?, "
                "updated_at = ? WHERE id = 1",
                (new_epoch, writer_id, _utc_now()),
            )
            if cursor.rowcount != 1:
                raise CorruptionDetected("emergency meta row could not be updated")
            return FenceToken(owner_epoch=new_epoch, writer_id=writer_id)

    def read_meta(self) -> EmergencyMeta:
        with self.read_connection() as conn:
            return read_emergency_meta(conn)

    def backup_to(self, dest_path: Path) -> Path:
        """Create a consistent online SQLite backup of the emergency store.

        The backup uses the SQLite backup API so committed WAL frames are
        included without copying live database/WAL/SHM files. The result is
        verified before it is atomically moved into place.
        """
        dest = Path(dest_path)
        if self._closed or self._connection is None:
            raise EmergencyError("emergency store is closed")
        validate_local_filesystem(dest, fs_type_resolver=self._fs_type_resolver)
        if dest.is_symlink():
            raise PermissionDeniedError("backup destination must not be a symlink")
        if dest.parent.is_symlink():
            raise PermissionDeniedError(
                "backup destination directory must not be a symlink"
            )
        if dest.exists() and not dest.is_file():
            raise UnsafeFilesystemError("backup destination is not a regular file")
        if dest.resolve(strict=False) == self._db_path.resolve(strict=False):
            raise UnsafeFilesystemError(
                "backup destination must differ from the emergency database"
            )
        required_free = max(self._min_free_bytes, 2 * _db_and_wal_bytes(self._db_path))
        validate_disk_space(
            dest,
            min_free_bytes=required_free,
            disk_usage_fn=self._disk_usage_fn,
        )
        parent = dest.parent
        try:
            if not parent.exists():
                parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if os.name != "nt":
                    with suppress(OSError):
                        os.chmod(parent, 0o700)
            if not parent.is_dir():
                raise UnsafeFilesystemError(
                    "backup destination parent is not a directory"
                )
        except EmergencyError:
            raise
        except OSError as exc:
            raise PermissionDeniedError(
                "backup destination directory could not be created"
            ) from exc

        temp_path: Path | None = parent / f".{dest.name}.{secrets.token_hex(8)}.tmp"
        dest_conn: sqlite3.Connection | None = None
        try:
            fd = os.open(temp_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)
            if os.name != "nt":
                with suppress(OSError):
                    os.chmod(temp_path, 0o600)
            with self._write_lock:
                if self._closed or self._connection is None:
                    raise EmergencyError("emergency store is closed")
                try:
                    dest_conn = sqlite3.connect(
                        str(temp_path), autocommit=True, check_same_thread=False
                    )
                    self._connection.backup(dest_conn)
                finally:
                    if dest_conn is not None:
                        with suppress(sqlite3.Error):
                            dest_conn.close()
                        dest_conn = None

            verify_conn = sqlite3.connect(
                str(temp_path), autocommit=True, check_same_thread=False
            )
            try:
                verify_conn.execute("PRAGMA query_only=ON")
                verify_conn.execute("PRAGMA foreign_keys=ON")
                verify_conn.execute("PRAGMA trusted_schema=OFF")
                self._check_integrity(verify_conn)
                self._verify_schema_rows(verify_conn)
                meta = read_emergency_meta(verify_conn)
                if meta["schema_version"] != EMERGENCY_SCHEMA_VERSION:
                    raise SchemaMismatchError(
                        "emergency backup schema version does not match"
                    )
                if meta["key_id"] != self._cipher.key_id:
                    raise KeyMismatchError(
                        "emergency backup key identity does not match"
                    )
            finally:
                with suppress(sqlite3.Error):
                    verify_conn.close()

            if os.name != "nt":
                with suppress(OSError):
                    os.chmod(temp_path, 0o600)
            _fsync_file(temp_path)
            if dest.is_symlink():
                raise PermissionDeniedError("backup destination must not be a symlink")
            os.replace(temp_path, dest)
            temp_path = None
            if os.name != "nt":
                with suppress(OSError):
                    os.chmod(dest, 0o600)
            _fsync_directory(parent)
            return dest
        except EmergencyError:
            raise
        except sqlite3.Error as exc:
            raise EmergencyError("emergency backup could not be created") from exc
        except OSError as exc:
            raise EmergencyError("emergency backup could not be created") from exc
        finally:
            if dest_conn is not None:
                with suppress(sqlite3.Error):
                    dest_conn.close()
            if temp_path is not None:
                _cleanup_sqlite_files(temp_path)

    def restore_from(self, src_path: Path) -> EmergencyMeta:
        """Restore the live emergency database from a verified SQLite backup.

        The source is fully validated before the live connection is touched.
        """
        src = Path(src_path)
        if self._closed or self._connection is None:
            raise EmergencyError("emergency store is closed")
        validate_local_filesystem(src, fs_type_resolver=self._fs_type_resolver)
        if src.is_symlink():
            raise PermissionDeniedError("restore source must not be a symlink")
        if not src.exists() or not src.is_file():
            raise CorruptionDetected("restore source is missing")
        src_conn: sqlite3.Connection | None = None
        try:
            try:
                src_conn = sqlite3.connect(
                    str(src), autocommit=True, check_same_thread=False
                )
                src_conn.execute("PRAGMA query_only=ON")
                src_conn.execute("PRAGMA foreign_keys=ON")
                src_conn.execute("PRAGMA trusted_schema=OFF")
            except sqlite3.Error as exc:
                raise CorruptionDetected("restore source could not be opened") from exc
            self._check_integrity(src_conn)
            self._verify_schema_rows(src_conn)
            meta = read_emergency_meta(src_conn)
            if meta["schema_version"] != EMERGENCY_SCHEMA_VERSION:
                raise SchemaMismatchError(
                    "restore source schema version does not match"
                )
            if meta["key_id"] != self._cipher.key_id:
                raise KeyMismatchError("restore source key identity does not match")

            with self._write_lock:
                if self._closed or self._connection is None:
                    raise EmergencyError("emergency store is closed")
                try:
                    src_conn.backup(self._connection)
                except sqlite3.Error as exc:
                    raise CorruptionDetected("emergency restore failed") from exc
                self._check_integrity(self._connection)
                self._verify_schema_rows(self._connection)
                live_meta = read_emergency_meta(self._connection)
                if live_meta["schema_version"] != EMERGENCY_SCHEMA_VERSION:
                    raise SchemaMismatchError("restored schema version does not match")
                if live_meta["key_id"] != self._cipher.key_id:
                    raise KeyMismatchError("restored key identity does not match")
                self._harden_files()
        except EmergencyError:
            raise
        except sqlite3.Error as exc:
            raise CorruptionDetected("emergency restore failed") from exc
        except OSError as exc:
            raise EmergencyError("emergency restore failed") from exc
        finally:
            if src_conn is not None:
                with suppress(sqlite3.Error):
                    src_conn.close()
        return self.read_meta()

    def set_mode(self, mode: str) -> EmergencyMeta:
        """Update the persisted emergency mode."""
        return self.update_meta(mode=mode)

    def update_meta(
        self,
        updates: Mapping[str, Any] | None = None,
        /,
        **fields: Any,
    ) -> EmergencyMeta:
        merged: dict[str, Any] = dict(updates or {})
        merged.update(fields)
        if not merged:
            return self.read_meta()
        unknown = sorted(set(merged) - _META_UPDATE_COLUMNS)
        if unknown:
            raise ValueError(f"unknown emergency meta fields: {unknown}")
        if "mode" in merged:
            mode = merged["mode"]
            if not isinstance(mode, str) or mode not in EMERGENCY_MODES:
                raise ValueError("invalid emergency mode")
        for name in (
            "owner_epoch",
            "last_snapshot_version",
            "journal_sequence",
            "auth_revocation_high_water",
        ):
            if name in merged:
                value = merged[name]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{name} must be a non-negative integer")
        if "key_version" in merged:
            value = merged["key_version"]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("key_version must be a positive integer")
        merged.setdefault("updated_at", _utc_now())
        columns = list(merged)
        assignments = ", ".join(f"{column} = ?" for column in columns)
        values = [merged[column] for column in columns]
        with self.write_transaction() as conn:
            cursor = conn.execute(
                f"UPDATE emergency_meta SET {assignments} WHERE id = 1", values
            )
            if cursor.rowcount != 1:
                raise CorruptionDetected("emergency meta row could not be updated")
            return read_emergency_meta(conn)


def _error_response(error_type: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"type": error_type, "message": message[:500]}}


def _error_type_name(exc: BaseException) -> str:
    if isinstance(exc, EmergencyError):
        return type(exc).__name__
    if isinstance(exc, ValueError):
        return "ValueError"
    if isinstance(exc, TypeError):
        return "TypeError"
    return "EmergencyError"


_IPC_ERROR_CLASSES: dict[str, type[EmergencyError]] = {
    cls.__name__: cls
    for cls in (
        SchemaMismatchError,
        KeyMismatchError,
        CorruptionDetected,
        UnsafeFilesystemError,
        PermissionDeniedError,
        LowDiskError,
        OwnershipUnavailableError,
        StaleEpochError,
        VersionConflictError,
        EphemeralJournalForbidden,
        EmergencyError,
    )
}


class LocalWriterIPCServer:
    """Minimal local IPC endpoint forwarding commands to the single writer."""

    def __init__(
        self,
        store: EmergencyStore,
        *,
        socket_path: Path | str | None = None,
        write_handler: WriteHandler | None = None,
        command: str = "write",
    ) -> None:
        self._store = store
        self._socket_path: Path | None = None
        if os.name != "nt":
            self._socket_path = (
                Path(socket_path)
                if socket_path is not None
                else store.db_path.with_name(f"{store.db_path.name}.ipc.sock")
            )
        self._descriptor_path = store.db_path.with_name(
            f"{store.db_path.name}.ipc.json"
        )
        self._token = secrets.token_hex(32)
        self._handlers: dict[str, WriteHandler] = {}
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._started = False
        self._host: str | None = None
        self._port: int | None = None
        if write_handler is not None:
            self.register_write_handler(write_handler, command=command)

    @property
    def token(self) -> str:
        return self._token

    @property
    def host(self) -> str | None:
        return self._host

    @property
    def port(self) -> int | None:
        return self._port

    @property
    def socket_path(self) -> Path | None:
        return self._socket_path

    @property
    def descriptor_path(self) -> Path:
        return self._descriptor_path

    @property
    def started(self) -> bool:
        return self._started

    @property
    def endpoint(self) -> Path | tuple[str, int] | None:
        if self._socket_path is not None:
            return self._socket_path
        if self._host is not None and self._port is not None:
            return (self._host, self._port)
        return None

    def register_handler(self, command: str, handler: WriteHandler) -> None:
        if not isinstance(command, str) or not command:
            raise ValueError("IPC command must not be empty")
        if command in {"ping", "status"}:
            raise ValueError("IPC command is reserved")
        if not callable(handler):
            raise TypeError("IPC handler must be callable")
        self._handlers[command] = handler

    def register_write_handler(
        self, handler: WriteHandler, *, command: str = "write"
    ) -> None:
        self.register_handler(command, handler)

    def start(self) -> None:
        if self._started:
            return
        self._stop_event = threading.Event()
        listener: socket.socket | None = None
        try:
            if os.name == "nt":
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                listener.bind(("127.0.0.1", 0))
                listener.listen(8)
                listener.settimeout(0.2)
                address = listener.getsockname()
                self._host = "127.0.0.1"
                self._port = int(address[1])
            else:
                assert self._socket_path is not None
                if self._socket_path.is_symlink():
                    raise PermissionDeniedError(
                        "emergency IPC socket path must not be a symlink"
                    )
                if self._socket_path.exists():
                    mode = self._socket_path.lstat().st_mode
                    if not stat.S_ISSOCK(mode):
                        raise UnsafeFilesystemError(
                            "emergency IPC path exists and is not a socket"
                        )
                    self._socket_path.unlink()
                parent = self._socket_path.parent
                if not parent.exists():
                    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(str(self._socket_path))
                with suppress(OSError):
                    os.chmod(self._socket_path, 0o600)
                listener.listen(8)
                listener.settimeout(0.2)
                self._host = None
                self._port = None
            self._write_descriptor()
        except EmergencyError:
            if listener is not None:
                with suppress(OSError):
                    listener.close()
            self._cleanup_socket_file()
            self._cleanup_descriptor_file()
            raise
        except OSError as exc:
            if listener is not None:
                with suppress(OSError):
                    listener.close()
            self._cleanup_socket_file()
            self._cleanup_descriptor_file()
            raise OwnershipUnavailableError(
                "local writer IPC server could not start"
            ) from exc
        self._listener = listener
        self._thread = threading.Thread(
            target=self._serve_loop,
            name="pda-emergency-ipc",
            daemon=True,
        )
        self._started = True
        self._thread.start()

    def stop(self) -> None:
        self._started = False
        self._stop_event.set()
        listener = self._listener
        self._listener = None
        if listener is not None:
            with suppress(OSError):
                listener.close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._cleanup_socket_file()
        self._cleanup_descriptor_file()

    def _cleanup_socket_file(self) -> None:
        if os.name == "nt" or self._socket_path is None:
            return
        with suppress(OSError):
            if self._socket_path.exists() or self._socket_path.is_symlink():
                self._socket_path.unlink()

    def _cleanup_descriptor_file(self) -> None:
        with suppress(OSError):
            if self._descriptor_path.exists() or self._descriptor_path.is_symlink():
                self._descriptor_path.unlink()

    def _descriptor_payload(self) -> dict[str, Any]:
        if self._socket_path is not None:
            return {
                "kind": "unix",
                "address": str(self._socket_path),
                "token": self._token,
            }
        if self._host is not None and self._port is not None:
            return {
                "kind": "tcp",
                "address": {"host": self._host, "port": self._port},
                "token": self._token,
            }
        raise OwnershipUnavailableError("local writer IPC endpoint is not available")

    def _write_descriptor(self) -> None:
        payload = json.dumps(
            self._descriptor_payload(),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self._descriptor_path, flags, 0o600)
        try:
            if os.name != "nt":
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.stop()

    def create_client(
        self, *, timeout: float = _IPC_TIMEOUT_SECONDS
    ) -> LocalWriterIPCClient:
        if not self._started:
            raise OwnershipUnavailableError("local writer IPC server is not started")
        if os.name == "nt":
            return LocalWriterIPCClient(
                port=self._port,
                token=self._token,
                timeout=timeout,
            )
        return LocalWriterIPCClient(
            socket_path=self._socket_path,
            token=self._token,
            timeout=timeout,
        )

    def client(self, *, timeout: float = _IPC_TIMEOUT_SECONDS) -> LocalWriterIPCClient:
        return self.create_client(timeout=timeout)

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            listener = self._listener
            if listener is None:
                break
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                conn.settimeout(_IPC_TIMEOUT_SECONDS)
                self._handle_connection(conn)
            except OSError:
                pass
            finally:
                with suppress(OSError):
                    conn.close()

    def _handle_connection(self, conn: socket.socket) -> None:
        handle = conn.makefile("rwb")
        try:
            line = handle.readline(_MAX_IPC_MESSAGE_BYTES + 1)
            if (
                not line
                or len(line) > _MAX_IPC_MESSAGE_BYTES
                or not line.endswith(b"\n")
            ):
                response = _error_response("ProtocolError", "invalid IPC request")
            else:
                try:
                    request = json.loads(line.decode("utf-8"))
                except UnicodeDecodeError, json.JSONDecodeError, ValueError:
                    response = _error_response("ProtocolError", "invalid IPC request")
                else:
                    response = self._dispatch(request)
            try:
                payload = (
                    json.dumps(
                        response,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode("utf-8")
                    + b"\n"
                )
            except TypeError, ValueError:
                payload = (
                    json.dumps(
                        _error_response(
                            "SerializationError", "IPC response is not serializable"
                        ),
                        separators=(",", ":"),
                    ).encode("utf-8")
                    + b"\n"
                )
            handle.write(payload)
            handle.flush()
        finally:
            with suppress(OSError):
                handle.close()

    def _dispatch(self, request: object) -> dict[str, Any]:
        if not isinstance(request, dict):
            return _error_response("ProtocolError", "invalid IPC request")
        token = request.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token, self._token):
            return _error_response(
                PermissionDeniedError.__name__, "IPC authentication failed"
            )
        command = request.get("command")
        if not isinstance(command, str) or not command:
            return _error_response("ProtocolError", "invalid IPC command")
        payload = request.get("payload", {})
        if not isinstance(payload, dict):
            return _error_response("ProtocolError", "invalid IPC payload")
        try:
            if command == "ping":
                return {"ok": True, "result": {"pong": True}}
            if command == "status":
                return {"ok": True, "result": self._store.read_meta()}
            handler = self._handlers.get(command)
            if handler is None:
                return _error_response("UnknownCommand", "unknown IPC command")
            result = handler(payload)
            return {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001 - convert handler errors to IPC errors
            return _error_response(_error_type_name(exc), str(exc))


class LocalWriterIPCClient:
    """Client for the local single-writer IPC endpoint."""

    def __init__(
        self,
        endpoint: Path | str | int | tuple[str, int] | None = None,
        *,
        socket_path: Path | str | None = None,
        port: int | None = None,
        host: str = "127.0.0.1",
        token: str | None = None,
        timeout: float = _IPC_TIMEOUT_SECONDS,
    ) -> None:
        self._token = "" if token is None else token
        if timeout <= 0:
            raise ValueError("IPC timeout must be positive")
        self._timeout = timeout
        self._unix_path: Path | None = None
        self._host: str | None = None
        self._port: int | None = None
        if socket_path is not None:
            self._unix_path = Path(socket_path)
        elif isinstance(endpoint, tuple):
            self._host = endpoint[0]
            self._port = endpoint[1]
        elif isinstance(endpoint, int) and not isinstance(endpoint, bool):
            self._host = host
            self._port = endpoint
        elif isinstance(endpoint, (str, Path)):
            if port is not None:
                self._host = str(endpoint)
                self._port = port
            else:
                self._unix_path = Path(endpoint)
        elif port is not None:
            self._host = host
            self._port = port
        else:
            raise ValueError("IPC endpoint is required")
        if self._unix_path is None and self._port is None:
            raise ValueError("IPC endpoint is required")
        if self._port is not None and not 0 < self._port <= 65535:
            raise ValueError("IPC port is invalid")

    @classmethod
    def from_descriptor(
        cls,
        path: Path | str,
        *,
        timeout: float = _IPC_TIMEOUT_SECONDS,
    ) -> LocalWriterIPCClient:
        """Build a client from a server-written ``.ipc.json`` descriptor."""
        descriptor_path = Path(path)
        if os.name != "nt":
            try:
                mode = stat.S_IMODE(descriptor_path.stat().st_mode)
            except OSError as exc:
                raise OwnershipUnavailableError(
                    "local writer IPC descriptor is unreadable"
                ) from exc
            if mode != 0o600:
                raise PermissionDeniedError(
                    "local writer IPC descriptor permissions must be 0600"
                )
        try:
            raw = descriptor_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise OwnershipUnavailableError(
                "local writer IPC descriptor is unreadable"
            ) from exc
        try:
            descriptor = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise EmergencyError("local writer IPC descriptor is invalid") from exc
        if not isinstance(descriptor, dict):
            raise EmergencyError("local writer IPC descriptor is invalid")
        token = descriptor.get("token")
        if not isinstance(token, str) or not token:
            raise EmergencyError("local writer IPC descriptor is invalid")
        kind = descriptor.get("kind")
        address = descriptor.get("address")
        if kind == "unix":
            if not isinstance(address, str) or not address:
                raise EmergencyError("local writer IPC descriptor is invalid")
            return cls(socket_path=address, token=token, timeout=timeout)
        if kind == "tcp":
            if not isinstance(address, dict):
                raise EmergencyError("local writer IPC descriptor is invalid")
            host = address.get("host")
            port = address.get("port")
            if (
                not isinstance(host, str)
                or not host
                or isinstance(port, bool)
                or not isinstance(port, int)
            ):
                raise EmergencyError("local writer IPC descriptor is invalid")
            return cls(endpoint=(host, port), token=token, timeout=timeout)
        raise EmergencyError("local writer IPC descriptor is invalid")

    def _open_socket(self) -> socket.socket:
        if self._unix_path is not None:
            if not hasattr(socket, "AF_UNIX"):
                raise OwnershipUnavailableError("local writer IPC is unreachable")
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self._timeout)
            try:
                sock.connect(str(self._unix_path))
            except OSError as exc:
                with suppress(OSError):
                    sock.close()
                raise OwnershipUnavailableError(
                    "local writer IPC is unreachable"
                ) from exc
            return sock
        if self._port is None:
            raise OwnershipUnavailableError("local writer IPC is unreachable")
        try:
            return socket.create_connection(
                (self._host or "127.0.0.1", self._port), timeout=self._timeout
            )
        except OSError as exc:
            raise OwnershipUnavailableError("local writer IPC is unreachable") from exc

    def request(self, command: str, payload: Mapping[str, Any] | None = None) -> Any:
        if not isinstance(command, str) or not command:
            raise ValueError("IPC command must not be empty")
        request_body = {
            "command": command,
            "payload": dict(payload or {}),
            "token": self._token,
        }
        try:
            encoded = (
                json.dumps(
                    request_body,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
                + b"\n"
            )
        except (TypeError, ValueError) as exc:
            raise EmergencyError("IPC request is not JSON serializable") from exc
        sock = self._open_socket()
        try:
            try:
                sock.sendall(encoded)
                handle = sock.makefile("rwb")
                try:
                    line = handle.readline(_MAX_IPC_MESSAGE_BYTES + 1)
                finally:
                    with suppress(OSError):
                        handle.close()
            except OSError as exc:
                raise OwnershipUnavailableError(
                    "local writer IPC is unreachable"
                ) from exc
        finally:
            with suppress(OSError):
                sock.close()
        if not line or len(line) > _MAX_IPC_MESSAGE_BYTES or not line.endswith(b"\n"):
            raise EmergencyError("local writer IPC response was invalid")
        try:
            response = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise EmergencyError("local writer IPC response was invalid") from exc
        if not isinstance(response, dict):
            raise EmergencyError("local writer IPC response was invalid")
        if response.get("ok") is True:
            return response.get("result")
        error = response.get("error")
        error_type = error.get("type") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        safe_message = (
            message if isinstance(message, str) else "local writer IPC command failed"
        )
        if isinstance(error_type, str):
            error_class = _IPC_ERROR_CLASSES.get(error_type)
            if error_class is not None:
                raise error_class(safe_message)
        raise EmergencyError(safe_message)

    def ping(self) -> bool:
        result = self.request("ping")
        return isinstance(result, dict) and result.get("pong") is True

    def status(self) -> dict[str, Any]:
        result = self.request("status")
        if not isinstance(result, dict):
            raise EmergencyError("local writer IPC status response was invalid")
        return result

    def write(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        command: str = "write",
    ) -> Any:
        return self.request(command, payload)
