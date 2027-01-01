"""Shared FileStorageProvider contract tests for every adapter (ADR-041)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from fake_s3_server import FakeS3Server
from pda_file_storage import (
    FileObjectMeta,
    FileStorageConfig,
    FileStorageError,
    FileStorageProvider,
    S3CompatibleConfig,
    S3CompatibleProvider,
    SystemFileIOConfig,
    SystemFileIOProvider,
    build_file_storage_provider,
)

KEY = "attachments/owner/7f8f9c1e-0e5a-4a9b-9d0e-0d5f1f3c2b4a"
OTHER_KEY = "attachments/owner/other-object"
_LARGE_CHUNK_SIZE = 64 * 1024
_LARGE_STREAM_SIZE = 6 * 1024 * 1024


def _pattern_chunk(index: int, size: int) -> bytes:
    return bytes([index % 251]) * size


async def _pattern_stream(total: int) -> AsyncIterator[bytes]:
    remaining = total
    index = 0
    while remaining > 0:
        size = min(_LARGE_CHUNK_SIZE, remaining)
        yield _pattern_chunk(index, size)
        index += 1
        remaining -= size


def _pattern_payload(total: int) -> bytes:
    chunks: list[bytes] = []
    remaining = total
    index = 0
    while remaining > 0:
        size = min(_LARGE_CHUNK_SIZE, remaining)
        chunks.append(_pattern_chunk(index, size))
        index += 1
        remaining -= size
    return b"".join(chunks)


async def _failing_large_stream(error: BaseException) -> AsyncIterator[bytes]:
    remaining = _LARGE_STREAM_SIZE
    index = 0
    while remaining > 0:
        size = min(_LARGE_CHUNK_SIZE, remaining)
        yield _pattern_chunk(index, size)
        index += 1
        remaining -= size
    raise error


@dataclass(frozen=True, slots=True)
class StorageCase:
    provider: FileStorageProvider
    config: FileStorageConfig
    expected_adapter_type: str
    expected_provider_type: type
    forbidden_fingerprint_values: tuple[str, ...]
    same_target_provider: Callable[[], FileStorageProvider]
    different_target_provider: Callable[[], FileStorageProvider]
    probe_objects: Callable[[], tuple[str, ...]]
    side_effects: Callable[[], tuple[str, ...]]


@pytest.fixture(params=["system_file_io", "s3_compatible"])
def storage_case(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[StorageCase]:
    if request.param == "system_file_io":
        root = tmp_path / "files"

        def system_probe_objects() -> tuple[str, ...]:
            probe_dir = root / "_probe"
            if not probe_dir.is_dir():
                return ()
            return tuple(
                sorted(
                    str(path.relative_to(probe_dir))
                    for path in probe_dir.rglob("*")
                    if path.is_file()
                )
            )

        def system_side_effects() -> tuple[str, ...]:
            return ("root_created",) if root.exists() else ()

        provider = SystemFileIOProvider(str(root))
        config = SystemFileIOConfig(root_dir=str(root))
        yield StorageCase(
            provider=provider,
            config=config,
            expected_adapter_type="system_file_io",
            expected_provider_type=SystemFileIOProvider,
            forbidden_fingerprint_values=(str(root),),
            same_target_provider=lambda: SystemFileIOProvider(str(root)),
            different_target_provider=lambda: SystemFileIOProvider(
                str(tmp_path / "other-files")
            ),
            probe_objects=system_probe_objects,
            side_effects=system_side_effects,
        )
        return

    server = FakeS3Server()
    server.start()
    try:
        s3_config = S3CompatibleConfig(
            endpoint=server.endpoint,
            bucket="test-bucket",
            access_key_id=server.access_key_id,
            secret_access_key=server.secret_access_key,
            region=server.region,
            path_style=True,
            timeout_seconds=5.0,
            connect_timeout_seconds=2.0,
        )

        def s3_probe_objects() -> tuple[str, ...]:
            return tuple(sorted(key for (_, key) in server.objects if "_probe/" in key))

        def s3_side_effects() -> tuple[str, ...]:
            return tuple(
                f"{record.method} {record.path} {record.status}"
                for record in server.requests
            )

        def s3_different_provider() -> S3CompatibleProvider:
            other_config = S3CompatibleConfig(
                endpoint=server.endpoint,
                bucket="other-bucket",
                access_key_id=server.access_key_id,
                secret_access_key=server.secret_access_key,
                region=server.region,
                path_style=True,
            )
            return S3CompatibleProvider(other_config)

        provider = S3CompatibleProvider(s3_config)
        try:
            yield StorageCase(
                provider=provider,
                config=s3_config,
                expected_adapter_type="s3_compatible",
                expected_provider_type=S3CompatibleProvider,
                forbidden_fingerprint_values=(
                    server.secret_access_key,
                    server.access_key_id,
                ),
                same_target_provider=lambda: S3CompatibleProvider(s3_config),
                different_target_provider=s3_different_provider,
                probe_objects=s3_probe_objects,
                side_effects=s3_side_effects,
            )
        finally:
            asyncio.run(provider.aclose())
    finally:
        server.stop()


async def _collect(stream: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in stream]


def test_contract_write_read_stat_delete_round_trip(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider
    payload = b"encrypted attachment bytes"

    async def run() -> None:
        await provider.write(KEY, payload)

        assert await provider.read_bytes(KEY, max_bytes=len(payload)) == payload
        streamed = await _collect(provider.read_stream(KEY))
        assert b"".join(streamed) == payload

        meta = await provider.stat(KEY)
        assert isinstance(meta, FileObjectMeta)
        assert meta.key == KEY
        assert meta.size_bytes == len(payload)
        assert meta.modified_at is not None
        assert meta.modified_at.tzinfo is not None
        offset = meta.modified_at.utcoffset()
        assert offset is not None
        assert offset.total_seconds() == 0

        await provider.delete(KEY)
        await provider.delete(KEY)

        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes(KEY, max_bytes=1024)
        assert read_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stream_error:
            await _collect(provider.read_stream(KEY))
        assert stream_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat(KEY)
        assert stat_error.value.code == "not_found"

    asyncio.run(run())


def test_contract_write_stream_chunks_empty_payload_and_overwrite(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider
    chunks = [b"a" * 70_000, b"", b"b" * 70_000]

    async def source(parts: list[bytes]) -> AsyncIterator[bytes]:
        for part in parts:
            yield part

    async def run() -> None:
        await provider.write_stream(KEY, source(chunks))
        payload = b"".join(chunks)

        assert await provider.read_bytes(KEY, max_bytes=len(payload)) == payload
        streamed = await _collect(provider.read_stream(KEY))
        assert len(streamed) > 1
        assert all(len(chunk) <= 64 * 1024 for chunk in streamed)
        assert b"".join(streamed) == payload
        assert (await provider.stat(KEY)).size_bytes == len(payload)

        await provider.write_stream(OTHER_KEY, source([]))
        assert await provider.read_bytes(OTHER_KEY, max_bytes=0) == b""
        assert (await provider.stat(OTHER_KEY)).size_bytes == 0

        await provider.write_stream(KEY, source([b"first"]))
        await provider.write_stream(KEY, source([b"second"]))
        assert await provider.read_bytes(KEY, max_bytes=64) == b"second"

    asyncio.run(run())


def test_contract_read_bytes_enforces_max_bytes(storage_case: StorageCase) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.write(KEY, b"0123456789")

        assert await provider.read_bytes(KEY, max_bytes=10) == b"0123456789"
        with pytest.raises(FileStorageError) as error:
            await provider.read_bytes(KEY, max_bytes=9)
        assert error.value.code == "too_large"

        with pytest.raises(ValueError):
            await provider.read_bytes(KEY, max_bytes=-1)

    asyncio.run(run())


def test_contract_delete_is_idempotent(storage_case: StorageCase) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.delete(OTHER_KEY)

        await provider.write(KEY, b"payload")
        await provider.delete(KEY)
        await provider.delete(KEY)

        with pytest.raises(FileStorageError) as error:
            await provider.stat(KEY)
        assert error.value.code == "not_found"

    asyncio.run(run())


def test_contract_missing_key_operations_raise_not_found(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def run() -> None:
        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes(OTHER_KEY, max_bytes=16)
        assert read_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stream_error:
            await _collect(provider.read_stream(OTHER_KEY))
        assert stream_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat(OTHER_KEY)
        assert stat_error.value.code == "not_found"

    asyncio.run(run())


@pytest.mark.parametrize(
    "key",
    [
        "/absolute",
        "../escape",
        "a//b",
        "back\\slash",
        "C:drive",
        "trailing/",
        "a/./b",
        "NUL",
        "control\x00char",
    ],
)
def test_contract_invalid_keys_rejected_by_all_operations(
    storage_case: StorageCase, key: str
) -> None:
    provider = storage_case.provider

    async def source() -> AsyncIterator[bytes]:
        yield b"payload"

    async def run() -> None:
        with pytest.raises(FileStorageError) as write_error:
            await provider.write(key, b"payload")
        assert write_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as stream_write_error:
            await provider.write_stream(key, source())
        assert stream_write_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes(key, max_bytes=16)
        assert read_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as stream_error:
            await _collect(provider.read_stream(key))
        assert stream_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat(key)
        assert stat_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as delete_error:
            await provider.delete(key)
        assert delete_error.value.code == "invalid_key"

    asyncio.run(run())
    assert storage_case.side_effects() == ()


def test_contract_write_stream_failure_leaves_existing_object_intact(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def failing() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError("synthetic stream failure")

    async def run() -> None:
        await provider.write(KEY, b"original")

        with pytest.raises(RuntimeError):
            await provider.write_stream(KEY, failing())
        assert await provider.read_bytes(KEY, max_bytes=64) == b"original"

        with pytest.raises(RuntimeError):
            await provider.write_stream(OTHER_KEY, failing())
        with pytest.raises(FileStorageError) as error:
            await provider.stat(OTHER_KEY)
        assert error.value.code == "not_found"

    asyncio.run(run())


def test_contract_write_stream_cancellation_leaves_existing_object_intact(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def cancelled() -> AsyncIterator[bytes]:
        yield b"partial"
        raise asyncio.CancelledError

    async def run() -> None:
        await provider.write(KEY, b"original")

        with pytest.raises(asyncio.CancelledError):
            await provider.write_stream(KEY, cancelled())
        assert await provider.read_bytes(KEY, max_bytes=64) == b"original"

        with pytest.raises(asyncio.CancelledError):
            await provider.write_stream(OTHER_KEY, cancelled())
        with pytest.raises(FileStorageError) as error:
            await provider.stat(OTHER_KEY)
        assert error.value.code == "not_found"

    asyncio.run(run())


def test_contract_probe_succeeds_without_leaving_probe_object(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.probe()

    asyncio.run(run())
    assert storage_case.probe_objects() == ()


def test_contract_probe_cleans_up_when_read_fails(
    storage_case: StorageCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = storage_case.provider

    async def fail_read(key: str, *, max_bytes: int) -> bytes:
        raise FileStorageError("unavailable", retryable=True)

    monkeypatch.setattr(provider, "read_bytes", fail_read)

    async def run() -> None:
        with pytest.raises(FileStorageError) as error:
            await provider.probe()
        assert error.value.code == "unavailable"

    asyncio.run(run())
    assert storage_case.probe_objects() == ()


def test_contract_aclose_is_idempotent(storage_case: StorageCase) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.aclose()
        await provider.aclose()
        await provider.write(KEY, b"payload")
        assert await provider.read_bytes(KEY, max_bytes=16) == b"payload"

    asyncio.run(run())


def test_contract_adapter_type_and_fingerprint(storage_case: StorageCase) -> None:
    provider = storage_case.provider
    fingerprint = provider.fingerprint

    assert provider.adapter_type == storage_case.expected_adapter_type
    assert fingerprint.startswith(f"{provider.adapter_type}:")
    assert fingerprint == storage_case.same_target_provider().fingerprint
    assert fingerprint != storage_case.different_target_provider().fingerprint
    for value in storage_case.forbidden_fingerprint_values:
        assert value not in fingerprint


def test_contract_build_provider_performs_no_io(
    storage_case: StorageCase,
) -> None:
    built = build_file_storage_provider(storage_case.config)

    assert isinstance(built, storage_case.expected_provider_type)
    assert built.adapter_type == storage_case.expected_adapter_type
    assert built.fingerprint == storage_case.provider.fingerprint
    assert storage_case.side_effects() == ()
    asyncio.run(built.aclose())


def test_contract_large_stream_round_trip(storage_case: StorageCase) -> None:
    provider = storage_case.provider
    total = _LARGE_STREAM_SIZE

    async def run() -> None:
        await provider.write_stream(KEY, _pattern_stream(total))
        expected = _pattern_payload(total)

        assert await provider.read_bytes(KEY, max_bytes=total) == expected
        streamed = await _collect(provider.read_stream(KEY))
        assert b"".join(streamed) == expected
        assert all(len(chunk) <= 64 * 1024 for chunk in streamed)
        meta = await provider.stat(KEY)
        assert meta.key == KEY
        assert meta.size_bytes == total

        await provider.write(KEY, b"overwritten")
        assert await provider.read_bytes(KEY, max_bytes=64) == b"overwritten"
        assert (await provider.stat(KEY)).size_bytes == len(b"overwritten")
        await provider.delete(KEY)

    asyncio.run(run())


def test_contract_large_stream_failure_leaves_existing_object_intact(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.write(KEY, b"original")

        with pytest.raises(RuntimeError):
            await provider.write_stream(
                KEY, _failing_large_stream(RuntimeError("synthetic stream failure"))
            )
        assert await provider.read_bytes(KEY, max_bytes=64) == b"original"

        with pytest.raises(RuntimeError):
            await provider.write_stream(
                OTHER_KEY,
                _failing_large_stream(RuntimeError("synthetic stream failure")),
            )
        with pytest.raises(FileStorageError) as error:
            await provider.stat(OTHER_KEY)
        assert error.value.code == "not_found"

    asyncio.run(run())


def test_contract_large_stream_cancellation_leaves_existing_object_intact(
    storage_case: StorageCase,
) -> None:
    provider = storage_case.provider

    async def run() -> None:
        await provider.write(KEY, b"original")

        with pytest.raises(asyncio.CancelledError):
            await provider.write_stream(
                KEY, _failing_large_stream(asyncio.CancelledError())
            )
        assert await provider.read_bytes(KEY, max_bytes=64) == b"original"

        with pytest.raises(asyncio.CancelledError):
            await provider.write_stream(
                OTHER_KEY, _failing_large_stream(asyncio.CancelledError())
            )
        with pytest.raises(FileStorageError) as error:
            await provider.stat(OTHER_KEY)
        assert error.value.code == "not_found"

    asyncio.run(run())
