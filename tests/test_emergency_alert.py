"""Seam: independent emergency alert delivery and dedup."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, time
from uuid import uuid4

import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.emergency import (
    EMERGENCY_ROUTING,
    EmergencyAlert,
    EmergencyAlertDispatcher,
)
from pda_notifications.model import PushSubscriptionInput
from pda_notifications.policy import NotificationPolicy, QuietHours
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.webpush import generate_vapid_keys

NOW = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)  # 23:30 KST, quiet hours


def _receiver_keys():
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return private, b64(public), b64(b"\x05" * 16)


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def make_alert(**overrides: object) -> EmergencyAlert:
    data: dict[str, object] = {
        "type": "incident.critical",
        "source_ref": "incident:7",
        "summary": "서버 비밀 요약",
        "dedup_key": "emergency:7",
        "deep_link": "/app/inbox",
    }
    data.update(overrides)
    return EmergencyAlert.model_validate(data)


def test_emergency_routing_contract() -> None:
    assert EMERGENCY_ROUTING.severity == "CRITICAL"
    assert EMERGENCY_ROUTING.channels == ("inbox", "push")
    assert EMERGENCY_ROUTING.require_ack is True
    assert EMERGENCY_ROUTING.push_silent is False
    assert EMERGENCY_ROUTING.push_allowed is True
    assert EMERGENCY_ROUTING.deferred_by_quiet_hours is False
    assert EMERGENCY_ROUTING.generic_payload is True
    assert EMERGENCY_ROUTING.renotify_seconds == 300


def test_emergency_dispatch_ignores_quiet_hours_and_proactive_policy() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0)),
        # CRITICAL exemption explicitly removed.
        quiet_exempt=frozenset(),
    )
    service = NotificationService(
        store, now=lambda: NOW, policy=policy, timezone="Asia/Seoul"
    )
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
                endpoint="https://push.example.test/send/emergency",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        push = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout_seconds=5,
        )
        alerts = EmergencyAlertDispatcher(service, push)
        result = await alerts.dispatch(owner, make_alert(), now=NOW)

        assert result.dispatched is True
        assert result.duplicate is False
        assert result.notification.severity == "CRITICAL"
        assert result.notification.delivered_at is not None
        assert result.outcome is not None
        assert result.outcome.sent == 1

        deliveries = await service.list_deliveries(owner, result.notification.id)
        assert len(deliveries) == 1
        assert deliveries[0].channel == "push"
        assert deliveries[0].status == "sent"
        assert len(captured) == 1
        request = captured[0]
        assert request.method == "POST"
        # Generic payload never includes the summary text.
        assert "서버 비밀 요약".encode() not in request.content
        assert b"summary" not in request.content

        # Duplicate delivered dedup_key is not pushed again.
        again = await alerts.dispatch(owner, make_alert(), now=NOW)
        assert again.duplicate is True
        assert again.dispatched is False
        assert again.notification.id == result.notification.id
        assert len(captured) == 1
        assert len(await service.list_deliveries(owner, result.notification.id)) == 1
        assert len(await service.list_notifications(owner)) == 1

    asyncio.run(run())


def test_emergency_dispatch_skips_already_delivered_notification() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=lambda: NOW)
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
                endpoint="https://push.example.test/send/emergency-existing",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        existing = await service.create(
            owner,
            make_alert().to_notification_create(),
        )
        await service.record_delivery(
            owner,
            existing.id,
            channel="inbox",
            status="sent",
            provider_id="inbox",
        )
        push = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        alerts = EmergencyAlertDispatcher(service, push)
        result = await alerts.dispatch(owner, make_alert(), now=NOW)

        assert result.duplicate is True
        assert result.dispatched is False
        assert result.notification.id == existing.id
        assert captured == []

    asyncio.run(run())
