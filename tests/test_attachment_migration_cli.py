"""CLI migration between PostgreSQL attachment blobs and FileStorageProvider (#426)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml
from sqlalchemy import insert, select

from connection_fields import postgres_fields
from fake_s3_server import FakeS3Server
from pda_file_storage import (
    FileObjectMeta,
    FileStorageConfig,
    FileStorageProvider,
    S3CompatibleConfig,
    S3CompatibleProvider,
    SystemFileIOProvider,
    build_file_storage_provider,
)
from pda_persistence import attachment_migration
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import (
    BACKFILL_BATCH_SIZE,
    BackfillResult,
    backfill_legacy_attachment_blobs,
    name_binding,
)
from pda_persistence.db import (
    create_engine,
    create_null_pool_engine,
    create_sessionmaker,
)
from pda_persistence.schema import (
    attachment_blob,
    conversation,
    message_attachment,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher

ROOT = Path(__file__).resolve().parents[1]


class _SpyProvider:
    """Delegating provider recording calls and allowing a write hook."""

    def __init__(self, inner: FileStorageProvider) -> None:
        self.inner = inner
        self.calls: list[tuple[str, str]] = []
        self.write_hook: Callable[[str, bytes], Awaitable[None]] | None = None

    @property
    def adapter_type(self) -> str:
        return self.inner.adapter_type

    @property
    def fingerprint(self) -> str:
        return self.inner.fingerprint

    async def write(self, key: str, data: bytes) -> None:
        self.calls.append(("write", key))
        if self.write_hook is not None:
            await self.write_hook(key, data)
        await self.inner.write(key, data)

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        self.calls.append(("write_stream", key))
        await self.inner.write_stream(key, chunks)

    def read_stream(self, key: str) -> AsyncIterator[bytes]:
        self.calls.append(("read_stream", key))
        return self.inner.read_stream(key)

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        self.calls.append(("read_bytes", key))
        return await self.inner.read_bytes(key, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        self.calls.append(("delete", key))
        await self.inner.delete(key)

    async def stat(self, key: str) -> FileObjectMeta:
        self.calls.append(("stat", key))
        return await self.inner.stat(key)

    async def probe(self) -> None:
        self.calls.append(("probe", ""))
        await self.inner.probe()

    async def aclose(self) -> None:
        self.calls.append(("aclose", ""))
        await self.inner.aclose()


def _write_config(
    tmp_path: Path,
    dsn: str,
    *,
    name: str = "config.yaml",
    file_storage: dict[str, object] | None = None,
) -> Path:
    data: dict[str, object] = {
        "schema_version": 1,
        "server": {
            **postgres_fields(dsn),
            "origin": "https://companion.example.test",
            "timezone": "Asia/Seoul",
        },
    }
    if file_storage is not None:
        data["file_storage"] = file_storage
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _system_storage(root: Path) -> dict[str, object]:
    return {"adapter_type": "system_file_io", "root_dir": str(root)}


def _s3_storage(server: FakeS3Server, **overrides: object) -> dict[str, object]:
    storage: dict[str, object] = {
        "adapter_type": "s3_compatible",
        "endpoint": server.endpoint,
        "bucket": "test-bucket",
        "region": server.region,
        "access_key_id": server.access_key_id,
        "secret_access_key": server.secret_access_key,
        "path_style": True,
    }
    storage.update(overrides)
    return storage


def _s3_provider(storage: dict[str, object]) -> S3CompatibleProvider:
    return S3CompatibleProvider(S3CompatibleConfig.model_validate(storage))


def _legacy_blob(
    ref: UUID,
    ciphertext: bytes,
    *,
    key_version: int = 1,
    created_at: datetime | None = None,
) -> dict[str, object]:
    values: dict[str, object] = {
        "ref": ref,
        "content_cipher": ciphertext,
        "key_version": key_version,
    }
    if created_at is not None:
        values["created_at"] = created_at
    return values


def _provider_blob(
    ref: UUID,
    provider: FileStorageProvider,
    key: str,
    *,
    key_version: int = 1,
    created_at: datetime | None = None,
    state: str = "stored",
) -> dict[str, object]:
    values: dict[str, object] = {
        "ref": ref,
        "content_cipher": None,
        "key_version": key_version,
        "storage_adapter": provider.adapter_type,
        "storage_key": key,
        "storage_fingerprint": provider.fingerprint,
        "storage_state": state,
    }
    if created_at is not None:
        values["created_at"] = created_at
    return values


async def _migrate_db(dsn: str) -> None:
    assert await apply_migrations(dsn, ROOT / "migrations") != []


async def _seed_blobs(
    dsn: str,
    owner_id: UUID,
    blobs: list[dict[str, object]],
    *,
    insert_owner: bool = True,
) -> None:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            if insert_owner:
                await session.execute(insert(owner).values(id=owner_id))
            for values in blobs:
                await session.execute(
                    insert(attachment_blob).values(owner_id=owner_id, **values)
                )
    finally:
        await engine.dispose()


async def _seed_legacy_attachment(
    dsn: str,
    *,
    owner_id: UUID,
    ref: UUID,
    ciphertext: bytes,
    filename: str,
    key_version: int = 1,
) -> None:
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    attachment_id = uuid4()
    persona_id = uuid4()
    conversation_id = uuid4()
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(persona_traits).values(persona_id=persona_id, tone="concise")
            )
            await session.execute(
                insert(conversation).values(
                    id=conversation_id, owner_id=owner_id, persona_id=persona_id
                )
            )
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=ciphertext,
                    key_version=key_version,
                )
            )
            filename_cipher, filename_version = cipher.encrypt(
                filename, name_binding(attachment_id)
            )
            await session.execute(
                insert(message_attachment).values(
                    id=attachment_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=ref,
                    filename_cipher=filename_cipher,
                    filename_key_version=filename_version,
                    kind="text",
                    mime="text/plain",
                    size=len(ciphertext),
                    content_hash="0" * 64,
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
    finally:
        await engine.dispose()


async def _fetch_blob(dsn: str, ref: UUID) -> dict | None:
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


async def _fetch_all_blobs(dsn: str) -> list[dict]:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(attachment_blob).order_by(
                            attachment_blob.c.created_at, attachment_blob.c.ref
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]
    finally:
        await engine.dispose()


async def _write_file_object(root: Path, key: str, data: bytes) -> None:
    provider = SystemFileIOProvider(str(root))
    try:
        await provider.write(key, data)
    finally:
        await provider.aclose()


def _spy_factory(monkeypatch: pytest.MonkeyPatch) -> list[_SpyProvider]:
    spies: list[_SpyProvider] = []
    real_build = build_file_storage_provider

    def factory(config: FileStorageConfig) -> _SpyProvider:
        spy = _SpyProvider(real_build(config))
        spies.append(spy)
        return spy

    monkeypatch.setattr(attachment_migration, "build_file_storage_provider", factory)
    return spies


def _summary(captured: pytest.CaptureFixture[str]) -> dict[str, object]:
    return json.loads(captured.readouterr().out.strip())


def test_parser_defaults_and_invalid_args() -> None:
    args = attachment_migration.build_parser().parse_args([])
    assert args.config is None
    assert args.mode == "forward"
    assert args.dry_run is False
    assert args.batch_size == BACKFILL_BATCH_SIZE == 100
    assert args.max_retries == 3
    assert args.retry_delay_seconds == 0.5

    custom = attachment_migration.build_parser().parse_args(
        [
            "--mode",
            "reverse",
            "--dry-run",
            "--batch-size",
            "5",
            "--max-retries",
            "0",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert custom.mode == "reverse"
    assert custom.dry_run is True
    assert custom.batch_size == 5
    assert custom.max_retries == 0
    assert custom.retry_delay_seconds == 0.0

    invalid_args = [
        ["--mode", "sideways"],
        ["--batch-size", "0"],
        ["--batch-size", "-1"],
        ["--batch-size", "abc"],
        ["--max-retries", "-1"],
        ["--max-retries", "abc"],
        ["--retry-delay-seconds", "-0.1"],
        ["--retry-delay-seconds", "nan"],
        ["--retry-delay-seconds", "inf"],
    ]
    for argv in invalid_args:
        with pytest.raises(SystemExit) as error:
            attachment_migration.build_parser().parse_args(argv)
        assert error.value.code == 2


def test_config_errors_exit_2_without_path_or_secret_leak(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "sk-config-error-secret-never-echoed"

    missing = tmp_path / "missing-secret-config-location.yaml"
    result = attachment_migration.main(["--config", str(missing)])
    assert result == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert payload == {
        "mode": "forward",
        "dry_run": False,
        "adapter_type": None,
        "batches": 0,
        "eligible": 0,
        "copied": 0,
        "skipped": 0,
        "failed": 0,
        "retried": 0,
        "blocking": 0,
        "code": "config_missing",
    }
    assert "attachment_migration_config_error code=config_missing" in caplog.text
    combined = captured.out + captured.err + caplog.text
    for forbidden in (str(missing), missing.name, secret):
        assert forbidden not in combined

    corrupt = tmp_path / "corrupt-secret-config-location.yaml"
    corrupt.write_text(f"secret: {secret}\nbroken: [unclosed\n", encoding="utf-8")
    caplog.clear()
    result = attachment_migration.main(["--config", str(corrupt)])
    assert result == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert payload["code"] == "config_corrupt"
    combined = captured.out + captured.err + caplog.text
    assert "attachment_migration_config_error code=config_corrupt" in caplog.text
    for forbidden in (str(corrupt), corrupt.name, secret):
        assert forbidden not in combined

    invalid = tmp_path / "invalid-secret-config-location.yaml"
    invalid.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "origin": "https://localhost:9444",
                    "timezone": "Asia/Seoul",
                },
                "file_storage": {"adapter_type": secret},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    caplog.clear()
    result = attachment_migration.main(["--config", str(invalid)])
    assert result == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out.strip())
    assert payload["code"] == "invalid_config"
    combined = captured.out + captured.err + caplog.text
    assert "attachment_migration_config_error code=invalid_config" in caplog.text
    for forbidden in (str(invalid), invalid.name, secret):
        assert forbidden not in combined


def test_forward_system_file_io_migrates_and_is_idempotent(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    root = tmp_path / "files-root"
    provider = SystemFileIOProvider(str(root))
    base = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    refs = [uuid4() for _ in range(3)]
    ciphertexts = [f"cipher-{index}".encode() for index in range(3)]
    key_versions = [2, 5, 9]
    blobs = [
        _legacy_blob(
            refs[index],
            ciphertexts[index],
            key_version=key_versions[index],
            created_at=base + timedelta(seconds=index // 2),
        )
        for index in range(3)
    ]
    asyncio.run(_seed_blobs(postgres_dsn, owner_id, blobs))
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )

    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--batch-size",
            "2",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload == {
        "mode": "forward",
        "dry_run": False,
        "adapter_type": "system_file_io",
        "batches": 2,
        "eligible": 3,
        "copied": 3,
        "skipped": 0,
        "failed": 0,
        "retried": 0,
        "blocking": 0,
        "code": "ok",
    }
    rows = {row["ref"]: row for row in asyncio.run(_fetch_all_blobs(postgres_dsn))}
    for index, ref in enumerate(refs):
        row = rows[ref]
        assert row["storage_adapter"] == "system_file_io"
        assert row["storage_key"] == f"attachments/{owner_id}/{ref}"
        assert row["storage_fingerprint"] == provider.fingerprint
        assert row["storage_state"] == "stored"
        assert bytes(row["content_cipher"]) == ciphertexts[index]
        assert row["key_version"] == key_versions[index]
        disk = root / "attachments" / str(owner_id) / str(ref)
        assert disk.read_bytes() == ciphertexts[index]

    spies = _spy_factory(monkeypatch)
    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--batch-size",
            "2",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["eligible"] == 0
    assert payload["copied"] == 0
    assert payload["batches"] == 0
    assert payload["code"] == "ok"
    assert spies and spies[0].calls == [("aclose", "")]


def test_forward_fingerprint_mismatch_aborts_before_migration(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    root = tmp_path / "mismatch-files-root"
    provider = SystemFileIOProvider(str(root))
    base = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    legacy_ref, existing_ref = uuid4(), uuid4()
    ciphertext = b"legacy-cipher"
    other_fingerprint = f"{provider.adapter_type}:different-root"
    blobs: list[dict[str, object]] = [
        {
            "ref": existing_ref,
            "content_cipher": None,
            "key_version": 1,
            "storage_adapter": provider.adapter_type,
            "storage_key": f"attachments/{owner_id}/{existing_ref}",
            "storage_fingerprint": other_fingerprint,
            "storage_state": "stored",
            "created_at": base,
        },
        _legacy_blob(legacy_ref, ciphertext, created_at=base + timedelta(seconds=1)),
    ]
    asyncio.run(_seed_blobs(postgres_dsn, owner_id, blobs))
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )
    spies = _spy_factory(monkeypatch)

    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--mode",
            "forward",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 1
    payload = _summary(capsys)
    assert payload == {
        "mode": "forward",
        "dry_run": False,
        "adapter_type": "system_file_io",
        "batches": 0,
        "eligible": 0,
        "copied": 0,
        "skipped": 0,
        "failed": 0,
        "retried": 0,
        "blocking": 0,
        "code": "storage_fingerprint_mismatch",
    }
    assert spies and spies[0].calls == [("aclose", "")]
    assert (
        "attachment_migration_fingerprint_mismatch adapter=system_file_io"
        in caplog.text
    )
    combined = caplog.text + str(payload)
    for forbidden in (other_fingerprint, provider.fingerprint, str(root)):
        assert forbidden not in combined
    assert not root.exists()
    rows = {row["ref"]: row for row in asyncio.run(_fetch_all_blobs(postgres_dsn))}
    legacy_row = rows[legacy_ref]
    assert legacy_row["storage_adapter"] is None
    assert legacy_row["storage_key"] is None
    assert legacy_row["storage_fingerprint"] is None
    assert legacy_row["storage_state"] == "stored"
    assert bytes(legacy_row["content_cipher"]) == ciphertext
    existing_row = rows[existing_ref]
    assert existing_row["storage_adapter"] == provider.adapter_type
    assert existing_row["storage_key"] == f"attachments/{owner_id}/{existing_ref}"
    assert existing_row["storage_fingerprint"] == other_fingerprint
    assert existing_row["content_cipher"] is None


def test_forward_dry_run_counts_eligible_without_writes(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    root = tmp_path / "dry-run-files-root"
    refs = [uuid4(), uuid4()]
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [_legacy_blob(ref, b"cipher") for ref in refs],
        )
    )
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )
    spies = _spy_factory(monkeypatch)

    result = attachment_migration.main(
        ["--config", str(config_path), "--dry-run", "--batch-size", "1"]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["dry_run"] is True
    assert payload["eligible"] == 2
    assert payload["copied"] == 0
    assert payload["skipped"] == 0
    assert payload["failed"] == 0
    assert payload["blocking"] == 0
    assert payload["code"] == "ok"
    assert not root.exists()
    assert spies and spies[0].calls == [("aclose", "")]
    rows = asyncio.run(_fetch_all_blobs(postgres_dsn))
    assert all(row["storage_adapter"] is None for row in rows)
    assert all(bytes(row["content_cipher"]) == b"cipher" for row in rows)


def test_forward_s3_compatible_migrates_to_fake_s3_without_secret_leak(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    refs = [uuid4(), uuid4()]
    ciphertexts = [b"s3-cipher-1", b"s3-cipher-2"]
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [
                _legacy_blob(refs[index], ciphertexts[index], key_version=4)
                for index in range(2)
            ],
        )
    )
    with FakeS3Server(
        access_key_id="REDACT-S3-ACCESS-KEY",
        secret_access_key="REDACT-S3-SECRET-KEY",
    ) as server:
        storage = _s3_storage(server)
        provider = _s3_provider(storage)
        config_path = _write_config(
            tmp_path,
            postgres_dsn,
            name="s3-config-secret-location.yaml",
            file_storage=storage,
        )
        result = attachment_migration.main(
            ["--config", str(config_path), "--retry-delay-seconds", "0"]
        )
        captured = capsys.readouterr()
        assert result == 0
        payload = json.loads(captured.out.strip())
        assert payload["adapter_type"] == "s3_compatible"
        assert payload["copied"] == 2
        assert payload["failed"] == 0
        assert payload["code"] == "ok"
        rows = {row["ref"]: row for row in asyncio.run(_fetch_all_blobs(postgres_dsn))}
        for index, ref in enumerate(refs):
            row = rows[ref]
            assert row["storage_adapter"] == "s3_compatible"
            assert row["storage_fingerprint"] == provider.fingerprint
            assert row["storage_key"] == f"attachments/{owner_id}/{ref}"
            assert row["storage_state"] == "stored"
            assert bytes(row["content_cipher"]) == ciphertexts[index]
            stored = server.objects[
                ("test-bucket", f"pda/attachments/{owner_id}/{ref}")
            ]
            assert stored[0] == ciphertexts[index]
        combined = captured.out + captured.err + caplog.text
        for forbidden in (
            "REDACT-S3-ACCESS-KEY",
            "REDACT-S3-SECRET-KEY",
            "Authorization",
            "X-Amz-Signature",
            "Signature=",
            str(config_path),
        ):
            assert forbidden not in combined


def test_forward_retries_transient_s3_failure(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id, ref = uuid4(), uuid4()
    ciphertext = b"retry-cipher"
    asyncio.run(_seed_blobs(postgres_dsn, owner_id, [_legacy_blob(ref, ciphertext)]))
    with FakeS3Server() as server:
        server.fail_next.append(("PUT", 503))
        config_path = _write_config(
            tmp_path, postgres_dsn, file_storage=_s3_storage(server)
        )
        result = attachment_migration.main(
            [
                "--config",
                str(config_path),
                "--max-retries",
                "2",
                "--retry-delay-seconds",
                "0",
            ]
        )
        assert result == 0
        payload = _summary(capsys)
        assert payload["copied"] == 1
        assert payload["failed"] == 0
        assert payload["retried"] == 1
        assert payload["code"] == "ok"
        assert (
            server.objects[("test-bucket", f"pda/attachments/{owner_id}/{ref}")][0]
            == ciphertext
        )
        row = asyncio.run(_fetch_blob(postgres_dsn, ref))
        assert row is not None
        assert row["storage_adapter"] == "s3_compatible"


def test_forward_permanent_failure_leaves_legacy_row_and_rerun_resumes(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id, ref = uuid4(), uuid4()
    ciphertext = b"permanent-failure-cipher"
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [_legacy_blob(ref, ciphertext, key_version=8)],
        )
    )
    with FakeS3Server() as server:
        server.fail_next.append(("PUT", 503))
        config_path = _write_config(
            tmp_path, postgres_dsn, file_storage=_s3_storage(server)
        )
        result = attachment_migration.main(
            [
                "--config",
                str(config_path),
                "--max-retries",
                "0",
                "--retry-delay-seconds",
                "0",
            ]
        )
        assert result == 1
        payload = _summary(capsys)
        assert payload["failed"] == 1
        assert payload["copied"] == 0
        assert payload["code"] == "attachment_migration_incomplete"
        row = asyncio.run(_fetch_blob(postgres_dsn, ref))
        assert row is not None
        assert row["storage_adapter"] is None
        assert row["storage_key"] is None
        assert row["storage_fingerprint"] is None
        assert row["storage_state"] == "stored"
        assert bytes(row["content_cipher"]) == ciphertext
        assert row["key_version"] == 8
        assert ("test-bucket", f"pda/attachments/{owner_id}/{ref}") not in (
            server.objects
        )

        result = attachment_migration.main(
            ["--config", str(config_path), "--retry-delay-seconds", "0"]
        )
        assert result == 0
        payload = _summary(capsys)
        assert payload["copied"] == 1
        assert payload["failed"] == 0
        assert payload["code"] == "ok"
        row = asyncio.run(_fetch_blob(postgres_dsn, ref))
        assert row is not None
        assert row["storage_adapter"] == "s3_compatible"
        assert (
            server.objects[("test-bucket", f"pda/attachments/{owner_id}/{ref}")][0]
            == ciphertext
        )


def test_forward_interruption_exits_130_and_rerun_completes(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    root = tmp_path / "interrupt-files-root"
    base = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    refs = [uuid4(), uuid4()]
    ciphertexts = [b"interrupt-1", b"interrupt-2"]
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [
                _legacy_blob(
                    refs[index],
                    ciphertexts[index],
                    created_at=base + timedelta(seconds=index),
                )
                for index in range(2)
            ],
        )
    )
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )
    real = attachment_migration.migrate_legacy_blob_row
    calls = 0

    async def interrupting(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return await real(*args, **kwargs)

    monkeypatch.setattr(attachment_migration, "migrate_legacy_blob_row", interrupting)
    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--batch-size",
            "10",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 130
    payload = _summary(capsys)
    assert payload["code"] == "attachment_migration_interrupted"
    assert payload["copied"] == 1
    rows = {row["ref"]: row for row in asyncio.run(_fetch_all_blobs(postgres_dsn))}
    migrated = [ref for ref in refs if rows[ref]["storage_adapter"] == "system_file_io"]
    remaining = [ref for ref in refs if ref not in migrated]
    assert len(migrated) == 1
    assert len(remaining) == 1
    assert rows[remaining[0]]["storage_adapter"] is None

    monkeypatch.setattr(attachment_migration, "migrate_legacy_blob_row", real)
    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--batch-size",
            "10",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["copied"] == 1
    assert payload["code"] == "ok"
    rows = asyncio.run(_fetch_all_blobs(postgres_dsn))
    assert all(row["storage_adapter"] == "system_file_io" for row in rows)


def test_forward_concurrent_server_backfill_has_no_duplicate_side_effects(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id, ref = uuid4(), uuid4()
    ciphertext = b"concurrent-cipher"
    asyncio.run(_seed_blobs(postgres_dsn, owner_id, [_legacy_blob(ref, ciphertext)]))
    root = tmp_path / "concurrent-files-root"
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )
    real_build = build_file_storage_provider
    results: list[BackfillResult] = []
    spies: list[_SpyProvider] = []

    def factory(config: FileStorageConfig) -> _SpyProvider:
        inner = real_build(config)
        spy = _SpyProvider(inner)
        triggered = False

        async def hook(key: str, data: bytes) -> None:
            nonlocal triggered
            if triggered:
                return
            triggered = True
            engine = create_null_pool_engine(
                postgres_dsn, timeout=5.0, command_timeout=30.0
            )
            try:
                sessions = create_sessionmaker(engine)
                results.append(await backfill_legacy_attachment_blobs(sessions, inner))
            finally:
                await engine.dispose()

        spy.write_hook = hook
        spies.append(spy)
        return spy

    monkeypatch.setattr(attachment_migration, "build_file_storage_provider", factory)
    result = attachment_migration.main(
        ["--config", str(config_path), "--retry-delay-seconds", "0"]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["eligible"] == 1
    assert payload["copied"] == 0
    assert payload["skipped"] == 1
    assert payload["failed"] == 0
    assert payload["code"] == "ok"
    assert results and results[0].migrated == 1
    assert [op for op, _key in spies[0].calls if op == "delete"] == []
    row = asyncio.run(_fetch_blob(postgres_dsn, ref))
    assert row is not None
    assert row["storage_adapter"] == "system_file_io"
    assert row["storage_fingerprint"] == SystemFileIOProvider(str(root)).fingerprint
    assert row["storage_key"] == f"attachments/{owner_id}/{ref}"
    assert bytes(row["content_cipher"]) == ciphertext
    disk = root / "attachments" / str(owner_id) / str(ref)
    assert disk.read_bytes() == ciphertext


def test_reverse_system_file_io_restores_and_is_idempotent(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id, ref = uuid4(), uuid4()
    root = tmp_path / "reverse-files-root"
    provider = SystemFileIOProvider(str(root))
    key = f"attachments/{owner_id}/{ref}"
    ciphertext = b"reverse-cipher"
    asyncio.run(_write_file_object(root, key, ciphertext))
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [_provider_blob(ref, provider, key, key_version=6)],
        )
    )
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )

    spies = _spy_factory(monkeypatch)
    result = attachment_migration.main(
        ["--config", str(config_path), "--mode", "reverse", "--dry-run"]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["dry_run"] is True
    assert payload["eligible"] == 1
    assert payload["copied"] == 0
    assert payload["blocking"] == 0
    assert payload["code"] == "ok"
    assert spies[0].calls == [("aclose", "")]
    row = asyncio.run(_fetch_blob(postgres_dsn, ref))
    assert row is not None
    assert row["content_cipher"] is None

    monkeypatch.undo()
    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--mode",
            "reverse",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["mode"] == "reverse"
    assert payload["copied"] == 1
    assert payload["failed"] == 0
    assert payload["blocking"] == 0
    assert payload["code"] == "ok"
    row = asyncio.run(_fetch_blob(postgres_dsn, ref))
    assert row is not None
    assert bytes(row["content_cipher"]) == ciphertext
    assert row["key_version"] == 6
    assert row["storage_adapter"] == "system_file_io"
    assert row["storage_key"] == key
    assert row["storage_fingerprint"] == provider.fingerprint
    assert row["storage_state"] == "stored"

    spies = _spy_factory(monkeypatch)
    result = attachment_migration.main(
        ["--config", str(config_path), "--mode", "reverse"]
    )
    assert result == 0
    payload = _summary(capsys)
    assert payload["eligible"] == 0
    assert payload["copied"] == 0
    assert payload["code"] == "ok"
    assert spies[0].calls == [("aclose", "")]


def test_reverse_s3_compatible_restores_without_secret_leak(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id, ref = uuid4(), uuid4()
    ciphertext = b"reverse-s3-cipher"
    key = f"attachments/{owner_id}/{ref}"
    with FakeS3Server(
        access_key_id="REDACT-REV-ACCESS-KEY",
        secret_access_key="REDACT-REV-SECRET-KEY",
    ) as server:
        storage = _s3_storage(server)
        provider = _s3_provider(storage)
        server.objects[("test-bucket", f"pda/{key}")] = (
            ciphertext,
            datetime.now(UTC),
        )
        asyncio.run(
            _seed_blobs(
                postgres_dsn,
                owner_id,
                [_provider_blob(ref, provider, key, key_version=7)],
            )
        )
        config_path = _write_config(
            tmp_path,
            postgres_dsn,
            name="reverse-s3-config-location.yaml",
            file_storage=storage,
        )

        requests_before = len(server.requests)
        result = attachment_migration.main(
            ["--config", str(config_path), "--mode", "reverse", "--dry-run"]
        )
        captured_dry = capsys.readouterr()
        assert result == 0
        payload = json.loads(captured_dry.out.strip())
        assert payload["eligible"] == 1
        assert payload["copied"] == 0
        assert payload["blocking"] == 0
        assert payload["code"] == "ok"
        assert len(server.requests) == requests_before

        result = attachment_migration.main(
            [
                "--config",
                str(config_path),
                "--mode",
                "reverse",
                "--retry-delay-seconds",
                "0",
            ]
        )
        captured = capsys.readouterr()
        assert result == 0
        payload = json.loads(captured.out.strip())
        assert payload["copied"] == 1
        assert payload["blocking"] == 0
        assert payload["code"] == "ok"
        row = asyncio.run(_fetch_blob(postgres_dsn, ref))
        assert row is not None
        assert bytes(row["content_cipher"]) == ciphertext
        assert row["key_version"] == 7
        assert row["storage_fingerprint"] == provider.fingerprint

        requests_before = len(server.requests)
        result = attachment_migration.main(
            ["--config", str(config_path), "--mode", "reverse"]
        )
        captured_rerun = capsys.readouterr()
        assert result == 0
        payload = json.loads(captured_rerun.out.strip())
        assert payload["copied"] == 0
        assert payload["eligible"] == 0
        assert payload["code"] == "ok"
        assert len(server.requests) == requests_before

        combined = (
            captured_dry.out
            + captured_dry.err
            + captured.out
            + captured.err
            + captured_rerun.out
            + captured_rerun.err
            + caplog.text
        )
        for forbidden in (
            "REDACT-REV-ACCESS-KEY",
            "REDACT-REV-SECRET-KEY",
            "Authorization",
            "X-Amz-Signature",
            "Signature=",
            str(config_path),
        ):
            assert forbidden not in combined


def test_reverse_never_resurrects_pending_pending_delete_or_foreign_rows(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    root = tmp_path / "blocking-files-root"
    provider = SystemFileIOProvider(str(root))
    base = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    pending_ref, pending_delete_ref, foreign_ref = uuid4(), uuid4(), uuid4()
    blobs: list[dict[str, object]] = [
        {
            "ref": pending_ref,
            "content_cipher": None,
            "key_version": 1,
            "storage_adapter": provider.adapter_type,
            "storage_key": f"attachments/{owner_id}/{pending_ref}",
            "storage_fingerprint": provider.fingerprint,
            "storage_state": "pending",
            "created_at": base,
        },
        {
            "ref": pending_delete_ref,
            "content_cipher": None,
            "key_version": 1,
            "storage_adapter": provider.adapter_type,
            "storage_key": f"attachments/{owner_id}/{pending_delete_ref}",
            "storage_fingerprint": provider.fingerprint,
            "storage_state": "pending_delete",
            "created_at": base + timedelta(seconds=1),
        },
        {
            "ref": foreign_ref,
            "content_cipher": None,
            "key_version": 1,
            "storage_adapter": "s3_compatible",
            "storage_key": f"attachments/{owner_id}/{foreign_ref}",
            "storage_fingerprint": "s3_compatible:foreign",
            "storage_state": "stored",
            "created_at": base + timedelta(seconds=2),
        },
    ]
    asyncio.run(_seed_blobs(postgres_dsn, owner_id, blobs))
    config_path = _write_config(
        tmp_path, postgres_dsn, file_storage=_system_storage(root)
    )
    spies = _spy_factory(monkeypatch)

    result = attachment_migration.main(
        [
            "--config",
            str(config_path),
            "--mode",
            "reverse",
            "--retry-delay-seconds",
            "0",
        ]
    )
    assert result == 1
    payload = _summary(capsys)
    assert payload["mode"] == "reverse"
    assert payload["eligible"] == 0
    assert payload["copied"] == 0
    assert payload["skipped"] == 0
    assert payload["failed"] == 0
    assert payload["blocking"] == 3
    assert payload["code"] == "attachment_migration_incomplete"
    assert spies[0].calls == [("aclose", "")]
    assert not root.exists()
    rows = {row["ref"]: row for row in asyncio.run(_fetch_all_blobs(postgres_dsn))}
    for ref in (pending_ref, pending_delete_ref, foreign_ref):
        assert rows[ref]["content_cipher"] is None
    assert rows[pending_ref]["storage_state"] == "pending"
    assert rows[pending_delete_ref]["storage_state"] == "pending_delete"
    assert rows[foreign_ref]["storage_adapter"] == "s3_compatible"


def test_redaction_never_prints_seeded_data_secrets_or_paths(
    tmp_path: Path,
    postgres_dsn: str,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asyncio.run(_migrate_db(postgres_dsn))
    owner_id = uuid4()
    filename = "confidential-filename-never-logged.txt"
    plaintext = "REDACT-PLAINTEXT-MARKER"
    secret = "sk-redact-secret-marker"
    access_key = "REDACT-ACCESS-KEY-MARKER"
    secret_key = "REDACT-SECRET-KEY-MARKER"
    ciphertext = f"{plaintext} {secret} ciphertext-marker".encode()
    ref = uuid4()
    asyncio.run(
        _seed_legacy_attachment(
            postgres_dsn,
            owner_id=owner_id,
            ref=ref,
            ciphertext=ciphertext,
            filename=filename,
        )
    )
    with FakeS3Server(access_key_id=access_key, secret_access_key=secret_key) as server:
        storage = _s3_storage(server)
        config_path = _write_config(
            tmp_path,
            postgres_dsn,
            name="redact-config-location.yaml",
            file_storage=storage,
        )
        server.fail_next.append(("PUT", 503))
        result = attachment_migration.main(
            [
                "--config",
                str(config_path),
                "--max-retries",
                "0",
                "--retry-delay-seconds",
                "0",
            ]
        )
        captured = capsys.readouterr()
        assert result == 1
        assert "attachment_backfill_write_failed" in caplog.text
        combined = captured.out + captured.err + caplog.text
        for forbidden in (
            filename,
            plaintext,
            secret,
            access_key,
            secret_key,
            str(config_path),
        ):
            assert forbidden not in combined

    root = tmp_path / "redact-root-directory-never-logged"
    ref2 = uuid4()
    asyncio.run(
        _seed_blobs(
            postgres_dsn,
            owner_id,
            [_legacy_blob(ref2, b"second-cipher")],
            insert_owner=False,
        )
    )
    config_path2 = _write_config(
        tmp_path,
        postgres_dsn,
        name="redact-config-2.yaml",
        file_storage=_system_storage(root),
    )
    result = attachment_migration.main(
        ["--config", str(config_path2), "--retry-delay-seconds", "0"]
    )
    captured = capsys.readouterr()
    assert result == 0
    combined = captured.out + captured.err + caplog.text
    for forbidden in (
        filename,
        plaintext,
        secret,
        access_key,
        secret_key,
        str(config_path),
        str(config_path2),
        str(root),
    ):
        assert forbidden not in combined
