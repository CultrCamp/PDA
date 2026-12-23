"""Mail account models, normalized recipients, and repository protocol (ADR-021)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parseaddr
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type MailAccountMode = Literal["smtp_imap", "smtp", "imap"]

_MAILBOX_PART = r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$"


class MailMissing(LookupError):
    """The requested mail account or allowlist entry does not exist for this owner."""


class MailConflict(RuntimeError):
    """A mail account label or allowlist uniqueness constraint failed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MailUnavailable(RuntimeError):
    """Mail persistence is temporarily unavailable."""


def normalize_recipient(value: str) -> str:
    """Return the lowercased bare address; reject display names, lists, and wildcards."""
    raw = value.strip()
    if not raw or any(char in raw for char in "<>,;*") or " " in raw:
        raise ValueError("invalid_recipient")
    name, address = parseaddr(raw)
    if name or not address or address != raw:
        raise ValueError("invalid_recipient")
    local, sep, domain = address.rpartition("@")
    if (
        not sep
        or not local
        or not domain
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or "." not in domain
    ):
        raise ValueError("invalid_recipient")
    if any(char in local or char in domain for char in " \t\r\n"):
        raise ValueError("invalid_recipient")
    if (
        re.fullmatch(_MAILBOX_PART, local) is None
        or re.fullmatch(_MAILBOX_PART, domain) is None
    ):
        raise ValueError("invalid_recipient")
    return f"{local}@{domain}".lower()


def validate_update_mode(
    mode: MailAccountMode,
    *,
    smtp_host: str | None,
    imap_host: str | None,
) -> None:
    """Reject an update that leaves the account without a host for its mode."""
    if mode in ("smtp_imap", "smtp") and smtp_host is None:
        raise ValueError("smtp_host_required")
    if mode in ("smtp_imap", "imap") and imap_host is None:
        raise ValueError("imap_host_required")


class MailAccess(BaseModel):
    """Per-account R/W access used by the MCP usage path."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    read: bool = False
    write: bool = False


class _AccountFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=64)
    mode: MailAccountMode = "smtp_imap"
    enabled: bool = True
    access: MailAccess = Field(default_factory=MailAccess)
    smtp_host: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_tls: bool = True
    smtp_username: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_password: str | None = Field(default=None, min_length=1, max_length=1024)
    imap_host: str | None = Field(default=None, min_length=1, max_length=255)
    imap_port: int | None = Field(default=None, ge=1, le=65535)
    imap_tls: bool = True
    imap_username: str | None = Field(default=None, min_length=1, max_length=255)
    imap_password: str | None = Field(default=None, min_length=1, max_length=1024)

    @field_validator(
        "label", "smtp_host", "imap_host", "smtp_username", "imap_username"
    )
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("blank_value")
        return stripped

    def requires_smtp(self) -> bool:
        return self.mode in ("smtp_imap", "smtp")

    def requires_imap(self) -> bool:
        return self.mode in ("smtp_imap", "imap")

    def check_mode(self) -> None:
        if self.requires_smtp() and self.smtp_host is None:
            raise ValueError("smtp_host_required")
        if self.requires_imap() and self.imap_host is None:
            raise ValueError("imap_host_required")


class MailAccountCreate(_AccountFields):
    @model_validator(mode="after")
    def _check_mode(self) -> MailAccountCreate:
        self.check_mode()
        return self


class MailAccountUpdate(BaseModel):
    """Patch fields; ``None`` leaves a value unchanged unless explicitly cleared."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=64)
    mode: MailAccountMode | None = None
    enabled: bool | None = None
    access: MailAccess | None = None
    smtp_host: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_tls: bool | None = None
    smtp_username: str | None = Field(default=None, min_length=1, max_length=255)
    smtp_password: str | None = Field(default=None, min_length=1, max_length=1024)
    clear_smtp_credentials: bool = False
    imap_host: str | None = Field(default=None, min_length=1, max_length=255)
    imap_port: int | None = Field(default=None, ge=1, le=65535)
    imap_tls: bool | None = None
    imap_username: str | None = Field(default=None, min_length=1, max_length=255)
    imap_password: str | None = Field(default=None, min_length=1, max_length=1024)
    clear_imap_credentials: bool = False

    @field_validator(
        "label", "smtp_host", "imap_host", "smtp_username", "imap_username"
    )
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("blank_value")
        return stripped


class MailAccount(BaseModel):
    """Stored account view without any credential material."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    owner_id: UUID
    label: str
    mode: MailAccountMode
    enabled: bool
    access: MailAccess
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_tls: bool = True
    smtp_username_set: bool = False
    smtp_password_set: bool = False
    imap_host: str | None = None
    imap_port: int | None = None
    imap_tls: bool = True
    imap_username_set: bool = False
    imap_password_set: bool = False
    created_at: datetime
    updated_at: datetime


class MailAccountView(BaseModel):
    """Public API view; never includes plaintext credentials or owner_id."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    label: str
    mode: MailAccountMode
    enabled: bool
    access: MailAccess
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_tls: bool = True
    smtp_username_set: bool = False
    smtp_password_set: bool = False
    imap_host: str | None = None
    imap_port: int | None = None
    imap_tls: bool = True
    imap_username_set: bool = False
    imap_password_set: bool = False
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_account(cls, account: MailAccount) -> MailAccountView:
        return cls(**account.model_dump(exclude={"owner_id"}))


@dataclass(frozen=True, slots=True)
class MailCredentials:
    username: str | None
    password: str | None

    def __repr__(self) -> str:  # never leak credentials through repr/logging
        return "MailCredentials(username=***, password=***)"


@dataclass(frozen=True, slots=True)
class MailAccountSecrets:
    smtp: MailCredentials = field(default_factory=lambda: MailCredentials(None, None))
    imap: MailCredentials = field(default_factory=lambda: MailCredentials(None, None))


@dataclass(frozen=True, slots=True)
class MailAccountCreateRecord:
    label: str
    mode: MailAccountMode
    enabled: bool
    access: MailAccess
    smtp_host: str | None
    smtp_port: int | None
    smtp_tls: bool
    smtp_username: str | None
    smtp_password: str | None
    imap_host: str | None
    imap_port: int | None
    imap_tls: bool
    imap_username: str | None
    imap_password: str | None


@dataclass(frozen=True, slots=True)
class MailAccountUpdateRecord:
    label: str | None = None
    mode: MailAccountMode | None = None
    enabled: bool | None = None
    access: MailAccess | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_tls: bool | None = None
    smtp_username: str | None = None
    smtp_password: str | None = None
    clear_smtp_credentials: bool = False
    imap_host: str | None = None
    imap_port: int | None = None
    imap_tls: bool | None = None
    imap_username: str | None = None
    imap_password: str | None = None
    clear_imap_credentials: bool = False


class MailRepository(Protocol):
    async def list_accounts(self, owner_id: UUID) -> list[MailAccount]: ...

    async def get_account(self, owner_id: UUID, account_id: UUID) -> MailAccount: ...

    async def create_account(
        self, owner_id: UUID, record: MailAccountCreateRecord
    ) -> MailAccount: ...

    async def update_account(
        self, owner_id: UUID, account_id: UUID, record: MailAccountUpdateRecord
    ) -> MailAccount: ...

    async def delete_account(self, owner_id: UUID, account_id: UUID) -> None: ...

    async def read_secrets(
        self, owner_id: UUID, account_id: UUID
    ) -> MailAccountSecrets: ...

    async def list_allowlist(self, owner_id: UUID) -> list[str]: ...

    async def add_allowlist(self, owner_id: UUID, address: str) -> list[str]: ...

    async def remove_allowlist(self, owner_id: UUID, address: str) -> list[str]: ...
