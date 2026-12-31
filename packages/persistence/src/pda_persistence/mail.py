"""PostgreSQL mail accounts, encrypted SMTP/IMAP credentials, and allowlist."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_mail.model import (
    MailAccess,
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
    MailUnavailable,
    validate_update_mode,
)
from pda_persistence.db import (
    affected_rows,
    is_unique_violation,
    session_scope,
)
from pda_persistence.schema import mail_account, mail_recipient_allowlist
from pda_persistence.settings import ChatCipher


def _binding(owner_id: UUID, account_id: UUID, field: str) -> bytes:
    # Bind owner, account, and field so ciphertexts cannot be swapped between rows.
    return f"mail-account:{owner_id}:{account_id}:{field}".encode()


def _pack_credentials(username: str | None, password: str | None) -> str:
    return json.dumps(
        {"username": username, "password": password}, separators=(",", ":")
    )


def _unpack_credentials(payload: str) -> MailCredentials:
    data = json.loads(payload)
    return MailCredentials(username=data.get("username"), password=data.get("password"))


def _endpoint_from_row(row, prefix: str) -> MailEndpoint:
    return MailEndpoint(
        host=row[f"{prefix}_host"],
        port=row[f"{prefix}_port"],
        tls=row[f"{prefix}_tls"],
        username_set=row[f"{prefix}_username_cipher"] is not None,
        password_set=row[f"{prefix}_password_cipher"] is not None,
    )


class PostgresMailStore:
    """Owner-scoped mail account store. Credentials are AEAD-encrypted at rest."""

    def __init__(self, session_factory, cipher: ChatCipher) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except (SQLAlchemyError, OSError, TimeoutError, ValueError) as exc:
            raise MailUnavailable from exc

    def _account_from_row(self, row) -> MailAccount:
        return MailAccount(
            id=row["id"],
            owner_id=row["owner_id"],
            label=row["label"],
            mode=row["mode"],
            enabled=row["enabled"],
            access=MailAccess(
                read=bool(row["access_read"]), write=bool(row["access_write"])
            ),
            smtp=_endpoint_from_row(row, "smtp"),
            imap=_endpoint_from_row(row, "imap"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _encrypt_pair(
        self,
        owner_id: UUID,
        account_id: UUID,
        field: str,
        username: str | None,
        password: str | None,
    ) -> tuple[bytes | None, int | None]:
        if username is None and password is None:
            return None, None
        cipher_bytes, version = self._cipher.encrypt(
            _pack_credentials(username, password),
            _binding(owner_id, account_id, field),
        )
        return cipher_bytes, version

    def _decrypt_pair(
        self,
        owner_id: UUID,
        account_id: UUID,
        field: str,
        cipher_bytes: bytes | None,
        version: int | None,
    ) -> MailCredentials:
        if cipher_bytes is None or version is None:
            return MailCredentials(None, None)
        plaintext = self._cipher.decrypt(
            bytes(cipher_bytes),
            int(version),
            _binding(owner_id, account_id, field),
        )
        return _unpack_credentials(plaintext)

    async def list_accounts(self, owner_id: UUID) -> list[MailAccount]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(mail_account)
                        .where(mail_account.c.owner_id == owner_id)
                        .order_by(mail_account.c.created_at, mail_account.c.id)
                    )
                )
                .mappings()
                .all()
            )
        return [self._account_from_row(row) for row in rows]

    async def get_account(self, owner_id: UUID, account_id: UUID) -> MailAccount:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(mail_account).where(
                            mail_account.c.id == account_id,
                            mail_account.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise MailMissing
        return self._account_from_row(row)

    async def create_account(
        self, owner_id: UUID, record: MailAccountCreateRecord
    ) -> MailAccount:
        account_id = uuid4()
        now = datetime.now(UTC)
        smtp_cipher, smtp_version = self._encrypt_pair(
            owner_id, account_id, "smtp", record.smtp.username, record.smtp.password
        )
        imap_cipher, imap_version = self._encrypt_pair(
            owner_id, account_id, "imap", record.imap.username, record.imap.password
        )
        async with self._connection() as session, session.begin():
            try:
                row = (
                    (
                        await session.execute(
                            mail_account.insert()
                            .values(
                                id=account_id,
                                owner_id=owner_id,
                                label=record.label,
                                mode=record.mode,
                                enabled=record.enabled,
                                access_read=record.access.read,
                                access_write=record.access.write,
                                smtp_host=record.smtp.host,
                                smtp_port=record.smtp.port,
                                smtp_tls=record.smtp.tls,
                                smtp_username_cipher=smtp_cipher,
                                smtp_username_key_version=smtp_version,
                                smtp_password_cipher=smtp_cipher,
                                smtp_password_key_version=smtp_version,
                                imap_host=record.imap.host,
                                imap_port=record.imap.port,
                                imap_tls=record.imap.tls,
                                imap_username_cipher=imap_cipher,
                                imap_username_key_version=imap_version,
                                imap_password_cipher=imap_cipher,
                                imap_password_key_version=imap_version,
                                created_at=now,
                                updated_at=now,
                            )
                            .returning(mail_account)
                        )
                    )
                    .mappings()
                    .first()
                )
            except SQLAlchemyError as exc:
                if is_unique_violation(exc):
                    raise MailConflict("mail_account_label_conflict") from None
                raise
        assert row is not None
        return self._account_from_row(row)

    def _merged_pair(
        self,
        owner_id: UUID,
        account_id: UUID,
        field: str,
        current: tuple[bytes | None, int | None],
        patch: MailEndpointUpdate,
    ) -> tuple[bytes | None, int | None]:
        if patch.clear_credentials:
            current = (None, None)
        if patch.username is None and patch.password is None:
            return current
        existing = self._decrypt_pair(
            owner_id, account_id, field, current[0], current[1]
        )
        username = patch.username if patch.username is not None else existing.username
        password = patch.password if patch.password is not None else existing.password
        return self._encrypt_pair(owner_id, account_id, field, username, password)

    async def update_account(
        self, owner_id: UUID, account_id: UUID, record: MailAccountUpdateRecord
    ) -> MailAccount:
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(mail_account)
                        .where(
                            mail_account.c.id == account_id,
                            mail_account.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise MailMissing
            current = self._account_from_row(row)
            new_mode: MailAccountMode = record.mode or current.mode
            smtp_host = (
                record.smtp.host if record.smtp.host is not None else current.smtp.host
            )
            imap_host = (
                record.imap.host if record.imap.host is not None else current.imap.host
            )
            validate_update_mode(new_mode, smtp_host=smtp_host, imap_host=imap_host)

            smtp_pair = self._merged_pair(
                owner_id,
                account_id,
                "smtp",
                (row["smtp_username_cipher"], row["smtp_username_key_version"]),
                record.smtp,
            )
            imap_pair = self._merged_pair(
                owner_id,
                account_id,
                "imap",
                (row["imap_username_cipher"], row["imap_username_key_version"]),
                record.imap,
            )
            smtp_username_cipher, smtp_username_version = smtp_pair
            imap_username_cipher, imap_username_version = imap_pair

            now = datetime.now(UTC)
            try:
                updated = (
                    (
                        await session.execute(
                            update(mail_account)
                            .where(
                                mail_account.c.id == account_id,
                                mail_account.c.owner_id == owner_id,
                            )
                            .values(
                                label=(
                                    record.label
                                    if record.label is not None
                                    else current.label
                                ),
                                mode=new_mode,
                                enabled=(
                                    record.enabled
                                    if record.enabled is not None
                                    else current.enabled
                                ),
                                access_read=(
                                    record.access.read
                                    if record.access is not None
                                    else current.access.read
                                ),
                                access_write=(
                                    record.access.write
                                    if record.access is not None
                                    else current.access.write
                                ),
                                smtp_host=smtp_host,
                                smtp_port=(
                                    record.smtp.port
                                    if record.smtp.port is not None
                                    else current.smtp.port
                                ),
                                smtp_tls=(
                                    record.smtp.tls
                                    if record.smtp.tls is not None
                                    else current.smtp.tls
                                ),
                                smtp_username_cipher=smtp_username_cipher,
                                smtp_username_key_version=smtp_username_version,
                                smtp_password_cipher=smtp_username_cipher,
                                smtp_password_key_version=smtp_username_version,
                                imap_host=imap_host,
                                imap_port=(
                                    record.imap.port
                                    if record.imap.port is not None
                                    else current.imap.port
                                ),
                                imap_tls=(
                                    record.imap.tls
                                    if record.imap.tls is not None
                                    else current.imap.tls
                                ),
                                imap_username_cipher=imap_username_cipher,
                                imap_username_key_version=imap_username_version,
                                imap_password_cipher=imap_username_cipher,
                                imap_password_key_version=imap_username_version,
                                updated_at=now,
                            )
                            .returning(mail_account)
                        )
                    )
                    .mappings()
                    .first()
                )
            except SQLAlchemyError as exc:
                if is_unique_violation(exc):
                    raise MailConflict("mail_account_label_conflict") from None
                raise
        assert updated is not None
        return self._account_from_row(updated)

    async def delete_account(self, owner_id: UUID, account_id: UUID) -> None:
        async with self._connection() as session, session.begin():
            result = await session.execute(
                delete(mail_account).where(
                    mail_account.c.id == account_id,
                    mail_account.c.owner_id == owner_id,
                )
            )
        if not affected_rows(result):
            raise MailMissing

    async def read_secrets(
        self, owner_id: UUID, account_id: UUID
    ) -> MailAccountSecrets:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(mail_account).where(
                            mail_account.c.id == account_id,
                            mail_account.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise MailMissing
        return MailAccountSecrets(
            smtp=self._decrypt_pair(
                owner_id,
                account_id,
                "smtp",
                row["smtp_username_cipher"],
                row["smtp_username_key_version"],
            ),
            imap=self._decrypt_pair(
                owner_id,
                account_id,
                "imap",
                row["imap_username_cipher"],
                row["imap_username_key_version"],
            ),
        )

    async def list_allowlist(self, owner_id: UUID) -> list[str]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(mail_recipient_allowlist.c.address)
                        .where(mail_recipient_allowlist.c.owner_id == owner_id)
                        .order_by(mail_recipient_allowlist.c.address)
                    )
                )
                .scalars()
                .all()
            )
        return [str(address) for address in rows]

    async def add_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        async with self._connection() as session, session.begin():
            await session.execute(
                insert(mail_recipient_allowlist)
                .values(
                    owner_id=owner_id,
                    address=address,
                    created_at=datetime.now(UTC),
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "address"])
            )
        return await self.list_allowlist(owner_id)

    async def remove_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        async with self._connection() as session, session.begin():
            await session.execute(
                delete(mail_recipient_allowlist).where(
                    mail_recipient_allowlist.c.owner_id == owner_id,
                    mail_recipient_allowlist.c.address == address,
                )
            )
        return await self.list_allowlist(owner_id)
