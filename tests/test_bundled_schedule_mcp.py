"""Bundled schedule MCP: resource-scoped events, VTODOs and reminders (ADR-025)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest

from pda_mcp.bundled.http import StreamableHttpApp, handle_http_request
from pda_mcp.bundled.schedule import (
    JsonScheduleStore,
    MemoryScheduleStore,
    ScheduleServer,
    ScheduleStore,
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
    MCP_PROTOCOL_VERSION_HEADER,
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    PDA_META_TOOL_EFFECT,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    MCPToolErrorResult,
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

NOW = datetime(2026, 12, 26, 1, 0, tzinfo=UTC)
HTTP_HOST = "bundle.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


EVENT_ARGS: dict[str, Any] = {
    "resource": "personal",
    "kind": "event",
    "title": "치과",
    "at": "2026-12-27T09:00:00",
    "timezone": "Asia/Seoul",
    "repeat": "weekly",
}


def _fixed_now() -> datetime:
    return NOW


def _server(
    store: ScheduleStore | None = None,
    resources: tuple[str, ...] = ("personal", "work"),
    enabled: bool = True,
    timezone: str = "UTC",
) -> ScheduleServer:
    return ScheduleServer(
        store=store or MemoryScheduleStore(),
        resources=resources,
        enabled=enabled,
        timezone=timezone,
        now=_fixed_now,
    )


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
) -> dict[str, object]:
    body: dict[str, object] = dict(params or {})
    body["_meta"] = {
        META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST,
        META_CLIENT_CAPABILITIES: {},
    }
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": body,
    }


def _latest_headers(method: str, *, name: str | None = None) -> dict[str, str]:
    headers = {
        MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    return headers


def _post(
    server: ScheduleServer,
    payload: dict[str, object],
    headers: dict[str, str],
) -> tuple[int, dict[str, object] | None]:
    return handle_http_request(
        server,
        "POST",
        "/mcp",
        json.dumps(payload).encode(),
        headers=headers,
    )


def test_schedule_tools_expose_crud_schemas_and_stay_separate_from_calendar() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_server())
        tools = {cast(str, item["name"]): item for item in await client.list_tools()}
        assert set(tools) == {
            "schedule.list",
            "schedule.read",
            "schedule.create",
            "schedule.update",
            "schedule.delete",
        }
        assert {name: item["effect"] for name, item in tools.items()} == {
            "schedule.list": Effect.CALENDAR_READ.value,
            "schedule.read": Effect.CALENDAR_READ.value,
            "schedule.create": Effect.CALENDAR_WRITE.value,
            "schedule.update": Effect.CALENDAR_WRITE.value,
            "schedule.delete": Effect.CALENDAR_WRITE.value,
        }
        for item in tools.values():
            assert isinstance(item["inputSchema"], dict)
            assert isinstance(item["outputSchema"], dict)
            assert item["schema_hash"]
        create_input = cast(dict[str, object], tools["schedule.create"]["inputSchema"])
        assert "timezone" not in cast(list[str], create_input["required"])
        assert "timezone" in cast(dict[str, object], create_input["properties"])
        update_input = cast(dict[str, object], tools["schedule.update"]["inputSchema"])
        assert "timezone" not in cast(list[str], update_input["required"])
        # Date arithmetic belongs to the calendar MCP, never the schedule MCP.
        assert not any(
            name.startswith(("calendar.", "date.", "clock.")) for name in tools
        )
        widgets = await client.list_widgets()
        assert [item["widget_id"] for item in widgets] == ["schedule.items"]
        assert "placement" not in widgets[0]

    asyncio.run(exercise())


def test_schedule_crud_roundtrip_covers_event_vtodo_and_reminder() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_server())
        created_event = await client.call_tool("schedule.create", EVENT_ARGS)
        assert created_event["created"] is True
        event = cast(dict[str, Any], created_event["item"])
        event_id = cast(str, event["id"])
        assert event_id
        assert event["kind"] == "event"
        assert event["title"] == "치과"
        assert event["at"] == "2026-12-27T09:00:00+09:00"
        assert event["at_utc"] == "2026-12-27T00:00:00Z"
        assert event["timezone"] == "Asia/Seoul"
        assert event["repeat"] == "weekly"

        created_todo = await client.call_tool(
            "schedule.create",
            {
                "resource": "personal",
                "kind": "vtodo",
                "title": "보고서",
                "at": "2026-12-28T18:00:00+09:00",
                "timezone": "Asia/Seoul",
            },
        )
        todo = cast(dict[str, Any], created_todo["item"])
        assert todo["kind"] == "vtodo"
        assert todo["repeat"] == "none"

        created_reminder = await client.call_tool(
            "schedule.create",
            {
                "resource": "work",
                "kind": "reminder",
                "title": "회의 알림",
                "at": "2026-12-29T08:30:00Z",
                "timezone": "America/New_York",
                "repeat": "daily",
            },
        )
        reminder = cast(dict[str, Any], created_reminder["item"])
        assert reminder["at"] == "2026-12-29T03:30:00-05:00"
        assert reminder["at_utc"] == "2026-12-29T08:30:00Z"
        assert reminder["timezone"] == "America/New_York"

        personal = await client.call_tool("schedule.list", {"resource": "personal"})
        personal_items = cast(list[dict[str, Any]], personal["items"])
        assert [item["id"] for item in personal_items] == [
            event_id,
            cast(str, todo["id"]),
        ]
        todos = await client.call_tool(
            "schedule.list", {"resource": "personal", "kind": "vtodo"}
        )
        assert [item["id"] for item in cast(list[dict[str, Any]], todos["items"])] == [
            todo["id"]
        ]
        work = await client.call_tool("schedule.list", {"resource": "work"})
        assert [item["kind"] for item in cast(list[dict[str, Any]], work["items"])] == [
            "reminder"
        ]

        read = await client.call_tool(
            "schedule.read", {"resource": "personal", "id": event_id}
        )
        assert cast(dict[str, Any], read["item"])["title"] == "치과"

        updated = await client.call_tool(
            "schedule.update",
            {
                "resource": "personal",
                "id": event_id,
                "title": "치과 재방문",
                "at": "2026-12-27T10:00:00",
                "repeat": "none",
            },
        )
        item = cast(dict[str, Any], updated["item"])
        assert item["title"] == "치과 재방문"
        assert item["at"] == "2026-12-27T10:00:00+09:00"
        assert item["at_utc"] == "2026-12-27T01:00:00Z"
        assert item["repeat"] == "none"

        deleted = await client.call_tool(
            "schedule.delete", {"resource": "personal", "id": cast(str, todo["id"])}
        )
        assert deleted == {
            "resource": "personal",
            "id": todo["id"],
            "deleted": True,
        }
        with pytest.raises(TransportUnavailable, match="item_not_found"):
            await client.call_tool(
                "schedule.read", {"resource": "personal", "id": todo["id"]}
            )

    asyncio.run(exercise())


def test_schedule_validates_timezone_recurrence_resource_and_arguments() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_server())
        invalid_calls: list[tuple[str, dict[str, Any], str]] = [
            ("schedule.list", {"resource": "other"}, "resource_scope_denied"),
            (
                "schedule.create",
                {**EVENT_ARGS, "resource": "other"},
                "resource_scope_denied",
            ),
            (
                "schedule.create",
                {**EVENT_ARGS, "timezone": "Mars/Olympus"},
                "invalid_timezone",
            ),
            (
                "schedule.create",
                {
                    **EVENT_ARGS,
                    "at": "2026-03-08T02:30:00",
                    "timezone": "America/New_York",
                },
                "invalid_local_time",
            ),
            ("schedule.create", {**EVENT_ARGS, "at": "not-a-date"}, "invalid_time"),
            (
                "schedule.create",
                {**EVENT_ARGS, "repeat": "hourly"},
                "invalid_arguments",
            ),
            ("schedule.create", {**EVENT_ARGS, "kind": "task"}, "invalid_arguments"),
            ("schedule.create", {**EVENT_ARGS, "title": "a\nb"}, "invalid_title"),
            ("schedule.create", {**EVENT_ARGS, "id": "../escape"}, "invalid_id"),
            (
                "schedule.list",
                {
                    "resource": "personal",
                    "from_at": "2026-12-28T00:00:00Z",
                    "to_at": "2026-12-27T00:00:00Z",
                },
                "invalid_range",
            ),
            (
                "schedule.list",
                {"resource": "personal", "from_at": "2026-12-27T00:00:00"},
                "invalid_time",
            ),
            (
                "schedule.read",
                {"resource": "personal", "id": "missing"},
                "item_not_found",
            ),
            (
                "schedule.update",
                {"resource": "personal", "id": "missing", "title": "x"},
                "item_not_found",
            ),
            (
                "schedule.delete",
                {"resource": "personal", "id": "missing"},
                "item_not_found",
            ),
            ("schedule.create", {"resource": "personal"}, "invalid_arguments"),
            ("schedule.missing", {}, "tool_unavailable"),
        ]
        for name, arguments, code in invalid_calls:
            with pytest.raises(TransportUnavailable, match=code):
                await client.call_tool(name, arguments)

        created = await client.call_tool(
            "schedule.create", {**EVENT_ARGS, "id": "item-1"}
        )
        assert created["created"] is True
        with pytest.raises(TransportUnavailable, match="duplicate_id"):
            await client.call_tool(
                "schedule.create", {**EVENT_ARGS, "id": "item-1", "title": "다른 일정"}
            )
        with pytest.raises(TransportUnavailable, match="invalid_arguments"):
            await client.call_tool(
                "schedule.update", {"resource": "personal", "id": "item-1"}
            )

        ranged = await client.call_tool(
            "schedule.list",
            {
                "resource": "personal",
                "from_at": "2026-12-27T00:00:00Z",
                "to_at": "2026-12-27T00:00:00Z",
            },
        )
        assert [item["id"] for item in cast(list[dict[str, Any]], ranged["items"])] == [
            "item-1"
        ]

    asyncio.run(exercise())


def test_schedule_server_rejects_invalid_default_timezone() -> None:
    with pytest.raises(ValueError, match="invalid_timezone"):
        ScheduleServer(store=MemoryScheduleStore(), timezone="Invalid/Zone")


def test_schedule_create_omitting_timezone_uses_server_default() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_server(timezone="Asia/Seoul"))
        created = await client.call_tool(
            "schedule.create",
            {
                "resource": "personal",
                "kind": "event",
                "title": "치과",
                "at": "2026-12-27T09:00:00",
            },
        )
        item = cast(dict[str, Any], created["item"])
        assert item["timezone"] == "Asia/Seoul"
        assert item["at"] == "2026-12-27T09:00:00+09:00"
        assert item["at_utc"] == "2026-12-27T00:00:00Z"

        overridden = await client.call_tool(
            "schedule.create",
            {
                "resource": "personal",
                "kind": "event",
                "title": "회의",
                "at": "2026-12-27T09:00:00",
                "timezone": "America/New_York",
            },
        )
        overridden_item = cast(dict[str, Any], overridden["item"])
        assert overridden_item["timezone"] == "America/New_York"
        assert overridden_item["at"] == "2026-12-27T09:00:00-05:00"
        assert overridden_item["at_utc"] == "2026-12-27T14:00:00Z"

        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await client.call_tool(
                "schedule.create",
                {
                    "resource": "personal",
                    "kind": "event",
                    "title": "잘못된 시간대",
                    "at": "2026-12-27T09:00:00",
                    "timezone": "Invalid/Zone",
                },
            )

    asyncio.run(exercise())


def test_schedule_update_preserves_or_overrides_timezone() -> None:
    async def exercise() -> None:
        store = MemoryScheduleStore()
        creator = MemoryBundledClient(_server(store=store, timezone="Asia/Seoul"))
        created = await creator.call_tool(
            "schedule.create",
            {
                "resource": "personal",
                "kind": "event",
                "title": "치과",
                "at": "2026-12-27T09:00:00",
            },
        )
        item_id = cast(str, cast(dict[str, Any], created["item"])["id"])

        other = MemoryBundledClient(_server(store=store, timezone="Europe/Berlin"))
        updated = await other.call_tool(
            "schedule.update",
            {
                "resource": "personal",
                "id": item_id,
                "at": "2026-12-27T10:00:00",
            },
        )
        item = cast(dict[str, Any], updated["item"])
        assert item["timezone"] == "Asia/Seoul"
        assert item["at"] == "2026-12-27T10:00:00+09:00"
        assert item["at_utc"] == "2026-12-27T01:00:00Z"

        changed = await other.call_tool(
            "schedule.update",
            {
                "resource": "personal",
                "id": item_id,
                "timezone": "America/New_York",
            },
        )
        changed_item = cast(dict[str, Any], changed["item"])
        assert changed_item["timezone"] == "America/New_York"
        assert changed_item["at"] == "2026-12-26T20:00:00-05:00"
        assert changed_item["at_utc"] == "2026-12-27T01:00:00Z"

        with pytest.raises(TransportUnavailable, match="invalid_timezone"):
            await other.call_tool(
                "schedule.update",
                {
                    "resource": "personal",
                    "id": item_id,
                    "timezone": "Invalid/Zone",
                },
            )

    asyncio.run(exercise())


def test_schedule_create_deduplicates_idempotency_keys() -> None:
    async def exercise() -> None:
        client = MemoryBundledClient(_server())
        first = await client.call_tool(
            "schedule.create", {**EVENT_ARGS, "idempotency_key": "retry-1"}
        )
        assert first["created"] is True
        first_item = cast(dict[str, Any], first["item"])
        again = await client.call_tool(
            "schedule.create", {**EVENT_ARGS, "idempotency_key": "retry-1"}
        )
        assert again["created"] is False
        assert cast(dict[str, Any], again["item"])["id"] == first_item["id"]
        with pytest.raises(TransportUnavailable, match="idempotency_conflict"):
            await client.call_tool(
                "schedule.create",
                {
                    **EVENT_ARGS,
                    "title": "다른 일정",
                    "idempotency_key": "retry-1",
                },
            )
        listed = await client.call_tool("schedule.list", {"resource": "personal"})
        assert len(cast(list[object], listed["items"])) == 1

        other = await client.call_tool("schedule.create", EVENT_ARGS)
        assert cast(dict[str, Any], other["item"])["id"] != first_item["id"]

    asyncio.run(exercise())


def test_schedule_persists_to_configured_local_store_and_isolates_resources(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        first = MemoryBundledClient(_server(store=JsonScheduleStore(tmp_path)))
        await first.call_tool("schedule.create", EVENT_ARGS)
        await first.call_tool(
            "schedule.create",
            {
                "resource": "work",
                "kind": "vtodo",
                "title": "업무 보고",
                "at": "2026-12-28T09:00:00+09:00",
                "timezone": "Asia/Seoul",
            },
        )
        personal_file = tmp_path / "personal.json"
        work_file = tmp_path / "work.json"
        assert personal_file.is_file() and work_file.is_file()
        assert "업무 보고" not in personal_file.read_text(encoding="utf-8")
        assert "치과" not in work_file.read_text(encoding="utf-8")
        payload = json.loads(personal_file.read_text(encoding="utf-8"))
        assert payload["resource"] == "personal"
        assert payload["version"] == 1

        second = MemoryBundledClient(_server(store=JsonScheduleStore(tmp_path)))
        personal = await second.call_tool("schedule.list", {"resource": "personal"})
        assert [
            item["title"] for item in cast(list[dict[str, Any]], personal["items"])
        ] == ["치과"]
        work = await second.call_tool("schedule.list", {"resource": "work"})
        assert [item["kind"] for item in cast(list[dict[str, Any]], work["items"])] == [
            "vtodo"
        ]

        broken = tmp_path / "broken.json"
        broken.write_text("{not-json", encoding="utf-8")
        with pytest.raises(TransportUnavailable, match="storage_invalid"):
            await MemoryBundledClient(
                _server(
                    store=JsonScheduleStore(tmp_path),
                    resources=("broken",),
                )
            ).call_tool("schedule.list", {"resource": "broken"})

    asyncio.run(exercise())


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_json_schedule_store_creates_owner_only_files_and_directory(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "schedule"
    store = JsonScheduleStore(directory)
    store.save("personal", [])
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    file_path = directory / "personal.json"
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600
    assert [entry.name for entry in directory.iterdir()] == ["personal.json"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_json_schedule_store_tightens_existing_permissions(tmp_path: Path) -> None:
    directory = tmp_path / "schedule"
    directory.mkdir(mode=0o755)
    os.chmod(directory, 0o755)
    file_path = directory / "personal.json"
    file_path.write_text("{}", encoding="utf-8")
    os.chmod(file_path, 0o644)
    store = JsonScheduleStore(directory)
    store.save("personal", [])
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o600
    assert [entry.name for entry in directory.iterdir()] == ["personal.json"]


def test_json_schedule_store_removes_temp_file_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "schedule"
    store = JsonScheduleStore(directory)

    def fail_replace(source: object, destination: object) -> None:
        del source, destination
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(TransportUnavailable, match="storage_unavailable"):
        store.save("personal", [])
    assert list(directory.iterdir()) == []


def test_schedule_widget_capability_renders_escaped_items() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        server = _server()
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: MemoryBundledClient(server),
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="schedule",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
            source=IntegrationSource.BUNDLED,
        )
        widgets = await manager.list_widgets(owner, integration.id)
        assert [item.widget_id for item in widgets] == ["schedule.items"]
        assert validate_widget_spec(widgets[0].model_dump()).template_hash
        await manager.call_tool(
            owner,
            integration.id,
            "schedule.create",
            {**EVENT_ARGS, "title": "<script>alert(1)</script>"},
        )
        result = await manager.call_tool(
            owner, integration.id, "schedule.list", {"resource": "personal"}
        )
        rendered = await WidgetEngine(store).render(
            owner, WidgetRequest(widget_id="schedule.items", data=result)
        )
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered.html
        assert "<script>" not in rendered.html
        assert "치과" not in rendered.html
        assert "personal" in rendered.html

    asyncio.run(exercise())


def test_schedule_stdio_transport_persists_and_blocks_disabled_tools(
    tmp_path: Path,
) -> None:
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
                label="schedule",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=(
                    "schedule",
                    "--data-dir",
                    str(tmp_path),
                    "--resources",
                    "personal,work",
                ),
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {
            "schedule.list",
            "schedule.read",
            "schedule.create",
            "schedule.update",
            "schedule.delete",
        }
        assert tools["schedule.create"].effect is Effect.CALENDAR_WRITE
        assert tools["schedule.list"].effect is Effect.CALENDAR_READ
        assert [
            item.widget_id for item in await manager.list_widgets(owner, integration.id)
        ] == ["schedule.items"]
        await manager.call_tool(owner, integration.id, "schedule.create", EVENT_ARGS)
        listed = await manager.call_tool(
            owner, integration.id, "schedule.list", {"resource": "personal"}
        )
        assert [
            item["title"] for item in cast(list[dict[str, Any]], listed["items"])
        ] == ["치과"]

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(
                owner, integration.id, "schedule.list", {"resource": "personal"}
            )
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_schedule_stdio_uses_configured_default_timezone(tmp_path: Path) -> None:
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
                label="schedule",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=(
                    "schedule",
                    "--data-dir",
                    str(tmp_path),
                    "--resources",
                    "default",
                    "--timezone",
                    "America/New_York",
                ),
            ),
            source=IntegrationSource.BUNDLED,
        )
        created = await manager.call_tool(
            owner,
            integration.id,
            "schedule.create",
            {
                "resource": "default",
                "kind": "event",
                "title": "치과",
                "at": "2026-12-27T09:00:00",
            },
        )
        item = cast(dict[str, Any], created["item"])
        assert item["timezone"] == "America/New_York"
        assert item["at"] == "2026-12-27T09:00:00-05:00"
        assert item["at_utc"] == "2026-12-27T14:00:00Z"

    asyncio.run(exercise())


def test_schedule_http_transport_exposes_schemas_and_blocks_disabled_tools() -> None:
    async def exercise() -> None:
        app = StreamableHttpApp(_server())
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
                label="schedule",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
            source=IntegrationSource.BUNDLED,
        )
        tools = {
            item.name: item for item in await manager.list_tools(owner, integration.id)
        }
        assert set(tools) == {
            "schedule.list",
            "schedule.read",
            "schedule.create",
            "schedule.update",
            "schedule.delete",
        }
        assert tools["schedule.delete"].effect is Effect.CALENDAR_WRITE
        created = await manager.call_tool(
            owner, integration.id, "schedule.create", EVENT_ARGS
        )
        assert created["created"] is True
        error = await manager.call_tool(
            owner,
            integration.id,
            "schedule.list",
            {"resource": "other"},
        )
        assert isinstance(error, MCPToolErrorResult)
        assert error.as_dict()["isError"] is True

        await manager.update(owner, integration.id, IntegrationUpdate(enabled=False))
        assert await manager.list_tools(owner, integration.id) == []
        with pytest.raises(MCPServerUnavailable) as exc:
            await manager.call_tool(
                owner, integration.id, "schedule.list", {"resource": "personal"}
            )
        assert exc.value.code == "integration_disabled"

    asyncio.run(exercise())


def test_schedule_tools_run_through_policy_audit_and_idempotency_wrapper() -> None:
    async def exercise() -> None:
        owner = uuid4()
        server = _server()
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: MemoryBundledClient(server),
        )
        await manager.register(
            owner,
            IntegrationCreate(
                label="schedule",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
            source=IntegrationSource.BUNDLED,
        )
        registered = await build_owner_tools(manager, owner)
        assert {
            item.definition.tool_id: item.definition.effect for item in registered
        } == {
            "schedule.schedule.list": Effect.CALENDAR_READ,
            "schedule.schedule.read": Effect.CALENDAR_READ,
            "schedule.schedule.create": Effect.CALENDAR_WRITE,
            "schedule.schedule.update": Effect.CALENDAR_WRITE,
            "schedule.schedule.delete": Effect.CALENDAR_WRITE,
        }
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(registered))
        principal = _principal(owner)
        reader = _reader(principal)
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        arguments: dict[str, Any] = {
            "resource_id": "schedule",
            **EVENT_ARGS,
        }
        key = uuid4()
        call = await service.prepare(
            reader, trace, "schedule.schedule.create", arguments, key
        )
        assert call.status == "ready"
        receipt = await service.execute(
            reader, call.id, "schedule.schedule.create", arguments
        )
        assert receipt.status == "succeeded"
        assert receipt.result is not None
        assert receipt.result["created"] is True
        assert [entry.event for entry in store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]
        assert all(entry.trace == trace for entry in store.audit)
        replay = await service.prepare(
            reader, trace, "schedule.schedule.create", arguments, key
        )
        assert replay.id == call.id
        listed = server.call_tool("schedule.list", {"resource": "personal"})
        assert len(cast(list[object], listed["items"])) == 1

    asyncio.run(exercise())


def test_schedule_transport_timeout_is_enforced_by_the_manager() -> None:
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
            label="schedule",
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
            await manager.call_tool(
                owner, integration.id, "schedule.list", {"resource": "personal"}
            )
        assert exc.value.code == "transport_timeout"

    asyncio.run(exercise())


def test_schedule_latest_protocol_discovery_tools_and_errors() -> None:
    server = _server()
    status, body = _post(
        server,
        _latest_request("server/discover"),
        _latest_headers("server/discover"),
    )
    assert status == 200 and body is not None
    discovered = cast(dict[str, object], body["result"])
    assert discovered["resultType"] == "complete"
    assert discovered["supportedVersions"] == [
        PROTOCOL_VERSION_LATEST,
        PROTOCOL_VERSION_LEGACY,
    ]
    assert discovered["_meta"] == {
        META_SERVER_INFO: {"name": "pda-schedule", "version": "0.1.0"}
    }
    assert discovered["ttlMs"] == 60_000
    assert discovered["cacheScope"] == "private"

    status, body = _post(
        server,
        _latest_request("tools/list"),
        _latest_headers("tools/list"),
    )
    assert status == 200 and body is not None
    tools = cast(
        list[dict[str, object]],
        cast(dict[str, object], body["result"])["tools"],
    )
    assert [item["name"] for item in tools] == [
        "schedule.list",
        "schedule.read",
        "schedule.create",
        "schedule.update",
        "schedule.delete",
    ]
    expected_effects = {
        "schedule.list": Effect.CALENDAR_READ.value,
        "schedule.read": Effect.CALENDAR_READ.value,
        "schedule.create": Effect.CALENDAR_WRITE.value,
        "schedule.update": Effect.CALENDAR_WRITE.value,
        "schedule.delete": Effect.CALENDAR_WRITE.value,
    }
    for item in tools:
        assert "effect" not in item
        assert "schema_hash" not in item
        assert item["_meta"] == {
            PDA_META_TOOL_EFFECT: expected_effects[cast(str, item["name"])]
        }

    status, body = _post(
        server,
        _latest_request(
            "tools/call",
            {"name": "schedule.create", "arguments": EVENT_ARGS},
        ),
        _latest_headers("tools/call", name="schedule.create"),
    )
    assert status == 200 and body is not None
    called = cast(dict[str, object], body["result"])
    assert called["resultType"] == "complete"
    created = cast(dict[str, object], called["structuredContent"])
    assert created["created"] is True
    assert cast(dict[str, Any], created["item"])["title"] == "치과"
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
            {
                "name": "schedule.list",
                "arguments": {"resource": "other"},
            },
        ),
        _latest_headers("tools/call", name="schedule.list"),
    )
    assert status == 200 and body is not None
    failed = cast(dict[str, object], body["result"])
    assert failed["isError"] is True
    assert failed["content"] == [
        {"type": "text", "text": "resource_scope_denied"}
    ]
    assert "structuredContent" not in failed

    status, body = _post(
        server,
        _latest_request(
            "tools/call",
            {"name": "schedule.missing", "arguments": {}},
        ),
        _latest_headers("tools/call", name="schedule.missing"),
    )
    assert status == 400 and body is not None
    assert body["error"] == {
        "code": JSONRPC_INVALID_PARAMS,
        "message": "unknown_tool",
    }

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
        {},
    )
    assert status == 200 and body is not None
    init = cast(dict[str, object], body["result"])
    assert init["serverInfo"] == {"name": "pda-schedule", "version": "0.1.0"}
    assert init["protocolVersion"] == PROTOCOL_VERSION_LEGACY
