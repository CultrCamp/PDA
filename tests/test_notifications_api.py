"""Seam: notification API - auth, policy, push subscriptions, test delivery, deep links."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_api.server_timezone import ServerTimezoneService
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.model import NotificationCreate, PushSubscriptionInput
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.webpush import generate_vapid_keys
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config
from pda_persistence.notifications import NotificationUnavailable
from pda_persistence.server_timezone import (
    InMemoryServerTimezoneStore,
    ServerTimezoneResolver,
)

ORIGIN = "http://testserver"


def _receiver_keys() -> tuple[str, str]:
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return b64(public), b64(b"\x05" * 16)


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _client(
    *, vapid=None, transport: httpx2.AsyncBaseTransport | None = None
) -> tuple[TestClient, UUID, InMemoryNotificationStore]:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    app.state.notification_store = store
    app.state.notifications = service
    if vapid is not None:
        app.state.vapid_keys = vapid
        app.state.push_dispatcher = PushDispatcher(
            service,
            vapid=vapid,
            subject="mailto:owner@example.invalid",
            transport=transport,
            validator=_public_validator(),
        )
    return TestClient(app, base_url=ORIGIN), owner_id, store


def test_notifications_require_authentication_and_origin() -> None:
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/notifications").status_code == 401
        assert anonymous.get("/api/v1/settings/notifications").status_code == 401
        assert anonymous.get("/api/v1/push/vapid").status_code == 401
        assert anonymous.post("/api/v1/notifications/test", json={}).status_code == 401

    client, _owner, _store = _client()
    with client:
        # POST without matching Origin is rejected with 403.
        assert client.post("/api/v1/notifications/test", json={}).status_code == 403


def test_notification_inbox_flow_policy_dedup_and_deliveries() -> None:
    client, owner_id, store = _client()
    headers = {"Origin": ORIGIN}
    with client:
        initial = client.get("/api/v1/settings/notifications")
        assert initial.status_code == 200
        body = initial.json()
        assert body["version"] == 0
        assert body["renotify_seconds"] == 300
        assert sorted(body["quiet_exempt"]) == ["CRITICAL", "HIGH"]

        updated = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={
                "expected_version": 0,
                "quiet_hours": {"enabled": True, "start": "23:00", "end": "06:30"},
                "quiet_exempt": ["CRITICAL"],
                "renotify_seconds": 120,
                "renotify_limit": 2,
                "push_opt_in": ["LOW"],
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] == 1
        assert updated.json()["quiet_hours"]["start"] == "23:00:00"

        stale = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={"expected_version": 0},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "notification_policy_conflict"

        # Test notification is created immediately (ADR-017) and listed in the inbox.
        created = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "CRITICAL",
                "summary": "synthetic alert",
                "deep_link": "/app/inbox/notifications/1",
            },
        )
        assert created.status_code == 201, created.text
        notification = created.json()["notification"]
        assert notification["status"] == "unread"
        assert created.json()["routing"]["push_allowed"] is True
        assert created.json()["routing"]["require_ack"] is True
        assert created.json()["push"] == {"sent": 0, "failed": 0, "deactivated": 0}

        listed = client.get("/api/v1/notifications")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["items"]] == [notification["id"]]

        filtered = client.get("/api/v1/notifications", params={"severity": "LOW"})
        assert filtered.json()["items"] == []

        read = client.post(
            f"/api/v1/notifications/{notification['id']}/read", headers=headers
        )
        assert read.status_code == 200 and read.json()["status"] == "read"
        read_again = client.post(
            f"/api/v1/notifications/{notification['id']}/read", headers=headers
        )
        assert read_again.json()["read_at"] == read.json()["read_at"]

        acked = client.post(
            f"/api/v1/notifications/{notification['id']}/ack", headers=headers
        )
        assert acked.status_code == 200 and acked.json()["status"] == "acked"

        detail = client.get(f"/api/v1/notifications/{notification['id']}")
        assert detail.status_code == 200
        assert detail.json()["deliveries"] == []
        assert detail.json()["notification"]["summary"] == "synthetic alert"

        # Dedup: same dedup_key returns the same notification.
        import asyncio

        async def dedup_check():
            first = await store.create(
                owner_id,
                NotificationCreate(
                    severity="HIGH",
                    type="t",
                    source_ref="r",
                    summary="a",
                    dedup_key="same",
                ),
                datetime.now(UTC),
            )
            second = await store.create(
                owner_id,
                NotificationCreate(
                    severity="HIGH",
                    type="t",
                    source_ref="r",
                    summary="b",
                    dedup_key="same",
                ),
                datetime.now(UTC),
            )
            return first, second

        first, second = asyncio.run(dedup_check())
        assert first[0].id == second[0].id

        missing = client.post(f"/api/v1/notifications/{uuid4()}/read", headers=headers)
        assert missing.status_code == 404


def test_push_subscription_lifecycle_and_generic_payload_dispatch() -> None:
    vapid = generate_vapid_keys()
    sent_bodies: list[bytes] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        sent_bodies.append(request.content)
        return httpx2.Response(201)

    client, _owner_id, _store = _client(
        vapid=vapid, transport=httpx2.MockTransport(handler)
    )
    headers = {"Origin": ORIGIN}
    p256dh, auth = _receiver_keys()
    with client:
        vapid_view = client.get("/api/v1/push/vapid")
        assert vapid_view.status_code == 200
        assert vapid_view.json()["configured"] is True
        assert vapid_view.json()["public_key"]

        bad = client.post(
            "/api/v1/push/subscriptions",
            headers=headers,
            json={
                "device_id": "device-1",
                "endpoint": "http://insecure.example.test/push",
                "p256dh": p256dh,
                "auth": auth,
            },
        )
        assert bad.status_code == 422

        bad_key = client.post(
            "/api/v1/push/subscriptions",
            headers=headers,
            json={
                "device_id": "device-1",
                "endpoint": "https://push.example.test/send/1",
                "p256dh": "not-a-key",
                "auth": auth,
            },
        )
        assert bad_key.status_code == 422

        subscribed = client.post(
            "/api/v1/push/subscriptions",
            headers=headers,
            json={
                "device_id": "device-1",
                "endpoint": "https://push.example.test/send/1",
                "p256dh": p256dh,
                "auth": auth,
            },
        )
        assert subscribed.status_code == 201, subscribed.text
        subscription = subscribed.json()
        assert subscription["active"] is True

        rotated = client.post(
            "/api/v1/push/subscriptions/rotate",
            headers=headers,
            json={
                "device_id": "device-1",
                "endpoint": "https://push.example.test/send/rotated",
                "p256dh": p256dh,
                "auth": auth,
            },
        )
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["id"] == subscription["id"]
        assert rotated.json()["endpoint"].endswith("/rotated")

        listed = client.get("/api/v1/push/subscriptions")
        assert len(listed.json()["items"]) == 1

        # Test notification dispatches an encrypted generic payload.
        created = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "HIGH", "summary": "secret summary text"},
        )
        assert created.status_code == 201, created.text
        result = created.json()
        assert result["push"]["sent"] == 1
        assert result["notification"]["delivered_at"] is not None
        assert len(sent_bodies) == 1
        assert b"secret summary text" not in sent_bodies[0]

        detail = client.get(f"/api/v1/notifications/{result['notification']['id']}")
        deliveries = detail.json()["deliveries"]
        assert len(deliveries) == 1
        assert deliveries[0]["status"] == "sent"
        assert deliveries[0]["channel"] == "push"

        # Quiet hours suppress NORMAL push but keep the inbox entry.
        client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={
                "expected_version": 1,
                "quiet_hours": {"enabled": True, "start": "00:00", "end": "23:59"},
                "quiet_exempt": [],
            },
        )
        from datetime import datetime as _dt

        quiet_now = _dt.now(UTC).replace(hour=12)
        # The routing decision for NORMAL during quiet hours defers push.
        from pda_notifications.policy import (
            NotificationPolicy,
            QuietHours,
            decide_routing,
        )

        policy = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True, start="00:00", end="23:59"),
            quiet_exempt=frozenset(),
        )
        decision = decide_routing("NORMAL", policy, now=quiet_now)
        assert decision.push_allowed is False
        assert decision.deferred_by_quiet_hours is True
        assert "inbox" in decision.channels

        # Permanent 410 deactivates the subscription and is not recorded as sent.
        async def gone(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(410)

        app = cast(FastAPI, client.app)
        app.state.push_dispatcher = PushDispatcher(
            app.state.notifications,
            vapid=vapid,
            subject="mailto:owner@example.invalid",
            transport=httpx2.MockTransport(gone),
            validator=_public_validator(),
        )
        failed = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "CRITICAL", "summary": "alert"},
        )
        assert failed.status_code == 201
        assert failed.json()["push"]["deactivated"] == 1
        assert failed.json()["notification"]["delivered_at"] is None
        subs = client.get("/api/v1/push/subscriptions").json()["items"]
        assert subs[0]["active"] is False

        deleted = client.delete(
            f"/api/v1/push/subscriptions/{subscription['id']}", headers=headers
        )
        assert deleted.status_code == 200
        assert client.get("/api/v1/push/subscriptions").json()["items"] == []
        assert (
            client.delete(
                f"/api/v1/push/subscriptions/{subscription['id']}", headers=headers
            ).status_code
            == 404
        )


def test_deep_link_allowlist_and_unsupported_endpoint_rejection() -> None:
    client, _owner, _store = _client()
    headers = {"Origin": ORIGIN}
    with client:
        for link in (
            "https://evil.example/x",
            "//evil.example/x",
            "javascript:alert(1)",
        ):
            response = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={"severity": "LOW", "summary": "x", "deep_link": link},
            )
            assert response.status_code == 422, link
        ok = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "SILENT",
                "summary": "x",
                "deep_link": "/app/inbox/notifications/abc",
            },
        )
        assert ok.status_code == 201
        routing = ok.json()["routing"]
        assert routing["channels"] == ["inbox"]
        assert routing["push_silent"] is True
        target = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "SILENT",
                "summary": "x",
                "deep_link": "/app/infra/targets/target-1",
            },
        )
        assert target.status_code == 201, target.text


class _RecordingStore(InMemoryNotificationStore):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, UUID | None]] = []

    async def create(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ):
        self.calls.append(("create", trace_id))
        return await super().create(owner_id, data, now, trace_id=trace_id)

    async def mark_read(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ):
        self.calls.append(("mark_read", trace_id))
        return await super().mark_read(
            owner_id, notification_id, now, trace_id=trace_id
        )

    async def ack(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ):
        self.calls.append(("ack", trace_id))
        return await super().ack(owner_id, notification_id, now, trace_id=trace_id)


def test_notification_mutations_forward_trace_id_without_inprocess_hub() -> None:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = _RecordingStore()
    app.state.notification_store = store
    app.state.notifications = NotificationService(store)
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        assert not hasattr(app.state, "notification_hub")
        created = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "NORMAL", "summary": "trace me"},
        )
        assert created.status_code == 201, created.text
        notification_id = created.json()["notification"]["id"]
        read = client.post(
            f"/api/v1/notifications/{notification_id}/read", headers=headers
        )
        assert read.status_code == 200, read.text
        acked = client.post(
            f"/api/v1/notifications/{notification_id}/ack", headers=headers
        )
        assert acked.status_code == 200, acked.text
        assert store.calls == [
            ("create", UUID(created.headers["X-Trace-Id"])),
            ("mark_read", UUID(read.headers["X-Trace-Id"])),
            ("ack", UUID(acked.headers["X-Trace-Id"])),
        ]


class _UnavailableStore(InMemoryNotificationStore):
    async def create(self, owner_id, data, now, *, trace_id=None):
        raise NotificationUnavailable

    async def mark_read(self, owner_id, notification_id, now, *, trace_id=None):
        raise NotificationUnavailable

    async def ack(self, owner_id, notification_id, now, *, trace_id=None):
        raise NotificationUnavailable


def test_notification_storage_unavailable_returns_503() -> None:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = _UnavailableStore()
    app.state.notification_store = store
    app.state.notifications = NotificationService(store)
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        created = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "NORMAL", "summary": "unavailable"},
        )
        assert created.status_code == 503
        assert created.json()["code"] == "storage_unavailable"
        missing_read = client.post(
            f"/api/v1/notifications/{uuid4()}/read", headers=headers
        )
        assert missing_read.status_code == 503
        assert missing_read.json()["code"] == "storage_unavailable"
        missing_ack = client.post(
            f"/api/v1/notifications/{uuid4()}/ack", headers=headers
        )
        assert missing_ack.status_code == 503
        assert missing_ack.json()["code"] == "storage_unavailable"


def test_push_subscription_input_validates_endpoint() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        PushSubscriptionInput(
            device_id="d",
            endpoint="http://example.test/x",
            p256dh="a",
            auth="b",
        )


def _timezone_config(timezone: str = "Asia/Seoul") -> InstallConfig:
    return InstallConfig(
        server=ServerEnvConfig(
            postgres_host="db.example.test",
            postgres_port=5432,
            postgres_database="pda",
            postgres_username="owner",
            postgres_password="db-synthetic-password",
            redis_host="redis.example.test",
            redis_port=6379,
            origin="https://testserver",
            timezone=timezone,
        ),
        providers=(),
    )


def _timezone_stack(
    tmp_path: Path, *, timezone: str = "Asia/Seoul"
) -> tuple[ServerTimezoneResolver, ServerTimezoneService]:
    config_path = tmp_path / "deploy" / "config.yaml"
    write_install_config(config_path, _timezone_config(timezone))
    store = InMemoryServerTimezoneStore()
    resolver = ServerTimezoneResolver(store, config_path, fallback_timezone=timezone)
    asyncio.run(resolver.initialize())
    service = ServerTimezoneService(store, resolver, config_path)
    return resolver, service


def test_notification_routing_uses_live_server_timezone_and_preserves_policy(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    resolver, timezone_service = _timezone_stack(tmp_path)
    store = InMemoryNotificationStore()
    fixed = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    service = NotificationService(
        store, now=lambda: fixed, timezone=lambda: resolver.zoneinfo
    )
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.notification_store = store
    app.state.notifications = service
    app.state.server_timezone_resolver = resolver
    app.state.server_timezone_service = timezone_service
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        saved = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={
                "expected_version": 0,
                "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"},
                "quiet_exempt": ["CRITICAL", "HIGH"],
            },
        )
        assert saved.status_code == 200, saved.text
        policy_before = saved.json()

        normal = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "NORMAL", "summary": "quiet hours kst"},
        )
        assert normal.status_code == 201, normal.text
        assert normal.json()["routing"]["deferred_by_quiet_hours"] is True

        for severity in ("HIGH", "CRITICAL"):
            urgent = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={"severity": severity, "summary": f"urgent {severity}"},
            )
            assert urgent.status_code == 201, urgent.text
            routing = urgent.json()["routing"]
            assert routing["push_allowed"] is True
            assert routing["deferred_by_quiet_hours"] is False

        changed = client.put(
            "/api/v1/settings/timezone",
            headers=headers,
            json={"timezone": "America/New_York", "expected_version": 1},
        )
        assert changed.status_code == 200, changed.text

        normal_est = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "NORMAL", "summary": "quiet hours est"},
        )
        assert normal_est.status_code == 201, normal_est.text
        assert normal_est.json()["routing"]["deferred_by_quiet_hours"] is False

        policy_after = client.get("/api/v1/settings/notifications")
        assert policy_after.status_code == 200
        assert policy_after.json()["quiet_hours"] == policy_before["quiet_hours"]
        assert policy_after.json()["quiet_exempt"] == policy_before["quiet_exempt"]
        assert policy_after.json()["version"] == policy_before["version"]


def test_lazy_notification_service_follows_server_timezone_resolver(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    resolver, timezone_service = _timezone_stack(tmp_path)
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.server_timezone_resolver = resolver
    app.state.server_timezone_service = timezone_service
    headers = {"Origin": ORIGIN}
    fixed = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    with TestClient(app, base_url=ORIGIN) as client:
        assert getattr(app.state, "notifications", None) is None
        saved = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={
                "expected_version": 0,
                "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"},
                "quiet_exempt": ["CRITICAL", "HIGH"],
            },
        )
        assert saved.status_code == 200, saved.text
        lazy = app.state.notifications
        assert isinstance(lazy, NotificationService)
        assert lazy.timezone == ZoneInfo("Asia/Seoul")
        assert lazy.routing("NORMAL", now=fixed).deferred_by_quiet_hours is True

        changed = client.put(
            "/api/v1/settings/timezone",
            headers=headers,
            json={"timezone": "America/New_York", "expected_version": 1},
        )
        assert changed.status_code == 200, changed.text
        assert app.state.notifications is lazy
        assert lazy.timezone == ZoneInfo("America/New_York")
        assert lazy.routing("NORMAL", now=fixed).deferred_by_quiet_hours is False
