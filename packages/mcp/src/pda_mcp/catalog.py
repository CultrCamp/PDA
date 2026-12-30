"""Build policy-wrapped tool definitions for one owner's active MCP integrations."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError

from pda_mcp.manager import (
    MCPManager,
    classify_tool_effect,
    integration_definition_changed,
    tool_definition_changed,
)
from pda_mcp.model import (
    Integration,
    IntegrationKind,
    IntegrationMissing,
    IntegrationTool,
    IntegrationTransportDenied,
    MCPServerUnavailable,
    WidgetOrigin,
    WidgetSpec,
)
from pda_mcp.registry import (
    MCPToolArguments,
    mcp_arguments,
    validated_tool_output,
)
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    Trace,
    unavailable_tool_error,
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
        tool_arguments = mcp_arguments(arguments)
        try:
            result = await manager.call_tool(
                owner_id,
                integration.id,
                item.name,
                tool_arguments,
                expected_integration=integration,
                expected_tool=item,
                expected_effect=effective_effect,
            )
        except IntegrationMissing:
            raise ToolError("tool_disabled", 403) from None
        except ToolError:
            raise
        except MCPServerUnavailable as exc:
            if exc.code == "integration_disabled":
                raise ToolError("tool_disabled", 403) from None
            if exc.code == "integration_changed":
                raise ToolError("integration_changed", 409) from None
            if exc.code == "oauth_token_refresh_failed":
                raise ToolError("integration_unavailable", 503) from None
            # Post-dispatch transport failures must keep unknown-outcome
            # semantics; ToolService records them as tool_adapter_failed.
            raise
        return cast(dict[str, Any], validated_tool_output(item, result))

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
            current_integration, tools = await manager.snapshot(
                owner_id, integration.id
            )
        except IntegrationMissing:
            raise ToolError("tool_disabled", 403) from None
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - store outage fails closed as tool error.
            raise unavailable_tool_error(exc) from None
        if not current_integration.enabled:
            raise ToolError("tool_disabled", 403)
        if integration_definition_changed(integration, current_integration):
            raise ToolError("tool_definition_changed", 409)
        try:
            manager.validate_transport(current_integration)
        except IntegrationTransportDenied as exc:
            raise ToolError(exc.code, 403) from None
        current = next((tool for tool in tools if tool.name == item.name), None)
        if current is None or not current.enabled:
            raise ToolError("tool_disabled", 403)
        if tool_definition_changed(item, current) or (
            classify_tool_effect(current_integration, current.name, current.effect)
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
        tools = await manager.tools_for(integration)
        for item in tools:
            if not item.enabled or item.input_schema is None:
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
                    input_schema=item.input_schema,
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


async def owner_tool_widgets(
    manager: MCPManager, owner_id: UUID
) -> dict[str, WidgetSpec]:
    """Map owner tool IDs to their enabled neutral matched widget."""
    matched: dict[str, WidgetSpec] = {}
    for integration in await manager.list_integrations(owner_id):
        if not integration.enabled or _is_source_profile(integration):
            continue
        tools = await manager.tools_for(integration)
        if not tools:
            continue
        widgets = {
            widget.tool_name: widget
            for widget in await manager.repository.list_widgets(
                owner_id, integration.id
            )
            if widget.enabled
            and widget.origin is WidgetOrigin.NEUTRAL
            and widget.tool_name is not None
        }
        if not widgets:
            continue
        for item in tools:
            if not item.enabled or item.input_schema is None:
                continue
            widget = widgets.get(item.name)
            if widget is None:
                continue
            tool_id, _resource_id = _tool_ids(integration, item)
            matched[tool_id] = widget
    return matched


__all__ = ["build_owner_tools", "owner_tool_widgets"]
