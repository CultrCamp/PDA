"""Bridge discovered MCP tools into the server tool policy/audit wrapper."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pda_mcp.model import Identifier, Integration, IntegrationTool
from pda_mcp.transports import MCPTransport
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    Trace,
)


class MCPToolArguments(ToolArguments):
    """Tool arguments for an MCP call: resource scope plus bounded free-form payload."""

    model_config = ToolArguments.model_config
    payload: dict[str, Any] | None = None


def _invoke(
    transport: MCPTransport, tool_name: str
) -> Callable[[ToolArguments, Trace], Awaitable[dict[str, Any]]]:
    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, Any]:
        del trace
        payload = getattr(arguments, "payload", None) or {}
        result = await transport.call_tool(tool_name, payload)
        return dict(result)

    return invoke


def build_registered_tools(
    integration: Integration,
    tools: list[IntegrationTool],
    transport: MCPTransport,
    *,
    effect: Effect,
    resource_id: Identifier,
    audit_namespace: Literal["tool", "widget"] = "tool",
    roles: frozenset[str] = frozenset({"owner"}),
) -> list[RegisteredTool]:
    """Create policy-wrapped tool definitions for one integration's tools.

    Tool IDs are namespaced by integration label so two data-source MCPs can
    never collide in the single registry. Disabled integrations produce
    disabled definitions so the policy layer denies them (fail closed).
    """
    registered: list[RegisteredTool] = []
    for item in tools:
        tool_id = f"{integration.label}.{item.name}"
        definition = ToolDefinition(
            tool_id=tool_id,
            effect=effect,
            argument_type=MCPToolArguments,
            roles=roles,
            resources=frozenset({resource_id}),
            enabled=integration.enabled and item.enabled,
            transport="mcp",
            audit_namespace=audit_namespace,
            schema_hash=item.schema_hash,
        )
        registered.append(
            RegisteredTool(
                definition=definition,
                invoke=_invoke(transport, item.name),
                description=item.description,
            )
        )
    return registered


__all__ = ["MCPToolArguments", "build_registered_tools"]
