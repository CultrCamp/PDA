"""Bridge discovered MCP tools into the server tool policy/audit wrapper."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, cast

from pydantic import ConfigDict, JsonValue

from pda_mcp.model import Identifier, Integration, IntegrationTool
from pda_mcp.transports import MCPTransport
from pda_security.schema import validate_instance
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolOutputInvalid,
    Trace,
)


class MCPToolArguments(ToolArguments):
    """MCP arguments: server-injected resource scope plus the tool payload."""

    model_config = ConfigDict(extra="allow", frozen=True, strict=True)


def mcp_payload(arguments: ToolArguments) -> dict[str, object]:
    """Return the model-provided MCP payload without the server resource scope."""
    dumped = arguments.model_dump(mode="json")
    dumped.pop("resource_id", None)
    return cast(dict[str, object], dumped)


def validate_tool_output(item: IntegrationTool, result: object) -> None:
    """Validate a structured tool result against outputSchema when present."""
    if item.output_schema is None:
        return
    if not isinstance(result, dict):
        raise ToolOutputInvalid
    try:
        validate_instance(result, item.output_schema)
    except ValueError:
        raise ToolOutputInvalid from None


def _invoke(
    transport: MCPTransport, item: IntegrationTool
) -> Callable[[ToolArguments, Trace], Awaitable[dict[str, JsonValue]]]:
    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
        del trace
        result = await transport.call_tool(item.name, mcp_payload(arguments))
        validate_tool_output(item, result)
        return cast(dict[str, JsonValue], dict(result))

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
    never collide. Disabled integrations produce disabled definitions so the
    policy layer denies them (fail closed). Tools without a validated
    inputSchema are not offered.
    """
    registered: list[RegisteredTool] = []
    for item in tools:
        if item.input_schema is None:
            continue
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
            input_schema=item.input_schema,
        )
        registered.append(
            RegisteredTool(
                definition=definition,
                invoke=_invoke(transport, item),
                description=item.description,
            )
        )
    return registered


__all__ = [
    "MCPToolArguments",
    "build_registered_tools",
    "mcp_payload",
    "validate_tool_output",
]
