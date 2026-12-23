"""Mail account settings, recipient allowlist, and usage policy (ADR-021)."""

from pda_mail.model import (
    MailAccess,
    MailAccount,
    MailAccountCreate,
    MailAccountMode,
    MailAccountUpdate,
    MailAccountView,
    MailConflict,
    MailMissing,
    MailRepository,
    MailUnavailable,
    normalize_recipient,
)
from pda_mail.policy import (
    MailAccessPolicy,
    MailOperation,
    MailPolicyDenied,
    MailPolicyError,
    MailUsage,
    RecipientWhitelist,
)
from pda_mail.service import MailAccountService

__all__ = [
    "MailAccess",
    "MailAccessPolicy",
    "MailAccount",
    "MailAccountCreate",
    "MailAccountMode",
    "MailAccountService",
    "MailAccountUpdate",
    "MailAccountView",
    "MailConflict",
    "MailMissing",
    "MailOperation",
    "MailPolicyDenied",
    "MailPolicyError",
    "MailRepository",
    "MailUnavailable",
    "MailUsage",
    "RecipientWhitelist",
    "normalize_recipient",
]
