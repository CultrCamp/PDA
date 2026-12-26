"""Webhook notification provider with manual redirect and SSRF re-validation."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urljoin

import httpx2

from pda_notifications.channels.base import (
    DeliveryOutcome,
    DeliveryResult,
    NotificationEnvelope,
)
from pda_notifications.channels.config import ChannelKind, WebhookChannelConfig
from pda_notifications.channels.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
    ValidatedDestination,
)

logger = logging.getLogger(__name__)

_PROVIDER_ID = "webhook"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_RESPONSE_BYTES = 4096


def _result(
    outcome: DeliveryOutcome,
    error_code: str | None = None,
    *,
    recipient_count: int = 0,
) -> DeliveryResult:
    return DeliveryResult(
        outcome=outcome,
        error_code=error_code,
        provider_id=_PROVIDER_ID,
        recipient_count=recipient_count,
    )


def _header_value_safe(value: str, *, max_length: int = 1024) -> bool:
    return (
        bool(value)
        and len(value) <= max_length
        and all(0x20 <= ord(ch) <= 0x7E for ch in value)
    )


async def _drain_bounded(
    response: httpx2.Response, limit: int = _MAX_RESPONSE_BYTES
) -> None:
    """Read at most ``limit`` response bytes and discard them."""
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total >= limit:
                break
    except httpx2.HTTPError:
        return


def _same_origin(first: ValidatedDestination, second: ValidatedDestination) -> bool:
    return (
        first.scheme == second.scheme
        and first.host == second.host
        and first.port == second.port
    )


class WebhookNotificationProvider:
    """POSTs a generic notification payload to an SSRF-validated webhook URL."""

    kind: ChannelKind = "webhook"

    def __init__(
        self,
        config: WebhookChannelConfig,
        *,
        secret: str | None = None,
        validator: SafeDestinationValidator | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout_seconds: float = 10.0,
        max_redirects: int = 3,
    ) -> None:
        self._config = config
        self._secret = secret or None
        self._validator = validator or SafeDestinationValidator()
        self._transport = transport
        self._timeout_seconds = float(timeout_seconds)
        self._max_redirects = max(0, int(max_redirects))

    def _auth_headers(self) -> tuple[dict[str, str], DeliveryResult | None]:
        if self._config.auth_type == "none":
            return {}, None
        if not self._secret:
            return {}, _result("rejected", "webhook_secret_missing")
        if not _header_value_safe(self._secret):
            return {}, _result("rejected", "webhook_secret_invalid")
        if self._config.auth_type == "bearer":
            return {"Authorization": f"Bearer {self._secret}"}, None
        if self._config.auth_type == "header" and self._config.header_name:
            return {self._config.header_name: self._secret}, None
        return {}, _result("rejected", "webhook_config_invalid")

    def _payload(self, event: NotificationEnvelope) -> bytes:
        payload: dict[str, Any] = {
            "type": "pda.notification",
            "notification_id": str(event.notification_id),
            "severity": event.severity,
            "notification_type": event.type,
            "deep_link": event.deep_link,
            "created_at": event.created_at.isoformat(),
            "dedup_key": event.dedup_key,
        }
        if self._config.include_summary and event.summary is not None:
            payload["summary"] = event.summary
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )

    async def send(self, event: NotificationEnvelope) -> DeliveryResult:
        config = self._config
        if not config.url:
            return _result("rejected", "webhook_not_configured")
        if not _header_value_safe(event.dedup_key, max_length=500):
            return _result("rejected", "webhook_invalid_request")
        auth_headers, auth_error = self._auth_headers()
        if auth_error is not None:
            return auth_error

        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": event.dedup_key,
            "X-PDA-Notification-Id": str(event.notification_id),
            "User-Agent": "pda-notifications/0.3",
            **auth_headers,
        }
        body = self._payload(event)
        auth_configured = bool(auth_headers)
        current_url = config.url
        previous_destination: ValidatedDestination | None = None

        for hop in range(self._max_redirects + 1):
            try:
                destination = await self._validator.validate_url(
                    current_url,
                    allow_private_network=config.allow_private_network,
                )
            except UnsafeDestinationError as exc:
                if hop == 0:
                    logger.warning("webhook_notification_rejected code=%s", exc.code)
                    return _result("rejected", exc.code)
                logger.warning("webhook_notification_rejected code=redirect_blocked")
                return _result("rejected", "redirect_blocked")

            if previous_destination is not None:
                if (
                    previous_destination.scheme == "https"
                    and destination.scheme == "http"
                ):
                    return _result("rejected", "redirect_blocked")
                if auth_configured and not _same_origin(
                    previous_destination, destination
                ):
                    return _result("rejected", "redirect_blocked")

            transport = self._transport
            if transport is None:
                transport = PinnedTransport(
                    pinned_ip=destination.pinned_ip,
                    host=destination.host,
                    port=destination.port,
                )
            request_url = destination.url or current_url
            try:
                async with (
                    httpx2.AsyncClient(
                        transport=transport,
                        follow_redirects=False,
                        trust_env=False,
                        timeout=self._timeout_seconds,
                    ) as client,
                    client.stream(
                        "POST",
                        request_url,
                        headers=headers,
                        content=body,
                    ) as response,
                ):
                    status = response.status_code
                    location = response.headers.get("location")
                    await _drain_bounded(response)
            except httpx2.ConnectTimeout:
                logger.warning("webhook_notification_failed code=webhook_timeout")
                return _result("timeout", "webhook_timeout")
            except httpx2.PoolTimeout:
                logger.warning("webhook_notification_failed code=webhook_timeout")
                return _result("timeout", "webhook_timeout")
            except httpx2.TimeoutException:
                logger.warning(
                    "webhook_notification_failed code=webhook_outcome_unknown"
                )
                return _result("unknown", "webhook_outcome_unknown")
            except httpx2.ConnectError:
                logger.warning("webhook_notification_failed code=webhook_network_error")
                return _result("failed", "webhook_network_error")
            except httpx2.HTTPError:
                logger.warning(
                    "webhook_notification_failed code=webhook_outcome_unknown"
                )
                return _result("unknown", "webhook_outcome_unknown")

            if status in _REDIRECT_STATUSES:
                if hop >= self._max_redirects:
                    return _result("rejected", "redirect_blocked")
                if location is None or not location.strip():
                    return _result("rejected", "webhook_redirect_invalid")
                next_url = urljoin(request_url, location.strip())
                previous_destination = destination
                current_url = next_url
                continue

            if 200 <= status < 300:
                return _result("sent", recipient_count=1)
            if status in {408, 425, 429} or status >= 500:
                logger.warning(
                    "webhook_notification_failed code=webhook_http_%s", status
                )
                return _result("failed", f"webhook_http_{status}")
            logger.warning("webhook_notification_rejected code=webhook_http_%s", status)
            return _result("rejected", f"webhook_http_{status}")

        return _result("rejected", "redirect_blocked")


__all__ = ["WebhookNotificationProvider"]
