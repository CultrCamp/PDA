"""In-memory mail account store used by unit tests and unconfigured apps.

Secrets are kept in process memory only (no encryption at rest); tests that
verify ciphertext at rest exercise ``PostgresMailStore``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from pda_mail.model import (
    MailAccount,
    MailAccountCreateRecord,
    MailAccountMode,
    MailAccountSecrets,
    MailAccountUpdateRecord,
    MailConflict,
    MailCredentials,
    MailEndpoint,
    MailEndpointUpdate,
    MailMissing,
    validate_update_mode,
)


class InMemoryMailStore:
    """Owner-scoped synthetic adapter used by unit tests and unconfigured apps."""

    def __init__(self) -> None:
        self._accounts: dict[UUID, dict[UUID, MailAccount]] = {}
        self._secrets: dict[UUID, MailAccountSecrets] = {}
        self._allowlist: dict[UUID, set[str]] = {}

    async def list_accounts(self, owner_id: UUID) -> list[MailAccount]:
        items = list(self._accounts.get(owner_id, {}).values())
        items.sort(key=lambda item: (item.created_at, str(item.id)))
        return items

    async def get_account(self, owner_id: UUID, account_id: UUID) -> MailAccount:
        account = self._accounts.get(owner_id, {}).get(account_id)
        if account is None:
            raise MailMissing
        return account

    async def create_account(
        self, owner_id: UUID, record: MailAccountCreateRecord
    ) -> MailAccount:
        bucket = self._accounts.setdefault(owner_id, {})
        if any(item.label == record.label for item in bucket.values()):
            raise MailConflict("mail_account_label_conflict")
        account_id = uuid4()
        now = datetime.now(UTC)
        account = MailAccount(
            id=account_id,
            owner_id=owner_id,
            label=record.label,
            mode=record.mode,
            enabled=record.enabled,
            access=record.access,
            smtp=MailEndpoint(
                host=record.smtp.host,
                port=record.smtp.port,
                tls=record.smtp.tls,
                username_set=record.smtp.username is not None,
                password_set=record.smtp.password is not None,
            ),
            imap=MailEndpoint(
                host=record.imap.host,
                port=record.imap.port,
                tls=record.imap.tls,
                username_set=record.imap.username is not None,
                password_set=record.imap.password is not None,
            ),
            created_at=now,
            updated_at=now,
        )
        bucket[account_id] = account
        self._secrets[account_id] = MailAccountSecrets(
            smtp=MailCredentials(record.smtp.username, record.smtp.password),
            imap=MailCredentials(record.imap.username, record.imap.password),
        )
        return account

    def _merge_endpoint(
        self, current: MailEndpoint, patch: MailEndpointUpdate
    ) -> MailEndpoint:
        return current.model_copy(
            update={
                "host": patch.host if patch.host is not None else current.host,
                "port": patch.port if patch.port is not None else current.port,
                "tls": patch.tls if patch.tls is not None else current.tls,
            }
        )

    def _merge_credentials(
        self, current: MailCredentials, patch: MailEndpointUpdate
    ) -> MailCredentials:
        if patch.clear_credentials:
            current = MailCredentials(None, None)
        return MailCredentials(
            patch.username if patch.username is not None else current.username,
            patch.password if patch.password is not None else current.password,
        )

    async def update_account(
        self, owner_id: UUID, account_id: UUID, record: MailAccountUpdateRecord
    ) -> MailAccount:
        bucket = self._accounts.get(owner_id, {})
        current = bucket.get(account_id)
        if current is None:
            raise MailMissing
        if record.label is not None and any(
            other_id != account_id and item.label == record.label
            for other_id, item in bucket.items()
        ):
            raise MailConflict("mail_account_label_conflict")
        new_mode: MailAccountMode = record.mode or current.mode
        smtp = self._merge_endpoint(current.smtp, record.smtp)
        imap = self._merge_endpoint(current.imap, record.imap)
        validate_update_mode(new_mode, smtp_host=smtp.host, imap_host=imap.host)
        secrets = self._secrets.get(account_id, MailAccountSecrets())
        smtp_credentials = self._merge_credentials(secrets.smtp, record.smtp)
        imap_credentials = self._merge_credentials(secrets.imap, record.imap)
        smtp = smtp.model_copy(
            update={
                "username_set": smtp_credentials.username is not None,
                "password_set": smtp_credentials.password is not None,
            }
        )
        imap = imap.model_copy(
            update={
                "username_set": imap_credentials.username is not None,
                "password_set": imap_credentials.password is not None,
            }
        )
        updated = current.model_copy(
            update={
                "label": record.label if record.label is not None else current.label,
                "mode": new_mode,
                "enabled": (
                    record.enabled if record.enabled is not None else current.enabled
                ),
                "access": (
                    record.access if record.access is not None else current.access
                ),
                "smtp": smtp,
                "imap": imap,
                "updated_at": datetime.now(UTC),
            }
        )
        bucket[account_id] = updated
        self._secrets[account_id] = MailAccountSecrets(
            smtp=smtp_credentials, imap=imap_credentials
        )
        return updated

    async def delete_account(self, owner_id: UUID, account_id: UUID) -> None:
        bucket = self._accounts.get(owner_id, {})
        if account_id not in bucket:
            raise MailMissing
        del bucket[account_id]
        self._secrets.pop(account_id, None)

    async def read_secrets(
        self, owner_id: UUID, account_id: UUID
    ) -> MailAccountSecrets:
        await self.get_account(owner_id, account_id)
        return self._secrets.get(account_id, MailAccountSecrets())

    async def list_allowlist(self, owner_id: UUID) -> list[str]:
        return sorted(self._allowlist.get(owner_id, set()))

    async def add_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        self._allowlist.setdefault(owner_id, set()).add(address)
        return await self.list_allowlist(owner_id)

    async def remove_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        self._allowlist.setdefault(owner_id, set()).discard(address)
        return await self.list_allowlist(owner_id)
