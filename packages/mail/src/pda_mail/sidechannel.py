"""Send-only sidechannel notification mail path (ADR-021, FR-16/18)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from pda_mail.client import MailService
from pda_mail.errors import MailClientError
from pda_mail.messages import MailDraft
from pda_mail.model import MailMissing, MailUnavailable
from pda_mail.policy import MailAccessPolicy, MailOperation, MailPolicyDenied, MailUsage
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


def _status_for_error(code: str) -> SidechannelDeliveryStatus:
    if code.endswith("_timeout"):
        return "timeout"
    if code in _REJECTED_ERROR_CODES:
        return "rejected"
    return "failed"


class SidechannelMailDispatcher:
    """Deliver notification mail through the send-only sidechannel usage policy.

    The dispatcher only exposes delivery and operation authorization. Receive,
    search, and mark-read operations are denied by ``MailAccessPolicy`` for
    ``MailUsage.SIDECHANNEL`` before any mail library call.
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

    async def authorize(self, owner_id: UUID, operation: MailOperation) -> None:
        policy = await self._sidechannel_policy(owner_id)
        policy.check(operation)

    async def _sidechannel_policy(self, owner_id: UUID) -> MailAccessPolicy:
        return await self._accounts.policy_for(owner_id, None, MailUsage.SIDECHANNEL)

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
        correlation = correlation_id or notification_id
        try:
            policy = await self._sidechannel_policy(owner_id)
            normalized = policy.check_recipients(tuple(recipients))
        except MailPolicyDenied as exc:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "rejected",
                exc.code,
                correlation,
            )
        except MailUnavailable:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "failed",
                "mail_storage_unavailable",
                correlation,
            )

        try:
            draft = MailDraft(to=normalized, subject=subject, body=body)
        except ValidationError:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "rejected",
                "mail_message_invalid",
                correlation,
            )

        try:
            result = await self._mail.send(owner_id, account_id, draft)
        except MailPolicyDenied as exc:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "rejected",
                exc.code,
                correlation,
            )
        except MailClientError as exc:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                _status_for_error(exc.code),
                exc.code,
                correlation,
            )
        except MailMissing:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "rejected",
                "mail_account_not_found",
                correlation,
            )
        except MailUnavailable:
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "failed",
                "mail_storage_unavailable",
                correlation,
            )
        except Exception:  # noqa: BLE001 - never leak transport error text
            return await self._record_failure(
                owner_id,
                notification_id,
                account_id,
                "failed",
                "mail_send_failed",
                correlation,
            )

        await self._recorder.record_delivery(
            owner_id,
            notification_id,
            channel="smtp",
            destination_ref=str(account_id),
            status="sent",
        )
        logger.info(
            "sidechannel_mail_delivery status=sent account_id=%s notification_id=%s "
            "correlation_id=%s recipients=%d",
            account_id,
            notification_id,
            correlation,
            len(result.recipients),
        )
        return SidechannelMailOutcome(
            status="sent",
            message_id=result.message_id,
            recipient_count=len(result.recipients),
        )

    async def _record_failure(
        self,
        owner_id: UUID,
        notification_id: UUID,
        account_id: UUID,
        status: SidechannelDeliveryStatus,
        code: str,
        correlation_id: UUID,
    ) -> SidechannelMailOutcome:
        await self._recorder.record_delivery(
            owner_id,
            notification_id,
            channel="smtp",
            destination_ref=str(account_id),
            status=status,
            error=code,
        )
        logger.info(
            "sidechannel_mail_delivery status=%s code=%s account_id=%s "
            "notification_id=%s correlation_id=%s",
            status,
            code,
            account_id,
            notification_id,
            correlation_id,
        )
        return SidechannelMailOutcome(status=status, error=code)


__all__ = [
    "SidechannelDeliveryRecorder",
    "SidechannelDeliveryStatus",
    "SidechannelMailDispatcher",
    "SidechannelMailOutcome",
]
