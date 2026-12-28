"""Bundled clock MCP: read-only UTC/local time over STDIO and Streamable HTTP."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest

from pda_mcp.bundled.clock import ClockServer
from pda_mcp.bundled.http import StreamableHttpApp, create_http_server
from pda_mcp.bundled.server import MemoryBundledClient
from pda_mcp.catalog import build_owner_tools
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationSource,
    IntegrationUpdate,
    MCPServerUnavailable,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.templates import validate_widget_spec
from pda_mcp.transports import (
    StreamableHttpTransport,
    TransportUnavailable,
    build_transport,
)
from pda_mcp.widgets import WidgetEngine, WidgetRequest
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    ToolRegistry,
    Trace,
)

NOW = datetime(2026, 12, 26, 1, 30, tzinfo=UTC)
HTTP_HOST = "bundle.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _fixed_now() -> datetime:
    return NOW


def _clock(
    timezone: str = "Asia/Seoul",
    now: Callable[[], datetime] = _fixed_now,
    enabled: bool = True,
) -> ClockServer:
    return ClockServer(timezone=timezone, now=now, enabled=enabled)


def _reader(principal: Principal):
    async def read(*, revalidate: bool = False) -> Principal:
        del revalidate
        return principal

    return read


def _principal(owner: UUID) -> Principal:
    return Principal(
        owner_id=owner,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="owner",
        source="agent",
    )


def test_clock_tools_expose_read_only_schemas_and_return_utc_and_local_time() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_clock())
        tools = {item["name"]: item for item in await client.list_tools()}
        assert set(tools) == {"clock.now", "clock.convert"}
        for item in tools.values():
            assert isinstance(item["inputSchema"], dict)
            assert isinstance(item["outputSchema"], dict)
            assert item["schema_hash"]
            assert item["effect"] == Effect.SERVER_READ.value
        now_spec = tools["clock.now"]
        input_schema = cast(dict[str, object], now_spec["inputSchema"])
        output_schema = cast(dict[str, object], now_spec["outputSchema"])
        assert input_schema["additionalProperties"] is False
        properties = cast(dict[str, object], output_schema["properties"])
        assert {"utc", "local", "offset"} <= set(properties)

        now = await client.call_tool("clock.now", {})
        assert now == {
            "utc": "2026-12-26T01:30:00Z",
            "local": "2026-12-26T10:30:00+09:00",
            "timezone": "Asia/Seoul",
            "offset": "+09:00",
            "offset_seconds": 32400,
            "epoch_seconds": 1798248600,
        }

        converted = await client.call_tool(
            "clock.convert",
            {"at": "2026-07-01T00:00:00Z", "timezone": "America/New_York"},
        )
        assert converted["utc"] == "2026-07-01T00:00:00Z"
        assert converted["local"] == "2026-06-30T20:00:00-04:00"
        assert converted["timezone"] == "America/New_York"
        assert converted["offset"] == "-04:00"
        assert converted["offset_seconds"] == -14400

        override = await client.call_tool("clock.now", {"timezone": "UTC"})
        assert override["local"] == "2026-12-26T01:30:00+00:00"
        assert override["offset"] == "+00:00"

        for name, arguments, code in [
            (
                "clock.convert",
                {"at": "2026-12-26T00:00:00", "timezone": "UTC"},
                "invalid_time",
            ),
            ("clock.now", {"timezone": "Mars/Olympus"}, "invalid_timezone"),
            ("clock.now", {"timezone": "UTC", "extra": "x"}, "invalid_arguments"),
            ("clock.missing", {}, "tool_unavailable"),
        ]:
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool(name, arguments)

    asyncio.run(exercise())


def test_clock_now_defaults_to_server_timezone_and_rejects_blank_overrides() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_clock(timezone="Europe/Berlin"))
        default = await client.call_tool("clock.now", {})
        assert default["timezone"] == "Europe/Berlin"
        assert default["local"] == "2026-12-26T02:30:00+01:00"

        explicit_none = await client.call_tool("clock.now", {"timezone": None})
        assert explicit_none == default

        override = await client.call_tool("clock.now", {"timezone": "UTC"})
        assert override["timezone"] == "UTC"
        assert override["local"] == "2026-12-26T01:30:00+00:00"

        for bad, code in (("", "invalid_arguments"), ("   ", "invalid_timezone")):
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool("clock.now", {"timezone": bad})
        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await client.call_tool("clock.now", {"timezone": "Mars/Olympus"})

    asyncio.run(exercise())


def test_clock_widget_capability_renders_registered_template() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        server = _clock()
        manager = MCPManager(
            store,
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda _, _secret: MemoryBundledClient(server),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="clock",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        raw_widgets = await MemoryBundledClient(_clock()).list_widgets()
        assert [item["widget_id"] for item in raw_widgets] == ["clock.time"]
        assert "placement" not in raw_widgets[0]
        widgets = await manager.list_widgets(owner, integration.id)
        assert [item.widget_id for item in widgets] == ["clock.time"]
        assert "placement" not in widgets[0].model_dump(mode="json")
        assert validate_widget_spec(widgets[0].model_dump()).template_hash
        result = await manager.call_tool(owner, integration.id, "clock.now", {})
        rendered = await WidgetEngine(store).render(
            owner, WidgetRequest(widget_id="clock.time", data=result)
        )
        assert "2026-12-26T10:30:00+09:00" in rendered.html
        assert "Asia/Seoul" in rendered.html
        assert "2026-12-26T01:30:00Z" in rendered.html

        # Widget capability is hidden when the integration is disabled.
        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_widgets(owner, integration.id) == []

    asyncio.run(exercise())


def test_clock_tools_run_through_policy_audit_and_idempotency_wrapper() -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda _, _secret: MemoryBundledClient(_clock()),
        )
        await manager.register(
            owner,
            IntegrationCreate(
                label="clock",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
            source=IntegrationSource.BUNDLED,
        )
        registered = await build_owner_tools(manager, owner)
        assert {item.definition.tool_id for item in registered} == {
            "clock.clock.now",
            "clock.clock.convert",
        }
        assert all(item.definition.effect is Effect.SERVER_READ for item in registered)
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(registered))
        principal = _principal(owner)
        reader = _reader(principal)
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        arguments: dict[str, Any] = {"resource_id": "clock", "payload": {}}
        key = uuid4()
        call = await service.prepare(reader, trace, "clock.clock.now", arguments, key)
        assert call.status == "ready"
        receipt = await service.execute(reader, call.id, "clock.clock.now", arguments)
        assert receipt.status == "succeeded"
        assert receipt.result is not None
        assert receipt.result["local"] == "2026-12-26T10:30:00+09:00"
        assert [entry.event for entry in store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]
        assert all(entry.trace == trace for entry in store.audit)
        replay = await service.prepare(reader, trace, "clock.clock.now", arguments, key)
        assert replay.id == call.id
        assert [entry.event for entry in store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

    asyncio.run(exercise())


def test_clock_stdio_transport_exposes_schemas_and_blocks_disabled_tools() -> None:
    async def exercise() -> None:
        command = shutil.which("pda-bundle-mcp")
        assert command
        allowed = frozenset({command})
        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=allowed,
            transport_factory=lambda item, secret: build_transport(
                item, command_allowlist=allowed, secret=secret, timeout=5.0
            ),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="clock",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=("clock", "--timezone", "Asia/Seoul"),
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {"clock.now", "clock.convert"}
        assert all(item.effect is Effect.SERVER_READ for item in tools.values())
        assert [
            item.widget_id for item in await manager.list_widgets(owner, integration.id)
        ] == ["clock.time"]
        result = await manager.call_tool(owner, integration.id, "clock.now", {})
        assert result["timezone"] == "Asia/Seoul"
        assert cast(str, result["utc"]).endswith("Z")
        assert cast(str, result["local"]).endswith("+09:00")

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(owner, integration.id, "clock.now", {})
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_clock_http_transport_exposes_schemas_and_blocks_disabled_tools() -> None:
    async def exercise() -> None:
        app = StreamableHttpApp(_clock())
        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda item, secret: build_transport(
                item,
                command_allowlist=frozenset(),
                secret=secret,
                timeout=5.0,
                http_transport=httpx2.ASGITransport(app=app),
                validator=_public_validator(),
            ),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="clock",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {"clock.now", "clock.convert"}
        assert all(item.effect is Effect.SERVER_READ for item in tools.values())
        result = await manager.call_tool(owner, integration.id, "clock.now", {})
        assert result["local"] == "2026-12-26T10:30:00+09:00"
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(
                owner, integration.id, "clock.convert", {"at": "bad", "timezone": "UTC"}
            )

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(owner, integration.id, "clock.now", {})
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_clock_transport_timeout_is_enforced_by_the_manager() -> None:
    async def exercise() -> None:
        async def slow(request: httpx2.Request) -> httpx2.Response:
            del request
            raise httpx2.ReadTimeout("slow")

        owner = uuid4()
        store = InMemoryIntegrationStore()
        now = datetime.now(UTC)
        integration = Integration(
            id=uuid4(),
            owner_id=owner,
            label="clock",
            kind=IntegrationKind.MCP_HTTP,
            endpoint=f"https://{HTTP_HOST}/mcp",
            enabled=True,
            created_at=now,
            updated_at=now,
        )
        await store.create_integration(integration)
        manager = MCPManager(
            store,
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda item, secret: StreamableHttpTransport(
                item,
                transport=httpx2.MockTransport(slow),
                validator=_public_validator(),
                timeout=0.02,
            ),
        )
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(owner, integration.id, "clock.now", {})
        assert exc.value.code == "transport_timeout"

    asyncio.run(exercise())


def test_clock_stdio_jsonrpc_handshake_and_http_server_startup() -> None:
    command = shutil.which("pda-bundle-mcp")
    assert command
    requests = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "clock.now", "arguments": {}},
        },
        {"id": 4, "method": "widgets/list"},
    ]
    completed = subprocess.run(
        [command, "clock", "--timezone", "Asia/Seoul"],
        input="".join(
            json.dumps({"jsonrpc": "2.0", **item}) + "\n" for item in requests
        ),
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    init, tools, called, widgets = map(json.loads, completed.stdout.splitlines())
    assert init["result"]["serverInfo"]["name"] == "pda-clock"
    assert [item["name"] for item in tools["result"]["tools"]] == [
        "clock.now",
        "clock.convert",
    ]
    assert called["result"]["timezone"] == "Asia/Seoul"
    assert widgets["result"]["widgets"][0]["widget_id"] == "clock.time"

    httpd = create_http_server(_clock(), "127.0.0.1", 0)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx2.post(
            f"http://127.0.0.1:{port}/mcp", json={"method": "tools/list"}
        )
        assert response.status_code == 200
        assert [item["name"] for item in response.json()["tools"]] == [
            "clock.now",
            "clock.convert",
        ]
        called = httpx2.post(
            f"http://127.0.0.1:{port}/mcp",
            json={
                "method": "tools/call",
                "params": {"name": "clock.now", "arguments": {}},
            },
        )
        assert called.json()["result"]["local"] == "2026-12-26T10:30:00+09:00"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
