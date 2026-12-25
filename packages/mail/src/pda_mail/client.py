"""Mail library entry point: mode checks, allowlist enforcement, async I/O (ADR-021)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TypeVar
from uuid import UUID

from pda_mail.errors import MailClientError
from pda_mail.messages import (
    MailDraft,
    MailMessage,
    MailMessageSummary,
    MailSearchQuery,
    MailSendResult,
    build_email_message,
    parse_raw_message,
    summarize_raw_message,
    validate_folder,
    validate_uid,
)
from pda_mail.model import MailCredentials, MailRepository
from pda_mail.policy import MailPolicyDenied, RecipientWhitelist
from pda_mail.transport import (
    AioimaplibMailReader,
    AiosmtplibMailSender,
    ImapEndpoint,
    MailReader,
    MailSender,
    SmtpEndpoint,
)

logger = logging.getLogger(__name__)

_READ_MODES = frozenset({"smtp_imap", "imap"})
_WRITE_MODES = frozenset({"smtp_imap", "smtp"})

T = TypeVar("T")


class MailService:
    """Async mail send/receive entry point.

    The library enforces account mode, enabled state, and the shared recipient
    allowlist. Usage policy (sidechannel vs MCP and per-account R/W) is applied
    by ``MailAccessPolicy`` before calling this service.
    """

    def __init__(
        self,
        repository: MailRepository,
        *,
        reader: MailReader | None = None,
        sender: MailSender | None = None,
    ) -> None:
        self.repository = repository
        self.reader: MailReader = (
            reader if reader is not None else AioimaplibMailReader()
        )
        self.sender: MailSender = (
            sender if sender is not None else AiosmtplibMailSender()
        )

    async def _read_context(
        self, owner_id: UUID, account_id: UUID
    ) -> tuple[MailCredentials, ImapEndpoint]:
        account = await self.repository.get_account(owner_id, account_id)
        if not account.enabled:
            raise MailClientError("mail_account_disabled")
        if account.mode not in _READ_MODES:
            raise MailClientError("mail_account_mode_not_supported")
        host = account.imap.host
        if host is None:
            raise MailClientError("mail_imap_unavailable")
        secrets = await self.repository.read_secrets(owner_id, account_id)
        credentials = secrets.imap
        if not credentials.username or not credentials.password:
            raise MailClientError("mail_credentials_missing")
        return credentials, ImapEndpoint(
            host=host, port=account.imap.port, tls=account.imap.tls
        )

    async def _write_context(
        self, owner_id: UUID, account_id: UUID
    ) -> tuple[MailCredentials, SmtpEndpoint]:
        account = await self.repository.get_account(owner_id, account_id)
        if not account.enabled:
            raise MailClientError("mail_account_disabled")
        if account.mode not in _WRITE_MODES:
            raise MailClientError("mail_account_mode_not_supported")
        host = account.smtp.host
        if host is None:
            raise MailClientError("mail_smtp_unavailable")
        secrets = await self.repository.read_secrets(owner_id, account_id)
        credentials = secrets.smtp
        if not credentials.username or not credentials.password:
            raise MailClientError("mail_credentials_missing")
        return credentials, SmtpEndpoint(
            host=host, port=account.smtp.port, tls=account.smtp.tls
        )

    async def _reader_call(self, awaitable: Awaitable[T]) -> T:
        try:
            return await awaitable
        except MailClientError, MailPolicyDenied:
            raise
        except Exception:  # noqa: BLE001 - never leak transport error text
            logger.warning("mail_reader_failed code=mail_imap_command_failed")
            raise MailClientError("mail_imap_command_failed") from None

    async def _sender_call(self, awaitable: Awaitable[T]) -> T:
        try:
            return await awaitable
        except MailClientError, MailPolicyDenied:
            raise
        except Exception:  # noqa: BLE001 - never leak transport error text
            logger.warning("mail_sender_failed code=mail_smtp_send_failed")
            raise MailClientError("mail_smtp_send_failed") from None

    async def search(
        self,
        owner_id: UUID,
        account_id: UUID,
        query: MailSearchQuery,
        *,
        mark_read: bool = False,
    ) -> list[MailMessageSummary]:
        credentials, endpoint = await self._read_context(owner_id, account_id)
        raw_messages = await self._reader_call(
            self.reader.search(endpoint, credentials, query, mark_read=mark_read)
        )
        try:
            return [summarize_raw_message(raw.uid, raw.data) for raw in raw_messages]
        except Exception:  # noqa: BLE001 - malformed untrusted content
            raise MailClientError("mail_message_invalid") from None

    async def fetch(
        self,
        owner_id: UUID,
        account_id: UUID,
        folder: str,
        uid: int,
        *,
        mark_read: bool = False,
    ) -> MailMessage:
        try:
            validate_folder(folder)
            validate_uid(uid)
        except ValueError:
            raise MailClientError("mail_message_invalid") from None
        credentials, endpoint = await self._read_context(owner_id, account_id)
        raw = await self._reader_call(
            self.reader.fetch(endpoint, credentials, folder, uid, mark_read=mark_read)
        )
        try:
            return parse_raw_message(uid, raw.data)
        except Exception:  # noqa: BLE001 - malformed untrusted content
            raise MailClientError("mail_message_invalid") from None

    async def mark_read(
        self,
        owner_id: UUID,
        account_id: UUID,
        folder: str,
        uid: int,
    ) -> None:
        try:
            validate_folder(folder)
            validate_uid(uid)
        except ValueError:
            raise MailClientError("mail_message_invalid") from None
        credentials, endpoint = await self._read_context(owner_id, account_id)
        await self._reader_call(
            self.reader.mark_read(endpoint, credentials, folder, uid)
        )

    async def send(
        self,
        owner_id: UUID,
        account_id: UUID,
        draft: MailDraft,
    ) -> MailSendResult:
        credentials, endpoint = await self._write_context(owner_id, account_id)
        whitelist = RecipientWhitelist(await self.repository.list_allowlist(owner_id))
        raw_recipients = (*draft.to, *draft.cc, *draft.bcc)
        try:
            normalized = whitelist.check(raw_recipients)
        except MailPolicyDenied as exc:
            logger.warning("mail_send_rejected code=%s", exc.code)
            raise
        to_count = len(draft.to)
        cc_count = len(draft.cc)
        to = normalized[:to_count]
        cc = normalized[to_count : to_count + cc_count]
        bcc = normalized[to_count + cc_count :]
        sender_address = credentials.username
        if not sender_address or any(
            ord(char) < 0x20 or ord(char) == 0x7F for char in sender_address
        ):
            raise MailClientError("mail_message_invalid")
        message, message_id = build_email_message(
            draft,
            sender_address=sender_address,
            to=to,
            cc=cc,
            bcc=bcc,
        )
        await self._sender_call(self.sender.send(endpoint, credentials, message))
        logger.info("mail_sent recipients=%d", len(normalized))
        return MailSendResult(message_id=message_id, recipients=normalized)
