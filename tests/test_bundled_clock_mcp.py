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
from pda_mcp.bundled.http import (
    MAX_HTTP_BODY_BYTES,
    StreamableHttpApp,
    create_http_server,
    handle_http_request,
)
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
from pda_mcp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MCP_HEADER_MISMATCH,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    PDA_META_TOOL_EFFECT,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    MCPToolErrorResult,
    encode_header_value,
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


def _latest_request(
    method: str,
    params: dict[str, object] | None = None,
    *,
    request_id: int | str = 1,
    version: str = PROTOCOL_VERSION_LATEST,
) -> dict[str, object]:
    body: dict[str, object] = dict(params or {})
    body["_meta"] = {
        META_PROTOCOL_VERSION: version,
        META_CLIENT_CAPABILITIES: {},
    }
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": body,
    }


def _latest_headers(
    method: str,
    *,
    name: str | None = None,
    version: str = PROTOCOL_VERSION_LATEST,
) -> dict[str, str]:
    headers = {
        MCP_PROTOCOL_VERSION_HEADER: version,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


def _post(
    server: ClockServer,
    payload: dict[str, object],
    *,
    headers: dict[str, str] | None = None,
    allowed_origins: tuple[str, ...] = (),
) -> tuple[int, dict[str, object] | None]:
    return handle_http_request(
        server,
        "POST",
        "/mcp",
        json.dumps(payload).encode(),
        headers=headers,
        allowed_origins=allowed_origins,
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
            transport_factory=lambda _, _secret: MemoryBundledClient(server),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="clock",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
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
        arguments: dict[str, Any] = {"resource_id": "clock"}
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
        error = await manager.call_tool(
            owner, integration.id, "clock.convert", {"at": "bad", "timezone": "UTC"}
        )
        assert isinstance(error, MCPToolErrorResult)
        assert error.as_dict()["isError"] is True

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
                "protocolVersion": PROTOCOL_VERSION_LEGACY,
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
    assert init["result"]["protocolVersion"] == PROTOCOL_VERSION_LEGACY
    assert [item["name"] for item in tools["result"]["tools"]] == [
        "clock.now",
        "clock.convert",
    ]
    assert (
        tools["result"]["tools"][0]["_meta"][PDA_META_TOOL_EFFECT]
        == Effect.SERVER_READ.value
    )
    assert called["result"]["structuredContent"]["timezone"] == "Asia/Seoul"
    assert called["result"]["content"][0]["type"] == "text"
    assert widgets["result"]["widgets"][0]["widget_id"] == "clock.time"

    httpd = create_http_server(
        _clock(), "127.0.0.1", 0, allowed_origins=("https://app.test",)
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        response = httpx2.post(
            f"http://127.0.0.1:{port}/mcp",
            json=_latest_request("tools/list"),
            headers=_latest_headers("tools/list"),
        )
        assert response.status_code == 200
        assert [item["name"] for item in response.json()["result"]["tools"]] == [
            "clock.now",
            "clock.convert",
        ]
        called = httpx2.post(
            f"http://127.0.0.1:{port}/mcp",
            json=_latest_request(
                "tools/call",
                {"name": "clock.now", "arguments": {}},
            ),
            headers={
                **_latest_headers("tools/call", name="clock.now"),
                "Origin": "https://app.test",
            },
        )
        assert called.status_code == 200
        assert (
            called.json()["result"]["structuredContent"]["local"]
            == "2026-12-26T10:30:00+09:00"
        )
        blocked = httpx2.post(
            f"http://127.0.0.1:{port}/mcp",
            json=_latest_request("tools/list"),
            headers={
                **_latest_headers("tools/list"),
                "Origin": "https://evil.test",
            },
        )
        assert blocked.status_code == 403
        assert blocked.json() == {"error": "origin_not_allowed"}
        get_response = httpx2.get(f"http://127.0.0.1:{port}/mcp")
        assert get_response.status_code == 405
        assert get_response.headers["allow"] == "POST"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_clock_latest_protocol_discover_list_and_call() -> None:
    server = _clock()
    status, body = _post(
        server,
        _latest_request("server/discover"),
        headers=_latest_headers("server/discover"),
    )
    assert status == 200 and body is not None
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == 1
    discovered = cast(dict[str, object], body["result"])
    assert discovered["resultType"] == "complete"
    assert discovered["supportedVersions"] == [
        PROTOCOL_VERSION_LATEST,
        PROTOCOL_VERSION_LEGACY,
    ]
    assert discovered["capabilities"] == {
        "tools": {},
        "experimental": {"widgets": {}},
    }
    assert discovered["_meta"] == {
        META_SERVER_INFO: {"name": "pda-clock", "version": "0.1.0"}
    }
    assert discovered["ttlMs"] == 60_000
    assert discovered["cacheScope"] == "private"

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers=_latest_headers("tools/list"),
    )
    assert status == 200 and body is not None
    listed = cast(dict[str, object], body["result"])
    assert listed["resultType"] == "complete"
    assert listed["ttlMs"] == 60_000
    assert listed["cacheScope"] == "private"
    tools = cast(list[dict[str, object]], listed["tools"])
    assert [item["name"] for item in tools] == ["clock.now", "clock.convert"]
    for item in tools:
        assert "effect" not in item
        assert "schema_hash" not in item
        assert item["_meta"] == {
            PDA_META_TOOL_EFFECT: Effect.SERVER_READ.value
        }

    status, body = _post(
        server,
        _latest_request("tools/call", {"name": "clock.now", "arguments": {}}),
        headers=_latest_headers("tools/call", name="clock.now"),
    )
    assert status == 200 and body is not None
    called = cast(dict[str, object], body["result"])
    assert called["resultType"] == "complete"
    assert called["structuredContent"] == {
        "utc": "2026-12-26T01:30:00Z",
        "local": "2026-12-26T10:30:00+09:00",
        "timezone": "Asia/Seoul",
        "offset": "+09:00",
        "offset_seconds": 32400,
        "epoch_seconds": 1798248600,
    }
    assert called["content"] == [
        {
            "type": "text",
            "text": json.dumps(
                called["structuredContent"], ensure_ascii=False
            ),
        }
    ]
    assert "isError" not in called

    status, body = _post(
        server,
        _latest_request(
            "tools/call",
            {"name": "clock.now", "arguments": {"timezone": "Mars/Olympus"}},
        ),
        headers=_latest_headers("tools/call", name="clock.now"),
    )
    assert status == 200 and body is not None
    failed = cast(dict[str, object], body["result"])
    assert failed["isError"] is True
    assert failed["content"] == [{"type": "text", "text": "invalid_timezone"}]
    assert "structuredContent" not in failed

    status, body = _post(
        server,
        _latest_request(
            "tools/call",
            {"name": "clock.missing", "arguments": {}},
        ),
        headers=_latest_headers("tools/call", name="clock.missing"),
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "unknown_tool",
    }

    status, body = _post(
        server,
        _latest_request("tools/list", {"cursor": ""}),
        headers=_latest_headers("tools/list"),
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "invalid_cursor",
    }

    status, body = _post(
        server,
        _latest_request("unknown/method"),
        headers=_latest_headers("unknown/method"),
    )
    assert status == 404 and body is not None
    assert body["error"] == {
        "code": JSONRPC_METHOD_NOT_FOUND,
        "message": "method_not_found",
    }

    status, body = _post(
        server,
        _latest_request("ping"),
        headers=_latest_headers("ping"),
    )
    assert status == 200 and body is not None
    assert body["result"] == {"resultType": "complete"}


def test_bundled_memory_client_request_uses_shared_dispatch() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_clock())
        listed = await client.request("tools/list")
        assert listed["resultType"] == "complete"
        assert [item["name"] for item in cast(list[dict[str, object]], listed["tools"])] == [
            "clock.now",
            "clock.convert",
        ]
        with pytest.raises(TransportUnavailable, match="method_not_found"):
            await client.request("unknown/method")

    asyncio.run(exercise())


def test_clock_latest_http_validation_and_origin_rules() -> None:
    server = _clock()
    status, body = _post(
        server,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {},
        },
        headers={"Mcp-Method": "tools/list"},
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "invalid_params",
    }

    status, body = _post(
        server,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {
                "_meta": {
                    META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST,
                }
            },
        },
        headers=_latest_headers("tools/list"),
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == JSONRPC_INVALID_PARAMS

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers={
            **_latest_headers("tools/list"),
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LEGACY,
        },
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": MCP_HEADER_MISMATCH,
        "message": "header_mismatch",
    }

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers={
            **_latest_headers("tools/list"),
            "Mcp-Method": "tools/call",
        },
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == MCP_HEADER_MISMATCH

    status, body = _post(
        server,
        _latest_request("tools/call", {"name": "clock.now", "arguments": {}}),
        headers={
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
            "Mcp-Method": "tools/call",
        },
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == MCP_HEADER_MISMATCH

    status, body = _post(
        server,
        _latest_request("tools/call", {"name": "clock.now", "arguments": {}}),
        headers=_latest_headers("tools/call", name="clock.convert"),
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == MCP_HEADER_MISMATCH

    status, body = _post(
        server,
        _latest_request(
            "tools/list",
            version="2099-01-01",
        ),
        headers=_latest_headers("tools/list", version="2099-01-01"),
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": MCP_UNSUPPORTED_PROTOCOL_VERSION,
        "message": "unsupported_protocol_version",
        "data": {
            "supported": [PROTOCOL_VERSION_LATEST, PROTOCOL_VERSION_LEGACY],
            "requested": "2099-01-01",
        },
    }

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers={
            **_latest_headers("tools/list"),
            "Mcp-Session-Id": "session-1",
            "Last-Event-ID": "7",
        },
    )
    assert status == 200 and body is not None
    assert "result" in body

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers={
            **_latest_headers("tools/list"),
            "Origin": "https://evil.test",
        },
    )
    assert status == 403
    assert body == {"error": "origin_not_allowed"}

    status, body = _post(
        server,
        _latest_request("tools/list"),
        headers={
            **_latest_headers("tools/list"),
            "Origin": "https://app.test",
        },
        allowed_origins=("https://app.test",),
    )
    assert status == 200 and body is not None

    status, body = _post(
        server,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert status == 202
    assert body is None

    status, body = handle_http_request(
        server, "POST", "/mcp", b"{not-json"
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": JSONRPC_PARSE_ERROR,
        "message": "parse_error",
    }
    assert body["id"] is None

    status, body = _post(
        server,
        {"method": "tools/list"},
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == JSONRPC_INVALID_REQUEST
    assert body["id"] is None

    assert handle_http_request(server, "GET", "/mcp", b"") == (
        405,
        {"error": "method_not_allowed"},
    )
    assert handle_http_request(server, "DELETE", "/mcp", b"") == (
        405,
        {"error": "method_not_allowed"},
    )
    assert handle_http_request(server, "POST", "/other", b"{}") == (
        404,
        {"error": "not_found"},
    )
    too_large = b"{" + b" " * MAX_HTTP_BODY_BYTES + b"}"
    assert handle_http_request(server, "POST", "/mcp", too_large) == (
        413,
        {"error": "request_too_large"},
    )

    status, body = _post(
        server,
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION_LEGACY,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
    )
    assert status == 200 and body is not None
    init = cast(dict[str, object], body["result"])
    assert init["serverInfo"] == {"name": "pda-clock", "version": "0.1.0"}
    assert init["protocolVersion"] == PROTOCOL_VERSION_LEGACY


def test_clock_http_asgi_handles_empty_notifications_and_methods() -> None:
    async def exercise() -> None:
        app = StreamableHttpApp(
            _clock(), allowed_origins=("https://app.test",)
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://bundle.test",
        ) as client:
            get_response = await client.get("/mcp")
            assert get_response.status_code == 405
            assert get_response.headers["allow"] == "POST"
            assert get_response.json() == {"error": "method_not_allowed"}
            delete_response = await client.delete("/mcp")
            assert delete_response.status_code == 405

            notification = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                },
            )
            assert notification.status_code == 202
            assert notification.content == b""
            assert notification.headers["content-length"] == "0"

            listed = await client.post(
                "/mcp",
                json=_latest_request("tools/list"),
                headers={
                    **_latest_headers("tools/list"),
                    "Mcp-Session-Id": "session-1",
                    "Last-Event-ID": "7",
                },
            )
            assert listed.status_code == 200
            assert "mcp-session-id" not in listed.headers
            assert "result" in listed.json()

            blocked = await client.post(
                "/mcp",
                json=_latest_request("tools/list"),
                headers={
                    **_latest_headers("tools/list"),
                    "Origin": "https://evil.test",
                },
            )
            assert blocked.status_code == 403

    asyncio.run(exercise())


class _ParamHeaderServer:
    @property
    def name(self) -> str:
        return "pda-param"

    def list_tools(self) -> list[dict[str, object]]:
        return [
            {
                "name": "param.echo",
                "description": "Echo an annotated value",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "value": {
                            "type": "string",
                            "x-mcp-header": "Value",
                        }
                    },
                    "required": ["value"],
                    "additionalProperties": False,
                },
                "outputSchema": {"type": "object"},
                "effect": Effect.SERVER_READ.value,
            }
        ]

    def list_widgets(self) -> list[dict[str, object]]:
        return []

    def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, object]:
        if name != "param.echo":
            raise TransportUnavailable("tool_unavailable")
        return {"value": arguments["value"]}


def test_bundled_dispatch_validates_mcp_param_headers() -> None:
    server = _ParamHeaderServer()
    payload = _latest_request(
        "tools/call",
        {"name": "param.echo", "arguments": {"value": "안녕"}},
    )
    base_headers = _latest_headers("tools/call", name="param.echo")
    status, body = handle_http_request(
        server,
        "POST",
        "/mcp",
        json.dumps(payload).encode(),
        headers={
            **base_headers,
            "Mcp-Param-Value": encode_header_value("안녕"),
        },
    )
    assert status == 200 and body is not None
    assert body["result"]["structuredContent"] == {"value": "안녕"}

    status, body = handle_http_request(
        server,
        "POST",
        "/mcp",
        json.dumps(payload).encode(),
        headers=base_headers,
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": MCP_HEADER_MISMATCH,
        "message": "header_mismatch",
    }

    status, body = handle_http_request(
        server,
        "POST",
        "/mcp",
        json.dumps(payload).encode(),
        headers={
            **base_headers,
            "Mcp-Param-Value": "different",
        },
    )
    assert status == 400 and body is not None
    assert body["error"]["code"] == MCP_HEADER_MISMATCH


def test_clock_stdio_persistent_loop_handles_latest_legacy_and_errors() -> None:
    command = shutil.which("pda-bundle-mcp")
    assert command
    lines: list[str] = ["{not-json\n"]
    expected_ids: list[object] = [None]

    def add(payload: dict[str, object], *, expected_id: object) -> None:
        lines.append(json.dumps({"jsonrpc": "2.0", **payload}) + "\n")
        expected_ids.append(expected_id)

    add(
        _latest_request("server/discover", request_id="discover"),
        expected_id="discover",
    )
    add(
        _latest_request(
            "tools/call",
            {"name": "clock.now", "arguments": {}},
            request_id="latest-call",
        ),
        expected_id="latest-call",
    )
    add(
        {
            "id": "bad-meta",
            "method": "tools/list",
            "params": {
                "_meta": {
                    META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST,
                }
            },
        },
        expected_id="bad-meta",
    )
    add(
        _latest_request(
            "tools/list",
            {"cursor": ""},
            request_id="cursor",
        ),
        expected_id="cursor",
    )
    add(
        {"id": "legacy-pre", "method": "tools/list"},
        expected_id="legacy-pre",
    )
    add({"id": "ping", "method": "ping"}, expected_id="ping")
    add(
        {
            "id": "init",
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION_LEGACY,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        expected_id="init",
    )
    lines.append(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
    )
    add({"id": "legacy-tools", "method": "tools/list"}, expected_id="legacy-tools")
    add(
        {
            "id": "legacy-call",
            "method": "tools/call",
            "params": {"name": "clock.now", "arguments": {}},
        },
        expected_id="legacy-call",
    )
    add(
        {"id": "unknown", "method": "unknown/method"},
        expected_id="unknown",
    )
    add(
        _latest_request(
            "tools/call",
            {"name": "clock.missing", "arguments": {}},
            request_id="unknown-tool",
        ),
        expected_id="unknown-tool",
    )
    add(
        _latest_request(
            "tools/call",
            {
                "name": "clock.now",
                "arguments": {"timezone": "Mars/Olympus"},
            },
            request_id="tool-error",
        ),
        expected_id="tool-error",
    )
    completed = subprocess.run(
        [command, "clock", "--timezone", "Asia/Seoul"],
        input="".join(lines),
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    responses = list(map(json.loads, completed.stdout.splitlines()))
    assert [item["id"] for item in responses] == expected_ids
    by_id = {item["id"]: item for item in responses if item["id"] is not None}

    parse_error = responses[0]
    assert parse_error["error"]["code"] == JSONRPC_PARSE_ERROR
    assert parse_error["id"] is None

    discovered = by_id["discover"]["result"]
    assert discovered["resultType"] == "complete"
    assert discovered["supportedVersions"] == [
        PROTOCOL_VERSION_LATEST,
        PROTOCOL_VERSION_LEGACY,
    ]
    assert discovered["_meta"][META_SERVER_INFO]["name"] == "pda-clock"

    latest_call = by_id["latest-call"]["result"]
    assert latest_call["structuredContent"]["timezone"] == "Asia/Seoul"
    assert latest_call["content"][0]["type"] == "text"

    assert by_id["bad-meta"]["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert by_id["cursor"]["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "invalid_cursor",
    }
    assert by_id["legacy-pre"]["error"] == {
        "code": JSONRPC_INVALID_REQUEST,
        "message": "not_initialized",
    }
    assert by_id["ping"]["result"] == {}
    init = by_id["init"]["result"]
    assert init["protocolVersion"] == PROTOCOL_VERSION_LEGACY
    assert init["serverInfo"]["name"] == "pda-clock"
    assert [
        item["name"] for item in by_id["legacy-tools"]["result"]["tools"]
    ] == ["clock.now", "clock.convert"]
    legacy_call = by_id["legacy-call"]["result"]
    assert legacy_call["structuredContent"]["timezone"] == "Asia/Seoul"
    assert cast(str, legacy_call["structuredContent"]["local"]).endswith("+09:00")
    assert cast(str, legacy_call["structuredContent"]["utc"]).endswith("Z")
    assert by_id["unknown"]["error"] == {
        "code": JSONRPC_METHOD_NOT_FOUND,
        "message": "method_not_found",
    }
    assert by_id["unknown-tool"]["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "unknown_tool",
    }
    tool_error = by_id["tool-error"]["result"]
    assert tool_error["isError"] is True
    assert tool_error["content"] == [{"type": "text", "text": "invalid_timezone"}]
