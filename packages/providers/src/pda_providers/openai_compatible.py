"""OpenAI-compatible HTTP LLM provider adapter (ADR-003, FR-06/09/14)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import socket
import ssl
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpcore2
import httpx2

from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCapabilities,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestActive,
    LLMTextDelta,
    LLMTimeout,
    LLMUsage,
    UnsupportedLLMModel,
)

type IPResolver = Callable[[str], set[str]]
type SecretSupplier = Callable[[], str | None]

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


def _is_always_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_always_blocked_ip(ip.ipv4_mapped)
    return (
        ip.is_multicast
        or ip.is_unspecified
        or ip.is_link_local
        or any(ip in net for net in _ALWAYS_BLOCKED_NETWORKS)
    )


def _is_non_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_non_public_ip(ip.ipv4_mapped)
    return (
        _is_always_blocked_ip(ip) or ip.is_private or ip.is_loopback or ip.is_reserved
    )


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _is_allowlisted_host(
    hostname: str, port: int | None, allowed_local_hosts: frozenset[str]
) -> bool:
    normalized_allowlist = {
        item.strip().lower() for item in allowed_local_hosts if item.strip()
    }
    host_with_port = f"{hostname}:{port}" if port is not None else hostname
    return hostname in normalized_allowlist or host_with_port in normalized_allowlist


def _validate_resolved_ips(resolved: Iterable[str], *, is_allowlisted: bool) -> str:
    validated: list[str] = []
    for addr in resolved:
        resolved_ip = _parse_ip(addr)
        if resolved_ip is None or _is_always_blocked_ip(resolved_ip):
            raise LLMEndpointBlocked("Resolved IP is blocked by SSRF policy")
        if not is_allowlisted and _is_non_public_ip(resolved_ip):
            raise LLMEndpointBlocked("External host resolved to private or loopback IP")
        validated.append(str(resolved_ip))
    if not validated:
        raise LLMEndpointBlocked("Provider host resolved to no addresses")
    return min(validated)


async def resolve_and_validate_host(
    host: str,
    port: int,
    *,
    allowed_local_hosts: frozenset[str] = frozenset(),
    resolve_ips: IPResolver | None = None,
) -> str:
    """Resolve DNS asynchronously, validate all IPs against SSRF rules, and return one pinned IP."""
    hostname = host.strip().lower().rstrip(".")
    if not hostname or hostname in _ALWAYS_BLOCKED_HOSTS:
        raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")
    is_allowlisted = _is_allowlisted_host(hostname, port, allowed_local_hosts)
    ip_literal = _parse_ip(hostname)
    if ip_literal is not None:
        return _validate_resolved_ips([str(ip_literal)], is_allowlisted=is_allowlisted)

    if resolve_ips is not None:
        resolved = resolve_ips(hostname)
    else:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise LLMEndpointBlocked("Provider host could not be resolved") from exc
        resolved = {str(info[4][0]) for info in infos}
    return _validate_resolved_ips(resolved, is_allowlisted=is_allowlisted)


class SSRFSafeNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Pin TCP connections to SSRF-validated IPs to prevent DNS rebinding TOCTOU."""

    def __init__(
        self,
        *,
        allowed_local_hosts: frozenset[str] = frozenset(),
        inner: httpcore2.AsyncNetworkBackend | None = None,
        resolve_ips: IPResolver | None = None,
    ) -> None:
        self._allowed_local_hosts = allowed_local_hosts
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
            allowed_local_hosts=self._allowed_local_hosts,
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
        allowed_local_hosts: frozenset[str],
        resolve_ips: IPResolver | None = None,
    ) -> None:
        super().__init__(verify=True, trust_env=False)
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            http1=True,
            http2=False,
            network_backend=SSRFSafeNetworkBackend(
                allowed_local_hosts=allowed_local_hosts,
                resolve_ips=resolve_ips,
            ),
        )


def validate_provider_endpoint(
    base_url: str,
    *,
    allowed_local_hosts: frozenset[str] = frozenset(),
    resolve_ips: IPResolver | None = None,
) -> str:
    """Validate an OpenAI-compatible base URL against SSRF and scheme rules."""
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
        port = parsed.port
    except ValueError as exc:
        raise LLMEndpointBlocked("Provider URL contains an invalid port") from exc

    if hostname in _ALWAYS_BLOCKED_HOSTS:
        raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")

    ip_literal = _parse_ip(hostname)
    if ip_literal is not None and _is_always_blocked_ip(ip_literal):
        raise LLMEndpointBlocked("Provider IP is blocked by SSRF policy")

    is_allowlisted = _is_allowlisted_host(hostname, port, allowed_local_hosts)

    if is_allowlisted:
        if parsed.scheme not in {"http", "https"}:
            raise LLMEndpointBlocked("Allowlisted provider must use http or https")
    else:
        if parsed.scheme != "https":
            raise LLMEndpointBlocked("External provider endpoints must use HTTPS")
        if hostname == "localhost" or hostname.endswith(
            (".localhost", ".local", ".internal")
        ):
            raise LLMEndpointBlocked(
                "Local or internal host requires explicit allowlist"
            )
        if ip_literal is not None and _is_non_public_ip(ip_literal):
            raise LLMEndpointBlocked(
                "Private or loopback IP requires explicit allowlist"
            )

    if resolve_ips is not None and ip_literal is None:
        _validate_resolved_ips(resolve_ips(hostname), is_allowlisted=is_allowlisted)

    path = parsed.path.rstrip("/")
    netloc = parsed.netloc.lower()
    return f"{parsed.scheme}://{netloc}{path}"


@dataclass(frozen=True, slots=True)
class OpenAICompatibleConfig:
    base_url: str
    timeout_seconds: float = 60.0
    connect_timeout_seconds: float = 10.0
    allowed_local_hosts: frozenset[str] = field(default_factory=frozenset)
    include_stream_usage: bool = True

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        if (
            not math.isfinite(self.connect_timeout_seconds)
            or self.connect_timeout_seconds <= 0
        ):
            raise ValueError("connect_timeout_seconds must be finite and positive")


@dataclass(slots=True)
class _ActiveStream:
    cancelled: bool = False
    response: httpx2.Response | None = None


def _parse_error_code(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str):
            return code
    return None


def _classify_http_error(status_code: int, body: bytes) -> LLMProviderError:
    error_code = _parse_error_code(body)
    if status_code in (401, 403):
        return LLMAuthenticationError("Provider rejected credentials")
    if status_code == 404 or (status_code == 400 and error_code == "model_not_found"):
        return UnsupportedLLMModel("Model is unavailable for text streaming")
    if status_code == 429:
        return LLMRateLimited("Provider rate limit exceeded")
    if status_code in (408, 504):
        return LLMTimeout("Provider request timed out")
    return LLMProviderError(f"Provider returned HTTP {status_code}")


def _extract_usage(payload: dict[str, Any]) -> LLMUsage | None:
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, dict):
        return None
    prompt = raw_usage.get("prompt_tokens")
    completion = raw_usage.get("completion_tokens")
    total = raw_usage.get("total_tokens")
    prompt_int = (
        prompt if isinstance(prompt, int) and not isinstance(prompt, bool) else None
    )
    completion_int = (
        completion
        if isinstance(completion, int) and not isinstance(completion, bool)
        else None
    )
    total_int = (
        total if isinstance(total, int) and not isinstance(total, bool) else None
    )
    if prompt_int is None and completion_int is None and total_int is None:
        return None
    return LLMUsage(
        prompt_tokens=prompt_int,
        completion_tokens=completion_int,
        total_tokens=total_int,
        measured=True,
    )


class OpenAICompatibleLLMProvider:
    """Server-side OpenAI-compatible HTTP provider (`GET /models`, `POST /chat/completions`)."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        api_key_supplier: SecretSupplier,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve_ips: IPResolver | None = None,
    ) -> None:
        self._config = config
        self._api_key_supplier = api_key_supplier
        self._transport = transport
        self._resolve_ips = resolve_ips
        self._base_url = validate_provider_endpoint(
            config.base_url,
            allowed_local_hosts=config.allowed_local_hosts,
            resolve_ips=resolve_ips,
        )
        self._active: dict[UUID, _ActiveStream] = {}

    def __repr__(self) -> str:
        return f"OpenAICompatibleLLMProvider(base_url={self._base_url!r})"

    def _headers(self, *, request_id: UUID | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "pda-ai-companion/1.0",
        }
        api_key = self._api_key_supplier()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if request_id is not None:
            headers["X-Client-Request-Id"] = str(request_id)
        return headers

    def _client(self) -> httpx2.AsyncClient:
        timeout = httpx2.Timeout(
            timeout=self._config.timeout_seconds,
            connect=self._config.connect_timeout_seconds,
        )
        transport = self._transport or _SSRFSafeTransport(
            allowed_local_hosts=self._config.allowed_local_hosts,
            resolve_ips=self._resolve_ips,
        )
        return httpx2.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def capabilities(self) -> LLMCapabilities:
        base_url = validate_provider_endpoint(
            self._config.base_url,
            allowed_local_hosts=self._config.allowed_local_hosts,
            resolve_ips=self._resolve_ips,
        )
        try:
            async with self._client() as client:
                response = await client.get(
                    f"{base_url}/models",
                    headers=self._headers(),
                )
        except LLMEndpointBlocked:
            raise
        except httpx2.TimeoutException as exc:
            raise LLMTimeout("Provider models discovery timed out") from exc
        except httpx2.HTTPError as exc:
            raise LLMProviderError("Provider models discovery failed") from exc

        if response.status_code != 200:
            raise _classify_http_error(response.status_code, response.content)

        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMProviderError("Provider returned invalid models JSON") from exc

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise LLMProviderError("Provider models response missing data list")

        models = frozenset(
            item["id"].strip()
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
        )
        return LLMCapabilities(
            text_models=models,
            supports_streaming=True,
            supports_remote_cancel=False,
            supports_usage_reporting=self._config.include_stream_usage,
        )

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        request_id = request.request_id
        if request_id in self._active:
            raise LLMRequestActive("A stream with this request ID is already active")

        base_url = validate_provider_endpoint(
            self._config.base_url,
            allowed_local_hosts=self._config.allowed_local_hosts,
            resolve_ips=self._resolve_ips,
        )
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": message.role, "content": message.text}
                for message in request.messages
            ],
            "stream": True,
        }
        if self._config.include_stream_usage:
            body["stream_options"] = {"include_usage": True}

        state = _ActiveStream()
        self._active[request_id] = state
        received_delta = False
        saw_done = False
        remote_id: str | None = None
        usage: LLMUsage | None = None

        try:
            async with self._client() as client:
                try:
                    async with client.stream(
                        "POST",
                        f"{base_url}/chat/completions",
                        headers={
                            **self._headers(request_id=request_id),
                            "Content-Type": "application/json",
                            "Accept": "text/event-stream",
                        },
                        json=body,
                    ) as response:
                        state.response = response
                        if response.status_code != 200:
                            raw_error = await response.aread()
                            raise _classify_http_error(response.status_code, raw_error)

                        async for line in response.aiter_lines():
                            if state.cancelled:
                                raise LLMProviderError(
                                    "Local stream closed; remote termination unconfirmed"
                                )
                            stripped = line.strip()
                            if not stripped or stripped.startswith(":"):
                                continue
                            if not stripped.startswith("data:"):
                                continue
                            data_text = stripped[5:].strip()
                            if data_text == "[DONE]":
                                saw_done = True
                                break
                            try:
                                chunk = json.loads(data_text)
                            except ValueError as exc:
                                raise LLMProviderError(
                                    "Provider emitted invalid SSE JSON"
                                ) from exc
                            if not isinstance(chunk, dict):
                                raise LLMProviderError(
                                    "Provider emitted non-object SSE frame"
                                )
                            if "error" in chunk and chunk["error"] is not None:
                                if not received_delta:
                                    err_obj = chunk["error"]
                                    code = (
                                        err_obj.get("code")
                                        if isinstance(err_obj, dict)
                                        else None
                                    )
                                    if code == "model_not_found":
                                        raise UnsupportedLLMModel(
                                            "Model is unavailable for text streaming"
                                        )
                                    if code == "rate_limit_exceeded":
                                        raise LLMRateLimited(
                                            "Provider rate limit exceeded"
                                        )
                                raise LLMProviderError("Provider stream reported error")

                            if isinstance(chunk.get("id"), str) and chunk["id"]:
                                remote_id = chunk["id"]
                            chunk_usage = _extract_usage(chunk)
                            if chunk_usage is not None:
                                usage = chunk_usage

                            choices = chunk.get("choices")
                            if isinstance(choices, list) and choices:
                                first = choices[0]
                                if isinstance(first, dict):
                                    delta = first.get("delta")
                                    if isinstance(delta, dict):
                                        content = delta.get("content")
                                        if isinstance(content, str) and content:
                                            received_delta = True
                                            yield LLMTextDelta(request_id, content)
                except LLMEndpointBlocked:
                    raise
                except httpx2.TimeoutException as exc:
                    raise LLMTimeout("Provider stream timed out") from exc
                except httpx2.HTTPError as exc:
                    raise LLMProviderError("Provider stream transport failed") from exc
                except asyncio.CancelledError:
                    raise
        finally:
            self._active.pop(request_id, None)

        if state.cancelled:
            raise LLMProviderError(
                "Local stream closed; remote termination unconfirmed"
            )
        if not saw_done:
            raise LLMProviderError("Provider stream ended before [DONE]")

        yield LLMCompleted(request_id, usage=usage, remote_id=remote_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        """Close local HTTP stream if active; remote termination remains UNCONFIRMED."""
        state = self._active.get(request_id)
        if state is not None:
            state.cancelled = True
            if state.response is not None:
                with suppress(httpx2.HTTPError, RuntimeError, OSError):
                    await state.response.aclose()
        return CancelResult.UNCONFIRMED
