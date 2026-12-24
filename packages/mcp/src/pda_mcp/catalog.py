"""Build policy-wrapped tool definitions for one owner's active MCP integrations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from pda_mcp.manager import MCPManager
from pda_mcp.model import Integration, IntegrationKind, IntegrationTool
from pda_mcp.registry import MCPToolArguments
from pda_security.tools import (
    Effect,
    Identifier,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    Trace,
)

type _Invoke = Callable[[ToolArguments, Trace], Awaitable[dict[str, Any]]]

_IDENTIFIER = TypeAdapter(Identifier)


def _valid_identifier(value: str) -> bool:
    try:
        _IDENTIFIER.validate_python(value)
    except ValidationError:
        return False
    return True


def _tool_ids(integration: Integration, item: IntegrationTool) -> tuple[str, str]:
    """Return server tool ID and registered resource scope for one MCP tool."""
    if _valid_identifier(integration.label):
        return f"{integration.label}.{item.name}", integration.label
    return f"{integration.id}.{item.name}", str(integration.id)


def _is_source_profile(integration: Integration) -> bool:
    """Bundled pda-source profiles require SourcePolicy; never treat as generic MCP."""
    if integration.kind is not IntegrationKind.MCP_STDIO:
        return False
    return Path(integration.command or "").name.lower() in {
        "pda-source",
        "pda-source.exe",
    }


def _invoke(
    manager: MCPManager,
    owner_id: UUID,
    integration: Integration,
    name: str,
) -> _Invoke:
    async def call(arguments: ToolArguments, trace: Trace) -> dict[str, Any]:
        del trace
        payload = getattr(arguments, "payload", None) or {}
        result = await manager.call_tool(
            owner_id,
            integration.id,
            name,
            payload,
            expected_integration=integration,
        )
        return dict(result)

    return call


async def build_owner_tools(
    manager: MCPManager,
    owner_id: UUID,
    *,
    effect: Effect = Effect.SERVER_READ,
) -> list[RegisteredTool]:
    """List enabled MCP tools for the owner as policy-wrapped definitions.

    Only tools from enabled integrations and enabled tool entries are returned.
    The manager re-checks the integration on every call.
    """
    registered: list[RegisteredTool] = []
    for integration in await manager.list_integrations(owner_id):
        if not integration.enabled or _is_source_profile(integration):
            continue
        tools = await manager.list_tools(owner_id, integration.id)
        for item in tools:
            if not item.enabled:
                continue
            tool_id, resource_id = _tool_ids(integration, item)
            try:
                definition = ToolDefinition(
                    tool_id=tool_id,
                    effect=effect,
                    argument_type=MCPToolArguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({resource_id}),
                    enabled=True,
                    transport="mcp",
                )
            except ValidationError:
                # Never expose an ID that cannot be represented as a server tool.
                continue
            registered.append(
                RegisteredTool(
                    definition=definition,
                    invoke=_invoke(manager, owner_id, integration, item.name),
                    description=item.description,
                )
            )
    return registered


__all__ = ["build_owner_tools"]
