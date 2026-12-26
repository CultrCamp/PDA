"""Seam: proactive policy and delivery stores."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from pda_notifications.policy import NotificationPolicy, QuietHours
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
    ProactivePolicyConflict,
    RecentActivity,
)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def make_proposal(
    *,
    dedup_key: str = "greeting:2026-12-26",
    category: str = "greeting",
    due_at: datetime = NOW,
) -> ProactiveProposalPayload:
    return ProactiveProposalPayload.model_validate(
        {
            "rule_id": "greeting-rule",
            "trigger": "greeting",
            "category": category,
            "due_at": due_at,
            "decision": "send",
            "reason_code": "due",
            "severity": "NORMAL",
            "channel": "inbox",
            "content": "좋은 아침입니다.",
            "dedup_key": dedup_key,
            "created_at": due_at,
        }
    )


def test_policy_store_version_roundtrip_and_conflict() -> None:
    owner = uuid4()
    store = InMemoryProactivePolicyStore()

    async def run() -> None:
        default_policy, version = await store.get(owner)
        assert default_policy == ProactivePolicy()
        assert version == 0

        categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = {
            "greeting": ProactiveCategoryPolicy(enabled=True, consent=True)
        }
        updated = ProactivePolicy(enabled=True, categories=categories)
        saved, next_version = await store.set(
            owner, updated, expected_version=0, now=NOW
        )
        assert saved == updated
        assert next_version == 1

        loaded, loaded_version = await store.get(owner)
        assert loaded == updated
        assert loaded_version == 1

        with pytest.raises(ProactivePolicyConflict):
            await store.set(owner, updated, expected_version=0, now=NOW)

        loaded_after, loaded_after_version = await store.get(owner)
        assert loaded_after == updated
        assert loaded_after_version == 1

    asyncio.run(run())


def test_delivery_enqueue_dedups_and_claim_due_respects_time() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()
    proposal = make_proposal(due_at=NOW + timedelta(minutes=5))

    async def run() -> None:
        first = await store.enqueue(owner, proposal, now=NOW)
        second = await store.enqueue(owner, proposal, now=NOW)
        assert second.id == first.id

        assert await store.claim_due(owner, "worker-1", now=NOW) is None

        claim = await store.claim_due(owner, "worker-1", now=NOW + timedelta(minutes=5))
        assert claim is not None
        assert claim.id == first.id
        assert claim.owner_id == owner
        assert claim.worker_id == "worker-1"
        assert claim.lease_epoch == 1
        assert claim.attempts == 1
        assert claim.proposal == proposal
        assert claim.due_at == proposal.due_at

        # A claimed delivery is not claimable again until deferred/failed/finished.
        assert (
            await store.claim_due(owner, "worker-2", now=NOW + timedelta(minutes=10))
            is None
        )

    asyncio.run(run())


def test_defer_fail_and_finish_lifecycle() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()
    proposal = make_proposal()

    async def run() -> None:
        await store.enqueue(owner, proposal, now=NOW)
        claim = await store.claim_due(owner, "worker-1", now=NOW)
        assert claim is not None

        deferred_until = NOW + timedelta(minutes=30)
        await store.defer(claim, due_at=deferred_until, now=NOW)
        assert await store.claim_due(owner, "worker-1", now=NOW) is None
        reclaimed = await store.claim_due(owner, "worker-1", now=deferred_until)
        assert reclaimed is not None
        assert reclaimed.attempts == 2
        assert reclaimed.lease_epoch == 2

        retry_at = deferred_until + timedelta(minutes=1)
        await store.fail(
            reclaimed,
            error_code="RuntimeError",
            retry_at=retry_at,
            now=deferred_until,
        )
        assert await store.claim_due(owner, "worker-1", now=deferred_until) is None
        third = await store.claim_due(owner, "worker-1", now=retry_at)
        assert third is not None
        assert third.attempts == 3

        await store.finish(
            third,
            resolution=ProactiveResolutionCode.DELIVER,
            notification_id=uuid4(),
            now=retry_at,
        )
        assert await store.has_delivered_dedup(owner, proposal.dedup_key) is True
        assert (
            await store.count_delivered(
                owner,
                since=NOW - timedelta(hours=1),
                until=NOW + timedelta(hours=1),
            )
            == 1
        )
        assert await store.last_delivered_at(owner) == retry_at
        assert (
            await store.count_delivered(
                owner,
                since=NOW - timedelta(hours=1),
                until=NOW - timedelta(minutes=1),
            )
            == 0
        )

        # A finished delivery is not claimable again.
        assert (
            await store.claim_due(owner, "worker-1", now=retry_at + timedelta(hours=1))
            is None
        )

    asyncio.run(run())


def test_skip_finish_is_not_counted_as_delivered() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()
    proposal = make_proposal()

    async def run() -> None:
        await store.enqueue(owner, proposal, now=NOW)
        claim = await store.claim_due(owner, "worker-1", now=NOW)
        assert claim is not None
        await store.finish(
            claim,
            resolution=ProactiveResolutionCode.SKIP_CAP,
            now=NOW,
        )
        assert await store.has_delivered_dedup(owner, proposal.dedup_key) is False
        assert (
            await store.count_delivered(
                owner,
                since=NOW - timedelta(hours=1),
                until=NOW + timedelta(hours=1),
            )
            == 0
        )
        assert await store.last_delivered_at(owner) is None

    asyncio.run(run())


def test_cancel_pending_cancels_only_unclaimed() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()
    pending = make_proposal(dedup_key="greeting:pending")
    claimed = make_proposal(dedup_key="greeting:claimed", category="schedule")

    async def run() -> None:
        await store.enqueue(owner, pending, now=NOW)
        await store.enqueue(owner, claimed, now=NOW)
        claim = await store.claim_due(owner, "worker-1", now=NOW)
        assert claim is not None

        cancelled = await store.cancel_pending(owner, now=NOW)
        assert cancelled == 1
        assert await store.cancel_pending(owner, now=NOW) == 0

        # The in-flight claim can still finish, and the pending one is gone.
        await store.finish(
            claim,
            resolution=ProactiveResolutionCode.DELIVER,
            now=NOW,
        )
        assert (
            await store.count_delivered(
                owner,
                since=NOW - timedelta(hours=1),
                until=NOW + timedelta(hours=1),
            )
            == 1
        )
        assert (
            await store.claim_due(owner, "worker-1", now=NOW + timedelta(hours=1))
            is None
        )

    asyncio.run(run())


def test_category_filters_for_count_and_last_delivered() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()

    async def run() -> None:
        for proposal, when in (
            (
                make_proposal(
                    dedup_key="greeting:1",
                    category="greeting",
                    due_at=NOW - timedelta(hours=2),
                ),
                NOW - timedelta(hours=2),
            ),
            (
                make_proposal(
                    dedup_key="schedule:1",
                    category="schedule",
                    due_at=NOW - timedelta(minutes=10),
                ),
                NOW - timedelta(minutes=10),
            ),
        ):
            await store.enqueue(owner, proposal, now=when)
            claim = await store.claim_due(owner, "worker-1", now=when)
            assert claim is not None
            await store.finish(
                claim,
                resolution=ProactiveResolutionCode.DELIVER,
                now=when,
            )

        window_start = NOW - timedelta(hours=3)
        window_end = NOW + timedelta(hours=1)
        assert (
            await store.count_delivered(owner, since=window_start, until=window_end)
            == 2
        )
        assert (
            await store.count_delivered(
                owner,
                since=window_start,
                until=window_end,
                category="greeting",
            )
            == 1
        )
        assert await store.last_delivered_at(owner) == NOW - timedelta(minutes=10)
        assert await store.last_delivered_at(
            owner, category="greeting"
        ) == NOW - timedelta(hours=2)

    asyncio.run(run())


def test_fail_dead_letters_at_max_attempts() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()
    proposal = make_proposal()

    async def run() -> None:
        await store.enqueue(owner, proposal, now=NOW)
        for attempt in range(1, 4):
            claimed_at = NOW + timedelta(minutes=attempt)
            claim = await store.claim_due(owner, "worker-1", now=claimed_at)
            assert claim is not None
            assert claim.attempts == attempt
            await store.fail(
                claim,
                error_code=f"E_{attempt}",
                retry_at=claimed_at + timedelta(minutes=1),
                now=claimed_at,
            )
        assert (
            await store.claim_due(owner, "worker-1", now=NOW + timedelta(hours=1))
            is None
        )
        assert await store.has_delivered_dedup(owner, proposal.dedup_key) is False

    asyncio.run(run())


def test_stale_claim_is_rejected() -> None:
    owner = uuid4()
    store = InMemoryProactiveDeliveryStore()

    async def run() -> None:
        await store.enqueue(owner, make_proposal(), now=NOW)
        claim = await store.claim_due(owner, "worker-1", now=NOW)
        assert claim is not None
        await store.defer(claim, due_at=NOW + timedelta(minutes=5), now=NOW)
        with pytest.raises(ValueError):
            await store.finish(
                claim,
                resolution=ProactiveResolutionCode.DELIVER,
                now=NOW,
            )

    asyncio.run(run())


def test_in_memory_readers() -> None:
    owner = uuid4()
    activity_reader = InMemoryRecentActivityReader()
    notification_reader = InMemoryNotificationPolicyReader()

    async def run() -> None:
        assert await activity_reader.read(owner) == RecentActivity()
        activity_reader.set(owner, RecentActivity(interactions=2, last_at=NOW))
        assert await activity_reader.read(owner) == RecentActivity(
            interactions=2, last_at=NOW
        )
        assert await activity_reader.read(
            owner, since=NOW + timedelta(minutes=1)
        ) == RecentActivity(interactions=0, last_at=NOW)
        assert await activity_reader.read(
            owner, since=NOW - timedelta(minutes=1)
        ) == RecentActivity(interactions=2, last_at=NOW)

        default_policy, version = await notification_reader.get(owner)
        assert default_policy == NotificationPolicy()
        assert version == 0
        updated = NotificationPolicy(quiet_hours=QuietHours(enabled=True))
        notification_reader.set(owner, updated)
        loaded, loaded_version = await notification_reader.get(owner)
        assert loaded == updated
        assert loaded_version == 1

    asyncio.run(run())
