"""Seam: proactive policy settings and user stop API (FR-05/FR-18)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_notifications.proactive import ProactiveProposalPayload
from pda_notifications.proactive_store import InMemoryProactiveDeliveryStore
from pda_persistence.proactive import ProactiveUnavailable
from pda_scheduler import (
    PROACTIVE_DELIVERY_KIND,
    PROACTIVE_JOB_KIND,
    InMemoryJobRepository,
    JobState,
    NewJob,
    Priority,
    PriorityJobScheduler,
    SchedulerPolicy,
)

ORIGIN = "http://testserver"


def _client(
    *,
    scheduler: PriorityJobScheduler | None = None,
    delivery_store: InMemoryProactiveDeliveryStore | None = None,
) -> tuple[TestClient, UUID]:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    if scheduler is not None:
        app.state.job_scheduler = scheduler
    if delivery_store is not None:
        app.state.proactive_delivery_store = delivery_store
    return TestClient(app, base_url=ORIGIN), owner_id


def _scheduler(now: datetime) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        repository=InMemoryJobRepository(),
        policy=SchedulerPolicy(),
        clock=lambda: now,
        rng=lambda: 0.0,
    )


def test_proactive_settings_require_auth_and_origin() -> None:
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/settings/proactive").status_code == 401
        assert (
            anonymous.put(
                "/api/v1/settings/proactive", json={"expected_version": 0}
            ).status_code
            == 401
        )
        assert (
            anonymous.post(
                "/api/v1/proactive/stop", json={"expected_version": 0}
            ).status_code
            == 401
        )

    client, _owner = _client()
    with client:
        assert (
            client.put(
                "/api/v1/settings/proactive", json={"expected_version": 0}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/proactive/stop", json={"expected_version": 0}
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/proactive",
                headers={"Origin": "https://evil.example"},
                json={"expected_version": 0},
            ).status_code
            == 403
        )


def test_get_default_proactive_policy_version_zero() -> None:
    client, _owner = _client()
    with client:
        response = client.get("/api/v1/settings/proactive")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["version"] == 0
        assert body["enabled"] is False
        assert body["daily_cap"] == 5
        assert body["recent_activity_minutes"] == 30
        assert body["max_lateness_minutes"] == 60
        assert body["briefings"]["morning_enabled"] is False
        assert body["briefings"]["evening_enabled"] is False
        assert body["briefings"]["channel"] == "push"
        assert body["briefings"]["consent"] is True
        assert body["briefings"]["sources"] == [
            "calendar",
            "weather",
            "mail",
            "server",
        ]
        assert sorted(body["categories"]) == [
            "greeting",
            "interest",
            "schedule",
            "suggestion",
        ]
        for category in body["categories"].values():
            assert category["enabled"] is False
            assert category["consent"] is False
            assert category["channel"] == "inbox"
            assert category["daily_cap"] == 3
            assert category["cooldown_minutes"] == 60


def test_put_proactive_policy_roundtrip_and_conflict() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        updated = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={
                "expected_version": 0,
                "enabled": True,
                "briefings": {
                    "morning_enabled": True,
                    "morning_time": "08:00",
                    "evening_enabled": True,
                    "evening_time": "20:30",
                    "sources": ["calendar", "mail"],
                    "daily_cap": 2,
                    "cooldown_minutes": 45,
                    "channel": "push",
                    "consent": True,
                    "opt_out": False,
                },
                "categories": {
                    "greeting": {
                        "enabled": True,
                        "consent": True,
                        "channel": "push",
                        "daily_cap": 2,
                        "cooldown_minutes": 15,
                    },
                    "interest": {
                        "enabled": True,
                        "consent": True,
                        "channel": "inbox",
                        "daily_cap": 1,
                        "cooldown_minutes": 30,
                    },
                    "suggestion": {"opt_out": True},
                },
                "daily_cap": 8,
                "recent_activity_minutes": 45,
                "max_lateness_minutes": 90,
            },
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["version"] == 1
        assert body["enabled"] is True
        assert body["daily_cap"] == 8
        assert body["recent_activity_minutes"] == 45
        assert body["max_lateness_minutes"] == 90
        assert body["briefings"]["morning_enabled"] is True
        assert body["briefings"]["morning_time"] == "08:00:00"
        assert body["briefings"]["evening_enabled"] is True
        assert body["briefings"]["evening_time"] == "20:30:00"
        assert body["briefings"]["sources"] == ["calendar", "mail"]
        assert body["briefings"]["daily_cap"] == 2
        assert body["briefings"]["cooldown_minutes"] == 45

        greeting = body["categories"]["greeting"]
        assert greeting["enabled"] is True
        assert greeting["consent"] is True
        assert greeting["channel"] == "push"
        assert greeting["daily_cap"] == 2
        assert greeting["cooldown_minutes"] == 15

        interest = body["categories"]["interest"]
        assert interest["enabled"] is True
        assert interest["consent"] is True
        assert interest["channel"] == "inbox"
        assert interest["daily_cap"] == 1
        assert interest["cooldown_minutes"] == 30

        # Partial category input merges with defaults.
        suggestion = body["categories"]["suggestion"]
        assert suggestion["opt_out"] is True
        assert suggestion["enabled"] is False
        assert suggestion["channel"] == "inbox"
        assert suggestion["daily_cap"] == 3
        assert suggestion["cooldown_minutes"] == 60
        schedule = body["categories"]["schedule"]
        assert schedule["enabled"] is False
        assert schedule["opt_out"] is False

        fetched = client.get("/api/v1/settings/proactive")
        assert fetched.status_code == 200
        assert fetched.json() == body

        stale = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={"expected_version": 0, "enabled": False},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "proactive_policy_conflict"
        assert stale.json()["message"]
        # Stale write must not change the stored policy.
        assert client.get("/api/v1/settings/proactive").json()["enabled"] is True


def test_stop_disables_and_cancels_pending_jobs() -> None:
    now = datetime.now(UTC)
    scheduler = _scheduler(now)
    proactive_job = scheduler.enqueue(
        NewJob(
            kind=PROACTIVE_JOB_KIND,
            idempotency_key="proactive-stop-test",
            priority=Priority.P3,
            due_at=now,
            payload={"rule_id": "greeting-rule"},
        )
    ).job
    delivery_job = scheduler.enqueue(
        NewJob(
            kind=PROACTIVE_DELIVERY_KIND,
            idempotency_key="proactive-delivery-stop-test",
            priority=Priority.P3,
        )
    ).job
    research_job = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="research-keep-test",
            priority=Priority.P2,
        )
    ).job

    deliveries = InMemoryProactiveDeliveryStore()
    client, owner_id = _client(scheduler=scheduler, delivery_store=deliveries)
    proposal = ProactiveProposalPayload(
        rule_id="greeting-rule",
        trigger="greeting",
        category="greeting",
        due_at=now,
        decision="send",
        reason_code="due",
        severity="LOW",
        channel="inbox",
        content="안녕하세요.",
        dedup_key="greeting:stop-test",
        created_at=now,
    )
    asyncio.run(deliveries.enqueue(owner_id, proposal, now=now))
    headers = {"Origin": ORIGIN}
    with client:
        enabled = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={"expected_version": 0, "enabled": True},
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["version"] == 1

        stopped = client.post(
            "/api/v1/proactive/stop",
            headers=headers,
            json={"expected_version": 1},
        )
        assert stopped.status_code == 200, stopped.text
        body = stopped.json()
        assert body["enabled"] is False
        assert body["version"] == 2
        assert client.get("/api/v1/settings/proactive").json()["enabled"] is False

    assert scheduler.get(proactive_job.id).state is JobState.CANCELLED
    assert scheduler.get(proactive_job.id).cancel_reason == "user_stop"
    assert scheduler.get(delivery_job.id).state is JobState.CANCELLED
    assert scheduler.get(research_job.id).state is JobState.QUEUED

    async def claim_pending():
        return await deliveries.claim_due(owner_id, "probe", now=now)

    assert asyncio.run(claim_pending()) is None
    assert asyncio.run(deliveries.cancel_pending(owner_id, now=now)) == 0


def test_put_briefing_time_change_cancels_pending_jobs() -> None:
    now = datetime.now(UTC)
    scheduler = _scheduler(now)
    client, _owner = _client(scheduler=scheduler)
    headers = {"Origin": ORIGIN}
    with client:
        first = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={
                "expected_version": 0,
                "enabled": True,
                "briefings": {
                    "morning_enabled": True,
                    "morning_time": "08:00",
                },
            },
        )
        assert first.status_code == 200, first.text
        pending = scheduler.enqueue(
            NewJob(
                kind=PROACTIVE_JOB_KIND,
                idempotency_key="proactive-briefing-time-change",
                priority=Priority.P3,
                due_at=now,
                payload={"rule_id": "morning-briefing"},
            )
        ).job
        assert scheduler.get(pending.id).state is JobState.QUEUED

        changed = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={
                "expected_version": 1,
                "enabled": True,
                "briefings": {
                    "morning_enabled": True,
                    "morning_time": "09:00",
                },
            },
        )
        assert changed.status_code == 200, changed.text

    assert scheduler.get(pending.id).state is JobState.CANCELLED
    assert scheduler.get(pending.id).cancel_reason == "user_stop"


def test_put_category_disable_cancels_pending_jobs() -> None:
    now = datetime.now(UTC)
    scheduler = _scheduler(now)
    client, _owner = _client(scheduler=scheduler)
    headers = {"Origin": ORIGIN}
    with client:
        first = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={
                "expected_version": 0,
                "enabled": True,
                "categories": {"greeting": {"enabled": True, "consent": True}},
            },
        )
        assert first.status_code == 200, first.text
        pending = scheduler.enqueue(
            NewJob(
                kind=PROACTIVE_JOB_KIND,
                idempotency_key="proactive-category-disable",
                priority=Priority.P3,
                due_at=now,
                payload={"rule_id": "greeting-rule"},
            )
        ).job
        assert scheduler.get(pending.id).state is JobState.QUEUED

        disabled = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={
                "expected_version": 1,
                "enabled": True,
                "categories": {"greeting": {"enabled": False, "consent": True}},
            },
        )
        assert disabled.status_code == 200, disabled.text

    assert scheduler.get(pending.id).state is JobState.CANCELLED


def test_stop_rejects_stale_version() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        enabled = client.put(
            "/api/v1/settings/proactive",
            headers=headers,
            json={"expected_version": 0, "enabled": True},
        )
        assert enabled.status_code == 200, enabled.text

        stale = client.post(
            "/api/v1/proactive/stop",
            headers=headers,
            json={"expected_version": 0},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "proactive_policy_conflict"

        current = client.get("/api/v1/settings/proactive").json()
        assert current["enabled"] is True
        assert current["version"] == 1


def test_invalid_policy_returns_422() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        cases = [
            {"expected_version": 0, "daily_cap": -1},
            {"expected_version": 0, "daily_cap": 51},
            {"expected_version": 0, "recent_activity_minutes": 1441},
            {"expected_version": 0, "max_lateness_minutes": -1},
            {"expected_version": 0, "categories": {"unknown": {"enabled": True}}},
            {
                "expected_version": 0,
                "briefings": {"sources": ["calendar", "unknown"]},
            },
            {"expected_version": 0, "unexpected": True},
            {"expected_version": -1},
        ]
        for payload in cases:
            response = client.put(
                "/api/v1/settings/proactive", headers=headers, json=payload
            )
            assert response.status_code == 422, payload
            assert response.json()["code"] == "invalid_request"
        assert client.get("/api/v1/settings/proactive").json()["version"] == 0


def test_proactive_store_unavailable_returns_503() -> None:
    class _UnavailableStore:
        async def get(self, owner_id: UUID):
            del owner_id
            raise ProactiveUnavailable("unavailable")

    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.proactive_policy_store = _UnavailableStore()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/settings/proactive")
        assert response.status_code == 503
        assert response.json()["code"] == "proactive_unavailable"


def test_existing_notification_settings_route_still_works() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        initial = client.get("/api/v1/settings/notifications")
        assert initial.status_code == 200
        assert initial.json()["version"] == 0

        updated = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={"expected_version": 0, "renotify_seconds": 120},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] == 1
        assert updated.json()["renotify_seconds"] == 120

        stale = client.put(
            "/api/v1/settings/notifications",
            headers=headers,
            json={"expected_version": 0},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "notification_policy_conflict"
