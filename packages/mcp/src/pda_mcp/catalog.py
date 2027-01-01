"""Build policy-wrapped tool definitions for one owner's active MCP integrations."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import cast
from uuid import UUID

from pydantic import JsonValue, ValidationError

from pda_mcp.manager import (
    MCPManager,
    classify_tool_effect,
    integration_definition_changed,
    prompt_definition_changed,
    tool_definition_changed,
)
from pda_mcp.model import (
    Integration,
    IntegrationKind,
    IntegrationMissing,
    IntegrationPrompt,
    IntegrationResource,
    IntegrationResourceTemplate,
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

logger = logging.getLogger(__name__)

_PROMPT_GET_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 128},
        "arguments": {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "maxProperties": 32,
        },
    },
    "required": ["name"],
    "additionalProperties": False,
}
_RESOURCE_READ_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"uri": {"type": "string", "minLength": 1, "maxLength": 2048}},
    "required": ["uri"],
    "additionalProperties": False,
}
_MAX_CATALOG_SUMMARY_CHARS = 520


def _primitive_tool_error(exc: MCPServerUnavailable) -> ToolError:
    code = exc.code or "tool_unavailable"
    if code == "integration_disabled":
        return ToolError("tool_disabled", 403)
    if code == "integration_changed":
        return ToolError("integration_changed", 409)
    if code == "oauth_token_refresh_failed":
        return ToolError("integration_unavailable", 503)
    return ToolError(code, 503)


def _scope_id(integration: Integration) -> str:
    if valid_identifier(integration.label):
        return integration.label
    return str(integration.id)


def _unique_tool_id(base: str, used: set[str]) -> str:
    if base not in used:
        return base
    suffix = 2
    while f"{base}_{suffix}" in used:
        suffix += 1
    return f"{base}_{suffix}"


def _prompt_catalog_description(prompts: list[IntegrationPrompt]) -> str:
    parts: list[str] = []
    total = 0
    for prompt in prompts:
        arguments = ", ".join(
            f"{argument.name}{'*' if argument.required else ''}"
            for argument in prompt.arguments
        )
        entry = f"{prompt.name}({arguments})" if arguments else prompt.name
        description = " ".join(prompt.description.split())
        if description:
            entry = f"{entry}: {description[:80]}"
        if total + len(entry) > _MAX_CATALOG_SUMMARY_CHARS and parts:
            break
        parts.append(entry)
        total += len(entry)
    return (
        "Get an MCP prompt by name with optional string arguments. "
        "Available prompts: " + "; ".join(parts)
    )


def _resource_catalog_description(
    resources: list[IntegrationResource],
    templates: list[IntegrationResourceTemplate],
) -> str:
    parts: list[str] = []
    total = 0
    for resource in resources:
        mime = f" ({resource.mime_type})" if resource.mime_type else ""
        description = " ".join(resource.description.split())
        entry = f"{resource.name} <{resource.uri}>{mime}"
        if description:
            entry = f"{entry}: {description[:80]}"
        if total + len(entry) > _MAX_CATALOG_SUMMARY_CHARS and parts:
            break
        parts.append(entry)
        total += len(entry)
    for template in templates:
        mime = f" ({template.mime_type})" if template.mime_type else ""
        description = " ".join(template.description.split())
        entry = f"{template.name} <{template.uri_template}>{mime}"
        if description:
            entry = f"{entry}: {description[:80]}"
        if total + len(entry) > _MAX_CATALOG_SUMMARY_CHARS and parts:
            break
        parts.append(entry)
        total += len(entry)
    return (
        "Read an MCP resource or resource template by URI. "
        "Available resources and templates: " + "; ".join(parts)
    )


def _prompt_tool(
    manager: MCPManager,
    owner_id: UUID,
    integration: Integration,
    prompts: list[IntegrationPrompt],
    tool_id: str,
) -> RegisteredTool:
    scope = _scope_id(integration)

    async def invoke(arguments: ToolArguments, trace: Trace) -> JsonValue:
        del trace
        payload = mcp_arguments(arguments)
        name = payload.get("name")
        prompt_arguments = payload.get("arguments", {})
        if not isinstance(name, str) or not isinstance(prompt_arguments, Mapping):
            raise ToolError("invalid_arguments", 422)
        try:
            return cast(
                JsonValue,
                await manager.get_prompt(
                    owner_id,
                    integration.id,
                    name,
                    prompt_arguments,
                    expected_integration=integration,
                    expected_prompt=next(
                        (prompt for prompt in prompts if prompt.name == name), None
                    ),
                ),
            )
        except ToolError:
            raise
        except MCPServerUnavailable as exc:
            raise _primitive_tool_error(exc) from None

    async def revalidate() -> None:
        try:
            current, current_prompts = await manager.snapshot_prompts(
                owner_id, integration.id
            )
        except IntegrationMissing:
            raise ToolError("tool_disabled", 403) from None
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - revalidator outage fails closed.
            raise unavailable_tool_error(exc) from None
        if not current.enabled:
            raise ToolError("tool_disabled", 403)
        if integration_definition_changed(integration, current):
            raise ToolError("tool_definition_changed", 409)
        enabled = [prompt for prompt in current_prompts if prompt.enabled]
        if not enabled:
            raise ToolError("tool_disabled", 403)
        for expected in prompts:
            current_prompt = next(
                (prompt for prompt in current_prompts if prompt.name == expected.name),
                None,
            )
            if (
                current_prompt is not None
                and prompt_definition_changed(expected, current_prompt)
            ):
                raise ToolError("tool_definition_changed", 409)

    return RegisteredTool(
        definition=ToolDefinition(
            tool_id=tool_id,
            effect=Effect.SERVER_READ,
            argument_type=MCPToolArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({scope}),
            enabled=True,
            transport="mcp",
            input_schema=dict(_PROMPT_GET_SCHEMA),
        ),
        invoke=invoke,
        description=_prompt_catalog_description(prompts),
        revalidate=revalidate,
    )


def _resource_tool(
    manager: MCPManager,
    owner_id: UUID,
    integration: Integration,
    resources: list[IntegrationResource],
    templates: list[IntegrationResourceTemplate],
    tool_id: str,
) -> RegisteredTool:
    scope = _scope_id(integration)

    async def invoke(arguments: ToolArguments, trace: Trace) -> JsonValue:
        del trace
        payload = mcp_arguments(arguments)
        uri = payload.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            raise ToolError("invalid_arguments", 422)
        try:
            return cast(
                JsonValue,
                await manager.read_resource(
                    owner_id,
                    integration.id,
                    uri,
                    expected_integration=integration,
                    expected_resources=tuple(resources),
                    expected_templates=tuple(templates),
                ),
            )
        except ToolError:
            raise
        except MCPServerUnavailable as exc:
            raise _primitive_tool_error(exc) from None

    async def revalidate() -> None:
        try:
            current, current_resources, current_templates = (
                await manager.snapshot_resources(owner_id, integration.id)
            )
        except IntegrationMissing:
            raise ToolError("tool_disabled", 403) from None
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - revalidator outage fails closed.
            raise unavailable_tool_error(exc) from None
        if not current.enabled:
            raise ToolError("tool_disabled", 403)
        if integration_definition_changed(integration, current):
            raise ToolError("tool_definition_changed", 409)
        if not any(item.enabled for item in (*current_resources, *current_templates)):
            raise ToolError("tool_disabled", 403)

    return RegisteredTool(
        definition=ToolDefinition(
            tool_id=tool_id,
            effect=Effect.SERVER_READ,
            argument_type=MCPToolArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({scope}),
            enabled=True,
            transport="mcp",
            input_schema=dict(_RESOURCE_READ_SCHEMA),
        ),
        invoke=invoke,
        description=_resource_catalog_description(resources, templates),
        revalidate=revalidate,
    )

type _Invoke = Callable[[ToolArguments, Trace], Awaitable[JsonValue]]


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
    async def call(arguments: ToolArguments, trace: Trace) -> JsonValue:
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
        return validated_tool_output(item, result)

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
            # Safe catalog observability only: integration ID, tool name and
            # reason code, never raw schemas, descriptions or secrets.
            if not item.enabled:
                logger.info(
                    "mcp_catalog_tool_skipped integration_id=%s tool_name=%s "
                    "reason=tool_disabled",
                    integration.id,
                    item.name,
                )
                continue
            if item.input_schema is None:
                logger.warning(
                    "mcp_catalog_tool_skipped integration_id=%s tool_name=%s "
                    "reason=missing_input_schema",
                    integration.id,
                    item.name,
                )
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
                logger.warning(
                    "mcp_catalog_tool_skipped integration_id=%s tool_name=%s "
                    "reason=invalid_identifier",
                    integration.id,
                    item.name,
                )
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
        used_ids = {tool.definition.tool_id for tool in registered}
        prompts = [
            prompt
            for prompt in await manager.prompts_for(integration)
            if prompt.enabled
        ]
        if prompts:
            prompt_tool_id = _unique_tool_id(
                f"{_scope_id(integration)}.prompt.get", used_ids
            )
            used_ids.add(prompt_tool_id)
            registered.append(
                _prompt_tool(
                    manager, owner_id, integration, prompts, prompt_tool_id
                )
            )
        resources, templates = await manager.resources_for(integration)
        enabled_resources = [item for item in resources if item.enabled]
        enabled_templates = [item for item in templates if item.enabled]
        if enabled_resources or enabled_templates:
            resource_tool_id = _unique_tool_id(
                f"{_scope_id(integration)}.resource.read", used_ids
            )
            registered.append(
                _resource_tool(
                    manager,
                    owner_id,
                    integration,
                    enabled_resources,
                    enabled_templates,
                    resource_tool_id,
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
