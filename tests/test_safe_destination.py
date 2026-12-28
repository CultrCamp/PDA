"""Seam S1: safe destination validation, SSRF policy, pinned transports, redaction."""

from __future__ import annotations

import asyncio
from typing import cast

import httpcore2
import pytest

from pda_notifications.channels.safe_destination import (
    PinnedNetworkBackend,
    SafeDestinationValidator,
    UnsafeDestinationError,
    open_pinned_socket,
    open_pinned_stream,
    redact_error_text,
)


def _resolver(mapping: dict[str, set[str]]):
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping.get(host, {"93.184.216.34"}))

    return resolve


def _validator(
    mapping: dict[str, set[str]] | None = None, *, extra_ports: tuple[int, ...] = ()
) -> SafeDestinationValidator:
    return SafeDestinationValidator(
        extra_allowed_ports=extra_ports,
        resolve_ips=_resolver(mapping or {}),
    )


async def _expect_unsafe(
    coro, expected_code: str | None = None
) -> UnsafeDestinationError:
    try:
        await coro
    except UnsafeDestinationError as exc:
        if expected_code is not None:
            assert exc.code == expected_code, exc.code
        return exc
    raise AssertionError("unsafe destination was accepted")


@pytest.mark.parametrize(
    "host",
    [
        "169.254.169.254",
        "100.100.100.200",
        "0.0.0.0",
        "0.1.2.3",
        "224.0.0.1",
        "240.0.0.1",
        "fe80::1",
        "fd00:ec2::254",
        "::ffff:169.254.169.254",
        "2002:a9fe:a9fe::",
        "::",
        "ff02::1",
    ],
)
def test_always_blocked_ips_are_rejected_even_with_private_opt_in(host: str) -> None:
    validator = _validator()

    async def run() -> None:
        await _expect_unsafe(
            validator.validate_host(
                host,
                587,
                kind="smtp",
                allow_private_network=True,
                tls=True,
            )
        )

    asyncio.run(run())


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.10",
        "100.64.0.1",
        "::1",
        "fc00::1",
        "::ffff:10.0.0.1",
    ],
)
def test_private_loopback_and_cgnat_blocked_by_default(host: str) -> None:
    validator = _validator()

    async def run() -> None:
        await _expect_unsafe(validator.validate_host(host, 587, kind="smtp", tls=True))
        allowed = await validator.validate_host(
            host,
            587,
            kind="smtp",
            allow_private_network=True,
            tls=True,
        )
        assert allowed.pinned_ip

    asyncio.run(run())


@pytest.mark.parametrize(
    ("url", "expected_code"),
    [
        ("https://[64:ff9b::a9fe:a9fe]/", "link_local_blocked"),
        ("https://[64:ff9b::7f00:1]/", "loopback_blocked"),
        ("https://[64:ff9b:1::1]/", "unspecified_blocked"),
    ],
)
def test_nat64_prefixes_are_rejected(url: str, expected_code: str) -> None:
    validator = _validator()

    async def run() -> None:
        await _expect_unsafe(validator.validate_url(url), expected_code)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("url", "expected_code"),
    [
        ("https://[64:ff9b:1:6464:64:c800::]/", "metadata_blocked"),
        ("https://[64:ff9b:1:a9fe:0:100::]/", "link_local_blocked"),
        ("https://[64:ff9b:1:e000:0:100::]/", "multicast_blocked"),
    ],
)
def test_local_use_nat64_blocks_embedded_special_ipv4_with_private_opt_in(
    url: str, expected_code: str
) -> None:
    validator = _validator()

    async def run() -> None:
        await _expect_unsafe(
            validator.validate_url(url, allow_private_network=True), expected_code
        )

    asyncio.run(run())


def test_local_use_nat64_private_target_allowed_with_private_opt_in() -> None:
    validator = _validator()

    async def run() -> None:
        dest = await validator.validate_url(
            "https://[64:ff9b:1:a00:0:100::]/", allow_private_network=True
        )
        assert dest.pinned_ip == "64:ff9b:1:a00:0:100::"

    asyncio.run(run())


def test_metadata_hostnames_are_blocked_before_resolution() -> None:
    validator = _validator()

    async def run() -> None:
        for host in ("metadata.google.internal", "metadata", "instance-data"):
            await _expect_unsafe(
                validator.validate_host(host, 443, kind="smtp", tls=True),
                "metadata_blocked",
            )
        await _expect_unsafe(
            validator.validate_url("https://metadata.google.internal/x"),
            "metadata_blocked",
        )

    asyncio.run(run())


def test_webhook_url_rules_https_private_http_and_ports() -> None:
    validator = _validator({"hooks.example.test": {"93.184.216.34"}})
    private_validator = _validator({"hooks.example.test": {"10.0.0.5"}})
    extra_validator = _validator(
        {"hooks.example.test": {"93.184.216.34"}}, extra_ports=(8443,)
    )

    async def run() -> None:
        dest = await validator.validate_url("https://hooks.example.test/hook")
        assert dest.scheme == "https"
        assert dest.port == 443
        assert dest.host == "hooks.example.test"
        assert dest.pinned_ip == "93.184.216.34"
        assert dest.url == "https://hooks.example.test/hook"

        await _expect_unsafe(
            validator.validate_url("https://user:pass@hooks.example.test/hook"),
            "userinfo_not_allowed",
        )
        await _expect_unsafe(
            validator.validate_url("https://hooks.example.test/hook?token=1"),
            "query_not_allowed",
        )
        await _expect_unsafe(
            validator.validate_url("https://hooks.example.test/hook#frag"),
            "fragment_not_allowed",
        )
        await _expect_unsafe(
            validator.validate_url("https://hooks.example.test/ho\nok"),
            "control_chars_not_allowed",
        )
        await _expect_unsafe(
            validator.validate_url("http://hooks.example.test/hook"),
            "insecure_scheme",
        )
        await _expect_unsafe(
            validator.validate_url("https://hooks.example.test:8443/hook"),
            "port_not_allowed",
        )
        extra = await extra_validator.validate_url(
            "https://hooks.example.test:8443/hook"
        )
        assert extra.port == 8443

        private_http = await private_validator.validate_url(
            "http://hooks.example.test/hook", allow_private_network=True
        )
        assert private_http.scheme == "http"
        assert private_http.port == 80
        assert private_http.pinned_ip == "10.0.0.5"

        await _expect_unsafe(
            validator.validate_url(
                "http://hooks.example.test/hook", allow_private_network=True
            ),
            "public_http_not_allowed",
        )
        await _expect_unsafe(
            validator.validate_url("https://localhost/hook"),
            "loopback_blocked",
        )

    asyncio.run(run())


def test_webhook_private_https_blocked_by_default_and_allowed_on_opt_in() -> None:
    validator = _validator({"internal.example.test": {"10.1.2.3"}})

    async def run() -> None:
        await _expect_unsafe(
            validator.validate_url("https://internal.example.test/hook"),
            "private_network_blocked",
        )
        dest = await validator.validate_url(
            "https://internal.example.test/hook",
            allow_private_network=True,
        )
        assert dest.pinned_ip == "10.1.2.3"

    asyncio.run(run())


def test_validate_host_port_and_tls_rules() -> None:
    validator = _validator()
    extra = _validator(extra_ports=(2525,))

    async def run() -> None:
        for kind, port in (
            ("smtp", 25),
            ("smtp", 465),
            ("smtp", 587),
            ("mqtt", 1883),
            ("mqtt", 8883),
        ):
            dest = await validator.validate_host(
                "93.184.216.34", port, kind=kind, tls=True
            )
            assert dest.port == port
        await _expect_unsafe(
            validator.validate_host("93.184.216.34", 2525, kind="smtp", tls=True),
            "port_not_allowed",
        )
        allowed = await extra.validate_host(
            "93.184.216.34", 2525, kind="smtp", tls=True
        )
        assert allowed.port == 2525
        await _expect_unsafe(
            validator.validate_host("93.184.216.34", 587, kind="smtp", tls=False),
            "plaintext_requires_private_network",
        )
        await _expect_unsafe(
            validator.validate_host(
                "93.184.216.34",
                587,
                kind="smtp",
                allow_private_network=True,
                tls=False,
                has_credentials=True,
            ),
            "credentials_require_tls",
        )
        plain = await validator.validate_host(
            "93.184.216.34",
            1883,
            kind="mqtt",
            allow_private_network=True,
            tls=False,
        )
        assert plain.port == 1883

    asyncio.run(run())


def test_pinned_network_backend_only_connects_to_pinned_ip() -> None:
    class FakeInner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: object = None,
        ) -> object:
            del timeout, local_address, socket_options
            self.calls.append((host, port))
            return object()

        async def sleep(self, seconds: float) -> None:
            del seconds

    inner = FakeInner()
    backend = PinnedNetworkBackend(
        pinned_ip="93.184.216.34",
        expected_host="hooks.example.test",
        expected_port=443,
        inner=cast(httpcore2.AsyncNetworkBackend, inner),
    )

    async def run() -> None:
        await backend.connect_tcp("hooks.example.test", 443)
        assert inner.calls == [("93.184.216.34", 443)]
        with pytest.raises(httpcore2.ConnectError):
            await backend.connect_tcp("evil.example.test", 443)
        with pytest.raises(httpcore2.ConnectError):
            await backend.connect_tcp("hooks.example.test", 444)

    asyncio.run(run())


def test_pinned_network_backend_fails_over_across_verified_addresses() -> None:
    class FailoverInner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: object = None,
        ) -> object:
            del timeout, local_address, socket_options
            self.calls.append((host, port))
            if host == "93.184.216.34":
                raise httpcore2.ConnectError("first address unreachable")
            return object()

        async def sleep(self, seconds: float) -> None:
            del seconds

    inner = FailoverInner()
    backend = PinnedNetworkBackend(
        addresses=("93.184.216.34", "93.184.216.35"),
        expected_host="hooks.example.test",
        expected_port=443,
        inner=cast(httpcore2.AsyncNetworkBackend, inner),
    )

    async def run() -> None:
        stream = await backend.connect_tcp("hooks.example.test", 443)
        assert stream is not None
        assert inner.calls == [
            ("93.184.216.34", 443),
            ("93.184.216.35", 443),
        ]

    asyncio.run(run())


def test_pinned_network_backend_raises_when_all_verified_addresses_fail() -> None:
    class FailingInner:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: object = None,
        ) -> object:
            del timeout, local_address, socket_options
            self.calls.append((host, port))
            raise httpcore2.ConnectError(f"unreachable: {host}")

        async def sleep(self, seconds: float) -> None:
            del seconds

    inner = FailingInner()
    backend = PinnedNetworkBackend(
        pinned_ip="93.184.216.34",
        addresses=("93.184.216.35", "93.184.216.34"),
        expected_host="hooks.example.test",
        expected_port=443,
        inner=cast(httpcore2.AsyncNetworkBackend, inner),
    )

    async def run() -> None:
        with pytest.raises(httpcore2.ConnectError, match="93.184.216.35"):
            await backend.connect_tcp("hooks.example.test", 443)
        assert inner.calls == [
            ("93.184.216.34", 443),
            ("93.184.216.35", 443),
        ]

    asyncio.run(run())


def test_redact_error_text_strips_tokens_and_userinfo() -> None:
    raw = (
        "Authorization: Bearer secret-token-123 "
        "https://user:pass@hooks.example.test/x "
        "password=hunter2 sk-abcdefghijklmnop\n" + "x" * 500
    )
    redacted = redact_error_text(raw)
    assert "secret-token-123" not in redacted
    assert "user:pass" not in redacted
    assert "hunter2" not in redacted
    assert "sk-abcdefghijklmnop" not in redacted
    assert "[redacted]" in redacted
    assert "\n" not in redacted
    assert len(redacted) <= 300


def test_open_pinned_socket_and_stream_connect_to_pinned_ip() -> None:
    async def run() -> None:
        async def handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                data = await reader.read(100)
                writer.write(b"echo:" + data)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            sock = await open_pinned_socket("127.0.0.1", port, timeout=2)
            sock.close()

            reader, writer = await open_pinned_stream(
                host="localhost",
                pinned_ip="127.0.0.1",
                port=port,
                tls=False,
                timeout=2,
            )
            writer.write(b"hi")
            await writer.drain()
            data = await asyncio.wait_for(reader.readexactly(7), 2)
            assert data == b"echo:hi"
            writer.close()
            await writer.wait_closed()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_shared_safe_destination_module_reexports_are_identical() -> None:
    from pda_notifications.channels import safe_destination as notification_module
    from pda_security import safe_destination as security_module

    for name in (
        "PinnedNetworkBackend",
        "PinnedTransport",
        "SafeDestinationValidator",
        "UnsafeDestinationError",
        "ValidatedDestination",
        "open_pinned_socket",
        "open_pinned_stream",
        "redact_error_text",
        "validate_host",
        "validate_url",
    ):
        assert getattr(notification_module, name) is getattr(security_module, name)
