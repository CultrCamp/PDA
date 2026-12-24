"""MCP transport adapters: STDIO and Streamable HTTP (ADR-006, ADR-016, FR-11).

Transports are thin, stateless clients. Allowlist enforcement happens in the
manager before a transport is constructed; timeouts and concurrency limits are
enforced here so every call path shares the same bounds.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from typing import Any, Protocol

import httpx2

from pda_mcp.model import Integration, IntegrationKind


class TransportUnavailable(RuntimeError):
    """The MCP server could not be reached or returned an error."""


class TransportTimeout(TransportUnavailable):
    """The MCP call exceeded its timeout."""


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
        return list(self._tools)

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
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
        max_concurrency: int = 4,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_HTTP:
            raise ValueError("http_transport_requires_http_integration")
        if not integration.endpoint:
            raise ValueError("endpoint_required")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        self.endpoint = integration.endpoint
        self._transport = transport
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def _post(self, payload: dict[str, object]) -> dict[str, object]:
        async with self._semaphore:
            try:
                async with httpx2.AsyncClient(
                    transport=self._transport,
                    timeout=httpx2.Timeout(timeout=self._timeout),
                ) as client:
                    response = await client.post(self.endpoint, json=payload)
            except httpx2.TimeoutException as exc:
                raise TransportTimeout("transport_timeout") from exc
            except httpx2.HTTPError as exc:
                raise TransportUnavailable("transport_unavailable") from exc
        if response.status_code >= 400:
            raise TransportUnavailable("transport_error")
        try:
            body = response.json()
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


class StdioTransport:
    """STDIO MCP client using a verified executable and argument list only.

    The command is executed directly (never through a shell) with a minimal
    environment so secrets cannot leak to the MCP process (ADR-006, SECURITY).
    """

    def __init__(
        self,
        integration: Integration,
        *,
        command_allowlist: frozenset[str],
        timeout: float = 10.0,
        max_concurrency: int = 1,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_STDIO:
            raise ValueError("stdio_transport_requires_stdio_integration")
        if not integration.command or integration.command not in command_allowlist:
            raise ValueError("command_not_allowed")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        self.command = integration.command
        self.args = list(integration.args)
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def _call(self, payload: dict[str, object]) -> dict[str, object]:
        async with self._semaphore:
            try:
                process = await asyncio.create_subprocess_exec(
                    self.command,
                    *self.args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=self._environment(),
                )
            except OSError as exc:
                raise TransportUnavailable("transport_unavailable") from exc
            try:
                stdout, _ = await asyncio.wait_for(
                    process.communicate(json.dumps(payload).encode()),
                    timeout=self._timeout,
                )
            except (TimeoutError, asyncio.CancelledError) as exc:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise TransportTimeout("transport_timeout") from exc
        if process.returncode != 0:
            raise TransportUnavailable("transport_error")
        try:
            body = json.loads(stdout.decode())
        except ValueError as exc:
            raise TransportUnavailable("transport_invalid_response") from exc
        if not isinstance(body, dict):
            raise TransportUnavailable("transport_invalid_response")
        return body

    @staticmethod
    def _environment() -> dict[str, str]:
        # Minimal, non-secret environment: no inherited credentials.
        allowed = ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "HOME")
        return {key: os.environ[key] for key in allowed if key in os.environ}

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
    timeout: float = 10.0,
    max_concurrency: int = 4,
    http_transport: httpx2.AsyncBaseTransport | None = None,
) -> MCPTransport:
    """Build the transport adapter for an already-allowlisted integration."""
    if integration.kind is IntegrationKind.MCP_HTTP:
        return StreamableHttpTransport(
            integration,
            transport=http_transport,
            timeout=timeout,
            max_concurrency=max_concurrency,
        )
    if integration.kind is IntegrationKind.MCP_STDIO:
        return StdioTransport(
            integration,
            command_allowlist=command_allowlist,
            timeout=timeout,
            max_concurrency=1,
        )
    raise ValueError("unsupported_transport")


__all__ = [
    "MCPTransport",
    "MockMCPTransport",
    "StdioTransport",
    "StreamableHttpTransport",
    "TransportTimeout",
    "TransportUnavailable",
    "build_transport",
]
