"""Seam: manager uses transport adapter for discovery and calls (ADR-016)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from uuid import uuid4

import httpx2
import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
    MCPServerUnavailable,
)
from pda_mcp.protocol import (
    PROTOCOL_VERSION_LATEST,
    MCPInputRequired,
    MCPToolCallOutcome,
    MCPToolErrorResult,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import (
    MockMCPTransport,
    TransportUnavailable,
    build_transport,
    reset_transport_caches,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_security.tools import ToolInputRequired, ToolOutputInvalid

HTTP_HOST = "mcp.example.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _latest_jsonrpc_result(
    request: httpx2.Request,
    result: dict[str, object],
) -> httpx2.Response:
    body = json.loads(request.content)
    return httpx2.Response(
        200,
        json={"jsonrpc": "2.0", "id": body.get("id"), "result": result},
    )


@pytest.mark.parametrize("stdio, limit", [(True, 1), (False, 2)])
def test_calls_share_integration_capacity_and_recheck_after_wait(
    stdio: bool, limit: int
) -> None:
    async def exercise() -> None:
        release = asyncio.Event()
        started: list[str] = []

        class BlockingTransport(MockMCPTransport):
            async def call_tool(
                self, name: str, arguments: Mapping[str, object]
            ) -> dict[str, object]:
                started.append(name)
                await release.wait()
                return {}

        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=frozenset({"reader"}),
            transport_factory=lambda _, _secret: BlockingTransport(),
            max_concurrency=2,
        )
        owner = uuid4()
        data = (
            IntegrationCreate(
                label="local", kind=IntegrationKind.MCP_STDIO, command="reader"
            )
            if stdio
            else IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp")
        )
        item = await manager.register(owner, data)
        other = await manager.register(
            owner, data.model_copy(update={"label": "other"})
        )
        calls = [
            asyncio.create_task(manager.call_tool(owner, item.id, "read", {}))
            for _ in range(limit + 1)
        ]
        independent = asyncio.create_task(
            manager.call_tool(owner, other.id, "other", {})
        )
        await asyncio.sleep(0)
        assert started == ["read"] * limit + ["other"]
        await manager.update(owner, item.id, IntegrationUpdate(enabled=False))
        release.set()
        await asyncio.gather(independent, *calls[:-1])
        with pytest.raises(MCPServerUnavailable, match="integration_disabled"):
            await calls[-1]
        assert len(started) == limit + 1

    asyncio.run(exercise())


def test_manager_uses_transport_factory_for_discovery_and_calls() -> None:
    async def exercise() -> None:
        transport = MockMCPTransport(
            tools=[{"name": "status", "description": "read"}],
            widgets=[{"widget_id": "card", "mode": "template", "template": "<p>x</p>"}],
            results={"status": {"state": "ok"}},
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda integration, _secret: transport,
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate.model_validate(
                {
                    "label": "monitoring",
                    "kind": IntegrationKind.MCP_HTTP,
                    "endpoint": f"https://{HTTP_HOST}/mcp",
                }
            ),
        )
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        assert [w.widget_id for w in await manager.list_widgets(owner, created.id)] == [
            "card"
        ]
        assert await manager.call_tool(owner, created.id, "status", {}) == {
            "state": "ok"
        }
        # Disabling the integration blocks calls and hides tools/widgets.
        await manager.update(owner, created.id, IntegrationUpdate(enabled=False))
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(owner, created.id, "status", {})
        assert await manager.list_tools(owner, created.id) == []

    asyncio.run(exercise())


def test_manager_reports_transport_failure_as_unavailable() -> None:
    async def exercise() -> None:
        async def broken_factory(integration, _secret):
            raise TransportUnavailable("transport_unavailable")

        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=broken_factory,
        )
        owner = uuid4()
        with pytest.raises(MCPServerUnavailable):
            await manager.register(
                owner,
                IntegrationCreate.model_validate(
                    {
                        "label": "monitoring",
                        "kind": IntegrationKind.MCP_HTTP,
                        "endpoint": f"https://{HTTP_HOST}/mcp",
                    }
                ),
            )

    asyncio.run(exercise())


def test_manager_updates_and_calls_private_https_endpoint_without_private_flag() -> (
    None
):
    async def exercise() -> None:
        reset_transport_caches()
        try:
            calls: list[httpx2.Request] = []

            async def handler(request: httpx2.Request) -> httpx2.Response:
                calls.append(request)
                body = json.loads(request.content)
                method = body.get("method")
                if method == "server/discover":
                    return _latest_jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "supportedVersions": [PROTOCOL_VERSION_LATEST],
                            "capabilities": {"tools": {}},
                            "ttlMs": 0,
                            "cacheScope": "private",
                        },
                    )
                if method == "tools/list":
                    return _latest_jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "tools": [
                                {
                                    "name": "status",
                                    "description": "read",
                                    "inputSchema": {"type": "object"},
                                }
                            ],
                            "ttlMs": 0,
                            "cacheScope": "private",
                        },
                    )
                if method == "widgets/list":
                    return _latest_jsonrpc_result(
                        request,
                        {"resultType": "complete", "widgets": []},
                    )
                if method == "tools/call":
                    return _latest_jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "content": [
                                {"type": "text", "text": '{"ok":true}'}
                            ],
                            "structuredContent": {"ok": True},
                        },
                    )
                raise AssertionError(f"unexpected method {method}")

            async def resolve(host: str, port: int) -> set[str]:
                del port
                if host == "private.example.test":
                    return {"192.168.1.50"}
                return {"93.184.216.34"}

            manager = MCPManager(
                InMemoryIntegrationStore(),
                transport_factory=lambda integration, secret: build_transport(
                    integration,
                    command_allowlist=frozenset(),
                    http_transport=httpx2.MockTransport(handler),
                    validator=SafeDestinationValidator(resolve_ips=resolve),
                ),
            )
            owner = uuid4()
            created = await manager.register(
                owner,
                IntegrationCreate(
                    label="site", endpoint=f"https://{HTTP_HOST}/mcp"
                ),
            )
            updated = await manager.update(
                owner,
                created.id,
                IntegrationUpdate(
                    endpoint="https://private.example.test/mcp"
                ),
            )
            assert updated.endpoint == "https://private.example.test/mcp"
            assert await manager.call_tool(
                owner, created.id, "status", {}
            ) == {"ok": True}
            assert str(calls[-1].url) == "https://private.example.test/mcp"
            assert len(calls) >= 3
        finally:
            reset_transport_caches()

    asyncio.run(exercise())


def test_changed_destination_cannot_replace_a_bound_source_at_dispatch() -> None:
    async def exercise() -> None:
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: MockMCPTransport(
                results={"http.read": {"ok": True}}
            ),
        )
        owner = uuid4()
        item = await manager.register(
            owner, IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/a")
        )
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.update(
                owner, item.id, IntegrationUpdate(endpoint="http://other.invalid")
            )
        assert await manager.get(owner, item.id) == item
        await manager.update(
            owner, item.id, IntegrationUpdate(endpoint="https://other.example.test/b")
        )
        with pytest.raises(MCPServerUnavailable, match="integration_changed"):
            await manager.call_tool(
                owner, item.id, "http.read", {}, expected_integration=item
            )

    asyncio.run(exercise())


def test_a_revoked_transport_can_still_be_disabled() -> None:
    async def exercise() -> None:
        repository = InMemoryIntegrationStore()
        owner = uuid4()
        manager = MCPManager(repository)
        item = await manager.register(
            owner, IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp")
        )
        revoked = item.model_copy(update={"endpoint": "http://legacy.invalid/mcp"})
        await repository.update_integration(revoked)
        disabled = await manager.update(
            owner, item.id, IntegrationUpdate(enabled=False)
        )
        assert not disabled.enabled
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.update(owner, item.id, IntegrationUpdate(enabled=True))

    asyncio.run(exercise())


class _OutcomeTransport(MockMCPTransport):
    supports_tool_schema = True

    def __init__(
        self,
        *,
        tools: list[dict[str, object]],
        outcomes: dict[str, object],
    ) -> None:
        super().__init__(tools=tools)
        self.outcomes = outcomes
        self.calls: list[str] = []
        self.schema_calls: list[object] = []

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object],
        *,
        tool_schema: Mapping[str, object] | None = None,
    ) -> object:
        del arguments
        self.calls.append(name)
        self.schema_calls.append(tool_schema)
        outcome = self.outcomes[name]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_discover_uses_cache_bypass_when_supported() -> None:
    async def exercise() -> None:
        class BypassTransport(MockMCPTransport):
            supports_list_tools_bypass = True

            def __init__(self) -> None:
                super().__init__(tools=[{"name": "status"}])
                self.bypass_calls: list[bool] = []

            async def list_tools(
                self, *, bypass_cache: bool = False
            ) -> list[dict[str, object]]:
                self.bypass_calls.append(bypass_cache)
                return await super().list_tools()

        transport = BypassTransport()
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp"),
        )
        assert transport.bypass_calls == [True]
        assert [
            tool.name for tool in await manager.list_tools(owner, created.id)
        ] == ["status"]

    asyncio.run(exercise())


def test_manager_discover_propagates_transport_failure_instead_of_empty() -> None:
    async def exercise() -> None:
        class FailingTransport(MockMCPTransport):
            async def list_tools(self) -> list[dict[str, object]]:
                raise TransportUnavailable("server_error")

        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: FailingTransport(),
        )
        owner = uuid4()
        with pytest.raises(MCPServerUnavailable, match="discovery_failed"):
            await manager.register(
                owner,
                IntegrationCreate(
                    label="site", endpoint=f"https://{HTTP_HOST}/mcp"
                ),
            )
        integration = (await manager.list_integrations(owner))[0]
        with pytest.raises(TransportUnavailable):
            await manager.discover(integration, {})

    asyncio.run(exercise())


def test_manager_call_tool_validates_structured_content_and_passes_tool_schema() -> (
    None
):
    async def exercise() -> None:
        input_schema = {
            "type": "object",
            "properties": {"q": {"type": "string"}},
        }
        output_schema = {
            "type": "object",
            "properties": {"state": {"type": "string"}},
            "required": ["state"],
        }
        transport = _OutcomeTransport(
            tools=[
                {
                    "name": "object_tool",
                    "inputSchema": input_schema,
                    "outputSchema": output_schema,
                },
                {"name": "plain_tool", "inputSchema": {"type": "object"}},
            ],
            outcomes={
                "object_tool": MCPToolCallOutcome(
                    structured_content={"state": "ok"},
                    has_structured_content=True,
                ),
                "plain_tool": MCPToolCallOutcome(
                    structured_content=["a", 1, None],
                    has_structured_content=True,
                ),
            },
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp"),
        )
        assert await manager.call_tool(
            owner, created.id, "object_tool", {"q": "x"}
        ) == {"state": "ok"}
        assert transport.schema_calls[-1] == input_schema
        assert await manager.call_tool(
            owner, created.id, "plain_tool", {}
        ) == ["a", 1, None]

    asyncio.run(exercise())


def test_manager_call_tool_handles_output_invalid_is_error_and_input_required() -> (
    None
):
    async def exercise() -> None:
        output_schema = {
            "type": "object",
            "properties": {"state": {"type": "string"}},
            "required": ["state"],
        }
        transport = _OutcomeTransport(
            tools=[
                {
                    "name": "bad",
                    "inputSchema": {"type": "object"},
                    "outputSchema": output_schema,
                },
                {
                    "name": "missing",
                    "inputSchema": {"type": "object"},
                    "outputSchema": output_schema,
                },
                {
                    "name": "error",
                    "inputSchema": {"type": "object"},
                    "outputSchema": output_schema,
                },
                {"name": "mrtr", "inputSchema": {"type": "object"}},
                {"name": "down", "inputSchema": {"type": "object"}},
            ],
            outcomes={
                "bad": MCPToolCallOutcome(
                    structured_content={"state": 1},
                    has_structured_content=True,
                ),
                "missing": MCPToolCallOutcome(
                    content=(
                        {"type": "text", "text": '{"state":"ok"}'},
                    ),
                    has_structured_content=False,
                ),
                "error": MCPToolCallOutcome(
                    content=({"type": "text", "text": "boom"},),
                    is_error=True,
                ),
                "mrtr": MCPInputRequired(
                    has_input_requests=True, has_request_state=True
                ),
                "down": TransportUnavailable("server_error"),
            },
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp"),
        )
        with pytest.raises(ToolOutputInvalid):
            await manager.call_tool(owner, created.id, "bad", {})
        with pytest.raises(ToolOutputInvalid):
            await manager.call_tool(owner, created.id, "missing", {})
        error = await manager.call_tool(owner, created.id, "error", {})
        assert isinstance(error, MCPToolErrorResult)
        assert error.as_dict() == {
            "isError": True,
            "content": [{"type": "text", "text": "boom"}],
        }
        with pytest.raises(ToolInputRequired) as input_exc:
            await manager.call_tool(owner, created.id, "mrtr", {})
        assert input_exc.value.code == "tool_input_required"
        assert input_exc.value.__cause__ is None
        with pytest.raises(MCPServerUnavailable) as unavailable:
            await manager.call_tool(owner, created.id, "down", {})
        assert unavailable.value.code == "server_error"
        assert transport.calls == ["bad", "missing", "error", "mrtr", "down"]

    asyncio.run(exercise())


@pytest.mark.parametrize("widget_response", ["not_found", "method_not_found"])
def test_widgets_list_unsupported_does_not_block_registration_or_refresh(
    widget_response: str,
) -> None:
    async def exercise() -> None:
        reset_transport_caches()
        try:

            async def handler(request: httpx2.Request) -> httpx2.Response:
                body = json.loads(request.content)
                method = body.get("method")
                request_id = body.get("id")
                if method == "server/discover":
                    result: dict[str, object] = {
                        "resultType": "complete",
                        "supportedVersions": [PROTOCOL_VERSION_LATEST],
                        "capabilities": {"tools": {}},
                        "ttlMs": 0,
                        "cacheScope": "private",
                    }
                    return httpx2.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": result,
                        },
                    )
                if method == "tools/list":
                    result = {
                        "resultType": "complete",
                        "tools": [
                            {
                                "name": "status",
                                "inputSchema": {"type": "object"},
                            }
                        ],
                        "ttlMs": 0,
                        "cacheScope": "private",
                    }
                    return httpx2.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": result,
                        },
                    )
                if method == "widgets/list":
                    if widget_response == "not_found":
                        return httpx2.Response(
                            404,
                            json={
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "error": {
                                    "code": -32601,
                                    "message": "not found",
                                },
                            },
                        )
                    return httpx2.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "error": {
                                "code": -32601,
                                "message": "method not found",
                            },
                        },
                    )
                raise AssertionError(f"unexpected method {method}")

            manager = MCPManager(
                InMemoryIntegrationStore(),
                transport_factory=lambda integration, secret: build_transport(
                    integration,
                    command_allowlist=frozenset(),
                    http_transport=httpx2.MockTransport(handler),
                    validator=_public_validator(),
                ),
            )
            owner = uuid4()
            created = await manager.register(
                owner,
                IntegrationCreate(
                    label="site", endpoint=f"https://{HTTP_HOST}/mcp"
                ),
            )
            assert [
                tool.name for tool in await manager.list_tools(owner, created.id)
            ] == ["status"]
            assert await manager.list_widgets(owner, created.id) == []
            refreshed = await manager.refresh(owner, created.id)
            assert refreshed.id == created.id
            assert await manager.list_widgets(owner, created.id) == []
        finally:
            reset_transport_caches()

    asyncio.run(exercise())
