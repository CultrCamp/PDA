"""Bundled MCP default registration preserves user toggles and reconciles args."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from pda_mcp.bundled.seeding import (
    ensure_bundled_integrations,
    resolve_bundled_command,
)
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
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
        assert all(
            item.enabled and not hasattr(item, "widget_enabled") for item in created
        )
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
        assert [
            widget.widget_id
            for widget in await manager.list_widgets(owner, by_label["시계"].id)
        ] == ["clock.time"]

        await manager.update(
            owner,
            by_label["시계"].id,
            IntegrationUpdate(enabled=False),
        )
        await manager.update(
            owner,
            by_label["일정"].id,
            IntegrationUpdate(enabled=False),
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
        assert current.source is IntegrationSource.BUNDLED
        assert current.enabled is False
        assert not hasattr(current, "widget_enabled")
        assert current.args == ("clock", "--timezone", "UTC")
        calendar = await manager.get(owner, by_label["달력"].id)
        assert calendar.source is IntegrationSource.BUNDLED
        assert calendar.args == ("calendar", "--timezone", "UTC")
        schedule = await manager.get(owner, by_label["일정"].id)
        assert schedule.source is IntegrationSource.BUNDLED
        assert schedule.enabled is False
        assert not hasattr(schedule, "widget_enabled")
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

        reconciled = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=tmp_path / "schedule",
            timezone="Europe/Berlin",
        )
        assert reconciled == []
        kept_after = await manager.get(owner, user_clock.id)
        assert kept_after.source is IntegrationSource.USER
        assert kept_after.args == ("clock", "--timezone", "UTC")
        bundled_after = {
            item.label: item
            for item in await manager.list_integrations(owner)
            if item.source is IntegrationSource.BUNDLED
        }
        assert bundled_after["달력"].args == (
            "calendar",
            "--timezone",
            "Europe/Berlin",
        )
        assert len(await manager.list_integrations(owner)) == 3

    asyncio.run(exercise())


def test_reconciliation_updates_clock_and_calendar_and_preserves_user_state(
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
        schedule_dir = tmp_path / "schedule"
        created = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="Asia/Seoul",
        )
        by_label = {item.label: item for item in created}
        clock = by_label["시계"]
        await manager.update(
            owner,
            clock.id,
            IntegrationUpdate(enabled=False),
        )
        user = await manager.register(
            owner,
            IntegrationCreate(
                label="사용자 시계",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=("clock", "--timezone", "America/Los_Angeles"),
            ),
        )
        reconciled = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="Europe/Berlin",
        )
        assert reconciled == []
        current = {item.label: item for item in await manager.list_integrations(owner)}
        assert len(current) == 4
        assert current["시계"].args == ("clock", "--timezone", "Europe/Berlin")
        assert current["시계"].source is IntegrationSource.BUNDLED
        assert current["시계"].enabled is False
        assert not hasattr(current["시계"], "widget_enabled")
        assert current["달력"].args == ("calendar", "--timezone", "Europe/Berlin")
        assert current["달력"].source is IntegrationSource.BUNDLED
        assert current["달력"].enabled is True
        assert not hasattr(current["달력"], "widget_enabled")
        assert current["일정"].args == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Europe/Berlin",
        )
        assert current["사용자 시계"].id == user.id
        assert current["사용자 시계"].source is IntegrationSource.USER
        assert current["사용자 시계"].args == (
            "clock",
            "--timezone",
            "America/Los_Angeles",
        )

    asyncio.run(exercise())


def test_reconciliation_continues_after_one_bundled_spec_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
        schedule_dir = tmp_path / "schedule"
        created = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="Asia/Seoul",
        )
        by_label = {item.label: item for item in created}
        clock_id = by_label["시계"].id
        real_update = manager.update
        failed: list[UUID] = []

        async def flaky_update(
            owner_id: UUID,
            integration_id: UUID,
            patch: IntegrationUpdate,
            *,
            preserve_bundled: bool = False,
        ) -> Integration:
            if integration_id == clock_id and not failed:
                failed.append(integration_id)
                raise RuntimeError("update failed")
            return await real_update(
                owner_id,
                integration_id,
                patch,
                preserve_bundled=preserve_bundled,
            )

        monkeypatch.setattr(manager, "update", flaky_update)

        with pytest.raises(RuntimeError, match="update failed"):
            await ensure_bundled_integrations(
                manager,
                owner,
                command=command,
                schedule_data_dir=schedule_dir,
                timezone="Europe/Berlin",
            )

        after_failure = {
            item.label: item for item in await manager.list_integrations(owner)
        }
        assert failed == [clock_id]
        assert after_failure["시계"].args == ("clock", "--timezone", "Asia/Seoul")
        assert after_failure["달력"].args == (
            "calendar",
            "--timezone",
            "Europe/Berlin",
        )
        assert after_failure["일정"].args == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Europe/Berlin",
        )

        reconciled = await ensure_bundled_integrations(
            manager,
            owner,
            command=command,
            schedule_data_dir=schedule_dir,
            timezone="Europe/Berlin",
        )
        assert reconciled == []
        final = {item.label: item for item in await manager.list_integrations(owner)}
        assert final["시계"].args == ("clock", "--timezone", "Europe/Berlin")
        assert final["달력"].args == ("calendar", "--timezone", "Europe/Berlin")

    asyncio.run(exercise())
