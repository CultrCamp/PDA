"""Attachment persistence contracts and PostgreSQL store (FR-17, DATA_MODEL §2.3).

Original bytes and derived text are encrypted with per-record data keys.
Expiry or deletion clears the original blob and derived text together.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_attachments import DEFAULT_LIMITS, ParsedAttachment
from pda_persistence.chat import (
    AttachmentGone,
    AttachmentView,
    ChatConflict,
    ChatMissing,
    ChatUnavailable,
    TurnAttachment,
)
from pda_persistence.db import affected_rows
from pda_persistence.schema import (
    attachment_blob,
    conversation,
    message,
    message_attachment,
)
from pda_persistence.settings import ChatCipher

RETENTION_BATCH_SIZE = 1000


def blob_binding(ref: UUID) -> bytes:
    return b"attachment-blob:" + ref.bytes


def name_binding(attachment_id: UUID) -> bytes:
    return b"attachment-name:" + attachment_id.bytes


def derived_binding(attachment_id: UUID) -> bytes:
    return b"attachment-derived:" + attachment_id.bytes


def attachment_view(
    row: dict,
    *,
    filename: str | None,
    now: datetime | None = None,
) -> AttachmentView:
    expires_at = row.get("expires_at")
    status = row["status"]
    current = now or datetime.now(UTC)
    expired = status in ("expired", "deleted") or (
        expires_at is not None and expires_at <= current and status != "attached"
    )
    return AttachmentView(
        id=row["id"],
        conversation_id=row.get("conversation_id"),
        message_id=row.get("message_id"),
        filename=filename,
        kind=row["kind"],
        mime=row["mime"],
        size=int(row["size"]),
        content_hash=row["content_hash"],
        consent=bool(row["consent"]),
        persistence=bool(row["persistence"]),
        status=status,
        expires_at=expires_at,
        expired=expired,
        created_at=row["created_at"],
        has_derived=row.get("derived_cipher") is not None,
    )


def _decrypt_name(cipher: ChatCipher, row: dict) -> str | None:
    content = row.get("filename_cipher")
    version = row.get("filename_key_version")
    if content is None or version is None:
        return None
    return cipher.decrypt(content, version, name_binding(row["id"]))


def _decrypt_derived(cipher: ChatCipher, row: dict) -> str | None:
    content = row.get("derived_cipher")
    version = row.get("derived_key_version")
    if content is None or version is None:
        return None
    return cipher.decrypt(content, version, derived_binding(row["id"]))


def _attachment_columns() -> tuple:
    return (
        message_attachment.c.id,
        message_attachment.c.owner_id,
        message_attachment.c.conversation_id,
        message_attachment.c.message_id,
        message_attachment.c.ref,
        message_attachment.c.filename_cipher,
        message_attachment.c.filename_key_version,
        message_attachment.c.kind,
        message_attachment.c.mime,
        message_attachment.c.size,
        message_attachment.c.content_hash,
        message_attachment.c.consent,
        message_attachment.c.persistence,
        message_attachment.c.status,
        message_attachment.c.derived_cipher,
        message_attachment.c.derived_key_version,
        message_attachment.c.expires_at,
        message_attachment.c.created_at,
        message_attachment.c.deleted_at,
    )


async def load_message_attachments(
    session: AsyncSession, cipher: ChatCipher, message_ids: Sequence[UUID]
) -> dict[UUID, tuple[AttachmentView, ...]]:
    if not message_ids:
        return {}
    rows = (
        (
            await session.execute(
                select(*_attachment_columns())
                .where(message_attachment.c.message_id.in_(list(message_ids)))
                .order_by(message_attachment.c.created_at, message_attachment.c.id)
            )
        )
        .mappings()
        .all()
    )
    grouped: dict[UUID, list[AttachmentView]] = {}
    for row in rows:
        grouped.setdefault(row["message_id"], []).append(
            attachment_view(dict(row), filename=_decrypt_name(cipher, dict(row)))
        )
    return {key: tuple(value) for key, value in grouped.items()}


async def message_attachment_ids(session: AsyncSession, message_id: UUID) -> list[UUID]:
    rows = (
        await session.execute(
            select(message_attachment.c.id).where(
                message_attachment.c.message_id == message_id
            )
        )
    ).all()
    return [row[0] for row in rows]


async def attach_to_message(
    session: AsyncSession,
    *,
    owner_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    attachment_ids: Sequence[UUID],
) -> None:
    """Bind uploaded, consented attachments to one user message atomically."""
    if not attachment_ids:
        return
    unique_ids = list(dict.fromkeys(attachment_ids))
    if len(unique_ids) > DEFAULT_LIMITS.max_per_message:
        raise ChatConflict("attachment_limit")
    expires = (
        select(message.c.expires_at).where(message.c.id == message_id).scalar_subquery()
    )
    result = await session.execute(
        update(message_attachment)
        .where(
            message_attachment.c.id.in_(unique_ids),
            message_attachment.c.owner_id == owner_id,
            message_attachment.c.conversation_id == conversation_id,
            message_attachment.c.status == "uploaded",
            message_attachment.c.message_id.is_(None),
            message_attachment.c.deleted_at.is_(None),
            message_attachment.c.consent.is_(True),
            or_(
                message_attachment.c.expires_at.is_(None),
                message_attachment.c.expires_at > func.now(),
            ),
        )
        .values(message_id=message_id, status="attached", expires_at=expires)
    )
    if affected_rows(result) != len(unique_ids):
        raise ChatConflict("attachment_unavailable")


async def expire_attachments(
    session: AsyncSession, attachment_ids: Sequence[UUID], now: datetime
) -> int:
    unique_ids = list(dict.fromkeys(attachment_ids))
    if not unique_ids:
        return 0
    expired = 0
    for start in range(0, len(unique_ids), RETENTION_BATCH_SIZE):
        chunk = unique_ids[start : start + RETENTION_BATCH_SIZE]
        refs = (
            (
                await session.execute(
                    select(message_attachment.c.ref).where(
                        message_attachment.c.id.in_(chunk),
                        message_attachment.c.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        if not refs:
            continue
        result = await session.execute(
            update(message_attachment)
            .where(
                message_attachment.c.id.in_(chunk),
                message_attachment.c.deleted_at.is_(None),
            )
            .values(
                status="expired",
                deleted_at=now,
                derived_cipher=None,
                derived_key_version=None,
                ref=None,
            )
        )
        for ref_start in range(0, len(refs), RETENTION_BATCH_SIZE):
            ref_chunk = refs[ref_start : ref_start + RETENTION_BATCH_SIZE]
            await session.execute(
                delete(attachment_blob).where(attachment_blob.c.ref.in_(ref_chunk))
            )
        expired += affected_rows(result)
    return expired


async def expire_message_attachments(
    session: AsyncSession, message_ids: Sequence[UUID], now: datetime
) -> int:
    if not message_ids:
        return 0
    ids = (
        (
            await session.execute(
                select(message_attachment.c.id).where(
                    message_attachment.c.message_id.in_(list(message_ids)),
                    message_attachment.c.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return await expire_attachments(session, ids, now)


async def expire_nonpersistent_attachments(
    session: AsyncSession, turn_id: UUID, now: datetime
) -> int:
    """Clear originals of attachments that were marked non-persistent once the turn ends."""
    ids = (
        (
            await session.execute(
                select(message_attachment.c.id)
                .join(message, message.c.id == message_attachment.c.message_id)
                .where(
                    message.c.turn_id == turn_id,
                    message.c.role == "user",
                    message_attachment.c.persistence.is_(False),
                    message_attachment.c.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return await expire_attachments(session, ids, now)


async def expire_stale_uploads(
    session: AsyncSession, owner_id: UUID, now: datetime
) -> int:
    ids = (
        (
            await session.execute(
                select(message_attachment.c.id).where(
                    message_attachment.c.owner_id == owner_id,
                    message_attachment.c.message_id.is_(None),
                    message_attachment.c.status == "uploaded",
                    message_attachment.c.deleted_at.is_(None),
                    message_attachment.c.expires_at.is_not(None),
                    message_attachment.c.expires_at <= now,
                )
            )
        )
        .scalars()
        .all()
    )
    return await expire_attachments(session, ids, now)


async def delete_conversation_attachments(
    session: AsyncSession, conversation_id: UUID
) -> None:
    refs = (
        (
            await session.execute(
                select(message_attachment.c.ref).where(
                    message_attachment.c.conversation_id == conversation_id,
                    message_attachment.c.ref.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    await session.execute(
        delete(message_attachment).where(
            message_attachment.c.conversation_id == conversation_id
        )
    )
    if refs:
        await session.execute(
            delete(attachment_blob).where(attachment_blob.c.ref.in_(refs))
        )


async def recalculate_attachment_expiry(
    session: AsyncSession, owner_id: UUID, retention_days: int
) -> None:
    from pda_persistence.postgres import make_interval

    await session.execute(
        update(message_attachment)
        .where(
            message_attachment.c.message_id == message.c.id,
            message_attachment.c.deleted_at.is_(None),
            message_attachment.c.status == "attached",
            message.c.conversation_id == conversation.c.id,
            conversation.c.owner_id == owner_id,
            message.c.expired_at.is_(None),
        )
        .values(expires_at=message.c.created_at + make_interval(days=retention_days))
    )


class PostgresAttachmentStore:
    """Encrypted attachment storage shared by the API and chat worker."""

    def __init__(self, session_factory, cipher: ChatCipher) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._sessions() as session:
                yield session
        except (
            SQLAlchemyError,
            OSError,
            TimeoutError,
            InvalidTag,
            InvalidUnwrap,
            KeyError,
        ):
            raise ChatUnavailable from None

    def _view(self, row: dict, *, now: datetime | None = None) -> AttachmentView:
        return attachment_view(row, filename=_decrypt_name(self._cipher, row), now=now)

    async def create_attachment(
        self,
        owner_id: UUID,
        conversation_id: UUID,
        parsed: ParsedAttachment,
        data: bytes,
        *,
        consent: bool,
        persistence: bool,
        now: datetime | None = None,
    ) -> AttachmentView:
        if not consent:
            raise ValueError("consent_required")
        current = now or datetime.now(UTC)
        attachment_id = uuid4()
        ref = uuid4()
        content_cipher, key_version = self._cipher.encrypt_bytes(
            data, blob_binding(ref)
        )
        filename_cipher, filename_version = self._cipher.encrypt(
            parsed.filename, name_binding(attachment_id)
        )
        if parsed.extracted_text:
            derived_cipher, derived_version = self._cipher.encrypt(
                parsed.extracted_text, derived_binding(attachment_id)
            )
        else:
            derived_cipher, derived_version = None, None
        expires_at = current + timedelta(seconds=DEFAULT_LIMITS.upload_ttl_seconds)
        async with self._connection() as session, session.begin():
            owned = await session.scalar(
                select(conversation.c.id).where(
                    conversation.c.id == conversation_id,
                    conversation.c.owner_id == owner_id,
                )
            )
            if owned is None:
                raise ChatMissing
            await session.execute(
                attachment_blob.insert().values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=content_cipher,
                    key_version=key_version,
                )
            )
            await session.execute(
                message_attachment.insert().values(
                    id=attachment_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=ref,
                    filename_cipher=filename_cipher,
                    filename_key_version=filename_version,
                    kind=parsed.kind,
                    mime=parsed.mime,
                    size=parsed.size,
                    content_hash=parsed.content_hash,
                    consent=True,
                    persistence=persistence,
                    status="uploaded",
                    derived_cipher=derived_cipher,
                    derived_key_version=derived_version,
                    expires_at=expires_at,
                )
            )
        return AttachmentView(
            id=attachment_id,
            conversation_id=conversation_id,
            message_id=None,
            filename=parsed.filename,
            kind=parsed.kind,
            mime=parsed.mime,
            size=parsed.size,
            content_hash=parsed.content_hash,
            consent=True,
            persistence=persistence,
            status="uploaded",
            expires_at=expires_at,
            expired=False,
            created_at=current,
            has_derived=parsed.extracted_text is not None,
        )

    async def list_attachments(
        self, owner_id: UUID, conversation_id: UUID
    ) -> list[AttachmentView]:
        async with self._connection() as session:
            owned = await session.scalar(
                select(conversation.c.id).where(
                    conversation.c.id == conversation_id,
                    conversation.c.owner_id == owner_id,
                )
            )
            if owned is None:
                raise ChatMissing
            rows = (
                (
                    await session.execute(
                        select(*_attachment_columns())
                        .where(
                            message_attachment.c.owner_id == owner_id,
                            message_attachment.c.conversation_id == conversation_id,
                        )
                        .order_by(
                            message_attachment.c.created_at, message_attachment.c.id
                        )
                    )
                )
                .mappings()
                .all()
            )
            return [self._view(dict(row)) for row in rows]

    async def get_attachment(
        self, owner_id: UUID, attachment_id: UUID
    ) -> AttachmentView:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(*_attachment_columns()).where(
                            message_attachment.c.owner_id == owner_id,
                            message_attachment.c.id == attachment_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            return self._view(dict(row))

    async def attachment_content(
        self, owner_id: UUID, attachment_id: UUID
    ) -> tuple[bytes, AttachmentView]:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(*_attachment_columns()).where(
                            message_attachment.c.owner_id == owner_id,
                            message_attachment.c.id == attachment_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            view = self._view(dict(row))
            if view.status in ("expired", "deleted") or view.expired:
                raise AttachmentGone
            blob = (
                (
                    await session.execute(
                        select(
                            attachment_blob.c.content_cipher,
                            attachment_blob.c.key_version,
                        ).where(attachment_blob.c.ref == row["ref"])
                    )
                )
                .mappings()
                .first()
            )
            if blob is None or row["ref"] is None:
                raise AttachmentGone
            data = self._cipher.decrypt_bytes(
                blob["content_cipher"], blob["key_version"], blob_binding(row["ref"])
            )
            return data, view

    async def delete_attachment(
        self, owner_id: UUID, attachment_id: UUID, now: datetime | None = None
    ) -> AttachmentView:
        current = now or datetime.now(UTC)
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(*_attachment_columns())
                        .where(
                            message_attachment.c.owner_id == owner_id,
                            message_attachment.c.id == attachment_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            if row["deleted_at"] is None:
                ref = row["ref"]
                await session.execute(
                    update(message_attachment)
                    .where(message_attachment.c.id == attachment_id)
                    .values(
                        status="deleted",
                        deleted_at=current,
                        derived_cipher=None,
                        derived_key_version=None,
                        ref=None,
                    )
                )
                if ref is not None:
                    await session.execute(
                        delete(attachment_blob).where(attachment_blob.c.ref == ref)
                    )
                updated = (
                    (
                        await session.execute(
                            select(*_attachment_columns()).where(
                                message_attachment.c.id == attachment_id
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                assert updated is not None
                row = updated
            return self._view(dict(row), now=current)

    async def load_for_turn(
        self, owner_id: UUID, turn_id: UUID, now: datetime | None = None
    ) -> list[TurnAttachment]:
        current = now or datetime.now(UTC)
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            *_attachment_columns(),
                            attachment_blob.c.content_cipher,
                            attachment_blob.c.key_version,
                        )
                        .join(message, message.c.id == message_attachment.c.message_id)
                        .outerjoin(
                            attachment_blob,
                            attachment_blob.c.ref == message_attachment.c.ref,
                        )
                        .where(
                            message_attachment.c.owner_id == owner_id,
                            message.c.turn_id == turn_id,
                            message.c.role == "user",
                            message_attachment.c.status == "attached",
                            message_attachment.c.deleted_at.is_(None),
                            message_attachment.c.consent.is_(True),
                        )
                        .order_by(
                            message_attachment.c.created_at, message_attachment.c.id
                        )
                    )
                )
                .mappings()
                .all()
            )
            items: list[TurnAttachment] = []
            for row in rows:
                data = dict(row)
                expires_at = data.get("expires_at")
                if expires_at is not None and expires_at <= current:
                    continue
                derived = _decrypt_derived(self._cipher, data)
                image_bytes: bytes | None = None
                if data["kind"] == "image" and data.get("content_cipher") is not None:
                    image_bytes = self._cipher.decrypt_bytes(
                        data["content_cipher"],
                        data["key_version"],
                        blob_binding(data["ref"]),
                    )
                items.append(
                    TurnAttachment(
                        id=data["id"],
                        filename=_decrypt_name(self._cipher, data),
                        kind=data["kind"],
                        mime=data["mime"],
                        size=int(data["size"]),
                        consent=bool(data["consent"]),
                        derived_text=derived,
                        image_bytes=image_bytes,
                    )
                )
            return items
