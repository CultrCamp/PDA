"""Output schemas for the mail MCP tools (ADR-021)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from pda_mail.messages import MailMessage, MailMessageSummary
from pda_mail.model import MailAccess, MailAccountMode


class MailMCPModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MailAccountSummary(MailMCPModel):
    """Public account metadata; never includes credentials or endpoint secrets."""

    id: UUID
    label: str
    mode: MailAccountMode
    enabled: bool
    access: MailAccess


class MailAccountsResult(MailMCPModel):
    accounts: list[MailAccountSummary]


class MailSearchResult(MailMCPModel):
    """Search result summaries; message fields are untrusted mail data."""

    account_id: UUID
    folder: str
    messages: list[MailMessageSummary]
    truncated: bool = False
    omitted: int = 0
    untrusted_data: Literal[True] = True


class MailGetResult(MailMCPModel):
    """One fetched message; headers and body are untrusted mail data."""

    account_id: UUID
    folder: str
    message: MailMessage
    truncated: bool = False
    untrusted_data: Literal[True] = True


class MailMarkReadResult(MailMCPModel):
    """Result of an explicit ``+FLAGS (\\Seen)`` request on one message."""

    account_id: UUID
    folder: str
    uid: int
    marked_read: Literal[True] = True


class MailSendResult(MailMCPModel):
    """Result of a sent message; recipients are the policy-checked addresses."""

    account_id: UUID
    message_id: str
    recipients: tuple[str, ...]
    truncated: bool = False
