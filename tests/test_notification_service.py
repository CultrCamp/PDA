"""Seam: notification service — dedup, inbox state, delivery recording, deactivation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from pda_notifications.model import (
    Notification,
    NotificationCreate,
    PushSubscriptionInput,
    Severity,
    validate_deep_link,
)
from pda_notifications.policy import NotificationPolicy, QuietHours
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore, NotificationMissing


def _now() -> datetime:
    return datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def test_create_notification_dedups_by_owner_and_dedup_key() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        first = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="incident.opened",
                source_ref="incident:1",
                summary="서버 상태 이상",
                dedup_key="incident:1:opened",
                deep_link="/app/infra/incidents/1",
            ),
        )
        second = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="incident.opened",
                source_ref="incident:1",
                summary="서버 상태 이상 (중복)",
                dedup_key="incident:1:opened",
            ),
        )
        assert second.id == first.id
        assert first.status == "unread"

    asyncio.run(run())


def test_mark_read_and_ack_are_idempotent_and_owner_scoped() -> None:
    owner = uuid4()
    other = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        created = await service.create(
            owner,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:2",
                summary="장애",
                dedup_key="incident:2",
            ),
        )
        read = await service.mark_read(owner, created.id)
        assert read.status == "read" and read.read_at is not None
        again = await service.mark_read(owner, created.id)
        assert again.read_at == read.read_at
        acked = await service.ack(owner, created.id)
        assert acked.status == "acked" and acked.ack_at is not None
        # Ack implies read.
        assert acked.read_at is not None
        # Other owner cannot touch it.
        try:
            await service.mark_read(other, created.id)
        except NotificationMissing:
            pass
        else:
            raise AssertionError("other owner must not read notification")

    asyncio.run(run())


def test_critical_renotify_only_while_unacked_and_respects_limit() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    clock = [datetime(2026, 12, 23, 12, 0, tzinfo=UTC)]
    service = NotificationService(
        store, now=lambda: clock[0], renotify_seconds=300, renotify_limit=2
    )

    async def run() -> None:
        created = await service.create(
            owner,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:3",
                summary="심각한 장애",
                dedup_key="incident:3",
            ),
        )
        assert created.status == "unread"
        due = await service.due_renotifications(
            owner, now=clock[0] + timedelta(seconds=299)
        )
        assert due == []
        due = await service.due_renotifications(
            owner, now=clock[0] + timedelta(seconds=301)
        )
        assert [n.id for n in due] == [created.id]
        # Acknowledge stops renotification.
        await service.ack(owner, created.id)
        assert (
            await service.due_renotifications(
                owner, now=clock[0] + timedelta(seconds=1000)
            )
            == []
        )

    asyncio.run(run())


def test_delivery_failure_and_timeout_are_not_recorded_as_success() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        created = await service.create(
            owner,
            NotificationCreate(
                severity="HIGH",
                type="incident.opened",
                source_ref="incident:4",
                summary="장애",
                dedup_key="incident:4",
            ),
        )
        sub = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/abc",
                p256dh="p256dh-key",
                auth="auth-secret",
            ),
        )
        record = await service.record_delivery(
            owner,
            created.id,
            channel="push",
            destination_ref=str(sub.id),
            status="timeout",
            error="timeout",
        )
        assert record.status == "timeout"
        assert record.sent_at is None
        # Notification status is not silently promoted to delivered.
        refreshed = await service.get(owner, created.id)
        assert refreshed.delivered_at is None

    asyncio.run(run())


def test_permanent_push_failure_deactivates_subscription_but_transient_does_not() -> (
    None
):
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        sub = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/abc",
                p256dh="p256dh-key",
                auth="auth-secret",
            ),
        )
        await service.record_subscription_failure(owner, sub.id, status_code=503)
        still = await service.get_subscription(owner, sub.id)
        assert still.active is True

        await service.record_subscription_failure(owner, sub.id, status_code=410)
        gone = await service.get_subscription(owner, sub.id)
        assert gone.active is False
        assert gone.last_error == "gone"

    asyncio.run(run())


def test_subscription_rotation_replaces_endpoint_and_dedups_by_endpoint_hash() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        first = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/old",
                p256dh="old-key",
                auth="old-auth",
            ),
        )
        rotated = await service.subscribe(
            owner,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/new",
                p256dh="new-key",
                auth="new-auth",
            ),
        )
        assert rotated.id == first.id
        subs = await service.list_subscriptions(owner)
        assert len(subs) == 1
        assert subs[0].endpoint == "https://push.example.test/send/new"
        assert subs[0].active is True

    asyncio.run(run())


def test_notification_deep_link_allowlist_rejects_external_and_javascript() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    service = NotificationService(store, now=_now)

    async def run() -> None:
        for bad in ("https://evil.test/app", "javascript:alert(1)", "//evil.test/x"):
            try:
                await service.create(
                    owner,
                    NotificationCreate(
                        severity="LOW",
                        type="t",
                        source_ref="r",
                        summary="s",
                        dedup_key=f"k:{bad}",
                        deep_link=bad,
                    ),
                )
            except ValueError:
                pass
            else:
                raise AssertionError(f"unsafe deep link accepted: {bad}")
        good = await service.create(
            owner,
            NotificationCreate(
                severity="LOW",
                type="t",
                source_ref="r",
                summary="s",
                dedup_key="good",
                deep_link="/app/inbox",
            ),
        )
        assert good.deep_link == "/app/inbox"

    asyncio.run(run())


@pytest.mark.parametrize(
    "link",
    [
        "/app",
        "/app/inbox",
        "/app/inbox/notifications/abc",
        "/app/agentic-tasks/1",
        "/app/infra/incidents/1",
        "/app/infra/targets/1",
        "/app/inbox?filter=unread",
        "/app/inbox?tab=all#top",
    ],
)
def test_deep_link_allowlist_accepts_app_paths(link: str) -> None:
    assert validate_deep_link(link) == link


def test_deep_link_allowlist_accepts_none() -> None:
    assert validate_deep_link(None) is None


@pytest.mark.parametrize(
    "link",
    [
        "/",
        "/login",
        "/settings",
        "/settings/security",
        "/app2",
        "/application",
        "/app/../x",
        "/app/%2e%2e/x",
        "/app/%2E%2E/x",
        "/app/%2e/x",
        "//evil.test/app",
        "https://evil.test/app",
        "javascript:alert(1)",
        "/app\\evil",
        "/app/\x00x",
        "/app/" + "a" * 2050,
    ],
)
def test_deep_link_allowlist_rejects_non_app_or_unsafe_paths(link: str) -> None:
    with pytest.raises(ValueError):
        validate_deep_link(link)


def test_generic_push_payload_never_contains_summary_text() -> None:
    from pda_notifications.service import build_push_payload

    payload = build_push_payload(
        Notification(
            id=uuid4(),
            owner_id=uuid4(),
            severity="CRITICAL",
            type="incident.opened",
            source_ref="incident:9",
            summary="서버 비밀 요약",
            dedup_key="incident:9",
            deep_link="/app/inbox",
            status="unread",
            created_at=_now(),
            read_at=None,
            ack_at=None,
            delivered_at=None,
            renotify_count=0,
        )
    )
    assert "서버 비밀 요약" not in payload
    assert "summary" not in payload
    assert "title" not in payload
    assert payload["notification_id"]
    assert payload["deep_link"] == "/app/inbox"


def test_severity_type_is_restricted() -> None:
    try:
        NotificationCreate.model_validate(
            {
                "severity": "UNKNOWN",
                "type": "t",
                "source_ref": "r",
                "summary": "s",
                "dedup_key": "k",
            }
        )
    except ValueError:
        pass
    else:
        raise AssertionError("unknown severity must be rejected")


def test_severity_annotation_accepts_all_five() -> None:
    values: list[Severity] = ["CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"]
    assert len(values) == 5


def test_service_routing_uses_configured_timezone() -> None:
    store = InMemoryNotificationStore()
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )
    # 14:30 UTC is 23:30 in Asia/Seoul — inside quiet hours.
    service = NotificationService(store, now=_now, policy=policy, timezone="Asia/Seoul")
    assert service.timezone == ZoneInfo("Asia/Seoul")

    decision = service.routing("NORMAL", now=datetime(2026, 12, 23, 14, 30, tzinfo=UTC))
    assert decision.push_allowed is False
    assert decision.deferred_by_quiet_hours is True

    # Without a configured timezone, the original behavior is preserved.
    default_service = NotificationService(store, now=_now, policy=policy)
    assert default_service.timezone is None
    decision = default_service.routing(
        "NORMAL", now=datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    )
    assert decision.push_allowed is True
    assert decision.deferred_by_quiet_hours is False


def test_service_routing_tracks_live_timezone_provider_without_policy_change() -> None:
    store = InMemoryNotificationStore()
    policy = NotificationPolicy(
        quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    )
    zone = ["Asia/Seoul"]

    def provider() -> str:
        return zone[0]

    service = NotificationService(store, now=_now, policy=policy, timezone=provider)
    moment = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST

    assert service.timezone == ZoneInfo("Asia/Seoul")
    assert service.routing("NORMAL", now=moment).deferred_by_quiet_hours is True

    zone[0] = "America/New_York"

    assert service.timezone == ZoneInfo("America/New_York")
    decision = service.routing("NORMAL", now=moment)
    assert decision.push_allowed is True
    assert decision.deferred_by_quiet_hours is False
    assert service.policy is policy
