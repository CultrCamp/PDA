"""Usage policy: sidechannel is send-only, MCP follows per-account R/W, allowlist is fail-closed."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Literal

from pda_mail.model import MailAccess, MailAccountMode, normalize_recipient


class MailOperation(StrEnum):
    LIST_ACCOUNTS = "list_accounts"
    SEARCH = "search"
    FETCH = "fetch"
    MARK_READ = "mark_read"
    SEND = "send"


class MailUsage(StrEnum):
    SIDECHANNEL = "sidechannel"
    MCP = "mcp"


type MailPolicyCode = Literal[
    "mail_policy_read_not_allowed",
    "mail_policy_write_not_allowed",
    "mail_policy_operation_not_allowed",
    "mail_account_mode_not_supported",
    "mail_account_disabled",
    "mail_recipient_not_allowed",
    "mail_allowlist_empty",
]


class MailPolicyError(RuntimeError):
    """Base error for policy denials; never carries credentials or addresses."""

    def __init__(self, code: MailPolicyCode) -> None:
        super().__init__(code)
        self.code = code


class MailPolicyDenied(MailPolicyError):
    """The requested operation is not allowed for this usage/account."""


class RecipientWhitelist:
    """Normalized recipient allowlist. Empty means deny every send (fail closed)."""

    def __init__(self, addresses: Iterable[str] = ()) -> None:
        self._addresses = frozenset(normalize_recipient(item) for item in addresses)

    def __len__(self) -> int:
        return len(self._addresses)

    def __bool__(self) -> bool:
        return bool(self._addresses)

    def normalized(self) -> tuple[str, ...]:
        return tuple(sorted(self._addresses))

    def allows(self, address: str) -> bool:
        try:
            return normalize_recipient(address) in self._addresses
        except ValueError:
            return False

    def check(self, recipients: Iterable[str]) -> tuple[str, ...]:
        """Validate every To/Cc/Bcc recipient before sending."""
        if not self._addresses:
            raise MailPolicyDenied("mail_allowlist_empty")
        checked: list[str] = []
        for recipient in recipients:
            try:
                normalized = normalize_recipient(recipient)
            except ValueError:
                raise MailPolicyDenied("mail_recipient_not_allowed") from None
            if normalized not in self._addresses:
                raise MailPolicyDenied("mail_recipient_not_allowed")
            checked.append(normalized)
        if not checked:
            raise MailPolicyDenied("mail_recipient_not_allowed")
        return tuple(checked)


def _mode_supports(mode: MailAccountMode, operation: MailOperation) -> bool:
    if operation is MailOperation.SEND:
        return mode in ("smtp_imap", "smtp")
    return mode in ("smtp_imap", "imap")


class MailAccessPolicy:
    """Decide whether a usage path and account may perform an operation.

    The library functions do not know about policy; callers must pass through
    this layer before invoking them.
    """

    def __init__(
        self,
        usage: MailUsage,
        *,
        access: MailAccess | None = None,
        mode: MailAccountMode | None = None,
        enabled: bool = True,
        whitelist: RecipientWhitelist | None = None,
    ) -> None:
        self.usage = MailUsage(usage)
        self.access = access or MailAccess()
        self.mode = mode
        self.enabled = enabled
        self.whitelist = whitelist or RecipientWhitelist()

    def _check_usage(self, operation: MailOperation) -> None:
        if self.usage is MailUsage.SIDECHANNEL:
            if operation is not MailOperation.SEND:
                raise MailPolicyDenied("mail_policy_operation_not_allowed")
            return
        if operation is MailOperation.SEND:
            if not self.access.write:
                raise MailPolicyDenied("mail_policy_write_not_allowed")
        elif operation in (
            MailOperation.SEARCH,
            MailOperation.FETCH,
            MailOperation.MARK_READ,
        ):
            if not self.access.read:
                raise MailPolicyDenied("mail_policy_read_not_allowed")
        elif operation is MailOperation.LIST_ACCOUNTS:
            return
        else:  # pragma: no cover - exhaustive enum guard
            raise MailPolicyDenied("mail_policy_operation_not_allowed")

    def check(self, operation: MailOperation) -> None:
        self._check_usage(operation)
        if not self.enabled:
            raise MailPolicyDenied("mail_account_disabled")
        if self.mode is not None and not _mode_supports(self.mode, operation):
            raise MailPolicyDenied("mail_account_mode_not_supported")
        if operation is MailOperation.SEND and not self.whitelist:
            raise MailPolicyDenied("mail_allowlist_empty")

    def check_recipients(self, recipients: Iterable[str]) -> tuple[str, ...]:
        self.check(MailOperation.SEND)
        return self.whitelist.check(recipients)
