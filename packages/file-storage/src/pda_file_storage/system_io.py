"""System file I/O FileStorageProvider implementation (ADR-041).

Windows NTFS ACL limitation: POSIX permission bits (``0o700`` for newly created
directories, ``0o600`` for files) are applied on POSIX platforms only. On
Windows the provider creates directories and files with inherited NTFS ACLs
and never applies POSIX permission bits. Existing parent directory permissions
are never modified on any platform.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from collections.abc import AsyncIterable, AsyncIterator, Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISREG
from typing import Any, BinaryIO
from uuid import uuid4

from pda_file_storage.config import DEFAULT_ROOT_DIR
from pda_file_storage.contract import FileObjectMeta
from pda_file_storage.errors import FileStorageError
from pda_file_storage.keys import validate_key

_CHUNK_SIZE = 64 * 1024
_PROBE_PREFIX = "_probe"
_PROBE_BYTES = 32
# Short fixed temp name so a 255-byte target segment never exceeds NAME_MAX.
_TEMP_PREFIX = ".pda-"
_TEMP_SUFFIX = ".tmp"


async def _run_blocking[T](
    function: Callable[..., T], /, *args: Any, **kwargs: Any
) -> T:
    """Run a blocking filesystem call off the event loop.

    If the awaiting task is cancelled while the worker thread is running, the
    thread still finishes before ``CancelledError`` propagates so temporary
    file cleanup never races with an in-flight filesystem operation.
    """
    worker = asyncio.get_running_loop().create_task(
        asyncio.to_thread(function, *args, **kwargs)
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        with suppress(BaseException):
            await worker
        raise


def _open_read(target: Path) -> BinaryIO:
    return target.open("rb")


def _close_quietly(handle: BinaryIO) -> None:
    with suppress(OSError):
        handle.close()


def _create_temp_file(directory: Path) -> tuple[BinaryIO, Path]:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX, dir=directory
    )
    temporary = Path(temporary_name)
    try:
        handle = os.fdopen(descriptor, "wb")
    except BaseException:
        with suppress(OSError):
            os.close(descriptor)
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    return handle, temporary


def _cleanup_temp_file(
    handle: BinaryIO | None, temporary: Path | None, *, replaced: bool
) -> None:
    if handle is not None:
        with suppress(OSError):
            handle.close()
    if temporary is not None and not replaced:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


class SystemFileIOProvider:
    """Store opaque blobs under a single root directory.

    Writes go to a temporary file in the target directory, are flushed and
    fsynced, then atomically replaced so no partial object is ever visible.
    """

    def __init__(self, root_dir: str = DEFAULT_ROOT_DIR) -> None:
        root = Path(root_dir)
        if not root.is_absolute():
            root = Path.cwd() / root
        self._root = root.resolve(strict=False)

    @property
    def adapter_type(self) -> str:
        return "system_file_io"

    @property
    def fingerprint(self) -> str:
        digest = hashlib.sha256(str(self._root).encode("utf-8")).hexdigest()
        return f"system_file_io:{digest[:32]}"

    async def write(self, key: str, data: bytes) -> None:
        async def single_chunk() -> AsyncIterator[bytes]:
            yield data

        await self.write_stream(key, single_chunk())

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        target = await _run_blocking(self._target_path, key)
        await _run_blocking(self._prepare_target_dir, target.parent)
        handle: BinaryIO | None = None
        temporary: Path | None = None
        try:
            created, temp_path = await _run_blocking(_create_temp_file, target.parent)
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        handle = created
        temporary = temp_path
        replaced = False
        try:
            async for chunk in chunks:
                await _run_blocking(created.write, chunk)
            await _run_blocking(created.flush)
            await _run_blocking(os.fsync, created.fileno())
            await _run_blocking(created.close)
            handle = None
            await _run_blocking(self._restrict_file, temp_path)
            await _run_blocking(os.replace, temp_path, target)
            replaced = True
        except FileStorageError:
            raise
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        finally:
            await _run_blocking(
                _cleanup_temp_file, handle, temporary, replaced=replaced
            )

    async def read_stream(self, key: str) -> AsyncIterator[bytes]:
        target = await _run_blocking(self._target_path, key)
        if await _run_blocking(target.is_dir):
            raise FileStorageError("not_found")
        try:
            handle = await _run_blocking(_open_read, target)
        except FileNotFoundError, NotADirectoryError:
            raise FileStorageError("not_found") from None
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        try:
            while True:
                chunk = await _run_blocking(handle.read, _CHUNK_SIZE)
                if not chunk:
                    return
                yield chunk
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        finally:
            await _run_blocking(_close_quietly, handle)

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        buffer = bytearray()
        async for chunk in self.read_stream(key):
            buffer.extend(chunk)
            if len(buffer) > max_bytes:
                raise FileStorageError("too_large")
        return bytes(buffer)

    async def delete(self, key: str) -> None:
        target = await _run_blocking(self._target_path, key)
        try:
            if await _run_blocking(target.is_dir):
                return
            await _run_blocking(target.unlink, missing_ok=True)
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None

    async def stat(self, key: str) -> FileObjectMeta:
        target = await _run_blocking(self._target_path, key)
        try:
            info = await _run_blocking(target.stat)
        except FileNotFoundError, NotADirectoryError:
            raise FileStorageError("not_found") from None
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        if not S_ISREG(info.st_mode):
            raise FileStorageError("not_found")
        return FileObjectMeta(
            key=key,
            size_bytes=info.st_size,
            modified_at=datetime.fromtimestamp(info.st_mtime, tz=UTC),
        )

    async def probe(self) -> None:
        key = f"{_PROBE_PREFIX}/{uuid4().hex}"
        payload = os.urandom(_PROBE_BYTES)
        failure: BaseException | None = None
        try:
            await self.write(key, payload)
            stored = await self.read_bytes(key, max_bytes=len(payload))
            if stored != payload:
                raise FileStorageError("unavailable", retryable=True)
        except BaseException as exc:
            failure = exc
            raise
        finally:
            try:
                await self.delete(key)
            except Exception:
                if failure is None:
                    raise

    async def aclose(self) -> None:
        return None

    def _target_path(self, key: str) -> Path:
        segments = validate_key(key)
        self._reject_symlinks(segments)
        target = self._root.joinpath(*segments)
        if not target.resolve(strict=False).is_relative_to(self._root):
            raise FileStorageError("invalid_key")
        return target

    def _reject_symlinks(self, segments: tuple[str, ...]) -> None:
        try:
            if self._root.is_symlink():
                raise FileStorageError("invalid_key")
            current = self._root
            for segment in segments:
                current = current / segment
                if current.is_symlink():
                    raise FileStorageError("invalid_key")
        except OSError:
            raise FileStorageError("invalid_key") from None

    def _prepare_target_dir(self, directory: Path) -> None:
        self._ensure_root()
        self._reject_file_ancestors(directory)
        try:
            self._mkdirs(directory)
        except PermissionError:
            raise FileStorageError("access_denied") from None
        except OSError:
            raise FileStorageError("root_unwritable") from None
        if not directory.is_dir():
            raise FileStorageError("invalid_key")

    def _reject_file_ancestors(self, directory: Path) -> None:
        current = self._root
        try:
            parts = directory.relative_to(self._root).parts
        except ValueError:
            raise FileStorageError("invalid_key") from None
        for part in parts:
            current = current / part
            try:
                if current.is_symlink():
                    raise FileStorageError("invalid_key")
                if current.exists() and not current.is_dir():
                    raise FileStorageError("invalid_key")
            except OSError:
                raise FileStorageError("invalid_key") from None

    def _ensure_root(self) -> None:
        root = self._root
        try:
            if root.is_dir():
                self._require_writable(root)
                return
            if root.exists() or root.is_symlink():
                raise FileStorageError("root_unwritable")
            self._mkdirs(root)
        except FileStorageError:
            raise
        except OSError:
            raise FileStorageError("root_unwritable") from None
        if not root.is_dir():
            raise FileStorageError("root_unwritable")
        self._require_writable(root)

    @staticmethod
    def _require_writable(directory: Path) -> None:
        if not os.access(directory, os.W_OK | os.X_OK):
            raise FileStorageError("root_unwritable")

    def _mkdirs(self, directory: Path) -> None:
        missing: list[Path] = []
        current = directory
        while not current.exists():
            missing.append(current)
            parent = current.parent
            if parent == current:
                break
            current = parent
        for path in reversed(missing):
            try:
                path.mkdir()
            except FileExistsError:
                continue
            self._restrict_dir(path)

    @staticmethod
    def _restrict_dir(path: Path) -> None:
        if os.name == "nt":
            return
        with suppress(OSError):
            path.chmod(0o700)

    @staticmethod
    def _restrict_file(path: Path) -> None:
        if os.name == "nt":
            return
        with suppress(OSError):
            path.chmod(0o600)
