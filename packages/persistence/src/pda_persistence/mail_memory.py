"""In-memory mail account store with the same AEAD encryption contract as PostgreSQL."""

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
    MailMissing,
    validate_update_mode,
)
from pda_persistence.settings import ChatCipher


class InMemoryMailStore:
    """Owner-scoped synthetic adapter used by unit tests and unconfigured apps."""

    def __init__(self, cipher: ChatCipher | None = None) -> None:
        # The in-memory store keeps secrets in process memory only; tests that
        # check ciphertext at rest exercise PostgresMailStore.
        self._cipher = cipher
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
            smtp_host=record.smtp_host,
            smtp_port=record.smtp_port,
            smtp_tls=record.smtp_tls,
            smtp_username_set=record.smtp_username is not None,
            smtp_password_set=record.smtp_password is not None,
            imap_host=record.imap_host,
            imap_port=record.imap_port,
            imap_tls=record.imap_tls,
            imap_username_set=record.imap_username is not None,
            imap_password_set=record.imap_password is not None,
            created_at=now,
            updated_at=now,
        )
        bucket[account_id] = account
        self._secrets[account_id] = MailAccountSecrets(
            smtp=MailCredentials(record.smtp_username, record.smtp_password),
            imap=MailCredentials(record.imap_username, record.imap_password),
        )
        return account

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
        smtp_host = (
            record.smtp_host if record.smtp_host is not None else current.smtp_host
        )
        imap_host = (
            record.imap_host if record.imap_host is not None else current.imap_host
        )
        validate_update_mode(new_mode, smtp_host=smtp_host, imap_host=imap_host)
        secrets = self._secrets.get(account_id, MailAccountSecrets())
        smtp = secrets.smtp
        imap = secrets.imap
        if record.clear_smtp_credentials:
            smtp = MailCredentials(None, None)
        elif record.smtp_username is not None or record.smtp_password is not None:
            smtp = MailCredentials(
                record.smtp_username
                if record.smtp_username is not None
                else smtp.username,
                record.smtp_password
                if record.smtp_password is not None
                else smtp.password,
            )
        if record.clear_imap_credentials:
            imap = MailCredentials(None, None)
        elif record.imap_username is not None or record.imap_password is not None:
            imap = MailCredentials(
                record.imap_username
                if record.imap_username is not None
                else imap.username,
                record.imap_password
                if record.imap_password is not None
                else imap.password,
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
                "smtp_host": smtp_host,
                "smtp_port": (
                    record.smtp_port
                    if record.smtp_port is not None
                    else current.smtp_port
                ),
                "smtp_tls": (
                    record.smtp_tls if record.smtp_tls is not None else current.smtp_tls
                ),
                "smtp_username_set": smtp.username is not None,
                "smtp_password_set": smtp.password is not None,
                "imap_host": imap_host,
                "imap_port": (
                    record.imap_port
                    if record.imap_port is not None
                    else current.imap_port
                ),
                "imap_tls": (
                    record.imap_tls if record.imap_tls is not None else current.imap_tls
                ),
                "imap_username_set": imap.username is not None,
                "imap_password_set": imap.password is not None,
                "updated_at": datetime.now(UTC),
            }
        )
        bucket[account_id] = updated
        self._secrets[account_id] = MailAccountSecrets(smtp=smtp, imap=imap)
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
