"""Notification delivery workers: channel delivery (#21) and proactive."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime, time, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from pda_logging.metrics import counter as _metric_counter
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
from pda_notifications.emergency import EMERGENCY_ROUTING
from pda_notifications.model import (
    DeliveryRecord,
    DeliveryStatus,
    Notification,
    NotificationCreate,
)
from pda_notifications.observability import (
    emit_delivery_failed,
    emit_delivery_finished,
    emit_dnd_suppressed,
    emit_renotify_scheduled,
)
from pda_notifications.policy import NotificationPolicy, TimezoneSource, resolve_tz
from pda_notifications.proactive import (
    ProactiveResolution,
    ProactiveResolutionCode,
    revalidate_proactive_delivery,
)
from pda_notifications.proactive_store import (
    NotificationPolicyReader,
    ProactiveDeliveryClaim,
    ProactiveDeliveryStore,
    ProactivePolicyStore,
    RecentActivityReader,
)
from pda_notifications.push import PushDispatcher, PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import (
    NotificationLeaseLost,
    NotificationMissing,
    QuietDeferralStore,
)

logger = logging.getLogger(__name__)

# Low-cardinality notification families (#41): bounded channel and outcome only.
_NOTIFICATION_DELIVERIES_TOTAL = _metric_counter(
    "pda_notification_deliveries_total",
    "Notification channel deliveries by channel and outcome.",
)

DEFAULT_LEASE_SECONDS = 300.0
_LEASE_TIMEOUT_MARGIN_SECONDS = 30.0


class PushDeliverer(Protocol):
    async def deliver(self, owner_id: UUID, notification_id: UUID) -> PushOutcome: ...


class TickResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    recovered_leases: int = 0
    expired: int = 0
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    deferred: int = 0
    skipped: int = 0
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
        self._quiet_signature: tuple[NotificationPolicy, str | None] | None = None
        self._fallback_task_ids: set[UUID] = set()

    async def _take_delivery_mode(self, task: DeliveryTask) -> str | None:
        """Return ``fallback`` for a fallback-enqueued first attempt."""

        if task.id in self._fallback_task_ids:
            self._fallback_task_ids.discard(task.id)
            if task.attempt_count <= 1:
                return "fallback"
            return None
        if task.channel == "push" or task.attempt_count > 1:
            return None
        # Fallback tasks are enqueued after a failed push; infer across worker
        # restarts from the persisted push task state.
        tasks = await self._store.list_tasks(
            task.owner_id, notification_id=task.notification_id
        )
        if any(item.channel == "push" and item.state == "failed" for item in tasks):
            return "fallback"
        return None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def service(self) -> NotificationService:
        return self._service

    @property
    def orchestrator(self) -> NotificationDeliveryOrchestrator:
        return self._orchestrator

    async def _renew_task_lease(
        self, task: DeliveryTask, routing: NotificationRouting
    ) -> None:
        lease_seconds = max(
            self._lease_seconds,
            float(routing.timeout_seconds) + _LEASE_TIMEOUT_MARGIN_SECONDS,
        )
        await self._store.renew_task_lease(
            task.id,
            lease_owner=self._worker_id,
            lease_epoch=task.lease_epoch,
            lease_seconds=lease_seconds,
            now=self._now(),
        )

    async def _reevaluate_quiet_deferred_tasks(self, now: datetime) -> None:
        if not isinstance(self._store, QuietDeferralStore):
            return
        waiting = await self._store.list_quiet_deferred_tasks(now)
        if not waiting:
            return
        due_ids: set[UUID] = set()
        for task in waiting:
            try:
                notification = await self._service.get(
                    task.owner_id, task.notification_id
                )
            except NotificationMissing:
                continue
            new_end = self._orchestrator.quiet_deferral_until(
                notification.severity, now
            )
            if new_end is None or new_end < task.next_attempt_at:
                due_ids.add(task.id)
        if due_ids:
            await self._store.wake_quiet_deferred_tasks(now, task_ids=due_ids)

    async def tick(self, limit: int | None = None) -> TickResult:
        start_now = self._now()
        recovered = await self._store.recover_expired_leases(start_now)
        expired = await self._store.expire_tasks(start_now)
        signature = self._orchestrator.quiet_hours_signature()
        if signature != self._quiet_signature:
            self._quiet_signature = signature
            await self._reevaluate_quiet_deferred_tasks(start_now)
        due_task_ids = await self._store.list_due_task_ids(start_now, limit=limit)
        await self._store.record_heartbeat(self._worker_id, start_now, status="ready")

        sent = retried = deferred = skipped = failed = unknown = 0
        fallback_enqueued = lease_lost = claimed_count = 0
        for task_id in due_task_ids:
            claim_now = self._now()
            task = await self._store.claim_due_task_by_id(
                task_id,
                claim_now,
                lease_owner=self._worker_id,
                lease_seconds=self._lease_seconds,
            )
            if task is None:
                continue
            claimed_count += 1
            try:
                state, fallback_count = await self._process_task(task, claim_now)
            except NotificationLeaseLost:
                lease_lost += 1
                continue
            fallback_enqueued += fallback_count
            if state == "sent":
                sent += 1
            elif state == "retry_wait":
                retried += 1
            elif state == "deferred":
                deferred += 1
            elif state == "skipped":
                skipped += 1
            elif state == "unknown":
                unknown += 1
            else:
                failed += 1

        end_now = self._now()
        await self._store.record_heartbeat(self._worker_id, end_now, status="ready")
        return TickResult(
            recovered_leases=len(recovered),
            expired=len(expired),
            claimed=claimed_count,
            sent=sent,
            retried=retried,
            deferred=deferred,
            skipped=skipped,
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
            emit_delivery_failed(
                notification_id=task.notification_id,
                channel=task.channel,
                status="failed",
                attempt=task.attempt_count,
                reason="notification_missing",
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
        routing, policy_version = await self._store.get_routing_with_version(
            task.owner_id
        )
        # Revalidate inbox state and quiet-hours policy right before delivery:
        # a delayed or recovered push task may have been read/acked or deferred.
        if notification.status == "acked" or notification.ack_at is not None:
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="failed",
                now=now,
                error_code="notification_acked",
            )
            emit_delivery_finished(
                notification_id=notification.id,
                channel="push",
                status="failed",
                attempt=task.attempt_count,
                outcome="skipped",
                reason="notification_acked",
                policy_version=policy_version,
            )
            return "skipped", 0
        if notification.status == "read" or notification.read_at is not None:
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="failed",
                now=now,
                error_code="notification_read",
            )
            emit_delivery_finished(
                notification_id=notification.id,
                channel="push",
                status="failed",
                attempt=task.attempt_count,
                outcome="skipped",
                reason="notification_read",
                policy_version=policy_version,
            )
            return "skipped", 0
        new_end = self._orchestrator.quiet_deferral_until(notification.severity, now)
        if new_end is not None:
            new_expires_at = max(
                task.expires_at,
                new_end + timedelta(seconds=routing.expires_after_seconds),
            )
            await self._store.defer_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                next_attempt_at=new_end,
                expires_at=new_expires_at,
                now=now,
                error_code="quiet_hours_deferred",
            )
            emit_dnd_suppressed(
                severity=notification.severity,
                notification_id=notification.id,
                channel="push",
                reason="quiet_hours",
                policy_version=policy_version,
            )
            return "deferred", 0
        await self._renew_task_lease(task, routing)
        push_sent = 0
        error_code: str | None = None
        transient_failed = 0
        if self._push is None:
            error_code = "push_not_configured"
        else:
            try:
                async with asyncio.timeout(float(routing.timeout_seconds)):
                    outcome = await self._push.deliver(
                        task.owner_id, task.notification_id
                    )
                push_sent = int(outcome.sent)
                transient_failed = int(outcome.transient)
                if push_sent <= 0:
                    error_code = (
                        "dns_resolution_failed"
                        if transient_failed > 0
                        else "push_not_sent"
                    )
            except TimeoutError:
                error_code = "push_timeout"
            except Exception:  # noqa: BLE001 - never leak push transport errors
                error_code = "push_failed"
        if (
            push_sent <= 0
            and transient_failed > 0
            and task.attempt_count < task.max_attempts
        ):
            delay = compute_backoff(
                task.attempt_count,
                base_delay_seconds=routing.base_delay_seconds,
                max_delay_seconds=routing.max_delay_seconds,
                jitter_ratio=routing.jitter_ratio,
                random_fn=self._random_fn,
            )
            next_attempt_at = now + timedelta(seconds=delay)
            retry_delivery = DeliveryRecord(
                id=uuid4(),
                notification_id=task.notification_id,
                owner_id=task.owner_id,
                channel="push",
                destination_ref=task.destination_ref,
                attempt=task.attempt_count,
                status="failed",
                provider_id="push",
                sent_at=None,
                retry_at=next_attempt_at,
                error_redacted=error_code,
            )
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="retry_wait",
                now=now,
                error_code=error_code,
                next_attempt_at=next_attempt_at,
                delivery=retry_delivery,
            )
            emit_delivery_failed(
                notification_id=notification.id,
                channel="push",
                status="failed",
                attempt=task.attempt_count,
                reason=error_code,
                policy_version=policy_version,
            )
            return "retry_wait", 0

        specs, _kinds = await self._orchestrator.prepare_after_push_specs(
            task.owner_id,
            notification,
            push_sent=push_sent,
            routing=routing,
            policy_version=policy_version,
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
        if push_sent <= 0:
            # These dispatches replace a failed push: mark them as fallback so
            # the delivery event distinguishes them from a new notification.
            self._fallback_task_ids.update(item.id for item in created)
        if push_sent > 0:
            emit_delivery_finished(
                notification_id=notification.id,
                channel="push",
                status="sent",
                attempt=task.attempt_count,
                policy_version=policy_version,
            )
        else:
            emit_delivery_failed(
                notification_id=notification.id,
                channel="push",
                status=delivery_status,
                attempt=task.attempt_count,
                outcome="unknown" if delivery_status == "unknown" else "failed",
                reason=error_code,
                policy_version=policy_version,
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
        routing, policy_version = await self._store.get_routing_with_version(
            task.owner_id
        )
        # Revalidate inbox state and quiet-hours policy right before delivery:
        # a delayed task may have been read/acked or become deferred again.
        if notification.status == "acked" or notification.ack_at is not None:
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="failed",
                now=now,
                error_code="notification_acked",
            )
            emit_delivery_finished(
                notification_id=notification.id,
                channel=kind,
                status="failed",
                attempt=task.attempt_count,
                outcome="skipped",
                reason="notification_acked",
                delivery_mode=await self._take_delivery_mode(task),
                policy_version=policy_version,
            )
            return "skipped", 0
        if notification.status == "read" or notification.read_at is not None:
            await self._store.complete_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                state="failed",
                now=now,
                error_code="notification_read",
            )
            emit_delivery_finished(
                notification_id=notification.id,
                channel=kind,
                status="failed",
                attempt=task.attempt_count,
                outcome="skipped",
                reason="notification_read",
                delivery_mode=await self._take_delivery_mode(task),
                policy_version=policy_version,
            )
            return "skipped", 0
        new_end = self._orchestrator.quiet_deferral_until(notification.severity, now)
        if new_end is not None:
            new_expires_at = max(
                task.expires_at,
                new_end + timedelta(seconds=routing.expires_after_seconds),
            )
            await self._store.defer_task(
                task.id,
                lease_owner=self._worker_id,
                lease_epoch=task.lease_epoch,
                next_attempt_at=new_end,
                expires_at=new_expires_at,
                now=now,
                error_code="quiet_hours_deferred",
            )
            emit_dnd_suppressed(
                severity=notification.severity,
                notification_id=notification.id,
                channel=kind,
                reason="quiet_hours",
                policy_version=policy_version,
            )
            return "deferred", 0
        await self._renew_task_lease(task, routing)
        try:
            record = await self._store.get_channel(task.owner_id, kind)
        except NotificationChannelNotConfigured:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_not_configured",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task,
                notification,
                routing,
                result,
                now,
                policy_version=policy_version,
            )
        if not record.enabled:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_disabled",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task,
                notification,
                routing,
                result,
                now,
                policy_version=policy_version,
            )
        if not record.configured:
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_not_configured",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task,
                notification,
                routing,
                result,
                now,
                policy_version=policy_version,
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
                    task,
                    notification,
                    routing,
                    result,
                    now,
                    policy_version=policy_version,
                )
        elif task.destination_ref != f"{kind}:{record.id}":
            result = DeliveryResult(
                outcome="rejected",
                error_code="channel_destination_mismatch",
                provider_id=kind,
            )
            return await self._complete_channel_result(
                task,
                notification,
                routing,
                result,
                now,
                policy_version=policy_version,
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
            task,
            notification,
            routing,
            result,
            now,
            policy_version=policy_version,
        )

    async def _complete_channel_result(
        self,
        task: DeliveryTask,
        notification: Notification,
        routing: NotificationRouting,
        result: DeliveryResult,
        now: datetime,
        *,
        policy_version: int | None = None,
    ) -> tuple[str, int]:
        kind = task.channel
        with suppress(Exception):
            _NOTIFICATION_DELIVERIES_TOTAL.inc(
                {"channel": kind, "outcome": result.outcome}
            )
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
        delivery_mode = await self._take_delivery_mode(task)
        if result.outcome == "sent":
            emit_delivery_finished(
                notification_id=notification.id,
                channel=kind,
                status="sent",
                attempt=task.attempt_count,
                delivery_mode=delivery_mode,
                policy_version=policy_version,
            )
        else:
            emit_delivery_failed(
                notification_id=notification.id,
                channel=kind,
                status=result.outcome,
                attempt=task.attempt_count,
                outcome="unknown" if result.outcome == "unknown" else "failed",
                reason=result.error_code,
                delivery_mode=delivery_mode,
                policy_version=policy_version,
            )
        return state, 0


class ProactiveNotificationWorker:
    def __init__(
        self,
        delivery_store: ProactiveDeliveryStore,
        policies: ProactivePolicyStore,
        notification_policies: NotificationPolicyReader,
        recent_activity: RecentActivityReader,
        notifications: NotificationService,
        *,
        dispatcher: PushDispatcher | None = None,
        timezone: TimezoneSource = None,
        worker_id: str = "proactive-worker",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._delivery_store = delivery_store
        self._policies = policies
        self._notification_policies = notification_policies
        self._recent_activity = recent_activity
        self._notifications = notifications
        self._dispatcher = dispatcher
        self._timezone = timezone
        self._worker_id = worker_id
        self._clock = now or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            raise ValueError(
                "proactive worker clock must return a timezone-aware datetime"
            )
        return moment.astimezone(UTC)

    def _day_bounds(self, now: datetime) -> tuple[datetime, datetime]:
        tz = resolve_tz(self._timezone) or UTC
        local_now = now.astimezone(tz)
        start_local = datetime.combine(local_now.date(), time(0, 0), tzinfo=tz)
        end_local = datetime.combine(
            local_now.date() + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        return start_local.astimezone(UTC), end_local.astimezone(UTC)

    async def tick_owner(self, owner_id: UUID) -> bool:
        now = self._now()
        claim = await self._delivery_store.claim_due(owner_id, self._worker_id, now=now)
        if claim is None:
            return await self._renotify_once(owner_id, now)
        try:
            await self._process_claim(owner_id, claim, now)
        except Exception as exc:  # noqa: BLE001 - any delivery failure must be retried.
            logger.warning("proactive delivery failed: %s", type(exc).__name__)
            await self._delivery_store.fail(
                claim,
                error_code=type(exc).__name__,
                retry_at=now + timedelta(minutes=1),
                now=now,
            )
        return True

    async def _renotify_once(self, owner_id: UUID, now: datetime) -> bool:
        due = await self._notifications.due_renotifications(owner_id, now=now)
        if not due:
            return False
        notification = due[0]
        updated = await self._notifications.bump_renotify(owner_id, notification.id)
        _policy, policy_version = await self._notification_policies.get(owner_id)
        emit_renotify_scheduled(
            notification_id=updated.id,
            severity=updated.severity,
            renotify_count=updated.renotify_count,
            reason="renotify_due",
            policy_version=policy_version,
        )
        if self._dispatcher is not None:
            outcome = await self._dispatcher.deliver(
                owner_id, notification.id, routing=EMERGENCY_ROUTING
            )
            attempt = max(1, updated.renotify_count)
            if outcome.sent > 0:
                emit_delivery_finished(
                    notification_id=updated.id,
                    channel="push",
                    status="sent",
                    attempt=attempt,
                    delivery_mode="renotify",
                    policy_version=policy_version,
                    renotify_count=updated.renotify_count,
                )
            else:
                emit_delivery_failed(
                    notification_id=updated.id,
                    channel="push",
                    status="timeout" if outcome.timeout > 0 else "failed",
                    attempt=attempt,
                    reason="push_timeout" if outcome.timeout > 0 else "push_not_sent",
                    delivery_mode="renotify",
                    policy_version=policy_version,
                    renotify_count=updated.renotify_count,
                )
        return True

    async def _process_claim(
        self,
        owner_id: UUID,
        claim: ProactiveDeliveryClaim,
        now: datetime,
    ) -> None:
        policy, policy_version = await self._policies.get(owner_id)
        (
            notification_policy,
            notification_policy_version,
        ) = await self._notification_policies.get(owner_id)
        activity = await self._recent_activity.read(
            owner_id,
            since=now - timedelta(minutes=policy.recent_activity_minutes),
        )
        day_start, day_end = self._day_bounds(now)
        daily_count = await self._delivery_store.count_delivered(
            owner_id, since=day_start, until=day_end
        )
        category_count = await self._delivery_store.count_delivered(
            owner_id,
            since=day_start,
            until=day_end,
            category=claim.proposal.category,
        )
        last_delivered_at = await self._delivery_store.last_delivered_at(
            owner_id, category=claim.proposal.category
        )
        duplicate = await self._delivery_store.has_delivered_dedup(
            owner_id, claim.proposal.dedup_key
        )
        resolution = revalidate_proactive_delivery(
            claim.proposal,
            policy=policy,
            notification_policy=notification_policy,
            now=now,
            timezone=self._timezone,
            recent_activity=activity,
            daily_count=daily_count,
            category_count=category_count,
            last_delivered_at=last_delivered_at,
            duplicate=duplicate,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )
        if resolution.decision == "send":
            await self._deliver(owner_id, claim, resolution, now)
        elif resolution.decision == "defer":
            if resolution.next_review_at is None:
                raise ValueError("deferred resolution requires next_review_at")
            if resolution.resolution_code == ProactiveResolutionCode.DEFER_QUIET_HOURS:
                emit_dnd_suppressed(
                    severity=claim.proposal.severity or "NORMAL",
                    reason="quiet_hours",
                    policy_version=notification_policy_version,
                )
            await self._delivery_store.defer(
                claim, due_at=resolution.next_review_at, now=now
            )
        else:
            await self._delivery_store.finish(
                claim, resolution=resolution.resolution_code, now=now
            )

    async def _deliver(
        self,
        owner_id: UUID,
        claim: ProactiveDeliveryClaim,
        resolution: ProactiveResolution,
        now: datetime,
    ) -> None:
        proposal = claim.proposal
        if proposal.severity is None or proposal.content is None:
            raise ValueError("proactive send proposal is incomplete")
        notification = await self._notifications.create(
            owner_id,
            NotificationCreate(
                severity=proposal.severity,
                type="proactive",
                source_ref=proposal.rule_id or "proactive",
                summary=proposal.content,
                dedup_key=proposal.dedup_key,
            ),
        )
        if notification.delivered_at is None:
            if resolution.routing.push_allowed and self._dispatcher is not None:
                outcome = await self._dispatcher.deliver(
                    owner_id, notification.id, routing=resolution.routing
                )
                if outcome.sent > 0:
                    emit_delivery_finished(
                        notification_id=notification.id,
                        channel="push",
                        status="sent",
                        attempt=1,
                        policy_version=resolution.notification_policy_version,
                    )
                else:
                    emit_delivery_failed(
                        notification_id=notification.id,
                        channel="push",
                        status="timeout" if outcome.timeout > 0 else "failed",
                        attempt=1,
                        reason="push_timeout"
                        if outcome.timeout > 0
                        else "push_not_sent",
                        policy_version=resolution.notification_policy_version,
                    )
            else:
                await self._notifications.record_delivery(
                    owner_id,
                    notification.id,
                    channel="inbox",
                    status="sent",
                    provider_id="inbox",
                )
                emit_delivery_finished(
                    notification_id=notification.id,
                    channel="inbox",
                    status="sent",
                    attempt=1,
                    policy_version=resolution.notification_policy_version,
                )
        await self._delivery_store.finish(
            claim,
            resolution=ProactiveResolutionCode.DELIVER,
            notification_id=notification.id,
            now=now,
        )


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "NotifyWorker",
    "ProactiveNotificationWorker",
    "PushDeliverer",
    "TickResult",
]
