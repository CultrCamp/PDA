"""Notification inbox, policy settings, Web Push subscriptions, and test delivery (FR-09/13/18).

Durable inbox state is the source of truth. Notification transitions append
``notification.created/read/ack`` events to the owner realtime event stream in
the same transaction; reconnecting clients catch up through
``GET /api/v1/notifications``.
"""

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mail.sidechannel import SidechannelMailDispatcher, SidechannelMailOutcome
from pda_notifications.channels.config import ChannelKind
from pda_notifications.delivery import NotificationDeliveryOrchestrator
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
    TimezoneSource,
)
from pda_notifications.push import PushDispatcher, build_subscription_keys
from pda_notifications.service import NotificationService
from pda_notifications.store import (
    InMemoryNotificationStore,
    NotificationConflict,
    NotificationMissing,
)
from pda_notifications.webpush import VapidKeys
from pda_persistence.i18n import translate_server_message
from pda_persistence.notifications import NotificationUnavailable
from pda_persistence.server_timezone import ServerTimezoneResolver

logger = logging.getLogger(__name__)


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
    summary: str | None = Field(default=None, min_length=1, max_length=2000)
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
    scheduled_channels: list[ChannelKind] = Field(default_factory=list)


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
    app.state.notification_policy_store = NotificationPolicyStore()

    def service(request: Request) -> NotificationService:
        value = getattr(request.app.state, "notifications", None)
        if isinstance(value, NotificationService):
            return value
        store = getattr(request.app.state, "notification_store", None)
        if store is None:
            store = InMemoryNotificationStore()
            request.app.state.notification_store = store
        resolver = getattr(request.app.state, "server_timezone_resolver", None)
        timezone: TimezoneSource = None
        if isinstance(resolver, ServerTimezoneResolver):

            def live_timezone() -> ZoneInfo | None:
                return resolver.zoneinfo if resolver.initialized else None

            timezone = live_timezone
        value = NotificationService(store, timezone=timezone)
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

    def notification_orchestrator(
        request: Request,
    ) -> NotificationDeliveryOrchestrator | None:
        value = getattr(request.app.state, "notification_orchestrator", None)
        return value if isinstance(value, NotificationDeliveryOrchestrator) else None

    def vapid_keys(request: Request) -> VapidKeys | None:
        value = getattr(request.app.state, "vapid_keys", None)
        return value if isinstance(value, VapidKeys) else None

    def vapid_subject(request: Request) -> str:
        value = getattr(request.app.state, "vapid_subject", None)
        return value if isinstance(value, str) else "mailto:owner@example.invalid"

    async def apply_policy(request: Request, owner_id: UUID) -> NotificationPolicy:
        policy, _version = await policy_store(request).get(owner_id)
        service(request).set_policy(policy)
        orchestrator = notification_orchestrator(request)
        if orchestrator is not None:
            orchestrator.service.set_policy(policy)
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
            request,
            404,
            "not_found",
            translate_server_message(
                "notifications.not_found", current_locale(request.app)
            ),
        )

    @app.exception_handler(NotificationConflict)
    async def notification_conflict(request: Request, _exc: NotificationConflict):
        return error_response(
            request,
            409,
            "notification_policy_conflict",
            translate_server_message(
                "notifications.policy_version_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(NotificationMailUnavailable)
    async def notification_mail_unavailable(
        request: Request, _exc: NotificationMailUnavailable
    ):
        return error_response(
            request,
            503,
            "mail_unavailable",
            translate_server_message(
                "notifications.mail_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(NotificationUnavailable)
    async def notification_unavailable(request: Request, exc: NotificationUnavailable):
        exception_class, reason = classify_exception(exc)
        logger.error(
            "notification_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            getattr(request.state, "trace_id", None),
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error_response(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "notifications.storage_unavailable", current_locale(request.app)
            ),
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
        return await service(request).mark_read(
            owner_id,
            notification_id,
            trace_id=getattr(request.state, "trace_id", None),
        )

    @app.post("/api/v1/notifications/{notification_id}/ack")
    async def ack_notification(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> Notification:
        await apply_policy(request, owner_id)
        return await service(request).ack(
            owner_id,
            notification_id,
            trace_id=getattr(request.state, "trace_id", None),
        )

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
        locale = current_locale(request.app)
        summary = (
            body.summary
            if body.summary is not None
            else translate_server_message("notifications.test_summary", locale)
        )
        svc = service(request)
        notification = await svc.create(
            owner_id,
            NotificationCreate(
                severity=body.severity,
                type="notification.test",
                source_ref=f"test:{uuid4()}",
                summary=summary,
                dedup_key=f"test:{uuid4()}",
                deep_link=body.deep_link,
            ),
            trace_id=getattr(request.state, "trace_id", None),
        )
        routing = svc.routing(notification.severity)
        push_counts = {"sent": 0, "failed": 0, "deactivated": 0}
        dispatcher_instance = dispatcher(request)
        if dispatcher_instance is not None:
            outcome = await dispatcher_instance.deliver(
                owner_id, notification.id, routing=routing
            )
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
                subject=translate_server_message(
                    "notifications.email_subject",
                    locale,
                    severity=notification.severity,
                ),
                body=notification.summary,
                correlation_id=getattr(request.state, "trace_id", None),
            )
            notification = await svc.get(owner_id, notification.id)
        scheduled_channels: list[ChannelKind] = []
        orchestrator = notification_orchestrator(request)
        if orchestrator is not None:
            scheduled_channels = await orchestrator.schedule_after_push(
                owner_id,
                notification.id,
                push_sent=push_counts["sent"],
                trace_id=getattr(request.state, "trace_id", None),
            )
        return NotificationTestResult(
            notification=notification,
            routing=routing,
            push=push_counts,
            mail=mail_outcome,
            scheduled_channels=scheduled_channels,
        )

    @app.get("/api/v1/notifications/{notification_id}/deliveries")
    async def notification_deliveries(
        request: Request, notification_id: UUID, owner_id: Owner
    ) -> list[DeliveryRecord]:
        await apply_policy(request, owner_id)
        return await service(request).list_deliveries(owner_id, notification_id)
