"""Proactive policy, delivery queue and context reader contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from pda_notifications.policy import NotificationPolicy
from pda_notifications.proactive import (
    ProactiveCategory,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveResolutionCode,
    RecentActivity,
)

_MAX_ATTEMPTS = 3


class ProactivePolicyConflict(Exception):
    """A versioned proactive setting conflicted with stored state."""


@dataclass(frozen=True, slots=True)
class ProactiveDeliveryClaim:
    id: str
    owner_id: UUID
    worker_id: str
    proposal: ProactiveProposalPayload
    lease_epoch: int
    attempts: int
    due_at: datetime


class ProactivePolicyStore(Protocol):
    async def get(self, owner_id: UUID) -> tuple[ProactivePolicy, int]: ...

    async def set(
        self,
        owner_id: UUID,
        policy: ProactivePolicy,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[ProactivePolicy, int]: ...


class ProactiveDeliveryStore(Protocol):
    async def enqueue(
        self,
        owner_id: UUID,
        proposal: ProactiveProposalPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveDeliveryClaim: ...

    async def claim_due(
        self, owner_id: UUID, worker_id: str, *, now: datetime
    ) -> ProactiveDeliveryClaim | None: ...

    async def defer(
        self, claim: ProactiveDeliveryClaim, *, due_at: datetime, now: datetime
    ) -> None: ...

    async def finish(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        resolution: ProactiveResolutionCode,
        now: datetime,
        notification_id: UUID | None = None,
    ) -> None: ...

    async def fail(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        error_code: str,
        retry_at: datetime,
        now: datetime,
    ) -> None: ...

    async def cancel_pending(
        self,
        owner_id: UUID,
        *,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> int: ...

    async def count_delivered(
        self,
        owner_id: UUID,
        *,
        since: datetime,
        until: datetime,
        category: ProactiveCategory | str | None = None,
    ) -> int: ...

    async def last_delivered_at(
        self,
        owner_id: UUID,
        *,
        category: ProactiveCategory | str | None = None,
    ) -> datetime | None: ...

    async def has_delivered_dedup(self, owner_id: UUID, dedup_key: str) -> bool: ...


class RecentActivityReader(Protocol):
    async def read(
        self, owner_id: UUID, *, since: datetime | None = None
    ) -> RecentActivity: ...


class NotificationPolicyReader(Protocol):
    async def get(self, owner_id: UUID) -> tuple[NotificationPolicy, int]: ...


class InMemoryProactivePolicyStore:
    """Process-local versioned proactive policy store for tests."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._policies: dict[UUID, tuple[ProactivePolicy, int]] = {}

    async def get(self, owner_id: UUID) -> tuple[ProactivePolicy, int]:
        return self._policies.get(owner_id, (ProactivePolicy(), 0))

    async def set(
        self,
        owner_id: UUID,
        policy: ProactivePolicy,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[ProactivePolicy, int]:
        del now
        async with self._lock:
            _current, version = self._policies.get(owner_id, (ProactivePolicy(), 0))
            if version != expected_version:
                raise ProactivePolicyConflict("proactive_policy_conflict")
            next_version = version + 1
            self._policies[owner_id] = (policy, next_version)
            return policy, next_version


@dataclass
class _DeliveryRecord:
    id: str
    owner_id: UUID
    proposal: ProactiveProposalPayload
    status: str
    due_at: datetime
    worker_id: str | None = None
    lease_epoch: int = 0
    attempts: int = 0
    resolution: ProactiveResolutionCode | None = None
    notification_id: UUID | None = None
    delivered_at: datetime | None = None
    finished_at: datetime | None = None
    last_error: str | None = None
    cancelled_at: datetime | None = None


def _claim_from_record(record: _DeliveryRecord) -> ProactiveDeliveryClaim:
    return ProactiveDeliveryClaim(
        id=record.id,
        owner_id=record.owner_id,
        worker_id=record.worker_id or "",
        proposal=record.proposal,
        lease_epoch=record.lease_epoch,
        attempts=record.attempts,
        due_at=record.due_at,
    )


def _coerce_optional_category(
    category: ProactiveCategory | str | None,
) -> ProactiveCategory | None:
    if category is None:
        return None
    if isinstance(category, ProactiveCategory):
        return category
    return ProactiveCategory(category)


class InMemoryProactiveDeliveryStore:
    """Process-local durable-delivery stand-in for unit tests."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._records: dict[str, _DeliveryRecord] = {}
        self._dedup: dict[tuple[UUID, str], str] = {}
        self._order: list[str] = []

    async def enqueue(
        self,
        owner_id: UUID,
        proposal: ProactiveProposalPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveDeliveryClaim:
        del now
        async with self._lock:
            key = (owner_id, proposal.dedup_key)
            existing_id = self._dedup.get(key)
            if existing_id is not None:
                return _claim_from_record(self._records[existing_id])
            record = _DeliveryRecord(
                id=uuid4().hex,
                owner_id=owner_id,
                proposal=proposal,
                status="pending",
                due_at=proposal.due_at,
            )
            self._records[record.id] = record
            self._dedup[key] = record.id
            self._order.append(record.id)
            return _claim_from_record(record)

    async def claim_due(
        self, owner_id: UUID, worker_id: str, *, now: datetime
    ) -> ProactiveDeliveryClaim | None:
        async with self._lock:
            candidates = [
                self._records[record_id]
                for record_id in self._order
                if self._records[record_id].owner_id == owner_id
                and self._records[record_id].status == "pending"
                and self._records[record_id].due_at <= now
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda record: record.due_at)
            record = candidates[0]
            record.status = "claimed"
            record.worker_id = worker_id
            record.lease_epoch += 1
            record.attempts += 1
            return _claim_from_record(record)

    def _active_record(self, claim: ProactiveDeliveryClaim) -> _DeliveryRecord:
        record = self._records.get(claim.id)
        if (
            record is None
            or record.owner_id != claim.owner_id
            or record.status != "claimed"
            or record.lease_epoch != claim.lease_epoch
            or (record.worker_id or "") != claim.worker_id
        ):
            raise ValueError("delivery claim is not active")
        return record

    async def defer(
        self, claim: ProactiveDeliveryClaim, *, due_at: datetime, now: datetime
    ) -> None:
        del now
        async with self._lock:
            record = self._active_record(claim)
            record.status = "pending"
            record.due_at = due_at
            record.worker_id = None

    async def finish(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        resolution: ProactiveResolutionCode,
        now: datetime,
        notification_id: UUID | None = None,
    ) -> None:
        resolved = (
            resolution
            if isinstance(resolution, ProactiveResolutionCode)
            else ProactiveResolutionCode(resolution)
        )
        async with self._lock:
            record = self._active_record(claim)
            record.status = "done"
            record.resolution = resolved
            record.notification_id = notification_id
            record.finished_at = now
            if resolved is ProactiveResolutionCode.DELIVER:
                record.delivered_at = now

    async def fail(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        error_code: str,
        retry_at: datetime,
        now: datetime,
    ) -> None:
        del now
        async with self._lock:
            record = self._active_record(claim)
            if record.attempts >= _MAX_ATTEMPTS:
                record.status = "dead_letter"
            else:
                record.status = "pending"
                record.due_at = retry_at
            record.last_error = error_code
            record.worker_id = None

    async def cancel_pending(
        self,
        owner_id: UUID,
        *,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> int:
        moment = now if now is not None else datetime.now(UTC)
        cancelled = 0
        async with self._lock:
            for record_id in self._order:
                record = self._records[record_id]
                if record.owner_id == owner_id and record.status == "pending":
                    record.status = "cancelled"
                    record.resolution = ProactiveResolutionCode.SKIP_USER_STOPPED
                    record.finished_at = moment
                    record.cancelled_at = moment
                    record.last_error = reason
                    cancelled += 1
        return cancelled

    async def count_delivered(
        self,
        owner_id: UUID,
        *,
        since: datetime,
        until: datetime,
        category: ProactiveCategory | str | None = None,
    ) -> int:
        resolved_category = _coerce_optional_category(category)
        async with self._lock:
            count = 0
            for record in self._records.values():
                if record.owner_id != owner_id:
                    continue
                if record.resolution is not ProactiveResolutionCode.DELIVER:
                    continue
                if record.delivered_at is None:
                    continue
                if not (since <= record.delivered_at < until):
                    continue
                if (
                    resolved_category is not None
                    and record.proposal.category != resolved_category
                ):
                    continue
                count += 1
            return count

    async def last_delivered_at(
        self,
        owner_id: UUID,
        *,
        category: ProactiveCategory | str | None = None,
    ) -> datetime | None:
        resolved_category = _coerce_optional_category(category)
        async with self._lock:
            moments = [
                record.delivered_at
                for record in self._records.values()
                if record.owner_id == owner_id
                and record.resolution is ProactiveResolutionCode.DELIVER
                and record.delivered_at is not None
                and (
                    resolved_category is None
                    or record.proposal.category == resolved_category
                )
            ]
            return max(moments) if moments else None

    async def has_delivered_dedup(self, owner_id: UUID, dedup_key: str) -> bool:
        async with self._lock:
            record_id = self._dedup.get((owner_id, dedup_key))
            if record_id is None:
                return False
            record = self._records[record_id]
            return record.resolution is ProactiveResolutionCode.DELIVER

    async def get(
        self, owner_id: UUID, delivery_id: str
    ) -> ProactiveDeliveryClaim | None:
        async with self._lock:
            record = self._records.get(delivery_id)
            if record is None or record.owner_id != owner_id:
                return None
            return _claim_from_record(record)


class InMemoryRecentActivityReader:
    def __init__(self, activities: Mapping[UUID, RecentActivity] | None = None) -> None:
        self._activities: dict[UUID, RecentActivity] = dict(activities or {})

    def set(self, owner_id: UUID, activity: RecentActivity) -> None:
        self._activities[owner_id] = activity

    async def read(
        self, owner_id: UUID, *, since: datetime | None = None
    ) -> RecentActivity:
        activity = self._activities.get(owner_id, RecentActivity())
        if (
            since is not None
            and activity.last_at is not None
            and activity.last_at < since
        ):
            return RecentActivity(interactions=0, last_at=activity.last_at)
        return activity


class InMemoryNotificationPolicyReader:
    def __init__(self) -> None:
        self._policies: dict[UUID, tuple[NotificationPolicy, int]] = {}

    def set(
        self,
        owner_id: UUID,
        policy: NotificationPolicy,
        *,
        version: int | None = None,
    ) -> None:
        if version is None:
            _current, current_version = self._policies.get(
                owner_id, (NotificationPolicy(), 0)
            )
            version = current_version + 1
        self._policies[owner_id] = (policy, version)

    async def get(self, owner_id: UUID) -> tuple[NotificationPolicy, int]:
        return self._policies.get(owner_id, (NotificationPolicy(), 0))


__all__ = [
    "InMemoryNotificationPolicyReader",
    "InMemoryProactiveDeliveryStore",
    "InMemoryProactivePolicyStore",
    "InMemoryRecentActivityReader",
    "NotificationPolicyReader",
    "ProactiveDeliveryClaim",
    "ProactiveDeliveryStore",
    "ProactivePolicyConflict",
    "ProactivePolicyStore",
    "RecentActivity",
    "RecentActivityReader",
]
