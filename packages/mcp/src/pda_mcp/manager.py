"""Single MCP manager: registration, discovery, connection, removal (ADR-016)."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationRepository,
    IntegrationSource,
    IntegrationTool,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerAuthType,
    MCPServerUnavailable,
    WidgetSpec,
    validate_mcp_auth,
)
from pda_mcp.templates import validate_widget_spec
from pda_mcp.transports import MCPTransport, TransportUnavailable
from pda_security.tools import Effect

type ToolDiscovery = Callable[[Integration, object], Awaitable[list[dict[str, object]]]]
type WidgetDiscovery = Callable[
    [Integration, object], Awaitable[list[dict[str, object]]]
]
type Connector = Callable[[Integration], Awaitable[None]]
type TransportFactory = (
    Callable[[Integration, str | None], Awaitable[MCPTransport]]
    | Callable[[Integration, str | None], MCPTransport]
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _host(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise IntegrationTransportDenied("endpoint_not_allowed")
    return parts.hostname.lower()


class MCPManager:
    """One manager for every data-source MCP; widget capability is a flag (ADR-016)."""

    def __init__(
        self,
        repository: IntegrationRepository,
        *,
        command_allowlist: frozenset[str] = frozenset(),
        cwd_allowlist: frozenset[str] = frozenset(),
        http_allowlist: frozenset[str] = frozenset(),
        transport_factory: TransportFactory | None = None,
        max_concurrency: int = 4,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self._max_concurrency = max_concurrency
        self._slots: WeakValueDictionary[UUID, asyncio.Semaphore] = (
            WeakValueDictionary()
        )
        self.repository = repository
        self.command_allowlist = command_allowlist
        self.cwd_allowlist = cwd_allowlist
        self.http_allowlist = http_allowlist
        self.transport_factory = transport_factory

    async def _transport(self, integration: Integration) -> MCPTransport | None:
        self._check_transport(
            integration.kind,
            integration.endpoint,
            integration.command,
            integration.cwd,
            integration.auth_type,
            integration.oauth2_token_url,
        )
        if self.transport_factory is None:
            return None
        secret = await self.repository.get_secret(integration.owner_id, integration.id)
        value = self.transport_factory(integration, secret)
        if inspect.isawaitable(value):
            return await value
        return value

    async def discover(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        """Discover tools via the configured transport when available."""
        transport = await self._transport(integration)
        if transport is None:
            return []
        return await transport.list_tools()

    async def discover_widgets(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        transport = await self._transport(integration)
        if transport is None:
            return []
        return await transport.list_widgets()

    async def call_tool(
        self,
        owner_id: UUID,
        integration_id: UUID,
        name: str,
        arguments: dict[str, object],
        *,
        expected_integration: Integration | None = None,
    ) -> dict[str, object]:
        """Invoke one tool on an active integration; fail closed when disabled."""
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if expected_integration is not None and integration != expected_integration:
            raise MCPServerUnavailable("integration_changed")
        slots = self._slots.get(integration_id)
        if slots is None:
            stdio = integration.kind is IntegrationKind.MCP_STDIO
            slots = asyncio.Semaphore(1 if stdio else self._max_concurrency)
            self._slots[integration_id] = slots
        queued = slots.locked()
        async with slots:
            if queued:
                current = await self.get(owner_id, integration_id)
                if not current.enabled:
                    raise MCPServerUnavailable("integration_disabled")
                if current != integration:
                    raise MCPServerUnavailable("integration_changed")
            transport = await self._transport(integration)
            if transport is None:
                raise MCPServerUnavailable("transport_unavailable")
            try:
                return await transport.call_tool(name, arguments)
            except TransportUnavailable as exc:
                raise MCPServerUnavailable(str(exc)) from exc

    async def connector(self, integration: Integration) -> None:
        """Default connection hook; transport adapters override this."""
        del integration

    def _check_transport(
        self,
        kind: IntegrationKind,
        endpoint: str | None,
        command: str | None,
        cwd: str | None = None,
        auth_type: MCPServerAuthType = MCPServerAuthType.NONE,
        oauth2_token_url: str | None = None,
    ) -> None:
        if kind is IntegrationKind.MCP_STDIO:
            if command is None or command not in self.command_allowlist:
                raise IntegrationTransportDenied("command_not_allowed")
            if cwd is not None and cwd not in self.cwd_allowlist:
                raise IntegrationTransportDenied("cwd_not_allowed")
            if auth_type is not MCPServerAuthType.NONE:
                raise IntegrationTransportDenied("auth_not_allowed")
        elif kind is IntegrationKind.MCP_HTTP:
            allowed = {host.lower() for host in self.http_allowlist}
            if endpoint is None or _host(endpoint) not in allowed:
                raise IntegrationTransportDenied("endpoint_not_allowed")
            if cwd is not None:
                raise IntegrationTransportDenied("cwd_not_allowed")
            if (
                auth_type is MCPServerAuthType.OAUTH2
                and oauth2_token_url is not None
                and _host(oauth2_token_url) not in allowed
            ):
                raise IntegrationTransportDenied("endpoint_not_allowed")
        else:
            if cwd is not None:
                raise IntegrationTransportDenied("cwd_not_allowed")
            if auth_type is not MCPServerAuthType.NONE:
                raise IntegrationTransportDenied("auth_not_allowed")

    async def register(
        self,
        owner_id: UUID,
        data: IntegrationCreate,
        *,
        source: IntegrationSource = IntegrationSource.USER,
    ) -> Integration:
        self._check_transport(
            data.kind,
            data.endpoint,
            data.command,
            data.cwd,
            data.auth_type,
            data.oauth2_token_url,
        )
        now = _utc_now()
        integration_id = uuid4()
        secret = data.secret.strip() if data.secret else None
        secret_ref = f"secret://mcp/{integration_id}" if secret else None
        integration = Integration(
            id=integration_id,
            owner_id=owner_id,
            label=data.label,
            kind=data.kind,
            source=source,
            endpoint=data.endpoint,
            command=data.command,
            args=data.args,
            cwd=data.cwd,
            secret_ref=secret_ref,
            auth_type=data.auth_type,
            auth_header=data.auth_header,
            auth_query_param=data.auth_query_param,
            oauth2_token_url=data.oauth2_token_url,
            oauth2_client_id=data.oauth2_client_id,
            oauth2_scope=data.oauth2_scope,
            enabled=data.enabled,
            widget_enabled=data.widget_enabled,
            config_schema=dict(data.config_schema),
            created_at=now,
            updated_at=now,
        )
        created = await self.repository.create_integration(integration)
        if secret:
            try:
                await self.repository.set_secret(owner_id, created.id, secret)
            except Exception:
                await self.repository.delete_integration(owner_id, created.id)
                raise
        if created.enabled:
            await self._refresh(created)
        return created

    async def get(self, owner_id: UUID, integration_id: UUID) -> Integration:
        return await self.repository.get_integration(owner_id, integration_id)

    async def list_integrations(self, owner_id: UUID) -> list[Integration]:
        return await self.repository.list_integrations(owner_id)

    async def update(
        self, owner_id: UUID, integration_id: UUID, patch: IntegrationUpdate
    ) -> Integration:
        current = await self.repository.get_integration(owner_id, integration_id)
        updates = patch.model_dump(exclude_unset=True, exclude_none=True)
        secret_raw = updates.pop("secret", None)
        clear_secret = bool(updates.pop("clear_secret", False))
        secret = (
            secret_raw.strip()
            if isinstance(secret_raw, str) and secret_raw.strip()
            else None
        )
        if not updates and secret is None and not clear_secret:
            return current
        changes: dict[str, object] = dict(updates)
        if secret is not None:
            changes["secret_ref"] = f"secret://mcp/{current.id}"
        elif clear_secret:
            changes["secret_ref"] = None
        changes["updated_at"] = _utc_now()
        updated = current.model_copy(update=changes)
        try:
            validate_mcp_auth(
                updated.auth_type,
                auth_header=updated.auth_header,
                auth_query_param=updated.auth_query_param,
                oauth2_token_url=updated.oauth2_token_url,
                oauth2_client_id=updated.oauth2_client_id,
                has_secret=updated.secret_ref is not None,
            )
        except ValueError as exc:
            raise IntegrationTransportDenied(str(exc)) from exc
        transport_fields = {
            "endpoint",
            "command",
            "args",
            "cwd",
            "auth_type",
            "auth_header",
            "auth_query_param",
            "oauth2_token_url",
            "oauth2_client_id",
        }
        if updated.enabled or transport_fields & updates.keys():
            self._check_transport(
                updated.kind,
                updated.endpoint,
                updated.command,
                updated.cwd,
                updated.auth_type,
                updated.oauth2_token_url,
            )
        stored = await self.repository.update_integration(updated)
        if secret is not None:
            await self.repository.set_secret(owner_id, integration_id, secret)
        elif clear_secret:
            await self.repository.delete_secret(owner_id, integration_id)
        if stored.enabled:
            await self._refresh(stored)
        return stored

    async def remove(self, owner_id: UUID, integration_id: UUID) -> None:
        await self.repository.get_integration(owner_id, integration_id)
        await self.repository.delete_integration(owner_id, integration_id)
        await self.repository.delete_secret(owner_id, integration_id)

    async def connect(self, owner_id: UUID, integration_id: UUID) -> Integration:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        await self.connector(integration)
        await self._refresh(integration)
        return integration

    async def list_tools(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationTool]:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            return []
        return await self.repository.list_tools(owner_id, integration_id)

    async def list_widgets(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[WidgetSpec]:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled or not integration.widget_enabled:
            return []
        return await self.repository.list_widgets(owner_id, integration_id)

    @staticmethod
    def _discovered_effect(integration: Integration, item: dict[str, object]) -> Effect:
        """Classify a discovered tool; server config wins, non-read-only hints deny."""
        name = str(item["name"])
        configured = integration.config_schema.get("tool_effects")
        if isinstance(configured, dict) and name in configured:
            value = configured.get(name)
            if isinstance(value, str):
                try:
                    return Effect(value)
                except ValueError:
                    return Effect.SERVER_WRITE
            return Effect.SERVER_WRITE
        raw = item.get("effect")
        if isinstance(raw, str):
            try:
                return Effect(raw)
            except ValueError:
                return Effect.SERVER_WRITE
        annotations = item.get("annotations")
        if isinstance(annotations, dict):
            if (
                annotations.get("destructiveHint") is True
                or annotations.get("readOnlyHint") is False
            ):
                return Effect.SERVER_WRITE
            if annotations.get("readOnlyHint") is True:
                return Effect.SERVER_READ
        return Effect.SERVER_READ

    async def _refresh(self, integration: Integration) -> None:
        """Discover tools and (when capability is ON) widgets, auto-applying changes."""
        try:
            raw_tools = await self.discover(integration, integration.config_schema)
        except Exception as exc:
            raise MCPServerUnavailable("discovery_failed") from exc
        tools = [
            IntegrationTool(
                integration_id=integration.id,
                name=str(item["name"]),
                description=str(item.get("description", "")),
                schema_hash=str(item.get("schema_hash", "")),
                effect=self._discovered_effect(integration, item),
            )
            for item in raw_tools
        ]
        await self.repository.replace_tools(integration.owner_id, integration.id, tools)
        if not integration.widget_enabled:
            await self.repository.replace_widgets(
                integration.owner_id, integration.id, []
            )
            return
        try:
            raw_widgets = await self.discover_widgets(
                integration, integration.config_schema
            )
        except Exception as exc:
            raise MCPServerUnavailable("widget_discovery_failed") from exc
        widgets = [validate_widget_spec(item) for item in raw_widgets]
        await self.repository.replace_widgets(
            integration.owner_id, integration.id, widgets
        )
