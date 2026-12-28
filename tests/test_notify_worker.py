"""Seam S3: delivery planning/backoff, orchestrator, test_channel, and NotifyWorker."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest

from pda_notifications.channels.base import DeliveryResult, NotificationProvider
from pda_notifications.channels.config import (
    ChannelKind,
    DeliveryTaskSpec,
    MqttChannelConfig,
    NotificationChannelNotConfigured,
    NotificationRouting,
    SmtpChannelConfig,
    WebhookChannelConfig,
)
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import (
    NotificationDeliveryOrchestrator,
    compute_backoff,
    plan_delivery,
    smtp_destination_ref,
)
from pda_notifications.model import NotificationCreate
from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    Severity,
    TimezoneSource,
)
from pda_notifications.push import PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import (
    InMemoryNotificationStore,
    NotificationLeaseLost,
    NotificationMissing,
)
from pda_notifications.worker import NotifyWorker

_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
_QUIET_NOW = datetime(2026, 12, 26, 23, 0, tzinfo=UTC)
_QUIET_END = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, start: datetime = _NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class _FakePush:
    def __init__(self, outcome: PushOutcome) -> None:
        self.outcome = outcome
        self.calls: list[tuple[object, object]] = []

    async def deliver(self, owner_id, notification_id) -> PushOutcome:
        self.calls.append((owner_id, notification_id))
        return self.outcome


def _notification(
    severity: Severity = "HIGH", key: str | None = None
) -> NotificationCreate:
    dedup_key = key or f"incident:{uuid4()}"
    return NotificationCreate(
        severity=severity,
        type="incident.opened",
        source_ref=f"incident:{dedup_key}",
        summary="서버 상태 이상",
        dedup_key=dedup_key,
        deep_link="/app/inbox",
    )


def _webhook_config(enabled: bool = True) -> WebhookChannelConfig:
    return WebhookChannelConfig(
        enabled=enabled,
        url="https://hooks.example.test/notify",
    )


def _mqtt_config(enabled: bool = True) -> MqttChannelConfig:
    return MqttChannelConfig(
        enabled=enabled,
        host="mqtt.example.test",
        topic="pda/notifications",
    )


def _smtp_config(enabled: bool = True) -> SmtpChannelConfig:
    return SmtpChannelConfig(
        enabled=enabled,
        host="smtp.example.test",
        from_address="from@example.test",
    )


# --- planning and backoff ---


def test_plan_delivery_filters_enabled_configured_channels() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()

    async def run() -> None:
        now = _NOW
        webhook = await store.save_channel(owner, "webhook", _webhook_config(), now)
        mqtt_disabled = await store.save_channel(
            owner, "mqtt", _mqtt_config(enabled=False), now
        )
        smtp_unconfigured = await store.save_channel(
            owner,
            "smtp",
            SmtpChannelConfig(enabled=True, host="", from_address=None),
            now,
        )
        routing = NotificationRouting(
            direct={"HIGH": ("webhook", "mqtt")},
            fallback={"HIGH": ("smtp",)},
        )
        plan = plan_delivery(
            "HIGH",
            NotificationPolicy(),
            routing,
            [webhook, mqtt_disabled, smtp_unconfigured],
            now,
        )
        assert plan.direct == ("webhook",)
        assert plan.fallback == ()
        assert plan.push_allowed is True
        assert plan.suppressed_by_quiet_hours is False

    asyncio.run(run())


def test_plan_delivery_respects_quiet_hours_and_low_severity() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()

    async def run() -> None:
        now = _NOW
        webhook = await store.save_channel(owner, "webhook", _webhook_config(), now)
        routing = NotificationRouting(
            direct={"NORMAL": ("webhook",), "LOW": ("webhook",)},
            fallback={},
        )
        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
        )
        suppressed = plan_delivery("NORMAL", policy, routing, [webhook], _QUIET_NOW)
        assert suppressed.suppressed_by_quiet_hours is True
        assert suppressed.direct == ("webhook",)
        assert suppressed.fallback == ()
        assert suppressed.push_allowed is False
        assert suppressed.deferred_until == _QUIET_END

        # CRITICAL is exempt from default quiet hours.
        exempt = plan_delivery("CRITICAL", policy, routing, [webhook], _QUIET_NOW)
        assert exempt.suppressed_by_quiet_hours is False

        low = plan_delivery("LOW", NotificationPolicy(), routing, [webhook], now)
        assert low.push_allowed is False
        assert low.direct == ("webhook",)
        assert low.fallback == ()

    asyncio.run(run())


def test_plan_delivery_uses_service_timezone() -> None:
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )
    routing = NotificationRouting()
    zone = ["Asia/Seoul"]

    def provider() -> str:
        return zone[0]

    moment = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
    suppressed = plan_delivery("NORMAL", policy, routing, [], moment, timezone=provider)
    assert suppressed.suppressed_by_quiet_hours is True
    assert suppressed.push_allowed is False
    assert suppressed.deferred_until == datetime(2026, 12, 23, 22, 0, tzinfo=UTC)

    zone[0] = "America/New_York"

    allowed = plan_delivery("NORMAL", policy, routing, [], moment, timezone=provider)
    assert allowed.suppressed_by_quiet_hours is False
    assert allowed.push_allowed is True
    assert allowed.deferred_until is None


def test_compute_backoff_is_exponential_jittered_and_clamped() -> None:
    assert (
        compute_backoff(
            1, base_delay_seconds=30, max_delay_seconds=900, jitter_ratio=0.0
        )
        == 30.0
    )
    assert (
        compute_backoff(
            2, base_delay_seconds=30, max_delay_seconds=900, jitter_ratio=0.0
        )
        == 60.0
    )
    assert (
        compute_backoff(
            10, base_delay_seconds=30, max_delay_seconds=900, jitter_ratio=0.0
        )
        == 900.0
    )
    assert (
        compute_backoff(
            1,
            base_delay_seconds=30,
            max_delay_seconds=900,
            jitter_ratio=0.2,
            random_fn=lambda: 0.5,
        )
        == 30.0
    )
    assert compute_backoff(
        1,
        base_delay_seconds=30,
        max_delay_seconds=900,
        jitter_ratio=0.2,
        random_fn=lambda: 0.0,
    ) == pytest.approx(24.0)
    assert compute_backoff(
        1,
        base_delay_seconds=30,
        max_delay_seconds=900,
        jitter_ratio=0.2,
        random_fn=lambda: 1.0,
    ) == pytest.approx(36.0)
    assert (
        compute_backoff(
            1,
            base_delay_seconds=2,
            max_delay_seconds=2,
            jitter_ratio=0.5,
            random_fn=lambda: 1.0,
        )
        == 2.0
    )
    assert (
        compute_backoff(
            1,
            base_delay_seconds=1,
            max_delay_seconds=10,
            jitter_ratio=1.0,
            random_fn=lambda: 0.0,
        )
        == 1.0
    )


def test_smtp_destination_ref_hashes_normalized_address() -> None:
    assert smtp_destination_ref(None) == "smtp:allowlist"
    assert smtp_destination_ref("") == "smtp:allowlist"
    digest = hashlib.sha256(b"owner@example.test").hexdigest()
    assert smtp_destination_ref(" Owner@Example.Test ") == f"smtp:{digest}"


# --- orchestrator ---


async def _make_orchestrator(
    store: InMemoryNotificationStore,
    owner,
    clock: _Clock,
    *,
    routing: NotificationRouting | None = None,
    policy: NotificationPolicy | None = None,
    providers=None,
) -> NotificationDeliveryOrchestrator:
    if routing is not None:
        await store.set_routing(owner, routing, clock.now)
    service = NotificationService(store, now=clock, policy=policy)
    return NotificationDeliveryOrchestrator(
        store,
        service=service,
        now=clock,
        providers=providers,
    )


def test_orchestrator_schedules_push_then_direct_or_fallback() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()

    async def run() -> None:
        webhook = await store.save_channel(
            owner, "webhook", _webhook_config(), clock.now
        )
        await store.save_channel(owner, "mqtt", _mqtt_config(), clock.now)
        orchestrator = await _make_orchestrator(
            store,
            owner,
            clock,
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)},
                fallback={"HIGH": ("mqtt",)},
            ),
        )
        notification = await orchestrator.create_and_schedule(
            owner, _notification("HIGH", "incident:1")
        )
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert [(t.channel, t.destination_ref, t.state) for t in tasks] == [
            ("push", "push", "pending")
        ]

        direct_kinds = await orchestrator.schedule_after_push(
            owner, notification.id, push_sent=1
        )
        assert direct_kinds == ["webhook"]
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert [t.channel for t in tasks] == ["push", "webhook"]
        assert tasks[1].destination_ref == f"webhook:{webhook.id}"

        # push_sent == 0 schedules direct + fallback deduplicated.
        fallback_kinds = await orchestrator.schedule_after_push(
            owner, notification.id, push_sent=0
        )
        assert fallback_kinds == ["webhook", "mqtt"]
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert [t.channel for t in tasks] == ["push", "webhook", "mqtt"]

    asyncio.run(run())


def test_orchestrator_push_success_skips_default_fallback() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()

    async def run() -> None:
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        orchestrator = await _make_orchestrator(
            store, owner, clock, routing=NotificationRouting()
        )
        notification = await orchestrator.service.create(
            owner, _notification("HIGH", "incident:2")
        )
        assert (
            await orchestrator.schedule_after_push(owner, notification.id, push_sent=1)
            == []
        )
        assert await store.list_tasks(owner, notification_id=notification.id) == []

        kinds = await orchestrator.schedule_after_push(
            owner, notification.id, push_sent=0
        )
        assert kinds == ["webhook"]

    asyncio.run(run())


def test_orchestrator_smtp_allowlist_produces_hashed_or_allowlist_refs() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()

    async def run() -> None:
        await store.save_channel(owner, "smtp", _smtp_config(), clock.now)
        orchestrator = await _make_orchestrator(
            store,
            owner,
            clock,
            routing=NotificationRouting(direct={"NORMAL": ("smtp",)}, fallback={}),
        )
        first = await orchestrator.service.create(
            owner, _notification("NORMAL", "incident:empty")
        )
        kinds = await orchestrator.schedule_after_push(owner, first.id, push_sent=0)
        assert kinds == ["smtp"]
        tasks = await store.list_tasks(owner, notification_id=first.id)
        assert [t.destination_ref for t in tasks] == ["smtp:allowlist"]

        await store.add_smtp_allowlist(owner, "A@Example.Test", clock.now)
        await store.add_smtp_allowlist(owner, "b@example.test", clock.now)
        second = await orchestrator.service.create(
            owner, _notification("NORMAL", "incident:two")
        )
        assert await orchestrator.schedule_after_push(
            owner, second.id, push_sent=0
        ) == ["smtp"]
        tasks = await store.list_tasks(owner, notification_id=second.id)
        assert [t.destination_ref for t in tasks] == [
            smtp_destination_ref("a@example.test"),
            smtp_destination_ref("b@example.test"),
        ]

    asyncio.run(run())


def test_orchestrator_suppresses_quiet_hours_and_handles_low_severity() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock(_QUIET_NOW)

    async def run() -> None:
        webhook = await store.save_channel(
            owner, "webhook", _webhook_config(), clock.now
        )
        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
        )
        orchestrator = await _make_orchestrator(
            store,
            owner,
            clock,
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",), "LOW": ("webhook",)},
                fallback={},
            ),
            policy=policy,
        )
        quiet = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:quiet")
        )
        quiet_tasks = await store.list_tasks(owner, notification_id=quiet.id)
        assert [(t.channel, t.destination_ref, t.state) for t in quiet_tasks] == [
            ("webhook", f"webhook:{webhook.id}", "pending")
        ]
        assert quiet_tasks[0].next_attempt_at == _QUIET_END
        assert quiet_tasks[0].expires_at == _QUIET_END + timedelta(
            seconds=NotificationRouting().expires_after_seconds
        )
        assert await orchestrator.schedule_after_push(owner, quiet.id, push_sent=0) == [
            "webhook"
        ]
        assert len(await store.list_tasks(owner, notification_id=quiet.id)) == 1

        low = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:low")
        )
        tasks = await store.list_tasks(owner, notification_id=low.id)
        assert [(t.channel, t.destination_ref) for t in tasks] == [
            ("webhook", f"webhook:{webhook.id}")
        ]

    asyncio.run(run())


def test_orchestrator_uses_live_service_timezone_for_quiet_hours() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    moment = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
    clock = _Clock(moment)
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )
    zone = ["Asia/Seoul"]

    def provider() -> str:
        return zone[0]

    service = NotificationService(store, now=clock, policy=policy, timezone=provider)
    orchestrator = NotificationDeliveryOrchestrator(store, service=service, now=clock)

    async def run() -> None:
        await store.save_channel(owner, "webhook", _webhook_config(), moment)
        await store.set_routing(
            owner,
            NotificationRouting(
                direct={"NORMAL": ("webhook",), "LOW": ("webhook",)},
                fallback={},
            ),
            moment,
        )

        suppressed = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:seoul-quiet")
        )
        quiet_end = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)
        suppressed_tasks = await store.list_tasks(owner, notification_id=suppressed.id)
        assert [(t.channel, t.next_attempt_at) for t in suppressed_tasks] == [
            ("webhook", quiet_end)
        ]
        assert await orchestrator.schedule_after_push(
            owner, suppressed.id, push_sent=0
        ) == ["webhook"]
        specs, kinds = await orchestrator.prepare_after_push_specs(
            owner, suppressed, push_sent=0, now=moment
        )
        assert [(spec.channel, spec.next_attempt_at) for spec in specs] == [
            ("webhook", quiet_end)
        ]
        assert kinds == ("webhook",)

        zone[0] = "America/New_York"
        allowed = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:ny-allowed")
        )
        tasks = await store.list_tasks(owner, notification_id=allowed.id)
        assert [(t.channel, t.destination_ref) for t in tasks] == [("push", "push")]
        assert await orchestrator.schedule_after_push(
            owner, allowed.id, push_sent=0
        ) == ["webhook"]
        specs, kinds = await orchestrator.prepare_after_push_specs(
            owner, allowed, push_sent=0, now=moment
        )
        assert [spec.channel for spec in specs] == ["webhook"]
        assert kinds == ("webhook",)

        explicit = NotificationDeliveryOrchestrator(
            store, now=clock, policy=policy, timezone=provider
        )
        zone[0] = "Asia/Seoul"
        explicit_suppressed = await explicit.create_and_schedule(
            owner, _notification("NORMAL", "incident:explicit-quiet")
        )
        explicit_tasks = await store.list_tasks(
            owner, notification_id=explicit_suppressed.id
        )
        assert [(t.channel, t.next_attempt_at) for t in explicit_tasks] == [
            ("webhook", quiet_end)
        ]
        zone[0] = "America/New_York"
        explicit_allowed = await explicit.create_and_schedule(
            owner, _notification("NORMAL", "incident:explicit-allowed")
        )
        explicit_tasks = await store.list_tasks(
            owner, notification_id=explicit_allowed.id
        )
        assert [t.channel for t in explicit_tasks] == ["push"]

    asyncio.run(run())


def test_worker_defers_external_channels_until_quiet_hours_end() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
        )
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=policy,
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:quiet-deferred")
        )
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert [(task.channel, task.state) for task in tasks] == [
            ("webhook", "pending")
        ]
        assert tasks[0].next_attempt_at == _QUIET_END
        assert tasks[0].expires_at == _QUIET_END + timedelta(seconds=60)

        assert (await worker.tick()).claimed == 0
        assert provider.events == []

        clock.now = _QUIET_END - timedelta(seconds=1)
        assert (await worker.tick()).claimed == 0
        assert provider.events == []

        clock.now = _QUIET_END
        result = await worker.tick()
        assert result.claimed == 1
        assert result.sent == 1
        assert len(provider.events) == 1
        after = await store.get_task(tasks[0].id)
        assert after.state == "sent"

    asyncio.run(run())


def test_worker_skips_read_delayed_task() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
        )
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=policy,
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:read-before-due")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        await service.mark_read(owner, notification.id)

        clock.now = _QUIET_END
        result = await worker.tick()
        assert result.claimed == 1
        assert result.skipped == 1
        assert result.failed == 0
        assert provider.events == []
        assert await service.list_deliveries(owner, notification.id) == []
        after = await store.get_task(task.id)
        assert after.state == "failed"
        assert after.last_error_code == "notification_read"
        assert after.lease_owner is None

    asyncio.run(run())


def test_worker_skips_acked_delayed_task() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
        )
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=policy,
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:acked-before-due")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        await service.ack(owner, notification.id)

        clock.now = _QUIET_END
        result = await worker.tick()
        assert result.claimed == 1
        assert result.skipped == 1
        assert result.failed == 0
        assert provider.events == []
        assert await service.list_deliveries(owner, notification.id) == []
        after = await store.get_task(task.id)
        assert after.state == "failed"
        assert after.last_error_code == "notification_acked"
        assert after.lease_owner is None

    asyncio.run(run())


def test_worker_reschedules_extended_quiet_end() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                max_attempts=1,
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:quiet-extended")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END
        assert task.expires_at == _QUIET_END + timedelta(seconds=60)

        extended_end = datetime(2026, 12, 27, 8, 0, tzinfo=UTC)
        service.set_policy(
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(8, 0))
            )
        )
        clock.now = _QUIET_END
        deferred = await worker.tick()
        assert deferred.claimed == 1
        assert deferred.deferred == 1
        assert deferred.failed == 0
        assert provider.events == []
        after_defer = await store.get_task(task.id)
        assert after_defer.state == "pending"
        assert after_defer.lease_owner is None
        assert after_defer.next_attempt_at == extended_end
        assert after_defer.expires_at == extended_end + timedelta(seconds=60)
        assert after_defer.attempt_count == 0
        assert after_defer.last_error_code == "quiet_hours_deferred"

        clock.now = extended_end - timedelta(seconds=1)
        assert (await worker.tick()).claimed == 0
        assert provider.events == []

        clock.now = extended_end
        sent = await worker.tick()
        assert sent.claimed == 1
        assert sent.sent == 1
        assert len(provider.events) == 1
        after_send = await store.get_task(task.id)
        assert after_send.state == "sent"
        assert after_send.attempt_count == 1

    asyncio.run(run())


def test_worker_reschedules_quiet_timezone_change() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        moment = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 09:30 EST / 23:30 KST
        clock = _Clock(moment)
        zone = ["America/New_York"]

        def timezone() -> str:
            return zone[0]

        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                max_attempts=1,
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
            timezone=timezone,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await service.create(
            owner, _notification("NORMAL", "incident:timezone-change")
        )
        assert await orchestrator.schedule_after_push(
            owner, notification.id, push_sent=0
        ) == ["webhook"]
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == moment
        assert task.expires_at == moment + timedelta(seconds=60)

        zone[0] = "Asia/Seoul"
        quiet_end = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)
        deferred = await worker.tick()
        assert deferred.claimed == 1
        assert deferred.deferred == 1
        assert deferred.failed == 0
        assert provider.events == []
        after_defer = await store.get_task(task.id)
        assert after_defer.state == "pending"
        assert after_defer.next_attempt_at == quiet_end
        assert after_defer.expires_at == quiet_end + timedelta(seconds=60)
        assert after_defer.attempt_count == 0
        assert after_defer.last_error_code == "quiet_hours_deferred"

        clock.now = quiet_end
        sent = await worker.tick()
        assert sent.claimed == 1
        assert sent.sent == 1
        assert len(provider.events) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "updated_policy",
    [
        NotificationPolicy(),
        NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0)),
            quiet_exempt=frozenset({"NORMAL"}),
        ),
    ],
    ids=["quiet-disabled", "severity-exempt"],
)
def test_worker_delivers_when_quiet_hours_no_longer_apply(
    updated_policy: NotificationPolicy,
) -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:quiet-cleared")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        service.set_policy(updated_policy)
        clock.now = _QUIET_END
        result = await worker.tick()
        assert result.claimed == 1
        assert result.sent == 1
        assert result.deferred == 0
        assert len(provider.events) == 1
        after = await store.get_task(task.id)
        assert after.state == "sent"

    asyncio.run(run())


def test_test_channel_unconfigured_raises() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()
    orchestrator = NotificationDeliveryOrchestrator(store, now=clock)

    async def run() -> None:
        with pytest.raises(NotificationChannelNotConfigured):
            await orchestrator.test_channel(owner, "webhook")

    asyncio.run(run())


def test_test_channel_records_delivery_and_audit_on_success() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()
    provider = MockNotificationProvider(
        "webhook",
        default=DeliveryResult(outcome="sent", provider_id="mock", recipient_count=1),
    )

    async def run() -> None:
        record = await store.save_channel(
            owner,
            "webhook",
            WebhookChannelConfig(
                enabled=True,
                url="https://hooks.example.test/notify",
                include_summary=True,
            ),
            clock.now,
        )
        orchestrator = await _make_orchestrator(
            store, owner, clock, providers={"webhook": provider}
        )
        result = await orchestrator.test_channel(owner, "webhook")
        assert result.outcome == "sent"
        assert result.channel == "webhook"
        assert result.notification.type == "notification.channel_test"
        assert len(provider.events) == 1
        assert provider.events[0].summary == "테스트 알림입니다."
        assert provider.events[0].recipient is None

        deliveries = await store.list_deliveries(owner, result.notification.id)
        assert len(deliveries) == 1
        delivery = deliveries[0]
        assert delivery.channel == "webhook"
        assert delivery.status == "sent"
        assert delivery.destination_ref == f"webhook:{record.id}"
        assert delivery.sent_at is not None

        refreshed = await store.get(owner, result.notification.id)
        assert refreshed.delivered_at is not None
        audit = await store.list_audit(owner)
        assert [entry.event for entry in audit] == [
            "channel.updated",
            "channel.test_sent",
        ]
        test_audit = audit[-1]
        assert test_audit.channel == "webhook"
        assert test_audit.notification_id == result.notification.id
        assert test_audit.detail == "sent"

    asyncio.run(run())


def test_test_channel_smtp_allowlist_fails_closed() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()
    provider = MockNotificationProvider("smtp")

    async def run() -> None:
        await store.save_channel(owner, "smtp", _smtp_config(), clock.now)
        orchestrator = await _make_orchestrator(
            store, owner, clock, providers={"smtp": provider}
        )
        rejected = await orchestrator.test_channel(owner, "smtp")
        assert rejected.outcome == "rejected"
        assert rejected.error_code == "smtp_recipient_not_allowed"
        assert provider.events == []
        deliveries = await store.list_deliveries(owner, rejected.notification.id)
        assert deliveries[0].status == "rejected"
        assert deliveries[0].destination_ref == "smtp:allowlist"

        await store.add_smtp_allowlist(owner, "owner@example.test", clock.now)
        sent = await orchestrator.test_channel(owner, "smtp")
        assert sent.outcome == "sent"
        assert len(provider.events) == 1
        assert provider.events[0].recipient == "owner@example.test"
        deliveries = await store.list_deliveries(owner, sent.notification.id)
        assert deliveries[0].destination_ref == smtp_destination_ref(
            "owner@example.test"
        )
        audit = await store.list_audit(owner)
        test_audits = [entry for entry in audit if entry.event == "channel.test_sent"]
        assert test_audits[0].detail == "rejected:smtp_recipient_not_allowed"
        assert test_audits[-1].detail == "sent"

    asyncio.run(run())


def test_test_channel_maps_provider_timeout_and_errors_without_leaking_text() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = _Clock()
    timeout_provider = MockNotificationProvider(
        "webhook",
        default=DeliveryResult(
            outcome="timeout", error_code="webhook_timeout", provider_id="webhook"
        ),
    )

    class RaisingProvider:
        kind = "mqtt"

        async def send(self, _event):
            raise RuntimeError("Bearer secret-token-123 failed")

    async def run() -> None:
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        await store.save_channel(owner, "mqtt", _mqtt_config(), clock.now)
        orchestrator = await _make_orchestrator(
            store,
            owner,
            clock,
            providers={"webhook": timeout_provider, "mqtt": RaisingProvider()},
        )
        timed_out = await orchestrator.test_channel(owner, "webhook")
        assert timed_out.outcome == "timeout"
        assert timed_out.error_code == "webhook_timeout"
        refreshed = await store.get(owner, timed_out.notification.id)
        assert refreshed.delivered_at is None

        failed = await orchestrator.test_channel(owner, "mqtt")
        assert failed.outcome == "failed"
        assert failed.error_code == "mqtt_failed"
        assert "secret-token-123" not in str(failed.delivery)
        deliveries = await store.list_deliveries(owner, failed.notification.id)
        assert deliveries[0].status == "failed"
        assert deliveries[0].error_redacted == "mqtt_failed"

    asyncio.run(run())


# --- store lease semantics ---


def test_store_lease_epoch_guards_completion() -> None:
    store = InMemoryNotificationStore()
    owner = uuid4()
    now = _NOW

    async def run() -> None:
        spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="webhook",
            destination_ref="webhook:test",
            max_attempts=2,
            next_attempt_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        task, created = await store.enqueue_task(spec, now)
        assert created is True
        again, created_again = await store.enqueue_task(spec, now)
        assert created_again is False
        assert again.id == task.id

        due_ids = await store.list_due_task_ids(now, limit=10)
        assert due_ids == [task.id]
        claimed_task = await store.claim_due_task_by_id(
            due_ids[0], now, lease_owner="w1", lease_seconds=10
        )
        assert claimed_task is not None
        assert claimed_task.lease_epoch == 1
        assert claimed_task.attempt_count == 1

        with pytest.raises(NotificationLeaseLost):
            await store.complete_task(
                task.id,
                lease_owner="w2",
                lease_epoch=1,
                state="sent",
                now=now,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.complete_task(
                task.id,
                lease_owner="w1",
                lease_epoch=2,
                state="sent",
                now=now,
            )
        completed = await store.complete_task(
            task.id,
            lease_owner="w1",
            lease_epoch=1,
            state="sent",
            now=now,
            sent_at=now,
        )
        assert completed.state == "sent"
        assert completed.lease_owner is None
        assert completed.sent_at == now

    asyncio.run(run())


def test_store_list_and_claim_due_task_by_id() -> None:
    store = InMemoryNotificationStore()
    owner = uuid4()
    now = _NOW

    async def run() -> None:
        due_spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="webhook",
            destination_ref="webhook:due",
            max_attempts=2,
            next_attempt_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        later_spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="mqtt",
            destination_ref="mqtt:later",
            max_attempts=2,
            next_attempt_at=now + timedelta(seconds=30),
            expires_at=now + timedelta(seconds=60),
        )
        expired_spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="smtp",
            destination_ref="smtp:allowlist",
            max_attempts=2,
            next_attempt_at=now,
            expires_at=now,
        )
        due_task, _ = await store.enqueue_task(due_spec, now)
        later_task, _ = await store.enqueue_task(later_spec, now)
        expired_task, _ = await store.enqueue_task(expired_spec, now)

        assert await store.list_due_task_ids(now) == [due_task.id]
        assert await store.list_due_task_ids(now, limit=0) == []
        assert await store.list_due_task_ids(now, limit=1) == [due_task.id]

        assert (
            await store.claim_due_task_by_id(
                uuid4(), now, lease_owner="w1", lease_seconds=10
            )
            is None
        )
        assert (
            await store.claim_due_task_by_id(
                later_task.id, now, lease_owner="w1", lease_seconds=10
            )
            is None
        )
        assert (
            await store.claim_due_task_by_id(
                expired_task.id, now, lease_owner="w1", lease_seconds=10
            )
            is None
        )

        claimed = await store.claim_due_task_by_id(
            due_task.id, now, lease_owner="w1", lease_seconds=10
        )
        assert claimed is not None
        assert claimed.state == "leased"
        assert claimed.lease_owner == "w1"
        assert claimed.lease_epoch == 1
        assert claimed.attempt_count == 1
        assert claimed.lease_until == now + timedelta(seconds=10)

        # A second worker racing for the same task gets nothing.
        assert (
            await store.claim_due_task_by_id(
                due_task.id, now, lease_owner="w2", lease_seconds=10
            )
            is None
        )
        assert await store.list_due_task_ids(now) == []
        assert await store.list_due_task_ids(now + timedelta(seconds=30)) == [
            later_task.id
        ]

    asyncio.run(run())


def test_store_renew_task_lease_fences_owner_epoch_and_missing_task() -> None:
    store = InMemoryNotificationStore()
    owner = uuid4()
    now = _NOW

    async def run() -> None:
        spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="webhook",
            destination_ref="webhook:renew",
            max_attempts=2,
            next_attempt_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        task, _ = await store.enqueue_task(spec, now)
        claimed = await store.claim_due_task_by_id(
            task.id, now, lease_owner="w1", lease_seconds=10
        )
        assert claimed is not None

        renew_at = now + timedelta(seconds=5)
        renewed = await store.renew_task_lease(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            lease_seconds=30,
            now=renew_at,
        )
        assert renewed.lease_owner == "w1"
        assert renewed.lease_epoch == claimed.lease_epoch
        assert renewed.lease_until == renew_at + timedelta(seconds=30)
        assert renewed.updated_at == renew_at

        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w2",
                lease_epoch=claimed.lease_epoch,
                lease_seconds=30,
                now=renew_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch + 1,
                lease_seconds=30,
                now=renew_at,
            )
        with pytest.raises(NotificationMissing):
            await store.renew_task_lease(
                uuid4(),
                lease_owner="w1",
                lease_epoch=1,
                lease_seconds=30,
                now=renew_at,
            )

        await store.complete_task(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            state="sent",
            now=renew_at,
            sent_at=renew_at,
        )
        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                lease_seconds=30,
                now=renew_at,
            )

    asyncio.run(run())


def test_store_defer_task_fences_lease_and_restores_attempts() -> None:
    store = InMemoryNotificationStore()
    owner = uuid4()
    now = _NOW

    async def run() -> None:
        spec = DeliveryTaskSpec(
            notification_id=uuid4(),
            owner_id=owner,
            channel="webhook",
            destination_ref="webhook:defer",
            max_attempts=2,
            next_attempt_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        task, _ = await store.enqueue_task(spec, now)
        claimed = await store.claim_due_task_by_id(
            task.id, now, lease_owner="w1", lease_seconds=10
        )
        assert claimed is not None
        assert claimed.attempt_count == 1

        deferred_at = now + timedelta(seconds=5)
        new_due = now + timedelta(minutes=10)
        new_expiry = new_due + timedelta(seconds=60)

        with pytest.raises(NotificationMissing):
            await store.defer_task(
                uuid4(),
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w2",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch + 1,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )

        deferred = await store.defer_task(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            next_attempt_at=new_due,
            expires_at=new_expiry,
            now=deferred_at,
            error_code="quiet_hours_deferred",
        )
        assert deferred.state == "pending"
        assert deferred.lease_owner is None
        assert deferred.lease_until is None
        assert deferred.next_attempt_at == new_due
        assert deferred.expires_at == new_expiry
        assert deferred.last_error_code == "quiet_hours_deferred"
        assert deferred.updated_at == deferred_at
        assert deferred.attempt_count == 0

        # A pending task can no longer be deferred with the old lease.
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )
        assert await store.list_due_task_ids(now) == []
        assert await store.list_due_task_ids(new_due) == [task.id]

    asyncio.run(run())


# --- NotifyWorker ---


async def _worker_setup(
    *,
    routing: NotificationRouting | None = None,
    policy: NotificationPolicy | None = None,
    timezone: TimezoneSource = None,
    push=None,
    providers=None,
    clock: _Clock | None = None,
    random_fn=None,
    lease_seconds: float | None = None,
):
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = clock or _Clock()
    if routing is not None:
        await store.set_routing(owner, routing, clock.now)
    service = NotificationService(store, now=clock, policy=policy, timezone=timezone)
    orchestrator = NotificationDeliveryOrchestrator(
        store,
        service=service,
        now=clock,
        providers=providers,
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        now=clock,
        worker_id="worker-1",
        push_dispatcher=push,
        random_fn=random_fn,
        lease_seconds=lease_seconds,
    )
    return owner, store, clock, service, orchestrator, worker


def test_worker_claims_one_task_at_a_time_with_fresh_leases() -> None:
    async def run() -> None:
        store = InMemoryNotificationStore()
        owner = uuid4()
        clock = _Clock()
        await store.set_routing(
            owner,
            NotificationRouting(
                direct={"LOW": ("webhook",)},
                fallback={},
                timeout_seconds=10,
                expires_after_seconds=600,
            ),
            clock.now,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)

        recovered_during_send: list[object] = []

        class _SlowProvider:
            kind: ChannelKind = "webhook"

            def __init__(self) -> None:
                self.events: list[object] = []

            async def send(self, envelope):
                self.events.append(envelope)
                clock.advance(15)
                recovered_during_send.extend(
                    await store.recover_expired_leases(clock.now)
                )
                return DeliveryResult(
                    outcome="sent", provider_id="mock", recipient_count=1
                )

        provider = _SlowProvider()
        provider_map = cast(
            dict[ChannelKind, NotificationProvider], {"webhook": provider}
        )
        service = NotificationService(store, now=clock)
        orchestrator = NotificationDeliveryOrchestrator(
            store, service=service, now=clock, providers=provider_map
        )
        worker = NotifyWorker(
            store,
            orchestrator=orchestrator,
            service=service,
            now=clock,
            worker_id="worker-1",
            lease_seconds=5,
        )
        notifications = []
        for index in range(3):
            notifications.append(
                await orchestrator.create_and_schedule(
                    owner, _notification("LOW", f"incident:slow-{index}")
                )
            )

        result = await worker.tick()
        assert result.claimed == 3
        assert result.sent == 3
        assert result.lease_lost == 0
        assert recovered_during_send == []
        assert len(provider.events) == 3
        for notification in notifications:
            tasks = await store.list_tasks(owner, notification_id=notification.id)
            assert [task.state for task in tasks] == ["sent"]

    asyncio.run(run())


def test_worker_push_failure_enqueues_fallback_and_delivers_channels() -> None:
    async def run() -> None:
        push = _FakePush(PushOutcome(sent=0, failed=1, deactivated=0))
        webhook_provider = MockNotificationProvider("webhook")
        mqtt_provider = MockNotificationProvider("mqtt")
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)},
                fallback={"HIGH": ("mqtt",)},
                max_attempts=2,
                base_delay_seconds=1,
                max_delay_seconds=10,
                jitter_ratio=0.0,
            ),
            push=push,
            providers={"webhook": webhook_provider, "mqtt": mqtt_provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        await store.save_channel(owner, "mqtt", _mqtt_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("HIGH", "incident:push-fail")
        )

        first = await worker.tick()
        assert first.claimed == 1
        assert first.failed == 1
        assert first.fallback_enqueued == 2
        assert len(push.calls) == 1
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        by_channel = {task.channel: task for task in tasks}
        assert by_channel["push"].state == "failed"
        assert by_channel["push"].last_error_code == "push_not_sent"
        assert by_channel["webhook"].state == "pending"
        assert by_channel["mqtt"].state == "pending"
        deliveries = await service.list_deliveries(owner, notification.id)
        assert [(d.channel, d.status) for d in deliveries] == [("push", "failed")]

        second = await worker.tick()
        assert second.claimed == 2
        assert second.sent == 2
        deliveries = await service.list_deliveries(owner, notification.id)
        statuses = {(d.channel, d.status) for d in deliveries}
        assert ("webhook", "sent") in statuses
        assert ("mqtt", "sent") in statuses
        refreshed = await service.get(owner, notification.id)
        assert refreshed.delivered_at is not None
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert all(task.state == "sent" for task in tasks if task.channel != "push")
        assert await store.get_heartbeat("worker-1") is not None

    asyncio.run(run())


def test_worker_push_success_schedules_direct_only_not_fallback() -> None:
    async def run() -> None:
        push = _FakePush(PushOutcome(sent=1, failed=0, deactivated=0))
        webhook_provider = MockNotificationProvider("webhook")
        mqtt_provider = MockNotificationProvider("mqtt")
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)},
                fallback={"HIGH": ("mqtt",)},
            ),
            push=push,
            providers={"webhook": webhook_provider, "mqtt": mqtt_provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        await store.save_channel(owner, "mqtt", _mqtt_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("HIGH", "incident:push-ok")
        )

        first = await worker.tick()
        assert first.claimed == 1
        assert first.sent == 1
        assert first.fallback_enqueued == 1
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert {task.channel: task.state for task in tasks} == {
            "push": "sent",
            "webhook": "pending",
        }

        second = await worker.tick()
        assert second.sent == 1
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert {task.channel: task.state for task in tasks} == {
            "push": "sent",
            "webhook": "sent",
        }
        assert mqtt_provider.events == []

    asyncio.run(run())


def test_worker_retries_transient_failure_with_backoff_then_succeeds() -> None:
    async def run() -> None:
        webhook_provider = MockNotificationProvider(
            "webhook",
            results=[
                DeliveryResult(
                    outcome="failed",
                    error_code="webhook_http_500",
                    provider_id="mock",
                ),
                DeliveryResult(outcome="sent", provider_id="mock", recipient_count=1),
            ],
        )
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"LOW": ("webhook",)},
                fallback={},
                max_attempts=2,
                base_delay_seconds=5,
                max_delay_seconds=60,
                jitter_ratio=0.0,
            ),
            providers={"webhook": webhook_provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:retry")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]

        first = await worker.tick()
        assert first.claimed == 1
        assert first.retried == 1
        after_first = await store.get_task(task.id)
        assert after_first.state == "retry_wait"
        assert after_first.attempt_count == 1
        assert after_first.last_error_code == "webhook_http_500"
        assert after_first.next_attempt_at == clock.now + timedelta(seconds=5)

        immediate = await worker.tick()
        assert immediate.claimed == 0
        assert len(webhook_provider.events) == 1

        clock.advance(5)
        second = await worker.tick()
        assert second.claimed == 1
        assert second.sent == 1
        after_second = await store.get_task(task.id)
        assert after_second.state == "sent"
        assert after_second.attempt_count == 2
        assert after_second.sent_at == clock.now

        deliveries = await service.list_deliveries(owner, notification.id)
        assert [(d.status, d.attempt) for d in deliveries] == [
            ("failed", 1),
            ("sent", 2),
        ]
        assert deliveries[0].retry_at == after_first.next_attempt_at
        refreshed = await service.get(owner, notification.id)
        assert refreshed.delivered_at is not None

    asyncio.run(run())


def test_worker_rejected_and_unknown_outcomes_are_terminal() -> None:
    async def run() -> None:
        rejected_provider = MockNotificationProvider(
            "webhook",
            default=DeliveryResult(outcome="rejected", error_code="webhook_http_400"),
        )
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"LOW": ("webhook",)},
                fallback={},
                max_attempts=3,
            ),
            providers={"webhook": rejected_provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:rejected")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        result = await worker.tick()
        assert result.failed == 1
        assert result.retried == 0
        after = await store.get_task(task.id)
        assert after.state == "failed"
        assert after.last_error_code == "webhook_http_400"
        assert after.attempt_count == 1

        unknown_provider = MockNotificationProvider(
            "mqtt",
            default=DeliveryResult(
                outcome="unknown", error_code="mqtt_outcome_unknown"
            ),
        )
        owner2, store2, clock2, _service2, orchestrator2, worker2 = await _worker_setup(
            routing=NotificationRouting(
                direct={"LOW": ("mqtt",)}, fallback={}, max_attempts=3
            ),
            providers={"mqtt": unknown_provider},
        )
        await store2.save_channel(owner2, "mqtt", _mqtt_config(), clock2.now)
        notification2 = await orchestrator2.create_and_schedule(
            owner2, _notification("LOW", "incident:unknown")
        )
        task2 = (await store2.list_tasks(owner2, notification_id=notification2.id))[0]
        result2 = await worker2.tick()
        assert result2.unknown == 1
        after2 = await store2.get_task(task2.id)
        assert after2.state == "unknown"
        assert after2.last_error_code == "mqtt_outcome_unknown"
        assert (await worker2.tick()).claimed == 0

    asyncio.run(run())


def test_worker_recovers_expired_leases_as_unknown_without_resend() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(direct={"LOW": ("webhook",)}, fallback={}),
            providers={"webhook": provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:lease")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        due_ids = await store.list_due_task_ids(clock.now, limit=10)
        assert due_ids == [task.id]
        claimed = await store.claim_due_task_by_id(
            due_ids[0], clock.now, lease_owner="dead-worker", lease_seconds=10
        )
        assert claimed is not None
        clock.advance(11)
        result = await worker.tick()
        assert result.recovered_leases == 1
        assert result.claimed == 0
        after = await store.get_task(task.id)
        assert after.state == "unknown"
        assert after.last_error_code == "lease_expired"
        assert provider.events == []

    asyncio.run(run())


def test_worker_expires_overdue_tasks_without_sending() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"LOW": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            providers={"webhook": provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:expired")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        clock.advance(61)
        result = await worker.tick()
        assert result.expired == 1
        assert result.claimed == 0
        after = await store.get_task(task.id)
        assert after.state == "failed"
        assert after.last_error_code == "delivery_expired"
        assert provider.events == []

    asyncio.run(run())


def test_worker_smtp_resolves_allowlist_hash_and_fails_closed() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("smtp")
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(direct={"LOW": ("smtp",)}, fallback={}),
            providers={"smtp": provider},
        )
        await store.save_channel(owner, "smtp", _smtp_config(), clock.now)
        await store.add_smtp_allowlist(owner, "owner@example.test", clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:smtp-ok")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.destination_ref == smtp_destination_ref("owner@example.test")
        result = await worker.tick()
        assert result.sent == 1
        assert len(provider.events) == 1
        assert provider.events[0].recipient == "owner@example.test"

        # Allowlist removed -> empty allowlist task fails closed.
        await store.remove_smtp_allowlist(owner, "owner@example.test")
        empty = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:smtp-empty")
        )
        empty_task = (await store.list_tasks(owner, notification_id=empty.id))[0]
        assert empty_task.destination_ref == "smtp:allowlist"
        result2 = await worker.tick()
        assert result2.failed == 1
        after_empty = await store.get_task(empty_task.id)
        assert after_empty.state == "failed"
        assert after_empty.last_error_code == "smtp_recipient_not_allowed"
        assert len(provider.events) == 1
        deliveries = await service.list_deliveries(owner, empty.id)
        assert deliveries[0].status == "rejected"

        # Allowlist changed after scheduling -> hash no longer matches.
        await store.add_smtp_allowlist(owner, "first@example.test", clock.now)
        changed = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:smtp-changed")
        )
        changed_task = (await store.list_tasks(owner, notification_id=changed.id))[0]
        await store.remove_smtp_allowlist(owner, "first@example.test")
        await store.add_smtp_allowlist(owner, "second@example.test", clock.now)
        result3 = await worker.tick()
        assert result3.failed == 1
        after_changed = await store.get_task(changed_task.id)
        assert after_changed.state == "failed"
        assert after_changed.last_error_code == "smtp_recipient_not_allowed"
        assert len(provider.events) == 1

    asyncio.run(run())


def test_worker_channel_disabled_after_scheduling_fails_closed() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(direct={"LOW": ("webhook",)}, fallback={}),
            providers={"webhook": provider},
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("LOW", "incident:disabled")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        await store.save_channel(
            owner, "webhook", _webhook_config(enabled=False), clock.now
        )
        result = await worker.tick()
        assert result.failed == 1
        after = await store.get_task(task.id)
        assert after.state == "failed"
        assert after.last_error_code == "channel_disabled"
        assert provider.events == []

    asyncio.run(run())


@pytest.mark.parametrize(
    ("action", "expected_code"),
    [
        ("read", "notification_read"),
        ("ack", "notification_acked"),
    ],
)
def test_worker_push_skips_read_or_acked_notification_before_sending(
    action: str, expected_code: str
) -> None:
    async def run() -> None:
        push = _FakePush(PushOutcome(sent=1, failed=0, deactivated=0))
        owner, store, _clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)},
                fallback={"HIGH": ("mqtt",)},
                max_attempts=2,
            ),
            push=push,
        )
        notification = await orchestrator.create_and_schedule(
            owner, _notification("HIGH", f"incident:push-{action}")
        )
        if action == "read":
            await service.mark_read(owner, notification.id)
        else:
            await service.ack(owner, notification.id)

        result = await worker.tick()
        assert result.claimed == 1
        assert result.skipped == 1
        assert result.sent == 0
        assert result.failed == 0
        assert push.calls == []
        assert await service.list_deliveries(owner, notification.id) == []
        tasks = await store.list_tasks(owner, notification_id=notification.id)
        assert len(tasks) == 1
        assert tasks[0].state == "failed"
        assert tasks[0].last_error_code == expected_code
        assert tasks[0].lease_owner is None

    asyncio.run(run())


def test_worker_push_defers_while_quiet_hours_apply_before_sending() -> None:
    async def run() -> None:
        push = _FakePush(PushOutcome(sent=1, failed=0, deactivated=0))
        clock = _Clock(_NOW)
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                max_attempts=2,
                expires_after_seconds=86400,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            push=push,
            clock=clock,
        )
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:push-quiet")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.channel == "push"

        clock.now = _QUIET_NOW
        result = await worker.tick()
        assert result.claimed == 1
        assert result.deferred == 1
        assert result.sent == 0
        assert result.failed == 0
        assert push.calls == []
        after = await store.get_task(task.id)
        assert after.state == "pending"
        assert after.next_attempt_at == _QUIET_END
        assert after.last_error_code == "quiet_hours_deferred"
        assert after.attempt_count == 0
        assert after.lease_owner is None

    asyncio.run(run())


def test_worker_retries_transient_push_failure_with_backoff() -> None:
    async def run() -> None:
        push = _FakePush(PushOutcome(sent=0, failed=1, deactivated=0, transient=1))
        webhook_provider = MockNotificationProvider("webhook")
        owner, store, clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)},
                fallback={"HIGH": ("mqtt",)},
                max_attempts=2,
                base_delay_seconds=5,
                max_delay_seconds=60,
                jitter_ratio=0.0,
            ),
            push=push,
            providers={"webhook": webhook_provider},
        )
        notification = await orchestrator.create_and_schedule(
            owner, _notification("HIGH", "incident:push-transient")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]

        first = await worker.tick()
        assert first.claimed == 1
        assert first.retried == 1
        assert first.failed == 0
        assert first.fallback_enqueued == 0
        after_first = await store.get_task(task.id)
        assert after_first.state == "retry_wait"
        assert after_first.last_error_code == "dns_resolution_failed"
        assert after_first.next_attempt_at == clock.now + timedelta(seconds=5)
        assert [
            t.channel
            for t in await store.list_tasks(owner, notification_id=notification.id)
        ] == ["push"]

        push.outcome = PushOutcome(sent=1, failed=0, deactivated=0)
        clock.advance(5)
        second = await worker.tick()
        assert second.claimed == 1
        assert second.sent == 1
        after_second = await store.get_task(task.id)
        assert after_second.state == "sent"

    asyncio.run(run())


def test_worker_delivers_quiet_deferred_task_early_when_policy_cleared() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:early-clear")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        service.set_policy(NotificationPolicy())
        result = await worker.tick()
        assert result.claimed == 1
        assert result.sent == 1
        assert result.deferred == 0
        assert len(provider.events) == 1
        assert (await store.get_task(task.id)).state == "sent"

    asyncio.run(run())


def test_worker_delivers_quiet_deferred_task_early_when_timezone_exits_quiet() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        moment = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
        clock = _Clock(moment)
        zone = ["Asia/Seoul"]

        def timezone() -> str:
            return zone[0]

        owner, store, _clock, _service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
            timezone=timezone,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:early-tz")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == datetime(2026, 12, 23, 22, 0, tzinfo=UTC)

        zone[0] = "America/New_York"
        result = await worker.tick()
        assert result.claimed == 1
        assert result.sent == 1
        assert result.deferred == 0
        assert len(provider.events) == 1
        assert (await store.get_task(task.id)).state == "sent"

    asyncio.run(run())


def test_new_worker_wakes_deferred_task_after_policy_cleared() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        owner, store, clock, service, orchestrator, _worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:early-restart")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        service.set_policy(NotificationPolicy())
        restarted = NotifyWorker(
            store,
            orchestrator=orchestrator,
            service=service,
            now=clock,
            worker_id="worker-restarted",
        )
        result = await restarted.tick()
        assert result.claimed == 1
        assert result.sent == 1
        assert len(provider.events) == 1
        assert (await store.get_task(task.id)).state == "sent"

    asyncio.run(run())


def test_worker_reschedules_quiet_deferred_task_early_when_window_shortened() -> None:
    async def run() -> None:
        provider = MockNotificationProvider("webhook")
        clock = _Clock(_QUIET_NOW)
        owner, store, clock, service, orchestrator, worker = await _worker_setup(
            routing=NotificationRouting(
                direct={"NORMAL": ("webhook",)},
                fallback={},
                expires_after_seconds=60,
            ),
            policy=NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
            providers={"webhook": provider},
            clock=clock,
        )
        await store.save_channel(owner, "webhook", _webhook_config(), clock.now)
        notification = await orchestrator.create_and_schedule(
            owner, _notification("NORMAL", "incident:early-shorten")
        )
        task = (await store.list_tasks(owner, notification_id=notification.id))[0]
        assert task.next_attempt_at == _QUIET_END

        shortened_end = datetime(2026, 12, 26, 23, 30, tzinfo=UTC)
        service.set_policy(
            NotificationPolicy(
                quiet_hours=QuietHours(
                    enabled=True, start=time(22, 0), end=time(23, 30)
                )
            )
        )
        result = await worker.tick()
        assert result.claimed == 1
        assert result.deferred == 1
        assert result.sent == 0
        assert provider.events == []
        after = await store.get_task(task.id)
        assert after.state == "pending"
        assert after.next_attempt_at == shortened_end
        assert after.last_error_code == "quiet_hours_deferred"

    asyncio.run(run())


def test_store_list_due_task_ids_matches_enqueue_order_for_tied_times() -> None:
    store = InMemoryNotificationStore()
    owner = uuid4()
    now = _NOW

    async def run() -> None:
        specs = [
            DeliveryTaskSpec(
                notification_id=uuid4(),
                owner_id=owner,
                channel="webhook",
                destination_ref=f"webhook:{index}",
                max_attempts=2,
                next_attempt_at=now,
                expires_at=now + timedelta(seconds=60),
            )
            for index in range(8)
        ]
        tasks = [(await store.enqueue_task(spec, now))[0] for spec in specs]
        assert await store.list_due_task_ids(now) == [task.id for task in tasks]

    asyncio.run(run())


def test_worker_module_has_no_llm_agent_or_tool_imports() -> None:
    worker_path = (
        Path(__file__).resolve().parents[1]
        / "packages"
        / "notifications"
        / "src"
        / "pda_notifications"
        / "worker.py"
    )
    source = worker_path.read_text(encoding="utf-8")
    for forbidden in (
        "pda_agent_runtime",
        "pda_agents",
        "pda_providers",
        "pda_mcp",
        "pda_security",
    ):
        assert forbidden not in source
