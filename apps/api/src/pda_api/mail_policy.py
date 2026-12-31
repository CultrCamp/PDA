"""Mail usage-path policy bridge for the server tool service (ADR-021)."""

from __future__ import annotations

from collections.abc import Mapping
from hmac import compare_digest
from urllib.parse import urlsplit
from uuid import UUID

from pda_mail.model import MailUnavailable
from pda_mail.policy import MailOperation, MailPolicyDenied, MailUsage
from pda_mail.service import MailAccountService
from pda_mcp.sources.config import Target
from pda_security.tools import (
    MailSendPolicy,
    Principal,
    ToolArguments,
    ToolDefinition,
    ToolError,
)


def _argument_field(arguments: ToolArguments, name: str) -> object:
    """Read a typed adapter field, falling back to generic MCP tool payloads."""
    value = getattr(arguments, name, None)
    if value is not None:
        return value
    payload = getattr(arguments, "payload", None)
    if isinstance(payload, Mapping):
        return payload.get(name)
    return None


def _mail_account_id(arguments: ToolArguments) -> str | None:
    value = _argument_field(arguments, "account_id")
    if isinstance(value, str) and value:
        return value
    return None


def _recipients(arguments: ToolArguments) -> list[str]:
    result: list[str] = []
    for field in ("to", "cc", "bcc"):
        value = _argument_field(arguments, field)
        if isinstance(value, str):
            result.extend(part for part in value.split(",") if part.strip())
        elif isinstance(value, (list, tuple)):
            result.extend(str(part) for part in value if str(part).strip())
    return result


class MailPolicyBridge(MailSendPolicy):
    """Enforce per-account R/W and the shared recipient allowlist on the MCP path."""

    def __init__(self, service: MailAccountService) -> None:
        self.service = service

    async def authorize_read(
        self, owner_id: UUID, account_id: UUID, name: str, target: Target
    ) -> None:
        try:
            operation = {
                "mail.read": MailOperation.FETCH,
                "mail.search": MailOperation.SEARCH,
            }[name]
            policy = await self.service.policy_for(owner_id, account_id, MailUsage.MCP)
            policy.check(operation)
            account = await self.service.get_account(owner_id, account_id)
            endpoint = account.imap
            url = urlsplit(target.endpoint)
            if (
                not account.enabled
                or not account.access.read
                or account.mode not in ("imap", "smtp_imap")
                or not endpoint.tls
                or not endpoint.host
                or url.scheme != "imaps"
                or url.hostname != endpoint.host.lower()
                or (url.port or 993) != (endpoint.port or 993)
                or target.options.get("read") != "true"
                or not target.token
            ):
                raise ToolError("mail_account_access_denied")
            credentials = (await self.service.read_secrets(owner_id, account_id)).imap
            if (
                not credentials.username
                or credentials.username != target.options.get("username")
                or not credentials.password
                or not compare_digest(
                    credentials.password.encode(), target.token.encode()
                )
            ):
                raise ToolError("mail_account_access_denied")
        except MailPolicyDenied as exc:
            raise ToolError(exc.code) from None
        except ValueError, LookupError, MailUnavailable:
            raise ToolError("mail_account_access_denied") from None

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
