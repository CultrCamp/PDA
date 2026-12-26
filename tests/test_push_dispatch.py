"""Seam: Web Push dispatcher — VAPID request, timeout handling, status mapping."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, time
from uuid import uuid4

import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from pda_notifications.model import NotificationCreate, PushSubscriptionInput
from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    Severity,
    decide_routing,
)
from pda_notifications.push import (
    PushDispatcher,
    PushOutcome,
    build_subscription_keys,
)
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.webpush import generate_vapid_keys


def _receiver_keys():
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return private, b64(public), b64(b"\x05" * 16)


def test_dispatcher_sends_encrypted_vapid_request_and_records_success() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()
    captured: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(201)

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/abc",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="incident.opened",
                source_ref="incident:1",
                summary="비밀 요약",
                dedup_key="incident:1",
                deep_link="/app/inbox",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            timeout_seconds=5,
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome == PushOutcome(sent=1, failed=0, deactivated=0)
        assert len(captured) == 1
        request = captured[0]
        assert request.method == "POST"
        assert str(request.url) == "https://push.example.test/send/abc"
        assert request.headers["Content-Encoding"] == "aes128gcm"
        assert request.headers["TTL"]
        assert request.headers["Authorization"].startswith("vapid t=")
        # Generic payload: encrypted body must not leak the summary in clear text.
        assert b"incident:1" not in request.content
        assert "비밀 요약".encode() not in request.content

        deliveries = await service.list_deliveries(owner, created.id)
        assert [d.status for d in deliveries] == ["sent"]
        refreshed = await service.get(owner, created.id)
        assert refreshed.delivered_at is not None

    asyncio.run(run())


def test_dispatcher_maps_410_to_permanent_deactivation() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(410)

    async def run() -> None:
        sub = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/gone",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="k1",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.deactivated == 1
        assert outcome.sent == 0
        sub_after = await service.get_subscription(owner, sub.id)
        assert sub_after.active is False
        deliveries = await service.list_deliveries(owner, created.id)
        assert deliveries[0].status == "rejected"
        assert deliveries[0].sent_at is None

    asyncio.run(run())


def test_dispatcher_timeout_is_not_treated_as_delivered() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out")

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/slow",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="k2",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            timeout_seconds=1,
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 0
        assert outcome.failed == 1
        deliveries = await service.list_deliveries(owner, created.id)
        assert deliveries[0].status == "timeout"
        assert deliveries[0].sent_at is None
        refreshed = await service.get(owner, created.id)
        assert refreshed.delivered_at is None
        # Transient failure keeps the subscription active.
        subs = await service.list_subscriptions(owner)
        assert subs[0].active is True

    asyncio.run(run())


def test_dispatcher_does_not_send_when_no_active_subscription() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("must not be called")

    async def run() -> None:
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="k3",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 0
        assert outcome.failed == 0
        deliveries = await service.list_deliveries(owner, created.id)
        assert deliveries == []

    asyncio.run(run())


def test_build_subscription_keys_accepts_base64url_and_rejects_bad_input() -> None:
    _, p256dh, auth = _receiver_keys()
    keys = build_subscription_keys(p256dh, auth)
    assert len(keys.public_key) == 65
    assert len(keys.auth_secret) == 16
    for bad in ("not-base64!!", ""):
        try:
            build_subscription_keys(bad, auth)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid p256dh must raise")


def test_deliver_uses_explicit_routing_without_recompute() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )

    class _NoRecomputeService(NotificationService):
        def routing(
            self, severity: Severity, now: datetime | None = None
        ) -> RoutingDecision:
            raise AssertionError("routing must not be recomputed")

    service = _NoRecomputeService(store, policy=policy)
    _, p256dh, auth = _receiver_keys()
    captured: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(201)

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/explicit",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        created = await service.create(
            owner,
            NotificationCreate(
                severity="NORMAL",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="explicit-routing",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
        )
        allowed = decide_routing("NORMAL", NotificationPolicy())
        assert allowed.push_allowed is True
        outcome = await dispatcher.deliver(owner, created.id, routing=allowed)
        assert outcome == PushOutcome(sent=1, failed=0, deactivated=0)
        assert len(captured) == 1

        # Severity mismatch is rejected.
        mismatch = decide_routing("HIGH", NotificationPolicy())
        try:
            await dispatcher.deliver(owner, created.id, routing=mismatch)
        except ValueError:
            pass
        else:
            raise AssertionError("routing severity mismatch must raise")

        # Disallowed routing skips delivery without recomputing.
        quiet_now = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)
        disallowed = decide_routing("NORMAL", policy, now=quiet_now)
        assert disallowed.push_allowed is False
        outcome = await dispatcher.deliver(owner, created.id, routing=disallowed)
        assert outcome == PushOutcome()
        assert len(captured) == 1

    asyncio.run(run())


def test_timeout_outcome_counts_failed_and_timeout() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out")

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/timeout-count",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="timeout-outcome",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            timeout_seconds=1,
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome == PushOutcome(sent=0, failed=1, deactivated=0, timeout=1)

    asyncio.run(run())
