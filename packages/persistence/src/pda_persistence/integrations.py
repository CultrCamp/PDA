"""PostgreSQL integration, tool and widget cache store (ADR-016, FR-11)."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_mcp.model import (
    MAX_TOOL_DESCRIPTION_CHARS,
    Integration,
    IntegrationLabelConflict,
    IntegrationMissing,
    IntegrationSource,
    IntegrationTool,
    MCPServerAuthType,
    OAuth2Flow,
    WidgetMode,
    WidgetOrigin,
    WidgetSpec,
)
from pda_persistence.db import (
    affected_rows,
    is_unique_violation,
    session_scope,
)
from pda_persistence.schema import (
    integration as integration_table,
)
from pda_persistence.schema import (
    integration_tool as integration_tool_table,
)
from pda_persistence.schema import (
    secret_ref as secret_ref_table,
)
from pda_persistence.schema import (
    widget_registry as widget_registry_table,
)
from pda_persistence.settings import ChatCipher
from pda_security.tools import Effect

logger = logging.getLogger(__name__)


class IntegrationUnavailable(RuntimeError):
    """Integration persistence is temporarily unavailable."""


def _row_to_integration(row) -> Integration:
    return Integration(
        id=row["id"],
        owner_id=row["owner_id"],
        label=row["label"],
        kind=row["kind"],
        source=IntegrationSource(row["source"]),
        endpoint=row["endpoint"],
        command=row["command"],
        args=tuple(row["args"] or ()),
        cwd=row["cwd"],
        secret_ref=row["secret_ref"],
        auth_type=MCPServerAuthType(row["auth_type"]),
        auth_header=row["auth_header"],
        auth_query_param=row["auth_query_param"],
        oauth2_flow=OAuth2Flow(row["oauth2_flow"]),
        oauth2_authorization_url=row["oauth2_authorization_url"],
        oauth2_token_url=row["oauth2_token_url"],
        oauth2_client_id=row["oauth2_client_id"],
        oauth2_scope=row["oauth2_scope"],
        enabled=row["enabled"],
        config_schema=dict(row["config_schema"] or {}),
        server_fingerprint=row["server_fingerprint"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _secret_logical_ref(integration_id: UUID) -> str:
    return f"secret://mcp/{integration_id}"


def _secret_binding(owner_id: UUID, logical_ref: str) -> bytes:
    return f"mcp-secret:{owner_id}:{logical_ref}".encode()


def _row_to_tool(row) -> IntegrationTool:
    description = row["description"]
    if isinstance(description, str):
        description = description[:MAX_TOOL_DESCRIPTION_CHARS]
    input_schema = row["input_schema"]
    output_schema = row["output_schema"]
    return IntegrationTool(
        integration_id=row["integration_id"],
        name=row["name"],
        description=description,
        schema_hash=row["schema_hash"],
        input_schema=dict(input_schema) if isinstance(input_schema, dict) else None,
        output_schema=dict(output_schema) if isinstance(output_schema, dict) else None,
        effect=Effect(row["effect"]),
        enabled=row["enabled"],
    )


def _row_to_widget(row) -> WidgetSpec:
    mode = WidgetMode(row["mode"])
    payload = row["template_or_guideline"]
    return WidgetSpec(
        widget_id=row["widget_id"],
        mode=mode,
        template=payload if mode is WidgetMode.TEMPLATE else None,
        guideline=payload if mode is WidgetMode.GUIDELINE else None,
        params_schema=dict(row["params_schema"] or {}),
        version=row["version"],
        template_hash=row["template_hash"],
        enabled=row["enabled"],
        origin=WidgetOrigin(row["origin"]),
        tool_name=row["tool_name"],
        schema_fingerprint=row["schema_fingerprint"],
    )


class PostgresIntegrationStore:
    """Owner-scoped integration store backed by SQLAlchemy Core expressions."""

    def __init__(self, session_factory, cipher: ChatCipher | None = None) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except (SQLAlchemyError, OSError, TimeoutError, ValueError) as exc:
            raise IntegrationUnavailable from exc

    async def list_integrations(self, owner_id: UUID) -> list[Integration]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(integration_table)
                        .where(integration_table.c.owner_id == owner_id)
                        .order_by(
                            integration_table.c.created_at, integration_table.c.id
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [_row_to_integration(row) for row in rows]

    async def get_integration(
        self, owner_id: UUID, integration_id: UUID
    ) -> Integration:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(integration_table).where(
                            integration_table.c.id == integration_id,
                            integration_table.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise IntegrationMissing("integration_missing")
        return _row_to_integration(row)

    async def create_integration(self, integration: Integration) -> Integration:
        try:
            async with self._connection() as session, session.begin():
                await session.execute(
                    insert(integration_table).values(
                        id=integration.id,
                        owner_id=integration.owner_id,
                        label=integration.label,
                        kind=integration.kind.value,
                        source=integration.source.value,
                        endpoint=integration.endpoint,
                        command=integration.command,
                        args=list(integration.args),
                        cwd=integration.cwd,
                        secret_ref=integration.secret_ref,
                        auth_type=integration.auth_type.value,
                        auth_header=integration.auth_header,
                        auth_query_param=integration.auth_query_param,
                        oauth2_flow=integration.oauth2_flow.value,
                        oauth2_authorization_url=integration.oauth2_authorization_url,
                        oauth2_token_url=integration.oauth2_token_url,
                        oauth2_client_id=integration.oauth2_client_id,
                        oauth2_scope=integration.oauth2_scope,
                        enabled=integration.enabled,
                        config_schema=dict(integration.config_schema),
                        server_fingerprint=integration.server_fingerprint,
                        created_at=integration.created_at,
                        updated_at=integration.updated_at,
                    )
                )
        except SQLAlchemyError as exc:
            if is_unique_violation(exc):
                raise IntegrationLabelConflict from exc
            raise IntegrationUnavailable from exc
        return integration

    async def update_integration(self, integration: Integration) -> Integration:
        try:
            async with self._connection() as session, session.begin():
                result = await session.execute(
                    integration_table.update()
                    .where(
                        integration_table.c.id == integration.id,
                        integration_table.c.owner_id == integration.owner_id,
                    )
                    .values(
                        label=integration.label,
                        endpoint=integration.endpoint,
                        command=integration.command,
                        args=list(integration.args),
                        cwd=integration.cwd,
                        secret_ref=integration.secret_ref,
                        auth_type=integration.auth_type.value,
                        auth_header=integration.auth_header,
                        auth_query_param=integration.auth_query_param,
                        oauth2_flow=integration.oauth2_flow.value,
                        oauth2_authorization_url=integration.oauth2_authorization_url,
                        oauth2_token_url=integration.oauth2_token_url,
                        oauth2_client_id=integration.oauth2_client_id,
                        oauth2_scope=integration.oauth2_scope,
                        enabled=integration.enabled,
                        config_schema=dict(integration.config_schema),
                        server_fingerprint=integration.server_fingerprint,
                        updated_at=integration.updated_at,
                    )
                )
        except SQLAlchemyError as exc:
            if is_unique_violation(exc):
                raise IntegrationLabelConflict from exc
            raise IntegrationUnavailable from exc
        if not affected_rows(result):
            raise IntegrationMissing("integration_missing")
        return integration

    async def delete_integration(self, owner_id: UUID, integration_id: UUID) -> None:
        async with self._connection() as session, session.begin():
            result = await session.execute(
                delete(integration_table).where(
                    integration_table.c.id == integration_id,
                    integration_table.c.owner_id == owner_id,
                )
            )
        if not affected_rows(result):
            raise IntegrationMissing("integration_missing")

    async def _require_integration(
        self, session: AsyncSession, owner_id: UUID, integration_id: UUID
    ) -> None:
        exists = await session.scalar(
            select(integration_table.c.id).where(
                integration_table.c.id == integration_id,
                integration_table.c.owner_id == owner_id,
            )
        )
        if exists is None:
            raise IntegrationMissing("integration_missing")

    async def set_secret(
        self, owner_id: UUID, integration_id: UUID, value: str
    ) -> None:
        if self._cipher is None:
            raise IntegrationUnavailable
        logical_ref = _secret_logical_ref(integration_id)
        cipher_bytes, key_version = self._cipher.encrypt(
            value, _secret_binding(owner_id, logical_ref)
        )
        now = datetime.now(UTC)
        async with self._connection() as session, session.begin():
            await session.execute(
                insert(secret_ref_table)
                .values(
                    id=uuid4(),
                    owner_id=owner_id,
                    logical_ref=logical_ref,
                    key_version=key_version,
                    secret_cipher=cipher_bytes,
                    rotated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=[
                        secret_ref_table.c.owner_id,
                        secret_ref_table.c.logical_ref,
                    ],
                    set_={
                        "key_version": key_version,
                        "secret_cipher": cipher_bytes,
                        "rotated_at": now,
                    },
                )
            )

    async def get_secret(self, owner_id: UUID, integration_id: UUID) -> str | None:
        if self._cipher is None:
            raise IntegrationUnavailable
        logical_ref = _secret_logical_ref(integration_id)
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            secret_ref_table.c.key_version,
                            secret_ref_table.c.secret_cipher,
                        ).where(
                            secret_ref_table.c.owner_id == owner_id,
                            secret_ref_table.c.logical_ref == logical_ref,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return self._cipher.decrypt(
            bytes(row["secret_cipher"]),
            row["key_version"],
            _secret_binding(owner_id, logical_ref),
        )

    async def delete_secret(self, owner_id: UUID, integration_id: UUID) -> None:
        logical_ref = _secret_logical_ref(integration_id)
        async with self._connection() as session, session.begin():
            await session.execute(
                delete(secret_ref_table).where(
                    secret_ref_table.c.owner_id == owner_id,
                    secret_ref_table.c.logical_ref == logical_ref,
                )
            )

    async def list_tools(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationTool]:
        async with self._connection() as session:
            await self._require_integration(session, owner_id, integration_id)
            rows = (
                (
                    await session.execute(
                        select(integration_tool_table)
                        .where(
                            integration_tool_table.c.integration_id == integration_id
                        )
                        .order_by(integration_tool_table.c.name)
                    )
                )
                .mappings()
                .all()
            )
        tools: list[IntegrationTool] = []
        for row in rows:
            try:
                tools.append(_row_to_tool(row))
            except ValueError:
                # Legacy/malformed rows must not take down the owner's catalog.
                # Log only a bounded identifier, never raw stored values.
                logger.warning(
                    "mcp_tool_row_rejected integration_id=%s tool=%r",
                    integration_id,
                    str(row["name"])[:128],
                )
        return tools

    async def replace_tools(
        self, owner_id: UUID, integration_id: UUID, tools: list[IntegrationTool]
    ) -> None:
        async with self._connection() as session, session.begin():
            await self._require_integration(session, owner_id, integration_id)
            await session.execute(
                delete(integration_tool_table).where(
                    integration_tool_table.c.integration_id == integration_id
                )
            )
            if tools:
                await session.execute(
                    insert(integration_tool_table),
                    [
                        {
                            "integration_id": tool.integration_id,
                            "name": tool.name,
                            "description": tool.description,
                            "schema_hash": tool.schema_hash,
                            "input_schema": tool.input_schema,
                            "output_schema": tool.output_schema,
                            "effect": tool.effect.value,
                            "enabled": tool.enabled,
                        }
                        for tool in tools
                    ],
                )

    async def list_widgets(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[WidgetSpec]:
        async with self._connection() as session:
            await self._require_integration(session, owner_id, integration_id)
            rows = (
                (
                    await session.execute(
                        select(widget_registry_table)
                        .where(widget_registry_table.c.integration_id == integration_id)
                        .order_by(widget_registry_table.c.widget_id)
                    )
                )
                .mappings()
                .all()
            )
        return [_row_to_widget(row) for row in rows]

    async def replace_widgets(
        self, owner_id: UUID, integration_id: UUID, widgets: list[WidgetSpec]
    ) -> None:
        async with self._connection() as session, session.begin():
            await self._require_integration(session, owner_id, integration_id)
            await session.execute(
                delete(widget_registry_table).where(
                    widget_registry_table.c.integration_id == integration_id
                )
            )
            if widgets:
                await session.execute(
                    insert(widget_registry_table),
                    [
                        {
                            "integration_id": integration_id,
                            "widget_id": widget.widget_id,
                            "version": widget.version,
                            "mode": widget.mode.value,
                            "template_or_guideline": (
                                widget.template
                                if widget.mode is WidgetMode.TEMPLATE
                                else widget.guideline
                            ),
                            "template_hash": widget.template_hash,
                            "params_schema": dict(widget.params_schema),
                            "enabled": widget.enabled,
                            "tool_name": widget.tool_name,
                            "origin": widget.origin.value,
                            "schema_fingerprint": widget.schema_fingerprint,
                        }
                        for widget in widgets
                    ],
                )


__all__ = ["IntegrationUnavailable", "PostgresIntegrationStore"]
