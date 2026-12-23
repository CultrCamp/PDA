"""Mail usage-path policy bridge for the server tool service (ADR-021)."""

from __future__ import annotations

from uuid import UUID

from pda_mail.policy import MailPolicyDenied, MailUsage
from pda_mail.service import MailAccountService
from pda_security.tools import (
    MailSendPolicy,
    Principal,
    ToolArguments,
    ToolDefinition,
    ToolError,
)


def _mail_account_id(arguments: ToolArguments) -> str | None:
    value = getattr(arguments, "account_id", None)
    if isinstance(value, str) and value:
        return value
    return None


def _recipients(arguments: ToolArguments) -> list[str]:
    result: list[str] = []
    for field in ("to", "cc", "bcc"):
        value = getattr(arguments, field, None)
        if isinstance(value, str):
            result.extend(part for part in value.split(",") if part.strip())
        elif isinstance(value, (list, tuple)):
            result.extend(str(part) for part in value if str(part).strip())
    return result


class MailPolicyBridge(MailSendPolicy):
    """Enforce per-account R/W and the shared recipient allowlist on the MCP path."""

    def __init__(self, service: MailAccountService) -> None:
        self.service = service

    async def authorize_send(
        self,
        principal: Principal,
        definition: ToolDefinition,
        arguments: ToolArguments,
    ) -> None:
        del definition
        account_id = _mail_account_id(arguments)
        if account_id is None:
            raise ToolError("mail_account_access_denied")
        try:
            policy = await self.service.policy_for(
                principal.owner_id, UUID(account_id), MailUsage.MCP
            )
            policy.check_recipients(_recipients(arguments))
        except MailPolicyDenied as exc:
            raise ToolError(exc.code) from None
        except ValueError:
            raise ToolError("mail_account_access_denied") from None
        except LookupError:
            raise ToolError("mail_account_access_denied") from None
