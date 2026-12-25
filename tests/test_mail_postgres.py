"""Seam: Postgres mail store - encrypted credentials at rest, owner isolation, allowlist uniqueness."""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

from sqlalchemy import insert, select

from pda_mail.model import (
    MailAccess,
    MailAccountCreateRecord,
    MailAccountUpdateRecord,
    MailConflict,
    MailEndpointCreate,
    MailEndpointUpdate,
    MailMissing,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.mail import PostgresMailStore
from pda_persistence.schema import mail_account, owner
from pda_persistence.settings import ChatCipher


def test_postgres_mail_store_encrypts_credentials_and_isolates_owners(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise(postgres_dsn))


async def exercise(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMailStore(sessions, cipher)

        created = await store.create_account(
            owner_id,
            MailAccountCreateRecord(
                label="work",
                mode="smtp_imap",
                enabled=True,
                access=MailAccess(read=True, write=False),
                smtp=MailEndpointCreate(
                    host="smtp.example.test",
                    port=587,
                    tls=True,
                    username="sender@example.test",
                    password="smtp-plaintext-secret",
                ),
                imap=MailEndpointCreate(
                    host="imap.example.test",
                    port=993,
                    tls=True,
                    username="sender@example.test",
                    password="imap-plaintext-secret",
                ),
            ),
        )
        assert created.access == MailAccess(read=True, write=False)
        assert created.smtp.username_set and created.smtp.password_set
        assert created.imap.username_set and created.imap.password_set

        async with sessions() as session:
            raw = (
                (
                    await session.execute(
                        select(
                            mail_account.c.smtp_username_cipher,
                            mail_account.c.smtp_password_cipher,
                            mail_account.c.imap_username_cipher,
                            mail_account.c.imap_password_cipher,
                        ).where(mail_account.c.id == created.id)
                    )
                )
                .mappings()
                .first()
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
                imap=MailEndpointUpdate(clear_credentials=True),
            ),
        )
        assert updated.enabled is False
        assert updated.access == MailAccess(read=False, write=True)
        assert updated.imap.username_set is False
        assert updated.imap.password_set is False
        assert updated.smtp.password_set is True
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
                    smtp=MailEndpointCreate(host="smtp.example.test"),
                    imap=MailEndpointCreate(),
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
    finally:
        await engine.dispose()
