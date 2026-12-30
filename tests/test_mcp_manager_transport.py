"""Seam: manager uses transport adapter for discovery and calls (ADR-016)."""

from __future__ import annotations

import asyncio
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
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import (
    MockMCPTransport,
    TransportUnavailable,
    build_transport,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator

HTTP_HOST = "mcp.example.test"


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
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return httpx2.Response(
                200,
                json={
                    "tools": [
                        {
                            "name": "status",
                            "description": "read",
                            "inputSchema": {"type": "object"},
                        }
                    ],
                    "widgets": [],
                    "result": {"ok": True},
                },
            )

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
            IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/mcp"),
        )
        updated = await manager.update(
            owner,
            created.id,
            IntegrationUpdate(endpoint="https://private.example.test/mcp"),
        )
        assert updated.endpoint == "https://private.example.test/mcp"
        assert await manager.call_tool(owner, created.id, "status", {}) == {"ok": True}
        assert str(calls[-1].url) == "https://private.example.test/mcp"
        assert len(calls) >= 3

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
