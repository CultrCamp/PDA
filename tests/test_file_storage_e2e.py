"""End-to-end FileStorageProvider flows (issue #428).

Covers bootstrap validation, install YAML persistence, server restart, setup
step 2, attachment round trips through S3-compatible and system file storage,
reaper retries, expiry, legacy dual-read/backfill, the operator migration CLI,
and a real ``python -m pda_api.server`` process.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from connection_fields import postgres_input, redis_input
from fake_s3_server import FakeS3Server, make_test_ssl_context
from pda_api import server as server_module
from pda_api.bootstrap_setup import create_bootstrap_setup_app
from pda_api.server import ROOT, create_server_app_from_config
from pda_file_storage import (
    DEFAULT_ROOT_DIR,
    FileObjectMeta,
    FileStorageError,
    FileStorageProvider,
    S3CompatibleConfig,
    S3CompatibleProvider,
    SystemFileIOConfig,
    SystemFileIOProvider,
    build_file_storage_provider,
)
from pda_logging import shutdown_logging
from pda_persistence import attachment_migration
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import blob_binding, name_binding
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ensure_key_ring
from pda_persistence.install_config import load_install_config
from pda_persistence.schema import (
    attachment_blob,
    conversation,
    message_attachment,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher
from test_server_boot import (
    _headers,
    _login,
    _register_owner,
    _setup_input,
    _SyntheticProvider,
)

ORIGIN = "https://testserver"
ACCESS_KEY = "REDACT-E2E-ACCESS-KEY"
SECRET_KEY = "REDACT-E2E-SECRET-KEY"
PROVIDER_SECRET = "sk-e2e-provider-secret-never-logged"
MODEL = "synthetic-chat"
BUCKET = "test-bucket"
FILE_STORAGE_UNREACHABLE_MESSAGE = "파일 저장소에 연결할 수 없습니다."


def _s3_storage(server: FakeS3Server, **overrides: object) -> dict[str, object]:
    storage: dict[str, object] = {
        "adapter_type": "s3_compatible",
        "endpoint": server.endpoint,
        "bucket": BUCKET,
        "region": server.region,
        "access_key_id": server.access_key_id,
        "secret_access_key": server.secret_access_key,
        "path_style": True,
    }
    storage.update(overrides)
    return storage


def _system_storage(root: Path) -> dict[str, object]:
    return {"adapter_type": "system_file_io", "root_dir": str(root)}


def _bootstrap_body(
    postgres_dsn: str,
    redis_url: str,
    file_storage: dict[str, object],
    *,
    origin: str = ORIGIN,
) -> dict[str, object]:
    return {
        "origin": origin,
        "timezone": "Asia/Seoul",
        "postgres": postgres_input(postgres_dsn),
        "redis": redis_input(redis_url),
        "file_storage": file_storage,
    }


def _take_setup_token(capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    captured = capsys.readouterr()
    for line in captured.out.splitlines():
        if line.startswith("setup_token="):
            return line.split("=", 1)[1], captured.out + captured.err
    raise AssertionError(f"setup token was not printed to stdout: {captured.out!r}")


def _wait_until(predicate: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _assert_markers_absent(text: str, markers: tuple[str, ...]) -> None:
    for marker in markers:
        assert marker not in text, f"leaked marker: {marker}"


class _FailFirstDeleteProvider:
    """Delegate to a real provider but fail the first delete once."""

    def __init__(self, inner: FileStorageProvider) -> None:
        self.inner = inner
        self.delete_calls: list[str] = []
        self.failures_remaining = 1

    @property
    def adapter_type(self) -> str:
        return self.inner.adapter_type

    @property
    def fingerprint(self) -> str:
        return self.inner.fingerprint

    async def write(self, key: str, data: bytes) -> None:
        await self.inner.write(key, data)

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        await self.inner.write_stream(key, chunks)

    def read_stream(self, key: str) -> AsyncIterator[bytes]:
        return self.inner.read_stream(key)

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        return await self.inner.read_bytes(key, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        self.delete_calls.append(key)
        if self.failures_remaining > 0:
            self.failures_remaining -= 1
            raise FileStorageError("unavailable")
        await self.inner.delete(key)

    async def stat(self, key: str) -> FileObjectMeta:
        return await self.inner.stat(key)

    async def probe(self) -> None:
        await self.inner.probe()

    async def aclose(self) -> None:
        await self.inner.aclose()


async def _blob_row_for_attachment(dsn: str, attachment_id: UUID) -> dict | None:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            row = (
                (
                    await session.execute(
                        select(attachment_blob)
                        .join(
                            message_attachment,
                            message_attachment.c.ref == attachment_blob.c.ref,
                        )
                        .where(message_attachment.c.id == attachment_id)
                    )
                )
                .mappings()
                .first()
            )
        return dict(row) if row is not None else None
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


async def _owner_and_conversation(dsn: str) -> tuple[UUID, UUID]:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            row = (
                await session.execute(
                    select(owner.c.id, conversation.c.id)
                    .join(conversation, conversation.c.owner_id == owner.c.id)
                    .limit(1)
                )
            ).first()
        assert row is not None
        return row[0], row[1]
    finally:
        await engine.dispose()


async def _backdate_attachment_expiry(
    dsn: str, attachment_id: UUID, expires_at: datetime
) -> None:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(
                update(message_attachment)
                .where(message_attachment.c.id == attachment_id)
                .values(expires_at=expires_at)
            )
    finally:
        await engine.dispose()


async def _seed_legacy_attachment(
    dsn: str,
    *,
    owner_id: UUID,
    conversation_id: UUID,
    attachment_id: UUID,
    ref: UUID,
    ciphertext: bytes,
    key_version: int,
    cipher: ChatCipher,
    filename: str,
) -> None:
    filename_cipher, filename_version = cipher.encrypt(
        filename, name_binding(attachment_id)
    )
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=ciphertext,
                    key_version=key_version,
                )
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
                    content_hash=hashlib.sha256(ciphertext).hexdigest(),
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
    finally:
        await engine.dispose()


async def _seed_cli_legacy_attachment(
    dsn: str,
    *,
    owner_id: UUID,
    persona_id: UUID,
    conversation_id: UUID,
    attachment_id: UUID,
    ref: UUID,
    ciphertext: bytes,
    key_version: int,
    cipher: ChatCipher,
    filename: str,
) -> None:
    filename_cipher, filename_version = cipher.encrypt(
        filename, name_binding(attachment_id)
    )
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
                    content_hash=hashlib.sha256(ciphertext).hexdigest(),
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
    finally:
        await engine.dispose()


async def _seed_provider_blob(
    dsn: str,
    *,
    owner_id: UUID,
    ref: UUID,
    provider: FileStorageProvider,
    key: str,
    key_version: int,
) -> None:
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=None,
                    key_version=key_version,
                    storage_adapter=provider.adapter_type,
                    storage_key=key,
                    storage_fingerprint=provider.fingerprint,
                    storage_state="stored",
                )
            )
    finally:
        await engine.dispose()


async def _write_file_object(root: Path, key: str, data: bytes) -> None:
    provider = SystemFileIOProvider(str(root))
    try:
        await provider.write(key, data)
    finally:
        await provider.aclose()


def _register_synthetic_provider(client: TestClient, endpoint: str) -> str:
    created = client.post(
        "/api/v1/providers",
        headers=_headers(client),
        json={
            "provider_key": "synthetic",
            "endpoint": endpoint,
            "capabilities": ["llm"],
            "capability_models": {"llm": MODEL},
            "api_key": PROVIDER_SECRET,
        },
    )
    assert created.status_code == 201, created.text
    assert PROVIDER_SECRET not in created.text
    provider_id = str(created.json()["id"])
    tested = client.post(
        f"/api/v1/providers/{provider_id}/test",
        headers=_headers(client),
    )
    assert tested.json()["status"] == "ok"
    assert PROVIDER_SECRET not in tested.text
    return provider_id


def test_bootstrap_s3_restart_step2_attachment_round_trip(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    caplog.set_level(logging.DEBUG)
    outputs: list[str] = []
    response_texts: list[str] = []
    try:
        with FakeS3Server(
            access_key_id=ACCESS_KEY, secret_access_key=SECRET_KEY
        ) as server:
            body = _bootstrap_body(postgres_dsn, fake_redis_url, _s3_storage(server))
            bootstrap_app = create_server_app_from_config()
            token, captured = _take_setup_token(capsys)
            outputs.append(captured)
            with TestClient(bootstrap_app, base_url="https://localhost:9444") as client:
                status = client.get("/api/v1/setup/bootstrap/status")
                response_texts.append(status.text)
                assert status.status_code == 200
                payload = status.json()
                assert payload["required"] is True
                assert payload["config_file"] == "config.yaml"
                assert payload["defaults"]["file_storage"] == {
                    "adapter_type": "system_file_io",
                    "root_dir": DEFAULT_ROOT_DIR,
                }
                validated = client.post(
                    "/api/v1/setup/bootstrap/validate",
                    headers={"X-Setup-Token": token},
                    json=body,
                )
                response_texts.append(validated.text)
                assert validated.status_code == 200
                assert validated.json() == {"valid": True, "errors": []}
                assert [record.method for record in server.requests] == [
                    "PUT",
                    "GET",
                    "DELETE",
                ]
                assert server.objects == {}
                assert not config_path.exists()
                completed = client.post(
                    "/api/v1/setup/bootstrap/complete",
                    headers={"X-Setup-Token": token},
                    json=body,
                )
                response_texts.append(completed.text)
                assert completed.status_code == 200
                assert completed.json()["saved"] is True

            assert config_path.exists()
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            assert raw["file_storage"]["adapter_type"] == "s3_compatible"
            assert raw["file_storage"]["endpoint"] == server.endpoint
            assert raw["file_storage"]["bucket"] == BUCKET
            assert raw["file_storage"]["access_key_id"] == ACCESS_KEY
            assert raw["file_storage"]["secret_access_key"] == SECRET_KEY
            if os.name == "posix":
                assert config_path.stat().st_mode & 0o777 == 0o600

            requests_before_restart = len(server.requests)
            monkeypatch.setattr(
                server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05
            )
            restarted = create_server_app_from_config()
            captured = capsys.readouterr()
            outputs.append(captured.out + captured.err)
            assert len(server.requests) == requests_before_restart
            provider = restarted.state.file_storage
            assert isinstance(provider, S3CompatibleProvider)

            with _SyntheticProvider(PROVIDER_SECRET) as synthetic:
                endpoint = f"http://127.0.0.1:{synthetic.port}/v1"
                with TestClient(restarted, base_url=ORIGIN) as client:
                    token2, captured = _take_setup_token(capsys)
                    outputs.append(captured)
                    device = _register_owner(client, token2)
                    _register_synthetic_provider(client, endpoint)
                    completed = client.post(
                        "/api/v1/setup/complete",
                        headers=_headers(client),
                        json=_setup_input(postgres_dsn, fake_redis_url),
                    )
                    response_texts.append(completed.text)
                    assert completed.status_code == 200
                    assert PROVIDER_SECRET not in completed.text

                    install = load_install_config(config_path)
                    assert isinstance(install.file_storage, S3CompatibleConfig)
                    assert install.file_storage.endpoint == server.endpoint
                    assert install.file_storage.bucket == BUCKET
                    assert install.file_storage.access_key_id == ACCESS_KEY
                    assert install.file_storage.secret_access_key == SECRET_KEY
                    assert install.file_storage.path_style is True
                    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                    assert raw["file_storage"]["secret_access_key"] == SECRET_KEY
                    assert raw["file_storage"]["access_key_id"] == ACCESS_KEY

                    setup_status = client.get("/api/v1/setup/status")
                    response_texts.append(setup_status.text)
                    assert setup_status.status_code == 200
                    assert setup_status.json()["completed"] is True
                    providers = client.get("/api/v1/providers")
                    response_texts.append(providers.text)
                    assert providers.status_code == 200
                    assert ACCESS_KEY not in setup_status.text
                    assert SECRET_KEY not in setup_status.text
                    assert ACCESS_KEY not in providers.text
                    assert SECRET_KEY not in providers.text

                    plaintext = b"e2e-s3-attachment-plaintext-marker"
                    uploaded = client.post(
                        "/api/v1/attachments",
                        headers=_headers(client),
                        data={"consent": "true"},
                        files={"file": ("e2e-notes.txt", plaintext, "text/plain")},
                    )
                    response_texts.append(uploaded.text)
                    assert uploaded.status_code == 201, uploaded.text
                    attachment_id = UUID(uploaded.json()["id"])
                    row = asyncio.run(
                        _blob_row_for_attachment(postgres_dsn, attachment_id)
                    )
                    assert row is not None
                    owner_id = row["owner_id"]
                    ref = row["ref"]
                    assert row["storage_adapter"] == "s3_compatible"
                    assert row["storage_state"] == "stored"
                    assert row["content_cipher"] is None
                    assert row["storage_fingerprint"] == provider.fingerprint
                    assert row["storage_key"] == f"attachments/{owner_id}/{ref}"
                    stored_key = (BUCKET, f"pda/attachments/{owner_id}/{ref}")
                    stored, _modified = server.objects[stored_key]
                    assert stored != plaintext
                    assert plaintext not in stored
                    download = client.get(
                        f"/api/v1/attachments/{attachment_id}/content"
                    )
                    assert download.status_code == 200
                    assert download.content == plaintext
                    assert download.headers["cache-control"] == "no-store"

                    server.fail_next.append(("DELETE", 503))
                    deleted = client.delete(
                        f"/api/v1/attachments/{attachment_id}",
                        headers=_headers(client),
                    )
                    response_texts.append(deleted.text)
                    assert deleted.status_code == 200
                    assert deleted.json()["status"] == "deleted"
                    pending = asyncio.run(_blob_row_for_ref(postgres_dsn, ref))
                    assert pending is not None
                    assert pending["storage_state"] == "pending_delete"
                    assert pending["content_cipher"] is None
                    assert _wait_until(
                        lambda: (
                            asyncio.run(_blob_count_for_ref(postgres_dsn, ref)) == 0
                            and stored_key not in server.objects
                        ),
                        timeout=10.0,
                    )
                    delete_statuses = [
                        record.status
                        for record in server.requests
                        if record.method == "DELETE"
                        and record.key == f"pda/attachments/{owner_id}/{ref}"
                    ]
                    assert 503 in delete_statuses
                    assert delete_statuses[-1] in (200, 204)

                    second_plaintext = b"e2e-s3-expiring-plaintext"
                    second = client.post(
                        "/api/v1/attachments",
                        headers=_headers(client),
                        data={"consent": "true"},
                        files={
                            "file": ("expiring.txt", second_plaintext, "text/plain")
                        },
                    )
                    response_texts.append(second.text)
                    assert second.status_code == 201, second.text
                    second_id = UUID(second.json()["id"])
                    second_row = asyncio.run(
                        _blob_row_for_attachment(postgres_dsn, second_id)
                    )
                    assert second_row is not None
                    second_ref = second_row["ref"]
                    second_key = (BUCKET, f"pda/attachments/{owner_id}/{second_ref}")
                    assert second_key in server.objects
                    asyncio.run(
                        _backdate_attachment_expiry(
                            postgres_dsn,
                            second_id,
                            datetime.now(UTC) - timedelta(minutes=1),
                        )
                    )
                    portal = client.portal
                    assert portal is not None
                    cleanup = portal.call(
                        restarted.state.chat.cleanup_expired,
                        owner_id,
                        datetime.now(UTC),
                    )
                    assert cleanup.attachments_expired >= 1
                    expired_row = asyncio.run(
                        _blob_row_for_ref(postgres_dsn, second_ref)
                    )
                    assert expired_row is not None
                    assert expired_row["storage_state"] == "pending_delete"
                    assert expired_row["content_cipher"] is None
                    assert _wait_until(
                        lambda: (
                            asyncio.run(_blob_count_for_ref(postgres_dsn, second_ref))
                            == 0
                            and second_key not in server.objects
                        ),
                        timeout=10.0,
                    )

            install = load_install_config(config_path)
            cipher = ensure_key_ring(
                install.server.chat_keys_ref, install.server.active_key_version
            )
            owner_id_db, conversation_id = asyncio.run(
                _owner_and_conversation(postgres_dsn)
            )
            assert owner_id_db == owner_id
            legacy_id, legacy_ref = uuid4(), uuid4()
            legacy_plaintext = b"e2e-legacy-db-only-plaintext"
            legacy_ciphertext, legacy_version = cipher.encrypt_bytes(
                legacy_plaintext, blob_binding(legacy_ref)
            )
            legacy_key = (BUCKET, f"pda/attachments/{owner_id}/{legacy_ref}")

            monkeypatch.setattr(
                server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 3600
            )
            slow_app = create_server_app_from_config()
            with TestClient(slow_app, base_url=ORIGIN) as client:
                _login(client, device)
                asyncio.run(
                    _seed_legacy_attachment(
                        postgres_dsn,
                        owner_id=owner_id,
                        conversation_id=conversation_id,
                        attachment_id=legacy_id,
                        ref=legacy_ref,
                        ciphertext=legacy_ciphertext,
                        key_version=legacy_version,
                        cipher=cipher,
                        filename="legacy.txt",
                    )
                )
                legacy_content = client.get(f"/api/v1/attachments/{legacy_id}/content")
                assert legacy_content.status_code == 200
                assert legacy_content.content == legacy_plaintext
                legacy_row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
                assert legacy_row is not None
                assert legacy_row["storage_adapter"] is None
                assert legacy_row["storage_key"] is None
                assert legacy_row["storage_fingerprint"] is None
                assert legacy_row["storage_state"] == "stored"
                assert bytes(legacy_row["content_cipher"]) == legacy_ciphertext
                assert legacy_key not in server.objects

            monkeypatch.setattr(
                server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05
            )
            fast_app = create_server_app_from_config()
            with TestClient(fast_app, base_url=ORIGIN) as client:
                _login(client, device)

                def backfilled() -> bool:
                    row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
                    return row is not None and row["storage_adapter"] == "s3_compatible"

                assert _wait_until(backfilled, timeout=10.0)
                legacy_row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
                assert legacy_row is not None
                assert legacy_row["storage_adapter"] == "s3_compatible"
                assert legacy_row["storage_key"] == (
                    f"attachments/{owner_id}/{legacy_ref}"
                )
                assert legacy_row["storage_fingerprint"] == (
                    fast_app.state.file_storage.fingerprint
                )
                assert legacy_row["storage_state"] == "stored"
                assert bytes(legacy_row["content_cipher"]) == legacy_ciphertext
                assert legacy_row["key_version"] == legacy_version
                assert server.objects[legacy_key][0] == legacy_ciphertext
                legacy_content = client.get(f"/api/v1/attachments/{legacy_id}/content")
                assert legacy_content.status_code == 200
                assert legacy_content.content == legacy_plaintext
    finally:
        shutdown_logging(timeout=2.0)
        captured = capsys.readouterr()
        outputs.append(captured.out + captured.err)

    combined = "\n".join([*response_texts, *outputs, caplog.text])
    _assert_markers_absent(combined, (ACCESS_KEY, SECRET_KEY, PROVIDER_SECRET))


@pytest.mark.parametrize(
    ("hostname", "expired"),
    [
        ("127.0.0.1", False),
        ("wrong.example.test", False),
        ("127.0.0.1", True),
    ],
    ids=["self-signed", "wrong-hostname", "expired"],
)
def test_bootstrap_validate_rejects_invalid_https_certificates(
    hostname: str,
    expired: bool,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    caplog.set_level(logging.DEBUG)
    outputs: list[str] = []
    try:
        context = make_test_ssl_context(tmp_path, hostname=hostname, expired=expired)
        with FakeS3Server(
            ssl_context=context,
            access_key_id=ACCESS_KEY,
            secret_access_key=SECRET_KEY,
        ) as server:
            body = _bootstrap_body(postgres_dsn, fake_redis_url, _s3_storage(server))
            app = create_server_app_from_config()
            token, captured = _take_setup_token(capsys)
            outputs.append(captured)
            with TestClient(app, base_url="https://localhost:9444") as client:
                response = client.post(
                    "/api/v1/setup/bootstrap/validate",
                    headers={"X-Setup-Token": token},
                    json=body,
                )
            outputs.append(response.text)
            assert response.status_code == 200
            assert response.json() == {
                "valid": False,
                "errors": [
                    {
                        "field": "file_storage",
                        "code": "file_storage_unreachable",
                        "message": FILE_STORAGE_UNREACHABLE_MESSAGE,
                    }
                ],
            }
            assert server.requests == []
            assert not config_path.exists()
    finally:
        shutdown_logging(timeout=2.0)
        captured = capsys.readouterr()
        outputs.append(captured.out + captured.err)

    combined = "\n".join([*outputs, caplog.text])
    _assert_markers_absent(combined, (ACCESS_KEY, SECRET_KEY))


@pytest.mark.parametrize("adapter", ["system_file_io", "s3_compatible"])
def test_operator_cli_forward_reverse_with_bootstrap_yaml(
    adapter: str,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    caplog.set_level(logging.DEBUG)
    outputs: list[str] = []
    filename = "confidential-e2e-filename.txt"
    plaintext_marker = "REDACT-E2E-PLAINTEXT-MARKER"
    try:
        with FakeS3Server(
            access_key_id=ACCESS_KEY, secret_access_key=SECRET_KEY
        ) as server:
            root: Path | None = None
            if adapter == "s3_compatible":
                storage = _s3_storage(server)
            else:
                root = tmp_path / "files"
                storage = _system_storage(root)
            app = create_bootstrap_setup_app(
                config_path=config_path,
                dist_path=tmp_path / "dist",
                models_path=tmp_path / "models",
            )
            token, captured = _take_setup_token(capsys)
            outputs.append(captured)
            body = _bootstrap_body(postgres_dsn, fake_redis_url, storage)
            with TestClient(app, base_url="https://localhost:9444") as client:
                completed = client.post(
                    "/api/v1/setup/bootstrap/complete",
                    headers={"X-Setup-Token": token},
                    json=body,
                )
            outputs.append(completed.text)
            assert completed.status_code == 200
            install = load_install_config(config_path)
            assert install.file_storage.adapter_type == adapter
            provider = build_file_storage_provider(install.file_storage)
            asyncio.run(apply_migrations(postgres_dsn, ROOT / "migrations"))
            owner_id = uuid4()
            persona_id = uuid4()
            conversation_id = uuid4()
            attachment_id = uuid4()
            ref1 = uuid4()
            ciphertext1 = f"{plaintext_marker} ciphertext-one".encode()
            cipher = ChatCipher({1: bytes(range(32))}, 1)
            asyncio.run(
                _seed_cli_legacy_attachment(
                    postgres_dsn,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    conversation_id=conversation_id,
                    attachment_id=attachment_id,
                    ref=ref1,
                    ciphertext=ciphertext1,
                    key_version=5,
                    cipher=cipher,
                    filename=filename,
                )
            )
            capsys.readouterr()
            caplog.clear()

            result = attachment_migration.main(
                [
                    "--config",
                    str(config_path),
                    "--retry-delay-seconds",
                    "0",
                ]
            )
            captured = capsys.readouterr()
            outputs.append(captured.out + captured.err)
            assert result == 0
            payload = json.loads(captured.out.strip())
            assert payload["mode"] == "forward"
            assert payload["adapter_type"] == adapter
            assert payload["copied"] == 1
            assert payload["failed"] == 0
            assert payload["code"] == "ok"
            row = asyncio.run(_blob_row_for_ref(postgres_dsn, ref1))
            assert row is not None
            assert row["storage_adapter"] == adapter
            assert row["storage_fingerprint"] == provider.fingerprint
            assert row["storage_key"] == f"attachments/{owner_id}/{ref1}"
            assert row["storage_state"] == "stored"
            assert bytes(row["content_cipher"]) == ciphertext1
            assert row["key_version"] == 5
            if adapter == "s3_compatible":
                assert (
                    server.objects[(BUCKET, f"pda/attachments/{owner_id}/{ref1}")][0]
                    == ciphertext1
                )
            else:
                assert root is not None
                assert (
                    root / "attachments" / str(owner_id) / str(ref1)
                ).read_bytes() == ciphertext1

            result = attachment_migration.main(
                [
                    "--config",
                    str(config_path),
                    "--retry-delay-seconds",
                    "0",
                ]
            )
            captured = capsys.readouterr()
            outputs.append(captured.out + captured.err)
            assert result == 0
            payload = json.loads(captured.out.strip())
            assert payload["eligible"] == 0
            assert payload["copied"] == 0
            assert payload["code"] == "ok"

            ref2 = uuid4()
            key2 = f"attachments/{owner_id}/{ref2}"
            ciphertext2 = b"E2E-REVERSE-CIPHERTEXT"
            key_version2 = 6
            if adapter == "s3_compatible":
                server.objects[(BUCKET, f"pda/{key2}")] = (
                    ciphertext2,
                    datetime.now(UTC),
                )
            else:
                assert root is not None
                asyncio.run(_write_file_object(root, key2, ciphertext2))
            asyncio.run(
                _seed_provider_blob(
                    postgres_dsn,
                    owner_id=owner_id,
                    ref=ref2,
                    provider=provider,
                    key=key2,
                    key_version=key_version2,
                )
            )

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
            outputs.append(captured.out + captured.err)
            assert result == 0
            payload = json.loads(captured.out.strip())
            assert payload["mode"] == "reverse"
            assert payload["copied"] == 1
            assert payload["blocking"] == 0
            assert payload["code"] == "ok"
            row = asyncio.run(_blob_row_for_ref(postgres_dsn, ref2))
            assert row is not None
            assert bytes(row["content_cipher"]) == ciphertext2
            assert row["key_version"] == key_version2
            assert row["storage_adapter"] == adapter
            assert row["storage_key"] == key2
            assert row["storage_fingerprint"] == provider.fingerprint
            assert row["storage_state"] == "stored"

            result = attachment_migration.main(
                ["--config", str(config_path), "--mode", "reverse"]
            )
            captured = capsys.readouterr()
            outputs.append(captured.out + captured.err)
            assert result == 0
            payload = json.loads(captured.out.strip())
            assert payload["eligible"] == 0
            assert payload["copied"] == 0
            assert payload["code"] == "ok"
    finally:
        shutdown_logging(timeout=2.0)
        captured = capsys.readouterr()
        outputs.append(captured.out + captured.err)

    combined = "\n".join([*outputs, caplog.text])
    _assert_markers_absent(
        combined,
        (
            ACCESS_KEY,
            SECRET_KEY,
            filename,
            plaintext_marker,
            str(config_path),
            "Authorization",
            "X-Amz-Signature",
            "Signature=",
        ),
    )


def test_system_file_io_bootstrap_attachment_flow(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    root = tmp_path / "files"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    caplog.set_level(logging.DEBUG)
    outputs: list[str] = []
    response_texts: list[str] = []
    try:
        body = _bootstrap_body(postgres_dsn, fake_redis_url, _system_storage(root))
        bootstrap_app = create_server_app_from_config()
        token, captured = _take_setup_token(capsys)
        outputs.append(captured)
        with TestClient(bootstrap_app, base_url="https://localhost:9444") as client:
            status = client.get("/api/v1/setup/bootstrap/status")
            response_texts.append(status.text)
            assert status.status_code == 200
            assert status.json()["defaults"]["file_storage"] == {
                "adapter_type": "system_file_io",
                "root_dir": DEFAULT_ROOT_DIR,
            }
            validated = client.post(
                "/api/v1/setup/bootstrap/validate",
                headers={"X-Setup-Token": token},
                json=body,
            )
            response_texts.append(validated.text)
            assert validated.status_code == 200
            assert validated.json() == {"valid": True, "errors": []}
            assert root.is_dir()
            assert [path for path in root.rglob("*") if path.is_file()] == []
            assert not config_path.exists()
            completed = client.post(
                "/api/v1/setup/bootstrap/complete",
                headers={"X-Setup-Token": token},
                json=body,
            )
            response_texts.append(completed.text)
            assert completed.status_code == 200
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert raw["file_storage"] == {
            "adapter_type": "system_file_io",
            "root_dir": str(root),
        }
        if os.name == "posix":
            assert config_path.stat().st_mode & 0o777 == 0o600

        monkeypatch.setattr(server_module, "_ATTACHMENT_REAP_INTERVAL_SECONDS", 0.05)
        restarted = create_server_app_from_config()
        captured = capsys.readouterr()
        outputs.append(captured.out + captured.err)
        base_provider = restarted.state.file_storage
        assert isinstance(base_provider, SystemFileIOProvider)
        assert base_provider.fingerprint == SystemFileIOProvider(str(root)).fingerprint
        wrapper = _FailFirstDeleteProvider(base_provider)
        restarted.state.file_storage = wrapper

        with _SyntheticProvider(PROVIDER_SECRET) as synthetic:
            endpoint = f"http://127.0.0.1:{synthetic.port}/v1"
            with TestClient(restarted, base_url=ORIGIN) as client:
                token2, captured = _take_setup_token(capsys)
                outputs.append(captured)
                device = _register_owner(client, token2)
                _register_synthetic_provider(client, endpoint)
                completed = client.post(
                    "/api/v1/setup/complete",
                    headers=_headers(client),
                    json=_setup_input(postgres_dsn, fake_redis_url),
                )
                response_texts.append(completed.text)
                assert completed.status_code == 200

                install = load_install_config(config_path)
                assert isinstance(install.file_storage, SystemFileIOConfig)
                assert install.file_storage.root_dir == str(root)
                raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                assert raw["file_storage"] == {
                    "adapter_type": "system_file_io",
                    "root_dir": str(root),
                }

                plaintext = b"e2e-system-file-io-plaintext"
                uploaded = client.post(
                    "/api/v1/attachments",
                    headers=_headers(client),
                    data={"consent": "true"},
                    files={"file": ("notes.txt", plaintext, "text/plain")},
                )
                response_texts.append(uploaded.text)
                assert uploaded.status_code == 201, uploaded.text
                attachment_id = UUID(uploaded.json()["id"])
                row = asyncio.run(_blob_row_for_attachment(postgres_dsn, attachment_id))
                assert row is not None
                owner_id = row["owner_id"]
                ref = row["ref"]
                assert row["storage_adapter"] == "system_file_io"
                assert row["storage_state"] == "stored"
                assert row["content_cipher"] is None
                assert row["storage_fingerprint"] == base_provider.fingerprint
                assert row["storage_key"] == f"attachments/{owner_id}/{ref}"
                disk_path = root / "attachments" / str(owner_id) / str(ref)
                assert disk_path.is_file()
                disk_bytes = disk_path.read_bytes()
                assert disk_bytes != plaintext
                assert plaintext not in disk_bytes
                download = client.get(f"/api/v1/attachments/{attachment_id}/content")
                assert download.status_code == 200
                assert download.content == plaintext
                assert download.headers["cache-control"] == "no-store"

                deleted = client.delete(
                    f"/api/v1/attachments/{attachment_id}",
                    headers=_headers(client),
                )
                response_texts.append(deleted.text)
                assert deleted.status_code == 200
                assert deleted.json()["status"] == "deleted"
                pending = asyncio.run(_blob_row_for_ref(postgres_dsn, ref))
                assert pending is not None
                assert pending["storage_state"] == "pending_delete"
                assert _wait_until(
                    lambda: (
                        asyncio.run(_blob_count_for_ref(postgres_dsn, ref)) == 0
                        and not disk_path.exists()
                    ),
                    timeout=10.0,
                )
                key = f"attachments/{owner_id}/{ref}"
                assert len(wrapper.delete_calls) >= 2
                assert wrapper.delete_calls[0] == key
                assert wrapper.delete_calls[-1] == key

        install = load_install_config(config_path)
        cipher = ensure_key_ring(
            install.server.chat_keys_ref, install.server.active_key_version
        )
        owner_id_db, conversation_id = asyncio.run(
            _owner_and_conversation(postgres_dsn)
        )
        assert owner_id_db == owner_id
        legacy_id, legacy_ref = uuid4(), uuid4()
        legacy_plaintext = b"e2e-system-legacy-plaintext"
        legacy_ciphertext, legacy_version = cipher.encrypt_bytes(
            legacy_plaintext, blob_binding(legacy_ref)
        )
        asyncio.run(
            _seed_legacy_attachment(
                postgres_dsn,
                owner_id=owner_id,
                conversation_id=conversation_id,
                attachment_id=legacy_id,
                ref=legacy_ref,
                ciphertext=legacy_ciphertext,
                key_version=legacy_version,
                cipher=cipher,
                filename="legacy.txt",
            )
        )
        backfill_app = create_server_app_from_config()
        with TestClient(backfill_app, base_url=ORIGIN) as client:
            _login(client, device)

            def migrated() -> bool:
                row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
                return row is not None and row["storage_adapter"] == "system_file_io"

            assert _wait_until(migrated, timeout=10.0)
            legacy_row = asyncio.run(_blob_row_for_ref(postgres_dsn, legacy_ref))
            assert legacy_row is not None
            assert legacy_row["storage_adapter"] == "system_file_io"
            assert legacy_row["storage_key"] == (f"attachments/{owner_id}/{legacy_ref}")
            assert legacy_row["storage_fingerprint"] == (
                SystemFileIOProvider(str(root)).fingerprint
            )
            assert legacy_row["storage_state"] == "stored"
            assert bytes(legacy_row["content_cipher"]) == legacy_ciphertext
            assert legacy_row["key_version"] == legacy_version
            legacy_disk = root / "attachments" / str(owner_id) / str(legacy_ref)
            assert legacy_disk.read_bytes() == legacy_ciphertext
            legacy_content = client.get(f"/api/v1/attachments/{legacy_id}/content")
            assert legacy_content.status_code == 200
            assert legacy_content.content == legacy_plaintext
    finally:
        shutdown_logging(timeout=2.0)
        captured = capsys.readouterr()
        outputs.append(captured.out + captured.err)

    combined = "\n".join([*response_texts, *outputs, caplog.text])
    _assert_markers_absent(combined, (ACCESS_KEY, SECRET_KEY, PROVIDER_SECRET))


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def test_real_server_process_bootstrap_s3_restart(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
) -> None:
    if _port_in_use(9444):
        pytest.skip("port 9444 already in use")
    config_path = tmp_path / "config.yaml"
    origin = "https://localhost:9444"
    lines: list[str] = []
    token_holder: dict[str, str] = {}
    token_event = threading.Event()
    process: subprocess.Popen[str] | None = None
    reader: threading.Thread | None = None
    try:
        with FakeS3Server(
            access_key_id=ACCESS_KEY, secret_access_key=SECRET_KEY
        ) as server:
            env = os.environ.copy()
            env["PDA_CONFIG_FILE"] = str(config_path)
            env["PYTHONUNBUFFERED"] = "1"
            process = subprocess.Popen(
                [sys.executable, "-m", "pda_api.server"],
                cwd=str(tmp_path),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert process.stdout is not None

            def _read_output() -> None:
                assert process is not None and process.stdout is not None
                for line in process.stdout:
                    lines.append(line)
                    if line.startswith("setup_token=") and not token_event.is_set():
                        token_holder["token"] = line.split("=", 1)[1].strip()
                        token_event.set()

            reader = threading.Thread(target=_read_output, daemon=True)
            reader.start()
            deadline = time.monotonic() + 60.0
            while not token_event.is_set() and time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                token_event.wait(0.1)
            assert token_event.is_set(), "server did not print setup_token: " + "".join(
                lines
            )
            body = _bootstrap_body(
                postgres_dsn,
                fake_redis_url,
                _s3_storage(server),
                origin=origin,
            )
            with httpx2.Client(verify=False, base_url=origin, timeout=10.0) as client:
                validated = client.post(
                    "/api/v1/setup/bootstrap/validate",
                    headers={"X-Setup-Token": token_holder["token"]},
                    json=body,
                )
                assert validated.status_code == 200, validated.text
                assert validated.json() == {"valid": True, "errors": []}
                completed = client.post(
                    "/api/v1/setup/bootstrap/complete",
                    headers={"X-Setup-Token": token_holder["token"]},
                    json=body,
                )
                assert completed.status_code == 200, completed.text
                assert completed.json()["saved"] is True
                restart_deadline = time.monotonic() + 60.0
                ready = False
                while time.monotonic() < restart_deadline:
                    if process.poll() is not None:
                        break
                    try:
                        status = client.get("/api/v1/auth/status")
                        if status.status_code == 200:
                            ready = True
                            break
                    except httpx2.HTTPError:
                        pass
                    time.sleep(0.2)
                assert ready, "restarted server did not become ready: " + "".join(lines)
            install = load_install_config(config_path)
            assert isinstance(install.file_storage, S3CompatibleConfig)
            assert install.file_storage.endpoint == server.endpoint
            assert install.file_storage.bucket == BUCKET
            assert install.file_storage.access_key_id == ACCESS_KEY
            assert install.file_storage.secret_access_key == SECRET_KEY
            assert install.file_storage.path_style is True
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            assert raw["file_storage"]["secret_access_key"] == SECRET_KEY
            assert raw["file_storage"]["access_key_id"] == ACCESS_KEY
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            if reader is not None:
                reader.join(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
    combined = "".join(lines)
    _assert_markers_absent(
        combined,
        (
            SECRET_KEY,
            ACCESS_KEY,
            "X-Amz-Signature",
            "Signature=",
            "Authorization",
        ),
    )
