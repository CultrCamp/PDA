"""Notification delivery planning, backoff, and channel orchestration (FR-18, #21).

External delivery task expiry is measured from the moment the task becomes
eligible (``next_attempt_at``), not from notification creation. A task deferred
by quiet hours therefore expires ``quiet_hours_end + expires_after_seconds``
later, covering the full delivery window after deferral ends.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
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
    DeliveryTaskSpec,
    NotificationChannelNotConfigured,
    NotificationChannelRecord,
    NotificationRouting,
    normalize_email_address,
)
from pda_notifications.channels.factory import build_provider
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.store import NotificationDeliveryStore
from pda_notifications.model import (
    DeliveryRecord,
    Notification,
    NotificationCreate,
)
from pda_notifications.observability import (
    emit_channel_selected,
    emit_delivery_failed,
    emit_delivery_finished,
    emit_dnd_suppressed,
)
from pda_notifications.policy import (
    NotificationPolicy,
    Severity,
    TimezoneSource,
    decide_routing,
    quiet_hours_end,
    resolve_tz,
)
from pda_notifications.service import NotificationService

type ProviderFactory = Callable[
    [NotificationChannelRecord, str | None], NotificationProvider
]


class DeliveryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    direct: tuple[ChannelKind, ...] = ()
    fallback: tuple[ChannelKind, ...] = ()
    push_allowed: bool = False
    suppressed_by_quiet_hours: bool = False
    deferred_until: datetime | None = None


class ChannelTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    notification: Notification
    channel: ChannelKind
    result: DeliveryResult
    delivery: DeliveryRecord | None = None

    @property
    def outcome(self) -> str:
        return self.result.outcome

    @property
    def error_code(self) -> str | None:
        return self.result.error_code


def _usable_channels(
    channels: Mapping[ChannelKind, NotificationChannelRecord]
    | Iterable[NotificationChannelRecord],
) -> dict[ChannelKind, NotificationChannelRecord]:
    records = channels.values() if isinstance(channels, Mapping) else channels
    usable: dict[ChannelKind, NotificationChannelRecord] = {}
    for record in records:
        if record.enabled and record.configured:
            usable[record.kind] = record
    return usable


def quiet_deferral_until(
    severity: Severity,
    policy: NotificationPolicy,
    now: datetime,
    *,
    timezone: TimezoneSource = None,
) -> datetime | None:
    """Return the instant quiet-hours deferral ends, or None when not deferred.

    A severity is deferred only when the routing decision marks it as
    quiet-deferred (push-eligible and currently inside the quiet window).
    Exempt, non-push, and disabled-quiet-hours policies return None.
    """
    decision = decide_routing(severity, policy, now=now, timezone=timezone)
    if not decision.deferred_by_quiet_hours:
        return None
    return quiet_hours_end(now, policy.quiet_hours, timezone=timezone)


def plan_delivery(
    severity: Severity,
    policy: NotificationPolicy,
    routing: NotificationRouting,
    channels: Mapping[ChannelKind, NotificationChannelRecord]
    | Iterable[NotificationChannelRecord],
    now: datetime,
    *,
    timezone: TimezoneSource = None,
    notification_id: UUID | None = None,
    policy_version: int | None = None,
) -> DeliveryPlan:
    """Plan direct/fallback channel kinds for a notification severity."""
    decision = decide_routing(severity, policy, now=now, timezone=timezone)
    usable = _usable_channels(channels)
    direct = tuple(kind for kind in routing.direct.get(severity, ()) if kind in usable)
    fallback = tuple(
        kind
        for kind in routing.fallback.get(severity, ())
        if kind in usable and kind not in direct
    )
    deferred_until = quiet_deferral_until(severity, policy, now, timezone=timezone)
    emit_channel_selected(
        severity=severity,
        direct=direct,
        fallback=fallback,
        push_allowed=decision.push_allowed,
        suppressed_by_quiet_hours=decision.deferred_by_quiet_hours,
        notification_id=notification_id,
        policy_version=policy_version,
    )
    if decision.deferred_by_quiet_hours:
        emit_dnd_suppressed(
            severity=severity,
            notification_id=notification_id,
            policy_version=policy_version,
        )
    return DeliveryPlan(
        direct=direct,
        fallback=fallback,
        push_allowed=decision.push_allowed,
        suppressed_by_quiet_hours=decision.deferred_by_quiet_hours,
        deferred_until=deferred_until,
    )


def compute_backoff(
    attempt: int,
    *,
    base_delay_seconds: float,
    max_delay_seconds: float,
    jitter_ratio: float,
    random_fn: Callable[[], float] | None = None,
) -> float:
    """Exponential backoff with jitter clamped to [1.0, max_delay_seconds]."""
    step = max(1, int(attempt))
    exponent = min(step - 1, 60)
    raw = float(base_delay_seconds) * (2.0**exponent)
    jitter = min(max(float(jitter_ratio), 0.0), 1.0)
    if jitter > 0:
        sample = random_fn() if random_fn is not None else random.random()
        sample = min(max(float(sample), 0.0), 1.0)
        factor = 1.0 - jitter + (2.0 * jitter * sample)
        raw = raw * factor
    return float(min(max(raw, 1.0), float(max_delay_seconds)))


def smtp_destination_ref(address: str | None = None) -> str:
    """Destination reference for SMTP: hashed normalized address or allowlist."""
    if not address:
        return "smtp:allowlist"
    normalized = normalize_email_address(address)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"smtp:{digest}"


def channel_destination_ref(
    kind: ChannelKind,
    record: NotificationChannelRecord,
    recipient: str | None = None,
) -> str:
    if kind == "smtp":
        return smtp_destination_ref(recipient)
    return f"{kind}:{record.id}"


class NotificationDeliveryOrchestrator:
    """Plans and schedules independent channel delivery tasks."""

    def __init__(
        self,
        store: NotificationDeliveryStore,
        *,
        service: NotificationService | None = None,
        now: Callable[[], datetime] | None = None,
        policy: NotificationPolicy | None = None,
        validator: SafeDestinationValidator | None = None,
        provider_factory: ProviderFactory | None = None,
        providers: Mapping[ChannelKind, NotificationProvider] | None = None,
        timezone: TimezoneSource = None,
    ) -> None:
        self._store = store
        self._now = now or (lambda: datetime.now(UTC))
        self._timezone = timezone
        self._service = service or NotificationService(
            store, now=self._now, timezone=timezone
        )
        self._policy = policy
        self._validator = validator or SafeDestinationValidator()
        self._provider_factory = provider_factory
        self._providers = dict(providers) if providers is not None else None

    @property
    def store(self) -> NotificationDeliveryStore:
        return self._store

    @property
    def service(self) -> NotificationService:
        return self._service

    @property
    def validator(self) -> SafeDestinationValidator:
        return self._validator

    def _current_policy(self) -> NotificationPolicy:
        if self._policy is not None:
            return self._policy
        return self._service.policy

    def _plan_timezone(self) -> TimezoneSource:
        if self._timezone is not None:
            return self._timezone
        return self._service.timezone

    def quiet_deferral_until(
        self, severity: Severity, now: datetime
    ) -> datetime | None:
        """Quiet-hours deferral end using the current policy and timezone."""
        return quiet_deferral_until(
            severity,
            self._current_policy(),
            now,
            timezone=self._plan_timezone(),
        )

    def quiet_hours_signature(self) -> tuple[NotificationPolicy, str | None]:
        """Snapshot policy and resolved timezone to detect quiet-hours changes."""
        policy = self._current_policy()
        timezone = resolve_tz(self._plan_timezone())
        return policy, str(timezone) if timezone is not None else None

    def _kinds_after_push(
        self, plan: DeliveryPlan, push_sent: int
    ) -> tuple[ChannelKind, ...]:
        if push_sent > 0:
            return plan.direct
        merged: list[ChannelKind] = []
        for kind in (*plan.direct, *plan.fallback):
            if kind not in merged:
                merged.append(kind)
        return tuple(merged)

    async def _external_specs_async(
        self,
        owner_id: UUID,
        notification: Notification,
        routing: NotificationRouting,
        channels: Mapping[ChannelKind, NotificationChannelRecord],
        kinds: Iterable[ChannelKind],
        now: datetime,
        *,
        next_attempt_at: datetime | None = None,
    ) -> list[DeliveryTaskSpec]:
        # Expiry is relative to when the task becomes eligible, not creation:
        # a quiet-hours deferred task gets the full window after quiet end.
        start_at = next_attempt_at or now
        expires_at = start_at + timedelta(seconds=routing.expires_after_seconds)
        specs: list[DeliveryTaskSpec] = []
        for kind in kinds:
            record = channels.get(kind)
            if record is None or not record.enabled or not record.configured:
                continue
            if kind == "smtp":
                allowlist = await self._store.list_smtp_allowlist(owner_id)
                refs = (
                    [smtp_destination_ref(address) for address in allowlist]
                    if allowlist
                    else [smtp_destination_ref(None)]
                )
                for ref in refs:
                    specs.append(
                        DeliveryTaskSpec(
                            notification_id=notification.id,
                            owner_id=owner_id,
                            channel="smtp",
                            destination_ref=ref,
                            max_attempts=routing.max_attempts,
                            next_attempt_at=start_at,
                            expires_at=expires_at,
                        )
                    )
            else:
                specs.append(
                    DeliveryTaskSpec(
                        notification_id=notification.id,
                        owner_id=owner_id,
                        channel=kind,
                        destination_ref=f"{kind}:{record.id}",
                        max_attempts=routing.max_attempts,
                        next_attempt_at=start_at,
                        expires_at=expires_at,
                    )
                )
        return specs

    async def _channels_for(
        self, owner_id: UUID
    ) -> dict[ChannelKind, NotificationChannelRecord]:
        records = await self._store.list_channels(owner_id)
        return {record.kind: record for record in records}

    async def create_and_schedule(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        notification = await self._service.create(owner_id, data, trace_id=trace_id)
        await self.schedule(owner_id, notification.id, trace_id=trace_id)
        return notification

    async def schedule(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        trace_id: UUID | None = None,
    ) -> list[DeliveryTask]:
        del trace_id
        notification = await self._service.get(owner_id, notification_id)
        now = self._now()
        routing, policy_version = await self._store.get_routing_with_version(
            owner_id
        )
        channels = await self._channels_for(owner_id)
        plan = plan_delivery(
            notification.severity,
            self._current_policy(),
            routing,
            channels,
            now,
            timezone=self._plan_timezone(),
            notification_id=notification.id,
            policy_version=policy_version,
        )
        specs: list[DeliveryTaskSpec] = []
        if plan.push_allowed:
            specs.append(
                DeliveryTaskSpec(
                    notification_id=notification.id,
                    owner_id=owner_id,
                    channel="push",
                    destination_ref="push",
                    max_attempts=routing.max_attempts,
                    next_attempt_at=now,
                    expires_at=now + timedelta(seconds=routing.expires_after_seconds),
                )
            )
        else:
            specs.extend(
                await self._external_specs_async(
                    owner_id,
                    notification,
                    routing,
                    channels,
                    (*plan.direct, *plan.fallback),
                    now,
                    next_attempt_at=plan.deferred_until,
                )
            )
        tasks: list[DeliveryTask] = []
        for spec in specs:
            task, _created = await self._store.enqueue_task(spec, now)
            tasks.append(task)
        return tasks

    async def schedule_after_push(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        push_sent: int,
        trace_id: UUID | None = None,
    ) -> list[ChannelKind]:
        del trace_id
        notification = await self._service.get(owner_id, notification_id)
        now = self._now()
        routing, policy_version = await self._store.get_routing_with_version(
            owner_id
        )
        channels = await self._channels_for(owner_id)
        plan = plan_delivery(
            notification.severity,
            self._current_policy(),
            routing,
            channels,
            now,
            timezone=self._plan_timezone(),
            notification_id=notification.id,
            policy_version=policy_version,
        )
        kinds = self._kinds_after_push(plan, push_sent)
        specs = await self._external_specs_async(
            owner_id,
            notification,
            routing,
            channels,
            kinds,
            now,
            next_attempt_at=plan.deferred_until,
        )
        for spec in specs:
            await self._store.enqueue_task(spec, now)
        return list(kinds)

    async def prepare_after_push_specs(
        self,
        owner_id: UUID,
        notification: Notification,
        *,
        push_sent: int,
        routing: NotificationRouting | None = None,
        policy_version: int | None = None,
        now: datetime | None = None,
    ) -> tuple[list[DeliveryTaskSpec], tuple[ChannelKind, ...]]:
        moment = now or self._now()
        if routing is None:
            routing_value, resolved_version = (
                await self._store.get_routing_with_version(owner_id)
            )
        else:
            routing_value = routing
            resolved_version = policy_version
        channels = await self._channels_for(owner_id)
        plan = plan_delivery(
            notification.severity,
            self._current_policy(),
            routing_value,
            channels,
            moment,
            timezone=self._plan_timezone(),
            notification_id=notification.id,
            policy_version=resolved_version,
        )
        kinds = self._kinds_after_push(plan, push_sent)
        specs = await self._external_specs_async(
            owner_id,
            notification,
            routing_value,
            channels,
            kinds,
            moment,
            next_attempt_at=plan.deferred_until,
        )
        return specs, kinds

    async def resolve_provider(
        self,
        owner_id: UUID,
        record: NotificationChannelRecord,
        routing: NotificationRouting,
    ) -> NotificationProvider:
        if self._providers is not None and record.kind in self._providers:
            return self._providers[record.kind]
        secret = await self._store.get_channel_secret(owner_id, record.kind)
        if self._provider_factory is not None:
            return self._provider_factory(record, secret)
        return build_provider(
            record,
            secret=secret,
            validator=self._validator,
            timeout_seconds=float(routing.timeout_seconds),
        )

    async def test_channel(
        self,
        owner_id: UUID,
        kind: ChannelKind,
        *,
        severity: Severity = "NORMAL",
        summary: str | None = None,
        email_subject: str | None = None,
        trace_id: UUID | None = None,
    ) -> ChannelTestResult:
        del trace_id
        record = await self._store.get_channel(owner_id, kind)
        if not record.configured:
            raise NotificationChannelNotConfigured(kind)
        now = self._now()
        routing, policy_version = await self._store.get_routing_with_version(
            owner_id
        )
        notification = await self._service.create(
            owner_id,
            NotificationCreate(
                severity=severity,
                type="notification.channel_test",
                source_ref=f"channel_test:{kind}:{uuid4()}",
                summary=summary if summary is not None else "테스트 알림입니다.",
                dedup_key=f"channel_test:{kind}:{uuid4()}",
                deep_link=None,
            ),
        )
        recipient: str | None = None
        if kind == "smtp":
            allowlist = await self._store.list_smtp_allowlist(owner_id)
            recipient = allowlist[0] if allowlist else None
        destination_ref = channel_destination_ref(kind, record, recipient)
        if kind == "smtp" and recipient is None:
            result = DeliveryResult(
                outcome="rejected",
                error_code="smtp_recipient_not_allowed",
                provider_id="smtp",
                recipient_count=0,
            )
        else:
            provider = await self.resolve_provider(owner_id, record, routing)
            envelope = build_envelope(
                notification,
                include_summary=record.config.include_summary,
                recipient=recipient,
            )
            if email_subject is not None:
                envelope = envelope.model_copy(update={"email_subject": email_subject})
            try:
                async with asyncio.timeout(float(routing.timeout_seconds)):
                    result = await provider.send(envelope)
            except TimeoutError:
                result = DeliveryResult(
                    outcome="timeout",
                    error_code=f"{kind}_timeout",
                    provider_id=kind,
                    recipient_count=0,
                )
            except Exception:  # noqa: BLE001 - never leak provider error text
                result = DeliveryResult(
                    outcome="failed",
                    error_code=f"{kind}_failed",
                    provider_id=kind,
                    recipient_count=0,
                )
        delivery = await self._service.record_delivery(
            owner_id,
            notification.id,
            channel=kind,
            destination_ref=destination_ref,
            status=result.outcome,
            attempt=1,
            provider_id=result.provider_id,
            error=result.error_code,
        )
        detail = (
            result.outcome
            if not result.error_code
            else f"{result.outcome}:{result.error_code}"
        )
        await self._store.append_audit(
            owner_id,
            "channel.test_sent",
            channel=kind,
            notification_id=notification.id,
            detail=detail,
            now=now,
        )
        if result.outcome == "sent":
            emit_delivery_finished(
                notification_id=notification.id,
                channel=kind,
                status=result.outcome,
                attempt=1,
                policy_version=policy_version,
            )
        else:
            emit_delivery_failed(
                notification_id=notification.id,
                channel=kind,
                status=result.outcome,
                attempt=1,
                outcome="unknown" if result.outcome == "unknown" else "failed",
                reason=result.error_code,
                policy_version=policy_version,
            )
        return ChannelTestResult(
            notification=notification,
            channel=kind,
            result=result,
            delivery=delivery,
        )


__all__ = [
    "ChannelTestResult",
    "DeliveryPlan",
    "NotificationDeliveryOrchestrator",
    "ProviderFactory",
    "channel_destination_ref",
    "compute_backoff",
    "plan_delivery",
    "quiet_deferral_until",
    "smtp_destination_ref",
]
