"""Bundled MCP default registration preserves user toggles and reconciles args."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from uuid import uuid4

from pda_mcp.bundled.seeding import (
    ensure_bundled_integrations,
    resolve_bundled_command,
)
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationSource,
    IntegrationUpdate,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import build_transport


def test_bundled_servers_are_seeded_once_and_reconciled(tmp_path: Path) -> None:
    async def exercise() -> None:
        command = shutil.which("pda-bundle-mcp")
        assert command
        assert resolve_bundled_command() == str(Path(command).resolve())
        allowed = frozenset({command})
        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=allowed,
            transport_factory=lambda item, secret: build_transport(
                item, command_allowlist=allowed, secret=secret, timeout=5.0
            ),
        )
        owner = uuid4()
        schedule_dir = tmp_path / "schedule"
        created = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="Asia/Seoul",
        )
        assert [item.label for item in created] == ["시계", "달력", "일정"]
        assert all(item.source is IntegrationSource.BUNDLED for item in created)
        assert all(item.enabled and not item.widget_enabled for item in created)
        by_label = {item.label: item for item in await manager.list_integrations(owner)}
        assert by_label["시계"].args == ("clock", "--timezone", "Asia/Seoul")
        assert by_label["달력"].args == ("calendar", "--timezone", "Asia/Seoul")
        assert by_label["일정"].args == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Asia/Seoul",
        )
        assert [
            tool.name for tool in await manager.list_tools(owner, by_label["시계"].id)
        ] == ["clock.now", "clock.convert"]
        assert [
            tool.name for tool in await manager.list_tools(owner, by_label["달력"].id)
        ] == [
            "calendar.today",
            "calendar.add_days",
            "calendar.weekday",
            "calendar.d_day",
        ]
        assert [
            tool.name for tool in await manager.list_tools(owner, by_label["일정"].id)
        ] == [
            "schedule.list",
            "schedule.read",
            "schedule.create",
            "schedule.update",
            "schedule.delete",
        ]
        assert await manager.list_widgets(owner, by_label["시계"].id) == []

        await manager.update(
            owner,
            by_label["시계"].id,
            IntegrationUpdate(enabled=False, widget_enabled=True),
        )
        await manager.update(
            owner,
            by_label["일정"].id,
            IntegrationUpdate(enabled=False, widget_enabled=True),
        )
        again = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="UTC",
        )
        assert again == []
        current = await manager.get(owner, by_label["시계"].id)
        assert current.enabled is False
        assert current.widget_enabled is True
        assert current.args == ("clock", "--timezone", "UTC")
        calendar = await manager.get(owner, by_label["달력"].id)
        assert calendar.args == ("calendar", "--timezone", "UTC")
        schedule = await manager.get(owner, by_label["일정"].id)
        assert schedule.enabled is False
        assert schedule.widget_enabled is True
        assert schedule.args == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "UTC",
        )
        assert len(await manager.list_integrations(owner)) == 3

    asyncio.run(exercise())


def test_seeding_does_not_overwrite_a_user_integration_with_the_same_label(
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
        user_clock = await manager.register(
            owner,
            IntegrationCreate(
                label="시계",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=("clock", "--timezone", "UTC"),
            ),
        )
        created = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=tmp_path / "schedule",
            timezone="Asia/Seoul",
        )
        assert [item.label for item in created] == ["달력", "일정"]
        kept = await manager.get(owner, user_clock.id)
        assert kept.source is IntegrationSource.USER
        assert kept.args == ("clock", "--timezone", "UTC")
        assert len(await manager.list_integrations(owner)) == 3

    asyncio.run(exercise())
