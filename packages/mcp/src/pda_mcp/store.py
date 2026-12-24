"""In-memory integration store used by unit tests and unconfigured apps."""

from __future__ import annotations

import asyncio
from uuid import UUID

from pda_mcp.model import (
    Integration,
    IntegrationLabelConflict,
    IntegrationMissing,
    IntegrationTool,
    WidgetSpec,
)


class InMemoryIntegrationStore:
    """Owner-scoped synthetic adapter; never a production fallback."""

    def __init__(self) -> None:
        self._integrations: dict[UUID, dict[UUID, Integration]] = {}
        self._tools: dict[UUID, list[IntegrationTool]] = {}
        self._widgets: dict[UUID, list[WidgetSpec]] = {}
        self._secrets: dict[UUID, dict[UUID, str]] = {}
        self._lock = asyncio.Lock()

    async def list_integrations(self, owner_id: UUID) -> list[Integration]:
        items = list(self._integrations.get(owner_id, {}).values())
        items.sort(key=lambda item: (item.created_at, str(item.id)))
        return items

    async def get_integration(
        self, owner_id: UUID, integration_id: UUID
    ) -> Integration:
        integration = self._integrations.get(owner_id, {}).get(integration_id)
        if integration is None:
            raise IntegrationMissing("integration_missing")
        return integration

    async def create_integration(self, integration: Integration) -> Integration:
        async with self._lock:
            bucket = self._integrations.setdefault(integration.owner_id, {})
            if any(item.label == integration.label for item in bucket.values()):
                raise IntegrationLabelConflict
            bucket[integration.id] = integration
            return integration

    async def update_integration(self, integration: Integration) -> Integration:
        async with self._lock:
            bucket = self._integrations.setdefault(integration.owner_id, {})
            if integration.id not in bucket:
                raise IntegrationMissing("integration_missing")
            if any(
                other_id != integration.id and item.label == integration.label
                for other_id, item in bucket.items()
            ):
                raise IntegrationLabelConflict
            bucket[integration.id] = integration
            return integration

    async def delete_integration(self, owner_id: UUID, integration_id: UUID) -> None:
        async with self._lock:
            bucket = self._integrations.get(owner_id, {})
            if integration_id not in bucket:
                raise IntegrationMissing("integration_missing")
            del bucket[integration_id]
            self._tools.pop(integration_id, None)
            self._widgets.pop(integration_id, None)
            self._secrets.get(owner_id, {}).pop(integration_id, None)

    async def list_tools(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationTool]:
        await self.get_integration(owner_id, integration_id)
        return list(self._tools.get(integration_id, []))

    async def replace_tools(
        self, owner_id: UUID, integration_id: UUID, tools: list[IntegrationTool]
    ) -> None:
        await self.get_integration(owner_id, integration_id)
        self._tools[integration_id] = list(tools)

    async def list_widgets(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[WidgetSpec]:
        await self.get_integration(owner_id, integration_id)
        return list(self._widgets.get(integration_id, []))

    async def replace_widgets(
        self, owner_id: UUID, integration_id: UUID, widgets: list[WidgetSpec]
    ) -> None:
        await self.get_integration(owner_id, integration_id)
        self._widgets[integration_id] = list(widgets)

    async def set_secret(
        self, owner_id: UUID, integration_id: UUID, value: str
    ) -> None:
        await self.get_integration(owner_id, integration_id)
        self._secrets.setdefault(owner_id, {})[integration_id] = value

    async def get_secret(self, owner_id: UUID, integration_id: UUID) -> str | None:
        return self._secrets.get(owner_id, {}).get(integration_id)

    async def delete_secret(self, owner_id: UUID, integration_id: UUID) -> None:
        self._secrets.get(owner_id, {}).pop(integration_id, None)
