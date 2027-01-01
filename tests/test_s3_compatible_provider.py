"""S3-compatible FileStorageProvider configuration and behavior (ADR-041)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import unquote

import pytest
from pydantic import ValidationError

import pda_file_storage.s3 as s3_module
from fake_s3_server import FakeS3Server, RecordedRequest, make_test_ssl_context
from pda_file_storage import (
    FileStorageError,
    S3CompatibleConfig,
    S3CompatibleProvider,
)
from pda_file_storage.s3 import (
    DEFAULT_MULTIPART_PART_SIZE_BYTES,
    DEFAULT_MULTIPART_THRESHOLD_BYTES,
)

KEY = "attachments/owner/7f8f9c1e-0e5a-4a9b-9d0e-0d5f1f3c2b4a"
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _base_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "endpoint": "https://s3.example.com",
        "bucket": "files",
        "access_key_id": "access-key",
        "secret_access_key": "secret-key",
    }
    data.update(overrides)
    return data


def _base_config(**overrides: object) -> S3CompatibleConfig:
    return S3CompatibleConfig.model_validate(_base_data(**overrides))


def _server_config(server: FakeS3Server, **overrides: object) -> S3CompatibleConfig:
    data: dict[str, object] = {
        "endpoint": server.endpoint,
        "bucket": "test-bucket",
        "access_key_id": server.access_key_id,
        "secret_access_key": server.secret_access_key,
        "region": server.region,
        "path_style": True,
    }
    data.update(overrides)
    return S3CompatibleConfig.model_validate(data)


def _server_provider(server: FakeS3Server, **overrides: object) -> S3CompatibleProvider:
    return S3CompatibleProvider(_server_config(server, **overrides))


def _multipart_provider(
    server: FakeS3Server,
    *,
    threshold: int = 4,
    part_size: int = 4,
) -> S3CompatibleProvider:
    return S3CompatibleProvider(
        _server_config(server),
        multipart_threshold_bytes=threshold,
        multipart_part_size_bytes=part_size,
    )


async def _byte_stream(data: bytes, chunk_size: int) -> AsyncIterator[bytes]:
    for start in range(0, len(data), chunk_size):
        yield data[start : start + chunk_size]


def _query_value(raw_query: str, name: str) -> str:
    for part in raw_query.split("&"):
        key, _, value = part.partition("=")
        if unquote(key) == name:
            return unquote(value)
    raise AssertionError(f"missing query parameter: {name}")


def _uploaded_part_requests(server: FakeS3Server) -> list[RecordedRequest]:
    return [
        record
        for record in list(server.requests)
        if record.method == "PUT" and "partNumber" in record.query
    ]


def _assert_no_secret_leak(
    error: FileStorageError,
    caplog: pytest.LogCaptureFixture,
    *,
    secret: str,
    access_key_id: str,
) -> None:
    texts = (str(error), repr(error), repr(error.args), caplog.text)
    for text in texts:
        assert secret not in text
        assert access_key_id not in text
        assert "Authorization" not in text
        assert "X-Amz-Signature" not in text
        assert "Signature=" not in text


def test_s3_compatible_config_defaults() -> None:
    config = _base_config()

    assert config.adapter_type == "s3_compatible"
    assert config.region == "us-east-1"
    assert config.prefix == "pda"
    assert config.path_style is False
    assert config.timeout_seconds == 30.0
    assert config.connect_timeout_seconds == 5.0


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:9000",
        "http://localhost:9000",
        "http://10.0.0.5",
        "http://169.254.169.254",
        "http://[::1]:9000",
        "https://s3.example.com",
    ],
)
def test_s3_compatible_config_accepts_trusted_endpoints(endpoint: str) -> None:
    config = _base_config(endpoint=endpoint)

    assert config.endpoint == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "ftp://127.0.0.1:9000",
        "http://user:pass@127.0.0.1:9000",
        "http://127.0.0.1:9000?query=1",
        "http://127.0.0.1:9000#fragment",
        "http://127.0.0.1:9000/bucket",
        "http://127.0.0.1:not-a-port",
        "http://127.0.0.1:0",
        "http://127.0.0.1:70000",
        "http://127.0.0.1:9000\nbucket",
        "http://127.0.0.1:9000\x00",
        "http://127.0.0.1:9000\x7f",
        "http://127.0.0.1: 9000",
        "http://",
    ],
)
def test_s3_compatible_config_rejects_invalid_endpoints(endpoint: str) -> None:
    secret = "s3-secret-never-echoed"
    with pytest.raises(ValidationError) as error:
        _base_config(endpoint=endpoint, secret_access_key=secret)

    assert secret not in str(error.value)


@pytest.mark.parametrize(
    "extra",
    [
        {"root_dir": "/tmp/files"},
        {"allow_private_network": True},
        {"unknown_option": "value"},
        {"verify": False},
    ],
)
def test_s3_compatible_config_rejects_extra_fields(
    extra: dict[str, object],
) -> None:
    secret = "s3-secret-never-echoed"
    data = _base_data(secret_access_key=secret)
    data.update(extra)

    with pytest.raises(ValidationError) as error:
        S3CompatibleConfig.model_validate(data)

    assert secret not in str(error.value)


@pytest.mark.parametrize(
    "missing",
    ["endpoint", "bucket", "access_key_id", "secret_access_key"],
)
def test_s3_compatible_config_rejects_missing_required_fields(
    missing: str,
) -> None:
    secret = "s3-secret-never-echoed"
    data = _base_data(secret_access_key=secret)
    del data[missing]

    with pytest.raises(ValidationError) as error:
        S3CompatibleConfig.model_validate(data)

    assert secret not in str(error.value)
    assert error.value.errors()[0]["loc"] == (missing,)


@pytest.mark.parametrize(
    "secret",
    ["s3\x00secret", "s3\nsecret", "s3\x7fsecret", "s3\tsecret"],
)
def test_s3_compatible_config_rejects_control_characters_in_secret(
    secret: str,
) -> None:
    with pytest.raises(ValidationError) as error:
        _base_config(secret_access_key=secret)

    assert secret not in str(error.value)


def test_path_style_url_and_host_header_construction() -> None:
    config = S3CompatibleConfig(
        endpoint="https://s3.example.com:9443",
        bucket="my-bucket",
        access_key_id="access-key",
        secret_access_key="secret-key",
        prefix="pda",
        path_style=True,
    )
    provider = S3CompatibleProvider(config)

    target = provider._build_target("attachments/owner/object")
    assert target.host == "s3.example.com:9443"
    assert target.path == "/my-bucket/pda/attachments/owner/object"
    assert (
        target.url
        == "https://s3.example.com:9443/my-bucket/pda/attachments/owner/object"
    )

    headers = provider._request_headers("PUT", target, _EMPTY_SHA256)
    assert headers["Host"] == "s3.example.com:9443"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    assert (
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date" in headers["Authorization"]
    )


def test_virtual_hosted_url_and_host_header_construction() -> None:
    config = S3CompatibleConfig(
        endpoint="https://s3.example.com:9443",
        bucket="my-bucket",
        access_key_id="access-key",
        secret_access_key="secret-key",
        prefix="pda",
        path_style=False,
    )
    provider = S3CompatibleProvider(config)

    target = provider._build_target("attachments/owner/object")
    assert target.host == "my-bucket.s3.example.com:9443"
    assert target.path == "/pda/attachments/owner/object"
    assert (
        target.url
        == "https://my-bucket.s3.example.com:9443/pda/attachments/owner/object"
    )

    headers = provider._request_headers("GET", target, _EMPTY_SHA256)
    assert headers["Host"] == "my-bucket.s3.example.com:9443"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")


def test_live_path_style_requests_use_bucket_path_and_host_header() -> None:
    with FakeS3Server() as server:
        provider = _server_provider(server)

        async def run() -> None:
            await provider.write(KEY, b"payload")
            assert await provider.read_bytes(KEY, max_bytes=64) == b"payload"
            await provider.aclose()

        asyncio.run(run())

        put_requests = [record for record in server.requests if record.method == "PUT"]
        assert len(put_requests) == 1
        request = put_requests[0]
        assert request.host == server.endpoint.removeprefix("http://")
        assert request.headers["host"] == request.host
        assert request.path == f"/test-bucket/pda/{KEY}"
        assert request.bucket == "test-bucket"
        assert request.key == f"pda/{KEY}"
        assert request.status == 200


@pytest.mark.parametrize(
    ("prefix", "expected_key"),
    [
        (None, f"pda/{KEY}"),
        ("tenant/attachments", f"tenant/attachments/{KEY}"),
        ("", KEY),
    ],
    ids=["default", "nested", "empty"],
)
def test_prefix_composition(prefix: str | None, expected_key: str) -> None:
    with FakeS3Server() as server:
        overrides: dict[str, object] = {} if prefix is None else {"prefix": prefix}
        provider = _server_provider(server, **overrides)

        async def run() -> None:
            await provider.write(KEY, b"payload")
            await provider.aclose()

        asyncio.run(run())

        assert server.objects.get(("test-bucket", expected_key)) is not None
        assert len(server.objects) == 1
        put_requests = [record for record in server.requests if record.method == "PUT"]
        assert len(put_requests) == 1
        assert put_requests[0].path == f"/test-bucket/{expected_key}"


def test_sigv4_valid_signature_is_accepted() -> None:
    with FakeS3Server() as server:
        provider = _server_provider(server)

        async def run() -> None:
            await provider.write(KEY, b"payload")
            assert await provider.read_bytes(KEY, max_bytes=64) == b"payload"
            await provider.aclose()

        asyncio.run(run())

        assert [record.status for record in server.requests] == [200, 200]
        for record in server.requests:
            assert record.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
            assert record.headers["x-amz-date"]
            assert record.headers["x-amz-content-sha256"]


def test_sigv4_wrong_secret_returns_403_access_denied(
    caplog: pytest.LogCaptureFixture,
) -> None:
    wrong_secret = "wrong-secret-never-echoed"
    with FakeS3Server() as server:
        provider = _server_provider(server, secret_access_key=wrong_secret)

        async def run() -> FileStorageError:
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"payload")
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "access_denied"
        assert error.retryable is False
        assert [record.status for record in server.requests] == [403]
        _assert_no_secret_leak(
            error,
            caplog,
            secret=wrong_secret,
            access_key_id=server.access_key_id,
        )


def test_error_mapping_404_to_not_found() -> None:
    with FakeS3Server() as server:
        provider = _server_provider(server)

        async def run() -> None:
            with pytest.raises(FileStorageError) as read_error:
                await provider.read_bytes("missing/key", max_bytes=16)
            assert read_error.value.code == "not_found"
            assert read_error.value.retryable is False

            with pytest.raises(FileStorageError) as stat_error:
                await provider.stat("missing/key")
            assert stat_error.value.code == "not_found"

            await provider.aclose()

        asyncio.run(run())

    with FakeS3Server() as server:
        provider = _server_provider(server, bucket="missing-bucket")

        async def run_missing_bucket() -> None:
            with pytest.raises(FileStorageError) as write_error:
                await provider.write(KEY, b"payload")
            assert write_error.value.code == "not_found"
            await provider.aclose()

        asyncio.run(run_missing_bucket())


def test_error_mapping_timeout_is_retryable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with FakeS3Server() as server:
        server.delay_seconds = 0.5
        provider = _server_provider(
            server,
            timeout_seconds=0.1,
            connect_timeout_seconds=1.0,
        )

        async def run() -> FileStorageError:
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"payload")
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "timeout"
        assert error.retryable is True
        _assert_no_secret_leak(
            error,
            caplog,
            secret=server.secret_access_key,
            access_key_id=server.access_key_id,
        )


@pytest.mark.parametrize("mode", ["status_503", "connection_drop"])
def test_error_mapping_unavailable_is_retryable(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    with FakeS3Server() as server:
        if mode == "status_503":
            server.fail_next.append((None, 503))
        else:
            server.drop_next = True
        provider = _server_provider(server)

        async def run() -> FileStorageError:
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"payload")
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "unavailable"
        assert error.retryable is True
        _assert_no_secret_leak(
            error,
            caplog,
            secret=server.secret_access_key,
            access_key_id=server.access_key_id,
        )


@pytest.mark.parametrize(
    ("hostname", "expired"),
    [
        ("127.0.0.1", False),
        ("wrong.example.test", False),
        ("127.0.0.1", True),
    ],
    ids=["self-signed", "wrong-hostname", "expired"],
)
def test_tls_certificate_verification_is_enforced(
    tmp_path: Path,
    hostname: str,
    expired: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    context = make_test_ssl_context(
        tmp_path,
        hostname=hostname,
        expired=expired,
    )
    with FakeS3Server(ssl_context=context) as server:
        provider = _server_provider(server)

        async def run() -> FileStorageError:
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"payload")
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "unavailable"
        assert error.retryable is False
        _assert_no_secret_leak(
            error,
            caplog,
            secret=server.secret_access_key,
            access_key_id=server.access_key_id,
        )
        assert not server.requests


def test_probe_missing_bucket_maps_to_not_found(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with FakeS3Server(buckets=("other-bucket",)) as server:
        provider = _server_provider(server)

        async def run() -> FileStorageError:
            with pytest.raises(FileStorageError) as error:
                await provider.probe()
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "not_found"
        assert error.retryable is False
        _assert_no_secret_leak(
            error,
            caplog,
            secret=server.secret_access_key,
            access_key_id=server.access_key_id,
        )
        assert server.objects == {}


def test_multipart_constructor_validation_and_defaults() -> None:
    config = _base_config()
    provider = S3CompatibleProvider(config)

    assert DEFAULT_MULTIPART_THRESHOLD_BYTES == 5 * 1024 * 1024
    assert DEFAULT_MULTIPART_PART_SIZE_BYTES == 5 * 1024 * 1024
    assert provider._multipart_threshold == DEFAULT_MULTIPART_THRESHOLD_BYTES
    assert provider._multipart_part_size == DEFAULT_MULTIPART_PART_SIZE_BYTES

    custom = S3CompatibleProvider(
        config,
        multipart_threshold_bytes=1024,
        multipart_part_size_bytes=512,
    )
    assert custom._multipart_threshold == 1024
    assert custom._multipart_part_size == 512
    assert custom.fingerprint == provider.fingerprint
    assert provider.fingerprint == S3CompatibleProvider(config).fingerprint

    invalid_calls: list[dict[str, object]] = [
        {"multipart_threshold_bytes": 0},
        {"multipart_threshold_bytes": -1},
        {"multipart_threshold_bytes": True},
        {"multipart_threshold_bytes": 1.5},
        {"multipart_threshold_bytes": "5"},
        {"multipart_part_size_bytes": 0},
        {"multipart_part_size_bytes": -1},
        {"multipart_part_size_bytes": False},
        {"multipart_part_size_bytes": 2.5},
        {"multipart_threshold_bytes": 512, "multipart_part_size_bytes": 1024},
    ]
    for overrides in invalid_calls:
        with pytest.raises(ValueError):
            S3CompatibleProvider(config, **overrides)  # type: ignore[arg-type]


def test_multipart_threshold_boundary_uses_single_put_or_multipart() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=1024, part_size=1024)

        async def run() -> None:
            await provider.write(KEY, b"a" * 1024)
            assert [record.method for record in server.requests] == ["PUT"]
            assert server.requests[0].query == ""
            assert server.in_progress_uploads == {}

            server.requests.clear()
            await provider.write(KEY, b"b" * 1025)
            requests = list(server.requests)
            assert [record.method for record in requests] == [
                "POST",
                "PUT",
                "PUT",
                "POST",
            ]
            assert requests[0].query == "uploads="
            assert requests[1].query.startswith("partNumber=1&uploadId=")
            assert requests[2].query.startswith("partNumber=2&uploadId=")
            assert requests[3].query.startswith("uploadId=")
            assert server.in_progress_uploads == {}
            assert server.objects[("test-bucket", f"pda/{KEY}")][0] == b"b" * 1025

            server.requests.clear()
            await provider.write_stream(KEY, _byte_stream(b"c" * 1024, 256))
            assert [record.method for record in server.requests] == ["PUT"]

            server.requests.clear()
            await provider.write_stream(KEY, _byte_stream(b"d" * 1025, 256))
            assert [record.method for record in server.requests] == [
                "POST",
                "PUT",
                "PUT",
                "POST",
            ]
            assert server.objects[("test-bucket", f"pda/{KEY}")][0] == b"d" * 1025
            await provider.aclose()

        asyncio.run(run())


def test_multipart_request_sequence_and_sigv4() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=8, part_size=8)
        payload = b"0123456789abcdefghij"

        async def run() -> None:
            await provider.write(KEY, payload)
            await provider.aclose()

        asyncio.run(run())

        requests = list(server.requests)
        assert [record.method for record in requests] == [
            "POST",
            "PUT",
            "PUT",
            "PUT",
            "POST",
        ]
        assert requests[0].query == "uploads="
        assert requests[0].headers["content-length"] == "0"
        upload_id = _query_value(requests[1].query, "uploadId")
        assert upload_id
        for part_number, record in enumerate(requests[1:4], start=1):
            assert record.query == f"partNumber={part_number}&uploadId={upload_id}"
            assert record.status == 200
        assert requests[4].query == f"uploadId={upload_id}"
        assert requests[4].status == 200
        assert server.in_progress_uploads == {}
        assert server.objects[("test-bucket", f"pda/{KEY}")][0] == payload
        for record in requests:
            assert record.status == 200
            assert record.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
            assert record.headers["x-amz-date"]
            assert record.headers["x-amz-content-sha256"]
            assert "host" in record.headers


def test_multipart_upload_id_with_special_characters_round_trips() -> None:
    with FakeS3Server(upload_id_prefix="id+with/slash=") as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)
        payload = b"abcdefghij"

        async def run() -> None:
            await provider.write(KEY, payload)
            await provider.aclose()

        asyncio.run(run())

        requests = list(server.requests)
        assert requests
        assert all(record.status == 200 for record in requests)
        assert server.in_progress_uploads == {}
        assert server.objects[("test-bucket", f"pda/{KEY}")][0] == payload
        assert any("%2B" in record.query for record in requests)
        assert any("%2F" in record.query for record in requests)
        assert any("%3D" in record.query for record in requests)
        upload_id = _query_value(requests[1].query, "uploadId")
        assert upload_id.startswith("id+with/slash=")


def test_multipart_object_is_invisible_before_complete() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)
        observed: list[tuple[bool, bool]] = []

        async def stream() -> AsyncIterator[bytes]:
            yield b"aaaa"
            yield b"bbbb"
            observed.append(
                (
                    ("test-bucket", f"pda/{KEY}") not in server.objects,
                    bool(server.in_progress_uploads),
                )
            )
            yield b"cc"

        async def run() -> None:
            await provider.write_stream(KEY, stream())
            await provider.aclose()

        asyncio.run(run())

        assert observed == [(True, True)]
        assert server.in_progress_uploads == {}
        assert server.objects[("test-bucket", f"pda/{KEY}")][0] == b"aaaabbbbcc"


def test_multipart_part_failure_aborts_and_keeps_existing_object() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            await provider.write(KEY, b"original")
            server.requests.clear()
            server.fail_next.append(("PUT?partNumber=2", 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write_stream(KEY, _byte_stream(b"0123456789ab", 4))
            assert error.value.code == "unavailable"
            assert error.value.retryable is True
            requests = list(server.requests)
            assert await provider.read_bytes(KEY, max_bytes=64) == b"original"
            assert server.in_progress_uploads == {}
            assert [record.method for record in requests] == [
                "POST",
                "PUT",
                "PUT",
                "DELETE",
            ]
            assert requests[2].status == 503
            assert requests[3].query.startswith("uploadId=")
            assert requests[3].status == 204
            await provider.aclose()

        asyncio.run(run())


def test_multipart_complete_failure_aborts_upload() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            await provider.write(KEY, b"original")
            server.requests.clear()
            server.fail_next.append(("POST?uploadId", 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            assert error.value.code == "unavailable"
            requests = list(server.requests)
            assert await provider.read_bytes(KEY, max_bytes=64) == b"original"
            assert server.in_progress_uploads == {}
            assert requests[-1].method == "DELETE"
            assert requests[-1].status == 204
            assert requests[-2].method == "POST"
            assert requests[-2].status == 503
            await provider.aclose()

        asyncio.run(run())


def test_multipart_abort_retries_after_retryable_status() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            server.fail_next.append(("PUT?partNumber=2", 503))
            server.fail_next.append(("DELETE?uploadId", 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            assert error.value.code == "unavailable"
            assert server.in_progress_uploads == {}
            deletes = [
                record for record in server.requests if record.method == "DELETE"
            ]
            assert len(deletes) == 2
            assert [record.status for record in deletes] == [503, 204]
            await provider.aclose()

        asyncio.run(run())


def test_multipart_abort_retry_exhaustion_raises_original_error() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            server.fail_next.append(("PUT?partNumber=2", 503))
            for _ in range(3):
                server.fail_next.append(("DELETE?uploadId", 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            assert error.value.code == "unavailable"
            assert error.value.retryable is True
            deletes = [
                record for record in server.requests if record.method == "DELETE"
            ]
            assert len(deletes) == 3
            assert [record.status for record in deletes] == [503, 503, 503]
            assert len(server.in_progress_uploads) == 1
            await provider.aclose()

        asyncio.run(run())


def test_multipart_create_failure_does_not_issue_abort() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            server.fail_next.append(("POST?uploads", 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            assert error.value.code == "unavailable"
            assert [record.method for record in server.requests] == ["POST"]
            assert server.in_progress_uploads == {}
            await provider.aclose()

        asyncio.run(run())


def test_multipart_stream_cancellation_aborts_upload() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def cancelled() -> AsyncIterator[bytes]:
            yield b"aaaa"
            yield b"bbbb"
            raise asyncio.CancelledError

        async def run() -> None:
            with pytest.raises(asyncio.CancelledError):
                await provider.write_stream(KEY, cancelled())
            assert server.in_progress_uploads == {}
            deletes = [
                record for record in server.requests if record.method == "DELETE"
            ]
            assert len(deletes) == 1
            assert deletes[0].status == 204
            assert server.objects == {}
            await provider.aclose()

        asyncio.run(run())


def test_multipart_task_cancellation_aborts_upload() -> None:
    with FakeS3Server() as server:
        server.delay_seconds = 0.05
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def stream() -> AsyncIterator[bytes]:
            for index in range(20):
                yield bytes([index]) * 4

        async def run() -> None:
            task = asyncio.create_task(provider.write_stream(KEY, stream()))
            deadline = asyncio.get_running_loop().time() + 5.0
            while not _uploaded_part_requests(server):
                if asyncio.get_running_loop().time() > deadline:
                    task.cancel()
                    raise AssertionError("multipart upload did not start in time")
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert server.in_progress_uploads == {}
            deletes = [
                record for record in server.requests if record.method == "DELETE"
            ]
            assert len(deletes) == 1
            assert deletes[0].status == 204
            assert ("test-bucket", f"pda/{KEY}") not in server.objects
            await provider.aclose()

        asyncio.run(run())


def test_multipart_streams_parts_before_source_finishes() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=8, part_size=8)
        observed: list[tuple[int, bool]] = []
        finished = False

        async def stream() -> AsyncIterator[bytes]:
            nonlocal finished
            yield b"a" * 8
            yield b"b" * 8
            parts = [
                record
                for record in _uploaded_part_requests(server)
                if "partNumber=1" in record.query
            ]
            observed.append((len(parts), finished))
            yield b"c" * 8
            finished = True

        async def run() -> None:
            await provider.write_stream(KEY, stream())
            await provider.aclose()

        asyncio.run(run())

        assert observed
        assert observed[0][0] >= 1
        assert observed[0][1] is False
        assert finished is True
        assert server.objects[("test-bucket", f"pda/{KEY}")][0] == (
            b"a" * 8 + b"b" * 8 + b"c" * 8
        )


def test_multipart_part_limit_raises_too_large_and_aborts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(s3_module, "_MAX_MULTIPART_PARTS", 2)
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> None:
            await provider.write(KEY, b"original")
            server.requests.clear()
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            assert error.value.code == "too_large"
            assert await provider.read_bytes(KEY, max_bytes=64) == b"original"
            assert server.in_progress_uploads == {}
            part_requests = [
                record
                for record in server.requests
                if record.method == "PUT" and "partNumber" in record.query
            ]
            assert len(part_requests) == 2
            deletes = [
                record for record in server.requests if record.method == "DELETE"
            ]
            assert len(deletes) == 1
            assert deletes[0].status == 204
            await provider.aclose()

        asyncio.run(run())


def test_write_stream_oserror_maps_to_retryable_unavailable() -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def small_failing() -> AsyncIterator[bytes]:
            yield b"aaaa"
            raise OSError("synthetic read failure")

        async def large_failing() -> AsyncIterator[bytes]:
            yield b"aaaa"
            yield b"bbbb"
            raise OSError("synthetic read failure")

        async def run() -> None:
            for stream in (small_failing, large_failing):
                with pytest.raises(FileStorageError) as error:
                    await provider.write_stream(KEY, stream())
                assert error.value.code == "unavailable"
                assert error.value.retryable is True
                assert server.in_progress_uploads == {}
            assert server.objects == {}
            await provider.aclose()

        asyncio.run(run())


@pytest.mark.parametrize(
    "failure_filter",
    ["POST?uploads", "PUT?partNumber=1", "POST?uploadId"],
)
def test_multipart_errors_do_not_leak_secrets(
    failure_filter: str, caplog: pytest.LogCaptureFixture
) -> None:
    with FakeS3Server() as server:
        provider = _multipart_provider(server, threshold=4, part_size=4)

        async def run() -> FileStorageError:
            server.fail_next.append((failure_filter, 503))
            with pytest.raises(FileStorageError) as error:
                await provider.write(KEY, b"0123456789ab")
            await provider.aclose()
            return error.value

        with caplog.at_level(logging.DEBUG):
            error = asyncio.run(run())

        assert error.code == "unavailable"
        _assert_no_secret_leak(
            error,
            caplog,
            secret=server.secret_access_key,
            access_key_id=server.access_key_id,
        )
        assert server.in_progress_uploads == {}
