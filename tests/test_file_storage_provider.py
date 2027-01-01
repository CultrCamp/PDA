import asyncio
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from pda_file_storage import (
    DEFAULT_ROOT_DIR,
    MAX_KEY_LENGTH,
    MAX_SEGMENT_LENGTH,
    FileObjectMeta,
    FileStorageError,
    SystemFileIOConfig,
    SystemFileIOProvider,
    build_file_storage_provider,
    default_file_storage_config,
    validate_key,
)

KEY = "attachments/owner/7f8f9c1e-0e5a-4a9b-9d0e-0d5f1f3c2b4a"
_MAX_LENGTH_SEGMENTS = (
    "a" * MAX_SEGMENT_LENGTH,
    "a" * MAX_SEGMENT_LENGTH,
    "a" * MAX_SEGMENT_LENGTH,
    "a" * (MAX_SEGMENT_LENGTH - 4),
    "e" * 4,
)
_MAX_LENGTH_KEY = "/".join(_MAX_LENGTH_SEGMENTS)
assert len(_MAX_LENGTH_KEY) == MAX_KEY_LENGTH


async def _collect(stream: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in stream]


def _root(tmp_path: Path) -> Path:
    return tmp_path / "files"


def _provider(tmp_path: Path) -> SystemFileIOProvider:
    return SystemFileIOProvider(str(_root(tmp_path)))


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/absolute",
        "trailing/",
        "double//segment",
        ".",
        "..",
        "a/./b",
        "a/../b",
        "back\\slash",
        "C:drive",
        "C:/drive",
        "ab:cd",
        "a/b:c",
        "trailing.",
        "trailing ",
        "a./b",
        "a /b",
        "NUL",
        "nul.txt",
        "CON.txt",
        "PRN",
        "AUX",
        "COM1",
        "lpt9.log",
        "control\x00char",
        "newline\nkey",
        "tab\tkey",
        "x" * (MAX_KEY_LENGTH + 1),
        f"a/{'b' * (MAX_SEGMENT_LENGTH + 1)}",
    ],
)
def test_validate_key_rejects_invalid_keys(key: str) -> None:
    with pytest.raises(FileStorageError) as error:
        validate_key(key)

    assert error.value.code == "invalid_key"
    assert str(error.value) == "invalid_key"
    assert error.value.retryable is False


@pytest.mark.parametrize(
    ("key", "segments"),
    [
        ("a", ("a",)),
        ("attachments/owner/ref", ("attachments", "owner", "ref")),
        (_MAX_LENGTH_KEY, _MAX_LENGTH_SEGMENTS),
        (f"{'a' * MAX_SEGMENT_LENGTH}/b", ("a" * MAX_SEGMENT_LENGTH, "b")),
        ("파일/이름.txt", ("파일", "이름.txt")),
        ("console.txt", ("console.txt",)),
        ("nul-notes.txt", ("nul-notes.txt",)),
    ],
)
def test_validate_key_accepts_valid_keys(key: str, segments: tuple[str, ...]) -> None:
    assert validate_key(key) == segments


def test_validate_key_rejects_non_string() -> None:
    with pytest.raises(FileStorageError) as error:
        validate_key(123)  # type: ignore[arg-type]

    assert error.value.code == "invalid_key"


def test_provider_construction_does_no_disk_io(tmp_path: Path) -> None:
    root = tmp_path / "not-created" / "files"
    provider = SystemFileIOProvider(str(root))

    assert not root.exists()
    assert not root.parent.exists()
    assert provider.adapter_type == "system_file_io"


def test_fingerprint_is_stable_and_does_not_leak_paths(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    assert provider.fingerprint.startswith("system_file_io:")
    assert len(provider.fingerprint) == len("system_file_io:") + 32
    assert str(tmp_path) not in provider.fingerprint
    assert provider.fingerprint == _provider(tmp_path).fingerprint
    assert (
        provider.fingerprint
        != SystemFileIOProvider(str(tmp_path / "other")).fingerprint
    )


def test_default_config_and_factory(tmp_path: Path) -> None:
    default = default_file_storage_config()
    assert default == SystemFileIOConfig()
    assert default.adapter_type == "system_file_io"
    assert default.root_dir == DEFAULT_ROOT_DIR

    root = tmp_path / "files"
    provider = build_file_storage_provider(SystemFileIOConfig(root_dir=str(root)))
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.adapter_type == "system_file_io"
    assert not root.exists()


def test_write_read_stat_delete_round_trip(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    payload = b"encrypted attachment bytes"

    async def run() -> None:
        await provider.write(KEY, payload)

        assert await provider.read_bytes(KEY, max_bytes=len(payload)) == payload
        assert await _collect(provider.read_stream(KEY)) == [payload]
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

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat(KEY)
        assert stat_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stream_error:
            await _collect(provider.read_stream(KEY))
        assert stream_error.value.code == "not_found"

    asyncio.run(run())


def test_write_stream_chunks_and_large_read_stream(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    chunks = [b"a" * 70_000, b"", b"b" * 70_000]

    async def source() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    async def run() -> None:
        await provider.write_stream(KEY, source())
        payload = b"".join(chunks)

        assert await provider.read_bytes(KEY, max_bytes=len(payload)) == payload
        streamed = await _collect(provider.read_stream(KEY))
        assert len(streamed) > 1
        assert all(len(chunk) <= 64 * 1024 for chunk in streamed)
        assert b"".join(streamed) == payload
        assert (await provider.stat(KEY)).size_bytes == len(payload)

    asyncio.run(run())


def test_write_empty_payload_creates_empty_object(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.write(KEY, b"")
        assert await provider.read_bytes(KEY, max_bytes=0) == b""
        assert (await provider.stat(KEY)).size_bytes == 0

    asyncio.run(run())


def test_read_bytes_enforces_max_bytes(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.write(KEY, b"0123456789")

        assert await provider.read_bytes(KEY, max_bytes=10) == b"0123456789"
        with pytest.raises(FileStorageError) as error:
            await provider.read_bytes(KEY, max_bytes=9)
        assert error.value.code == "too_large"

        with pytest.raises(ValueError):
            await provider.read_bytes(KEY, max_bytes=-1)

    asyncio.run(run())


def test_write_overwrites_atomically_without_leaving_temp_files(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.write(KEY, b"first")
        await provider.write(KEY, b"second")

        assert await provider.read_bytes(KEY, max_bytes=64) == b"second"
        target_dir = _root(tmp_path) / "attachments" / "owner"
        assert [item.name for item in target_dir.iterdir()] == [KEY.rsplit("/", 1)[1]]

    asyncio.run(run())


def test_write_read_round_trip_with_max_length_segments(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    directory = "d" * MAX_SEGMENT_LENGTH
    name = "f" * MAX_SEGMENT_LENGTH
    key = f"{directory}/{name}"
    payload = b"max length segment payload"

    async def run() -> None:
        await provider.write(key, payload)

        assert await provider.read_bytes(key, max_bytes=len(payload)) == payload
        assert (await provider.stat(key)).size_bytes == len(payload)
        target_dir = _root(tmp_path) / directory
        assert [item.name for item in target_dir.iterdir()] == [name]
        await provider.delete(key)

    asyncio.run(run())


def test_write_stream_failure_keeps_existing_object_and_cleans_temp(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path)

    async def failing() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError("synthetic stream failure")

    async def run() -> None:
        await provider.write(KEY, b"original")
        with pytest.raises(RuntimeError):
            await provider.write_stream(KEY, failing())

        assert await provider.read_bytes(KEY, max_bytes=64) == b"original"
        target_dir = _root(tmp_path) / "attachments" / "owner"
        assert [item.name for item in target_dir.iterdir()] == [KEY.rsplit("/", 1)[1]]

    asyncio.run(run())


def test_write_stream_cancellation_cleans_temp_without_exposing_object(
    tmp_path: Path,
) -> None:
    provider = _provider(tmp_path)

    async def cancelled() -> AsyncIterator[bytes]:
        yield b"partial"
        raise asyncio.CancelledError

    async def run() -> None:
        with pytest.raises(asyncio.CancelledError):
            await provider.write_stream(KEY, cancelled())

        with pytest.raises(FileStorageError) as error:
            await provider.stat(KEY)
        assert error.value.code == "not_found"
        target_dir = _root(tmp_path) / "attachments" / "owner"
        assert list(target_dir.iterdir()) == []

    asyncio.run(run())


def test_root_created_with_owner_only_permissions_on_posix(tmp_path: Path) -> None:
    root = tmp_path / "files"
    provider = SystemFileIOProvider(str(root))

    async def run() -> None:
        await provider.write(KEY, b"payload")

    asyncio.run(run())

    if os.name == "posix":
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        assert stat.S_IMODE((root / "attachments").stat().st_mode) == 0o700
        assert stat.S_IMODE((root / KEY).stat().st_mode) == 0o600


def test_existing_parent_permissions_are_preserved(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permission bits only")
    root = tmp_path / "files"
    root.mkdir()
    root.chmod(0o755)
    provider = SystemFileIOProvider(str(root))

    async def run() -> None:
        await provider.write(KEY, b"payload")

    asyncio.run(run())

    assert stat.S_IMODE(root.stat().st_mode) == 0o755
    assert stat.S_IMODE((root / "attachments").stat().st_mode) == 0o700


def test_unwritable_root_reports_root_unwritable(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.write_bytes(b"not a directory")
    provider = SystemFileIOProvider(str(root))

    async def run() -> None:
        with pytest.raises(FileStorageError) as write_error:
            await provider.write(KEY, b"payload")
        assert write_error.value.code == "root_unwritable"

        with pytest.raises(FileStorageError) as probe_error:
            await provider.probe()
        assert probe_error.value.code == "root_unwritable"

    asyncio.run(run())


def test_missing_root_reads_as_not_found(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes(KEY, max_bytes=16)
        assert read_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat(KEY)
        assert stat_error.value.code == "not_found"

        await provider.delete(KEY)
        assert not _root(tmp_path).exists()

    asyncio.run(run())


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError, NotImplementedError:
        pytest.skip("symlinks are not available in this environment")
    provider = SystemFileIOProvider(str(root))

    async def run() -> None:
        with pytest.raises(FileStorageError) as write_error:
            await provider.write("link/escape", b"payload")
        assert write_error.value.code == "invalid_key"
        assert not (outside / "escape").exists()

        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes("link/escape", max_bytes=16)
        assert read_error.value.code == "invalid_key"

        with pytest.raises(FileStorageError) as delete_error:
            await provider.delete("link/escape")
        assert delete_error.value.code == "invalid_key"

    asyncio.run(run())


def test_invalid_keys_are_rejected_by_all_operations(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        for key in ("/absolute", "../escape", "a//b", "back\\slash", "C:drive"):
            with pytest.raises(FileStorageError) as write_error:
                await provider.write(key, b"payload")
            assert write_error.value.code == "invalid_key"

            with pytest.raises(FileStorageError) as read_error:
                await provider.read_bytes(key, max_bytes=16)
            assert read_error.value.code == "invalid_key"

            with pytest.raises(FileStorageError) as stat_error:
                await provider.stat(key)
            assert stat_error.value.code == "invalid_key"

            with pytest.raises(FileStorageError) as delete_error:
                await provider.delete(key)
            assert delete_error.value.code == "invalid_key"

        assert not _root(tmp_path).exists()

    asyncio.run(run())


def test_directory_key_is_not_treated_as_object(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.write("a/b", b"payload")

        with pytest.raises(FileStorageError) as read_error:
            await provider.read_bytes("a", max_bytes=16)
        assert read_error.value.code == "not_found"

        with pytest.raises(FileStorageError) as stat_error:
            await provider.stat("a")
        assert stat_error.value.code == "not_found"

        await provider.delete("a")
        assert await provider.read_bytes("a/b", max_bytes=16) == b"payload"

    asyncio.run(run())


def test_write_under_file_parent_is_rejected_as_invalid_key(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.write("a", b"file object")

        with pytest.raises(FileStorageError) as error:
            await provider.write("a/b", b"payload")
        assert error.value.code == "invalid_key"

        assert await provider.read_bytes("a", max_bytes=64) == b"file object"
        assert not (_root(tmp_path) / "a" / "b").exists()

    asyncio.run(run())


def test_probe_writes_reads_and_removes_probe_object(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.probe()
        probe_dir = _root(tmp_path) / "_probe"
        assert probe_dir.is_dir()
        assert list(probe_dir.iterdir()) == []

    asyncio.run(run())


def test_probe_removes_object_when_read_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _provider(tmp_path)

    async def fail_read(key: str, *, max_bytes: int) -> bytes:
        raise FileStorageError("unavailable", retryable=True)

    monkeypatch.setattr(provider, "read_bytes", fail_read)

    async def run() -> None:
        with pytest.raises(FileStorageError) as error:
            await provider.probe()
        assert error.value.code == "unavailable"
        probe_dir = _root(tmp_path) / "_probe"
        assert list(probe_dir.iterdir()) == []

    asyncio.run(run())


def test_aclose_is_idempotent(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    async def run() -> None:
        await provider.aclose()
        await provider.aclose()
        await provider.write(KEY, b"payload")
        assert await provider.read_bytes(KEY, max_bytes=16) == b"payload"

    asyncio.run(run())
