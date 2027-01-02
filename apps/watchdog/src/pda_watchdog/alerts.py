"""Cause-neutral watchdog alert events and signed webhook delivery."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol
from uuid import uuid4

import httpx2
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_watchdog.protocol import (
    ALERT_SIGNATURE_HEADER,
    INSTANCE_ID_PATTERN,
    MIN_SECRET_BYTES,
    ensure_utc_datetime,
    require_https_url,
    sign_body,
)

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 4096

_CAUSE_UNKNOWN_NOTE = (
    "원인 미확인: 호스트 중단과 인터넷·양측 네트워크 경로 제한 중 "
    "어느 쪽인지 이 신호만으로 단정할 수 없습니다."
)


class AlertSeverity(StrEnum):
    CRITICAL = "CRITICAL"
    INFO = "INFO"


class AlertKind(StrEnum):
    FAILURE = "failure"
    RECOVERY = "recovery"


class AlertEvent(BaseModel):
    """Independent alert payload; never contains secret values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    event_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    kind: AlertKind
    severity: AlertSeverity
    instance_id: str = Field(pattern=INSTANCE_ID_PATTERN)
    occurred_at: datetime
    message: str = Field(min_length=1, max_length=2000)
    last_seen: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def _normalize_occurred_at(cls, value: datetime) -> datetime:
        return ensure_utc_datetime(value)

    @field_validator("last_seen")
    @classmethod
    def _normalize_last_seen(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_utc_datetime(value)


class AlertDeliveryResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delivered: bool
    attempts: int = Field(ge=1)
    status_code: int | None = None
    error: str | None = None


class AlertChannel(Protocol):
    async def send(self, event: AlertEvent) -> AlertDeliveryResult: ...


def build_alert_event(
    kind: AlertKind,
    *,
    instance_id: str,
    occurred_at: datetime,
    threshold_seconds: float | None = None,
    last_seen: datetime | None = None,
    event_id: str | None = None,
) -> AlertEvent:
    """Build a failure or recovery alert that never asserts a specific cause."""
    moment = ensure_utc_datetime(occurred_at)
    if kind is AlertKind.FAILURE:
        severity = AlertSeverity.CRITICAL
        duration = (
            f"{threshold_seconds:g}초 동안 " if threshold_seconds is not None else ""
        )
        detail = (
            f"heartbeat 누락: {instance_id}의 heartbeat가 "
            f"{duration}수신되지 않았습니다."
        )
    else:
        severity = AlertSeverity.INFO
        detail = f"heartbeat 복구: {instance_id}의 heartbeat가 다시 수신되었습니다."
    return AlertEvent(
        event_id=event_id or uuid4().hex,
        kind=kind,
        severity=severity,
        instance_id=instance_id,
        occurred_at=moment,
        message=f"{detail} {_CAUSE_UNKNOWN_NOTE}",
        last_seen=last_seen,
    )


def encode_alert_event(event: AlertEvent) -> bytes:
    payload = event.model_dump(mode="json")
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


async def _drain_bounded(
    response: httpx2.Response, limit: int = _MAX_RESPONSE_BYTES
) -> None:
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total >= limit:
                break
    except httpx2.HTTPError:
        return


async def _default_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


class WebhookAlertChannel:
    """POSTs signed alert events to an independent HTTPS webhook with bounded retry."""

    def __init__(
        self,
        url: str,
        secret: bytes,
        *,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        retry_backoff_seconds: float = 0.5,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._url = require_https_url(url)
        if len(secret) < MIN_SECRET_BYTES:
            raise ValueError("alert secret must be at least 32 bytes")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must not be negative")
        self._secret = secret
        self._timeout_seconds = float(timeout_seconds)
        self._max_retries = int(max_retries)
        self._retry_backoff_seconds = float(retry_backoff_seconds)
        self._transport = transport
        self._sleep = sleep or _default_sleep

    async def send(self, event: AlertEvent) -> AlertDeliveryResult:
        body = encode_alert_event(event)
        headers = {
            "Content-Type": "application/json",
            ALERT_SIGNATURE_HEADER: sign_body(self._secret, body),
            "X-PDA-Alert-Id": event.event_id,
            "User-Agent": "pda-watchdog/1",
        }
        max_attempts = self._max_retries + 1
        attempts = 0
        while attempts < max_attempts:
            attempts += 1
            if attempts > 1 and self._retry_backoff_seconds > 0:
                delay = self._retry_backoff_seconds * (2 ** (attempts - 2))
                await self._sleep(delay)
            status: int | None = None
            try:
                async with (
                    httpx2.AsyncClient(
                        transport=self._transport,
                        follow_redirects=False,
                        trust_env=False,
                        timeout=self._timeout_seconds,
                    ) as client,
                    client.stream(
                        "POST", self._url, headers=headers, content=body
                    ) as response,
                ):
                    status = response.status_code
                    await _drain_bounded(response)
            except httpx2.HTTPError, OSError:
                logger.warning(
                    "watchdog_alert_delivery_failed event_id=%s attempt=%s "
                    "error=network",
                    event.event_id,
                    attempts,
                )
                if attempts < max_attempts:
                    continue
                return AlertDeliveryResult(
                    delivered=False, attempts=attempts, error="network_error"
                )
            if status is None:
                return AlertDeliveryResult(
                    delivered=False, attempts=attempts, error="network_error"
                )
            if 200 <= status < 300:
                return AlertDeliveryResult(
                    delivered=True, attempts=attempts, status_code=status
                )
            if status == 429 or status >= 500:
                logger.warning(
                    "watchdog_alert_delivery_failed event_id=%s attempt=%s status=%s",
                    event.event_id,
                    attempts,
                    status,
                )
                if attempts < max_attempts:
                    continue
                return AlertDeliveryResult(
                    delivered=False,
                    attempts=attempts,
                    status_code=status,
                    error=f"http_{status}",
                )
            logger.warning(
                "watchdog_alert_delivery_rejected event_id=%s attempt=%s status=%s",
                event.event_id,
                attempts,
                status,
            )
            return AlertDeliveryResult(
                delivered=False,
                attempts=attempts,
                status_code=status,
                error=f"http_{status}",
            )
        return AlertDeliveryResult(
            delivered=False, attempts=max(attempts, 1), error="failed"
        )


__all__ = [
    "AlertChannel",
    "AlertDeliveryResult",
    "AlertEvent",
    "AlertKind",
    "AlertSeverity",
    "WebhookAlertChannel",
    "build_alert_event",
    "encode_alert_event",
]
