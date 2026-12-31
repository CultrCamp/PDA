"""SSRF-safe destination validation and pinned network transports (SECURITY, #21, #313)."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpcore2
import httpx2

type IPResolver = Callable[[str, int], Awaitable[set[str]]]
type ChannelKind = Literal["smtp", "webhook", "mqtt"]

_MAX_URL_LENGTH = 2048

_ALWAYS_BLOCKED_HOSTS = frozenset(
    {"metadata.google.internal", "metadata", "instance-data"}
)
_METADATA_V4 = (ipaddress.ip_network("100.100.100.200/32"),)
_METADATA_V6 = (ipaddress.ip_network("fd00:ec2::254/128"),)
_UNSPECIFIED_V4 = (ipaddress.ip_network("0.0.0.0/8"),)
_RESERVED_V4 = (ipaddress.ip_network("240.0.0.0/4"),)
_LOOPBACK_V4 = (ipaddress.ip_network("127.0.0.0/8"),)
_LOOPBACK_V6 = (ipaddress.ip_network("::1/128"),)
_CGNAT_V4 = (ipaddress.ip_network("100.64.0.0/10"),)
_PRIVATE_V4 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_PRIVATE_V6 = (ipaddress.ip_network("fc00::/7"),)
_NAT64_WELL_KNOWN_V6 = (ipaddress.ip_network("64:ff9b::/96"),)
_NAT64_LOCAL_USE_V6 = (ipaddress.ip_network("64:ff9b:1::/48"),)

_WEBHOOK_PORTS = frozenset({443})
_WEBHOOK_HTTP_PORTS = frozenset({80})
_SMTP_PORTS = frozenset({25, 465, 587})
_MQTT_PORTS = frozenset({1883, 8883})

_REDACTIONS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [redacted]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@"), r"\1[redacted]@"),
    (
        re.compile(
            r"(?i)\b(password|passwd|token|secret|api[_-]?key|authorization)"
            r"\s*([:=])\s*\S+"
        ),
        r"\1\2[redacted]",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]+"), "[redacted]"),
    (re.compile(r"\b[A-Za-z0-9_-]{24,}\b"), "[redacted]"),
)


class UnsafeDestinationError(ValueError):
    """A destination was rejected by the SSRF / destination policy."""

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True, slots=True)
class ValidatedDestination:
    host: str
    port: int
    pinned_ip: str
    addresses: tuple[str, ...]
    scheme: str | None = None
    path: str | None = None
    url: str | None = None
    allow_private_network: bool = False


def _normalize_host(value: str) -> str:
    """Normalize a hostname; an empty value means "not configured"."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    cleaned = cleaned.lower().rstrip(".")
    if not cleaned or len(cleaned) > 253:
        raise ValueError("invalid host")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("invalid host")
    if any(ch in cleaned for ch in "/@?#\\"):
        raise ValueError("invalid host")
    if "%" in cleaned:
        raise ValueError("invalid host")
    return cleaned


def redact_error_text(text: str) -> str:
    """Remove credentials and secret-like tokens from error text."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    for pattern, replacement in _REDACTIONS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:300]


def _unwrap_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if _in_networks(ip, _NAT64_WELL_KNOWN_V6):
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _in_networks(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    return any(ip in network for network in networks)


def _nat64_local_use_embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address:
    """Extract the RFC 6052 embedded IPv4 address from ``64:ff9b:1::/48``."""
    value = int(ip)
    high = (value >> 64) & 0xFFFF
    low = (value >> 40) & 0xFFFF
    return ipaddress.IPv4Address((high << 16) | low)


def _validate_nat64_local_use(
    ip: ipaddress.IPv6Address, *, allow_private_network: bool
) -> None:
    embedded = _nat64_local_use_embedded_ipv4(ip)
    if _in_networks(embedded, _METADATA_V4):
        raise UnsafeDestinationError("metadata_blocked", "metadata address is blocked")
    if embedded.is_link_local:
        raise UnsafeDestinationError(
            "link_local_blocked", "link-local address is blocked"
        )
    if embedded.is_unspecified or _in_networks(embedded, _UNSPECIFIED_V4):
        raise UnsafeDestinationError(
            "unspecified_blocked", "unspecified address is blocked"
        )
    if embedded.is_multicast:
        raise UnsafeDestinationError(
            "multicast_blocked", "multicast address is blocked"
        )
    if not allow_private_network:
        raise UnsafeDestinationError(
            "private_network_blocked", "private network address is blocked"
        )


def _is_private_or_loopback(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv4Address):
        return (
            ip.is_loopback
            or ip.is_private
            or _in_networks(ip, _LOOPBACK_V4)
            or _in_networks(ip, _CGNAT_V4)
            or _in_networks(ip, _PRIVATE_V4)
        )
    return (
        ip.is_loopback
        or ip.is_private
        or _in_networks(ip, _LOOPBACK_V6)
        or _in_networks(ip, _PRIVATE_V6)
    )


def _validate_ip(
    address: str,
    *,
    allow_private_network: bool,
    require_private: bool = False,
) -> str:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        raise UnsafeDestinationError(
            "invalid_address", "resolved address is not an IP address"
        ) from None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.teredo is not None:
        raise UnsafeDestinationError("reserved_blocked", "teredo address is blocked")
    if isinstance(parsed, ipaddress.IPv6Address) and _in_networks(
        parsed, _NAT64_LOCAL_USE_V6
    ):
        _validate_nat64_local_use(parsed, allow_private_network=allow_private_network)
        return str(parsed)
    ip = _unwrap_ip(parsed)

    if isinstance(ip, ipaddress.IPv4Address):
        metadata = _in_networks(ip, _METADATA_V4)
        link_local = ip.is_link_local
        unspecified = ip.is_unspecified or _in_networks(ip, _UNSPECIFIED_V4)
        multicast = ip.is_multicast
        reserved = ip.is_reserved or _in_networks(ip, _RESERVED_V4)
    else:
        metadata = _in_networks(ip, _METADATA_V6)
        link_local = ip.is_link_local
        unspecified = ip.is_unspecified
        multicast = ip.is_multicast
        reserved = ip.is_reserved

    if metadata:
        raise UnsafeDestinationError("metadata_blocked", "metadata address is blocked")
    if link_local:
        raise UnsafeDestinationError(
            "link_local_blocked", "link-local address is blocked"
        )
    if unspecified:
        raise UnsafeDestinationError(
            "unspecified_blocked", "unspecified address is blocked"
        )
    if multicast:
        raise UnsafeDestinationError(
            "multicast_blocked", "multicast address is blocked"
        )

    if isinstance(ip, ipaddress.IPv4Address):
        loopback = ip.is_loopback or _in_networks(ip, _LOOPBACK_V4)
        cgnat = _in_networks(ip, _CGNAT_V4)
        private = ip.is_private or _in_networks(ip, _PRIVATE_V4)
    else:
        loopback = ip.is_loopback or _in_networks(ip, _LOOPBACK_V6)
        cgnat = False
        private = ip.is_private or _in_networks(ip, _PRIVATE_V6)

    # Python may report loopback addresses as reserved; handle loopback first.
    if loopback:
        if not allow_private_network:
            raise UnsafeDestinationError(
                "loopback_blocked", "loopback address is blocked"
            )
        return str(ip)
    if reserved:
        raise UnsafeDestinationError("reserved_blocked", "reserved address is blocked")
    if cgnat and not allow_private_network:
        raise UnsafeDestinationError("cgnat_blocked", "CGNAT address is blocked")
    if private and not allow_private_network:
        raise UnsafeDestinationError(
            "private_network_blocked", "private network address is blocked"
        )

    if require_private and not (cgnat or private):
        raise UnsafeDestinationError(
            "public_http_not_allowed",
            "plaintext HTTP is only allowed for private or loopback targets",
        )
    return str(ip)


def _ip_sort_key(address: str) -> tuple[int, int]:
    parsed = ipaddress.ip_address(address)
    return (parsed.version, int(parsed))


def _format_authority(host: str, port: int, scheme: str) -> str:
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    default_port = 443 if scheme == "https" else 80
    if port == default_port:
        return host_part
    return f"{host_part}:{port}"


def _is_blocked_hostname(host: str) -> bool:
    if host in _ALWAYS_BLOCKED_HOSTS:
        return True
    return host.endswith((".metadata.google.internal", ".instance-data"))


def _is_localhost(host: str) -> bool:
    return host == "localhost" or host.endswith(".localhost")


def _parse_ip_literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


async def _default_resolve(host: str, port: int) -> set[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise UnsafeDestinationError(
            "dns_resolution_failed", "host could not be resolved"
        ) from None
    return {str(info[4][0]) for info in infos}


class SafeDestinationValidator:
    """Validates URLs and SMTP/MQTT hosts against SSRF policy."""

    def __init__(
        self,
        extra_allowed_ports: Iterable[int] = (),
        resolve_ips: IPResolver | None = None,
    ) -> None:
        ports: list[int] = []
        for port in extra_allowed_ports:
            if isinstance(port, bool) or not isinstance(port, int):
                raise ValueError(  # noqa: TRY004
                    "extra_allowed_ports must contain integers"
                )
            if not 1 <= port <= 65535:
                raise ValueError("extra_allowed_ports port out of range")
            ports.append(port)
        self._extra_ports = frozenset(ports)
        self._resolve_ips = resolve_ips

    async def _resolve(self, host: str, port: int) -> set[str]:
        literal = _parse_ip_literal(host)
        if literal is not None:
            return {literal}
        if self._resolve_ips is not None:
            try:
                return set(await self._resolve_ips(host, port))
            except UnsafeDestinationError:
                raise
            except Exception:  # noqa: BLE001 - resolver errors are untrusted
                raise UnsafeDestinationError(
                    "dns_resolution_failed", "host could not be resolved"
                ) from None
        return await _default_resolve(host, port)

    async def validate_url(
        self, url: str, *, allow_private_network: bool = False
    ) -> ValidatedDestination:
        cleaned = url.strip()
        if not cleaned or len(cleaned) > _MAX_URL_LENGTH:
            raise UnsafeDestinationError("invalid_url", "invalid webhook URL")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise UnsafeDestinationError(
                "control_chars_not_allowed", "URL contains control characters"
            )
        if "\\" in cleaned:
            raise UnsafeDestinationError("invalid_url", "invalid webhook URL")
        try:
            parts = urlsplit(cleaned)
        except ValueError:
            raise UnsafeDestinationError("invalid_url", "invalid webhook URL") from None
        scheme = parts.scheme.lower()
        if scheme not in {"https", "http"}:
            raise UnsafeDestinationError("invalid_scheme", "webhook URL must use https")
        if (
            parts.username is not None
            or parts.password is not None
            or "@" in parts.netloc
        ):
            raise UnsafeDestinationError(
                "userinfo_not_allowed", "webhook URL must not contain credentials"
            )
        if parts.query or "?" in cleaned:
            raise UnsafeDestinationError(
                "query_not_allowed", "webhook URL must not contain a query"
            )
        if parts.fragment or "#" in cleaned:
            raise UnsafeDestinationError(
                "fragment_not_allowed", "webhook URL must not contain a fragment"
            )
        if not parts.hostname:
            raise UnsafeDestinationError("invalid_host", "webhook URL needs a hostname")
        if any(ord(ch) > 0x7E for ch in parts.hostname):
            raise UnsafeDestinationError("invalid_host", "hostname must be ASCII")
        try:
            host = _normalize_host(parts.hostname)
        except ValueError:
            raise UnsafeDestinationError("invalid_host", "invalid hostname") from None
        if _is_blocked_hostname(host):
            raise UnsafeDestinationError("metadata_blocked", "metadata host is blocked")
        if _is_localhost(host) and not allow_private_network:
            raise UnsafeDestinationError("loopback_blocked", "loopback host is blocked")
        try:
            port = parts.port
        except ValueError:
            raise UnsafeDestinationError(
                "port_not_allowed", "invalid URL port"
            ) from None
        if scheme == "https":
            port = 443 if port is None else port
            allowed_ports = _WEBHOOK_PORTS | self._extra_ports
        else:
            if not allow_private_network:
                raise UnsafeDestinationError(
                    "insecure_scheme",
                    "webhook URL must use https unless private networking is allowed",
                )
            port = 80 if port is None else port
            allowed_ports = _WEBHOOK_HTTP_PORTS | self._extra_ports
        if port not in allowed_ports:
            raise UnsafeDestinationError(
                "port_not_allowed", "port is not allowed for webhook destinations"
            )

        resolved = await self._resolve(host, port)
        validated: list[str] = []
        for address in sorted(resolved):
            validated.append(
                _validate_ip(
                    address,
                    allow_private_network=allow_private_network,
                    require_private=scheme == "http",
                )
            )
        if not validated:
            raise UnsafeDestinationError(
                "dns_no_addresses", "host resolved to no addresses"
            )
        validated.sort(key=_ip_sort_key)
        path = parts.path or "/"
        authority = _format_authority(host, port, scheme)
        normalized_url = f"{scheme}://{authority}{path}"
        return ValidatedDestination(
            host=host,
            port=port,
            pinned_ip=validated[0],
            addresses=tuple(validated),
            scheme=scheme,
            path=path,
            url=normalized_url,
            allow_private_network=allow_private_network,
        )

    async def validate_host(
        self,
        host: str,
        port: int,
        *,
        kind: ChannelKind,
        allow_private_network: bool = False,
        tls: bool = True,
        has_credentials: bool = False,
    ) -> ValidatedDestination:
        try:
            normalized = _normalize_host(host)
        except ValueError:
            raise UnsafeDestinationError("invalid_host", "invalid hostname") from None
        if not normalized:
            raise UnsafeDestinationError("invalid_host", "hostname is required")
        if any(ord(ch) > 0x7E for ch in normalized):
            raise UnsafeDestinationError("invalid_host", "hostname must be ASCII")
        if _is_blocked_hostname(normalized):
            raise UnsafeDestinationError("metadata_blocked", "metadata host is blocked")
        if _is_localhost(normalized) and not allow_private_network:
            raise UnsafeDestinationError("loopback_blocked", "loopback host is blocked")
        if isinstance(port, bool) or not isinstance(port, int):
            raise UnsafeDestinationError("port_not_allowed", "invalid port")
        if not 1 <= port <= 65535:
            raise UnsafeDestinationError("port_not_allowed", "invalid port")
        base_ports = {
            "smtp": _SMTP_PORTS,
            "mqtt": _MQTT_PORTS,
            "webhook": _WEBHOOK_PORTS,
        }[kind]
        if port not in (base_ports | self._extra_ports):
            raise UnsafeDestinationError(
                "port_not_allowed", f"port is not allowed for {kind}"
            )
        if has_credentials and not tls:
            raise UnsafeDestinationError(
                "credentials_require_tls", "credentials require TLS"
            )
        if not tls and not allow_private_network:
            raise UnsafeDestinationError(
                "plaintext_requires_private_network",
                "plaintext transport requires private network opt-in",
            )

        resolved = await self._resolve(normalized, port)
        validated: list[str] = []
        for address in sorted(resolved):
            validated.append(
                _validate_ip(
                    address,
                    allow_private_network=allow_private_network,
                )
            )
        if not validated:
            raise UnsafeDestinationError(
                "dns_no_addresses", "host resolved to no addresses"
            )
        validated.sort(key=_ip_sort_key)
        return ValidatedDestination(
            host=normalized,
            port=port,
            pinned_ip=validated[0],
            addresses=tuple(validated),
            allow_private_network=allow_private_network,
        )


async def validate_url(
    url: str,
    *,
    allow_private_network: bool = False,
    extra_allowed_ports: Iterable[int] = (),
    resolve_ips: IPResolver | None = None,
) -> ValidatedDestination:
    validator = SafeDestinationValidator(
        extra_allowed_ports=extra_allowed_ports, resolve_ips=resolve_ips
    )
    return await validator.validate_url(
        url, allow_private_network=allow_private_network
    )


async def validate_host(
    host: str,
    port: int,
    *,
    kind: ChannelKind,
    allow_private_network: bool = False,
    tls: bool = True,
    has_credentials: bool = False,
    extra_allowed_ports: Iterable[int] = (),
    resolve_ips: IPResolver | None = None,
) -> ValidatedDestination:
    validator = SafeDestinationValidator(
        extra_allowed_ports=extra_allowed_ports, resolve_ips=resolve_ips
    )
    return await validator.validate_host(
        host,
        port,
        kind=kind,
        allow_private_network=allow_private_network,
        tls=tls,
        has_credentials=has_credentials,
    )


class PinnedNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Connects TCP only to pre-validated pinned IPs for one destination."""

    def __init__(
        self,
        *,
        pinned_ip: str | None = None,
        addresses: Iterable[str] | None = None,
        expected_host: str,
        expected_port: int,
        inner: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        candidates: list[str] = []
        if pinned_ip is not None:
            candidates.append(pinned_ip)
        if addresses is not None:
            candidates.extend(addresses)
        deduped = tuple(dict.fromkeys(candidates))
        if not deduped:
            raise ValueError("pinned destination requires at least one address")
        self._addresses = deduped
        self._expected_host = expected_host.strip().lower().rstrip(".")
        self._expected_port = expected_port
        self._inner = inner or httpcore2.AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        normalized = host.strip().lower().rstrip(".")
        if normalized != self._expected_host or port != self._expected_port:
            raise httpcore2.ConnectError(
                "connection target does not match pinned destination"
            )
        last_error: Exception | None = None
        for address in self._addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (
                httpcore2.ConnectError,
                httpcore2.ConnectTimeout,
                OSError,
                TimeoutError,
            ) as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class PinnedTransport(httpx2.AsyncHTTPTransport):
    """httpx2 transport whose TCP connection is pinned to validated IPs."""

    def __init__(
        self,
        *,
        pinned_ip: str,
        host: str,
        port: int,
        addresses: Iterable[str] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(verify=True, trust_env=False)
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=(
                ssl_context if ssl_context is not None else ssl.create_default_context()
            ),
            http1=True,
            http2=False,
            network_backend=PinnedNetworkBackend(
                pinned_ip=pinned_ip,
                addresses=addresses,
                expected_host=host,
                expected_port=port,
            ),
        )


async def open_pinned_socket(
    pinned_ip: str,
    port: int,
    *,
    timeout: float | None = None,
) -> socket.socket:
    """Open a connected, non-blocking TCP socket to a validated IP."""
    parsed = ipaddress.ip_address(pinned_ip)
    family = socket.AF_INET6 if parsed.version == 6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setblocking(False)
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(loop.sock_connect(sock, (str(parsed), port)), timeout)
    except BaseException:
        sock.close()
        raise
    return sock


async def open_pinned_stream(
    *,
    host: str,
    pinned_ip: str,
    port: int,
    tls: bool = True,
    timeout: float | None = None,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open an asyncio stream to the pinned IP, using ``host`` for TLS SNI."""
    ssl_context = ssl.create_default_context() if tls else None
    coroutine = asyncio.open_connection(
        host=pinned_ip,
        port=port,
        ssl=ssl_context,
        server_hostname=host if tls else None,
    )
    return await asyncio.wait_for(coroutine, timeout)


__all__ = [
    "ChannelKind",
    "IPResolver",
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
]
