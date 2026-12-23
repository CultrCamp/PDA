"""Mail account and allowlist management service (route -> service -> repository)."""

from __future__ import annotations

from uuid import UUID

from pda_mail.model import (
    MailAccount,
    MailAccountCreate,
    MailAccountCreateRecord,
    MailAccountSecrets,
    MailAccountUpdate,
    MailAccountUpdateRecord,
    MailRepository,
    normalize_recipient,
)
from pda_mail.policy import MailAccessPolicy, MailUsage, RecipientWhitelist


class MailAccountService:
    """Manage accounts, R/W access, credentials, and the recipient allowlist."""

    def __init__(self, repository: MailRepository) -> None:
        self.repository = repository

    async def list_accounts(self, owner_id: UUID) -> list[MailAccount]:
        return await self.repository.list_accounts(owner_id)

    async def get_account(self, owner_id: UUID, account_id: UUID) -> MailAccount:
        return await self.repository.get_account(owner_id, account_id)

    async def create_account(
        self, owner_id: UUID, data: MailAccountCreate
    ) -> MailAccount:
        return await self.repository.create_account(
            owner_id,
            MailAccountCreateRecord(
                label=data.label,
                mode=data.mode,
                enabled=data.enabled,
                access=data.access,
                smtp_host=data.smtp_host,
                smtp_port=data.smtp_port,
                smtp_tls=data.smtp_tls,
                smtp_username=data.smtp_username,
                smtp_password=data.smtp_password,
                imap_host=data.imap_host,
                imap_port=data.imap_port,
                imap_tls=data.imap_tls,
                imap_username=data.imap_username,
                imap_password=data.imap_password,
            ),
        )

    async def update_account(
        self, owner_id: UUID, account_id: UUID, data: MailAccountUpdate
    ) -> MailAccount:
        return await self.repository.update_account(
            owner_id,
            account_id,
            MailAccountUpdateRecord(
                label=data.label,
                mode=data.mode,
                enabled=data.enabled,
                access=data.access,
                smtp_host=data.smtp_host,
                smtp_port=data.smtp_port,
                smtp_tls=data.smtp_tls,
                smtp_username=data.smtp_username,
                smtp_password=data.smtp_password,
                clear_smtp_credentials=data.clear_smtp_credentials,
                imap_host=data.imap_host,
                imap_port=data.imap_port,
                imap_tls=data.imap_tls,
                imap_username=data.imap_username,
                imap_password=data.imap_password,
                clear_imap_credentials=data.clear_imap_credentials,
            ),
        )

    async def delete_account(self, owner_id: UUID, account_id: UUID) -> None:
        await self.repository.delete_account(owner_id, account_id)

    async def read_secrets(
        self, owner_id: UUID, account_id: UUID
    ) -> MailAccountSecrets:
        return await self.repository.read_secrets(owner_id, account_id)

    async def list_allowlist(self, owner_id: UUID) -> list[str]:
        return await self.repository.list_allowlist(owner_id)

    async def add_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        return await self.repository.add_allowlist(
            owner_id, normalize_recipient(address)
        )

    async def remove_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        return await self.repository.remove_allowlist(
            owner_id, normalize_recipient(address)
        )

    async def whitelist(self, owner_id: UUID) -> RecipientWhitelist:
        return RecipientWhitelist(await self.repository.list_allowlist(owner_id))

    async def policy_for(
        self,
        owner_id: UUID,
        account_id: UUID | None,
        usage: MailUsage,
    ) -> MailAccessPolicy:
        """Build the usage policy for an account, or the send-only sidechannel path."""
        if usage is MailUsage.SIDECHANNEL:
            return MailAccessPolicy(usage, whitelist=await self.whitelist(owner_id))
        if account_id is None:
            raise ValueError("account_required")
        account = await self.repository.get_account(owner_id, account_id)
        return MailAccessPolicy(
            usage,
            access=account.access,
            mode=account.mode,
            enabled=account.enabled,
            whitelist=await self.whitelist(owner_id),
        )
