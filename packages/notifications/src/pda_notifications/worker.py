"""NotifyWorker: lease-based independent channel delivery execution (FR-18, #21)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from pda_notifications.channels.base import (
    DeliveryResult,
    NotificationProvider,
    build_envelope,
)
from pda_notifications.channels.config import (
    ChannelKind,
    DeliveryTask,
    NotificationChannelNotConfigured,
    NotificationRouting,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.store import NotificationDeliveryStore
from pda_notifications.delivery import (
    NotificationDeliveryOrchestrator,
    ProviderFactory,
    compute_backoff,
)
from pda_notifications.model import DeliveryRecord, DeliveryStatus, Notification
from pda_notifications.push import PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import NotificationLeaseLost, NotificationMissing

logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 300.0


class PushDeliverer(Protocol):
    async def deliver(self, owner_id: UUID, notification_id: UUID) -> PushOutcome: ...


class TickResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    recovered_leases: int = 0
    expired: int = 0
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    failed: int = 0
    unknown: int = 0
    fallback_enqueued: int = 0
    lease_lost: int = 0


class NotifyWorker:
    """Executes due delivery tasks with leases, retries, and fallback enqueue."""

    def __init__(
        self,
        store: NotificationDeliveryStore,
        *,
        orchestrator: NotificationDeliveryOrchestrator | None = None,
        service: NotificationService | None = None,
        now: Callable[[], datetime] | None = None,
        worker_id: str | None = None,
        push_dispatcher: PushDeliverer | None = None,
        validator: SafeDestinationValidator | None = None,
        provider_factory: ProviderFactory | None = None,
        providers: Mapping[ChannelKind, NotificationProvider] | None = None,
        lease_seconds: float | None = None,
        random_fn: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._now = now or (lambda: datetime.now(UTC))
        if orchestrator is not None:
            self._orchestrator = orchestrator
            self._service = service or orchestrator.service
        else:
            self._service = service or NotificationService(store, now=self._now)
            self._orchestrator = NotificationDeliveryOrchestrator(
                store,
                service=self._service,
                now=self._now,
                validator=validator,
                provider_factory=provider_factory,
                providers=providers,
            )
        self._worker_id = worker_id or f"notify-{uuid4()}"
        self._push = push_dispatcher
        self._lease_seconds = (
            float(lease_seconds) if lease_seconds is not None else DEFAULT_LEASE_SECONDS
        )
        self._random_fn = random_fn

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def service(self) -> NotificationService:
        return self._service

    @property
    def orchestrator(self) -> NotificationDeliveryOrchestrator:
        return self._orchestrator

    async def tick(self, limit: int | None = None) -> TickResult:
        now = self._now()
        recovered = await self._store.recover_expired_leases(now)
        expired = await self._store.expire_tasks(now)
        tasks = await self._store.claim_due_tasks(
            now,
            lease_owner=self._worker_id,
            lease_seconds=self._lease_seconds,
            limit=limit,
        )
        await self._store.record_heartbeat(self._worker_id, now, status="ready")

        sent = retried = failed = unknown = 0
        fallback_enqueued = lease_lost = 0
        for task in tasks:
            try:
                state, fallback_count = await self._process_task(task, now)
            except NotificationLeaseLost:
                lease_lost += 1
                continue
            fallback_enqueued += fallback_count
            if state == "sent":
                sent += 1
            elif state == "retry_wait":
                retried += 1
            elif state == "unknown":
                unknown += 1
            else:
                failed += 1

        await self._store.record_heartbeat(self._worker_id, now, status="ready")
        return TickResult(
            recovered_leases=len(recovered),
            expired=len(expired),
            claimed=len(tasks),
            sent=sent,
            retried=retried,
            failed=failed,
            unknown=unknown,
            fallback_enqueued=fallback_enqueued,
            lease_lost=lease_lost,
        )

    async def _process_task(self, task: DeliveryTask, now: datetime) -> tuple[str, int]:
        try:
            notification = await self._service.get(task.owner_id, task.notification_id)
        except NotificationMissing:
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="failed",
                now=now,
                error_code="notification_missing",
            )
            return "failed", 0
        if task.channel == "push":
            return await self._process_push_task(task, notification, now)
        return await self._process_channel_task(task, notification, now)

    async def _process_push_task(
        self,
        task: DeliveryTask,
        notification: Notification,
        now: datetime,
    ) -> tuple[str, int]:
        routing = await self._store.get_routing(task.owner_id)
        push_sent = 0
        error_code: str | None = None
        if self._push is None:
            error_code = "push_not_configured"
        else:
            try:
                async with asyncio.timeout(float(routing.timeout_seconds)):
                    outcome = await self._push.deliver(
                        task.owner_id, task.notification_id
                    )
                push_sent = int(outcome.sent)
                if push_sent <= 0:
                    error_code = "push_not_sent"
            except TimeoutError:
                error_code = "push_timeout"
            except Exception:  # noqa: BLE001 - never leak push transport errors
                error_code = "push_failed"

        specs, _kinds = await self._orchestrator.prepare_after_push_specs(
            task.owner_id,
            notification,
            push_sent=push_sent,
            routing=routing,
            now=now,
        )
        if push_sent > 0:
            state = "sent"
            error_code = None
            sent_at: datetime | None = now
        else:
            state = "failed"
            sent_at = None
        delivery_status: DeliveryStatus = (
            "sent"
            if push_sent > 0
            else "timeout"
            if error_code == "push_timeout"
            else "failed"
        )
        delivery = DeliveryRecord(
            id=uuid4(),
            notification_id=task.notification_id,
            owner_id=task.owner_id,
            channel="push",
            destination_ref=task.destination_ref,
            attempt=task.attempt_count,
            status=delivery_status,
            provider_id="push",
            sent_at=sent_at,
            error_redacted=error_code,
        )
        _updated, created = await self._store.complete_task_and_enqueue(
            task.id,
            lease_owner=self._worker_id,
            lease_epoch=task.lease_epoch,
            state=state,
            now=now,
            error_code=error_code,
            sent_at=sent_at,
            enqueue_specs=specs,
            delivery=delivery,
        )
        return state, len(created)

    async def _resolve_smtp_recipient(self, task: DeliveryTask) -> str | None:
        if task.destination_ref == "smtp:allowlist":
            return None
        prefix = "smtp:"
        if not task.destination_ref.startswith(prefix):
            return None
        digest = task.destination_ref[len(prefix) :]
        allowlist = await self._store.list_smtp_allowlist(task.owner_id)
        for address in allowlist:
            if hashlib.sha256(address.encode("utf-8")).hexdigest() == digest:
                return address
        return None

    async def _process_channel_task(
        self,
        task: DeliveryTask,
        notification: Notification,
        now: datetime,
    ) -> tuple[str, int]:
        if task.channel == "push":
            raise ValueError("push task routed to channel handler")
        kind: ChannelKind = task.channel
        routing = await self._store.get_routing(task.owner_id)
        try:
            record = await self._store.get_channel(task.owner_id, kind)
        except NotificationChannelNotConfigured:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_not_configured",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task, notification, routing, result, now
            )
        if not record.enabled:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_disabled",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task, notification, routing, result, now
            )
        if not record.configured:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_not_configured",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task, notification, routing, result, now
            )

        recipient: str | None = None
        if kind == "smtp":
            recipient = await self._resolve_smtp_recipient(task)
            if recipient is None:
                result = DeliveryResult(
                    outcome="rejected",
                    error_code="smtp_recipient_not_allowed",
                    provider_id="smtp",
                )
                return await self._complete_channel_result(
                    task, notification, routing, result, now
                )
        elif task.destination_ref != f"{kind}:{record.id}":
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_destination_mismatch",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task, notification, routing, result, now
            )

        provider = await self._orchestrator.resolve_provider(
            task.owner_id, record, routing
        )
        envelope = build_envelope(
            notification,
            include_summary=record.config.include_summary,
            recipient=recipient,
        )
        try:
            async with asyncio.timeout(float(routing.timeout_seconds)):
                result = await provider.send(envelope)
        except TimeoutError:
            result = DeliveryResult(
                outcome="timeout",
                error_code=f"{kind}_timeout",
                provider_id=kind,
            )
        except Exception:  # noqa: BLE001 - never leak provider error text
            result = DeliveryResult(
                outcome="failed",
                error_code=f"{kind}_failed",
                provider_id=kind,
            )
        return await self._complete_channel_result(
            task, notification, routing, result, now
        )

    async def _complete_channel_result(
        self,
        task: DeliveryTask,
        notification: Notification,
        routing: NotificationRouting,
        result: DeliveryResult,
        now: datetime,
    ) -> tuple[str, int]:
        kind = task.channel
        state: str
        next_attempt_at: datetime | None = None
        retry_at: datetime | None = None
        if result.outcome == "sent":
            state = "sent"
        elif result.outcome == "unknown":
            state = "unknown"
        elif result.outcome == "rejected":
            state = "failed"
        elif task.attempt_count < task.max_attempts:
            state = "retry_wait"
            delay = compute_backoff(
                task.attempt_count,
                base_delay_seconds=routing.base_delay_seconds,
                max_delay_seconds=routing.max_delay_seconds,
                jitter_ratio=routing.jitter_ratio,
                random_fn=self._random_fn,
            )
            next_attempt_at = now + timedelta(seconds=delay)
            retry_at = next_attempt_at
        else:
            state = "failed"

        delivery = DeliveryRecord(
            id=uuid4(),
            notification_id=task.notification_id,
            owner_id=task.owner_id,
            channel=kind,
            destination_ref=task.destination_ref,
            attempt=task.attempt_count,
            status=result.outcome,
            provider_id=result.provider_id,
            sent_at=now if result.outcome == "sent" else None,
            retry_at=retry_at,
            error_redacted=result.error_code,
        )
        await self._store.complete_task(
            task.id,
            lease_owner=self._worker_id,
            lease_epoch=task.lease_epoch,
            state=state,
            now=now,
            error_code=result.error_code if state != "sent" else None,
            sent_at=now if state == "sent" else None,
            next_attempt_at=next_attempt_at,
            delivery=delivery,
        )
        return state, 0


__all__ = ["DEFAULT_LEASE_SECONDS", "NotifyWorker", "PushDeliverer", "TickResult"]
