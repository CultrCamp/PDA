"""SMTP notification provider with pinned connections and safe error mapping."""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC
from email.message import EmailMessage
from email.utils import format_datetime
from types import TracebackType
from typing import Any, Protocol, Self

import aiosmtplib
from aiosmtplib.errors import (
    SMTPAuthenticationError,
    SMTPConnectError,
    SMTPException,
    SMTPNotSupported,
    SMTPRecipientsRefused,
    SMTPResponseException,
    SMTPServerDisconnected,
    SMTPTimeoutError,
)

from pda_notifications.channels.base import (
    DeliveryOutcome,
    DeliveryResult,
    NotificationEnvelope,
    build_envelope,
)
from pda_notifications.channels.config import (
    ChannelKind,
    SmtpChannelConfig,
    normalize_email_address,
)
from pda_notifications.channels.safe_destination import (
    SafeDestinationValidator,
    UnsafeDestinationError,
    open_pinned_socket,
)

logger = logging.getLogger(__name__)

_PROVIDER_ID = "smtp"

type SmtpSocketFactory = Callable[..., Awaitable[Any]]
type SmtpConnectionFactory = Callable[..., "SmtpConnection"]


class SmtpConnection(Protocol):
    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...

    async def send_message(
        self, message: EmailMessage
    ) -> tuple[dict[str, Any], str]: ...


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


def _response_code(value: Any) -> int | None:
    code = getattr(value, "code", None)
    return int(code) if isinstance(code, int) else None


def _map_errors(errors: dict[str, Any]) -> DeliveryResult:
    codes = [
        code
        for code in (_response_code(value) for value in errors.values())
        if code is not None
    ]
    if codes and all(code >= 500 for code in codes):
        return _result("rejected", "smtp_rejected")
    return _result("failed", "smtp_unavailable")


class SmtpNotificationProvider:
    """Sends notification mail through an SSRF-validated, pinned SMTP socket."""

    kind: ChannelKind = "smtp"

    def __init__(
        self,
        config: SmtpChannelConfig,
        *,
        password: str | None = None,
        validator: SafeDestinationValidator | None = None,
        socket_factory: SmtpSocketFactory | None = None,
        connection_factory: SmtpConnectionFactory | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._config = config
        self._password = password or None
        self._validator = validator or SafeDestinationValidator()
        self._socket_factory = socket_factory
        self._connection_factory = connection_factory
        self._timeout_seconds = float(timeout_seconds)

    def _build_message(
        self,
        event: NotificationEnvelope,
        *,
        sender: str,
        recipient: str,
    ) -> EmailMessage:
        created_at = (
            event.created_at
            if event.created_at.tzinfo is not None
            else event.created_at.replace(tzinfo=UTC)
        )
        lines = [
            f"Notification-ID: {event.notification_id}",
            f"Severity: {event.severity}",
            f"Type: {event.type}",
            f"Created-At: {created_at.isoformat()}",
        ]
        if event.deep_link:
            lines.append(f"Deep-Link: {event.deep_link}")
        if self._config.include_summary and event.summary:
            lines.append("")
            lines.append(event.summary)
        message = EmailMessage()
        message["From"] = sender
        message["To"] = recipient
        subject = getattr(event, "email_subject", None)
        if not isinstance(subject, str) or not subject:
            subject = f"[PDA] {event.severity} 알림"
        message["Subject"] = subject
        message["Date"] = format_datetime(created_at)
        message["Message-ID"] = f"<{event.notification_id}@pda.notifications.local>"
        message["X-PDA-Notification-Id"] = str(event.notification_id)
        message.set_content("\n".join(lines))
        return message

    async def send(self, event: NotificationEnvelope) -> DeliveryResult:
        config = self._config
        if not event.recipient:
            return _result("rejected", "smtp_no_recipient")
        try:
            recipient = normalize_email_address(event.recipient)
        except ValueError:
            return _result("rejected", "smtp_invalid_recipient")

        sender_raw = config.from_address or config.username
        if not config.host or not sender_raw:
            return _result("rejected", "smtp_not_configured")
        try:
            sender = normalize_email_address(sender_raw)
        except ValueError:
            return _result("rejected", "smtp_not_configured")
        if self._password and not config.username:
            return _result("rejected", "smtp_config_invalid")

        has_credentials = bool(config.username or self._password)
        try:
            destination = await self._validator.validate_host(
                config.host,
                config.port,
                kind="smtp",
                allow_private_network=config.allow_private_network,
                tls=config.tls,
                has_credentials=has_credentials,
            )
        except UnsafeDestinationError as exc:
            logger.warning("smtp_notification_rejected code=smtp_%s", exc.code)
            return _result("rejected", f"smtp_{exc.code}")

        message = self._build_message(event, sender=sender, recipient=recipient)
        if config.tls and config.port == 465:
            use_tls = True
            start_tls = False
        elif config.tls:
            use_tls = False
            start_tls = True
        else:
            use_tls = False
            start_tls = False
        tls_context = (
            ssl.create_default_context(ssl.Purpose.SERVER_AUTH) if config.tls else None
        )

        sock: Any = None
        try:
            async with asyncio.timeout(self._timeout_seconds):
                if (
                    self._connection_factory is not None
                    and self._socket_factory is None
                ):
                    connection = self._connection_factory(
                        hostname=config.host,
                        sock=None,
                        username=config.username,
                        password=self._password,
                        timeout=self._timeout_seconds,
                        use_tls=use_tls,
                        start_tls=start_tls,
                        tls_context=tls_context,
                    )
                else:
                    socket_factory = self._socket_factory or open_pinned_socket
                    sock = await socket_factory(
                        destination.pinned_ip,
                        destination.port,
                        timeout=self._timeout_seconds,
                    )
                    kwargs: dict[str, Any] = {
                        "hostname": config.host,
                        "sock": sock,
                        "username": config.username,
                        "password": self._password,
                        "timeout": self._timeout_seconds,
                        "use_tls": use_tls,
                        "start_tls": start_tls,
                        "tls_context": tls_context,
                    }
                    if self._connection_factory is not None:
                        connection = self._connection_factory(**kwargs)
                    else:
                        connection = aiosmtplib.SMTP(**kwargs)
                async with connection as client:
                    errors, _response = await client.send_message(message)
                if errors:
                    result = _map_errors(errors)
                    if result.outcome != "sent":
                        logger.warning(
                            "smtp_notification_failed code=%s", result.error_code
                        )
                    return result
                return _result("sent", recipient_count=1)
        except TimeoutError:
            logger.warning("smtp_notification_failed code=smtp_timeout")
            return _result("timeout", "smtp_timeout")
        except SMTPAuthenticationError:
            logger.warning("smtp_notification_failed code=smtp_auth_failed")
            return _result("rejected", "smtp_auth_failed")
        except SMTPServerDisconnected:
            logger.warning("smtp_notification_failed code=smtp_outcome_unknown")
            return _result("unknown", "smtp_outcome_unknown")
        except SMTPTimeoutError:
            logger.warning("smtp_notification_failed code=smtp_timeout")
            return _result("timeout", "smtp_timeout")
        except SMTPRecipientsRefused as exc:
            codes = [
                code
                for code in (_response_code(item) for item in exc.recipients)
                if code is not None
            ]
            if codes and all(code >= 500 for code in codes):
                logger.warning("smtp_notification_failed code=smtp_rejected")
                return _result("rejected", "smtp_rejected")
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        except SMTPResponseException as exc:
            if exc.code >= 500:
                logger.warning("smtp_notification_failed code=smtp_rejected")
                return _result("rejected", "smtp_rejected")
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        except SMTPConnectError:
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        except SMTPNotSupported:
            logger.warning("smtp_notification_failed code=smtp_rejected")
            return _result("rejected", "smtp_rejected")
        except SMTPException:
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        except OSError:
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        except Exception:  # noqa: BLE001 - never leak transport error text
            logger.warning("smtp_notification_failed code=smtp_unavailable")
            return _result("failed", "smtp_unavailable")
        finally:
            if sock is not None:
                close = getattr(sock, "close", None)
                if callable(close):
                    with suppress(Exception):
                        close()


def build_smtp_envelope(
    notification: Any, *, include_summary: bool, recipient: str | None
) -> NotificationEnvelope:
    return build_envelope(
        notification, include_summary=include_summary, recipient=recipient
    )


__all__ = [
    "SmtpConnection",
    "SmtpConnectionFactory",
    "SmtpNotificationProvider",
    "SmtpSocketFactory",
    "build_smtp_envelope",
]
