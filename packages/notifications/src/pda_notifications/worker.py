"""Proactive notification worker: fresh revalidation, delivery and renotify."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta, tzinfo
from uuid import UUID

from pda_notifications.emergency import EMERGENCY_ROUTING
from pda_notifications.model import NotificationCreate
from pda_notifications.policy import _resolve_tz
from pda_notifications.proactive import (
    ProactiveResolution,
    ProactiveResolutionCode,
    revalidate_proactive_delivery,
)
from pda_notifications.proactive_store import (
    NotificationPolicyReader,
    ProactiveDeliveryClaim,
    ProactiveDeliveryStore,
    ProactivePolicyStore,
    RecentActivityReader,
)
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService

logger = logging.getLogger(__name__)


class ProactiveNotificationWorker:
    def __init__(
        self,
        delivery_store: ProactiveDeliveryStore,
        policies: ProactivePolicyStore,
        notification_policies: NotificationPolicyReader,
        recent_activity: RecentActivityReader,
        notifications: NotificationService,
        *,
        dispatcher: PushDispatcher | None = None,
        timezone: tzinfo | str | None = None,
        worker_id: str = "proactive-worker",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._delivery_store = delivery_store
        self._policies = policies
        self._notification_policies = notification_policies
        self._recent_activity = recent_activity
        self._notifications = notifications
        self._dispatcher = dispatcher
        self._timezone = timezone
        self._worker_id = worker_id
        self._clock = now or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            raise ValueError(
                "proactive worker clock must return a timezone-aware datetime"
            )
        return moment.astimezone(UTC)

    def _day_bounds(self, now: datetime) -> tuple[datetime, datetime]:
        tz = _resolve_tz(self._timezone) or UTC
        local_now = now.astimezone(tz)
        start_local = datetime.combine(local_now.date(), time(0, 0), tzinfo=tz)
        end_local = datetime.combine(
            local_now.date() + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        return start_local.astimezone(UTC), end_local.astimezone(UTC)

    async def tick_owner(self, owner_id: UUID) -> bool:
        now = self._now()
        claim = await self._delivery_store.claim_due(owner_id, self._worker_id, now=now)
        if claim is None:
            return await self._renotify_once(owner_id, now)
        try:
            await self._process_claim(owner_id, claim, now)
        except Exception as exc:  # noqa: BLE001 - any delivery failure must be retried.
            logger.warning("proactive delivery failed: %s", type(exc).__name__)
            await self._delivery_store.fail(
                claim,
                error_code=type(exc).__name__,
                retry_at=now + timedelta(minutes=1),
                now=now,
            )
        return True

    async def _renotify_once(self, owner_id: UUID, now: datetime) -> bool:
        due = await self._notifications.due_renotifications(owner_id, now=now)
        if not due:
            return False
        notification = due[0]
        await self._notifications.bump_renotify(owner_id, notification.id)
        if self._dispatcher is not None:
            await self._dispatcher.deliver(
                owner_id, notification.id, routing=EMERGENCY_ROUTING
            )
        return True

    async def _process_claim(
        self,
        owner_id: UUID,
        claim: ProactiveDeliveryClaim,
        now: datetime,
    ) -> None:
        policy, policy_version = await self._policies.get(owner_id)
        (
            notification_policy,
            notification_policy_version,
        ) = await self._notification_policies.get(owner_id)
        activity = await self._recent_activity.read(
            owner_id,
            since=now - timedelta(minutes=policy.recent_activity_minutes),
        )
        day_start, day_end = self._day_bounds(now)
        daily_count = await self._delivery_store.count_delivered(
            owner_id, since=day_start, until=day_end
        )
        category_count = await self._delivery_store.count_delivered(
            owner_id,
            since=day_start,
            until=day_end,
            category=claim.proposal.category,
        )
        last_delivered_at = await self._delivery_store.last_delivered_at(
            owner_id, category=claim.proposal.category
        )
        duplicate = await self._delivery_store.has_delivered_dedup(
            owner_id, claim.proposal.dedup_key
        )
        resolution = revalidate_proactive_delivery(
            claim.proposal,
            policy=policy,
            notification_policy=notification_policy,
            now=now,
            timezone=self._timezone,
            recent_activity=activity,
            daily_count=daily_count,
            category_count=category_count,
            last_delivered_at=last_delivered_at,
            duplicate=duplicate,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )
        if resolution.decision == "send":
            await self._deliver(owner_id, claim, resolution, now)
        elif resolution.decision == "defer":
            if resolution.next_review_at is None:
                raise ValueError("deferred resolution requires next_review_at")
            await self._delivery_store.defer(
                claim, due_at=resolution.next_review_at, now=now
            )
        else:
            await self._delivery_store.finish(
                claim, resolution=resolution.resolution_code, now=now
            )

    async def _deliver(
        self,
        owner_id: UUID,
        claim: ProactiveDeliveryClaim,
        resolution: ProactiveResolution,
        now: datetime,
    ) -> None:
        proposal = claim.proposal
        if proposal.severity is None or proposal.content is None:
            raise ValueError("proactive send proposal is incomplete")
        notification = await self._notifications.create(
            owner_id,
            NotificationCreate(
                severity=proposal.severity,
                type="proactive",
                source_ref=proposal.rule_id or "proactive",
                summary=proposal.content,
                dedup_key=proposal.dedup_key,
            ),
        )
        if notification.delivered_at is None:
            if resolution.routing.push_allowed and self._dispatcher is not None:
                await self._dispatcher.deliver(
                    owner_id, notification.id, routing=resolution.routing
                )
            else:
                await self._notifications.record_delivery(
                    owner_id,
                    notification.id,
                    channel="inbox",
                    status="sent",
                    provider_id="inbox",
                )
        await self._delivery_store.finish(
            claim,
            resolution=ProactiveResolutionCode.DELIVER,
            notification_id=notification.id,
            now=now,
        )


__all__ = ["ProactiveNotificationWorker"]
