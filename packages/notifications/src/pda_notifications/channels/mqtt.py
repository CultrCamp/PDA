"""MQTT 3.1.1 notification provider with QoS 1 acknowledgement handling."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from uuid import uuid4

from pda_notifications.channels.base import (
    DeliveryOutcome,
    DeliveryResult,
    NotificationEnvelope,
)
from pda_notifications.channels.config import ChannelKind, MqttChannelConfig
from pda_notifications.channels.mqtt_wire import (
    PACKET_CONNACK,
    PACKET_PUBACK,
    MqttProtocolError,
    decode_connack,
    decode_puback,
    encode_connect,
    encode_disconnect,
    encode_publish,
    read_packet,
    write_packet,
)
from pda_notifications.channels.safe_destination import (
    SafeDestinationValidator,
    UnsafeDestinationError,
    open_pinned_stream,
)

logger = logging.getLogger(__name__)

_PROVIDER_ID = "mqtt"

type StreamConnector = Callable[
    ..., Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
]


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


def _map_connack(return_code: int) -> DeliveryResult:
    if return_code in {4, 5}:
        return _result("rejected", "mqtt_auth_failed")
    if return_code == 3:
        return _result("failed", "mqtt_unavailable")
    return _result("rejected", "mqtt_rejected")


class MqttNotificationProvider:
    """Publishes a notification payload to an SSRF-validated MQTT broker."""

    kind: ChannelKind = "mqtt"

    def __init__(
        self,
        config: MqttChannelConfig,
        *,
        password: str | None = None,
        validator: SafeDestinationValidator | None = None,
        connector: StreamConnector | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._config = config
        self._password = password or None
        self._validator = validator or SafeDestinationValidator()
        self._connector = connector
        self._timeout_seconds = float(timeout_seconds)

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
        if not config.host or not config.topic:
            return _result("rejected", "mqtt_not_configured")
        if self._password and not config.username:
            return _result("rejected", "mqtt_config_invalid")
        has_credentials = bool(config.username or self._password)
        try:
            destination = await self._validator.validate_host(
                config.host,
                config.port,
                kind="mqtt",
                allow_private_network=config.allow_private_network,
                tls=config.tls,
                has_credentials=has_credentials,
            )
        except UnsafeDestinationError as exc:
            logger.warning("mqtt_notification_rejected code=mqtt_%s", exc.code)
            return _result("rejected", f"mqtt_{exc.code}")

        client_id = config.client_id or f"pda-{uuid4().hex[:20]}"
        payload = self._payload(event)
        connector = self._connector or open_pinned_stream
        writer: asyncio.StreamWriter | None = None
        phase = "connect"
        try:
            async with asyncio.timeout(self._timeout_seconds):
                reader, writer = await connector(
                    host=config.host,
                    pinned_ip=destination.pinned_ip,
                    port=destination.port,
                    tls=config.tls,
                    timeout=self._timeout_seconds,
                )
                await write_packet(
                    writer,
                    encode_connect(
                        client_id=client_id,
                        username=config.username,
                        password=self._password,
                        keepalive=30,
                        clean_session=True,
                    ),
                )
                connack = await read_packet(reader)
                if connack.packet_type != PACKET_CONNACK or connack.flags != 0:
                    return _result("failed", "mqtt_protocol_error")
                _session_present, return_code = decode_connack(connack.payload)
                if return_code != 0:
                    result = _map_connack(return_code)
                    logger.warning(
                        "mqtt_notification_failed code=%s", result.error_code
                    )
                    return result

                phase = "publish"
                packet_id = 1 if config.qos == 1 else None
                await write_packet(
                    writer,
                    encode_publish(
                        topic=config.topic,
                        payload=payload,
                        qos=config.qos,
                        retain=config.retain,
                        packet_id=packet_id,
                    ),
                )
                if config.qos == 0:
                    return _result("sent", recipient_count=1)

                phase = "puback"
                while True:
                    packet = await read_packet(reader)
                    if packet.packet_type != PACKET_PUBACK:
                        return _result("unknown", "mqtt_outcome_unknown")
                    try:
                        ack_id = decode_puback(packet.payload)
                    except MqttProtocolError:
                        return _result("unknown", "mqtt_outcome_unknown")
                    if packet_id is None or ack_id != packet_id:
                        return _result("unknown", "mqtt_outcome_unknown")
                    return _result("sent", recipient_count=1)
        except TimeoutError:
            if phase == "puback":
                logger.warning("mqtt_notification_failed code=mqtt_outcome_unknown")
                return _result("unknown", "mqtt_outcome_unknown")
            logger.warning("mqtt_notification_failed code=mqtt_timeout")
            return _result("timeout", "mqtt_timeout")
        except asyncio.IncompleteReadError, ConnectionError, OSError:
            if phase in {"publish", "puback"}:
                logger.warning("mqtt_notification_failed code=mqtt_outcome_unknown")
                return _result("unknown", "mqtt_outcome_unknown")
            logger.warning("mqtt_notification_failed code=mqtt_unavailable")
            return _result("failed", "mqtt_unavailable")
        except MqttProtocolError:
            if phase in {"publish", "puback"}:
                logger.warning("mqtt_notification_failed code=mqtt_outcome_unknown")
                return _result("unknown", "mqtt_outcome_unknown")
            logger.warning("mqtt_notification_failed code=mqtt_protocol_error")
            return _result("failed", "mqtt_protocol_error")
        except Exception:  # noqa: BLE001 - never leak transport error text
            if phase in {"publish", "puback"}:
                logger.warning("mqtt_notification_failed code=mqtt_outcome_unknown")
                return _result("unknown", "mqtt_outcome_unknown")
            logger.warning("mqtt_notification_failed code=mqtt_unavailable")
            return _result("failed", "mqtt_unavailable")
        finally:
            if writer is not None:
                with suppress(Exception):
                    writer.write(encode_disconnect())
                    await writer.drain()
                with suppress(Exception):
                    writer.close()
                    await writer.wait_closed()


__all__ = ["MqttNotificationProvider", "StreamConnector"]
