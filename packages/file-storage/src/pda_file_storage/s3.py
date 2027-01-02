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
from collections.abc import AsyncIterable, AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree

import httpx2

from pda_file_storage.contract import FileObjectMeta
from pda_file_storage.errors import FileStorageError
from pda_file_storage.keys import validate_key
from pda_file_storage.s3_config import S3CompatibleConfig
from pda_file_storage.sigv4 import (
    canonical_query_string,
    encode_path,
    sign_s3_request,
)

_PROBE_PREFIX = "_probe"
_PROBE_BYTES = 32
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_DELETE_SUCCESS_STATUSES = frozenset({200, 202, 204, 404})
_REQUEST_ERRORS: tuple[type[Exception], ...] = (
    httpx2.HTTPError,
    httpx2.InvalidURL,
    ssl.SSLError,
    OSError,
)
DEFAULT_MULTIPART_THRESHOLD_BYTES = 5 * 1024 * 1024
DEFAULT_MULTIPART_PART_SIZE_BYTES = 5 * 1024 * 1024
_MAX_MULTIPART_PARTS = 10_000
_ABORT_MAX_ATTEMPTS = 3
_ABORT_BACKOFF_SECONDS = 0.1
_ABORT_SUCCESS_STATUSES = frozenset({200, 204, 404})
_MAX_XML_RESPONSE_BYTES = 64 * 1024


async def _single_chunk(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_upload_id(body: bytes) -> str:
    if len(body) > _MAX_XML_RESPONSE_BYTES:
        raise FileStorageError("unavailable", retryable=False)
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise FileStorageError("unavailable", retryable=False) from None
    for element in root.iter():
        if _local_name(element.tag) == "UploadId":
            upload_id = (element.text or "").strip()
            if upload_id:
                return upload_id
    raise FileStorageError("unavailable", retryable=False)


def _build_complete_body(parts: Sequence[tuple[int, str]]) -> bytes:
    root = ElementTree.Element("CompleteMultipartUpload")
    for part_number, etag in parts:
        part = ElementTree.SubElement(root, "Part")
        ElementTree.SubElement(part, "PartNumber").text = str(part_number)
        ElementTree.SubElement(part, "ETag").text = etag
    return ElementTree.tostring(root, encoding="utf-8")


def _check_complete_response(body: bytes) -> None:
    if not body.strip():
        return
    if len(body) > _MAX_XML_RESPONSE_BYTES:
        raise FileStorageError("unavailable", retryable=False)
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise FileStorageError("unavailable", retryable=False) from None
    if _local_name(root.tag) == "Error":
        raise FileStorageError("unavailable", retryable=True)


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


def _url_with_query(target: _Target, query: Sequence[tuple[str, str]]) -> str:
    canonical = canonical_query_string(query)
    if not canonical:
        return target.url
    return f"{target.url}?{canonical}"


class S3CompatibleProvider:
    """Store opaque blobs in an S3-compatible bucket under a fixed prefix."""

    def __init__(
        self,
        config: S3CompatibleConfig,
        *,
        multipart_threshold_bytes: int = DEFAULT_MULTIPART_THRESHOLD_BYTES,
        multipart_part_size_bytes: int = DEFAULT_MULTIPART_PART_SIZE_BYTES,
    ) -> None:
        threshold = _require_positive_int(
            multipart_threshold_bytes, "multipart_threshold_bytes"
        )
        part_size = _require_positive_int(
            multipart_part_size_bytes, "multipart_part_size_bytes"
        )
        if threshold < part_size:
            raise ValueError(
                "multipart_threshold_bytes must be greater than or equal to "
                "multipart_part_size_bytes"
            )
        self._config = config
        self._multipart_threshold = threshold
        self._multipart_part_size = part_size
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
        if len(data) > self._multipart_threshold:
            await self._write_multipart_stream(target, _single_chunk(data))
            return
        await self._put_bytes(target, data)

    async def write_stream(self, key: str, chunks: AsyncIterable[bytes]) -> None:
        target = self._build_target(key)
        await self._write_multipart_stream(target, chunks)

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
        self,
        method: str,
        target: _Target,
        payload_sha256: str,
        query: Sequence[tuple[str, str]] = (),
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
            query=query,
        )
        return {"Host": target.host, **signed}

    async def _put_bytes(self, target: _Target, data: bytes) -> None:
        headers = self._request_headers("PUT", target, hashlib.sha256(data).hexdigest())
        headers["Content-Length"] = str(len(data))
        client = self._get_client()
        try:
            response = await client.put(target.url, headers=headers, content=data)
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if not 200 <= response.status_code < 300:
            raise _error_for_status(response.status_code)

    async def _write_multipart_stream(
        self, target: _Target, chunks: AsyncIterable[bytes]
    ) -> None:
        threshold = self._multipart_threshold
        part_size = self._multipart_part_size
        buffer = bytearray()
        upload_id: str | None = None
        parts: list[tuple[int, str]] = []
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                buffer.extend(chunk)
                if upload_id is None:
                    if len(buffer) <= threshold:
                        continue
                    upload_id = await self._create_multipart_upload(target)
                while len(buffer) >= part_size:
                    part = bytes(buffer[:part_size])
                    del buffer[:part_size]
                    part_number = len(parts) + 1
                    etag = await self._upload_part(target, upload_id, part_number, part)
                    parts.append((part_number, etag))
            if upload_id is None:
                await self._put_bytes(target, bytes(buffer))
                return
            if buffer:
                part_number = len(parts) + 1
                etag = await self._upload_part(
                    target, upload_id, part_number, bytes(buffer)
                )
                parts.append((part_number, etag))
            await self._complete_multipart_upload(target, upload_id, parts)
            upload_id = None
        except BaseException as exc:
            if upload_id is not None:
                await self._abort_quietly(target, upload_id)
            if isinstance(exc, OSError):
                raise FileStorageError("unavailable", retryable=True) from None
            raise

    async def _create_multipart_upload(self, target: _Target) -> str:
        query = (("uploads", ""),)
        headers = self._request_headers("POST", target, _EMPTY_SHA256, query=query)
        headers["Content-Length"] = "0"
        url = _url_with_query(target, query)
        body = bytearray()
        client = self._get_client()
        try:
            async with client.stream("POST", url, headers=headers) as response:
                if not 200 <= response.status_code < 300:
                    raise _error_for_status(response.status_code)
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_XML_RESPONSE_BYTES:
                        raise FileStorageError("unavailable", retryable=False)
        except FileStorageError:
            raise
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        return _parse_upload_id(bytes(body))

    async def _upload_part(
        self,
        target: _Target,
        upload_id: str,
        part_number: int,
        data: bytes,
    ) -> str:
        if part_number > _MAX_MULTIPART_PARTS:
            raise FileStorageError("too_large")
        query = (("partNumber", str(part_number)), ("uploadId", upload_id))
        headers = self._request_headers(
            "PUT", target, hashlib.sha256(data).hexdigest(), query=query
        )
        headers["Content-Length"] = str(len(data))
        url = _url_with_query(target, query)
        client = self._get_client()
        try:
            response = await client.put(url, headers=headers, content=data)
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        if not 200 <= response.status_code < 300:
            raise _error_for_status(response.status_code)
        etag = response.headers.get("etag")
        if not etag:
            raise FileStorageError("unavailable", retryable=False)
        return etag

    async def _complete_multipart_upload(
        self,
        target: _Target,
        upload_id: str,
        parts: Sequence[tuple[int, str]],
    ) -> None:
        payload = _build_complete_body(parts)
        query = (("uploadId", upload_id),)
        headers = self._request_headers(
            "POST", target, hashlib.sha256(payload).hexdigest(), query=query
        )
        headers["Content-Length"] = str(len(payload))
        url = _url_with_query(target, query)
        body = bytearray()
        client = self._get_client()
        try:
            async with client.stream(
                "POST", url, headers=headers, content=payload
            ) as response:
                if not 200 <= response.status_code < 300:
                    raise _error_for_status(response.status_code)
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_XML_RESPONSE_BYTES:
                        raise FileStorageError("unavailable", retryable=False)
        except FileStorageError:
            raise
        except _REQUEST_ERRORS as exc:
            raise _classify_exception(exc) from None
        _check_complete_response(bytes(body))

    async def _abort_multipart_upload(self, target: _Target, upload_id: str) -> None:
        query = (("uploadId", upload_id),)
        url = _url_with_query(target, query)
        for attempt in range(_ABORT_MAX_ATTEMPTS):
            headers = self._request_headers(
                "DELETE", target, _EMPTY_SHA256, query=query
            )
            client = self._get_client()
            retryable = False
            try:
                response = await client.delete(url, headers=headers)
            except _REQUEST_ERRORS:
                retryable = True
            else:
                if response.status_code in _ABORT_SUCCESS_STATUSES:
                    return
                retryable = (
                    response.status_code == 429 or 500 <= response.status_code <= 599
                )
                if not retryable:
                    return
            if attempt + 1 < _ABORT_MAX_ATTEMPTS:
                await asyncio.sleep(_ABORT_BACKOFF_SECONDS * (2**attempt))

    async def _abort_quietly(self, target: _Target, upload_id: str) -> None:
        worker = asyncio.get_running_loop().create_task(
            self._abort_multipart_upload(target, upload_id)
        )
        try:
            while True:
                try:
                    await asyncio.shield(worker)
                    break
                except asyncio.CancelledError:
                    if worker.done():
                        break
                except BaseException:  # noqa: BLE001 - abort must not mask the failure
                    break
        finally:
            if not worker.done():
                worker.cancel()
                with suppress(BaseException):
                    await worker
