"""Seam: proactive notification worker delivery, deferral, skip and renotify."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4

from pda_notifications.emergency import EMERGENCY_ROUTING
from pda_notifications.model import Notification
from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    TimezoneSource,
)
from pda_notifications.proactive import (
    ProactiveCategoryPolicy,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveResolutionCode,
    ProactiveSettingCategory,
)
from pda_notifications.proactive_store import (
    InMemoryNotificationPolicyReader,
    InMemoryProactiveDeliveryStore,
    InMemoryProactivePolicyStore,
    InMemoryRecentActivityReader,
    ProactiveDeliveryClaim,
    RecentActivity,
)
from pda_notifications.push import PushDispatcher, PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.worker import ProactiveNotificationWorker

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
SEOUL = "Asia/Seoul"


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class RecordingDispatcher(PushDispatcher):
    def __init__(self, service: NotificationService) -> None:
        super().__init__(service, vapid=None, subject="mailto:owner@example.test")
        self.calls: list[tuple[UUID, UUID, RoutingDecision | None]] = []

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        self.calls.append((owner_id, notification_id, routing))
        return PushOutcome(sent=1)


class FailingDispatcher(PushDispatcher):
    def __init__(self, service: NotificationService) -> None:
        super().__init__(service, vapid=None, subject="mailto:owner@example.test")

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        raise RuntimeError("push failed")


class DeliveringRecordingDispatcher(RecordingDispatcher):
    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        outcome = await super().deliver(owner_id, notification_id, routing=routing)
        await self._service.record_delivery(
            owner_id,
            notification_id,
            channel="push",
            status="sent",
            provider_id="device-1",
        )
        return outcome


class FailOnceFinishStore(InMemoryProactiveDeliveryStore):
    def __init__(self) -> None:
        super().__init__()
        self.failed_once = False

    async def finish(
        self,
        claim: ProactiveDeliveryClaim,
        *,
        resolution: ProactiveResolutionCode,
        now: datetime,
        notification_id: UUID | None = None,
    ) -> None:
        if not self.failed_once:
            self.failed_once = True
            raise RuntimeError("finish failed")
        await super().finish(
            claim,
            resolution=resolution,
            now=now,
            notification_id=notification_id,
        )


class Harness:
    def __init__(
        self,
        *,
        start: datetime = NOW,
        dispatcher: PushDispatcher | None = None,
        deliveries: InMemoryProactiveDeliveryStore | None = None,
        mark_delivered: bool = False,
        timezone: TimezoneSource = SEOUL,
    ) -> None:
        self.clock = FakeClock(start)
        self.owner = uuid4()
        self.notification_store = InMemoryNotificationStore()
        self.notifications = NotificationService(
            self.notification_store, now=self.clock
        )
        self.deliveries = deliveries or InMemoryProactiveDeliveryStore()
        self.policies = InMemoryProactivePolicyStore()
        self.notification_policies = InMemoryNotificationPolicyReader()
        self.activity = InMemoryRecentActivityReader()
        if dispatcher is not None:
            self.dispatcher = dispatcher
        elif mark_delivered:
            self.dispatcher = DeliveringRecordingDispatcher(self.notifications)
        else:
            self.dispatcher = RecordingDispatcher(self.notifications)
        self.worker = ProactiveNotificationWorker(
            delivery_store=self.deliveries,
            policies=self.policies,
            notification_policies=self.notification_policies,
            recent_activity=self.activity,
            notifications=self.notifications,
            dispatcher=self.dispatcher,
            timezone=timezone,
            worker_id="worker-1",
            now=self.clock,
        )


def make_policy(
    *,
    enabled: bool = True,
    category_channel: str = "push",
    greeting_daily_cap: int = 3,
    greeting_cooldown: int = 60,
    opt_out: bool = False,
    consent: bool = True,
) -> ProactivePolicy:
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = {
        "schedule": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
        "interest": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
        "greeting": ProactiveCategoryPolicy(
            enabled=True,
            consent=consent,
            channel="push" if category_channel == "push" else "inbox",
            daily_cap=greeting_daily_cap,
            cooldown_minutes=greeting_cooldown,
            opt_out=opt_out,
        ),
        "suggestion": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
    }
    return ProactivePolicy(enabled=enabled, categories=categories)


def make_proposal(
    *,
    dedup_key: str = "greeting:2026-12-26",
    due_at: datetime = NOW,
    category: str = "greeting",
    trigger: str = "greeting",
) -> ProactiveProposalPayload:
    return ProactiveProposalPayload.model_validate(
        {
            "rule_id": f"{trigger}-rule",
            "trigger": trigger,
            "category": category,
            "due_at": due_at,
            "decision": "send",
            "reason_code": "due",
            "severity": "NORMAL",
            "channel": "push",
            "content": "좋은 아침입니다.",
            "dedup_key": dedup_key,
            "created_at": due_at,
        }
    )


async def save_policy(harness: Harness, policy: ProactivePolicy) -> None:
    _current, version = await harness.policies.get(harness.owner)
    await harness.policies.set(
        harness.owner, policy, expected_version=version, now=harness.clock.now
    )


async def enqueue(harness: Harness, proposal: ProactiveProposalPayload) -> None:
    await harness.deliveries.enqueue(harness.owner, proposal, now=harness.clock.now)


async def record_delivered(
    harness: Harness,
    proposal: ProactiveProposalPayload,
    *,
    at: datetime,
) -> None:
    scheduled = proposal.model_copy(update={"due_at": at})
    await harness.deliveries.enqueue(harness.owner, scheduled, now=at)
    claim = await harness.deliveries.claim_due(harness.owner, "seeder", now=at)
    assert claim is not None
    await harness.deliveries.finish(
        claim,
        resolution=ProactiveResolutionCode.DELIVER,
        notification_id=uuid4(),
        now=at,
    )


def test_deliver_creates_notification_and_pushes_with_explicit_routing() -> None:
    harness = Harness()

    async def run() -> None:
        await save_policy(harness, make_policy())
        await enqueue(harness, make_proposal())

        processed = await harness.worker.tick_owner(harness.owner)
        assert processed is True

        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        created = notifications[0]
        assert created.severity == "NORMAL"
        assert created.summary == "좋은 아침입니다."
        assert created.dedup_key == "greeting:2026-12-26"

        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert len(harness.dispatcher.calls) == 1
        owner_id, notification_id, routing = harness.dispatcher.calls[0]
        assert owner_id == harness.owner
        assert notification_id == created.id
        assert routing is not None
        assert routing.push_allowed is True
        assert routing.channels == ("inbox", "push")
        assert routing.deferred_by_quiet_hours is False
        assert await harness.deliveries.has_delivered_dedup(
            harness.owner, "greeting:2026-12-26"
        )

        # No pending delivery remains, and another tick has nothing to do.
        assert await harness.worker.tick_owner(harness.owner) is False

    asyncio.run(run())


def test_quiet_hours_defers_without_creating_notification() -> None:
    harness = Harness(start=datetime(2026, 12, 26, 14, 30, tzinfo=UTC))

    async def run() -> None:
        await save_policy(harness, make_policy())
        harness.notification_policies.set(
            harness.owner,
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
        )
        await enqueue(
            harness,
            make_proposal(due_at=harness.clock.now - timedelta(minutes=1)),
        )

        processed = await harness.worker.tick_owner(harness.owner)
        assert processed is True
        assert await harness.notifications.list_notifications(harness.owner) == []
        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert harness.dispatcher.calls == []
        assert (
            await harness.deliveries.has_delivered_dedup(
                harness.owner, "greeting:2026-12-26"
            )
            is False
        )

        # Still deferred at the current time; claimable when quiet hours end.
        assert await harness.worker.tick_owner(harness.owner) is False
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )
        end_of_quiet = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        deferred_claim = await harness.deliveries.claim_due(
            harness.owner, "probe", now=end_of_quiet
        )
        assert deferred_claim is not None
        assert deferred_claim.attempts == 2

    asyncio.run(run())


def test_proactive_worker_quiet_hours_tracks_live_timezone_provider() -> None:
    start = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
    zone = ["Asia/Seoul"]

    def provider() -> str:
        return zone[0]

    harness = Harness(start=start, timezone=provider)

    async def run() -> None:
        await save_policy(harness, make_policy())
        harness.notification_policies.set(
            harness.owner,
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
        )
        await enqueue(
            harness,
            make_proposal(
                dedup_key="greeting:seoul-quiet",
                due_at=harness.clock.now - timedelta(minutes=1),
            ),
        )

        assert await harness.worker.tick_owner(harness.owner) is True
        assert await harness.notifications.list_notifications(harness.owner) == []
        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert harness.dispatcher.calls == []
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )

        zone[0] = "America/New_York"
        await enqueue(
            harness,
            make_proposal(
                dedup_key="greeting:ny-allowed",
                due_at=harness.clock.now - timedelta(minutes=1),
            ),
        )

        assert await harness.worker.tick_owner(harness.owner) is True
        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        assert notifications[0].dedup_key == "greeting:ny-allowed"
        assert len(harness.dispatcher.calls) == 1

    asyncio.run(run())


def test_inbox_only_policy_records_inbox_delivery_without_push() -> None:
    harness = Harness()

    async def run() -> None:
        await save_policy(harness, make_policy(category_channel="inbox"))
        await enqueue(harness, make_proposal())

        assert await harness.worker.tick_owner(harness.owner) is True

        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        created = notifications[0]
        assert created.delivered_at is not None
        deliveries = await harness.notifications.list_deliveries(
            harness.owner, created.id
        )
        assert len(deliveries) == 1
        assert deliveries[0].channel == "inbox"
        assert deliveries[0].status == "sent"
        assert deliveries[0].provider_id == "inbox"
        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert harness.dispatcher.calls == []

    asyncio.run(run())


def test_revalidation_reflects_policy_changes_before_delivery() -> None:
    async def run_case(
        mutate,
        *,
        policy: ProactivePolicy | None = None,
        proposal: ProactiveProposalPayload | None = None,
    ) -> list[Notification]:
        harness = Harness()
        await save_policy(harness, policy or make_policy())
        target = proposal or make_proposal()
        await enqueue(harness, target)
        await mutate(harness)
        assert await harness.worker.tick_owner(harness.owner) is True
        return await harness.notifications.list_notifications(harness.owner)

    async def run() -> None:
        async def stop(harness: Harness) -> None:
            await save_policy(harness, make_policy(enabled=False))

        async def opt_out(harness: Harness) -> None:
            await save_policy(harness, make_policy(opt_out=True))

        async def revoke_consent(harness: Harness) -> None:
            await save_policy(harness, make_policy(consent=False))

        async def recent_activity(harness: Harness) -> None:
            harness.activity.set(
                harness.owner,
                RecentActivity(
                    interactions=1,
                    last_at=harness.clock.now - timedelta(minutes=1),
                ),
            )

        async def hit_cap(harness: Harness) -> None:
            await record_delivered(
                harness,
                make_proposal(dedup_key="greeting:previous"),
                at=harness.clock.now - timedelta(minutes=5),
            )

        async def hit_cooldown(harness: Harness) -> None:
            await record_delivered(
                harness,
                make_proposal(dedup_key="greeting:previous"),
                at=harness.clock.now - timedelta(minutes=10),
            )

        for mutate in (
            stop,
            opt_out,
            revoke_consent,
            recent_activity,
            hit_cap,
            hit_cooldown,
        ):
            notifications = await run_case(
                mutate,
                policy=make_policy(greeting_daily_cap=1)
                if mutate is hit_cap
                else make_policy(),
            )
            assert notifications == [], mutate.__name__

        # User stop also cancels already pending deliveries.
        harness = Harness()
        await save_policy(harness, make_policy())
        await enqueue(harness, make_proposal())
        assert (
            await harness.deliveries.cancel_pending(
                harness.owner, now=harness.clock.now
            )
            == 1
        )
        assert await harness.worker.tick_owner(harness.owner) is False
        assert await harness.notifications.list_notifications(harness.owner) == []

    asyncio.run(run())


def test_unacknowledged_critical_renotify_is_independent_of_proactive() -> None:
    harness = Harness()

    async def run() -> None:
        # Proactive is stopped/opted out and quiet hours are active without CRITICAL.
        await save_policy(harness, make_policy(enabled=False, opt_out=True))
        harness.notification_policies.set(
            harness.owner,
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0)),
                quiet_exempt=frozenset(),
            ),
        )
        from pda_notifications.model import NotificationCreate

        created = await harness.notifications.create(
            harness.owner,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:1",
                summary="긴급 장애",
                dedup_key="incident:1",
            ),
        )
        harness.clock.now = harness.clock.now + timedelta(seconds=301)

        processed = await harness.worker.tick_owner(harness.owner)
        assert processed is True

        refreshed = await harness.notifications.get(harness.owner, created.id)
        assert refreshed.renotify_count == 1
        assert refreshed.delivered_at == harness.clock.now

        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert len(harness.dispatcher.calls) == 1
        _owner, notification_id, routing = harness.dispatcher.calls[0]
        assert notification_id == created.id
        assert routing == EMERGENCY_ROUTING

        # Immediately afterwards nothing else is due.
        assert await harness.worker.tick_owner(harness.owner) is False

    asyncio.run(run())


def test_delivery_exception_marks_retry() -> None:
    harness = Harness(dispatcher=None)
    failing = FailingDispatcher(harness.notifications)
    harness.dispatcher = failing
    harness.worker = ProactiveNotificationWorker(
        delivery_store=harness.deliveries,
        policies=harness.policies,
        notification_policies=harness.notification_policies,
        recent_activity=harness.activity,
        notifications=harness.notifications,
        dispatcher=failing,
        timezone=SEOUL,
        worker_id="worker-1",
        now=harness.clock,
    )

    async def run() -> None:
        await save_policy(harness, make_policy())
        await enqueue(harness, make_proposal())

        assert await harness.worker.tick_owner(harness.owner) is True
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )
        retry_claim: ProactiveDeliveryClaim | None = await harness.deliveries.claim_due(
            harness.owner,
            "probe",
            now=harness.clock.now + timedelta(minutes=1),
        )
        assert retry_claim is not None
        assert retry_claim.attempts == 2
        assert (
            await harness.deliveries.has_delivered_dedup(
                harness.owner, "greeting:2026-12-26"
            )
            is False
        )

    asyncio.run(run())


def test_retry_after_finish_failure_does_not_push_twice() -> None:
    store = FailOnceFinishStore()
    harness = Harness(deliveries=store, mark_delivered=True)

    async def run() -> None:
        await save_policy(harness, make_policy())
        await enqueue(harness, make_proposal())

        assert await harness.worker.tick_owner(harness.owner) is True
        assert isinstance(harness.dispatcher, RecordingDispatcher)
        assert len(harness.dispatcher.calls) == 1
        assert (
            await harness.deliveries.has_delivered_dedup(
                harness.owner, "greeting:2026-12-26"
            )
            is False
        )

        harness.clock.now = harness.clock.now + timedelta(minutes=1)
        assert await harness.worker.tick_owner(harness.owner) is True
        assert len(harness.dispatcher.calls) == 1
        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        assert (
            await harness.deliveries.has_delivered_dedup(
                harness.owner, "greeting:2026-12-26"
            )
            is True
        )
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )

    asyncio.run(run())
