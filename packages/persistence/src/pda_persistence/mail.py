"""PostgreSQL mail accounts, encrypted SMTP/IMAP credentials, and allowlist."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg

from pda_mail.model import (
    MailAccess,
    MailAccount,
    MailAccountCreateRecord,
    MailAccountMode,
    MailAccountSecrets,
    MailAccountUpdateRecord,
    MailConflict,
    MailCredentials,
    MailMissing,
    MailUnavailable,
    validate_update_mode,
)
from pda_persistence.settings import ChatCipher

_ENCRYPTED_FIELDS = (
    "smtp_username",
    "smtp_password",
    "imap_username",
    "imap_password",
)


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


class PostgresMailStore:
    """Owner-scoped mail account store. Credentials are AEAD-encrypted at rest."""

    def __init__(self, pool: asyncpg.Pool, cipher: ChatCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except (asyncpg.PostgresError, OSError, TimeoutError, ValueError) as exc:
            raise MailUnavailable from exc

    def _account_from_row(self, row: asyncpg.Record) -> MailAccount:
        return MailAccount(
            id=row["id"],
            owner_id=row["owner_id"],
            label=row["label"],
            mode=row["mode"],
            enabled=row["enabled"],
            access=MailAccess(
                read=bool(row["access_read"]), write=bool(row["access_write"])
            ),
            smtp_host=row["smtp_host"],
            smtp_port=row["smtp_port"],
            smtp_tls=row["smtp_tls"],
            smtp_username_set=row["smtp_username_cipher"] is not None,
            smtp_password_set=row["smtp_password_cipher"] is not None,
            imap_host=row["imap_host"],
            imap_port=row["imap_port"],
            imap_tls=row["imap_tls"],
            imap_username_set=row["imap_username_cipher"] is not None,
            imap_password_set=row["imap_password_cipher"] is not None,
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
        async with self._connection() as connection:
            rows = await connection.fetch(
                "SELECT * FROM mail_account WHERE owner_id=$1 ORDER BY created_at, id",
                owner_id,
            )
        return [self._account_from_row(row) for row in rows]

    async def get_account(self, owner_id: UUID, account_id: UUID) -> MailAccount:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM mail_account WHERE id=$1 AND owner_id=$2",
                account_id,
                owner_id,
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
            owner_id,
            account_id,
            "smtp",
            record.smtp_username,
            record.smtp_password,
        )
        imap_cipher, imap_version = self._encrypt_pair(
            owner_id,
            account_id,
            "imap",
            record.imap_username,
            record.imap_password,
        )
        async with self._connection() as connection:
            try:
                row = await connection.fetchrow(
                    """INSERT INTO mail_account
                           (id, owner_id, label, mode, enabled, access_read, access_write,
                            smtp_host, smtp_port, smtp_tls,
                            smtp_username_cipher, smtp_username_key_version,
                            smtp_password_cipher, smtp_password_key_version,
                            imap_host, imap_port, imap_tls,
                            imap_username_cipher, imap_username_key_version,
                            imap_password_cipher, imap_password_key_version,
                            created_at, updated_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,
                               $8,$9,$10,
                               $11,$12,$11,$12,
                               $13,$14,$15,
                               $16,$17,$16,$17,
                               $18,$18)
                       RETURNING *""",
                    account_id,
                    owner_id,
                    record.label,
                    record.mode,
                    record.enabled,
                    record.access.read,
                    record.access.write,
                    record.smtp_host,
                    record.smtp_port,
                    record.smtp_tls,
                    smtp_cipher,
                    smtp_version,
                    record.imap_host,
                    record.imap_port,
                    record.imap_tls,
                    imap_cipher,
                    imap_version,
                    now,
                )
            except asyncpg.UniqueViolationError:
                raise MailConflict("mail_account_label_conflict") from None
        assert row is not None
        return self._account_from_row(row)

    async def update_account(
        self, owner_id: UUID, account_id: UUID, record: MailAccountUpdateRecord
    ) -> MailAccount:
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                "SELECT * FROM mail_account WHERE id=$1 AND owner_id=$2 FOR UPDATE",
                account_id,
                owner_id,
            )
            if row is None:
                raise MailMissing
            current = self._account_from_row(row)
            new_mode: MailAccountMode = record.mode or current.mode
            smtp_host = (
                record.smtp_host if record.smtp_host is not None else current.smtp_host
            )
            imap_host = (
                record.imap_host if record.imap_host is not None else current.imap_host
            )
            validate_update_mode(new_mode, smtp_host=smtp_host, imap_host=imap_host)

            smtp_pair: tuple[bytes | None, int | None] = (
                row["smtp_username_cipher"],
                row["smtp_username_key_version"],
            )
            imap_pair: tuple[bytes | None, int | None] = (
                row["imap_username_cipher"],
                row["imap_username_key_version"],
            )

            if record.clear_smtp_credentials:
                smtp_pair = (None, None)
            elif record.smtp_username is not None or record.smtp_password is not None:
                existing = self._decrypt_pair(
                    owner_id, account_id, "smtp", smtp_pair[0], smtp_pair[1]
                )
                username = (
                    record.smtp_username
                    if record.smtp_username is not None
                    else existing.username
                )
                password = (
                    record.smtp_password
                    if record.smtp_password is not None
                    else existing.password
                )
                smtp_pair = self._encrypt_pair(
                    owner_id, account_id, "smtp", username, password
                )

            if record.clear_imap_credentials:
                imap_pair = (None, None)
            elif record.imap_username is not None or record.imap_password is not None:
                existing = self._decrypt_pair(
                    owner_id, account_id, "imap", imap_pair[0], imap_pair[1]
                )
                username = (
                    record.imap_username
                    if record.imap_username is not None
                    else existing.username
                )
                password = (
                    record.imap_password
                    if record.imap_password is not None
                    else existing.password
                )
                imap_pair = self._encrypt_pair(
                    owner_id, account_id, "imap", username, password
                )
            smtp_username_cipher, smtp_username_version = smtp_pair
            imap_username_cipher, imap_username_version = imap_pair

            now = datetime.now(UTC)
            try:
                updated = await connection.fetchrow(
                    """UPDATE mail_account
                          SET label=$3, mode=$4, enabled=$5,
                              access_read=$6, access_write=$7,
                              smtp_host=$8, smtp_port=$9, smtp_tls=$10,
                              smtp_username_cipher=$11, smtp_username_key_version=$12,
                              smtp_password_cipher=$11, smtp_password_key_version=$12,
                              imap_host=$13, imap_port=$14, imap_tls=$15,
                              imap_username_cipher=$16, imap_username_key_version=$17,
                              imap_password_cipher=$16, imap_password_key_version=$17,
                              updated_at=$18
                        WHERE id=$1 AND owner_id=$2
                        RETURNING *""",
                    account_id,
                    owner_id,
                    record.label if record.label is not None else current.label,
                    new_mode,
                    record.enabled if record.enabled is not None else current.enabled,
                    record.access.read
                    if record.access is not None
                    else current.access.read,
                    record.access.write
                    if record.access is not None
                    else current.access.write,
                    smtp_host,
                    record.smtp_port
                    if record.smtp_port is not None
                    else current.smtp_port,
                    record.smtp_tls
                    if record.smtp_tls is not None
                    else current.smtp_tls,
                    smtp_username_cipher,
                    smtp_username_version,
                    imap_host,
                    record.imap_port
                    if record.imap_port is not None
                    else current.imap_port,
                    record.imap_tls
                    if record.imap_tls is not None
                    else current.imap_tls,
                    imap_username_cipher,
                    imap_username_version,
                    now,
                )
            except asyncpg.UniqueViolationError:
                raise MailConflict("mail_account_label_conflict") from None
        assert updated is not None
        return self._account_from_row(updated)

    async def delete_account(self, owner_id: UUID, account_id: UUID) -> None:
        async with self._connection() as connection:
            result = await connection.execute(
                "DELETE FROM mail_account WHERE id=$1 AND owner_id=$2",
                account_id,
                owner_id,
            )
        if result == "DELETE 0":
            raise MailMissing

    async def read_secrets(
        self, owner_id: UUID, account_id: UUID
    ) -> MailAccountSecrets:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM mail_account WHERE id=$1 AND owner_id=$2",
                account_id,
                owner_id,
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
        async with self._connection() as connection:
            rows = await connection.fetch(
                "SELECT address FROM mail_recipient_allowlist "
                "WHERE owner_id=$1 ORDER BY address",
                owner_id,
            )
        return [str(row["address"]) for row in rows]

    async def add_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        async with self._connection() as connection:
            await connection.execute(
                """INSERT INTO mail_recipient_allowlist (owner_id, address, created_at)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (owner_id, address) DO NOTHING""",
                owner_id,
                address,
                datetime.now(UTC),
            )
        return await self.list_allowlist(owner_id)

    async def remove_allowlist(self, owner_id: UUID, address: str) -> list[str]:
        async with self._connection() as connection:
            await connection.execute(
                "DELETE FROM mail_recipient_allowlist WHERE owner_id=$1 AND address=$2",
                owner_id,
                address,
            )
        return await self.list_allowlist(owner_id)
