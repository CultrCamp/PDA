"""Seed bundled MCP integrations without overriding user toggles (ADR-025/031)."""

from __future__ import annotations

import shutil
import sysconfig
from pathlib import Path
from uuid import UUID

from pda_mcp.bundled.catalog import BUNDLED_SPECS, BundledSpec
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationSource,
    IntegrationUpdate,
)


def resolve_bundled_command() -> str | None:
    """Resolve the bundled MCP executable from this environment's scripts dir."""
    found = shutil.which("pda-bundle-mcp")
    if found is None:
        return None
    resolved = Path(found).resolve()
    scripts = Path(sysconfig.get_path("scripts")).resolve()
    if resolved.parent != scripts or not resolved.is_file():
        return None
    return str(resolved)


def _desired_args(
    spec: BundledSpec, *, timezone: str, schedule_data_dir: Path
) -> tuple[str, ...]:
    if spec.kind == "clock":
        return ("clock", "--timezone", timezone)
    if spec.kind == "calendar":
        return ("calendar", "--timezone", timezone)
    if spec.kind == "schedule":
        directory = str(Path(schedule_data_dir).expanduser().resolve())
        return (
            "schedule",
            "--data-dir",
            directory,
            "--resources",
            "default",
            "--timezone",
            timezone,
        )
    raise ValueError("unknown_bundled_kind")


async def ensure_bundled_integrations(
    manager: MCPManager,
    owner_id: UUID,
    *,
    schedule_data_dir: Path,
    timezone: str = "UTC",
    command: str | None = None,
) -> list[Integration]:
    """Create missing bundled integrations and reconcile server-owned arguments.

    Existing user ``enabled`` toggles are preserved. Widget support is
    determined automatically on registration and refresh.
    A user integration that already uses a bundled label is never overwritten.
    """
    executable = command or resolve_bundled_command()
    if executable is None or executable not in manager.command_allowlist:
        return []
    existing = await manager.list_integrations(owner_id)
    created: list[Integration] = []
    first_error: Exception | None = None
    for spec in BUNDLED_SPECS:
        try:
            desired = _desired_args(
                spec, timezone=timezone, schedule_data_dir=schedule_data_dir
            )
            bundled = next(
                (
                    item
                    for item in existing
                    if item.source is IntegrationSource.BUNDLED
                    and item.label == spec.label
                ),
                None,
            )
            if bundled is not None:
                if bundled.kind is IntegrationKind.MCP_STDIO and (
                    bundled.command != executable or bundled.args != desired
                ):
                    await manager.update(
                        owner_id,
                        bundled.id,
                        IntegrationUpdate(command=executable, args=desired),
                        preserve_bundled=True,
                    )
                continue
            if any(item.label == spec.label for item in existing):
                continue
            created.append(
                await manager.register(
                    owner_id,
                    IntegrationCreate(
                        label=spec.label,
                        kind=IntegrationKind.MCP_STDIO,
                        command=executable,
                        args=desired,
                        enabled=True,
                    ),
                    source=IntegrationSource.BUNDLED,
                )
            )
        except Exception as exc:  # noqa: BLE001 - reconcile remaining specs first.
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error
    return created


__all__ = ["ensure_bundled_integrations", "resolve_bundled_command"]
