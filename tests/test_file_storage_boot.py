"""Boot wiring for the FileStorageProvider (ADR-041, issue #419)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select

from connection_fields import postgres_fields, redis_fields
from pda_api import server as server_module
from pda_api.server import ROOT, create_server_app
from pda_file_storage import (
    DEFAULT_ROOT_DIR,
    FileObjectMeta,
    FileStorageError,
    FileStorageErrorCode,
    SystemFileIOConfig,
    SystemFileIOProvider,
)
from pda_logging import shutdown_logging
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import (
    BackfillResult,
    backfill_legacy_attachment_blobs,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config
from pda_persistence.schema import attachment_blob, owner

ORIGIN = "https://testserver"


class _RecordingProvider:
    """Delegating provider that records calls and can fail deletes."""

    def __init__(
        self,
        inner: SystemFileIOProvider,
        *,
        delete_error: FileStorageErrorCode | None = None,
        write_error: FileStorageErrorCode | None = None,
    ) -> None:
        self._inner = inner
        self._delete_error = delete_error
        self._write_error = write_error
        self.calls: list[tuple[str, str]] = []
        self.closed = False
        self.delete_after_close = 0

    @property
    def adapter_type(self) -> str:
        return self._inner.adapter_type

    @property
    def fingerprint(self) -> str:
        return self._inner.fingerprint

    async def write(self, key: str, data: bytes) -> None:
        self.calls.append(("write", key))
        if self._write_error is not None:
            raise FileStorageError(self._write_error)
        await self._inner.write(key, data)

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        self.calls.append(("write_stream", key))
        await self._inner.write_stream(key, chunks)

    def read_stream(self, key: str) -> AsyncIterator[bytes]:
        self.calls.append(("read_stream", key))
        return self._inner.read_stream(key)

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        self.calls.append(("read_bytes", key))
        return await self._inner.read_bytes(key, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        self.calls.append(("delete", key))
        if self.closed:
            self.delete_after_close += 1
        if self._delete_error is not None:
            raise FileStorageError(self._delete_error)
        await self._inner.delete(key)

    async def stat(self, key: str) -> FileObjectMeta:
        self.calls.append(("stat", key))
        return await self._inner.stat(key)

    async def probe(self) -> None:
        self.calls.append(("probe", ""))
        await self._inner.probe()

    async def aclose(self) -> None:
        self.closed = True
        self.calls.append(("aclose", ""))
        await self._inner.aclose()


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


async def _seed_pending_delete(
    dsn: str,
    provider: SystemFileIOProvider,
    owner_id: UUID,
    ref: UUID,
) -> str:
    assert await apply_migrations(dsn, ROOT / "migrations") != []
    key = f"attachments/{owner_id}/{ref}"
    await provider.write(key, b"pending delete ciphertext")
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=None,
                    key_version=1,
                    storage_adapter=provider.adapter_type,
                    storage_key=key,
                    storage_fingerprint=provider.fingerprint,
                    storage_state="pending_delete",
                )
            )
    finally:
        await engine.dispose()
    return key


async def _blob_count_for_ref(dsn: str, ref: UUID) -> int:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(attachment_blob)
                .where(attachment_blob.c.ref == ref)
            )
        return int(count or 0)
    finally:
        await engine.dispose()


async def _blob_row_for_ref(dsn: str, ref: UUID) -> dict | None:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            row = (
                (
                    await session.execute(
                        select(attachment_blob).where(attachment_blob.c.ref == ref)
                    )
                )
                .mappings()
                .first()
            )
        return dict(row) if row is not None else None
    finally:
        await engine.dispose()


async def _seed_legacy_blob(
    dsn: str,
    owner_id: UUID,
    ref: UUID,
    ciphertext: bytes,
    *,
    key_version: int = 1,
    insert_owner: bool = True,
) -> None:
    await apply_migrations(dsn, ROOT / "migrations")
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            if insert_owner:
                await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=ciphertext,
                    key_version=key_version,
                )
            )
    finally:
        await engine.dispose()


async def _backfill_with_healthy_provider(
    dsn: str, provider: SystemFileIOProvider
) -> BackfillResult:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        return await backfill_legacy_attachment_blobs(sessions, provider)
    finally:
        await engine.dispose()


def _server_config(
    tmp_path: Path, postgres_dsn: str, redis_url: str
) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(redis_url),
            "origin": ORIGIN,
            "timezone": "Asia/Seoul",
            "chat_keys_ref": tmp_path / "chat-keys.json",
            "provider_keys_ref": tmp_path / "provider-keys.json",
            "provider_slot_root": tmp_path / "slots",
            "mcp_schedule_data_dir": tmp_path / "schedule",
            "vapid_keys_ref": tmp_path / "vapid-keys.json",
            "llm_connect_timeout_seconds": 5.0,
        }
    )


def _install_config(root: Path) -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "pda",
                "postgres_username": "owner",
                "origin": "https://localhost:9444",
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(),
        file_storage=SystemFileIOConfig(root_dir=str(root)),
    )


def _raw_server() -> dict[str, object]:
    return {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
        "origin": "https://localhost:9444",
        "timezone": "Asia/Seoul",
    }


def test_create_server_app_builds_configured_provider_without_disk_io(
    tmp_path: Path,
) -> None:
    root = tmp_path / "files"
    app = create_server_app(
        _server_config(
            tmp_path,
            "postgresql://owner:pw@db.example.test/pda",
            "redis://127.0.0.1:6379/0",
        ),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.adapter_type == "system_file_io"
    assert provider.fingerprint == SystemFileIOProvider(str(root)).fingerprint
    assert not root.exists()


def test_create_server_app_defaults_to_default_file_storage_config(
    tmp_path: Path,
) -> None:
    app = create_server_app(
        _server_config(
            tmp_path,
            "postgresql://owner:pw@db.example.test/pda",
            "redis://127.0.0.1:6379/0",
        ),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
    )

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(DEFAULT_ROOT_DIR).fingerprint


def test_lifespan_closes_file_storage_on_shutdown(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
) -> None:
    root = tmp_path / "files"
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert not root.exists()

    with TestClient(app, base_url=ORIGIN):
        assert app.state.file_storage is provider
        assert not root.exists()
        chat = app.state.chat
        assert chat is not None
        assert chat._attachments._file_storage is provider

    assert app.state.file_storage is None


def test_create_server_app_from_config_applies_file_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    root = tmp_path / "custom-files"
    write_install_config(config_path, _install_config(root))
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    try:
        app = server_module.create_server_app_from_config()
    finally:
        shutdown_logging(timeout=2.0)

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(str(root)).fingerprint
    assert not root.exists()


def test_create_server_app_from_config_defaults_when_file_storage_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"schema_version": 1, "server": _raw_server()}, sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    try:
        app = server_module.create_server_app_from_config()
    finally:
        shutdown_logging(timeout=2.0)

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(DEFAULT_ROOT_DIR).fingerprint


def test_create_server_app_from_config_rejects_unknown_file_storage_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-file-storage-secret-never-logged"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": _raw_server(),
                "file_storage": {"adapter_type": secret},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(SystemExit) as error,
    ):
        server_module.create_server_app_from_config()

    assert error.value.code == 2
    assert "install_config_error code=invalid_config" in caplog.text
    assert secret not in caplog.text


def test_lifespan_reaper_cleans_pending_delete_blob_and_object(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "files"
    owner_id, ref = uuid4(), uuid4()
    provider = SystemFileIOProvider(str(root))
    key = asyncio.run(_seed_pending_delete(postgres_dsn, provider, owner_id, ref))
    monkeypatch.setattr(server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05)
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert _wait_until(
            lambda: asyncio.run(_blob_count_for_ref(postgres_dsn, ref)) == 0
        )
        assert client.get("/health/live").status_code == 200
    assert not (root / "attachments" / str(owner_id) / str(ref)).exists()
    assert app.state.file_storage is None
    with pytest.raises(FileStorageError) as missing:
        asyncio.run(provider.read_bytes(key, max_bytes=4096))
    assert missing.value.code == "not_found"


def test_lifespan_reaper_failure_keeps_api_healthy_and_stops_before_aclose(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "files"
    owner_id, ref = uuid4(), uuid4()
    provider = SystemFileIOProvider(str(root))
    key = asyncio.run(_seed_pending_delete(postgres_dsn, provider, owner_id, ref))
    monkeypatch.setattr(server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05)
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    base_provider = app.state.file_storage
    assert isinstance(base_provider, SystemFileIOProvider)
    wrapper = _RecordingProvider(base_provider, delete_error="unavailable")
    app.state.file_storage = wrapper
    with TestClient(app, base_url=ORIGIN) as client:
        assert _wait_until(
            lambda: any(op == "delete" for op, _key in wrapper.calls)
        )
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code in (200, 503)
        assert client.get("/api/v1/setup/status").status_code in (200, 401)
        assert wrapper.closed is False
        # The failed delete leaves the row pending_delete and the object intact.
        assert asyncio.run(_blob_count_for_ref(postgres_dsn, ref)) == 1
        assert (root / "attachments" / str(owner_id) / str(ref)).exists()
    assert wrapper.closed is True
    assert wrapper.delete_after_close == 0
    assert app.state.file_storage is None
    delete_calls = [entry for entry in wrapper.calls if entry[0] == "delete"]
    time.sleep(0.2)
    assert [entry for entry in wrapper.calls if entry[0] == "delete"] == delete_calls
    assert wrapper.delete_after_close == 0
    assert asyncio.run(_blob_count_for_ref(postgres_dsn, ref)) == 1
    assert (root / "attachments" / str(owner_id) / str(ref)).exists()
    # The seeded object is still present because every delete failed.
    assert asyncio.run(provider.read_bytes(key, max_bytes=4096)) == (
        b"pending delete ciphertext"
    )


def test_lifespan_backfills_legacy_attachment_blob(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "files"
    owner_id, ref = uuid4(), uuid4()
    ciphertext = b"legacy-boot-ciphertext-verbatim"
    key_version = 7
    key = f"attachments/{owner_id}/{ref}"
    asyncio.run(
        _seed_legacy_blob(
            postgres_dsn, owner_id, ref, ciphertext, key_version=key_version
        )
    )
    provider = SystemFileIOProvider(str(root))
    monkeypatch.setattr(server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05)
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    with TestClient(app, base_url=ORIGIN) as client:

        def migrated() -> bool:
            row = asyncio.run(_blob_row_for_ref(postgres_dsn, ref))
            return (
                row is not None
                and row["storage_adapter"] == provider.adapter_type
            )

        assert _wait_until(migrated)
        assert client.get("/health/live").status_code == 200
        row = asyncio.run(_blob_row_for_ref(postgres_dsn, ref))
        assert row is not None
        assert row["storage_adapter"] == provider.adapter_type
        assert row["storage_key"] == key
        assert row["storage_fingerprint"] == provider.fingerprint
        assert row["storage_state"] == "stored"
        assert bytes(row["content_cipher"]) == ciphertext
        assert row["key_version"] == key_version
        assert asyncio.run(provider.read_bytes(key, max_bytes=4096)) == ciphertext
    assert app.state.file_storage is None
    assert (root / "attachments" / str(owner_id) / str(ref)).exists()


def test_lifespan_backfill_failure_is_isolated_from_reaper_and_api(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "files"
    owner_id = uuid4()
    pending_ref, legacy_ref = uuid4(), uuid4()
    legacy_ciphertext = b"legacy failure isolation ciphertext"
    provider = SystemFileIOProvider(str(root))
    asyncio.run(
        _seed_pending_delete(postgres_dsn, provider, owner_id, pending_ref)
    )
    asyncio.run(
        _seed_legacy_blob(
            postgres_dsn,
            owner_id,
            legacy_ref,
            legacy_ciphertext,
            insert_owner=False,
        )
    )
    legacy_key = f"attachments/{owner_id}/{legacy_ref}"
    monkeypatch.setattr(server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05)
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    base_provider = app.state.file_storage
    assert isinstance(base_provider, SystemFileIOProvider)
    wrapper = _RecordingProvider(base_provider, write_error="unavailable")
    app.state.file_storage = wrapper
    with TestClient(app, base_url=ORIGIN) as client:
        assert _wait_until(
            lambda: asyncio.run(_blob_count_for_ref(postgres_dsn, pending_ref)) == 0
            and any(op == "write" for op, _key in wrapper.calls)
        )
        assert client.get("/health/live").status_code == 200
        legacy_row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
        assert legacy_row is not None
        assert legacy_row["storage_adapter"] is None
        assert legacy_row["storage_key"] is None
        assert legacy_row["storage_fingerprint"] is None
        assert legacy_row["storage_state"] == "stored"
        assert bytes(legacy_row["content_cipher"]) == legacy_ciphertext
        assert not (root / "attachments" / str(owner_id) / str(legacy_ref)).exists()
    assert app.state.file_storage is None
    assert not (root / "attachments" / str(owner_id) / str(pending_ref)).exists()
    retry = asyncio.run(_backfill_with_healthy_provider(postgres_dsn, provider))
    assert retry == BackfillResult(migrated=1, skipped=0, failed=0)
    migrated = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
    assert migrated is not None
    assert migrated["storage_adapter"] == provider.adapter_type
    assert migrated["storage_key"] == legacy_key
    assert migrated["storage_fingerprint"] == provider.fingerprint
    assert migrated["storage_state"] == "stored"
    assert bytes(migrated["content_cipher"]) == legacy_ciphertext
    assert asyncio.run(provider.read_bytes(legacy_key, max_bytes=4096)) == (
        legacy_ciphertext
    )
