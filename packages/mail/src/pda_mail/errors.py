"""Safe error codes for mail transport and message operations (ADR-021)."""

from __future__ import annotations

from typing import Literal

type MailClientErrorCode = Literal[
    "mail_account_mode_not_supported",
    "mail_account_disabled",
    "mail_credentials_missing",
    "mail_imap_unavailable",
    "mail_imap_auth_failed",
    "mail_imap_command_failed",
    "mail_imap_timeout",
    "mail_smtp_unavailable",
    "mail_smtp_auth_failed",
    "mail_smtp_send_failed",
    "mail_smtp_timeout",
    "mail_message_invalid",
    "mail_search_invalid",
]


class MailClientError(RuntimeError):
    """Transport or message failure carrying only a stable, safe code.

    The exception message never contains credentials, addresses, mail content,
    or raw server responses.
    """

    def __init__(self, code: MailClientErrorCode) -> None:
        super().__init__(code)
        self.code = code
