"""OpenAI-compatible HTTP LLM provider adapter (ADR-003, FR-06/09/14)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import ssl
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpcore2
import httpx2

from pda_providers.connection import ProviderConnectionConfig as OpenAICompatibleConfig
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
    LLMRequestQueueFull,
    LLMStreamGuard,
    LLMTextDelta,
    LLMTimeout,
    LLMUsage,
    UnsupportedLLMModel,
)
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull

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
        raise LLMEndpointBlocked("Provider host resolved to no addresses")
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
        resolved = resolve_ips(hostname)
    else:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise LLMEndpointBlocked("Provider host could not be resolved") from exc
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
    """Validate an OpenAI-compatible base URL format and SSRF safety."""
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
        _validate_resolved_ips(resolve_ips(hostname))

    path = parsed.path.rstrip("/")
    netloc = parsed.netloc.lower()
    return f"{parsed.scheme}://{netloc}{path}"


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
        request_queue: RequestQueue | None = None,
    ) -> None:
        self._config = config
        self._api_key_supplier = api_key_supplier
        self._transport = transport
        self._resolve_ips = resolve_ips
        self._base_url = validate_provider_endpoint(
            config.base_url,
            resolve_ips=resolve_ips,
        )
        self._active: dict[UUID, _ActiveStream] = {}
        self._scheduled: set[UUID] = set()
        self._request_queue = request_queue or RequestQueue(config.queue)

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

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
            resolve_ips=self._resolve_ips,
        )
        return httpx2.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def capabilities(self) -> LLMCapabilities:
        try:
            return await self._request_queue.submit(self._capabilities)
        except RequestQueueFull as exc:
            raise LLMRequestQueueFull(str(exc)) from exc

    async def _capabilities(self) -> LLMCapabilities:
        base_url = validate_provider_endpoint(
            self._config.base_url,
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
            supports_streaming=self._config.supports_streaming,
            supports_remote_cancel=False,
            supports_usage_reporting=self._config.include_stream_usage,
        )

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        return self.stream_with_guard(request, lambda start: start())

    async def stream_with_guard(
        self, request: LLMRequest, guard: LLMStreamGuard
    ) -> AsyncGenerator[LLMEvent]:
        request_id = request.request_id
        if request_id in self._scheduled:
            raise LLMRequestActive("A stream with this request ID is already active")
        self._scheduled.add(request_id)
        try:
            async with self._request_queue.stream(
                lambda: guard(lambda: self._stream(request))
            ) as events:
                async for event in events:
                    yield event
        except RequestQueueFull as exc:
            raise LLMRequestQueueFull(str(exc)) from exc
        finally:
            self._scheduled.remove(request_id)

    async def _stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if not self._config.supports_streaming:
            raise UnsupportedLLMModel("Streaming is disabled for this provider")
        request_id = request.request_id
        base_url = validate_provider_endpoint(
            self._config.base_url,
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
