"""Send-only sidechannel notification mail path (ADR-021, FR-16/18)."""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from pda_mail.client import MailService
from pda_mail.errors import MailClientError
from pda_mail.messages import MailDraft
from pda_mail.model import MailMissing, MailUnavailable
from pda_mail.policy import MailAccessPolicy, MailPolicyDenied, MailUsage
from pda_mail.service import MailAccountService

logger = logging.getLogger(__name__)

type SidechannelDeliveryStatus = Literal["sent", "failed", "timeout", "rejected"]

_REJECTED_ERROR_CODES = frozenset(
    {
        "mail_account_mode_not_supported",
        "mail_account_disabled",
        "mail_credentials_missing",
        "mail_smtp_unavailable",
        "mail_message_invalid",
    }
)


class SidechannelMailOutcome(BaseModel):
    """Result of one sidechannel mail delivery attempt (never carries content)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: SidechannelDeliveryStatus
    error: str | None = None
    message_id: str | None = None
    recipient_count: int = 0


class SidechannelDeliveryRecord(Protocol):
    """Read-only view of a notification delivery record."""

    @property
    def channel(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def attempt(self) -> int: ...


class SidechannelDeliveryRecorder(Protocol):
    """Structural seam satisfied by ``pda_notifications.NotificationService``."""

    async def record_delivery(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        channel: Literal["smtp"],
        destination_ref: str | None = None,
        status: SidechannelDeliveryStatus,
        attempt: int = 1,
        provider_id: str | None = None,
        error: str | None = None,
    ) -> object: ...

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> Sequence[SidechannelDeliveryRecord]: ...


@dataclass(frozen=True, slots=True)
class _DeliveryContext:
    owner_id: UUID
    notification_id: UUID
    account_id: UUID
    correlation_id: UUID


def _status_for_error(code: str) -> SidechannelDeliveryStatus:
    if code.endswith("_timeout"):
        return "timeout"
    if code in _REJECTED_ERROR_CODES:
        return "rejected"
    return "failed"


class SidechannelMailDispatcher:
    """Deliver notification mail through the send-only sidechannel usage policy.

    The dispatcher only exposes the send path and its sidechannel policy. Receive,
    search, and mark-read operations are denied by ``MailAccessPolicy`` for
    ``MailUsage.SIDECHANNEL`` before any mail library call. Delivery for a
    notification that already has a sent ``smtp`` record is skipped so replays
    do not send the same notification twice.
    """

    def __init__(
        self,
        accounts: MailAccountService,
        mail: MailService,
        recorder: SidechannelDeliveryRecorder,
    ) -> None:
        self._accounts = accounts
        self._mail = mail
        self._recorder = recorder
        self._locks: weakref.WeakValueDictionary[tuple[UUID, UUID], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    async def policy_for(self, owner_id: UUID) -> MailAccessPolicy:
        """Return the send-only usage policy for the sidechannel path."""
        return await self._accounts.policy_for(owner_id, None, MailUsage.SIDECHANNEL)

    def _lock_for(self, owner_id: UUID, notification_id: UUID) -> asyncio.Lock:
        key = (owner_id, notification_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        account_id: UUID,
        recipients: Iterable[str],
        subject: str,
        body: str,
        correlation_id: UUID | None = None,
    ) -> SidechannelMailOutcome:
        """Validate policy/allowlist, send the mail, and record the delivery result."""
        context = _DeliveryContext(
            owner_id=owner_id,
            notification_id=notification_id,
            account_id=account_id,
            correlation_id=correlation_id or notification_id,
        )
        async with self._lock_for(owner_id, notification_id):
            return await self._deliver_locked(
                context,
                recipients=tuple(recipients),
                subject=subject,
                body=body,
            )

    async def _deliver_locked(
        self,
        context: _DeliveryContext,
        *,
        recipients: tuple[str, ...],
        subject: str,
        body: str,
    ) -> SidechannelMailOutcome:
        deliveries = await self._recorder.list_deliveries(
            context.owner_id, context.notification_id
        )
        smtp_deliveries = [record for record in deliveries if record.channel == "smtp"]
        if any(record.status == "sent" for record in smtp_deliveries):
            logger.info(
                "sidechannel_mail_delivery status=sent duplicate=true account_id=%s "
                "notification_id=%s correlation_id=%s",
                context.account_id,
                context.notification_id,
                context.correlation_id,
            )
            return SidechannelMailOutcome(status="sent")
        attempt = max((record.attempt for record in smtp_deliveries), default=0) + 1

        try:
            policy = await self.policy_for(context.owner_id)
            normalized = policy.check_recipients(recipients)
        except MailPolicyDenied as exc:
            return await self._record_failure(context, attempt, "rejected", exc.code)
        except MailUnavailable:
            return await self._record_failure(
                context, attempt, "failed", "mail_storage_unavailable"
            )

        try:
            draft = MailDraft(to=normalized, subject=subject, body=body)
        except ValidationError:
            return await self._record_failure(
                context, attempt, "rejected", "mail_message_invalid"
            )

        try:
            result = await self._mail.send(context.owner_id, context.account_id, draft)
        except MailPolicyDenied as exc:
            return await self._record_failure(context, attempt, "rejected", exc.code)
        except MailClientError as exc:
            return await self._record_failure(
                context, attempt, _status_for_error(exc.code), exc.code
            )
        except MailMissing:
            return await self._record_failure(
                context, attempt, "rejected", "mail_account_not_found"
            )
        except MailUnavailable:
            return await self._record_failure(
                context, attempt, "failed", "mail_storage_unavailable"
            )
        except Exception:  # noqa: BLE001 - never leak transport error text
            return await self._record_failure(
                context, attempt, "failed", "mail_send_failed"
            )

        await self._recorder.record_delivery(
            context.owner_id,
            context.notification_id,
            channel="smtp",
            destination_ref=str(context.account_id),
            status="sent",
            attempt=attempt,
        )
        logger.info(
            "sidechannel_mail_delivery status=sent account_id=%s notification_id=%s "
            "correlation_id=%s recipients=%d",
            context.account_id,
            context.notification_id,
            context.correlation_id,
            len(result.recipients),
        )
        return SidechannelMailOutcome(
            status="sent",
            message_id=result.message_id,
            recipient_count=len(result.recipients),
        )

    async def _record_failure(
        self,
        context: _DeliveryContext,
        attempt: int,
        status: SidechannelDeliveryStatus,
        code: str,
    ) -> SidechannelMailOutcome:
        await self._recorder.record_delivery(
            context.owner_id,
            context.notification_id,
            channel="smtp",
            destination_ref=str(context.account_id),
            status=status,
            attempt=attempt,
            error=code,
        )
        logger.info(
            "sidechannel_mail_delivery status=%s code=%s account_id=%s "
            "notification_id=%s correlation_id=%s",
            status,
            code,
            context.account_id,
            context.notification_id,
            context.correlation_id,
        )
        return SidechannelMailOutcome(status=status, error=code)


__all__ = [
    "SidechannelDeliveryRecord",
    "SidechannelDeliveryRecorder",
    "SidechannelDeliveryStatus",
    "SidechannelMailDispatcher",
    "SidechannelMailOutcome",
]
