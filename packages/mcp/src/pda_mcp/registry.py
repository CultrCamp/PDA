"""Bridge discovered MCP tools into the server tool policy/audit wrapper."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, cast

from pydantic import ConfigDict, JsonValue

from pda_mcp.model import Identifier, Integration, IntegrationTool
from pda_mcp.protocol import (
    MCPInputRequired,
    MCPToolErrorResult,
    bound_content_blocks,
    coerce_tool_outcome,
)
from pda_mcp.transports import MCPTransport
from pda_security.schema import validate_instance
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolInputRequired,
    ToolOutputInvalid,
    Trace,
    canonical,
)


class MCPToolArguments(ToolArguments):
    """MCP arguments: server-injected resource scope plus direct tool arguments."""

    model_config = ConfigDict(extra="allow", frozen=True, strict=True)


def mcp_arguments(arguments: ToolArguments) -> dict[str, object]:
    """Return model-provided MCP arguments without the server resource scope."""
    dumped = arguments.model_dump(mode="json")
    dumped.pop("resource_id", None)
    return cast(dict[str, object], dumped)


def validated_tool_output(
    item: IntegrationTool, result: object
) -> JsonValue:
    """Validate outputSchema when present and return any valid JSON value."""
    if isinstance(result, MCPToolErrorResult):
        return cast(JsonValue, result.as_dict())
    if item.output_schema is not None:
        try:
            validate_instance(result, item.output_schema)
        except ValueError:
            raise ToolOutputInvalid from None
    try:
        canonical(result)
    except (TypeError, ValueError):
        raise ToolOutputInvalid from None
    if isinstance(result, dict):
        return dict(result)
    return cast(JsonValue, result)


def _invoke(
    transport: MCPTransport, item: IntegrationTool
) -> Callable[[ToolArguments, Trace], Awaitable[JsonValue]]:
    async def invoke(arguments: ToolArguments, trace: Trace) -> JsonValue:
        del trace
        try:
            raw = await transport.call_tool(
                item.name, mcp_arguments(arguments)
            )
        except MCPInputRequired:
            raise ToolInputRequired() from None
        outcome = coerce_tool_outcome(raw)
        if outcome.is_error:
            return validated_tool_output(
                item,
                MCPToolErrorResult(
                    content=bound_content_blocks(list(outcome.content))
                ),
            )
        if outcome.has_structured_content:
            result: object = outcome.structured_content
        elif item.output_schema is not None:
            raise ToolOutputInvalid() from None
        else:
            result = {"content": [dict(block) for block in outcome.content]}
        return validated_tool_output(item, result)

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
    "mcp_arguments",
    "validated_tool_output",
]
