"""Tests for emergency SQLite store, ownership fencing, validation, and IPC."""

from __future__ import annotations

import dataclasses
import json
import os
import socket
import sqlite3
import stat
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.schema import (
    EMERGENCY_MIGRATIONS,
    EMERGENCY_SCHEMA_VERSION,
    CorruptionDetected,
    EmergencyError,
    KeyMismatchError,
    LowDiskError,
    OwnershipUnavailableError,
    PermissionDeniedError,
    SchemaMismatchError,
    UnsafeFilesystemError,
    VersionConflictError,
)
from pda_persistence.emergency.store import (
    EmergencyStore,
    FenceToken,
    LocalWriterIPCClient,
    LocalWriterIPCServer,
    WriterLock,
    validate_disk_space,
    validate_local_filesystem,
    validate_permissions,
)

_REQUIRED_TABLES = {
    "emergency_schema_migrations",
    "emergency_meta",
    "snapshot_records",
    "entity_versions",
    "journal_entries",
    "emergency_outbox",
    "snapshot_dirty",
}
_REQUIRED_INDEXES = {
    "snapshot_records_scope",
    "snapshot_records_snapshot",
    "journal_entries_entity",
    "journal_entries_expiry",
    "emergency_outbox_pending",
}
_NETWORK_FILESYSTEMS = (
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
)
_Usage = namedtuple("_Usage", "total used free")


def _cipher(tmp_path: Path, name: str = "emergency-keys.json") -> EmergencyCipher:
    return EmergencyCipher(tmp_path / name, 1, create_if_missing=True)


def _store_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "emergency.sqlite"


def _new_store(tmp_path: Path, *, writer_id: str = "test-writer") -> EmergencyStore:
    return EmergencyStore(
        _store_path(tmp_path),
        _cipher(tmp_path),
        writer_id=writer_id,
    )


def _make_private(path: Path) -> None:
    if os.name == "nt":
        return
    os.chmod(path, 0o600)


@pytest.fixture
def store(tmp_path: Path) -> Any:
    emergency = _new_store(tmp_path)
    try:
        yield emergency
    finally:
        emergency.close()


def test_store_creates_schema_pragmas_and_meta(
    tmp_path: Path, store: EmergencyStore
) -> None:
    db_path = store.db_path
    assert db_path.is_file()
    assert store.is_writer is True
    assert store.key_id == store.cipher.key_id
    if os.name != "nt":
        assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    with store.write_transaction() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        migrations = conn.execute(
            "SELECT version, name, checksum FROM emergency_schema_migrations"
        ).fetchall()

    assert _REQUIRED_TABLES <= tables
    assert _REQUIRED_INDEXES <= indexes
    assert [tuple(row) for row in migrations] == [
        (
            EMERGENCY_MIGRATIONS[0].version,
            EMERGENCY_MIGRATIONS[0].name,
            EMERGENCY_MIGRATIONS[0].checksum,
        )
    ]
    assert len(EMERGENCY_MIGRATIONS[0].checksum) == 64

    meta = store.read_meta()
    assert meta["schema_version"] == EMERGENCY_SCHEMA_VERSION
    assert meta["mode"] == "normal"
    assert meta["owner_epoch"] == 0
    assert meta["writer_id"] is None
    assert meta["key_id"] == store.cipher.key_id
    assert meta["key_version"] == 1
    assert meta.mode == "normal"
    assert meta.snapshot_version == 0
    store.verify_integrity()


def test_read_connection_is_query_only_and_sees_committed_data(
    store: EmergencyStore,
) -> None:
    store.update_meta(mode="recovering")
    with store.read_connection() as conn:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        assert (
            conn.execute("SELECT mode FROM emergency_meta WHERE id = 1").fetchone()[0]
            == "recovering"
        )
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO snapshot_dirty(entity_type, entity_id, marked_at) "
                "VALUES ('t', 'i', 'now')"
            )

    with store.read_transaction() as conn:
        assert (
            conn.execute("SELECT mode FROM emergency_meta WHERE id = 1").fetchone()[0]
            == "recovering"
        )


def test_write_transaction_rolls_back_on_exception(store: EmergencyStore) -> None:
    with pytest.raises(RuntimeError), store.write_transaction() as conn:
        conn.execute("UPDATE emergency_meta SET mode = 'recovering' WHERE id = 1")
        raise RuntimeError("boom")
    assert store.read_meta()["mode"] == "normal"


def test_write_transactions_serialize_concurrent_writers(
    store: EmergencyStore,
) -> None:
    def insert(index: int) -> None:
        with store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO snapshot_dirty(entity_type, entity_id, marked_at) "
                "VALUES (?, ?, ?)",
                ("entity", f"id-{index}", "2027-01-01T00:00:00+00:00"),
            )

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(insert, range(24)))

    with store.read_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM snapshot_dirty").fetchone()[0]
    assert count == 24


def test_claim_epoch_increments_and_sets_emergency_owner(
    store: EmergencyStore,
) -> None:
    first = store.claim_epoch("writer-a")
    assert first == FenceToken(owner_epoch=1, writer_id="writer-a")
    meta = store.read_meta()
    assert meta["owner_epoch"] == 1
    assert meta["mode"] == "emergency"
    assert meta["writer_id"] == "writer-a"

    second = store.claim_epoch("writer-b")
    assert second == FenceToken(owner_epoch=2, writer_id="writer-b")
    meta = store.read_meta()
    assert meta["owner_epoch"] == 2
    assert meta["writer_id"] == "writer-b"

    with pytest.raises(dataclasses.FrozenInstanceError):
        first.owner_epoch = 99  # ty: ignore[invalid-assignment]
    with pytest.raises(ValueError):
        store.claim_epoch("")
    with pytest.raises(ValueError):
        store.claim_epoch("   ")


def test_claim_epoch_is_atomic_across_threads(store: EmergencyStore) -> None:
    with ThreadPoolExecutor(max_workers=8) as executor:
        tokens = list(
            executor.map(lambda index: store.claim_epoch(f"w-{index}"), range(16))
        )
    assert sorted(token.owner_epoch for token in tokens) == list(range(1, 17))
    assert store.read_meta()["owner_epoch"] == 16


def test_update_meta_validates_fields_and_aliases(store: EmergencyStore) -> None:
    updated = store.update_meta(
        mode="recovering",
        last_snapshot_version=4,
        last_snapshot_at="2027-01-01T00:00:00+00:00",
        writer_id=None,
    )
    assert updated["mode"] == "recovering"
    assert updated.last_snapshot_version == 4
    assert updated.snapshot_version == 4
    assert updated.last_snapshot_at == "2027-01-01T00:00:00+00:00"
    assert updated.snapshot_at == "2027-01-01T00:00:00+00:00"
    assert updated["writer_id"] is None

    assert store.update_meta({"mode": "read_only"})["mode"] == "read_only"
    assert store.set_mode("blocked")["mode"] == "blocked"
    assert store.read_meta().mode == "blocked"

    with pytest.raises(ValueError):
        store.update_meta(mode="unknown")
    with pytest.raises(ValueError):
        store.update_meta(unknown_field="value")
    with pytest.raises(ValueError):
        store.update_meta(owner_epoch=-1)
    with pytest.raises(ValueError):
        store.update_meta(key_version=0)
    with pytest.raises(ValueError):
        store.update_meta(id=2)


def test_store_lock_prevents_second_writer(tmp_path: Path) -> None:
    cipher = _cipher(tmp_path)
    first = EmergencyStore(_store_path(tmp_path), cipher, writer_id="first")
    try:
        with pytest.raises(OwnershipUnavailableError):
            EmergencyStore(_store_path(tmp_path), cipher, writer_id="second")
        first.close()
        second = EmergencyStore(_store_path(tmp_path), cipher, writer_id="second")
        second.close()
    finally:
        first.close()


def test_schema_checksum_mismatch_is_rejected(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    db_path = store.db_path
    store.close()
    conn = sqlite3.connect(str(db_path), autocommit=True)
    try:
        conn.execute(
            "UPDATE emergency_schema_migrations SET checksum = 'tampered' "
            "WHERE version = 1"
        )
    finally:
        conn.close()
    _make_private(db_path)
    with pytest.raises(SchemaMismatchError):
        _new_store(tmp_path)


def test_schema_version_mismatch_is_rejected(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    db_path = store.db_path
    store.close()
    conn = sqlite3.connect(str(db_path), autocommit=True)
    try:
        conn.execute("UPDATE emergency_meta SET schema_version = 2 WHERE id = 1")
    finally:
        conn.close()
    _make_private(db_path)
    with pytest.raises(SchemaMismatchError):
        _new_store(tmp_path)


def test_key_identity_mismatch_is_rejected(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    db_path = store.db_path
    store.close()
    other_cipher = EmergencyCipher(
        tmp_path / "other-keys.json", 1, create_if_missing=True
    )
    with pytest.raises(KeyMismatchError):
        EmergencyStore(db_path, other_cipher, writer_id="other")


def test_unknown_existing_database_schema_is_rejected(tmp_path: Path) -> None:
    db_path = _store_path(tmp_path)
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name != "nt":
        os.chmod(db_path.parent, 0o700)
    conn = sqlite3.connect(str(db_path), autocommit=True)
    try:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    finally:
        conn.close()
    _make_private(db_path)
    with pytest.raises(SchemaMismatchError):
        EmergencyStore(db_path, _cipher(tmp_path), writer_id="writer")


def test_verify_integrity_detects_foreign_key_violation(
    store: EmergencyStore,
) -> None:
    conn = sqlite3.connect(str(store.db_path), autocommit=True)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO emergency_outbox(event_id, sequence, owner_id, topic, "
            "entity_type, entity_id, created_at) "
            "VALUES ('orphan', 999, 'owner', 'topic', 'entity', 'id', 'now')"
        )
    finally:
        conn.close()
    with pytest.raises(CorruptionDetected):
        store.verify_integrity()


def test_verify_integrity_detects_missing_meta(store: EmergencyStore) -> None:
    with store.write_transaction() as conn:
        conn.execute("DELETE FROM emergency_meta WHERE id = 1")
    with pytest.raises(CorruptionDetected):
        store.verify_integrity()


@pytest.mark.parametrize("fs_type", _NETWORK_FILESYSTEMS)
def test_validate_local_filesystem_rejects_network_types(
    tmp_path: Path, fs_type: str
) -> None:
    with pytest.raises(UnsafeFilesystemError):
        validate_local_filesystem(
            tmp_path / "db.sqlite", fs_type_resolver=lambda _path: fs_type
        )


def test_validate_local_filesystem_accepts_local_and_none(tmp_path: Path) -> None:
    validate_local_filesystem(
        tmp_path / "db.sqlite", fs_type_resolver=lambda _path: "ext4"
    )
    validate_local_filesystem(
        tmp_path / "db.sqlite", fs_type_resolver=lambda _path: "xfs"
    )
    validate_local_filesystem(
        tmp_path / "db.sqlite", fs_type_resolver=lambda _path: None
    )
    with pytest.raises(UnsafeFilesystemError):
        validate_local_filesystem(
            tmp_path / "db.sqlite", fs_type_resolver=lambda _path: "NFS4"
        )


def test_validate_local_filesystem_rejects_resolver_failure(tmp_path: Path) -> None:
    def fail(_path: Path) -> str | None:
        raise RuntimeError("resolver failure")

    with pytest.raises(UnsafeFilesystemError):
        validate_local_filesystem(tmp_path / "db.sqlite", fs_type_resolver=fail)


@pytest.mark.parametrize(
    "path",
    [
        Path("//server/share/state.sqlite"),
        Path("\\\\server\\share\\state.sqlite"),
    ],
)
def test_validate_local_filesystem_rejects_unc(path: Path) -> None:
    with pytest.raises(UnsafeFilesystemError):
        validate_local_filesystem(path, fs_type_resolver=lambda _path: "ext4")


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode and symlink semantics")
def test_validate_permissions_enforces_posix_modes(tmp_path: Path) -> None:
    directory = tmp_path / "emergency"
    validate_permissions(directory / "state.sqlite")
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    db_file = directory / "state.sqlite"
    db_file.write_bytes(b"data")
    os.chmod(db_file, 0o600)
    validate_permissions(db_file)
    validate_permissions(directory)

    os.chmod(db_file, 0o644)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(db_file)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(directory)
    os.chmod(db_file, 0o600)

    os.chmod(directory, 0o755)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(directory)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(db_file)
    os.chmod(directory, 0o700)

    symlink = tmp_path / "link.sqlite"
    symlink.symlink_to(db_file)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(symlink)
    dir_link = tmp_path / "emergency-link"
    dir_link.symlink_to(directory, target_is_directory=True)
    with pytest.raises(PermissionDeniedError):
        validate_permissions(dir_link)


def test_validate_permissions_accepts_stale_ipc_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "emergency"
    directory.mkdir(mode=0o700)
    if os.name != "nt":
        os.chmod(directory, 0o700)
    socket_entry = directory / "state.sqlite.ipc.sock"
    socket_entry.write_bytes(b"")
    if os.name != "nt":
        os.chmod(socket_entry, 0o600)

    original_is_file = Path.is_file
    original_lstat = Path.lstat

    def fake_is_file(self: Path) -> bool:
        if self == socket_entry:
            return False
        return original_is_file(self)

    def fake_lstat(self: Path) -> os.stat_result:
        if self == socket_entry:
            return os.stat_result((stat.S_IFSOCK | 0o600, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        return original_lstat(self)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(Path, "lstat", fake_lstat)
    validate_permissions(directory)


class _FullDiskConnection:
    def __init__(
        self, inner: sqlite3.Connection, *, error: sqlite3.OperationalError
    ) -> None:
        self._inner = inner
        self._error = error

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "COMMIT":
            raise self._error
        return self._inner.execute(sql, *args)

    def close(self) -> None:
        self._inner.close()


@pytest.mark.parametrize("error_kind", ["message", "errorcode"])
def test_write_transaction_maps_sqlite_full_to_low_disk_error(
    store: EmergencyStore, error_kind: str
) -> None:
    error = sqlite3.OperationalError("database or disk is full")
    if error_kind == "errorcode":
        error = sqlite3.OperationalError("write failed")
        error.sqlite_errorcode = sqlite3.SQLITE_FULL
    original = store._connection
    assert original is not None
    store._connection = _FullDiskConnection(original, error=error)  # ty: ignore[invalid-assignment]
    try:
        with pytest.raises(LowDiskError), store.write_transaction() as conn:
            conn.execute("UPDATE emergency_meta SET mode = 'recovering' WHERE id = 1")
    finally:
        store._connection = original
    assert store.read_meta()["mode"] == "normal"


def test_validate_disk_space_requires_minimum_or_double_db_and_wal(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "state.sqlite"
    db_file.write_bytes(b"x" * 100)
    wal_file = Path(f"{db_file}-wal")
    wal_file.write_bytes(b"y" * 100)

    validate_disk_space(
        db_file, min_free_bytes=0, disk_usage_fn=lambda _path: _Usage(1000, 0, 400)
    )
    validate_disk_space(
        db_file, min_free_bytes=0, disk_usage_fn=lambda _path: (1000, 0, 400)
    )
    with pytest.raises(LowDiskError):
        validate_disk_space(
            db_file,
            min_free_bytes=0,
            disk_usage_fn=lambda _path: _Usage(1000, 0, 399),
        )
    with pytest.raises(LowDiskError):
        validate_disk_space(
            db_file,
            min_free_bytes=500,
            disk_usage_fn=lambda _path: _Usage(1000, 0, 499),
        )


def test_writer_lock_metadata_contention_and_reacquire(tmp_path: Path) -> None:
    lock_path = tmp_path / "writer.lock"
    lock = WriterLock(lock_path)
    lock.acquire("writer-1")
    try:
        assert lock.is_held is True
        metadata = lock.metadata
        assert metadata is not None
        assert metadata["writer_id"] == "writer-1"
        assert metadata["pid"] == os.getpid()
        assert datetime.fromisoformat(metadata["started_at"]).tzinfo is not None
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
        assert raw == metadata

        contender = WriterLock(lock_path)
        with pytest.raises(OwnershipUnavailableError):
            contender.acquire("writer-2")
        assert contender.is_held is False
    finally:
        lock.release()
    assert lock.is_held is False

    with WriterLock(lock_path, "writer-3") as reacquired:
        assert reacquired.is_held is True
        assert reacquired.metadata is not None
        assert reacquired.metadata["writer_id"] == "writer-3"
    assert reacquired.is_held is False


def test_writer_lock_rejects_empty_writer_id(tmp_path: Path) -> None:
    lock = WriterLock(tmp_path / "writer.lock")
    with pytest.raises(ValueError):
        lock.acquire("")


def test_ipc_server_forwards_ping_status_and_write(tmp_path: Path) -> None:
    cipher = _cipher(tmp_path)
    store = EmergencyStore(_store_path(tmp_path), cipher, writer_id="ipc-writer")
    server = LocalWriterIPCServer(store)
    server.register_write_handler(lambda payload: store.update_meta(payload))
    server.register_handler(
        "conflict",
        lambda _payload: (_ for _ in ()).throw(
            VersionConflictError("version conflict")
        ),
    )
    server.start()
    client: LocalWriterIPCClient | None = None
    try:
        client = server.create_client()
        assert client.ping() is True
        status = client.status()
        assert status["owner_epoch"] == 0
        assert status["mode"] == "normal"

        result = client.write({"mode": "recovering"})
        assert result["mode"] == "recovering"
        assert store.read_meta()["mode"] == "recovering"

        with pytest.raises(VersionConflictError):
            client.request("conflict")
        with pytest.raises(EmergencyError):
            client.request("does-not-exist")

        wrong_token = LocalWriterIPCClient(server.endpoint, token="wrong-token")
        with pytest.raises(PermissionDeniedError):
            wrong_token.ping()

        if os.name != "nt":
            assert server.socket_path is not None
            assert stat.S_IMODE(server.socket_path.stat().st_mode) == 0o600
    finally:
        server.stop()
        store.close()

    assert client is not None
    with pytest.raises(OwnershipUnavailableError):
        client.ping()


def test_ipc_descriptor_enables_cross_process_discovery(tmp_path: Path) -> None:
    cipher = _cipher(tmp_path)
    store = EmergencyStore(_store_path(tmp_path), cipher, writer_id="ipc-writer")
    server = LocalWriterIPCServer(store)
    server.register_write_handler(lambda payload: store.update_meta(payload))
    server.start()
    descriptor_path = server.descriptor_path
    try:
        assert descriptor_path == Path(f"{store.db_path}.ipc.json")
        assert descriptor_path.is_file()
        if os.name != "nt":
            assert stat.S_IMODE(descriptor_path.stat().st_mode) == 0o600
        descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
        assert descriptor["token"] == server.token
        assert descriptor["kind"] == ("unix" if os.name != "nt" else "tcp")

        client = LocalWriterIPCClient.from_descriptor(descriptor_path)
        assert client.ping() is True
        assert client.status()["mode"] == "normal"
        result = client.write({"mode": "recovering"})
        assert result["mode"] == "recovering"
        assert store.read_meta()["mode"] == "recovering"
    finally:
        server.stop()
        store.close()
    assert not descriptor_path.exists()


def test_ipc_client_reports_unreachable_endpoint() -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    finally:
        probe.close()
    client = LocalWriterIPCClient(port=port, token="token", timeout=0.5)
    with pytest.raises(OwnershipUnavailableError):
        client.ping()


def test_ipc_client_requires_endpoint() -> None:
    with pytest.raises(ValueError):
        LocalWriterIPCClient()
