"""Source isolation at discovery, invocation and widget boundaries."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, MCPServerUnavailable
from pda_mcp.sources.config import Target
from pda_mcp.sources.server import SourceServer
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.widgets import WidgetEngine, WidgetRequest, render_template


def test_only_the_configured_source_and_resource_are_reachable() -> None:
    async def exercise() -> None:
        backend = AsyncMock(
            return_value={
                "results": [
                    {"id": "abc", "title": "<script>", "snippet": "source-secret"}
                ]
            }
        )
        server = SourceServer(
            source="knowledge",
            resource="manuals",
            target=Target(
                endpoint="https://kb.test/search",
                address="192.0.2.42",
                token="source-secret",
            ),
            fetch=backend,
        )
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            http_allowlist=frozenset({"kb.test"}),
            transport_factory=lambda _, _secret: server,
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="kb", endpoint="https://kb.test", widget_enabled=True
            ),
        )
        assert [
            tool.name for tool in await manager.list_tools(owner, integration.id)
        ] == ["knowledge.search"]
        for name, extra in [
            ("search.search", {}),
            ("knowledge.search", {"resource": "mail"}),
            ("knowledge.search", {"endpoint": "https://untrusted.test"}),
        ]:
            with pytest.raises(MCPServerUnavailable):
                await manager.call_tool(
                    owner,
                    integration.id,
                    name,
                    {"resource": "manuals", "query": "home", **extra},
                )
        backend.assert_not_awaited()
        result = await manager.call_tool(
            owner,
            integration.id,
            "knowledge.search",
            {"resource": "manuals", "query": "home"},
        )
        assert "source-secret" not in str(result)
        (widget,) = await manager.list_widgets(owner, integration.id)
        assert widget.template
        rendered = await WidgetEngine(store).render(
            owner, WidgetRequest(widget_id=widget.widget_id, data=result)
        )
        assert "&lt;script&gt;" in rendered.html and "manuals" in rendered.html
        assert (
            "TrackedDict" not in rendered.html and "source-secret" not in rendered.html
        )

    asyncio.run(exercise())


CASES = [
    ("http", "read", {}),
    ("tls", "read", {}),
    ("dns", "read", {}),
    ("tcp", "read", {}),
    ("icmp", "read", {}),
    ("mqtt", "read", {}),
    ("prometheus", "read", {}),
    ("alertmanager", "read", {}),
    ("ssh", "read", {}),
    ("container", "read", {}),
    ("schedule", "read", {"id": "wake"}),
    ("mail", "read", {"uid": "1"}),
    ("document", "read", {"name": "note.md"}),
    ("search", "search", {"query": "abc"}),
    ("weather", "current", {}),
    ("home", "state", {}),
    ("knowledge", "search", {"query": "abc"}),
]


@pytest.mark.parametrize("source,action,fields", CASES)
def test_source_contract(source: str, action: str, fields: dict[str, str]) -> None:
    from pda_mcp.templates import validate_widget_spec
    from pda_mcp.transports import TransportTimeout, TransportUnavailable

    async def exercise() -> None:
        async def slow(*args):
            await asyncio.sleep(1)
            return {}

        fetch = AsyncMock(
            return_value={"status": "<ok>", "token": "private", "raw": "Bearer demo"}
        )
        target = Target(
            endpoint="https://service.test", address="192.0.2.14", timeout=0.05
        )
        server = SourceServer(
            source=source, resource="registered", target=target, fetch=fetch
        )
        name = f"{source}.{action}"
        args = {"resource": "registered", **fields}
        assert name in [t["name"] for t in await server.list_tools()]
        with pytest.raises(TransportUnavailable):
            await server.call_tool(name, {**args, "resource": "foreign"})
        with pytest.raises(TransportUnavailable):
            await server.call_tool(name, {**args, "command": "extra"})
        disabled = SourceServer(
            source=source,
            resource="registered",
            target=target,
            enabled=False,
            fetch=fetch,
        )
        with pytest.raises(TransportUnavailable):
            await disabled.call_tool(name, args)
        fetch.assert_not_awaited()
        result = await server.call_tool(name, args)
        assert result == {
            "source": source,
            "resource": "registered",
            "data": {"status": "<ok>", "raw": "[redacted]"},
        }
        widget = validate_widget_spec((await server.list_widgets())[0])
        assert widget.template and widget.widget_id == source + ".result"
        html = render_template(widget.template, result)
        assert "&lt;ok&gt;" in html and "private" not in html
        fetch.side_effect = OSError("secret value")
        with pytest.raises(TransportUnavailable, match="^source_failed$"):
            await server.call_tool(name, args)
        fetch.side_effect = slow
        with pytest.raises(TransportTimeout, match="^source_timeout$"):
            await server.call_tool(name, args)

    asyncio.run(exercise())


def test_readonly_sources_cannot_be_made_writable() -> None:
    target = Target(endpoint="https://service.test", address="192.0.2.14")
    for source in ("mail", "knowledge", "container", "ssh", "search", "weather"):
        with pytest.raises(ValueError, match="read_only_source"):
            SourceServer(source=source, resource="sample", target=target, writable=True)
    for source in ("schedule", "document", "home"):
        readonly = SourceServer(source=source, resource="sample", target=target)
        assert len(asyncio.run(readonly.list_tools())) == 1
        writable = SourceServer(
            source=source, resource="sample", target=target, writable=True
        )
        assert len(asyncio.run(writable.list_tools())) > 1


def test_monitor_redacts_json_and_inline_credentials_in_mqtt_status() -> None:
    async def exercise() -> None:
        server = SourceServer(
            source="mqtt",
            resource="sensor",
            target=Target(endpoint="mqtts://node.test", address="192.0.2.18"),
            fetch=AsyncMock(
                return_value={
                    "status": '{"temperature": 21, "password": "private-password", "info": {"access_token":"private-token"}}',
                    "error": "Cookie: sessionId=private-session",
                }
            ),
        )
        data = await server.call_tool("mqtt.read", {"resource": "sensor"})
        assert "private-" not in str(data)
        assert "temperature" in str(data)

    asyncio.run(exercise())
