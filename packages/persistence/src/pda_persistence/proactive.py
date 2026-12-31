"""PostgreSQL proactive policy, recent activity and delivery persistence.

Proactive delivery jobs reuse the existing ``job`` table (``kind =
"proactive_delivery"``) so no new schema or migration is introduced. Every
write or claim transaction serialises on the single owner row.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import case, func, literal, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_notifications.proactive import (
    ProactiveCategory,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveResolutionCode,
    RecentActivity,
)
from pda_notifications.proactive_store import (
    ProactiveDeliveryClaim,
    ProactivePolicyConflict,
)
from pda_persistence.db import session_scope
from pda_persistence.schema import (
    conversation,
    job,
    job_sequence_seq,
    message,
    owner,
    settings,
)
from pda_scheduler.proactive import PROACTIVE_DELIVERY_KIND

_LEASE_SECONDS = 30
_MAX_ATTEMPTS = 3
_DELIVERY_IDEMPOTENCY_PREFIX = "proactive-delivery:"
_DELIVERED_RESULT_PREFIX = "proactive-resolution:deliver"
_CANCEL_REASON = "user_stop"


class ProactiveUnavailable(Exception):
    """Proactive persistence is unavailable."""


class ProactiveConflict(ProactivePolicyConflict):
    """A versioned proactive setting conflicted with stored state."""


class _PostgresProactiveBase:
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError:
            raise ProactiveUnavailable from None

    @staticmethod
    async def _lock_owner(session: AsyncSession, owner_id: UUID) -> None:
        found = await session.scalar(
            select(owner.c.id).where(owner.c.id == owner_id).with_for_update()
        )
        if found is None:
            raise ProactiveUnavailable("owner_missing")


class PostgresProactivePolicyStore(_PostgresProactiveBase):
    """Versioned proactive policy persisted in the ``settings`` table."""

    SCOPE = "proactive"
    KEY = "policy"

    async def get(self, owner_id: UUID) -> tuple[ProactivePolicy, int]:
        del owner_id  # single-owner product; the settings row is global
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(settings.c.value, settings.c.version).where(
                            settings.c.scope == self.SCOPE,
                            settings.c.key == self.KEY,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return ProactivePolicy(), 0
        raw = row["value"]
        payload = json.loads(raw) if isinstance(raw, str) else raw
        return ProactivePolicy.model_validate(payload), int(row["version"])

    async def set(
        self,
        owner_id: UUID,
        policy: ProactivePolicy,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[ProactivePolicy, int]:
        payload = policy.model_dump(mode="json")
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, owner_id)
            row = (
                await session.execute(
                    select(settings.c.version)
                    .where(
                        settings.c.scope == self.SCOPE,
                        settings.c.key == self.KEY,
                    )
                    .with_for_update()
                )
            ).first()
            current = 0 if row is None else int(row[0])
            if current != expected_version:
                raise ProactiveConflict("proactive_policy_conflict")
            next_version = current + 1
            if row is None:
                await session.execute(
                    settings.insert().values(
                        scope=self.SCOPE,
                        key=self.KEY,
                        value=payload,
                        schema_version=1,
                        version=next_version,
                        updated_at=now,
                    )
                )
            else:
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == self.SCOPE,
                        settings.c.key == self.KEY,
                    )
                    .values(
                        value=payload,
                        schema_version=1,
                        version=next_version,
                        updated_at=now,
                    )
                )
        return policy, next_version


class PostgresRecentActivityReader(_PostgresProactiveBase):
    """Counts persisted user messages for an owner within a time window."""

    async def read(
        self,
        owner_id: UUID,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> RecentActivity:
        conditions = [
            conversation.c.owner_id == owner_id,
            message.c.role == "user",
            message.c.expired_at.is_(None),
        ]
        if since is not None:
            conditions.append(message.c.created_at >= since)
        if until is not None:
            conditions.append(message.c.created_at <= until)
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            func.count(message.c.id).label("interactions"),
                            func.max(message.c.created_at).label("last_at"),
                        )
                        .select_from(message)
                        .join(
                            conversation,
                            conversation.c.id == message.c.conversation_id,
                        )
                        .where(*conditions)
                    )
                )
                .mappings()
                .one()
            )
        return RecentActivity(
            interactions=int(row["interactions"] or 0),
            last_at=row["last_at"],
        )


class PostgresProactiveDeliveryStore(_PostgresProactiveBase):
    """Durable proactive delivery queue backed by ``job`` rows."""

    @staticmethod
    def _claim_from_row(
        row: Mapping[str, Any], *, worker_id: str | None = None
    ) -> ProactiveDeliveryClaim:
        proposal = ProactiveProposalPayload.model_validate(row["payload"])
        resolved_worker = (
            worker_id if worker_id is not None else (row["lease_owner"] or "")
        )
        due_at = row["due_at"] if row["due_at"] is not None else proposal.due_at
        return ProactiveDeliveryClaim(
            id=str(row["id"]),
            owner_id=row["owner_id"],
            worker_id=resolved_worker,
            proposal=proposal,
            lease_epoch=int(row["lease_epoch"]),
            attempts=int(row["attempts"]),
            due_at=due_at,
        )

    @staticmethod
    def _idempotency_key(dedup_key: str) -> str:
        return f"{_DELIVERY_IDEMPOTENCY_PREFIX}{dedup_key}"

    async def _lock_active_job(
        self, session: AsyncSession, claim: ProactiveDeliveryClaim
    ) -> Mapping[str, Any]:
        row = (
            (
                await session.execute(
                    select(job)
                    .where(
                        job.c.id == UUID(claim.id),
                        job.c.owner_id == claim.owner_id,
                        job.c.kind == PROACTIVE_DELIVERY_KIND,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if (
            row is None
            or row["state"] != "running"
            or int(row["lease_epoch"]) != claim.lease_epoch
            or row["lease_owner"] != claim.worker_id
        ):
            raise ValueError("delivery claim is not active")
        return row

    async def enqueue(
        self,
        owner_id: UUID,
        proposal: ProactiveProposalPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveDeliveryClaim:
        moment = now if now is not None else datetime.now(UTC)
        idempotency_key = self._idempotency_key(proposal.dedup_key)
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, owner_id)
            existing = (
                (
                    await session.execute(
                        select(job).where(
                            job.c.owner_id == owner_id,
                            job.c.idempotency_key == idempotency_key,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                return self._claim_from_row(existing)
            sequence = await session.scalar(select(job_sequence_seq.next_value()))
            assert sequence is not None
            row = (
                (
                    await session.execute(
                        job.insert()
                        .values(
                            id=uuid4(),
                            owner_id=owner_id,
                            kind=PROACTIVE_DELIVERY_KIND,
                            priority_base=3,
                            priority_effective=3,
                            state="queued",
                            idempotency_key=idempotency_key,
                            request_hash=hashlib.sha256(
                                proposal.model_dump_json().encode("utf-8")
                            ).hexdigest(),
                            due_at=proposal.due_at,
                            attempts=0,
                            max_attempts=_MAX_ATTEMPTS,
                            lease_epoch=0,
                            payload=proposal.model_dump(mode="json"),
                            sequence=int(sequence),
                            version=1,
                            created_at=moment,
                            updated_at=moment,
                        )
                        .returning(job)
                    )
                )
                .mappings()
                .one()
            )
        return self._claim_from_row(row)

    async def claim_due(
        self, owner_id: UUID, worker_id: str, *, now: datetime
    ) -> ProactiveDeliveryClaim | None:
        async with self._connection() as session:
            due = await session.scalar(
                select(literal(1))
                .select_from(job)
                .where(
                    job.c.owner_id == owner_id,
                    job.c.kind == PROACTIVE_DELIVERY_KIND,
                    or_(
                        (job.c.state == "running")
                        & job.c.lease_until.is_not(None)
                        & (job.c.lease_until <= now),
                        job.c.state.in_(("queued", "retry_wait"))
                        & job.c.due_at.is_not(None)
                        & (job.c.due_at <= now)
                        & or_(
                            job.c.next_attempt_at.is_(None),
                            job.c.next_attempt_at <= now,
                        ),
                    ),
                )
                .limit(1)
            )
            if due is None:
                return None
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, owner_id)
            await session.execute(
                update(job)
                .where(
                    job.c.owner_id == owner_id,
                    job.c.kind == PROACTIVE_DELIVERY_KIND,
                    job.c.state == "running",
                    job.c.lease_until.is_not(None),
                    job.c.lease_until <= now,
                )
                .values(
                    state="retry_wait",
                    next_attempt_at=now,
                    lease_owner=None,
                    lease_until=None,
                    last_error_code="lease_expired",
                    updated_at=now,
                    version=job.c.version + 1,
                )
            )
            candidate = (
                (
                    await session.execute(
                        select(job)
                        .where(
                            job.c.owner_id == owner_id,
                            job.c.kind == PROACTIVE_DELIVERY_KIND,
                            job.c.state.in_(("queued", "retry_wait")),
                            job.c.due_at.is_not(None),
                            job.c.due_at <= now,
                            or_(
                                job.c.next_attempt_at.is_(None),
                                job.c.next_attempt_at <= now,
                            ),
                        )
                        .order_by(job.c.due_at, job.c.sequence)
                        .limit(1)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if candidate is None:
                return None
            row = (
                (
                    await session.execute(
                        update(job)
                        .where(job.c.id == candidate["id"])
                        .values(
                            state="running",
                            attempts=job.c.attempts + 1,
                            lease_owner=worker_id,
                            lease_epoch=job.c.lease_epoch + 1,
                            lease_until=now + timedelta(seconds=_LEASE_SECONDS),
                            updated_at=now,
                            version=job.c.version + 1,
                        )
                        .returning(job)
                    )
                )
                .mappings()
                .one()
            )
        return self._claim_from_row(row, worker_id=worker_id)

    async def defer(
        self, claim: ProactiveDeliveryClaim, *, due_at: datetime, now: datetime
    ) -> None:
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, claim.owner_id)
            row = await self._lock_active_job(session, claim)
            await session.execute(
                update(job)
                .where(job.c.id == row["id"])
                .values(
                    state="queued",
                    due_at=due_at,
                    attempts=case(
                        (job.c.attempts > 0, job.c.attempts - 1),
                        else_=0,
                    ),
                    lease_owner=None,
                    lease_until=None,
                    next_attempt_at=None,
                    updated_at=now,
                    version=job.c.version + 1,
                )
            )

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
        result_ref = f"proactive-resolution:{resolved.value}"
        if notification_id is not None:
            result_ref = f"{result_ref}:notification:{notification_id}"
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, claim.owner_id)
            row = await self._lock_active_job(session, claim)
            await session.execute(
                update(job)
                .where(job.c.id == row["id"])
                .values(
                    state="succeeded",
                    lease_owner=None,
                    lease_until=None,
                    next_attempt_at=None,
                    result_ref=result_ref,
                    updated_at=now,
                    version=job.c.version + 1,
                )
            )

    async def fail(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        error_code: str,
        retry_at: datetime,
        now: datetime,
    ) -> None:
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, claim.owner_id)
            row = await self._lock_active_job(session, claim)
            exhausted = int(row["attempts"]) >= int(row["max_attempts"])
            values: dict[str, Any] = {
                "state": "dead_letter" if exhausted else "retry_wait",
                "next_attempt_at": None if exhausted else retry_at,
                "last_error_code": error_code,
                "lease_owner": None,
                "lease_until": None,
                "updated_at": now,
                "version": job.c.version + 1,
            }
            await session.execute(
                update(job).where(job.c.id == row["id"]).values(**values)
            )

    async def cancel_pending(
        self,
        owner_id: UUID,
        *,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> int:
        del reason  # user stops always carry the fixed ``user_stop`` reason
        moment = now if now is not None else datetime.now(UTC)
        async with self._connection() as session, session.begin():
            await self._lock_owner(session, owner_id)
            cancelled = (
                (
                    await session.execute(
                        update(job)
                        .where(
                            job.c.owner_id == owner_id,
                            job.c.kind == PROACTIVE_DELIVERY_KIND,
                            job.c.state.in_(("queued", "retry_wait", "paused")),
                        )
                        .values(
                            state="cancelled",
                            lease_owner=None,
                            lease_until=None,
                            next_attempt_at=None,
                            cancel_reason=_CANCEL_REASON,
                            updated_at=moment,
                            version=job.c.version + 1,
                        )
                        .returning(job.c.id)
                    )
                )
                .scalars()
                .all()
            )
            marked = (
                (
                    await session.execute(
                        update(job)
                        .where(
                            job.c.owner_id == owner_id,
                            job.c.kind == PROACTIVE_DELIVERY_KIND,
                            job.c.state == "running",
                        )
                        .values(
                            state="cancel_pending",
                            cancel_reason=_CANCEL_REASON,
                            updated_at=moment,
                            version=job.c.version + 1,
                        )
                        .returning(job.c.id)
                    )
                )
                .scalars()
                .all()
            )
        return len(cancelled) + len(marked)

    @staticmethod
    def _delivered_conditions(owner_id: UUID) -> list[Any]:
        return [
            job.c.owner_id == owner_id,
            job.c.kind == PROACTIVE_DELIVERY_KIND,
            job.c.state == "succeeded",
            job.c.result_ref.like(f"{_DELIVERED_RESULT_PREFIX}%"),
        ]

    @staticmethod
    def _category_value(category: ProactiveCategory | str | None) -> str | None:
        if category is None:
            return None
        if isinstance(category, ProactiveCategory):
            return category.value
        return ProactiveCategory(category).value

    async def count_delivered(
        self,
        owner_id: UUID,
        *,
        since: datetime,
        until: datetime,
        category: ProactiveCategory | str | None = None,
    ) -> int:
        conditions = [
            *self._delivered_conditions(owner_id),
            job.c.updated_at >= since,
            job.c.updated_at < until,
        ]
        category_value = self._category_value(category)
        if category_value is not None:
            conditions.append(job.c.payload["category"].astext == category_value)
        async with self._connection() as session:
            count = await session.scalar(
                select(func.count()).select_from(job).where(*conditions)
            )
        return int(count or 0)

    async def last_delivered_at(
        self,
        owner_id: UUID,
        *,
        category: ProactiveCategory | str | None = None,
    ) -> datetime | None:
        conditions = list(self._delivered_conditions(owner_id))
        category_value = self._category_value(category)
        if category_value is not None:
            conditions.append(job.c.payload["category"].astext == category_value)
        async with self._connection() as session:
            value = await session.scalar(
                select(func.max(job.c.updated_at)).select_from(job).where(*conditions)
            )
        return value

    async def has_delivered_dedup(self, owner_id: UUID, dedup_key: str) -> bool:
        async with self._connection() as session:
            found = await session.scalar(
                select(job.c.id)
                .where(
                    *self._delivered_conditions(owner_id),
                    job.c.idempotency_key == self._idempotency_key(dedup_key),
                )
                .limit(1)
            )
        return found is not None


__all__ = [
    "PostgresProactiveDeliveryStore",
    "PostgresProactivePolicyStore",
    "PostgresRecentActivityReader",
    "ProactiveConflict",
    "ProactiveUnavailable",
]
