"""Attachment persistence contracts and PostgreSQL store (FR-17, DATA_MODEL §2.3).

Original bytes and derived text are encrypted with per-record data keys.
Expiry or deletion clears the original blob and derived text together.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_attachments import DEFAULT_LIMITS, ParsedAttachment
from pda_file_storage import FileStorageError, FileStorageProvider
from pda_persistence.chat import (
    AttachmentGone,
    AttachmentStorageUnavailable,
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

logger = logging.getLogger(__name__)
RETENTION_BATCH_SIZE = 1000
BACKFILL_BATCH_SIZE = 100
STALE_PENDING_AFTER = timedelta(hours=1)
_DB_FALLBACK_CODES = frozenset(
    {"not_found", "unavailable", "timeout", "access_denied", "root_unwritable"}
)
_GONE_CODES = frozenset({"not_found", "invalid_key", "too_large"})
_REAP_GONE_CODES = frozenset({"not_found", "invalid_key"})


@dataclass(frozen=True, slots=True)
class ReapResult:
    deleted: int = 0
    retried: int = 0
    stale_cleaned: int = 0


@dataclass(frozen=True, slots=True)
class BackfillResult:
    migrated: int = 0
    skipped: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class RowMigrationOutcome:
    outcome: Literal["migrated", "skipped", "failed"]
    retries: int = 0


class _ProviderFailure(Exception):
    """Safe internal carrier for a provider failure after retries."""

    def __init__(self, error: BaseException, retries: int) -> None:
        super().__init__()
        self.error = error
        self.retries = retries


async def _retry_provider_operation[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int,
    retry_delay_seconds: float,
) -> tuple[T, int]:
    """Run one provider call, retrying only retryable ``FileStorageError``."""
    retries = 0
    while True:
        try:
            return await operation(), retries
        except asyncio.CancelledError:
            raise
        except FileStorageError as exc:
            if not exc.retryable or retries >= max_retries:
                raise _ProviderFailure(exc, retries) from None
            delay = retry_delay_seconds * (2**retries)
            if delay > 0:
                await asyncio.sleep(delay)
            retries += 1
        except Exception as exc:  # noqa: BLE001 - row helper reports a safe code.
            raise _ProviderFailure(exc, retries) from None


def _provider_failure_code(error: BaseException) -> str:
    if isinstance(error, FileStorageError):
        return error.code
    return type(error).__name__


def attachment_storage_key(owner_id: UUID, ref: UUID) -> str:
    return f"attachments/{owner_id}/{ref}"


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
    try:
        return cipher.decrypt(content, version, name_binding(row["id"]))
    except (InvalidTag, InvalidUnwrap, KeyError):
        raise ChatUnavailable from None


def _decrypt_derived(cipher: ChatCipher, row: dict) -> str | None:
    content = row.get("derived_cipher")
    version = row.get("derived_key_version")
    if content is None or version is None:
        return None
    try:
        return cipher.decrypt(content, version, derived_binding(row["id"]))
    except (InvalidTag, InvalidUnwrap, KeyError):
        raise ChatUnavailable from None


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


async def _detach_blobs(session: AsyncSession, refs: Sequence[UUID]) -> None:
    """Detach blobs inside the DB transaction without any provider I/O.

    Legacy database-only rows are deleted immediately. Provider-backed rows are
    marked ``pending_delete`` and their ciphertext is dropped; the external
    object is removed later by ``reap_pending_delete_blobs``.
    """
    unique_refs = list(dict.fromkeys(refs))
    if not unique_refs:
        return
    for start in range(0, len(unique_refs), RETENTION_BATCH_SIZE):
        chunk = unique_refs[start : start + RETENTION_BATCH_SIZE]
        await session.execute(
            delete(attachment_blob).where(
                attachment_blob.c.ref.in_(chunk),
                attachment_blob.c.storage_adapter.is_(None),
            )
        )
        await session.execute(
            update(attachment_blob)
            .where(
                attachment_blob.c.ref.in_(chunk),
                attachment_blob.c.storage_adapter.is_not(None),
            )
            .values(storage_state="pending_delete", content_cipher=None)
        )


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
        await _detach_blobs(session, refs)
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
    await _detach_blobs(session, refs)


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

    def __init__(
        self,
        session_factory,
        cipher: ChatCipher,
        file_storage: FileStorageProvider | None = None,
    ) -> None:
        self._sessions = session_factory
        self._cipher = cipher
        self._file_storage = file_storage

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
        provider = self._file_storage
        if provider is None:
            raise AttachmentStorageUnavailable("file_storage_unconfigured")
        current = now or datetime.now(UTC)
        attachment_id = uuid4()
        ref = uuid4()
        storage_key = attachment_storage_key(owner_id, ref)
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
                    content_cipher=None,
                    key_version=key_version,
                    storage_adapter=provider.adapter_type,
                    storage_key=storage_key,
                    storage_fingerprint=provider.fingerprint,
                    storage_state="pending",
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
        try:
            await provider.write(storage_key, content_cipher)
            async with self._connection() as session, session.begin():
                await session.execute(
                    update(attachment_blob)
                    .where(attachment_blob.c.ref == ref)
                    .values(storage_state="stored")
                )
        except FileStorageError as exc:
            await self._discard_failed_attachment(
                provider, storage_key, ref, attachment_id, owner_id
            )
            logger.warning(
                "attachment_storage_write_failed adapter=%s key=%s ref=%s code=%s",
                provider.adapter_type,
                storage_key,
                ref,
                exc.code,
            )
            raise AttachmentStorageUnavailable("file_storage_write_failed") from None
        except asyncio.CancelledError:
            await self._discard_failed_attachment(
                provider, storage_key, ref, attachment_id, owner_id
            )
            logger.warning(
                "attachment_storage_write_failed adapter=%s key=%s ref=%s code=%s",
                provider.adapter_type,
                storage_key,
                ref,
                "cancelled",
            )
            raise
        except Exception:
            await self._discard_failed_attachment(
                provider, storage_key, ref, attachment_id, owner_id
            )
            logger.warning(
                "attachment_storage_write_failed adapter=%s key=%s ref=%s code=%s",
                provider.adapter_type,
                storage_key,
                ref,
                "write_failed",
            )
            raise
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

    async def _discard_failed_attachment(
        self,
        provider: FileStorageProvider,
        storage_key: str,
        ref: UUID,
        attachment_id: UUID,
        owner_id: UUID,
    ) -> None:
        with suppress(Exception, asyncio.CancelledError):
            async with self._connection() as session, session.begin():
                await session.execute(
                    delete(message_attachment).where(
                        message_attachment.c.id == attachment_id,
                        message_attachment.c.owner_id == owner_id,
                    )
                )
                await session.execute(
                    update(attachment_blob)
                    .where(
                        attachment_blob.c.ref == ref,
                        attachment_blob.c.owner_id == owner_id,
                    )
                    .values(storage_state="pending_delete", content_cipher=None)
                )
        with suppress(Exception, asyncio.CancelledError):
            await provider.delete(storage_key)
            async with self._connection() as session, session.begin():
                await session.execute(
                    delete(attachment_blob).where(
                        attachment_blob.c.ref == ref,
                        attachment_blob.c.owner_id == owner_id,
                        attachment_blob.c.storage_state == "pending_delete",
                    )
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

    async def _read_blob_bytes(self, ref: UUID, blob: dict) -> bytes | None:
        """Read and decrypt one blob; ``None`` means the original is gone."""
        if blob.get("storage_state") != "stored":
            return None
        content_cipher = blob.get("content_cipher")
        key_version = blob.get("key_version")
        storage_adapter = blob.get("storage_adapter")
        if storage_adapter is not None:
            provider = self._file_storage
            if provider is None:
                raise AttachmentStorageUnavailable("file_storage_unconfigured")
            storage_key = blob.get("storage_key")
            if (
                storage_adapter != provider.adapter_type
                or blob.get("storage_fingerprint") != provider.fingerprint
                or storage_key is None
            ):
                return None
            try:
                ciphertext = await provider.read_bytes(
                    storage_key, max_bytes=DEFAULT_LIMITS.max_bytes + 4096
                )
            except FileStorageError as exc:
                if content_cipher is not None and exc.code in _DB_FALLBACK_CODES:
                    ciphertext = content_cipher
                elif exc.code in _GONE_CODES:
                    return None
                else:
                    raise AttachmentStorageUnavailable(
                        "file_storage_read_failed"
                    ) from None
        else:
            if content_cipher is None:
                return None
            ciphertext = content_cipher
        if key_version is None:
            return None
        try:
            return self._cipher.decrypt_bytes(
                ciphertext, key_version, blob_binding(ref)
            )
        except (InvalidTag, InvalidUnwrap, KeyError):
            raise ChatUnavailable from None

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
            ref = row["ref"]
            if ref is None:
                raise AttachmentGone
            blob = (
                (
                    await session.execute(
                        select(
                            attachment_blob.c.content_cipher,
                            attachment_blob.c.key_version,
                            attachment_blob.c.storage_adapter,
                            attachment_blob.c.storage_key,
                            attachment_blob.c.storage_fingerprint,
                            attachment_blob.c.storage_state,
                        ).where(attachment_blob.c.ref == ref)
                    )
                )
                .mappings()
                .first()
            )
            if blob is None:
                raise AttachmentGone
            blob_row = dict(blob)
        data = await self._read_blob_bytes(ref, blob_row)
        if data is None:
            raise AttachmentGone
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
                    await _detach_blobs(session, [ref])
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
                            attachment_blob.c.storage_adapter,
                            attachment_blob.c.storage_key,
                            attachment_blob.c.storage_fingerprint,
                            attachment_blob.c.storage_state,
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
            data_rows = [dict(row) for row in rows]
        items: list[TurnAttachment] = []
        for data in data_rows:
            expires_at = data.get("expires_at")
            if expires_at is not None and expires_at <= current:
                continue
            derived = _decrypt_derived(self._cipher, data)
            image_bytes: bytes | None = None
            if data["kind"] == "image" and data.get("ref") is not None:
                image_bytes = await self._read_blob_bytes(data["ref"], data)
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


async def migrate_legacy_blob_row(
    session_factory,
    file_storage: FileStorageProvider,
    *,
    ref: UUID,
    owner_id: UUID,
    max_retries: int = 0,
    retry_delay_seconds: float = 0.0,
) -> RowMigrationOutcome:
    """Copy one legacy database-only blob into the active file storage provider.

    Existing ciphertext is copied verbatim (no decrypt/re-encrypt) and the row
    keeps ``content_cipher`` and ``key_version`` during the compatibility
    period. Provider I/O never happens inside a DB transaction.
    """
    key = attachment_storage_key(owner_id, ref)
    # Fetch only this row's ciphertext in a short read session so peak
    # memory stays at one attachment at a time.
    async with session_factory() as session:
        content_row = (
            await session.execute(
                select(attachment_blob.c.content_cipher).where(
                    attachment_blob.c.ref == ref,
                    attachment_blob.c.content_cipher.is_not(None),
                    attachment_blob.c.storage_adapter.is_(None),
                    attachment_blob.c.storage_state == "stored",
                )
            )
        ).first()
    if content_row is None or content_row[0] is None:
        # The row disappeared or was already migrated/detached.
        return RowMigrationOutcome("skipped")
    ciphertext = bytes(content_row[0])
    try:
        _result, retries = await _retry_provider_operation(
            lambda: file_storage.write(key, ciphertext),
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
    except _ProviderFailure as failure:
        logger.warning(
            "attachment_backfill_write_failed adapter=%s key=%s code=%s",
            file_storage.adapter_type,
            key,
            _provider_failure_code(failure.error),
        )
        return RowMigrationOutcome("failed", failure.retries)

    try:
        async with session_factory() as session, session.begin():
            result = await session.execute(
                update(attachment_blob)
                .where(
                    attachment_blob.c.ref == ref,
                    attachment_blob.c.storage_adapter.is_(None),
                    attachment_blob.c.storage_state == "stored",
                )
                .values(
                    storage_adapter=file_storage.adapter_type,
                    storage_key=key,
                    storage_fingerprint=file_storage.fingerprint,
                    storage_state="stored",
                )
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one row must not block others.
        logger.warning(
            "attachment_backfill_update_failed adapter=%s key=%s code=%s",
            file_storage.adapter_type,
            key,
            type(exc).__name__,
        )
        return RowMigrationOutcome("failed", retries)
    if affected_rows(result) == 1:
        return RowMigrationOutcome("migrated", retries)

    # The CAS lost: a concurrent backfill won, the row changed, or it was
    # deleted. Only drop the object we just wrote when nobody references it.
    async with session_factory() as session:
        current = (
            (
                await session.execute(
                    select(
                        attachment_blob.c.storage_adapter,
                        attachment_blob.c.storage_key,
                        attachment_blob.c.storage_fingerprint,
                    ).where(attachment_blob.c.ref == ref)
                )
            )
            .mappings()
            .first()
        )
    if (
        current is not None
        and current["storage_adapter"] == file_storage.adapter_type
        and current["storage_key"] == key
        and current["storage_fingerprint"] == file_storage.fingerprint
    ):
        return RowMigrationOutcome("skipped", retries)
    with suppress(FileStorageError):
        await file_storage.delete(key)
    return RowMigrationOutcome("skipped", retries)


async def restore_provider_blob_row(
    session_factory,
    file_storage: FileStorageProvider,
    *,
    ref: UUID,
    storage_key: str,
    max_retries: int = 0,
    retry_delay_seconds: float = 0.0,
) -> RowMigrationOutcome:
    """Copy one provider-backed ciphertext back into ``attachment_blob``.

    The provider object and its storage pointer fields are preserved so the
    current read path stays consistent and the ``0049`` downgrade guard passes
    only after every blob has a database copy again.
    """
    try:
        ciphertext, retries = await _retry_provider_operation(
            lambda: file_storage.read_bytes(
                storage_key, max_bytes=DEFAULT_LIMITS.max_bytes + 4096
            ),
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
    except _ProviderFailure as failure:
        logger.warning(
            "attachment_reverse_read_failed adapter=%s key=%s code=%s",
            file_storage.adapter_type,
            storage_key,
            _provider_failure_code(failure.error),
        )
        return RowMigrationOutcome("failed", failure.retries)

    try:
        async with session_factory() as session, session.begin():
            result = await session.execute(
                update(attachment_blob)
                .where(
                    attachment_blob.c.ref == ref,
                    attachment_blob.c.content_cipher.is_(None),
                    attachment_blob.c.storage_adapter == file_storage.adapter_type,
                    attachment_blob.c.storage_fingerprint == file_storage.fingerprint,
                    attachment_blob.c.storage_key == storage_key,
                    attachment_blob.c.storage_state == "stored",
                )
                .values(content_cipher=ciphertext)
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one row must not block others.
        logger.warning(
            "attachment_reverse_update_failed adapter=%s key=%s code=%s",
            file_storage.adapter_type,
            storage_key,
            type(exc).__name__,
        )
        return RowMigrationOutcome("failed", retries)
    if affected_rows(result) == 1:
        return RowMigrationOutcome("migrated", retries)
    return RowMigrationOutcome("skipped", retries)


async def backfill_legacy_attachment_blobs(
    session_factory,
    file_storage: FileStorageProvider | None,
    *,
    batch_size: int = BACKFILL_BATCH_SIZE,
) -> BackfillResult:
    """Copy legacy database-only ciphertext into the active file storage provider.

    Existing ciphertext is copied verbatim (no decrypt/re-encrypt) and the row
    keeps ``content_cipher`` and ``key_version`` during the compatibility
    period. Provider I/O never happens inside a DB transaction.
    """
    if file_storage is None:
        return BackfillResult()

    async with session_factory() as session:
        legacy_rows = (
            (
                await session.execute(
                    select(
                        attachment_blob.c.ref,
                        attachment_blob.c.owner_id,
                    )
                    .where(
                        attachment_blob.c.content_cipher.is_not(None),
                        attachment_blob.c.storage_adapter.is_(None),
                        attachment_blob.c.storage_key.is_(None),
                        attachment_blob.c.storage_fingerprint.is_(None),
                        attachment_blob.c.storage_state == "stored",
                    )
                    .order_by(attachment_blob.c.created_at, attachment_blob.c.ref)
                    .limit(batch_size)
                )
            )
            .mappings()
            .all()
        )
        legacy = [dict(row) for row in legacy_rows]

    if not legacy:
        return BackfillResult()

    migrated = 0
    skipped = 0
    failed = 0
    for row in legacy:
        outcome = await migrate_legacy_blob_row(
            session_factory,
            file_storage,
            ref=row["ref"],
            owner_id=row["owner_id"],
            max_retries=0,
        )
        if outcome.outcome == "migrated":
            migrated += 1
        elif outcome.outcome == "skipped":
            skipped += 1
        else:
            failed += 1

    return BackfillResult(migrated=migrated, skipped=skipped, failed=failed)


async def reap_pending_delete_blobs(
    session_factory,
    file_storage: FileStorageProvider | None,
    *,
    batch_size: int = 100,
    now: datetime | None = None,
    stale_pending_after: timedelta = STALE_PENDING_AFTER,
) -> ReapResult:
    """Retry external deletion of detached blobs and clean stale uploads.

    Phase 1 retries rows already marked ``pending_delete``. Phase 2 turns stale
    ``pending`` uploads (never completed) into ``pending_delete`` so they are
    reaped on a later pass. No provider I/O happens inside a DB transaction.
    """
    if file_storage is None:
        return ReapResult()

    provider_identity = (
        attachment_blob.c.storage_adapter == file_storage.adapter_type,
        attachment_blob.c.storage_fingerprint == file_storage.fingerprint,
        attachment_blob.c.storage_key.is_not(None),
    )
    deleted = 0
    retried = 0
    stale_cleaned = 0

    async with session_factory() as session:
        pending_delete_rows = (
            (
                await session.execute(
                    select(
                        attachment_blob.c.ref,
                        attachment_blob.c.storage_adapter,
                        attachment_blob.c.storage_key,
                        attachment_blob.c.storage_fingerprint,
                    )
                    .where(
                        attachment_blob.c.storage_state == "pending_delete",
                        *provider_identity,
                    )
                    .order_by(attachment_blob.c.created_at, attachment_blob.c.ref)
                    .limit(batch_size)
                )
            )
            .mappings()
            .all()
        )
        pending_delete = [dict(row) for row in pending_delete_rows]

    for row in pending_delete:
        ref = row["ref"]
        adapter = row["storage_adapter"]
        key = row["storage_key"]
        if key is None:
            continue
        try:
            try:
                await file_storage.delete(key)
            except FileStorageError as exc:
                if exc.code not in _REAP_GONE_CODES:
                    retried += 1
                    logger.warning(
                        "attachment_reap_delete_failed adapter=%s key=%s code=%s",
                        adapter,
                        key,
                        exc.code,
                    )
                    continue
            async with session_factory() as session, session.begin():
                await session.execute(
                    delete(attachment_blob).where(
                        attachment_blob.c.ref == ref,
                        attachment_blob.c.storage_state == "pending_delete",
                    )
                )
            deleted += 1
        except Exception as exc:  # noqa: BLE001 - one row must not block others.
            retried += 1
            logger.warning(
                "attachment_reap_delete_failed adapter=%s key=%s code=%s",
                adapter,
                key,
                type(exc).__name__,
            )

    cutoff = (now or datetime.now(UTC)) - stale_pending_after
    async with session_factory() as session:
        stale_rows = (
            (
                await session.execute(
                    select(
                        attachment_blob.c.ref,
                        attachment_blob.c.storage_adapter,
                        attachment_blob.c.storage_key,
                        attachment_blob.c.storage_fingerprint,
                    )
                    .where(
                        attachment_blob.c.storage_state == "pending",
                        attachment_blob.c.created_at <= cutoff,
                        *provider_identity,
                    )
                    .order_by(attachment_blob.c.created_at, attachment_blob.c.ref)
                    .limit(batch_size)
                )
            )
            .mappings()
            .all()
        )
        stale_pending = [dict(row) for row in stale_rows]

    for row in stale_pending:
        ref = row["ref"]
        adapter = row["storage_adapter"]
        key = row["storage_key"]
        if key is None:
            continue
        try:
            async with session_factory() as session, session.begin():
                attached = await session.scalar(
                    select(message_attachment.c.id)
                    .where(
                        message_attachment.c.ref == ref,
                        message_attachment.c.message_id.is_not(None),
                    )
                    .limit(1)
                )
                if attached is not None:
                    continue
                transitioned = await session.execute(
                    update(attachment_blob)
                    .where(
                        attachment_blob.c.ref == ref,
                        attachment_blob.c.storage_state == "pending",
                    )
                    .values(storage_state="pending_delete", content_cipher=None)
                )
                if affected_rows(transitioned) != 1:
                    continue
                await session.execute(
                    delete(message_attachment).where(
                        message_attachment.c.ref == ref,
                        message_attachment.c.message_id.is_(None),
                    )
                )
            try:
                await file_storage.delete(key)
            except FileStorageError as exc:
                retried += 1
                logger.warning(
                    "attachment_reap_delete_failed adapter=%s key=%s code=%s",
                    adapter,
                    key,
                    exc.code,
                )
                continue
            async with session_factory() as session, session.begin():
                await session.execute(
                    delete(attachment_blob).where(
                        attachment_blob.c.ref == ref,
                        attachment_blob.c.storage_state == "pending_delete",
                    )
                )
            stale_cleaned += 1
        except Exception as exc:  # noqa: BLE001 - one row must not block others.
            retried += 1
            logger.warning(
                "attachment_reap_delete_failed adapter=%s key=%s code=%s",
                adapter,
                key,
                type(exc).__name__,
            )

    return ReapResult(deleted=deleted, retried=retried, stale_cleaned=stale_cleaned)
