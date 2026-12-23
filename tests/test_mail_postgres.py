"""Seam: Postgres mail store - encrypted credentials at rest, owner isolation, allowlist uniqueness."""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import asyncpg

from pda_mail.model import (
    MailAccess,
    MailAccountCreateRecord,
    MailAccountUpdateRecord,
    MailConflict,
    MailMissing,
)
from pda_persistence.mail import PostgresMailStore
from pda_persistence.migrations import apply_migrations
from pda_persistence.settings import ChatCipher


def test_postgres_mail_store_encrypts_credentials_and_isolates_owners(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise(postgres_dsn))


async def exercise(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) == list(range(1, 20))
    owner_id = uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        await pool.execute("INSERT INTO owner (id) VALUES ($1)", owner_id)
        store = PostgresMailStore(pool, cipher)

        created = await store.create_account(
            owner_id,
            MailAccountCreateRecord(
                label="work",
                mode="smtp_imap",
                enabled=True,
                access=MailAccess(read=True, write=False),
                smtp_host="smtp.example.test",
                smtp_port=587,
                smtp_tls=True,
                smtp_username="sender@example.test",
                smtp_password="smtp-plaintext-secret",
                imap_host="imap.example.test",
                imap_port=993,
                imap_tls=True,
                imap_username="sender@example.test",
                imap_password="imap-plaintext-secret",
            ),
        )
        assert created.access == MailAccess(read=True, write=False)
        assert created.smtp_username_set and created.smtp_password_set
        assert created.imap_username_set and created.imap_password_set

        raw = await pool.fetchrow(
            """SELECT smtp_username_cipher, smtp_password_cipher,
                      imap_username_cipher, imap_password_cipher
               FROM mail_account WHERE id=$1""",
            created.id,
        )
        assert raw is not None
        for column in (
            "smtp_username_cipher",
            "smtp_password_cipher",
            "imap_username_cipher",
            "imap_password_cipher",
        ):
            blob = bytes(raw[column])
            assert b"sender@example.test" not in blob
            assert b"plaintext-secret" not in blob
        assert "smtp-plaintext-secret" not in created.model_dump_json()

        secrets = await store.read_secrets(owner_id, created.id)
        assert secrets.smtp.username == "sender@example.test"
        assert secrets.smtp.password == "smtp-plaintext-secret"
        assert secrets.imap.password == "imap-plaintext-secret"

        updated = await store.update_account(
            owner_id,
            created.id,
            MailAccountUpdateRecord(
                enabled=False,
                access=MailAccess(read=False, write=True),
                clear_imap_credentials=True,
            ),
        )
        assert updated.enabled is False
        assert updated.access == MailAccess(read=False, write=True)
        assert updated.imap_username_set is False
        assert updated.imap_password_set is False
        assert updated.smtp_password_set is True
        rotated = await store.read_secrets(owner_id, created.id)
        assert rotated.smtp.password == "smtp-plaintext-secret"
        assert rotated.imap.username is None and rotated.imap.password is None

        try:
            await store.create_account(
                owner_id,
                MailAccountCreateRecord(
                    label="work",
                    mode="smtp",
                    enabled=True,
                    access=MailAccess(),
                    smtp_host="smtp.example.test",
                    smtp_port=None,
                    smtp_tls=True,
                    smtp_username=None,
                    smtp_password=None,
                    imap_host=None,
                    imap_port=None,
                    imap_tls=True,
                    imap_username=None,
                    imap_password=None,
                ),
            )
            raise AssertionError("expected MailConflict")
        except MailConflict:
            pass

        other_owner = uuid4()
        try:
            await store.get_account(other_owner, created.id)
            raise AssertionError("expected MailMissing")
        except MailMissing:
            pass
        assert await store.list_accounts(other_owner) == []

        await store.add_allowlist(owner_id, "ops@example.test")
        await store.add_allowlist(owner_id, "ops@example.test")
        await store.add_allowlist(owner_id, "billing@example.test")
        assert await store.list_allowlist(owner_id) == [
            "billing@example.test",
            "ops@example.test",
        ]
        await store.remove_allowlist(owner_id, "ops@example.test")
        assert await store.list_allowlist(owner_id) == ["billing@example.test"]

        await store.delete_account(owner_id, created.id)
        try:
            await store.get_account(owner_id, created.id)
            raise AssertionError("expected MailMissing")
        except MailMissing:
            pass
