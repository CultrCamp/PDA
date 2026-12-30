"""Shared server-side HTTP safety and response helpers for provider adapters."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import ssl
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import httpcore2
import httpx2

from pda_providers.llm import LLMEndpointBlocked

type IPResolver = Callable[[str], set[str]]
type SecretSupplier = Callable[[], str | None]

_ERROR_BODY_LIMIT = 4096
_REDACTIONS = (
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]+"), "[redacted]"),
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "[redacted]"),
)

_ALWAYS_BLOCKED_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "instance-data",
    }
)
_ALWAYS_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("::/128"),
)


def redact(text: str, terms: tuple[str, ...] = ()) -> str:
    for term in terms:
        if len(term) >= 2:
            text = text.replace(term, "[redacted]")
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text[:300]


def error_message(body: bytes) -> str | None:
    try:
        parsed = json.loads(body)
    except ValueError, UnicodeDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    error = parsed.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    message = parsed.get("message")
    return message if isinstance(message, str) else None


async def read_bounded(response: httpx2.Response) -> bytes:
    data = bytearray()
    async for chunk in response.aiter_bytes():
        remaining = _ERROR_BODY_LIMIT - len(data)
        if remaining <= 0:
            break
        data.extend(chunk[:remaining])
    return bytes(data)


def log_field(value: str) -> str:
    return "".join(char if char.isprintable() else "?" for char in value)[:64]


def _is_always_blocked_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_always_blocked_ip(ip.ipv4_mapped)
    return (
        ip.is_multicast
        or ip.is_unspecified
        or ip.is_link_local
        or any(ip in net for net in _ALWAYS_BLOCKED_NETWORKS)
    )


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _validate_resolved_ips(resolved: Iterable[str]) -> str:
    validated: list[str] = []
    for addr in resolved:
        resolved_ip = _parse_ip(addr)
        if resolved_ip is None or _is_always_blocked_ip(resolved_ip):
            raise LLMEndpointBlocked("Resolved IP is blocked by SSRF policy")
        validated.append(str(resolved_ip))
    if not validated:
        raise LLMEndpointBlocked(
            "Provider host resolved to no addresses",
            code="endpoint_unresolved",
        )
    return min(validated)


async def resolve_and_validate_host(
    host: str,
    port: int,
    *,
    resolve_ips: IPResolver | None = None,
) -> str:
    """Resolve DNS asynchronously, validate all IPs against SSRF rules, and return one pinned IP."""
    hostname = host.strip().lower().rstrip(".")
    if not hostname or hostname in _ALWAYS_BLOCKED_HOSTS:
        raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")
    ip_literal = _parse_ip(hostname)
    if ip_literal is not None:
        return _validate_resolved_ips([str(ip_literal)])

    if resolve_ips is not None:
        try:
            resolved = resolve_ips(hostname)
        except OSError as exc:
            raise LLMEndpointBlocked(
                "Provider host could not be resolved",
                code="endpoint_unresolved",
            ) from exc
    else:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise LLMEndpointBlocked(
                "Provider host could not be resolved",
                code="endpoint_unresolved",
            ) from exc
        resolved = {str(info[4][0]) for info in infos}
    return _validate_resolved_ips(resolved)


class SSRFSafeNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Pin TCP connections to SSRF-validated IPs to prevent DNS rebinding TOCTOU."""

    def __init__(
        self,
        *,
        inner: httpcore2.AsyncNetworkBackend | None = None,
        resolve_ips: IPResolver | None = None,
    ) -> None:
        self._inner = inner or httpcore2.AutoBackend()
        self._resolve_ips = resolve_ips

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        pinned_ip = await resolve_and_validate_host(
            host,
            port,
            resolve_ips=self._resolve_ips,
        )
        return await self._inner.connect_tcp(
            pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _SSRFSafeTransport(httpx2.AsyncHTTPTransport):
    def __init__(
        self,
        *,
        resolve_ips: IPResolver | None = None,
    ) -> None:
        super().__init__(verify=True, trust_env=False)
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            http1=True,
            http2=False,
            network_backend=SSRFSafeNetworkBackend(
                resolve_ips=resolve_ips,
            ),
        )


def validate_provider_endpoint(
    base_url: str,
    *,
    resolve_ips: IPResolver | None = None,
) -> str:
    """Validate a provider base URL format and SSRF safety."""
    raw = base_url.strip()
    if not raw:
        raise LLMEndpointBlocked("Provider base URL is required")
    parsed = urlsplit(raw)
    if parsed.username or parsed.password:
        raise LLMEndpointBlocked("Provider URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise LLMEndpointBlocked("Provider URL must not contain query or fragment")
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise LLMEndpointBlocked("Provider URL must include a hostname")

    try:
        _ = parsed.port
    except ValueError as exc:
        raise LLMEndpointBlocked("Provider URL contains an invalid port") from exc

    if hostname in _ALWAYS_BLOCKED_HOSTS:
        raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")

    ip_literal = _parse_ip(hostname)
    if ip_literal is not None and _is_always_blocked_ip(ip_literal):
        raise LLMEndpointBlocked("Provider IP is blocked by SSRF policy")

    if parsed.scheme not in {"http", "https"}:
        raise LLMEndpointBlocked("Provider endpoint must use http or https")

    if resolve_ips is not None and ip_literal is None:
        try:
            resolved = resolve_ips(hostname)
        except OSError as exc:
            raise LLMEndpointBlocked(
                "Provider host could not be resolved",
                code="endpoint_unresolved",
            ) from exc
        _validate_resolved_ips(resolved)

    path = parsed.path.rstrip("/")
    netloc = parsed.netloc.lower()
    return f"{parsed.scheme}://{netloc}{path}"
