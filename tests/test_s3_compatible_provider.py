"""S3-compatible FileStorageProvider configuration and behavior (ADR-041)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from fake_s3_server import FakeS3Server, make_test_ssl_context
from pda_file_storage import (
    FileStorageError,
    S3CompatibleConfig,
    S3CompatibleProvider,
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
