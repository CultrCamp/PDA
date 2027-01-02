"""Resolve the server-owned local mail MCP executable and install config path."""

from __future__ import annotations

import shutil
import sysconfig
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from pda_mcp.model import Integration, Label
from pda_persistence.install_config import resolve_config_path

MAIL_MCP_TOOL_EFFECTS: dict[str, str] = {
    "mail_list_accounts": "email_read",
    "mail_search": "email_read",
    "mail_get": "email_read",
    "mail_mark_read": "email_read",
    "mail_send": "email_write",
}


class MailMCPCreate(BaseModel):
    """Create request for a server-owned mail MCP integration."""

    model_config = ConfigDict(extra="forbid")

    label: Label
    account_ids: list[UUID] = []
    enabled: bool = True


class MailMCPUpdate(BaseModel):
    """Partial update for a server-owned mail MCP integration."""

    model_config = ConfigDict(extra="forbid")

    label: Label | None = None
    account_ids: list[UUID] | None = None
    enabled: bool | None = None


class MailMCPRuntimeError(RuntimeError):
    """Safe mail MCP runtime failure without local paths or secrets."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class MailMCPStdioSpec:
    """Server-owned STDIO launch spec for a mail MCP integration."""

    command: str
    args: tuple[str, ...]
    cwd: None = None


def resolve_mail_mcp_executable() -> str | None:
    """Resolve ``pda-mail-mcp`` from this environment's trusted scripts dir."""
    scripts = Path(sysconfig.get_path("scripts")).resolve()
    found = shutil.which("pda-mail-mcp")
    if found is None:
        for name in ("pda-mail-mcp", "pda-mail-mcp.exe"):
            candidate = scripts / name
            if candidate.is_file():
                found = str(candidate)
                break
    if found is None:
        return None
    resolved = Path(found).resolve()
    if resolved.parent != scripts or not resolved.is_file():
        return None
    return str(resolved)


def resolve_mail_mcp_config_path(config_path: str | Path | None) -> Path | None:
    """Resolve the install config YAML to an absolute existing file path."""
    explicit = Path(config_path) if config_path is not None else None
    candidate = resolve_config_path(explicit)
    try:
        resolved = candidate.expanduser().resolve()
    except OSError, RuntimeError:
        return None
    return resolved if resolved.is_file() else None


def build_mail_mcp_stdio_spec(
    config_path: str | Path | None,
    account_ids: Sequence[UUID] = (),
) -> MailMCPStdioSpec:
    """Build the server-owned STDIO launch spec for a mail MCP integration."""
    executable = resolve_mail_mcp_executable()
    if executable is None:
        raise MailMCPRuntimeError("mail_mcp_executable_unavailable")
    resolved_config = resolve_mail_mcp_config_path(config_path)
    if resolved_config is None:
        raise MailMCPRuntimeError("mail_mcp_config_unavailable")
    args: list[str] = [
        "--transport",
        "stdio",
        "--config",
        str(resolved_config),
    ]
    for account_id in sorted({str(item) for item in account_ids}):
        args.extend(("--account-id", account_id))
    return MailMCPStdioSpec(command=executable, args=tuple(args))


def build_mail_mcp_config_schema(
    account_ids: Sequence[UUID] = (),
) -> dict[str, object]:
    """Build the stored metadata for a mail MCP integration."""
    return {
        "mail_mcp": True,
        "widget_enabled": False,
        "account_ids": sorted({str(item) for item in account_ids}),
        "tool_effects": dict(MAIL_MCP_TOOL_EFFECTS),
    }


def is_mail_mcp_integration(integration: Integration) -> bool:
    """Return whether the integration is a server-owned mail MCP."""
    return integration.config_schema.get("mail_mcp") is True


__all__ = [
    "MAIL_MCP_TOOL_EFFECTS",
    "MailMCPCreate",
    "MailMCPRuntimeError",
    "MailMCPStdioSpec",
    "MailMCPUpdate",
    "build_mail_mcp_config_schema",
    "build_mail_mcp_stdio_spec",
    "is_mail_mcp_integration",
    "resolve_mail_mcp_config_path",
    "resolve_mail_mcp_executable",
]
