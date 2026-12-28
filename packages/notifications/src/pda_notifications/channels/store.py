"""Storage protocol for notification channels, routing, tasks, and audit."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from pda_notifications.channels.config import (
    ChannelAuditEntry,
    ChannelConfig,
    ChannelKind,
    DeliveryTask,
    DeliveryTaskSpec,
    NotificationChannelConflict,
    NotificationChannelNotConfigured,
    NotificationChannelRecord,
    NotificationRouting,
)
from pda_notifications.model import DeliveryRecord
from pda_notifications.store import NotificationStore


class NotificationDeliveryStore(NotificationStore, Protocol):
    async def save_channel(
        self,
        owner_id: UUID,
        kind: ChannelKind,
        config: ChannelConfig,
        now: datetime,
        *,
        secret: str | None = None,
        expected_version: int | None = None,
        clear_secret: bool = False,
    ) -> NotificationChannelRecord: ...

    async def get_channel(
        self, owner_id: UUID, kind: ChannelKind
    ) -> NotificationChannelRecord: ...

    async def get_channel_secret(
        self, owner_id: UUID, kind: ChannelKind
    ) -> str | None: ...

    async def list_channels(
        self, owner_id: UUID
    ) -> list[NotificationChannelRecord]: ...

    async def delete_channel(self, owner_id: UUID, kind: ChannelKind) -> None: ...

    async def get_routing(self, owner_id: UUID) -> NotificationRouting: ...

    async def set_routing(
        self, owner_id: UUID, routing: NotificationRouting, now: datetime
    ) -> NotificationRouting: ...

    async def get_routing_with_version(
        self, owner_id: UUID
    ) -> tuple[NotificationRouting, int]: ...

    async def set_routing_with_version(
        self,
        owner_id: UUID,
        routing: NotificationRouting,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[NotificationRouting, int]: ...

    async def add_smtp_allowlist(
        self, owner_id: UUID, address: str, now: datetime
    ) -> str: ...

    async def remove_smtp_allowlist(self, owner_id: UUID, address: str) -> None: ...

    async def list_allowlist(self, owner_id: UUID) -> list[str]: ...

    async def list_smtp_allowlist(self, owner_id: UUID) -> list[str]: ...

    async def is_smtp_allowlisted(self, owner_id: UUID, address: str) -> bool: ...

    async def enqueue_task(
        self, spec: DeliveryTaskSpec, now: datetime
    ) -> tuple[DeliveryTask, bool]: ...

    async def enqueue_tasks(
        self, specs: Sequence[DeliveryTaskSpec], now: datetime
    ) -> list[tuple[DeliveryTask, bool]]: ...

    async def get_task(self, task_id: UUID) -> DeliveryTask: ...

    async def list_tasks(
        self, owner_id: UUID, *, notification_id: UUID | None = None
    ) -> list[DeliveryTask]: ...

    async def list_due_task_ids(
        self, now: datetime, *, limit: int | None = None
    ) -> list[UUID]: ...

    async def claim_due_task_by_id(
        self,
        task_id: UUID,
        now: datetime,
        *,
        lease_owner: str,
        lease_seconds: float,
    ) -> DeliveryTask | None: ...

    async def renew_task_lease(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        lease_seconds: float,
        now: datetime,
    ) -> DeliveryTask: ...

    async def defer_task(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        next_attempt_at: datetime,
        expires_at: datetime,
        now: datetime,
        error_code: str | None = None,
    ) -> DeliveryTask: ...

    async def complete_task(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None = None,
        sent_at: datetime | None = None,
        next_attempt_at: datetime | None = None,
        delivery: DeliveryRecord | None = None,
    ) -> DeliveryTask: ...

    async def complete_task_and_enqueue(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None = None,
        sent_at: datetime | None = None,
        next_attempt_at: datetime | None = None,
        enqueue_specs: Sequence[DeliveryTaskSpec] = (),
        delivery: DeliveryRecord | None = None,
    ) -> tuple[DeliveryTask, list[DeliveryTask]]: ...

    async def recover_expired_leases(self, now: datetime) -> list[DeliveryTask]: ...

    async def expire_tasks(self, now: datetime) -> list[DeliveryTask]: ...

    async def append_audit(
        self,
        owner_id: UUID,
        event: str,
        *,
        channel: ChannelKind | None = None,
        notification_id: UUID | None = None,
        detail: str | None = None,
        now: datetime,
    ) -> ChannelAuditEntry: ...

    async def list_audit(self, owner_id: UUID) -> list[ChannelAuditEntry]: ...

    async def set_owner(self, owner_id: UUID, now: datetime) -> None: ...

    async def get_owner(self) -> UUID | None: ...

    async def record_heartbeat(
        self, name: str, now: datetime, *, status: str = "ready"
    ) -> None: ...

    async def get_heartbeat(self, name: str) -> tuple[datetime, str] | None: ...


__all__ = [
    "NotificationChannelConflict",
    "NotificationChannelNotConfigured",
    "NotificationDeliveryStore",
]
