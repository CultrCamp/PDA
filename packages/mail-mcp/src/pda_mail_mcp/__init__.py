"""Mail MCP server: read tools over the async mail library (ADR-021)."""

from pda_mail_mcp.models import (
    MailAccountsResult,
    MailAccountSummary,
    MailGetResult,
    MailSearchResult,
)
from pda_mail_mcp.server import (
    MAX_TOOL_RESULT_BYTES,
    MailMCPDependencies,
    build_mail_server,
    create_mail_server,
)

__all__ = [
    "MAX_TOOL_RESULT_BYTES",
    "MailAccountSummary",
    "MailAccountsResult",
    "MailGetResult",
    "MailMCPDependencies",
    "MailSearchResult",
    "build_mail_server",
    "create_mail_server",
]
