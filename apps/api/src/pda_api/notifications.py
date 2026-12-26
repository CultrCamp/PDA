"""Notification inbox, policy settings, Web Push subscriptions, and test delivery (FR-09/13/18).

Durable inbox state is the source of truth. Realtime streams receive
``notification.created/read/ack`` hints from an in-process hub; reconnecting
clients catch up through ``GET /api/v1/notifications``.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, time
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pda_mail.sidechannel import SidechannelMailDispatcher, SidechannelMailOutcome
from pda_notifications.model import (
    DeliveryRecord,
    Notification,
    NotificationCreate,
    NotificationPage,
    PushSubscription,
    PushSubscriptionInput,
    validate_deep_link,
)
from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    Severity,
)
from pda_notifications.push import PushDispatcher, build_subscription_keys
from pda_notifications.service import NotificationService
from pda_notifications.store import (
    InMemoryNotificationStore,
    NotificationConflict,
    NotificationMissing,
)
from pda_notifications.webpush import VapidKeys

logger = logging.getLogger(__name__)


class NotificationEventHub:
    """In-memory fan-out of transient notification hints per owner."""

    def __init__(self) -> None:
        self._subscriptions: dict[UUID, list[_HubSubscription]] = {}

    def subscribe(self, owner_id: UUID) -> _HubSubscription:
        subscription = _HubSubscription()
        self._subscriptions.setdefault(owner_id, []).append(subscription)
        return subscription

    def unsubscribe(self, owner_id: UUID, subscription: _HubSubscription) -> None:
        subscriptions = self._subscriptions.get(owner_id)
        if not subscriptions:
            return
        with suppress(ValueError):
            subscriptions.remove(subscription)
        if not subscriptions:
            self._subscriptions.pop(owner_id, None)

    def publish(self, owner_id: UUID, event: dict[str, Any]) -> None:
        for subscription in list(self._subscriptions.get(owner_id, ())):
            subscription.push(event)


class _HubSubscription:
    def __init__(self) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=256)
        self._wakeup = asyncio.Event()

    def push(self, event: dict[str, Any]) -> None:
        self._events.append(event)
        self._wakeup.set()

    def drain(self) -> list[dict[str, Any]]:
        self._wakeup.clear()
        items = list(self._events)
        self._events.clear()
        return items

    async def wait(self, timeout: float) -> None:
        if self._events:
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(self._wakeup.wait(), timeout=timeout)


def notification_event(
    owner_id: UUID,
    kind: str,
    notification: Notification,
    *,
    trace_id: UUID | None = None,
) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "schema_version": 1,
        "type": kind,
        "occurred_at": datetime.now(UTC).isoformat(),
        "trace_id": str(trace_id if trace_id is not None else uuid4()),
        "stream_id": str(owner_id),
        "seq": 0,
        "payload": {
            "notification_id": str(notification.id),
            "severity": notification.severity,
            "status": notification.status,
            "deep_link": notification.deep_link,
        },
    }


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuietHoursInput(_Input):
    enabled: bool = False
    start: str = "22:00"
    end: str = "07:00"


class NotificationPolicyInput(_Input):
    expected_version: int = Field(ge=0)
    quiet_hours: QuietHoursInput = Field(default_factory=QuietHoursInput)
    quiet_exempt: list[Severity] = ["CRITICAL", "HIGH"]
    renotify_seconds: int = Field(default=300, ge=30, le=86400)
    renotify_limit: int = Field(default=3, ge=0, le=20)
    push_opt_in: list[Severity] = []


class NotificationPolicyView(_Input):
    quiet_hours: QuietHours
    quiet_exempt: list[Severity]
    renotify_seconds: int
    renotify_limit: int
    push_opt_in: list[Severity]
    version: int


class PushSubscriptionView(_Input):
    id: UUID
    device_id: str
    endpoint: str
    active: bool
    last_error: str | None
    failure_count: int
    created_at: datetime
    updated_at: datetime


class PushSubscriptionPage(_Input):
    items: list[PushSubscriptionView]


class VapidView(_Input):
    public_key: str
    configured: bool


class NotificationDetail(_Input):
    notification: Notification
    deliveries: list[DeliveryRecord]
    routing: RoutingDecision


class NotificationTestInput(_Input):
    severity: Severity = "NORMAL"
    summary: str = Field(default="테스트 알림입니다.", min_length=1, max_length=2000)
    deep_link: str | None = None
    mail_account_id: UUID | None = None
    mail_to: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _mail_delivery_pair(self) -> NotificationTestInput:
        if (self.mail_account_id is None) != (not self.mail_to):
            raise ValueError("mail_account_id and mail_to must be provided together")
        return self


class NotificationTestResult(_Input):
    notification: Notification
    routing: RoutingDecision
    push: dict[str, int]
    mail: SidechannelMailOutcome | None = None


class NotificationMailUnavailable(RuntimeError):
    """Sidechannel mail delivery was requested but is not configured."""


def _parse_time(value: str) -> time:
    hours, minutes = value.split(":", 1)
    return time(int(hours), int(minutes))


def _policy_from_input(body: NotificationPolicyInput) -> NotificationPolicy:
    return NotificationPolicy(
        quiet_hours=QuietHours(
            enabled=body.quiet_hours.enabled,
            start=_parse_time(body.quiet_hours.start),
            end=_parse_time(body.quiet_hours.end),
        ),
        quiet_exempt=frozenset(body.quiet_exempt),
        renotify_seconds=body.renotify_seconds,
        renotify_limit=body.renotify_limit,
        push_opt_in=frozenset(body.push_opt_in),
    )


def _policy_view(policy: NotificationPolicy, version: int) -> NotificationPolicyView:
    return NotificationPolicyView(
        quiet_hours=policy.quiet_hours,
        quiet_exempt=sorted(policy.quiet_exempt),
        renotify_seconds=policy.renotify_seconds,
        renotify_limit=policy.renotify_limit,
        push_opt_in=sorted(policy.push_opt_in),
        version=version,
    )


def _subscription_view(subscription: PushSubscription) -> PushSubscriptionView:
    return PushSubscriptionView(
        id=subscription.id,
        device_id=subscription.device_id,
        endpoint=subscription.endpoint,
        active=subscription.active,
        last_error=subscription.last_error,
        failure_count=subscription.failure_count,
        created_at=subscription.created_at,
        updated_at=subscription.updated_at,
    )


class NotificationPolicyStore:
    """Minimal in-memory policy store used when no durable policy store is injected."""

    def __init__(self) -> None:
        self._policies: dict[UUID, tuple[NotificationPolicy, int]] = {}
        self._lock = asyncio.Lock()

    async def get(self, owner_id: UUID) -> tuple[NotificationPolicy, int]:
        return self._policies.get(owner_id, (NotificationPolicy(), 0))

    async def set(
        self,
        owner_id: UUID,
        policy: NotificationPolicy,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[NotificationPolicy, int]:
        del now
        async with self._lock:
            _current, version = self._policies.get(owner_id, (NotificationPolicy(), 0))
            if version != expected_version:
                raise NotificationConflict("notification_policy_conflict")
            next_version = version + 1
            self._policies[owner_id] = (policy, next_version)
            return policy, next_version


def install_notifications(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    hub = NotificationEventHub()
    app.state.notification_hub = hub
    app.state.notification_policy_store = NotificationPolicyStore()

    def service(request: Request) -> NotificationService:
        value = getattr(request.app.state, "notifications", None)
        if isinstance(value, NotificationService):
            return value
        store = getattr(request.app.state, "notification_store", None)
        if store is None:
            store = InMemoryNotificationStore()
            request.app.state.notification_store = store
        value = NotificationService(store)
        request.app.state.notifications = value
        return value

    def policy_store(request: Request) -> Any:
        return request.app.state.notification_policy_store

    def dispatcher(request: Request) -> PushDispatcher | None:
        value = getattr(request.app.state, "push_dispatcher", None)
        return value if isinstance(value, PushDispatcher) else None

    def sidechannel_mail(request: Request) -> SidechannelMailDispatcher | None:
        value = getattr(request.app.state, "sidechannel_mail", None)
        return value if isinstance(value, SidechannelMailDispatcher) else None

    def vapid_keys(request: Request) -> VapidKeys | None:
        value = getattr(request.app.state, "vapid_keys", None)
        return value if isinstance(value, VapidKeys) else None

    def vapid_subject(request: Request) -> str:
        value = getattr(request.app.state, "vapid_subject", None)
        return value if isinstance(value, str) else "mailto:owner@example.invalid"

    async def apply_policy(request: Request, owner_id: UUID) -> NotificationPolicy:
        policy, _version = await policy_store(request).get(owner_id)
        service(request).set_policy(policy)
        return policy

    def error_response(request: Request, status: int, code: str, message: str):
        from fastapi.responses import JSONResponse

        from pda_api.main import Error

        trace_id = getattr(request.state, "trace_id", uuid4())
        body = Error(code=code, message=message, trace_id=trace_id)
        return JSONResponse(body.model_dump(mode="json"), status_code=status)

    @app.exception_handler(NotificationMissing)
    async def notification_missing(request: Request, _exc: NotificationMissing):
        return error_response(
            request, 404, "not_found", "요청한 항목을 찾을 수 없습니다."
        )

    @app.exception_handler(NotificationConflict)
    async def notification_conflict(request: Request, _exc: NotificationConflict):
        return error_response(
            request,
            409,
            "notification_policy_conflict",
            "알림 설정 버전을 확인해 주세요.",
        )

    @app.exception_handler(NotificationMailUnavailable)
    async def notification_mail_unavailable(
        request: Request, _exc: NotificationMailUnavailable
    ):
        return error_response(
            request,
            503,
            "mail_unavailable",
            "메일 발송 경로를 사용할 수 없습니다.",
        )

    Owner = Annotated[UUID, Depends(authorize)]

    @app.get("/api/v1/notifications")
    async def list_notifications(
        request: Request,
        owner_id: Owner,
        status: Literal["unread", "read", "acked"] | None = None,
        severity: Severity | None = None,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> NotificationPage:
        await apply_policy(request, owner_id)
        items = await service(request).list_notifications(
            owner_id,
            status=status,
            severity=severity,
            after=after,
            limit=limit + 1,
        )
        has_more = len(items) > limit
        page = items[:limit]
        return NotificationPage(
            items=page,
            next_cursor=after + limit if has_more else None,
        )

    @app.get("/api/v1/notifications/{notification_id}")
    async def notification_detail(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> NotificationDetail:
        await apply_policy(request, owner_id)
        svc = service(request)
        notification = await svc.get(owner_id, notification_id)
        return NotificationDetail(
            notification=notification,
            deliveries=await svc.list_deliveries(owner_id, notification_id),
            routing=svc.routing(notification.severity),
        )

    @app.post("/api/v1/notifications/{notification_id}/read")
    async def mark_notification_read(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> Notification:
        await apply_policy(request, owner_id)
        updated = await service(request).mark_read(owner_id, notification_id)
        hub.publish(
            owner_id,
            notification_event(
                owner_id,
                "notification.read",
                updated,
                trace_id=getattr(request.state, "trace_id", None),
            ),
        )
        return updated

    @app.post("/api/v1/notifications/{notification_id}/ack")
    async def ack_notification(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> Notification:
        await apply_policy(request, owner_id)
        updated = await service(request).ack(owner_id, notification_id)
        hub.publish(
            owner_id,
            notification_event(
                owner_id,
                "notification.ack",
                updated,
                trace_id=getattr(request.state, "trace_id", None),
            ),
        )
        return updated

    @app.get("/api/v1/settings/notifications")
    async def notification_policy(
        request: Request, owner_id: Owner
    ) -> NotificationPolicyView:
        policy, version = await policy_store(request).get(owner_id)
        service(request).set_policy(policy)
        return _policy_view(policy, version)

    @app.put("/api/v1/settings/notifications")
    async def set_notification_policy(
        request: Request, body: NotificationPolicyInput, owner_id: Owner
    ) -> NotificationPolicyView:
        policy = _policy_from_input(body)
        saved, version = await policy_store(request).set(
            owner_id,
            policy,
            expected_version=body.expected_version,
            now=datetime.now(UTC),
        )
        service(request).set_policy(saved)
        return _policy_view(saved, version)

    @app.get("/api/v1/push/vapid")
    async def push_vapid(request: Request, owner_id: Owner) -> VapidView:
        import base64

        del owner_id
        keys = vapid_keys(request)
        if keys is None:
            return VapidView(public_key="", configured=False)
        public = base64.urlsafe_b64encode(keys.public_key).rstrip(b"=").decode("ascii")
        return VapidView(public_key=public, configured=True)

    @app.get("/api/v1/push/subscriptions")
    async def list_push_subscriptions(
        request: Request, owner_id: Owner
    ) -> PushSubscriptionPage:
        items = await service(request).list_subscriptions(owner_id)
        return PushSubscriptionPage(items=[_subscription_view(item) for item in items])

    @app.post("/api/v1/push/subscriptions", status_code=201)
    async def subscribe_push(
        request: Request, body: PushSubscriptionInput, owner_id: Owner
    ) -> PushSubscriptionView:
        from starlette.exceptions import HTTPException

        try:
            build_subscription_keys(body.p256dh, body.auth)
        except ValueError:
            raise HTTPException(422) from None
        saved = await service(request).subscribe(owner_id, body)
        return _subscription_view(saved)

    @app.post("/api/v1/push/subscriptions/rotate")
    async def rotate_push_subscription(
        request: Request, body: PushSubscriptionInput, owner_id: Owner
    ) -> PushSubscriptionView:
        """Replace the stored endpoint/keys for a device (browser re-subscribe)."""
        from starlette.exceptions import HTTPException

        try:
            build_subscription_keys(body.p256dh, body.auth)
        except ValueError:
            raise HTTPException(422) from None
        saved = await service(request).subscribe(owner_id, body)
        return _subscription_view(saved)

    @app.delete("/api/v1/push/subscriptions/{subscription_id}")
    async def delete_push_subscription(
        request: Request, subscription_id: UUID, owner_id: Owner
    ) -> dict[str, bool]:
        await service(request).delete_subscription(owner_id, subscription_id)
        return {"deleted": True}

    @app.post("/api/v1/notifications/test", status_code=201)
    async def send_test_notification(
        request: Request, body: NotificationTestInput, owner_id: Owner
    ) -> NotificationTestResult:
        await apply_policy(request, owner_id)
        from starlette.exceptions import HTTPException

        try:
            validate_deep_link(body.deep_link)
        except ValueError:
            raise HTTPException(422) from None
        mail_dispatcher = sidechannel_mail(request)
        if body.mail_account_id is not None and mail_dispatcher is None:
            raise NotificationMailUnavailable
        svc = service(request)
        notification = await svc.create(
            owner_id,
            NotificationCreate(
                severity=body.severity,
                type="notification.test",
                source_ref=f"test:{uuid4()}",
                summary=body.summary,
                dedup_key=f"test:{uuid4()}",
                deep_link=body.deep_link,
            ),
        )
        routing = svc.routing(notification.severity)
        hub.publish(
            owner_id,
            notification_event(
                owner_id,
                "notification.created",
                notification,
                trace_id=getattr(request.state, "trace_id", None),
            ),
        )
        push_counts = {"sent": 0, "failed": 0, "deactivated": 0}
        dispatcher_instance = dispatcher(request)
        if dispatcher_instance is not None:
            outcome = await dispatcher_instance.deliver(owner_id, notification.id)
            push_counts = {
                "sent": outcome.sent,
                "failed": outcome.failed,
                "deactivated": outcome.deactivated,
            }
            notification = await svc.get(owner_id, notification.id)
        mail_outcome = None
        if mail_dispatcher is not None and body.mail_account_id is not None:
            mail_outcome = await mail_dispatcher.deliver(
                owner_id,
                notification.id,
                account_id=body.mail_account_id,
                recipients=body.mail_to,
                subject=f"[PDA] {notification.severity} 알림",
                body=notification.summary,
                correlation_id=getattr(request.state, "trace_id", None),
            )
            notification = await svc.get(owner_id, notification.id)
        return NotificationTestResult(
            notification=notification,
            routing=routing,
            push=push_counts,
            mail=mail_outcome,
        )

    @app.get("/api/v1/notifications/{notification_id}/deliveries")
    async def notification_deliveries(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> list[DeliveryRecord]:
        await apply_policy(request, owner_id)
        return await service(request).list_deliveries(owner_id, notification_id)
