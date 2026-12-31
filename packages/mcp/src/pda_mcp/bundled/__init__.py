"""Bundled MCP servers distributed with the project (ADR-025)."""

from pda_mcp.bundled.calendar import CalendarServer
from pda_mcp.bundled.catalog import BUNDLED_SPECS, BundledSpec
from pda_mcp.bundled.clock import ClockServer
from pda_mcp.bundled.http import StreamableHttpApp, create_http_server
from pda_mcp.bundled.schedule import (
    JsonScheduleStore,
    MemoryScheduleStore,
    ScheduleServer,
)
from pda_mcp.bundled.seeding import (
    ensure_bundled_integrations,
    resolve_bundled_command,
)
from pda_mcp.bundled.server import (
    BundledServer,
    MemoryBundledClient,
    build_tool_spec,
    dispatch,
)

__all__ = [
    "BUNDLED_SPECS",
    "BundledServer",
    "BundledSpec",
    "CalendarServer",
    "ClockServer",
    "JsonScheduleStore",
    "MemoryBundledClient",
    "MemoryScheduleStore",
    "ScheduleServer",
    "StreamableHttpApp",
    "build_tool_spec",
    "create_http_server",
    "dispatch",
    "ensure_bundled_integrations",
    "resolve_bundled_command",
]
