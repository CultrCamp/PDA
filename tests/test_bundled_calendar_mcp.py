"""Bundled calendar MCP: timezone-aware date arithmetic independent of schedules."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest

from pda_mcp.bundled.calendar import CalendarServer
from pda_mcp.bundled.http import StreamableHttpApp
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

NOW = datetime(2026, 12, 26, 15, 30, tzinfo=UTC)
HTTP_HOST = "bundle.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _fixed_now() -> datetime:
    return NOW


def _calendar(
    timezone: str = "Asia/Seoul",
    now: Callable[[], datetime] = _fixed_now,
    enabled: bool = True,
) -> CalendarServer:
    return CalendarServer(timezone=timezone, now=now, enabled=enabled)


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


def test_calendar_tools_expose_schemas_and_stay_separate_from_schedule() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_calendar())
        tools = {cast(str, item["name"]): item for item in await client.list_tools()}
        assert set(tools) == {
            "calendar.today",
            "calendar.add_days",
            "calendar.weekday",
            "calendar.d_day",
        }
        assert {name: item["effect"] for name, item in tools.items()} == {
            name: Effect.SERVER_READ.value for name in tools
        }
        for item in tools.values():
            assert isinstance(item["inputSchema"], dict)
            assert isinstance(item["outputSchema"], dict)
            assert item["schema_hash"]
        # Schedule data mutation belongs to the schedule MCP, never the calendar MCP.
        assert not any(name.startswith(("schedule.", "clock.")) for name in tools)
        widgets = await client.list_widgets()
        assert [item["widget_id"] for item in widgets] == ["calendar.date"]
        assert "placement" not in widgets[0]

    asyncio.run(exercise())


def test_calendar_today_handles_midnight_month_and_year_boundaries() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_calendar())
        today = await client.call_tool("calendar.today", {})
        assert today == {
            "date": "2026-12-27",
            "weekday": 7,
            "weekday_name": "Sunday",
            "timezone": "Asia/Seoul",
        }
        utc_today = await client.call_tool("calendar.today", {"timezone": "UTC"})
        assert utc_today["date"] == "2026-12-26"
        assert utc_today["weekday"] == 6
        assert utc_today["weekday_name"] == "Saturday"

        year_end = datetime(2026, 12, 31, 15, 30, tzinfo=UTC)
        boundary = MemoryBundledClient(_calendar(now=lambda: year_end))
        seoul = await boundary.call_tool("calendar.today", {})
        assert seoul["date"] == "2027-01-01"
        assert seoul["weekday"] == 5
        assert seoul["weekday_name"] == "Friday"
        utc = await boundary.call_tool("calendar.today", {"timezone": "UTC"})
        assert utc["date"] == "2026-12-31"
        assert utc["weekday"] == 4
        assert utc["weekday_name"] == "Thursday"

        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await client.call_tool("calendar.today", {"timezone": "Mars/Olympus"})
        with pytest.raises(TransportUnavailable, match="invalid_arguments"):
            await client.call_tool("calendar.today", {"extra": "x"})

    asyncio.run(exercise())


def test_calendar_defaults_to_server_timezone_and_rejects_blank_overrides() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_calendar(timezone="America/New_York"))
        today = await client.call_tool("calendar.today", {})
        assert today == {
            "date": "2026-12-26",
            "weekday": 6,
            "weekday_name": "Saturday",
            "timezone": "America/New_York",
        }
        explicit_none = await client.call_tool("calendar.today", {"timezone": None})
        assert explicit_none == today
        override = await client.call_tool("calendar.today", {"timezone": "Asia/Seoul"})
        assert override["date"] == "2026-12-27"
        assert override["timezone"] == "Asia/Seoul"
        for bad, code in (("", "invalid_arguments"), ("   ", "invalid_timezone")):
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool("calendar.today", {"timezone": bad})

        d_day = await client.call_tool("calendar.d_day", {"target": "2026-12-31"})
        assert d_day["base_date"] == "2026-12-26"
        assert d_day["days"] == 5
        assert d_day["label"] == "D-5"
        d_day_none = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-31", "timezone": None}
        )
        assert d_day_none == d_day
        d_day_override = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-31", "timezone": "Asia/Seoul"}
        )
        assert d_day_override["base_date"] == "2026-12-27"
        assert d_day_override["days"] == 4
        assert d_day_override["label"] == "D-4"
        d_day_explicit_base = await client.call_tool(
            "calendar.d_day",
            {
                "target": "2026-12-31",
                "base": "2026-12-26",
                "timezone": "Europe/Berlin",
            },
        )
        assert d_day_explicit_base["base_date"] == "2026-12-26"
        assert d_day_explicit_base["days"] == 5
        assert d_day_explicit_base["label"] == "D-5"
        for bad, code in (("", "invalid_arguments"), ("   ", "invalid_timezone")):
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool(
                    "calendar.d_day",
                    {"target": "2026-12-31", "timezone": bad},
                )
        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await client.call_tool(
                "calendar.d_day",
                {
                    "target": "2026-12-31",
                    "base": "2026-12-26",
                    "timezone": "Mars/Olympus",
                },
            )

    asyncio.run(exercise())


def test_calendar_add_days_handles_month_year_and_leap_boundaries() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_calendar())
        cases = [
            ("2026-01-31", 1, "2026-02-01", 7, "Sunday"),
            ("2026-12-31", 1, "2027-01-01", 5, "Friday"),
            ("2028-02-28", 1, "2028-02-29", 2, "Tuesday"),
            ("2028-02-29", 1, "2028-03-01", 3, "Wednesday"),
            ("2027-02-28", 1, "2027-03-01", 1, "Monday"),
            ("2026-03-01", -1, "2026-02-28", 6, "Saturday"),
            ("2026-12-26", 0, "2026-12-26", 6, "Saturday"),
        ]
        for base, days, expected, weekday, weekday_name in cases:
            result = await client.call_tool(
                "calendar.add_days", {"date": base, "days": days}
            )
            assert result == {
                "date": expected,
                "weekday": weekday,
                "weekday_name": weekday_name,
                "base_date": base,
                "days": days,
            }

        for arguments, code in [
            ({"date": "2026-02-30", "days": 1}, "invalid_date"),
            ({"date": "2026-2-3", "days": 1}, "invalid_arguments"),
            ({"date": "2026-12-26", "days": "x"}, "invalid_arguments"),
            ({"date": "9999-12-31", "days": 1}, "date_out_of_range"),
            ({"date": "0001-01-01", "days": -1}, "date_out_of_range"),
        ]:
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool("calendar.add_days", arguments)

    asyncio.run(exercise())


def test_calendar_weekday_and_d_day_calculation() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_calendar())
        assert await client.call_tool("calendar.weekday", {"date": "2026-12-26"}) == {
            "date": "2026-12-26",
            "weekday": 6,
            "weekday_name": "Saturday",
        }
        assert await client.call_tool("calendar.weekday", {"date": "2028-02-29"}) == {
            "date": "2028-02-29",
            "weekday": 2,
            "weekday_name": "Tuesday",
        }
        with pytest.raises(TransportUnavailable, match="invalid_date"):
            await client.call_tool("calendar.weekday", {"date": "2026-13-01"})

        future = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-31", "base": "2026-12-26"}
        )
        assert future == {
            "date": "2026-12-31",
            "weekday": 4,
            "weekday_name": "Thursday",
            "base_date": "2026-12-26",
            "days": 5,
            "label": "D-5",
        }
        today = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-26", "base": "2026-12-26"}
        )
        assert today["days"] == 0 and today["label"] == "D-Day"
        past = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-20", "base": "2026-12-26"}
        )
        assert past["days"] == -6 and past["label"] == "D+6"

        default_base = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-31"}
        )
        assert default_base["base_date"] == "2026-12-27"
        assert default_base["days"] == 4
        assert default_base["label"] == "D-4"
        utc_base = await client.call_tool(
            "calendar.d_day", {"target": "2026-12-31", "timezone": "UTC"}
        )
        assert utc_base["base_date"] == "2026-12-26"
        assert utc_base["days"] == 5
        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await client.call_tool(
                "calendar.d_day",
                {"target": "2026-12-31", "timezone": "Mars/Olympus"},
            )
        with pytest.raises(TransportUnavailable, match="invalid_date"):
            await client.call_tool("calendar.d_day", {"target": "2026-02-30"})
        with pytest.raises(TransportUnavailable, match="tool_unavailable"):
            await client.call_tool("calendar.missing", {})

    asyncio.run(exercise())


def test_calendar_widget_capability_renders_registered_template() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        server = _calendar()
        manager = MCPManager(
            store,
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda _, _secret: MemoryBundledClient(server),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="calendar",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        widgets = await manager.list_widgets(owner, integration.id)
        assert [item.widget_id for item in widgets] == ["calendar.date"]
        assert validate_widget_spec(widgets[0].model_dump()).template_hash
        today = await manager.call_tool(owner, integration.id, "calendar.today", {})
        rendered = await WidgetEngine(store).render(
            owner, WidgetRequest(widget_id="calendar.date", data=today)
        )
        assert "2026-12-27" in rendered.html
        assert "Sunday" in rendered.html
        assert "Asia/Seoul" in rendered.html
        d_day = await manager.call_tool(
            owner,
            integration.id,
            "calendar.d_day",
            {"target": "2026-12-31"},
        )
        rendered_dday = await WidgetEngine(store).render(
            owner, WidgetRequest(widget_id="calendar.date", data=d_day)
        )
        assert "D-4" in rendered_dday.html

    asyncio.run(exercise())


def test_calendar_stdio_transport_exposes_schemas_and_blocks_disabled_tools() -> None:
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
                label="calendar",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=("calendar", "--timezone", "Asia/Seoul"),
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {
            "calendar.today",
            "calendar.add_days",
            "calendar.weekday",
            "calendar.d_day",
        }
        assert all(item.effect is Effect.SERVER_READ for item in tools.values())
        assert [
            item.widget_id for item in await manager.list_widgets(owner, integration.id)
        ] == ["calendar.date"]
        result = await manager.call_tool(owner, integration.id, "calendar.today", {})
        assert cast(str, result["timezone"]) == "Asia/Seoul"
        assert len(cast(str, result["date"])) == 10

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(owner, integration.id, "calendar.today", {})
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_calendar_http_transport_exposes_schemas_and_blocks_disabled_tools() -> None:
    async def exercise() -> None:
        app = StreamableHttpApp(_calendar())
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
                label="calendar",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
                widget_enabled=True,
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {
            "calendar.today",
            "calendar.add_days",
            "calendar.weekday",
            "calendar.d_day",
        }
        result = await manager.call_tool(
            owner,
            integration.id,
            "calendar.add_days",
            {"date": "2028-02-28", "days": 1},
        )
        assert result["date"] == "2028-02-29"
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(
                owner, integration.id, "calendar.weekday", {"date": "2026-02-30"}
            )

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(owner, integration.id, "calendar.today", {})
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_calendar_tools_run_through_policy_audit_and_timeout_wrapper() -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda _, _secret: MemoryBundledClient(_calendar()),
        )
        await manager.register(
            owner,
            IntegrationCreate(
                label="calendar",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
            source=IntegrationSource.BUNDLED,
        )
        registered = await build_owner_tools(manager, owner)
        assert {
            item.definition.tool_id: item.definition.effect for item in registered
        } == {
            "calendar.calendar.today": Effect.SERVER_READ,
            "calendar.calendar.add_days": Effect.SERVER_READ,
            "calendar.calendar.weekday": Effect.SERVER_READ,
            "calendar.calendar.d_day": Effect.SERVER_READ,
        }
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(registered))
        principal = _principal(owner)
        reader = _reader(principal)
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        arguments: dict[str, Any] = {"resource_id": "calendar", "payload": {}}
        key = uuid4()
        call = await service.prepare(
            reader, trace, "calendar.calendar.today", arguments, key
        )
        assert call.status == "ready"
        receipt = await service.execute(
            reader, call.id, "calendar.calendar.today", arguments
        )
        assert receipt.status == "succeeded"
        assert receipt.result is not None
        assert receipt.result["date"] == "2026-12-27"
        assert [entry.event for entry in store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]
        assert all(entry.trace == trace for entry in store.audit)
        replay = await service.prepare(
            reader, trace, "calendar.calendar.today", arguments, key
        )
        assert replay.id == call.id
        assert [entry.event for entry in store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

        async def slow(request: httpx2.Request) -> httpx2.Response:
            del request
            raise httpx2.ReadTimeout("slow")

        timeout_store = InMemoryIntegrationStore()
        now = datetime.now(UTC)
        integration = Integration(
            id=uuid4(),
            owner_id=owner,
            label="calendar-timeout",
            kind=IntegrationKind.MCP_HTTP,
            endpoint=f"https://{HTTP_HOST}/mcp",
            enabled=True,
            created_at=now,
            updated_at=now,
        )
        await timeout_store.create_integration(integration)
        timeout_manager = MCPManager(
            timeout_store,
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda item, secret: StreamableHttpTransport(
                item,
                transport=httpx2.MockTransport(slow),
                validator=_public_validator(),
                timeout=0.02,
            ),
        )
        with pytest.raises(MCPServerUnavailable) as exc:
            await timeout_manager.call_tool(owner, integration.id, "calendar.today", {})
        assert exc.value.code == "transport_timeout"

    asyncio.run(exercise())
