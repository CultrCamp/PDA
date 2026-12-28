"""Web Push delivery dispatcher with VAPID signing and permanent-failure handling."""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from typing import cast
from uuid import UUID

import httpx2

from pda_notifications.channels.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
)
from pda_notifications.model import DeliveryStatus, PushSubscription
from pda_notifications.policy import RoutingDecision
from pda_notifications.service import (
    PERMANENT_PUSH_STATUSES,
    NotificationService,
    build_push_payload,
)
from pda_notifications.webpush import (
    VapidKeys,
    build_vapid_headers,
    encrypt_payload,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SubscriptionKeys:
    public_key: bytes
    auth_secret: bytes


@dataclass(frozen=True, slots=True)
class PushOutcome:
    sent: int = 0
    failed: int = 0
    deactivated: int = 0
    timeout: int = 0


def _decode_b64url(value: str) -> bytes:
    if not value or not value.strip():
        raise ValueError("empty key")
    padding = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + padding)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid base64url key") from exc


def build_subscription_keys(p256dh: str, auth: str) -> SubscriptionKeys:
    public_key = _decode_b64url(p256dh)
    auth_secret = _decode_b64url(auth)
    if len(public_key) != 65 or public_key[0] != 0x04:
        raise ValueError("invalid p256dh public key")
    if len(auth_secret) != 16:
        raise ValueError("invalid auth secret")
    return SubscriptionKeys(public_key=public_key, auth_secret=auth_secret)


class PushDispatcher:
    """Sends generic-payload Web Push notifications to active subscriptions."""

    def __init__(
        self,
        service: NotificationService,
        *,
        vapid: VapidKeys | None,
        subject: str,
        transport: httpx2.AsyncBaseTransport | None = None,
        validator: SafeDestinationValidator | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._service = service
        self._vapid = vapid
        self._subject = subject
        self._transport = transport
        self._validator = validator or SafeDestinationValidator()
        self._timeout_seconds = timeout_seconds

    @property
    def configured(self) -> bool:
        return self._vapid is not None

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        if self._vapid is None:
            return PushOutcome()
        notification = await self._service.get(owner_id, notification_id)
        if routing is None:
            routing = self._service.routing(notification.severity)
        elif routing.severity != notification.severity:
            raise ValueError("routing severity does not match notification severity")
        if not routing.push_allowed:
            return PushOutcome()
        subscriptions = await self._service.active_subscriptions(owner_id)
        if not subscriptions:
            return PushOutcome()
        payload = build_push_payload(notification)
        import json

        body_plaintext = json.dumps(
            payload, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")

        sent = failed = deactivated = timeout = 0
        for subscription in subscriptions:
            result = await self._send_one(subscription, body_plaintext)
            status, error = result
            if status == "sent":
                sent += 1
                await self._service.record_subscription_success(
                    owner_id, subscription.id
                )
            elif status == "rejected":
                failed += 1
                if error in {"gone", "not_found"}:
                    deactivated += 1
            else:
                failed += 1
                if status == "timeout":
                    timeout += 1
            await self._service.record_delivery(
                owner_id,
                notification_id,
                channel="push",
                destination_ref=str(subscription.id),
                status=cast(DeliveryStatus, status),
                provider_id=subscription.device_id,
                error=error,
            )
        return PushOutcome(
            sent=sent, failed=failed, deactivated=deactivated, timeout=timeout
        )

    async def _send_one(
        self,
        subscription: PushSubscription,
        plaintext: bytes,
    ) -> tuple[str, str | None]:
        assert self._vapid is not None
        try:
            dest = await self._validator.validate_url(
                subscription.endpoint, allow_private_network=False
            )
        except UnsafeDestinationError:
            await self._service.record_subscription_failure(
                subscription.owner_id,
                subscription.id,
                status_code=None,
                error="endpoint_blocked",
            )
            return "rejected", "endpoint_blocked"
        try:
            keys = build_subscription_keys(subscription.p256dh, subscription.auth)
            headers = build_vapid_headers(
                self._vapid,
                endpoint=subscription.endpoint,
                subject=self._subject,
            )
            headers = {
                **headers,
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
            }
            body = encrypt_payload(
                plaintext,
                receiver_public_key=keys.public_key,
                receiver_auth_secret=keys.auth_secret,
            )
        except ValueError:
            await self._service.record_subscription_failure(
                subscription.owner_id,
                subscription.id,
                status_code=None,
                error="invalid_subscription",
            )
            return "rejected", "invalid_subscription"

        transport = self._transport
        if transport is None:
            transport = PinnedTransport(
                pinned_ip=dest.pinned_ip,
                host=dest.host,
                port=dest.port,
            )
        destination_url = dest.url
        assert destination_url is not None

        try:
            async with httpx2.AsyncClient(
                transport=transport,
                timeout=self._timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = await client.post(
                    destination_url,
                    headers=headers,
                    content=body,
                    follow_redirects=False,
                )
        except httpx2.TimeoutException:
            await self._service.record_subscription_failure(
                subscription.owner_id,
                subscription.id,
                status_code=None,
                error="timeout",
            )
            return "timeout", "timeout"
        except httpx2.HTTPError:
            await self._service.record_subscription_failure(
                subscription.owner_id,
                subscription.id,
                status_code=None,
                error="network_error",
            )
            return "failed", "network_error"

        status_code = response.status_code
        if 200 <= status_code < 300:
            return "sent", None
        error = (
            "gone"
            if status_code == 410
            else "not_found"
            if status_code == 404
            else f"http_{status_code}"
        )
        await self._service.record_subscription_failure(
            subscription.owner_id,
            subscription.id,
            status_code=status_code,
            error=error,
        )
        if status_code in PERMANENT_PUSH_STATUSES:
            return "rejected", error
        return "failed", error
