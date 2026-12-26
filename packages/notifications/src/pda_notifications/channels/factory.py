"""Factory that builds a channel provider from a stored channel record."""

from __future__ import annotations

from typing import Any

import httpx2

from pda_notifications.channels.base import NotificationProvider
from pda_notifications.channels.config import (
    MqttChannelConfig,
    NotificationChannelNotConfigured,
    NotificationChannelRecord,
    SmtpChannelConfig,
    WebhookChannelConfig,
)
from pda_notifications.channels.mqtt import MqttNotificationProvider
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.smtp import SmtpNotificationProvider
from pda_notifications.channels.webhook import WebhookNotificationProvider


def build_provider(
    record: NotificationChannelRecord,
    *,
    secret: str | None = None,
    validator: SafeDestinationValidator | None = None,
    timeout_seconds: float = 10.0,
    smtp_socket_factory: Any = None,
    smtp_connection_factory: Any = None,
    webhook_transport: httpx2.AsyncBaseTransport | None = None,
    mqtt_connector: Any = None,
) -> NotificationProvider:
    if record.kind == "smtp":
        if not isinstance(record.config, SmtpChannelConfig):
            raise NotificationChannelNotConfigured(record.kind)
        return SmtpNotificationProvider(
            record.config,
            password=secret,
            validator=validator,
            socket_factory=smtp_socket_factory,
            connection_factory=smtp_connection_factory,
            timeout_seconds=timeout_seconds,
        )
    if record.kind == "webhook":
        if not isinstance(record.config, WebhookChannelConfig):
            raise NotificationChannelNotConfigured(record.kind)
        return WebhookNotificationProvider(
            record.config,
            secret=secret,
            validator=validator,
            transport=webhook_transport,
            timeout_seconds=timeout_seconds,
        )
    if record.kind == "mqtt":
        if not isinstance(record.config, MqttChannelConfig):
            raise NotificationChannelNotConfigured(record.kind)
        return MqttNotificationProvider(
            record.config,
            password=secret,
            validator=validator,
            connector=mqtt_connector,
            timeout_seconds=timeout_seconds,
        )
    raise NotificationChannelNotConfigured(str(record.kind))


__all__ = ["build_provider"]
