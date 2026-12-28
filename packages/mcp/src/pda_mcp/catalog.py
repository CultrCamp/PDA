"""Build policy-wrapped tool definitions for one owner's active MCP integrations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from pda_mcp.manager import MCPManager, classify_tool_effect
from pda_mcp.model import (
    Integration,
    IntegrationKind,
    IntegrationMissing,
    IntegrationTool,
)
from pda_mcp.registry import MCPToolArguments
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    Trace,
    valid_identifier,
)

type _Invoke = Callable[[ToolArguments, Trace], Awaitable[dict[str, Any]]]


def _tool_ids(integration: Integration, item: IntegrationTool) -> tuple[str, str]:
    """Return server tool ID and registered resource scope for one MCP tool."""
    if valid_identifier(integration.label):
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
    item: IntegrationTool,
    effective_effect: Effect,
) -> _Invoke:
    async def call(arguments: ToolArguments, trace: Trace) -> dict[str, Any]:
        del trace
        payload = getattr(arguments, "payload", None) or {}
        result = await manager.call_tool(
            owner_id,
            integration.id,
            item.name,
            payload,
            expected_integration=integration,
            expected_tool=item,
            expected_effect=effective_effect,
        )
        return dict(result)

    return call


def _revalidate(
    manager: MCPManager,
    owner_id: UUID,
    integration: Integration,
    item: IntegrationTool,
    effective_effect: Effect,
) -> Callable[[], Awaitable[None]]:
    async def check() -> None:
        try:
            current_integration = await manager.get(owner_id, integration.id)
        except IntegrationMissing:
            raise ToolError("tool_disabled", 403) from None
        if not current_integration.enabled:
            raise ToolError("tool_disabled", 403)
        if current_integration != integration:
            raise ToolError("tool_definition_changed", 409)
        tools = await manager.list_tools(owner_id, integration.id)
        current = next((tool for tool in tools if tool.name == item.name), None)
        if current is None or not current.enabled:
            raise ToolError("tool_disabled", 403)
        if (
            current.integration_id != item.integration_id
            or current.name != item.name
            or current.schema_hash != item.schema_hash
            or current.description != item.description
            or current.effect != item.effect
            or classify_tool_effect(current_integration, current.name, current.effect)
            != effective_effect
        ):
            raise ToolError("tool_definition_changed", 409)

    return check


async def build_owner_tools(
    manager: MCPManager,
    owner_id: UUID,
    *,
    effect: Effect | None = None,
) -> list[RegisteredTool]:
    """List enabled MCP tools for the owner as policy-wrapped definitions.

    Only tools from enabled integrations and enabled tool entries are returned.
    Each tool keeps its classified effect (discovery hints fail closed to deny);
    an explicit ``effect`` argument overrides the stored classification.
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
            effective_effect = (
                effect
                if effect is not None
                else classify_tool_effect(integration, item.name, item.effect)
            )
            try:
                definition = ToolDefinition(
                    tool_id=tool_id,
                    effect=effective_effect,
                    argument_type=MCPToolArguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({resource_id}),
                    enabled=True,
                    transport="mcp",
                    schema_hash=item.schema_hash,
                )
            except ValidationError:
                # Never expose an ID that cannot be represented as a server tool.
                continue
            registered.append(
                RegisteredTool(
                    definition=definition,
                    invoke=_invoke(
                        manager, owner_id, integration, item, effective_effect
                    ),
                    description=item.description,
                    revalidate=_revalidate(
                        manager, owner_id, integration, item, effective_effect
                    ),
                )
            )
    return registered


__all__ = ["build_owner_tools"]
