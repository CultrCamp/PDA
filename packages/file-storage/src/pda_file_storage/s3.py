"""S3-compatible FileStorageProvider implementation (ADR-041).

The provider talks to an S3-compatible object API over HTTP with AWS
Signature Version 4. TLS verification is always enabled and cannot be turned
off; HTTPS endpoints must present a valid certificate.

Error mapping: ``404`` maps to ``not_found`` and ``403`` maps to
``access_denied``. When the credentials lack ``s3:ListBucket`` permission a
missing object may be answered with ``403`` instead of ``404``, so consumers
must treat both codes as a missing object when appropriate. Errors never carry
credentials, signed URLs, headers, response bodies or endpoint values.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import ssl
import tempfile
from collections.abc import AsyncIterable, AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, BinaryIO
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2

from pda_file_storage.contract import FileObjectMeta
from pda_file_storage.errors import FileStorageError
from pda_file_storage.keys import validate_key
from pda_file_storage.s3_config import S3CompatibleConfig
from pda_file_storage.sigv4 import encode_path, sign_s3_request

_CHUNK_SIZE = 64 * 1024
_PROBE_PREFIX = "_probe"
_PROBE_BYTES = 32
_TEMP_PREFIX = ".pda-s3-"
_TEMP_SUFFIX = ".tmp"
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_DELETE_SUCCESS_STATUSES = frozenset({200, 202, 204, 404})
_REQUEST_ERRORS: tuple[type[Exception], ...] = (
    httpx2.HTTPError,
    httpx2.InvalidURL,
    ssl.SSLError,
    OSError,
)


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


async def _file_chunks(handle: BinaryIO, size: int) -> AsyncIterator[bytes]:
    remaining = size
    while remaining > 0:
        chunk = await _run_blocking(handle.read, min(_CHUNK_SIZE, remaining))
        if not chunk:
            return
        remaining -= len(chunk)
        yield chunk


def _has_ssl_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _classify_exception(exc: BaseException) -> FileStorageError:
    if _has_ssl_error(exc):
        return FileStorageError("unavailable", retryable=False)
    if isinstance(exc, httpx2.TimeoutException):
        return FileStorageError("timeout", retryable=True)
    return FileStorageError("unavailable", retryable=True)


def _error_for_status(status_code: int) -> FileStorageError:
    if status_code == 404:
        return FileStorageError("not_found")
    if status_code == 403:
        return FileStorageError("access_denied")
    if status_code == 429 or 500 <= status_code <= 599:
        return FileStorageError("unavailable", retryable=True)
    return FileStorageError("unavailable", retryable=False)


def _parse_content_length(value: str | None) -> int:
    if value is None:
        raise FileStorageError("unavailable", retryable=False)
    try:
        size = int(value)
    except ValueError:
        raise FileStorageError("unavailable", retryable=False) from None
    if size < 0:
        raise FileStorageError("unavailable", retryable=False)
    return size


def _parse_last_modified(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class _Target:
    host: str
    path: str
    url: str


class S3CompatibleProvider:
    """Store opaque blobs in an S3-compatible bucket under a fixed prefix."""

    def __init__(self, config: S3CompatibleConfig) -> None:
        self._config = config
        self._prefix_segments = tuple(config.prefix.split("/")) if config.prefix else ()
        scheme, _, netloc = config.endpoint.partition("://")
        self._scheme = scheme
        self._netloc = netloc
        self._is_ipv6 = ":" in (urlsplit(config.endpoint).hostname or "")
        self._client: httpx2.AsyncClient | None = None

    @property
    def adapter_type(self) -> str:
        return "s3_compatible"

    @property
    def fingerprint(self) -> str:
        config = self._config
        material = f"{config.endpoint}\x1f{config.bucket}\x1f{config.prefix}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return f"s3_compatible:{digest[:32]}"

    async def write(self, key: str, data: bytes) -> None:
        target = self._build_target(key)
        headers = self._request_headers("PUT", target, hashlib.sha256(data).hexdigest())
        headers["Content-Length"] = str(len(data))
        client = self._get_client()
        try:
            response = await client.put(target.url, headers=headers, content=data)
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if not 200 <= response.status_code < 300:
            raise _error_for_status(response.status_code)

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        target = self._build_target(key)
        try:
            descriptor, temporary_name = await _run_blocking(
                tempfile.mkstemp, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX
            )
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        handle: BinaryIO | None = None
        try:
            try:
                handle = await _run_blocking(os.fdopen, descriptor, "w+b")
            except OSError:
                with suppress(OSError):
                    await _run_blocking(os.close, descriptor)
                raise FileStorageError("unavailable", retryable=True) from None
            digest = hashlib.sha256()
            size = 0
            async for chunk in chunks:
                if not chunk:
                    continue
                digest.update(chunk)
                size += len(chunk)
                await _run_blocking(handle.write, chunk)
            await _run_blocking(handle.flush)
            await _run_blocking(handle.seek, 0)
            await self._put_file(
                target, handle, size=size, sha256_hex=digest.hexdigest()
            )
        except FileStorageError:
            raise
        except OSError:
            raise FileStorageError("unavailable", retryable=True) from None
        finally:
            if handle is not None:
                with suppress(OSError):
                    await _run_blocking(handle.close)
            with suppress(OSError):
                await _run_blocking(os.unlink, temporary_name)

    async def read_stream(self, key: str) -> AsyncIterator[bytes]:
        target = self._build_target(key)
        headers = self._request_headers("GET", target, _EMPTY_SHA256)
        client = self._get_client()
        try:
            async with client.stream("GET", target.url, headers=headers) as response:
                if response.status_code != 200:
                    raise _error_for_status(response.status_code)
                async for chunk in response.aiter_bytes():
                    yield chunk
        except FileStorageError:
            raise
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        buffer = bytearray()
        async for chunk in self.read_stream(key):
            buffer.extend(chunk)
            if len(buffer) > max_bytes:
                raise FileStorageError("too_large")
        return bytes(buffer)

    async def stat(self, key: str) -> FileObjectMeta:
        target = self._build_target(key)
        headers = self._request_headers("HEAD", target, _EMPTY_SHA256)
        client = self._get_client()
        try:
            response = await client.head(target.url, headers=headers)
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if response.status_code != 200:
            raise _error_for_status(response.status_code)
        size_bytes = _parse_content_length(response.headers.get("content-length"))
        modified_at = _parse_last_modified(response.headers.get("last-modified"))
        return FileObjectMeta(key=key, size_bytes=size_bytes, modified_at=modified_at)

    async def delete(self, key: str) -> None:
        target = self._build_target(key)
        headers = self._request_headers("DELETE", target, _EMPTY_SHA256)
        client = self._get_client()
        try:
            response = await client.delete(target.url, headers=headers)
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if response.status_code in _DELETE_SUCCESS_STATUSES:
            return
        raise _error_for_status(response.status_code)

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
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    def _get_client(self) -> httpx2.AsyncClient:
        client = self._client
        if client is None:
            client = httpx2.AsyncClient(
                verify=True,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx2.Timeout(
                    timeout=self._config.timeout_seconds,
                    connect=self._config.connect_timeout_seconds,
                ),
            )
            self._client = client
        return client

    def _build_target(self, key: str) -> _Target:
        segments = validate_key(key)
        full_key = "/".join((*self._prefix_segments, *segments))
        bucket = self._config.bucket
        if self._config.path_style:
            host = self._netloc
            path = f"/{bucket}/{full_key}"
        else:
            if self._is_ipv6:
                raise FileStorageError("unavailable")
            host = f"{bucket}.{self._netloc}"
            path = f"/{full_key}"
        url = f"{self._scheme}://{host}{encode_path(path)}"
        return _Target(host=host, path=path, url=url)

    def _request_headers(
        self, method: str, target: _Target, payload_sha256: str
    ) -> dict[str, str]:
        config = self._config
        signed = sign_s3_request(
            method=method,
            host=target.host,
            path=target.path,
            payload_sha256=payload_sha256,
            region=config.region,
            access_key_id=config.access_key_id,
            secret_access_key=config.secret_access_key,
        )
        return {"Host": target.host, **signed}

    async def _put_file(
        self,
        target: _Target,
        handle: BinaryIO,
        *,
        size: int,
        sha256_hex: str,
    ) -> None:
        headers = self._request_headers("PUT", target, sha256_hex)
        headers["Content-Length"] = str(size)
        client = self._get_client()
        try:
            response = await client.put(
                target.url,
                headers=headers,
                content=_file_chunks(handle, size),
            )
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if not 200 <= response.status_code < 300:
            raise _error_for_status(response.status_code)
