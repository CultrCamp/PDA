"""Seam: Web Push dispatcher — VAPID request, timeout handling, status mapping."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime, time
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import ValidationError

import pda_notifications.push as push_module
from pda_notifications.channels.safe_destination import (
    SafeDestinationValidator,
    UnsafeDestinationError,
)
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


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _mapped_validator(mapping: dict[str, set[str]]) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping[host])

    return SafeDestinationValidator(resolve_ips=resolve)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/x",
        "https://169.254.169.254/x",
        "https://10.0.0.5/x",
        "https://[::1]/x",
        "https://[::ffff:127.0.0.1]/x",
        "https://0/x",
        "https://2130706433/x",
        "https://127.1/x",
        "https://0x7f.0.0.1/x",
        "https://0177.0.0.1/x",
        "https://100.64.0.1/x",
        "https://224.0.0.1/x",
        "https://foo.localhost/x",
        "https://localhost/x",
        "https://metadata/x",
        "https://metadata.google.internal/x",
        "https://user:pass@push.example.test/x",
        "https://push.example.test:8443/x",
        "https://push.example.test/x?token=1",
        "https://push.example.test/x#frag",
        "https://push.example.test/x\n",
        "https://push.example.test/한글",
    ],
)
def test_push_subscription_input_rejects_unsafe_endpoints(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        PushSubscriptionInput(
            device_id="d",
            endpoint=endpoint,
            p256dh="a",
            auth="b",
        )


def test_push_subscription_input_accepts_standard_https_endpoint() -> None:
    subscription = PushSubscriptionInput(
        device_id="d",
        endpoint="https://push.example.test/send/abc",
        p256dh="a",
        auth="b",
    )
    assert subscription.endpoint == "https://push.example.test/send/abc"


@pytest.mark.parametrize(
    "resolved_ip",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254"],
)
def test_dispatcher_blocks_private_resolution_without_network(
    resolved_ip: str,
) -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(201)

    async def run() -> None:
        sub = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/blocked",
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
                dedup_key=f"blocked-{resolved_ip}",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"push.example.test": {resolved_ip}}),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert calls == []
        assert outcome.sent == 0
        assert outcome.failed == 1
        assert outcome.deactivated == 0
        deliveries = await service.list_deliveries(owner, created.id)
        assert len(deliveries) == 1
        assert deliveries[0].status == "rejected"
        assert deliveries[0].error_redacted == "endpoint_blocked"
        refreshed = await service.get_subscription(owner, sub.id)
        assert refreshed.active is True
        assert refreshed.failure_count == 1
        assert refreshed.last_error == "endpoint_blocked"

    asyncio.run(run())


def test_dispatcher_uses_pinned_transport_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()
    captured: list[httpx2.Request] = []
    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, Any]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(201)

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(self, *, pinned_ip: str, host: str, port: int) -> None:
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(push_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(push_module.httpx2, "AsyncClient", recording_client)

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/pinned",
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
                dedup_key="pinned-transport",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            validator=_public_validator(),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 1
        assert pinned_calls == [("93.184.216.34", "push.example.test", 443)]
        assert len(client_options) == 1
        assert client_options[0]["trust_env"] is False
        assert client_options[0]["follow_redirects"] is False
        assert len(captured) == 1
        assert str(captured[0].url) == "https://push.example.test/send/pinned"

    asyncio.run(run())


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
            validator=_public_validator(),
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
            validator=_public_validator(),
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
            validator=_public_validator(),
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
            validator=_public_validator(),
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
            validator=_public_validator(),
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
            validator=_public_validator(),
            timeout_seconds=1,
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome == PushOutcome(sent=0, failed=1, deactivated=0, timeout=1)

    asyncio.run(run())


def test_dispatcher_maps_dns_resolution_failure_to_transient_error() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()

    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        raise OSError("dns unavailable")

    async def handler(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("network must not be called for unresolved hosts")

    async def run() -> None:
        sub = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://unresolved.example.test/send/dns",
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
                dedup_key="dns-transient",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            validator=SafeDestinationValidator(resolve_ips=resolve),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 0
        assert outcome.failed == 1
        assert outcome.deactivated == 0
        assert outcome.transient == 1
        deliveries = await service.list_deliveries(owner, created.id)
        assert len(deliveries) == 1
        assert deliveries[0].status == "failed"
        assert deliveries[0].error_redacted == "dns_resolution_failed"
        refreshed = await service.get_subscription(owner, sub.id)
        assert refreshed.active is True
        assert refreshed.failure_count == 1
        assert refreshed.last_error == "dns_resolution_failed"

    asyncio.run(run())


def test_dispatcher_reuses_pinned_connection_for_same_host_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()
    captured: list[httpx2.Request] = []
    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, Any]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(201)

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(self, *, pinned_ip: str, host: str, port: int) -> None:
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: Any, **kwargs: Any) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(push_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(push_module.httpx2, "AsyncClient", recording_client)

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/one",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-2",
                endpoint="https://push.example.test/send/two",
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
                dedup_key="same-host-batch",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            validator=_public_validator(),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 2
        assert pinned_calls == [("93.184.216.34", "push.example.test", 443)]
        assert len(client_options) == 1
        assert sorted(str(request.url) for request in captured) == [
            "https://push.example.test/send/one",
            "https://push.example.test/send/two",
        ]

    asyncio.run(run())


def test_dispatcher_does_not_close_injected_transport() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    _, p256dh, auth = _receiver_keys()
    calls: list[httpx2.Request] = []

    class RecordingTransport(httpx2.MockTransport):
        def __init__(self, handler: Any) -> None:
            super().__init__(handler)
            self.close_calls = 0

        async def aclose(self) -> None:
            self.close_calls += 1
            await super().aclose()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(201)

    transport = RecordingTransport(handler)

    async def run() -> None:
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/injected-one",
                p256dh=p256dh,
                auth=auth,
            ),
        )
        await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-2",
                endpoint="https://other.example.test/send/injected-two",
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
                dedup_key="injected-transport",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=transport,
            validator=_public_validator(),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 2
        assert len(calls) == 2
        assert transport.close_calls == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://push.example.test:443/send/aud",
        "https://push.example.test./send/aud",
    ],
)
def test_dispatcher_vapid_audience_uses_normalized_destination_origin(
    endpoint: str,
) -> None:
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
                endpoint=endpoint,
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
                dedup_key=f"aud-{endpoint}",
            ),
        )
        dispatcher = PushDispatcher(
            service,
            vapid=generate_vapid_keys(),
            subject="mailto:owner@example.test",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        outcome = await dispatcher.deliver(owner, created.id)
        assert outcome.sent == 1
        assert len(captured) == 1
        assert str(captured[0].url) == "https://push.example.test/send/aud"
        authorization = captured[0].headers["Authorization"]
        token = authorization.removeprefix("vapid t=").split(",", 1)[0]
        payload = token.split(".")[1]
        padding = "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload + padding))
        assert claims["aud"] == "https://push.example.test"

    asyncio.run(run())


def test_push_endpoint_query_string_is_rejected_by_model_and_validator() -> None:
    with pytest.raises(ValidationError):
        PushSubscriptionInput(
            device_id="d",
            endpoint="https://push.example.test/send/abc?token=1",
            p256dh="a",
            auth="b",
        )

    async def run() -> None:
        with pytest.raises(UnsafeDestinationError) as exc:
            await _public_validator().validate_url(
                "https://push.example.test/send/abc?token=1"
            )
        assert exc.value.code == "query_not_allowed"

    asyncio.run(run())
