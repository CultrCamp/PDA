"""MCP transport adapters: STDIO and Streamable HTTP (ADR-006, ADR-016, FR-11).

Transports are thin, stateless clients. Allowlist enforcement happens in the
manager before a transport is constructed; timeouts and concurrency limits are
enforced here so every call path shares the same bounds.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2

from pda_mcp.model import (
    Integration,
    IntegrationKind,
    MCPServerAuthType,
    OAuth2Flow,
    canonical_resource_uri,
)
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
    ValidatedDestination,
)

MAX_MCP_RESPONSE_BYTES = 1_048_576
_STDIO_CHUNK_SIZE = 65536

_OAUTH2_TOKEN_CACHE: dict[tuple[str, str, str, str, str], tuple[str, float]] = {}


class _ResponseTooLarge(Exception):
    """Internal signal for a bounded read exceeding its byte limit."""


async def _read_bounded(response: httpx2.Response, max_response_bytes: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_response_bytes:
            raise TransportUnavailable("response_too_large")
    return bytes(body)


def _lexically_within(path: str, root: str) -> bool:
    normalized_path = os.path.normcase(os.path.normpath(path))
    normalized_root = os.path.normcase(os.path.normpath(root))
    if normalized_path == normalized_root:
        return True
    if not normalized_root.endswith(os.sep):
        normalized_root += os.sep
    return normalized_path.startswith(normalized_root)


def _cwd_path(cwd: str) -> Path:
    if not cwd or "\x00" in cwd:
        raise ValueError("cwd_not_allowed")
    return Path(cwd)


def _require_allowlisted(
    cwd_allowlist: frozenset[str],
    is_within: Callable[[str], bool],
) -> None:
    if cwd_allowlist and not any(is_within(root) for root in cwd_allowlist):
        raise ValueError("cwd_not_allowed")


def validate_cwd_registration(cwd: str, cwd_allowlist: frozenset[str]) -> None:
    """Validate a STDIO working directory when an integration is configured.

    Enforces allowlist root containment lexically so configured
    platform-agnostic paths (for example ``/srv/mcp`` on Windows) remain
    registrable; call-time still requires the directory to exist.
    """
    path = _cwd_path(cwd)
    if not path.is_absolute() and not cwd.startswith(("/", "\\")):
        raise ValueError("cwd_not_allowed")
    _require_allowlisted(cwd_allowlist, lambda root: _lexically_within(cwd, root))


def validate_cwd_runtime(cwd: str, cwd_allowlist: frozenset[str]) -> None:
    """Validate a STDIO working directory at call time.

    The directory must exist, resolve without symlinks, and be an absolute real
    directory inside an allowlisted root.
    """
    path = _cwd_path(cwd)
    if not path.is_absolute():
        raise ValueError("cwd_not_allowed")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError("cwd_not_allowed") from exc
    if not resolved.is_dir():
        raise ValueError("cwd_not_allowed")
    absolute = Path(os.path.abspath(cwd))
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise ValueError("cwd_not_allowed")

    def resolved_within(root: str) -> bool:
        try:
            allowed = Path(root).resolve(strict=True)
        except OSError:
            return False
        return resolved.is_relative_to(allowed)

    _require_allowlisted(cwd_allowlist, resolved_within)


def _with_query_param(endpoint: str, name: str, value: str) -> str:
    parts = urlsplit(endpoint)
    query = [
        (key, item)
        for key, item in parse_qsl(parts.query, keep_blank_values=True)
        if key != name
    ]
    query.append((name, value))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


class TransportUnavailable(RuntimeError):
    """The MCP server could not be reached or returned an error."""


class TransportTimeout(TransportUnavailable):
    """The MCP call exceeded its timeout."""


async def validate_mcp_destination(
    validator: SafeDestinationValidator, url: str
) -> ValidatedDestination:
    """Validate an MCP HTTPS URL, trusting owner-entered private/loopback hosts.

    MCP HTTP endpoints and OAuth2 token URLs are owner-entered (ADR-043), so
    private, loopback, and CGNAT destinations are allowed without
    ``allow_private_network``. HTTPS remains required, and metadata, link-local,
    unspecified, multicast, reserved, and Teredo destinations stay blocked.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise TransportUnavailable("endpoint_not_allowed")
    try:
        return await validator.validate_url(url, allow_private_network=True)
    except UnsafeDestinationError as exc:
        raise TransportUnavailable("endpoint_not_allowed") from exc


class MCPTransport(Protocol):
    async def list_tools(self) -> list[dict[str, object]]: ...

    async def list_widgets(self) -> list[dict[str, object]]: ...

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]: ...


class MockMCPTransport:
    """Isolated in-process transport for tests; never performs I/O."""

    def __init__(
        self,
        *,
        tools: list[dict[str, object]] | None = None,
        widgets: list[dict[str, object]] | None = None,
        results: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self._tools = list(tools or [])
        self._widgets = list(widgets or [])
        self._results = dict(results or {})

    async def list_tools(self) -> list[dict[str, object]]:
        tools: list[dict[str, object]] = []
        for item in self._tools:
            tool = dict(item)
            tool.setdefault("inputSchema", {"type": "object"})
            tools.append(tool)
        return tools

    async def list_widgets(self) -> list[dict[str, object]]:
        return list(self._widgets)

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        del arguments
        if name not in self._results:
            raise TransportUnavailable("tool_unavailable")
        return dict(self._results[name])


class StreamableHttpTransport:
    """Streamable HTTP MCP client. TLS and allowlist are checked by the manager."""

    def __init__(
        self,
        integration: Integration,
        *,
        secret: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        validator: SafeDestinationValidator | None = None,
        timeout: float = 10.0,
        max_concurrency: int = 4,
        max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_HTTP:
            raise ValueError("http_transport_requires_http_integration")
        if not integration.endpoint:
            raise ValueError("endpoint_required")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        if max_response_bytes < 1:
            raise ValueError("invalid_response_limit")
        self.endpoint = integration.endpoint
        self._secret = secret
        self._auth_type = integration.auth_type
        self._auth_header = integration.auth_header
        self._auth_query_param = integration.auth_query_param
        self._oauth2_flow = integration.oauth2_flow
        self._oauth2_token_url = integration.oauth2_token_url
        self._oauth2_client_id = integration.oauth2_client_id
        self._oauth2_scope = integration.oauth2_scope
        self._transport = transport
        self._validator = validator or SafeDestinationValidator()
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def _validated_destination(self, url: str) -> ValidatedDestination:
        return await validate_mcp_destination(self._validator, url)

    def _http_transport(
        self, destination: ValidatedDestination
    ) -> httpx2.AsyncBaseTransport:
        if self._transport is not None:
            return self._transport
        return PinnedTransport(
            pinned_ip=destination.pinned_ip,
            addresses=destination.addresses,
            host=destination.host,
            port=destination.port,
        )

    def _oauth2_cache_key(self) -> tuple[str, str, str, str, str]:
        secret_hash = hashlib.sha256((self._secret or "").encode()).hexdigest()
        return (
            self._oauth2_token_url or "",
            self._oauth2_client_id or "",
            self._oauth2_scope or "",
            secret_hash,
            self.endpoint,
        )

    def _clear_oauth2_cache(self) -> None:
        _OAUTH2_TOKEN_CACHE.pop(self._oauth2_cache_key(), None)

    async def _oauth2_access_token(self) -> str:
        if self._oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE:
            try:
                blob = json.loads(self._secret or "")
            except ValueError:
                blob = {}
            token = blob.get("access_token") if isinstance(blob, dict) else None
            if not isinstance(token, str) or not token:
                raise TransportUnavailable("oauth_not_authorized")
            return token
        token_url = self._oauth2_token_url
        if not token_url or not self._oauth2_client_id:
            raise TransportUnavailable("oauth2_config_invalid")
        cache_key = self._oauth2_cache_key()
        cached = _OAUTH2_TOKEN_CACHE.get(cache_key)
        if cached is not None and cached[1] > time.monotonic():
            return cached[0]
        destination = await self._validated_destination(token_url)
        transport = self._http_transport(destination)
        data = {
            "grant_type": "client_credentials",
            "client_id": self._oauth2_client_id,
        }
        if self._secret:
            data["client_secret"] = self._secret
        if self._oauth2_scope:
            data["scope"] = self._oauth2_scope
        data["resource"] = canonical_resource_uri(self.endpoint)
        try:
            async with (
                httpx2.AsyncClient(
                    transport=transport,
                    timeout=httpx2.Timeout(timeout=self._timeout),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream(
                    "POST",
                    token_url,
                    data=data,
                    headers={"Accept": "application/json"},
                ) as response,
            ):
                if response.status_code >= 400:
                    raise TransportUnavailable("oauth_token_rejected")
                content = await _read_bounded(response, self._max_response_bytes)
        except httpx2.TimeoutException as exc:
            raise TransportTimeout("oauth_token_timeout") from exc
        except httpx2.HTTPError as exc:
            raise TransportUnavailable("oauth_token_unavailable") from exc
        try:
            body = json.loads(content)
        except ValueError as exc:
            raise TransportUnavailable("oauth_token_invalid_response") from exc
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise TransportUnavailable("oauth_token_invalid_response")
        raw_expires = body.get("expires_in", 3600)
        try:
            expires_in = float(raw_expires)
        except TypeError, ValueError:
            expires_in = 3600.0
        ttl = max(0.0, expires_in - 30.0)
        _OAUTH2_TOKEN_CACHE[cache_key] = (token, time.monotonic() + ttl)
        return token

    async def _request_target(self) -> tuple[str, dict[str, str]]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._auth_type is MCPServerAuthType.NONE:
            return self.endpoint, headers
        if self._auth_type is MCPServerAuthType.OAUTH2:
            headers["Authorization"] = f"Bearer {await self._oauth2_access_token()}"
            return self.endpoint, headers
        if not self._secret:
            raise TransportUnavailable("secret_missing")
        if self._auth_type is MCPServerAuthType.BEARER:
            headers["Authorization"] = f"Bearer {self._secret}"
        elif self._auth_type is MCPServerAuthType.HEADER:
            if not self._auth_header:
                raise TransportUnavailable("auth_header_required")
            headers[self._auth_header] = self._secret
        elif self._auth_type is MCPServerAuthType.QUERY:
            if not self._auth_query_param:
                raise TransportUnavailable("auth_query_param_required")
            url = _with_query_param(self.endpoint, self._auth_query_param, self._secret)
            return url, headers
        return self.endpoint, headers

    async def _send(
        self, url: str, headers: dict[str, str], payload: dict[str, object]
    ) -> tuple[int, bytes]:
        destination = await self._validated_destination(self.endpoint)
        transport = self._http_transport(destination)
        try:
            async with (
                httpx2.AsyncClient(
                    transport=transport,
                    timeout=httpx2.Timeout(timeout=self._timeout),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream("POST", url, json=payload, headers=headers) as response,
            ):
                content = await _read_bounded(response, self._max_response_bytes)
                return response.status_code, content
        except httpx2.TimeoutException as exc:
            raise TransportTimeout("transport_timeout") from exc
        except httpx2.HTTPError as exc:
            raise TransportUnavailable("transport_unavailable") from exc

    async def _post(self, payload: dict[str, object]) -> dict[str, object]:
        async with self._semaphore:
            url, headers = await self._request_target()
            status_code, content = await self._send(url, headers, payload)
            if (
                status_code == 401
                and self._auth_type is MCPServerAuthType.OAUTH2
                and self._oauth2_flow is OAuth2Flow.CLIENT_CREDENTIALS
            ):
                self._clear_oauth2_cache()
                url, headers = await self._request_target()
                status_code, content = await self._send(url, headers, payload)
        if status_code >= 400:
            raise TransportUnavailable("transport_error")
        try:
            body = json.loads(content)
        except ValueError as exc:
            raise TransportUnavailable("transport_invalid_response") from exc
        if not isinstance(body, dict):
            raise TransportUnavailable("transport_invalid_response")
        return body

    async def list_tools(self) -> list[dict[str, object]]:
        body = await self._post({"method": "tools/list"})
        return _items(body, "tools")

    async def list_widgets(self) -> list[dict[str, object]]:
        body = await self._post({"method": "widgets/list"})
        return _items(body, "widgets")

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        body = await self._post(
            {
                "method": "tools/call",
                "params": {"name": name, "arguments": dict(arguments)},
            }
        )
        result = body.get("result", body)
        if not isinstance(result, dict):
            raise TransportUnavailable("transport_invalid_response")
        return result


def _items(body: dict[str, object], key: str) -> list[dict[str, object]]:
    value = body.get(key, body.get("result", []))
    if isinstance(value, dict) and key in value:
        value = value[key]
    if not isinstance(value, list):
        raise TransportUnavailable("transport_invalid_response")
    return [item for item in value if isinstance(item, dict)]


def _spawn_stdio_process(
    command: str,
    args: list[str],
    *,
    cwd: str | None,
    env: dict[str, str],
) -> subprocess.Popen[bytes]:
    if os.name != "nt":
        return subprocess.Popen(
            [command, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    return subprocess.Popen(
        [command, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=cwd,
        env=env,
    )


def _communicate_stdio_process(
    process: subprocess.Popen[bytes],
    request: bytes,
    max_response_bytes: int,
) -> bytes:
    if process.stdin is None or process.stdout is None:
        raise TransportUnavailable("transport_unavailable")
    try:
        process.stdin.write(request)
        process.stdin.flush()
    except BrokenPipeError, ConnectionResetError:
        pass
    finally:
        try:
            process.stdin.close()
        except BrokenPipeError, ConnectionResetError:
            pass
    body = bytearray()
    while True:
        chunk = process.stdout.read(_STDIO_CHUNK_SIZE)
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > max_response_bytes:
            raise _ResponseTooLarge
    process.wait()
    return bytes(body)


async def _stop_stdio_process(process: subprocess.Popen[bytes]) -> None:
    if process.returncode is None:
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError, PermissionError, OSError:
                try:
                    process.kill()
                except OSError:
                    pass
        else:
            try:
                process.kill()
            except OSError:
                pass
    try:
        await asyncio.to_thread(process.wait, 5)
    except OSError, subprocess.TimeoutExpired:
        pass


async def _drain_stdio_worker(future: asyncio.Future[bytes]) -> None:
    while not future.done():
        try:
            await asyncio.wait({future})
        except asyncio.CancelledError:
            continue
    if not future.cancelled():
        future.exception()


class StdioTransport:
    """STDIO MCP client using a verified executable and argument list only.

    The command is executed directly (never through a shell) with a minimal
    environment so secrets cannot leak to the MCP process (ADR-006, SECURITY).
    Process I/O runs in a worker thread because Windows reload mode uses a
    SelectorEventLoop that cannot create asyncio subprocesses.
    """

    def __init__(
        self,
        integration: Integration,
        *,
        command_allowlist: frozenset[str],
        cwd_allowlist: frozenset[str] = frozenset(),
        timeout: float = 10.0,
        max_concurrency: int = 1,
        max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_STDIO:
            raise ValueError("stdio_transport_requires_stdio_integration")
        if not integration.command or integration.command not in command_allowlist:
            raise ValueError("command_not_allowed")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        if max_response_bytes < 1:
            raise ValueError("invalid_response_limit")
        if integration.cwd is not None:
            validate_cwd_runtime(integration.cwd, cwd_allowlist)
        self.command = integration.command
        self.args = list(integration.args)
        self.cwd = integration.cwd
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def _call(self, payload: dict[str, object]) -> dict[str, object]:
        async with self._semaphore:
            home = tempfile.mkdtemp(prefix="pda-mcp-home-")
            if os.name != "nt":
                os.chmod(home, 0o700)
            process: subprocess.Popen[bytes] | None = None
            try:
                env = self._environment(home)
                try:
                    process = _spawn_stdio_process(
                        self.command, self.args, cwd=self.cwd, env=env
                    )
                except OSError as exc:
                    raise TransportUnavailable("transport_unavailable") from exc
                request = json.dumps(payload).encode()
                future = asyncio.get_running_loop().run_in_executor(
                    None,
                    _communicate_stdio_process,
                    process,
                    request,
                    self._max_response_bytes,
                )
                try:
                    stdout = await asyncio.wait_for(
                        asyncio.shield(future), timeout=self._timeout
                    )
                except _ResponseTooLarge:
                    await _stop_stdio_process(process)
                    await _drain_stdio_worker(future)
                    raise TransportUnavailable("response_too_large") from None
                except TimeoutError as exc:
                    await _stop_stdio_process(process)
                    await _drain_stdio_worker(future)
                    raise TransportTimeout("transport_timeout") from exc
                except asyncio.CancelledError:
                    await _stop_stdio_process(process)
                    await _drain_stdio_worker(future)
                    raise
                except BaseException:
                    await _stop_stdio_process(process)
                    await _drain_stdio_worker(future)
                    raise
            finally:
                shutil.rmtree(home, ignore_errors=True)
        if process is None or process.returncode != 0:
            raise TransportUnavailable("transport_error")
        try:
            body = json.loads(stdout.decode())
        except ValueError as exc:
            raise TransportUnavailable("transport_invalid_response") from exc
        if not isinstance(body, dict):
            raise TransportUnavailable("transport_invalid_response")
        return body

    @staticmethod
    def _environment(isolated_home: str | None = None) -> dict[str, str]:
        # Minimal, non-secret environment: no inherited credentials or HOME.
        home = isolated_home
        if home is None:
            home = tempfile.mkdtemp(prefix="pda-mcp-home-")
            if os.name != "nt":
                os.chmod(home, 0o700)
        allowed = ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        env.update(
            {
                "HOME": home,
                "XDG_CONFIG_HOME": home,
                "XDG_CACHE_HOME": home,
                "XDG_DATA_HOME": home,
                "TMPDIR": home,
                "TEMP": home,
                "TMP": home,
            }
        )
        return env

    async def list_tools(self) -> list[dict[str, object]]:
        return _items(await self._call({"method": "tools/list"}), "tools")

    async def list_widgets(self) -> list[dict[str, object]]:
        return _items(await self._call({"method": "widgets/list"}), "widgets")

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        body = await self._call(
            {
                "method": "tools/call",
                "params": {"name": name, "arguments": dict(arguments)},
            }
        )
        result = body.get("result", body)
        if not isinstance(result, dict):
            raise TransportUnavailable("transport_invalid_response")
        return result


def build_transport(
    integration: Integration,
    *,
    command_allowlist: frozenset[str],
    cwd_allowlist: frozenset[str] = frozenset(),
    secret: str | None = None,
    timeout: float = 10.0,
    max_concurrency: int = 4,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    http_transport: httpx2.AsyncBaseTransport | None = None,
    validator: SafeDestinationValidator | None = None,
) -> MCPTransport:
    """Build the transport adapter for an already-allowlisted integration."""
    if integration.kind is IntegrationKind.MCP_HTTP:
        return StreamableHttpTransport(
            integration,
            secret=secret,
            transport=http_transport,
            validator=validator,
            timeout=timeout,
            max_concurrency=max_concurrency,
            max_response_bytes=max_response_bytes,
        )
    if integration.kind is IntegrationKind.MCP_STDIO:
        return StdioTransport(
            integration,
            command_allowlist=command_allowlist,
            cwd_allowlist=cwd_allowlist,
            timeout=timeout,
            max_concurrency=1,
            max_response_bytes=max_response_bytes,
        )
    raise ValueError("unsupported_transport")


__all__ = [
    "MAX_MCP_RESPONSE_BYTES",
    "MCPTransport",
    "MockMCPTransport",
    "StdioTransport",
    "StreamableHttpTransport",
    "TransportTimeout",
    "TransportUnavailable",
    "build_transport",
    "validate_cwd_registration",
    "validate_cwd_runtime",
]
