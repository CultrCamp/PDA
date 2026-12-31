"""Notification pipeline structured logging (LOG-39, spec §16)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import pytest

from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import (
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_notifications.channels.base import DeliveryResult
from pda_notifications.channels.config import (
    DeliveryTaskSpec,
    NotificationRouting,
    SmtpChannelConfig,
    WebhookChannelConfig,
)
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.model import NotificationCreate, PushSubscriptionInput
from pda_notifications.policy import NotificationPolicy, QuietHours, Severity
from pda_notifications.service import NotificationService, build_push_payload
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.worker import NotifyWorker

_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
_QUIET_NOW = datetime(2026, 12, 26, 23, 0, tzinfo=UTC)
_QUIET_END = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)
_ENDPOINT = "https://push.example.invalid/sub/SECRET"


class _Clock:
    def __init__(self, start: datetime = _NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


@pytest.fixture
def capture() -> Iterator[tuple[MemoryCaptureSink, io.StringIO]]:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    yield sink, stream


def _notification(
    severity: Severity = "HIGH",
    *,
    key: str = "incident:log-526",
    summary: str = "서버 상태 이상",
    deep_link: str = "/app/inbox",
    source_ref: str = "incident:log-526",
) -> NotificationCreate:
    return NotificationCreate(
        severity=severity,
        type="incident.opened",
        source_ref=source_ref,
        summary=summary,
        dedup_key=key,
        deep_link=deep_link,
    )


def _assert_trace(event, trace_id: str, job_id: str) -> None:
    assert event.trace is not None
    assert event.trace.get("trace_id") == trace_id
    assert event.trace.get("job_id") == job_id


def test_notification_pipeline_events_carry_trace_and_job_context(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    trace_id = "trace-log-526"
    job_id = "job-log-526"
    owner = uuid4()
    clock = _Clock()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=clock)
    orchestrator = NotificationDeliveryOrchestrator(
        store, service=service, now=clock
    )

    async def run():
        with isolated_trace_context(make_trace(trace_id=trace_id, job_id=job_id)):
            data = _notification("HIGH")
            first = await service.create(owner, data)
            second = await service.create(owner, data)
            assert second.id == first.id

            await store.save_channel(
                owner,
                "webhook",
                WebhookChannelConfig(
                    enabled=True, url="https://hooks.example.test/notify"
                ),
                clock.now,
            )
            await store.set_routing(
                owner,
                NotificationRouting(
                    direct={"HIGH": ("webhook",)},
                    fallback={"HIGH": ("mqtt",)},
                ),
                clock.now,
            )
            await orchestrator.schedule(owner, first.id)

            await service.mark_read(owner, first.id)
            await service.ack(owner, first.id)

            subscription = await service.subscribe(
                owner,
                PushSubscriptionInput(
                    device_id="device-1",
                    endpoint=_ENDPOINT,
                    p256dh="p256dh-key",
                    auth="auth-secret",
                ),
            )
            await service.record_subscription_failure(
                owner, subscription.id, status_code=410
            )
            return first, subscription

    first, subscription = asyncio.run(run())

    events = sink.events
    assert events
    for event in events:
        assert event.component == "notification"
        _assert_trace(event, trace_id, job_id)

    evaluated = sink.find(event="notification.dedup.evaluated")
    assert [event.fields["created"] for event in evaluated] == [True, False]
    assert [event.fields["duplicate"] for event in evaluated] == [False, True]

    suppressed = sink.find(event="notification.dedup.suppressed")
    assert len(suppressed) == 1
    assert suppressed[0].outcome == "skipped"
    assert suppressed[0].reason == "duplicate"
    assert suppressed[0].fields["notification_id"] == str(first.id)

    selected = sink.find(event="notification.channel.selected")
    assert len(selected) == 1
    assert selected[0].outcome == "ok"
    assert selected[0].fields["severity"] == "HIGH"
    assert selected[0].fields["direct"] == ["webhook"]
    assert selected[0].fields["fallback"] == []
    assert selected[0].fields["push_allowed"] is True
    assert selected[0].fields["suppressed_by_quiet_hours"] is False

    acks = sink.find(event="notification.ack.recorded")
    assert [event.fields["action"] for event in acks] == ["read", "ack"]
    assert [event.fields["status"] for event in acks] == ["read", "acked"]
    assert all(event.outcome == "ok" for event in acks)

    disabled = sink.find(event="notification.subscription.disabled")
    assert len(disabled) == 1
    assert disabled[0].reason == "gone"
    assert disabled[0].fields["subscription_id"] == str(subscription.id)
    assert disabled[0].fields["status_code"] == 410
    assert disabled[0].fields["disabled"] is True


def test_dnd_suppression_event_carries_trace_and_job(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    trace_id = "trace-log-526-dnd"
    job_id = "job-log-526-dnd"
    owner = uuid4()
    clock = _Clock(_QUIET_NOW)
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=clock, policy=policy)
    orchestrator = NotificationDeliveryOrchestrator(
        store, service=service, now=clock, policy=policy
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        now=clock,
        worker_id="worker-dnd",
    )

    async def run():
        with isolated_trace_context(make_trace(trace_id=trace_id, job_id=job_id)):
            notification = await orchestrator.create_and_schedule(
                owner, _notification("NORMAL", key="incident:quiet-526")
            )
            await store.enqueue_task(
                DeliveryTaskSpec(
                    notification_id=notification.id,
                    owner_id=owner,
                    channel="push",
                    destination_ref="push",
                    max_attempts=2,
                    next_attempt_at=clock.now,
                    expires_at=clock.now + timedelta(seconds=600),
                ),
                clock.now,
            )
            result = await worker.tick()
            assert result.deferred == 1
            assert result.claimed == 1
            return notification

    notification = asyncio.run(run())

    events = sink.find(event="notification.dnd.suppressed")
    assert len(events) >= 2
    for event in sink.events:
        assert event.component == "notification"
        _assert_trace(event, trace_id, job_id)
    for event in events:
        assert event.outcome == "skipped"
        assert event.reason == "quiet_hours"
        assert event.fields["severity"] == "NORMAL"
        assert event.fields["reason"] == "quiet_hours"
    assert any(
        event.fields.get("notification_id") == str(notification.id)
        for event in events
    )
    assert any(event.fields.get("channel") == "push" for event in events)

    selected = sink.find(event="notification.channel.selected")
    assert selected
    assert selected[0].fields["suppressed_by_quiet_hours"] is True
    assert selected[0].fields["push_allowed"] is False
    assert selected[0].reason == "quiet_hours"


def test_delivery_result_distinguishes_new_dispatch_from_retry(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    trace_id = "trace-log-526-delivery"
    job_id = "job-log-526-delivery"
    owner = uuid4()
    clock = _Clock()
    provider = MockNotificationProvider(
        "webhook",
        results=[
            DeliveryResult(
                outcome="failed",
                error_code="webhook_http_500",
                provider_id="mock",
            ),
            DeliveryResult(
                outcome="sent", provider_id="mock", recipient_count=1
            ),
        ],
    )
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=clock)
    orchestrator = NotificationDeliveryOrchestrator(
        store, service=service, now=clock, providers={"webhook": provider}
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        now=clock,
        worker_id="worker-delivery",
    )

    async def run() -> None:
        with isolated_trace_context(make_trace(trace_id=trace_id, job_id=job_id)):
            await store.save_channel(
                owner,
                "webhook",
                WebhookChannelConfig(
                    enabled=True, url="https://hooks.example.test/notify"
                ),
                clock.now,
            )
            await store.set_routing(
                owner,
                NotificationRouting(
                    direct={"LOW": ("webhook",)},
                    fallback={},
                    max_attempts=2,
                    base_delay_seconds=5,
                    max_delay_seconds=60,
                    jitter_ratio=0.0,
                ),
                clock.now,
            )
            notification = await orchestrator.create_and_schedule(
                owner, _notification("LOW", key="incident:retry-526")
            )
            first = await worker.tick()
            assert first.retried == 1
            clock.advance(5)
            second = await worker.tick()
            assert second.sent == 1
            assert notification.id

    asyncio.run(run())

    for event in sink.events:
        assert event.component == "notification"
        _assert_trace(event, trace_id, job_id)

    failed = sink.find(event="notification.delivery.failed")
    assert len(failed) == 1
    assert failed[0].outcome == "failed"
    assert failed[0].reason == "webhook_http_500"
    assert failed[0].fields["channel"] == "webhook"
    assert failed[0].fields["attempt"] == 1
    assert failed[0].fields["is_retry"] is False
    assert failed[0].fields["delivery_mode"] == "new"

    finished = sink.find(event="notification.delivery.finished")
    assert len(finished) == 1
    assert finished[0].outcome == "ok"
    assert finished[0].reason is None
    assert finished[0].fields["channel"] == "webhook"
    assert finished[0].fields["attempt"] == 2
    assert finished[0].fields["is_retry"] is True
    assert finished[0].fields["delivery_mode"] == "retry"


def test_notification_logs_never_include_address_endpoint_payload_or_summary(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    trace_id = "trace-log-526-privacy"
    job_id = "job-log-526-privacy"
    owner = uuid4()
    clock = _Clock()
    address = "recipient-secret@example.invalid"
    summary_secret = "SUMMARY_SECRET_526 알림 요약"
    payload_secret = "PAYLOAD_SECRET_526"
    dedup_secret = "DEDUP_SECRET_526"
    source_secret = "SOURCE_SECRET_526"
    device_secret = "DEVICE_SECRET_526"
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=clock)
    orchestrator = NotificationDeliveryOrchestrator(
        store,
        service=service,
        now=clock,
        providers={"smtp": MockNotificationProvider("smtp")},
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        now=clock,
        worker_id="worker-privacy",
    )
    payloads: list[str] = []

    async def run() -> None:
        with isolated_trace_context(make_trace(trace_id=trace_id, job_id=job_id)):
            await store.add_smtp_allowlist(owner, address, clock.now)
            await store.save_channel(
                owner,
                "smtp",
                SmtpChannelConfig(
                    enabled=True,
                    host="smtp.example.test",
                    from_address="from@example.test",
                ),
                clock.now,
            )
            await store.set_routing(
                owner,
                NotificationRouting(
                    direct={"LOW": ("smtp",)},
                    fallback={},
                ),
                clock.now,
            )
            data = _notification(
                "LOW",
                key=dedup_secret,
                summary=summary_secret,
                deep_link=f"/app/inbox/{payload_secret}",
                source_ref=source_secret,
            )
            first = await orchestrator.create_and_schedule(owner, data)
            await orchestrator.create_and_schedule(owner, data)
            payloads.append(
                json.dumps(build_push_payload(first), ensure_ascii=False)
            )

            result = await worker.tick()
            assert result.sent == 1

            subscription = await service.subscribe(
                owner,
                PushSubscriptionInput(
                    device_id=device_secret,
                    endpoint=_ENDPOINT,
                    p256dh="p256dh-key",
                    auth="auth-secret",
                ),
            )
            await service.record_subscription_failure(
                owner, subscription.id, status_code=410
            )
            await service.mark_read(owner, first.id)
            await service.ack(owner, first.id)

    asyncio.run(run())

    events = sink.events
    assert events
    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in events
    )
    output = stream.getvalue()
    for secret in (
        address,
        _ENDPOINT,
        summary_secret,
        payload_secret,
        dedup_secret,
        source_secret,
        device_secret,
        "p256dh-key",
        "auth-secret",
        *payloads,
    ):
        assert secret not in serialized
        assert secret not in output
