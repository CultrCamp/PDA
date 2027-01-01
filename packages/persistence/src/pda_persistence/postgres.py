import hashlib
import inspect
import json
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import (
    Float,
    Integer,
    and_,
    cast,
    delete,
    func,
    literal,
    null,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from pda_attachments import ParsedAttachment
from pda_file_storage import FileStorageProvider
from pda_logging import LogLevel, get_logger
from pda_logging.redaction import classify_exception
from pda_logging.timing import MonotonicTimer
from pda_persistence.attachments import (
    PostgresAttachmentStore,
    attach_to_message,
    delete_conversation_attachments,
    expire_message_attachments,
    expire_nonpersistent_attachments,
    expire_stale_uploads,
    load_message_attachments,
    message_attachment_ids,
    recalculate_attachment_expiry,
)
from pda_persistence.chat import (
    CHAT_EVENT,
    ActiveSnapshot,
    AttachmentView,
    ChatCapacity,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRole,
    ChatUnavailable,
    CleanupResult,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnAttachment,
    TurnState,
    WorkerHealth,
    WorkerStatus,
)
from pda_persistence.context_capture import (
    soft_delete_captures_for_conversation,
    soft_delete_captures_for_turns,
)
from pda_persistence.db import affected_rows, connection_scope, session_scope
from pda_persistence.parts import (
    MessagePart,
    StoredPart,
    TextPart,
    WidgetPart,
    WidgetRecord,
)
from pda_persistence.realtime import (
    OwnerEvent,
    OwnerEventType,
    read_owner_events,
)
from pda_persistence.realtime import append_owner_event as append_realtime_event
from pda_persistence.retention import DEFAULT_RETENTION_DAYS
from pda_persistence.schema import (
    active_character,
    character_bundle,
    chat_attempt,
    chat_job,
    chat_outbox,
    chat_submission,
    conversation,
    deletion_tombstone,
    message,
    message_attachment,
    message_part,
    outbox,
    persona,
    persona_traits,
    personality_state,
    realtime_event,
    retention_policy,
    widget_instance,
    worker_heartbeat,
)
from pda_persistence.settings import ChatCipher


@dataclass(frozen=True, slots=True)
class Claim:
    turn: Turn
    request_id: UUID
    worker_id: UUID
    input_sequence: int
    core_version: int
    tone: str
    system_prompt: str = ""
    persona_id: UUID | None = None
    character_id: UUID | None = None
    personality_expression: str = ""
    owner_id: UUID | None = None
    ephemeral: bool = False
    temporary: bool = False
    recall_existing_memories: bool = False
    idempotency_key: UUID | None = None
    character_name: str | None = None
    bundle_version: int | None = None


RETENTION_BATCH_SIZE = 1000

# Legacy chat_submission receipts backfilled from pre-0036 chat_job rows cannot
# derive the request hash; an empty hash is the sentinel for legacy verification.
LEGACY_SUBMISSION_HASH = b""


def make_interval(*, days: int | None = None, secs: int | None = None):
    """PostgreSQL make_interval() built from positional arguments (no raw SQL)."""
    if days is not None:
        return func.make_interval(0, 0, 0, int(days))
    return func.make_interval(0, 0, 0, 0, 0, 0, float(secs or 0))


def _submission_request_hash(text: str, attachment_ids: tuple[UUID, ...]) -> bytes:
    payload = json.dumps(
        {
            "text": text,
            "attachment_ids": sorted({str(item) for item in attachment_ids}),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).digest()


class _ChatSubmissionRace(Exception):
    """A concurrent submit inserted the same owner-scoped receipt first."""


async def recalculate_expiry_in_session(
    session: AsyncSession, owner_id: UUID, retention_days: int
) -> int:
    """Recalculate unexpired message and attachment expiry inside caller's tx."""
    result = await session.execute(
        update(message)
        .where(
            message.c.conversation_id == conversation.c.id,
            conversation.c.owner_id == owner_id,
            message.c.expired_at.is_(None),
        )
        .values(expires_at=message.c.created_at + make_interval(days=retention_days))
        .execution_options(synchronize_session=False)
    )
    await recalculate_attachment_expiry(session, owner_id, retention_days)
    return affected_rows(result)


def _personality_expression(row) -> str:
    parts: list[str] = []
    tags = row["tone_tags"] or ()
    if tags:
        parts.append("speaking style tags: " + ", ".join(tags))
    tastes = row["tastes"] or ()
    if tastes:
        parts.append("tastes: " + ", ".join(tastes))
    habits = row["habits"] or ()
    if habits:
        parts.append("habits: " + ", ".join(habits))
    warmth = row["relationship_warmth"]
    playfulness = row["relationship_playfulness"]
    formality = row["relationship_formality"]
    if warmth is not None:
        parts.append(
            "relationship expression: "
            f"warmth={float(warmth):.2f}, playfulness={float(playfulness):.2f}, "
            f"formality={float(formality):.2f}"
        )
    return "; ".join(parts)


def _conversation_select():
    last_activity = func.coalesce(
        func.max(message.c.created_at), conversation.c.created_at
    ).label("last_activity")
    message_count = func.count(message.c.id).cast(Integer).label("message_count")
    return (
        select(
            conversation.c.id,
            conversation.c.persona_id,
            persona.c.name.label("persona_name"),
            conversation.c.created_at,
            conversation.c.version,
            conversation.c.active,
            conversation.c.status,
            conversation.c.archived_at,
            conversation.c.owner_id,
            conversation.c.character_id,
            last_activity,
            message_count,
        )
        .join(persona, persona.c.id == conversation.c.persona_id)
        .outerjoin(message, message.c.conversation_id == conversation.c.id)
        .group_by(conversation.c.id, persona.c.name)
    )


logger = logging.getLogger(__name__)
_RETENTION_LOGGER = get_logger("retention")
_DELETION_LOGGER = get_logger("deletion")
_DELETION_STAGES = frozenset(
    {
        "memory_provenance",
        "outbox",
        "attachments",
        "messages",
        "captures",
        "tombstone",
        "index_vector",
        "cache",
        "revisions",
        "provenance",
    }
)
_DELETION_OUTCOMES = frozenset({"completed", "failed", "unsupported"})


def emit_deletion_propagation(
    *,
    stage: str,
    outcome: str,
    count: int = 0,
) -> None:
    """Emit one safe per-stage deletion propagation event (#274).

    Only an allow-listed stage/outcome and a non-negative aggregate count are
    recorded. Entity identifiers, deleted content and tracking trace context
    are never attached, and events never claim external provider or immediate
    all-backup deletion (``external_deletion_guaranteed`` is always ``False``).
    """
    safe_stage = stage if stage in _DELETION_STAGES else "unknown"
    safe_outcome = outcome if outcome in _DELETION_OUTCOMES else "failed"
    failed = safe_outcome == "failed"
    try:
        safe_count = max(0, int(count))
        _DELETION_LOGGER.emit(
            (
                "deletion.propagation.failed"
                if failed
                else "deletion.propagation.finished"
            ),
            level=LogLevel.ERROR if failed else LogLevel.INFO,
            message=(
                "deletion propagation failed"
                if failed
                else "deletion propagation finished"
            ),
            outcome=safe_outcome,
            reason=safe_outcome,
            fields={
                "stage": safe_stage,
                "outcome": safe_outcome,
                "count": safe_count,
                "external_deletion_guaranteed": False,
            },
            trace={},
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break deletion
        return


def _emit_retention_cleanup(
    *,
    stage: str,
    event: str,
    outcome: str,
    reason: str,
    duration_ms: int,
    processed_count: int,
    deleted_count: int,
    deletion_scope: dict[str, int],
) -> None:
    """Emit one safe structured TTL/retention cleanup event (LOG-33).

    Only aggregate counts, allow-listed stage/outcome/reason codes and a
    monotonic duration are recorded. Deleted content, paths and record or
    conversation identifiers are never included; trace context is suppressed
    so no tracking identifiers are attached. Cleanup is local-store only:
    events never claim external provider or immediate all-backup deletion and
    ``external_deletion_guaranteed`` is always ``False``.
    """

    safe_duration = max(0, int(duration_ms))
    fields: dict[str, object] = {
        "stage": stage,
        "processed_count": max(0, int(processed_count)),
        "deleted_count": max(0, int(deleted_count)),
        "deletion_scope": {
            key: max(0, int(value)) for key, value in deletion_scope.items()
        },
        "outcome": outcome,
        "reason": reason,
        "duration_ms": safe_duration,
        "external_deletion_guaranteed": False,
    }
    if outcome == "ok":
        level = LogLevel.INFO
    elif outcome == "partial":
        level = LogLevel.WARNING
    else:
        level = LogLevel.ERROR
    try:
        _RETENTION_LOGGER.emit(
            event,
            level=level,
            message=(
                "retention cleanup finished"
                if event == "retention.cleanup.finished"
                else "retention cleanup failed"
            ),
            outcome=outcome,
            reason=reason,
            duration_ms=safe_duration,
            fields=fields,
            trace={},
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break cleanup
        return


async def _invalidate_connection(connection: AsyncConnection) -> None:
    """Discard a connection whose advisory lock state is uncertain."""
    result = connection.invalidate()
    if inspect.isawaitable(result):
        await result


class PostgresChat:
    def __init__(
        self,
        session_factory,
        cipher: ChatCipher,
        file_storage: FileStorageProvider | None = None,
    ) -> None:
        self._sessions = session_factory
        self._cipher = cipher
        self._attachments = PostgresAttachmentStore(
            session_factory, cipher, file_storage=file_storage
        )
        self._last_lock_warning: float | None = None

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
        return await self._attachments.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=consent,
            persistence=persistence,
            now=now,
        )

    async def list_attachments(
        self, owner_id: UUID, conversation_id: UUID
    ) -> list[AttachmentView]:
        return await self._attachments.list_attachments(owner_id, conversation_id)

    async def get_attachment(
        self, owner_id: UUID, attachment_id: UUID
    ) -> AttachmentView:
        return await self._attachments.get_attachment(owner_id, attachment_id)

    async def attachment_content(
        self, owner_id: UUID, attachment_id: UUID
    ) -> tuple[bytes, AttachmentView]:
        return await self._attachments.attachment_content(owner_id, attachment_id)

    async def delete_attachment(
        self, owner_id: UUID, attachment_id: UUID, now: datetime | None = None
    ) -> AttachmentView:
        return await self._attachments.delete_attachment(owner_id, attachment_id, now)

    async def attachments_for_turn(
        self, claim: Claim, now: datetime | None = None
    ) -> list[TurnAttachment]:
        owner_id = claim.owner_id
        if owner_id is None:
            return []
        return await self._attachments.load_for_turn(owner_id, claim.turn.id, now)

    def personality_base(self, row, persona_id: UUID) -> str:
        content = row["base_system_prompt_cipher"]
        if content is None:
            return ""
        return self._cipher.decrypt(
            content,
            row["base_system_prompt_key_version"],
            b"persona-system-prompt:" + persona_id.bytes,
        )

    async def write_personality_base(
        self,
        session: AsyncSession,
        persona_id: UUID,
        system_prompt: str,
        *,
        initial_only: bool = False,
    ) -> None:
        if not system_prompt and initial_only:
            return
        content, key_version = (
            self._cipher.encrypt(
                system_prompt, b"persona-system-prompt:" + persona_id.bytes
            )
            if system_prompt
            else (None, None)
        )
        statement = (
            update(persona_traits)
            .where(persona_traits.c.persona_id == persona_id)
            .values(
                base_system_prompt_cipher=content,
                base_system_prompt_key_version=key_version,
            )
        )
        if initial_only:
            statement = statement.where(
                persona_traits.c.base_system_prompt_cipher.is_(None)
            )
        await session.execute(statement)

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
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

    async def _conversation_from_row(self, session: AsyncSession, row) -> Conversation:
        data = dict(row)
        preview: str | None = None
        preview_row = (
            (
                await session.execute(
                    select(
                        message.c.id,
                        message.c.content_cipher,
                        message.c.key_version,
                    )
                    .where(
                        message.c.conversation_id == row["id"],
                        message.c.role == "user",
                    )
                    .order_by(message.c.sequence.desc())
                    .limit(1)
                )
            )
            .mappings()
            .first()
        )
        if preview_row is not None and preview_row["content_cipher"] is not None:
            preview = self._read_text(preview_row, preview_row["id"])[:120]
        data["preview"] = preview
        character_id = await session.scalar(
            select(conversation.c.character_id).where(conversation.c.id == row["id"])
        )
        if character_id is not None:
            from pda_persistence.characters import bundle_from_row
            from pda_persistence.schema import character_bundle

            bundle = (
                (
                    await session.execute(
                        select(
                            character_bundle,
                            persona.c.core_version,
                            persona_traits.c.tone,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                        )
                        .join(persona, persona.c.id == character_bundle.c.persona_id)
                        .join(
                            persona_traits,
                            persona_traits.c.persona_id == persona.c.id,
                        )
                        .where(character_bundle.c.id == character_id)
                    )
                )
                .mappings()
                .first()
            )
            if bundle is not None:
                value = bundle_from_row(
                    dict(bundle),
                    system_prompt=self.personality_base(bundle, bundle["persona_id"]),
                )
                data.update(
                    character_id=character_id,
                    bundle_version=value.version,
                    character=value.model_dump(mode="json"),
                    persona_name=value.name,
                )
        return Conversation.model_validate(data)

    async def _active(self, session: AsyncSession, owner_id: UUID) -> Conversation:
        row = (
            (
                await session.execute(
                    _conversation_select().where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(True),
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ChatMissing
        return await self._conversation_from_row(session, row)

    async def active(self, owner_id: UUID) -> Conversation:
        async with self._connection() as session:
            return await self._active(session, owner_id)

    async def conversations(
        self, owner_id: UUID, limit: int, *, after: int = 0
    ) -> list[Conversation]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        _conversation_select()
                        .where(conversation.c.owner_id == owner_id)
                        .order_by(
                            conversation.c.active.desc(),
                            conversation.c.created_at.desc(),
                            conversation.c.created_at.desc(),
                        )
                        .offset(after)
                        .limit(limit)
                    )
                )
                .mappings()
                .all()
            )
            return [await self._conversation_from_row(session, row) for row in rows]

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        async with self._connection() as session:
            return await self._conversation_by_id(session, owner_id, conversation_id)

    async def active_snapshot(self, owner_id: UUID) -> ActiveSnapshot:
        """Persona/character snapshot of the active conversation for temporary mode."""
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            conversation.c.persona_id,
                            persona.c.name.label("persona_name"),
                            persona.c.core_version,
                            persona_traits.c.tone,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                            conversation.c.character_id,
                            personality_state.c.tone_tags,
                            personality_state.c.tastes,
                            personality_state.c.habits,
                            personality_state.c.relationship_warmth,
                            personality_state.c.relationship_playfulness,
                            personality_state.c.relationship_formality,
                        )
                        .join(persona, persona.c.id == conversation.c.persona_id)
                        .join(
                            persona_traits,
                            persona_traits.c.persona_id == persona.c.id,
                        )
                        .outerjoin(
                            personality_state,
                            personality_state.c.persona_id == persona.c.id,
                        )
                        .where(
                            conversation.c.owner_id == owner_id,
                            conversation.c.active.is_(True),
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            snapshot = ActiveSnapshot(
                persona_id=row["persona_id"],
                persona_name=row["persona_name"],
                core_version=row["core_version"],
                tone=row["tone"],
                system_prompt=self.personality_base(row, row["persona_id"]),
                personality_expression=_personality_expression(row),
                character_id=row["character_id"],
            )
            if row["character_id"] is not None:
                from pda_persistence.characters import bundle_from_row
                from pda_persistence.schema import character_bundle

                bundle = (
                    (
                        await session.execute(
                            select(
                                character_bundle,
                                persona.c.core_version,
                                persona_traits.c.tone,
                                persona_traits.c.base_system_prompt_cipher,
                                persona_traits.c.base_system_prompt_key_version,
                            )
                            .join(
                                persona, persona.c.id == character_bundle.c.persona_id
                            )
                            .join(
                                persona_traits,
                                persona_traits.c.persona_id == persona.c.id,
                            )
                            .where(character_bundle.c.id == row["character_id"])
                        )
                    )
                    .mappings()
                    .first()
                )
                if bundle is not None:
                    value = bundle_from_row(
                        dict(bundle),
                        system_prompt=self.personality_base(
                            bundle, bundle["persona_id"]
                        ),
                    )
                    snapshot = snapshot.model_copy(
                        update={
                            "bundle_version": value.version,
                            "character": value.model_dump(mode="json"),
                            "persona_name": value.name,
                        }
                    )
            return snapshot

    async def active_pending_jobs(self, owner_id: UUID) -> int:
        async with self._connection() as session:
            conversation_id = await session.scalar(
                select(conversation.c.id).where(
                    conversation.c.owner_id == owner_id,
                    conversation.c.active.is_(True),
                )
            )
            if conversation_id is None:
                return 0
            return await self._pending_jobs(session, conversation_id)

    async def ensure_owner_conversation(self, owner_id: UUID) -> Conversation:
        """Ensure the single registered owner has the default Main persona and active conversation."""
        async with self._connection() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
            existing = await session.scalar(
                select(conversation.c.id).where(
                    conversation.c.owner_id == owner_id,
                    conversation.c.active.is_(True),
                )
            )
            if existing is not None:
                return await self._active(session, owner_id)
            persona_id = await session.scalar(
                select(persona.c.id).where(persona.c.owner_id == owner_id)
            )
            if persona_id is None:
                persona_id = uuid4()
                await session.execute(
                    persona.insert().values(
                        id=persona_id, owner_id=owner_id, name="Main", core_version=1
                    )
                )
                await session.execute(
                    persona_traits.insert().values(
                        persona_id=persona_id, tone="concise and kind"
                    )
                )
            await session.execute(
                conversation.insert().values(
                    id=uuid4(), owner_id=owner_id, persona_id=persona_id
                )
            )
            return await self._active(session, owner_id)

    async def _record_heartbeat(
        self, session: AsyncSession, worker_id: UUID, status: WorkerStatus
    ) -> None:
        statement = insert(worker_heartbeat).values(
            role="agent",
            instance_id=worker_id,
            observed_at=func.clock_timestamp(),
            status=status,
        )
        statement = statement.on_conflict_do_update(
            index_elements=["role"],
            set_={
                "instance_id": statement.excluded.instance_id,
                "observed_at": statement.excluded.observed_at,
                "status": statement.excluded.status,
            },
        )
        await session.execute(statement)

    async def record_worker_heartbeat(
        self, worker_id: UUID, status: WorkerStatus
    ) -> None:
        async with self._connection() as session, session.begin():
            await self._record_heartbeat(session, worker_id, status)

    async def worker_health(self) -> WorkerHealth:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            worker_heartbeat.c.status,
                            func.extract(
                                "epoch",
                                func.clock_timestamp() - worker_heartbeat.c.observed_at,
                            )
                            .cast(Float)
                            .label("heartbeat_age_seconds"),
                        ).where(worker_heartbeat.c.role == "agent")
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return WorkerHealth(status=None, heartbeat_age_seconds=None)
        return WorkerHealth.model_validate(dict(row))

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        async with self._connection() as session:
            active = await self._active(session, owner_id)
            rows = (
                await session.execute(
                    select(
                        chat_job.c.state,
                        func.count().label("jobs"),
                    )
                    .where(chat_job.c.conversation_id == active.id)
                    .group_by(chat_job.c.state)
                )
            ).all()
            return {row.state: int(row.jobs) for row in rows}

    def _read_text(self, row, record_id: UUID) -> str:
        return self._cipher.decrypt(
            row["content_cipher"], row["key_version"], record_id.bytes
        )

    async def messages(
        self,
        owner_id: UUID,
        after: int,
        limit: int,
        *,
        conversation_id: UUID | None = None,
        all_conversations: bool = False,
        query: str | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
        to_before: datetime | None = None,
    ) -> list[Message]:
        async with self._connection() as session:
            clauses = []
            if all_conversations:
                clauses.append(conversation.c.owner_id == owner_id)
            else:
                if conversation_id is not None:
                    owned = await session.scalar(
                        select(conversation.c.id).where(
                            conversation.c.id == conversation_id,
                            conversation.c.owner_id == owner_id,
                        )
                    )
                    if owned is None:
                        raise ChatMissing
                    target_id = conversation_id
                else:
                    target_id = (await self._active(session, owner_id)).id
                clauses.append(message.c.conversation_id == target_id)
                clauses.append(message.c.sequence > after)

            if from_at is not None:
                clauses.append(message.c.created_at >= from_at)
            if to_at is not None:
                clauses.append(message.c.created_at <= to_at)
            if to_before is not None:
                clauses.append(message.c.created_at < to_before)

            order = (
                (message.c.created_at.desc(), message.c.sequence.desc())
                if all_conversations
                else (message.c.sequence.asc(),)
            )
            statement = (
                select(
                    message,
                    chat_job.c.state,
                    chat_job.c.error_code,
                )
                .join(chat_job, chat_job.c.id == message.c.turn_id)
                .join(
                    conversation,
                    conversation.c.id == message.c.conversation_id,
                )
                .where(*clauses)
                .order_by(*order)
            )
            # When keyword search runs over encrypted message text, scan bounded owner rows in memory.
            offset = 0
            if all_conversations and not query and after > 0:
                offset = after
            sql_limit = 1000 if query else limit
            statement = statement.offset(offset).limit(sql_limit)
            rows = (await session.execute(statement)).mappings().all()
            needle = query.lower() if query else None
            results: list[Message] = []
            skipped = 0
            for row in rows:
                expired = row["content_cipher"] is None
                text = "" if expired else self._read_text(row, row["id"])
                if needle is not None and needle not in text.lower():
                    continue
                if all_conversations and query and skipped < after:
                    skipped += 1
                    continue
                results.append(
                    Message.model_validate(
                        {**dict(row), "text": text, "expired": expired}
                    )
                )
                if len(results) >= limit:
                    break
            if results:
                message_ids = [item.id for item in results]
                parts_by_message = await self._load_parts(session, message_ids)
                attachments_by_message = await load_message_attachments(
                    session, self._cipher, message_ids
                )
                results = [
                    item.model_copy(
                        update={
                            "parts": parts_by_message.get(item.id, ()),
                            "attachments": attachments_by_message.get(item.id, ()),
                        }
                    )
                    for item in results
                ]
            return results

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        async with self._connection() as session:
            active = await self._active(session, owner_id)
            rows = (
                (
                    await session.execute(
                        select(chat_outbox)
                        .where(
                            chat_outbox.c.conversation_id == active.id,
                            chat_outbox.c.seq > after,
                        )
                        .order_by(chat_outbox.c.seq)
                        .limit(limit)
                    )
                )
                .mappings()
                .all()
            )
            return [
                CHAT_EVENT.validate_python(
                    {
                        **dict(row),
                        "payload": self._event_payload(row),
                    }
                )
                for row in rows
            ]

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        async with self._connection() as session:
            value = await session.scalar(
                select(func.min(chat_outbox.c.seq))
                .join(
                    conversation,
                    conversation.c.id == chat_outbox.c.conversation_id,
                )
                .where(
                    conversation.c.owner_id == owner_id,
                    chat_outbox.c.stream_id == turn_id,
                )
            )
            return max(0, int(value) - 1) if value is not None else 0

    async def owner_events(
        self, owner_id: UUID, after: int, limit: int
    ) -> list[OwnerEvent]:
        async with self._connection() as session:
            return await read_owner_events(session, owner_id, after, limit)

    async def append_owner_event(
        self,
        owner_id: UUID,
        event_type: OwnerEventType,
        *,
        stream_id: UUID,
        payload: dict[str, Any],
        trace_id: UUID | None = None,
        occurred_at: datetime | None = None,
        dedup_key: str | None = None,
    ) -> OwnerEvent:
        async with self._connection() as session, session.begin():
            return await append_realtime_event(
                session,
                owner_id,
                event_type,
                stream_id=stream_id,
                payload=payload,
                trace_id=trace_id,
                occurred_at=occurred_at,
                dedup_key=dedup_key,
            )

    def _event_payload(self, row) -> dict[str, Any]:
        if row["content_cipher"] is None:
            payload: dict[str, Any] = {}
        else:
            text = self._read_text(row, row["event_id"])
            if row["type"] == "chat.part":
                payload = json.loads(text)
            else:
                payload = {"text": text}
        if row["error_code"] is not None:
            payload["code"] = row["error_code"]
        return payload

    async def _event(
        self,
        session: AsyncSession,
        turn: Turn,
        event_type: EventType,
        *,
        delta: str | None = None,
        payload: dict[str, Any] | None = None,
        code: str | None = None,
    ) -> None:
        event_id = uuid4()
        content_text = (
            delta
            if delta is not None
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            if payload is not None
            else None
        )
        content, key_version = (
            self._cipher.encrypt(content_text, event_id.bytes)
            if content_text is not None
            else (None, None)
        )
        next_sequence = (
            update(conversation)
            .where(conversation.c.id == turn.conversation_id)
            .values(event_sequence=conversation.c.event_sequence + 1)
            .returning(conversation.c.event_sequence)
            .cte("next")
        )
        statement = insert(chat_outbox).from_select(
            [
                chat_outbox.c.conversation_id,
                chat_outbox.c.seq,
                chat_outbox.c.event_id,
                chat_outbox.c.stream_id,
                chat_outbox.c.trace_id,
                chat_outbox.c.type,
                chat_outbox.c.content_cipher,
                chat_outbox.c.key_version,
                chat_outbox.c.error_code,
            ],
            select(
                literal(turn.conversation_id),
                next_sequence.c.event_sequence,
                literal(event_id),
                literal(turn.id),
                literal(turn.trace_id),
                literal(event_type),
                literal(content),
                literal(key_version),
                literal(code),
            ).select_from(next_sequence),
        )
        await session.execute(statement)

    async def _retention_days(
        self, session: AsyncSession, owner_id: UUID | None
    ) -> int:
        if owner_id is None:
            return DEFAULT_RETENTION_DAYS
        days = await session.scalar(
            select(retention_policy.c.retention_days).where(
                retention_policy.c.owner_id == owner_id
            )
        )
        return int(days) if days is not None else DEFAULT_RETENTION_DAYS

    async def _message(
        self,
        session: AsyncSession,
        turn: Turn,
        sequence: int,
        role: ChatRole,
        text: str,
        *,
        owner_id: UUID | None = None,
    ) -> UUID:
        message_id = uuid4()
        content, key_version = self._cipher.encrypt(text, message_id.bytes)
        days = await self._retention_days(session, owner_id)
        await session.execute(
            message.insert().values(
                id=message_id,
                conversation_id=turn.conversation_id,
                turn_id=turn.id,
                sequence=sequence,
                role=role,
                content_cipher=content,
                key_version=key_version,
                expires_at=func.now() + make_interval(days=days),
            )
        )
        return message_id

    def _encrypt_field(self, value: object, part_id: UUID) -> tuple[bytes, int]:
        encoded = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        )
        return self._cipher.encrypt(encoded, part_id.bytes)

    def _decrypt_field(
        self, ciphertext: bytes | None, key_version: int | None, part_id: UUID
    ) -> str | None:
        if ciphertext is None:
            return None
        if key_version is None:
            raise ValueError("missing_key_version")
        return self._cipher.decrypt(ciphertext, key_version, part_id.bytes)

    async def _store_parts(
        self,
        session: AsyncSession,
        message_id: UUID,
        parts: tuple[StoredPart, ...],
    ) -> None:
        for position, part in enumerate(parts):
            part_id = uuid4()
            if isinstance(part, TextPart):
                text_cipher, key_version = self._encrypt_field(part.text, part_id)
                await session.execute(
                    message_part.insert().values(
                        id=part_id,
                        message_id=message_id,
                        position=position,
                        part_type="text",
                        text_or_ref_cipher=text_cipher,
                        key_version=key_version,
                        rendered_html_cipher=None,
                        source_spec_cipher=None,
                        data_cipher=None,
                        widget_version=None,
                        render_status=None,
                    )
                )
                continue
            widget = part.part
            html_cipher, key_version = self._encrypt_field(widget.html, part_id)
            source_value: object | None = None
            if part.template is not None:
                source_value = part.template
            elif part.guideline is not None and part.source is not None:
                source_value = {
                    "guideline": part.guideline,
                    "source": part.source,
                }
            elif part.guideline is not None:
                source_value = part.guideline
            elif part.source is not None:
                source_value = part.source
            source_cipher = (
                self._encrypt_field(source_value, part_id)[0]
                if source_value is not None
                else None
            )
            data_cipher = self._encrypt_field(part.data, part_id)[0]
            await session.execute(
                message_part.insert().values(
                    id=part_id,
                    message_id=message_id,
                    position=position,
                    part_type="widget",
                    text_or_ref_cipher=None,
                    key_version=key_version,
                    rendered_html_cipher=html_cipher,
                    source_spec_cipher=source_cipher,
                    data_cipher=data_cipher,
                    widget_version=widget.widget_version,
                    render_status="succeeded",
                )
            )
            await session.execute(
                widget_instance.insert().values(
                    message_part_id=part_id,
                    widget_id=widget.widget_id,
                    template_hash=widget.template_hash,
                    render_mode=widget.mode,
                    sanitized_html_cipher=html_cipher,
                    source_cipher=source_cipher,
                    data_cipher=data_cipher,
                    key_version=key_version,
                )
            )

    async def _load_parts(
        self, session: AsyncSession, message_ids: list[UUID]
    ) -> dict[UUID, tuple[MessagePart, ...]]:
        if not message_ids:
            return {}
        rows = (
            (
                await session.execute(
                    select(
                        message_part,
                        widget_instance.c.widget_id,
                        widget_instance.c.template_hash,
                        widget_instance.c.render_mode,
                    )
                    .outerjoin(
                        widget_instance,
                        widget_instance.c.message_part_id == message_part.c.id,
                    )
                    .where(message_part.c.message_id.in_(message_ids))
                    .order_by(message_part.c.message_id, message_part.c.position)
                )
            )
            .mappings()
            .all()
        )
        grouped: dict[UUID, list[MessagePart]] = {}
        for row in rows:
            if row["part_type"] == "text":
                text = (
                    self._decrypt_field(
                        row["text_or_ref_cipher"], row["key_version"], row["id"]
                    )
                    or ""
                )
                grouped.setdefault(row["message_id"], []).append(TextPart(text=text))
                continue
            if row["render_mode"] is None:
                continue
            html = (
                self._decrypt_field(
                    row["rendered_html_cipher"], row["key_version"], row["id"]
                )
                or ""
            )
            grouped.setdefault(row["message_id"], []).append(
                WidgetPart(
                    widget_id=row["widget_id"],
                    mode=row["render_mode"],
                    html=html,
                    template_hash=row["template_hash"] or "",
                    widget_version=row["widget_version"] or 1,
                )
            )
        return {key: tuple(value) for key, value in grouped.items()}

    async def _next_message(self, session: AsyncSession, conversation_id: UUID) -> int:
        value = await session.scalar(
            update(conversation)
            .where(conversation.c.id == conversation_id)
            .values(
                message_sequence=conversation.c.message_sequence + 1,
                version=conversation.c.version + 1,
            )
            .returning(conversation.c.message_sequence)
        )
        assert value is not None
        return int(value)

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn:
        request_hash = _submission_request_hash(text, attachment_ids)
        while True:
            try:
                return await self._submit_once(
                    owner_id,
                    key,
                    text,
                    trace_id,
                    attachment_ids=attachment_ids,
                    request_hash=request_hash,
                )
            except _ChatSubmissionRace:
                continue

    async def _submit_once(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...],
        request_hash: bytes,
    ) -> Turn:
        async with self._connection() as session, session.begin():
            while True:
                active = await self._active(session, owner_id)
                locked = (
                    await session.execute(
                        select(conversation.c.id, conversation.c.active)
                        .where(conversation.c.id == active.id)
                        .with_for_update()
                    )
                ).first()
                if locked is None:
                    raise ChatMissing
                if locked[1]:
                    break
                # A concurrent character switch made this conversation inactive
                # between the lookup and the lock; re-query the new active one.
            generation_id = await session.scalar(
                select(active_character.c.generation_id).where(
                    active_character.c.owner_id == owner_id
                )
            )
            receipt = (
                (
                    await session.execute(
                        select(chat_submission).where(
                            chat_submission.c.owner_id == owner_id,
                            chat_submission.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if receipt is not None:
                if receipt["turn_id"] is None:
                    # The receipt is a scrubbed tombstone for a deleted
                    # conversation; the idempotency key must never resurrect it.
                    raise ChatConflict
                receipt_hash = bytes(receipt["request_hash"])
                if receipt_hash == LEGACY_SUBMISSION_HASH:
                    # Backfilled pre-0036 receipts cannot derive the request
                    # hash; verify the stored turn content instead and still
                    # reject once the conversation/turn is gone.
                    prior = (
                        (
                            await session.execute(
                                select(
                                    chat_job,
                                    message.c.id.label("message_id"),
                                    message.c.content_cipher,
                                    message.c.key_version,
                                )
                                .join(
                                    conversation,
                                    conversation.c.id == chat_job.c.conversation_id,
                                )
                                .join(
                                    message,
                                    and_(
                                        message.c.turn_id == chat_job.c.id,
                                        message.c.role == "user",
                                    ),
                                )
                                .where(
                                    conversation.c.owner_id == owner_id,
                                    chat_job.c.id == receipt["turn_id"],
                                    chat_job.c.conversation_id
                                    == receipt["conversation_id"],
                                )
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if prior is None:
                        raise ChatConflict
                    if prior["content_cipher"] is None or prior["key_version"] is None:
                        raise ChatConflict
                    if self._read_text(prior, prior["message_id"]) != text:
                        raise ChatConflict
                    prior_attachments = await message_attachment_ids(
                        session, prior["message_id"]
                    )
                    if set(prior_attachments) != set(attachment_ids):
                        raise ChatConflict
                    return Turn.model_validate(dict(prior)).model_copy(
                        update={"character_generation_id": generation_id}
                    )
                if receipt_hash != request_hash:
                    raise ChatConflict
                prior = (
                    (
                        await session.execute(
                            select(
                                chat_job,
                                message.c.id.label("message_id"),
                                message.c.content_cipher,
                                message.c.key_version,
                            )
                            .join(
                                message,
                                and_(
                                    message.c.turn_id == chat_job.c.id,
                                    message.c.role == "user",
                                ),
                            )
                            .where(
                                chat_job.c.id == receipt["turn_id"],
                                chat_job.c.conversation_id
                                == receipt["conversation_id"],
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if prior is None:
                    raise ChatConflict
                return Turn.model_validate(dict(prior)).model_copy(
                    update={"character_generation_id": generation_id}
                )
            prior = (
                (
                    await session.execute(
                        select(
                            chat_job,
                            message.c.id.label("message_id"),
                            message.c.content_cipher,
                            message.c.key_version,
                        )
                        .join(
                            conversation,
                            conversation.c.id == chat_job.c.conversation_id,
                        )
                        .join(
                            message,
                            and_(
                                message.c.turn_id == chat_job.c.id,
                                message.c.role == "user",
                            ),
                        )
                        .where(
                            conversation.c.owner_id == owner_id,
                            chat_job.c.idempotency_key == key,
                        )
                        .order_by(chat_job.c.created_at, chat_job.c.id)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if prior is not None:
                if prior["content_cipher"] is None or prior["key_version"] is None:
                    raise ChatConflict
                if self._read_text(prior, prior["message_id"]) != text:
                    raise ChatConflict
                prior_attachments = await message_attachment_ids(
                    session, prior["message_id"]
                )
                if set(prior_attachments) != set(attachment_ids):
                    raise ChatConflict
                return Turn.model_validate(dict(prior)).model_copy(
                    update={"character_generation_id": generation_id}
                )

            pending = await session.scalar(
                select(func.count())
                .select_from(chat_job)
                .where(
                    chat_job.c.conversation_id == active.id,
                    chat_job.c.state.in_(("queued", "running")),
                )
            )
            assert pending is not None
            if pending >= 16:
                raise ChatCapacity

            sequence = await self._next_message(session, active.id)
            row = (
                (
                    await session.execute(
                        chat_job.insert()
                        .values(
                            id=uuid4(),
                            conversation_id=active.id,
                            input_sequence=sequence,
                            idempotency_key=key,
                            trace_id=trace_id,
                            state="queued",
                        )
                        .returning(chat_job)
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
            turn = Turn.model_validate(dict(row)).model_copy(
                update={"character_generation_id": generation_id}
            )
            receipt_row = (
                await session.execute(
                    insert(chat_submission)
                    .values(
                        owner_id=owner_id,
                        idempotency_key=key,
                        conversation_id=active.id,
                        turn_id=turn.id,
                        request_hash=request_hash,
                        created_at=datetime.now(UTC),
                    )
                    .on_conflict_do_nothing(
                        index_elements=["owner_id", "idempotency_key"]
                    )
                    .returning(chat_submission.c.turn_id)
                )
            ).first()
            if receipt_row is None:
                raise _ChatSubmissionRace
            message_id = await self._message(
                session, turn, sequence, "user", text, owner_id=owner_id
            )
            await attach_to_message(
                session,
                owner_id=owner_id,
                conversation_id=active.id,
                message_id=message_id,
                attachment_ids=attachment_ids,
            )
            await self._event(session, turn, "chat.queued")
            return turn

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(chat_job)
                        .join(
                            conversation,
                            conversation.c.id == chat_job.c.conversation_id,
                        )
                        .where(
                            chat_job.c.id == turn_id,
                            conversation.c.owner_id == owner_id,
                        )
                        .with_for_update(of=chat_job)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            turn = Turn.model_validate(dict(row))
            if turn.state == "queued":
                return await self._finish(session, turn, "chat.cancelled")
            if turn.state == "running" and not row["cancel_requested"]:
                row = (
                    (
                        await session.execute(
                            update(chat_job)
                            .where(chat_job.c.id == turn_id)
                            .values(
                                cancel_requested=True,
                                version=chat_job.c.version + 1,
                            )
                            .returning(chat_job)
                        )
                    )
                    .mappings()
                    .first()
                )
                assert row is not None
                return Turn.model_validate(dict(row))
            return turn

    async def cancel_for_character_switch(
        self,
        session: AsyncSession,
        owner_id: UUID,
        *,
        now: datetime,
        trace_id: UUID | None = None,
    ) -> None:
        """Stop owner chat turns on a character switch inside the caller's tx.

        Queued turns become terminal cancellations; running turns only receive a
        durable cancel request. Leases and LLM slots are never released here and
        specialist/background ``job`` rows are never touched.
        """
        del now, trace_id
        rows = (
            (
                await session.execute(
                    select(chat_job)
                    .join(
                        conversation,
                        conversation.c.id == chat_job.c.conversation_id,
                    )
                    .where(
                        conversation.c.owner_id == owner_id,
                        chat_job.c.state.in_(("queued", "running")),
                    )
                    .with_for_update(of=chat_job)
                )
            )
            .mappings()
            .all()
        )
        for row in rows:
            turn = Turn.model_validate(dict(row))
            if turn.state == "queued":
                await self._finish(
                    session,
                    turn,
                    "chat.cancelled",
                    code="character_switched",
                )
            else:
                await session.execute(
                    update(chat_job)
                    .where(chat_job.c.id == turn.id)
                    .values(
                        cancel_requested=True,
                        version=chat_job.c.version + 1,
                    )
                )

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        async with AsyncExitStack() as stack:
            try:
                connection = await stack.enter_async_context(
                    connection_scope(self._sessions)
                )
            except SQLAlchemyError, OSError, TimeoutError:
                raise ChatUnavailable from None
            # Session-level advisory locks survive COMMIT/ROLLBACK and belong
            # to the PostgreSQL session (pooled connection), so the same
            # dedicated connection must acquire, commit the acquire
            # transaction, run the body, unlock, and commit the unlock
            # transaction. Pool reset only rolls back and would not release
            # a lock left on a different pooled connection.
            acquired = False
            try:
                acquired = bool(
                    await connection.scalar(select(func.pg_try_advisory_lock(8162291)))
                )
                await connection.commit()
            except SQLAlchemyError, OSError, TimeoutError:
                if acquired:
                    with suppress(BaseException):
                        await _invalidate_connection(connection)
                raise ChatUnavailable from None
            except BaseException:
                if acquired:
                    with suppress(BaseException):
                        await _invalidate_connection(connection)
                raise
            if not acquired:
                now = time.monotonic()
                if (
                    self._last_lock_warning is None
                    or now - self._last_lock_warning >= 60.0
                ):
                    self._last_lock_warning = now
                    logger.warning("chat_worker_lock_unavailable lock=8162291")
                yield False
                return
            try:
                yield True
            finally:
                try:
                    unlocked = bool(
                        await connection.scalar(
                            select(func.pg_advisory_unlock(8162291))
                        )
                    )
                    await connection.commit()
                except SQLAlchemyError, OSError, TimeoutError:
                    with suppress(BaseException):
                        await _invalidate_connection(connection)
                    raise ChatUnavailable from None
                except BaseException:
                    # Never return a connection to the pool while it may
                    # still hold the session-level advisory lock.
                    with suppress(BaseException):
                        await _invalidate_connection(connection)
                    raise
                if not unlocked:
                    logger.warning("chat_worker_lock_release_failed lock=8162291")

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        async with self._connection() as session, session.begin():
            active = await self._active(session, owner_id)
            running = (
                (
                    await session.execute(
                        select(
                            chat_job,
                            (chat_job.c.lease_until < func.clock_timestamp()).label(
                                "expired"
                            ),
                        )
                        .where(
                            chat_job.c.conversation_id == active.id,
                            chat_job.c.state == "running",
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if running is not None:
                if not running["expired"]:
                    return None
                await self._finish(
                    session,
                    Turn.model_validate(dict(running)),
                    "chat.failed",
                    code="worker_interrupted",
                )
                # Release the conversation row before claiming any other job.
                return None
            row = (
                (
                    await session.execute(
                        select(
                            chat_job,
                            persona.c.core_version,
                            persona_traits.c.tone,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                            conversation.c.persona_id,
                            conversation.c.character_id,
                            character_bundle.c.name.label("character_name"),
                            character_bundle.c.version.label("bundle_version"),
                            personality_state.c.tone_tags,
                            personality_state.c.tastes,
                            personality_state.c.habits,
                            personality_state.c.relationship_warmth,
                            personality_state.c.relationship_playfulness,
                            personality_state.c.relationship_formality,
                        )
                        .join(
                            conversation,
                            conversation.c.id == chat_job.c.conversation_id,
                        )
                        .join(persona, persona.c.id == conversation.c.persona_id)
                        .join(
                            persona_traits,
                            persona_traits.c.persona_id == persona.c.id,
                        )
                        .outerjoin(
                            character_bundle,
                            character_bundle.c.id == conversation.c.character_id,
                        )
                        .outerjoin(
                            personality_state,
                            personality_state.c.persona_id == persona.c.id,
                        )
                        .where(
                            chat_job.c.conversation_id == active.id,
                            chat_job.c.state == "queued",
                        )
                        .order_by(chat_job.c.input_sequence)
                        .limit(1)
                        .with_for_update(of=chat_job)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            updated = (
                (
                    await session.execute(
                        update(chat_job)
                        .where(chat_job.c.id == row["id"])
                        .values(
                            state="running",
                            checkpoint="provider_started",
                            lease_owner=worker_id,
                            lease_until=func.clock_timestamp() + make_interval(secs=8),
                            version=chat_job.c.version + 1,
                        )
                        .returning(chat_job)
                    )
                )
                .mappings()
                .first()
            )
            request_id = uuid4()
            await session.execute(
                chat_attempt.insert().values(
                    id=request_id, job_id=row["id"], worker_id=worker_id
                )
            )
            assert updated is not None
            turn = Turn.model_validate(dict(updated))
            await self._event(session, turn, "chat.started")
            return Claim(
                turn,
                request_id,
                worker_id,
                row["input_sequence"],
                row["core_version"],
                row["tone"],
                self.personality_base(row, row["persona_id"]),
                row["persona_id"],
                row["character_id"],
                _personality_expression(row),
                owner_id=owner_id,
                idempotency_key=row["idempotency_key"],
                character_name=row["character_name"],
                bundle_version=row["bundle_version"],
            )

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(message)
                        .join(chat_job, chat_job.c.id == message.c.turn_id)
                        .where(
                            message.c.conversation_id == claim.turn.conversation_id,
                            message.c.content_cipher.is_not(None),
                            or_(
                                message.c.turn_id == claim.turn.id,
                                and_(
                                    chat_job.c.input_sequence < claim.input_sequence,
                                    chat_job.c.state == "succeeded",
                                ),
                            ),
                        )
                        .order_by(
                            chat_job.c.input_sequence.desc(),
                            message.c.sequence.desc(),
                        )
                        .limit(20)
                    )
                )
                .mappings()
                .all()
            )
            return [
                (row["role"], self._read_text(row, row["id"])) for row in reversed(rows)
            ]

    async def _lease(self, session: AsyncSession, claim: Claim) -> bool:
        row = (
            await session.execute(
                select(chat_job.c.cancel_requested)
                .where(
                    chat_job.c.id == claim.turn.id,
                    chat_job.c.lease_owner == claim.worker_id,
                    chat_job.c.state == "running",
                    chat_job.c.lease_until > func.clock_timestamp(),
                )
                .with_for_update()
            )
        ).first()
        if row is None:
            raise ChatUnavailable
        return bool(row[0])

    async def renew_lease(self, claim: Claim) -> bool:
        """Extend only the current, unexpired owner; stale writers stay fenced."""
        async with self._connection() as session, session.begin():
            row = (
                await session.execute(
                    update(chat_job)
                    .where(
                        chat_job.c.id == claim.turn.id,
                        chat_job.c.lease_owner == claim.worker_id,
                        chat_job.c.state == "running",
                        chat_job.c.lease_until > func.clock_timestamp(),
                    )
                    .values(lease_until=func.clock_timestamp() + make_interval(secs=8))
                    .returning(chat_job.c.cancel_requested)
                )
            ).first()
            if row is None:
                raise ChatUnavailable
            await self._record_heartbeat(session, claim.worker_id, "ready")
            return bool(row[0])

    async def _delta_event(
        self, claim: Claim, event_type: EventType, text: str
    ) -> bool:
        async with self._connection() as session, session.begin():
            if await self._lease(session, claim):
                return False
            await self._record_heartbeat(session, claim.worker_id, "ready")
            await self._event(session, claim.turn, event_type, delta=text)
            return True

    async def delta(self, claim: Claim, text: str) -> bool:
        return await self._delta_event(claim, "chat.delta", text)

    async def voice(self, claim: Claim, text: str) -> bool:
        return await self._delta_event(claim, "chat.voice", text)

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[StoredPart, ...] = (),
    ) -> None:
        async with self._connection() as session, session.begin():
            cancelled = await self._lease(session, claim)
            if cancelled and event_type == "chat.completed":
                event_type, reply, parts = "chat.cancelled", None, ()
            if reply is not None:
                sequence = await self._next_message(session, claim.turn.conversation_id)
                message_id = await self._message(
                    session,
                    claim.turn,
                    sequence,
                    "assistant",
                    reply,
                    owner_id=claim.owner_id,
                )
                stored = parts or (TextPart(text=reply),)
                await self._store_parts(session, message_id, stored)
                # Widget parts are emitted once at render completion, before the
                # terminal event, inside the same transaction and only when the
                # turn was not cancelled (barge-in/generation discard).
                for item in stored:
                    if isinstance(item, WidgetRecord):
                        await self._event(
                            session,
                            claim.turn,
                            "chat.part",
                            payload={"part": item.part.model_dump(mode="json")},
                        )
            await self._finish(session, claim.turn, event_type, code=code)
            await expire_nonpersistent_attachments(
                session, claim.turn.id, datetime.now(UTC)
            )

    async def _finish(
        self,
        session: AsyncSession,
        turn: Turn,
        event_type: EventType,
        *,
        code: str | None = None,
    ) -> Turn:
        state = {
            "chat.completed": "succeeded",
            "chat.failed": "failed",
            "chat.cancelled": "cancelled",
        }[event_type]
        row = (
            (
                await session.execute(
                    update(chat_job)
                    .where(chat_job.c.id == turn.id)
                    .values(
                        state=state,
                        checkpoint="terminal",
                        lease_owner=None,
                        lease_until=None,
                        version=chat_job.c.version + 1,
                        error_code=code,
                    )
                    .returning(chat_job)
                )
            )
            .mappings()
            .first()
        )
        await session.execute(
            update(chat_attempt)
            .where(chat_attempt.c.job_id == turn.id)
            .values(ended_at=func.now(), error_code=code)
        )
        await self._event(session, turn, event_type, code=code)
        assert row is not None
        return Turn.model_validate(dict(row))

    async def _insert_active(
        self,
        session: AsyncSession,
        owner_id: UUID,
        persona_id: UUID,
        character_id: UUID | None,
    ) -> UUID:
        conversation_id = uuid4()
        await session.execute(
            conversation.insert().values(
                id=conversation_id,
                owner_id=owner_id,
                persona_id=persona_id,
                character_id=character_id,
            )
        )
        return conversation_id

    async def _append_conversation_changed(
        self,
        session: AsyncSession,
        owner_id: UUID,
        conversation_id: UUID,
        *,
        now: datetime,
        trace_id: UUID | None = None,
        event_seq: int = 0,
    ) -> None:
        await append_realtime_event(
            session,
            owner_id,
            "conversation.changed",
            stream_id=owner_id,
            payload={
                "conversation_id": str(conversation_id),
                "active": True,
                "ephemeral": False,
                "event_seq": event_seq,
            },
            trace_id=trace_id if trace_id is not None else uuid4(),
            occurred_at=now,
        )

    async def _ensure_active_character(
        self,
        session: AsyncSession,
        owner_id: UUID,
        character_id: UUID | None,
        now: datetime,
    ) -> None:
        """Keep the active character row present without changing its epoch/generation."""
        if character_id is None:
            return
        version = await session.scalar(
            select(character_bundle.c.version).where(
                character_bundle.c.id == character_id,
                character_bundle.c.owner_id == owner_id,
            )
        )
        if version is None:
            return
        await session.execute(
            insert(active_character)
            .values(
                owner_id=owner_id,
                character_id=character_id,
                bundle_version=int(version),
                generation_id=uuid4(),
                epoch=1,
                version=1,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["owner_id"])
        )

    async def _conversation_by_id(
        self, session: AsyncSession, owner_id: UUID, conversation_id: UUID
    ) -> Conversation:
        row = (
            (
                await session.execute(
                    _conversation_select().where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.id == conversation_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ChatMissing
        return await self._conversation_from_row(session, row)

    async def _pending_jobs(self, session: AsyncSession, conversation_id: UUID) -> int:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(chat_job)
                .where(
                    chat_job.c.conversation_id == conversation_id,
                    chat_job.c.state.in_(("queued", "running")),
                )
            )
            or 0
        )

    async def archive_conversation(
        self,
        owner_id: UUID,
        conversation_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Conversation:
        """Archive a conversation. Archiving the active one starts a fresh active one."""
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(conversation)
                        .where(
                            conversation.c.id == conversation_id,
                            conversation.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ChatMissing
            if row["active"]:
                if await self._pending_jobs(session, conversation_id) > 0:
                    raise ChatConflict
                await session.execute(
                    update(conversation)
                    .where(conversation.c.id == conversation_id)
                    .values(
                        active=False,
                        status="archived",
                        archived_at=now,
                        version=conversation.c.version + 1,
                    )
                )
                new_id = await self._insert_active(
                    session, owner_id, row["persona_id"], row["character_id"]
                )
                await self._ensure_active_character(
                    session, owner_id, row["character_id"], now
                )
                await self._append_conversation_changed(
                    session, owner_id, new_id, now=now, trace_id=trace_id
                )
            elif row["status"] != "archived":
                await session.execute(
                    update(conversation)
                    .where(conversation.c.id == conversation_id)
                    .values(
                        status="archived",
                        archived_at=now,
                        version=conversation.c.version + 1,
                    )
                )
            return await self._conversation_by_id(session, owner_id, conversation_id)

    async def delete_conversation(
        self,
        owner_id: UUID,
        conversation_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> None:
        """Manually delete a conversation original and propagate its tombstone."""
        stages: list[tuple[str, int]] = []
        current_stage: str | None = None
        try:
            async with self._connection() as session, session.begin():
                row = (
                    (
                        await session.execute(
                            select(conversation)
                            .where(
                                conversation.c.id == conversation_id,
                                conversation.c.owner_id == owner_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise ChatMissing
                if await self._pending_jobs(session, conversation_id) > 0:
                    raise ChatConflict
                from pda_persistence.schema import memory_source

                current_stage = "memory_provenance"
                provenance_result = await session.execute(
                    update(memory_source)
                    .where(memory_source.c.conversation_id == conversation_id)
                    .values(source_deleted=True)
                )
                memory_provenance_count = affected_rows(provenance_result)
                current_stage = "outbox"
                job_ids = select(chat_job.c.id).where(
                    chat_job.c.conversation_id == conversation_id
                )
                await session.execute(
                    delete(chat_attempt).where(chat_attempt.c.job_id.in_(job_ids))
                )
                outbox_result = await session.execute(
                    delete(chat_outbox).where(
                        chat_outbox.c.conversation_id == conversation_id
                    )
                )
                outbox_count = affected_rows(outbox_result)
                # Legacy chat_job rows may not have a receipt (pre-0036); record a
                # scrubbed tombstone for their idempotency keys before deleting.
                await session.execute(
                    insert(chat_submission)
                    .from_select(
                        [
                            "owner_id",
                            "idempotency_key",
                            "conversation_id",
                            "turn_id",
                            "request_hash",
                            "created_at",
                        ],
                        select(
                            literal(owner_id, type_=chat_submission.c.owner_id.type),
                            chat_job.c.idempotency_key,
                            cast(null(), chat_submission.c.conversation_id.type),
                            cast(null(), chat_submission.c.turn_id.type),
                            cast(literal(b""), chat_submission.c.request_hash.type),
                            chat_job.c.created_at,
                        )
                        .where(chat_job.c.conversation_id == conversation_id)
                        .order_by(chat_job.c.created_at, chat_job.c.id),
                    )
                    .on_conflict_do_nothing(
                        index_elements=["owner_id", "idempotency_key"]
                    )
                )
                # Scrub the derived plaintext hash and references while keeping the
                # (owner_id, idempotency_key) tombstone row so retries stay conflicts.
                await session.execute(
                    update(chat_submission)
                    .where(
                        chat_submission.c.owner_id == owner_id,
                        chat_submission.c.conversation_id == conversation_id,
                    )
                    .values(request_hash=b"", conversation_id=None, turn_id=None)
                )
                current_stage = "attachments"
                attachment_count = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(message_attachment)
                        .where(
                            message_attachment.c.conversation_id == conversation_id
                        )
                    )
                    or 0
                )
                await delete_conversation_attachments(session, conversation_id)
                current_stage = "messages"
                message_count = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(message)
                        .where(message.c.conversation_id == conversation_id)
                    )
                    or 0
                )
                # message references chat_job(turn_id), so remove messages first.
                await session.execute(
                    delete(message).where(message.c.conversation_id == conversation_id)
                )
                await session.execute(
                    delete(chat_job).where(chat_job.c.conversation_id == conversation_id)
                )
                await session.execute(
                    delete(conversation).where(conversation.c.id == conversation_id)
                )
                current_stage = "captures"
                capture_count = await soft_delete_captures_for_conversation(
                    session,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    now=now,
                )
                scope_kind = (
                    "character" if row["character_id"] is not None else "owner_shared"
                )
                current_stage = "tombstone"
                statement = insert(deletion_tombstone).values(
                    entity_type="conversation",
                    entity_id=conversation_id,
                    deleted_at=now,
                    scope_kind=scope_kind,
                    version=int(row["version"]) + 1,
                    propagation_state="propagated",
                )
                statement = statement.on_conflict_do_update(
                    index_elements=["entity_type", "entity_id"],
                    set_={
                        "deleted_at": statement.excluded.deleted_at,
                        "version": statement.excluded.version,
                        "propagation_state": "propagated",
                    },
                )
                tombstone_result = await session.execute(statement)
                tombstone_count = affected_rows(tombstone_result)
                current_stage = "outbox"
                outbox_insert_result = await session.execute(
                    outbox.insert().values(
                        event_id=uuid4(),
                        owner_id=owner_id,
                        topic="conversation.deleted",
                        entity_type="conversation",
                        entity_id=conversation_id,
                        payload={
                            "message_count": message_count,
                            "scope_kind": scope_kind,
                            "character_id": (
                                str(row["character_id"])
                                if row["character_id"] is not None
                                else None
                            ),
                        },
                        schema_version=1,
                        created_at=now,
                        trace_id=trace_id or uuid4(),
                    )
                )
                outbox_count += affected_rows(outbox_insert_result)
                if row["active"]:
                    new_id = await self._insert_active(
                        session, owner_id, row["persona_id"], row["character_id"]
                    )
                    await self._ensure_active_character(
                        session, owner_id, row["character_id"], now
                    )
                    await self._append_conversation_changed(
                        session, owner_id, new_id, now=now, trace_id=trace_id
                    )
                stages.extend(
                    [
                        ("memory_provenance", memory_provenance_count),
                        ("outbox", outbox_count),
                        ("attachments", attachment_count),
                        ("messages", message_count),
                        ("captures", capture_count),
                        ("tombstone", tombstone_count),
                    ]
                )
        except Exception:
            if current_stage is not None:
                emit_deletion_propagation(
                    stage=current_stage, outcome="failed", count=0
                )
            raise
        for stage, count in stages:
            emit_deletion_propagation(stage=stage, outcome="completed", count=count)
        for stage in ("index_vector", "cache"):
            emit_deletion_propagation(stage=stage, outcome="unsupported", count=0)

    async def recalculate_expiry(
        self, owner_id: UUID, retention_days: int, now: datetime
    ) -> int:
        """Apply a newly selected retention period to unexpired originals."""
        del now
        async with self._connection() as session, session.begin():
            return await recalculate_expiry_in_session(
                session, owner_id, retention_days
            )

    async def cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        """Emit safe retention cleanup telemetry around TTL cleanup.

        Events record only aggregate counts, allow-listed stage/outcome/reason
        codes and a monotonic duration. Deleted content, paths and record or
        conversation identifiers are never included, and events never claim
        external provider or immediate all-backup deletion
        (``external_deletion_guaranteed`` is always ``False``).
        """
        timer = MonotonicTimer()
        try:
            result = await self._cleanup_expired(owner_id, now)
        except Exception as error:
            _, reason = classify_exception(error)
            _emit_retention_cleanup(
                stage="chat_ttl",
                event="retention.cleanup.failed",
                outcome="failed",
                reason=reason,
                duration_ms=timer.stop(),
                processed_count=0,
                deleted_count=0,
                deletion_scope={
                    "messages": 0,
                    "conversations": 0,
                    "outbox_events": 0,
                    "attachments": 0,
                },
            )
            raise
        deletion_scope = {
            "messages": result.messages_expired,
            "conversations": result.conversations_archived,
            "outbox_events": result.outbox_events_pruned,
            "attachments": result.attachments_expired,
        }
        _emit_retention_cleanup(
            stage="chat_ttl",
            event="retention.cleanup.finished",
            outcome="ok",
            reason="completed",
            duration_ms=timer.stop(),
            processed_count=sum(deletion_scope.values()),
            deleted_count=(
                result.messages_expired
                + result.outbox_events_pruned
                + result.attachments_expired
            ),
            deletion_scope=deletion_scope,
        )
        return result

    async def _cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        """Expire originals past TTL, mark provenance, prune outbox text, archive stale conversations."""
        async with self._connection() as session, session.begin():
            policy = (
                (
                    await session.execute(
                        select(
                            retention_policy.c.retention_days,
                            retention_policy.c.archive_days,
                        ).where(retention_policy.c.owner_id == owner_id)
                    )
                )
                .mappings()
                .first()
            )
            retention_days = (
                int(policy["retention_days"])
                if policy is not None
                else DEFAULT_RETENTION_DAYS
            )
            archive_days = policy["archive_days"] if policy is not None else None
            due = (
                select(message.c.id)
                .join(
                    conversation,
                    conversation.c.id == message.c.conversation_id,
                )
                .where(
                    conversation.c.owner_id == owner_id,
                    message.c.expired_at.is_(None),
                    message.c.expires_at.is_not(None),
                    message.c.expires_at <= now,
                )
                .with_for_update(of=message)
                .cte("due")
            )
            expired = (
                await session.execute(
                    update(message)
                    .where(message.c.id == due.c.id)
                    .values(
                        content_cipher=None,
                        key_version=None,
                        expired_at=now,
                    )
                    .returning(message.c.id, message.c.turn_id)
                )
            ).all()
            if expired:
                from pda_persistence.schema import memory_source

                for start in range(0, len(expired), RETENTION_BATCH_SIZE):
                    chunk = expired[start : start + RETENTION_BATCH_SIZE]
                    message_ids = [row.id for row in chunk]
                    turn_ids = [row.turn_id for row in chunk]
                    await session.execute(
                        delete(message_part).where(
                            message_part.c.message_id.in_(message_ids)
                        )
                    )
                    await session.execute(
                        update(memory_source)
                        .where(
                            or_(
                                memory_source.c.message_id.in_(message_ids),
                                memory_source.c.turn_id.in_(turn_ids),
                            )
                        )
                        .values(source_deleted=True)
                    )
                    await soft_delete_captures_for_turns(
                        session,
                        owner_id=owner_id,
                        turn_ids=turn_ids,
                        now=now,
                    )
            attachments_expired = 0
            for start in range(0, len(expired), RETENTION_BATCH_SIZE):
                chunk = expired[start : start + RETENTION_BATCH_SIZE]
                attachments_expired += await expire_message_attachments(
                    session, [row.id for row in chunk], now
                )
            attachments_expired += await expire_stale_uploads(session, owner_id, now)
            cutoff = now - timedelta(days=retention_days)
            await session.execute(
                delete(chat_submission).where(
                    chat_submission.c.owner_id == owner_id,
                    chat_submission.c.created_at <= cutoff,
                )
            )
            pruned = await session.execute(
                delete(chat_outbox)
                .where(
                    chat_outbox.c.conversation_id == conversation.c.id,
                    conversation.c.owner_id == owner_id,
                    chat_outbox.c.content_cipher.is_not(None),
                    chat_outbox.c.occurred_at <= cutoff,
                )
                .execution_options(synchronize_session=False)
            )
            pruned_count = affected_rows(pruned)
            await session.execute(
                delete(realtime_event).where(
                    realtime_event.c.owner_id == owner_id,
                    realtime_event.c.occurred_at <= cutoff,
                )
            )
            archived_count = 0
            if archive_days is not None:
                cutoff_archive = now - timedelta(days=int(archive_days))
                stale = (
                    select(conversation.c.id)
                    .outerjoin(
                        message,
                        message.c.conversation_id == conversation.c.id,
                    )
                    .where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(False),
                        conversation.c.status == "open",
                    )
                    .group_by(conversation.c.id)
                    .having(
                        func.coalesce(
                            func.max(message.c.created_at),
                            conversation.c.created_at,
                        )
                        <= cutoff_archive
                    )
                    .cte("stale")
                )
                archived = (
                    await session.execute(
                        update(conversation)
                        .where(conversation.c.id == stale.c.id)
                        .values(
                            status="archived",
                            archived_at=now,
                            version=conversation.c.version + 1,
                        )
                        .returning(conversation.c.id)
                    )
                ).all()
                archived_count = len(archived)
                # Auto-archive a stale active conversation and start a fresh one.
                stale_active = (
                    (
                        await session.execute(
                            select(
                                conversation.c.id,
                                conversation.c.persona_id,
                                conversation.c.character_id,
                            )
                            .where(
                                conversation.c.owner_id == owner_id,
                                conversation.c.active.is_(True),
                                func.coalesce(
                                    select(func.max(message.c.created_at))
                                    .where(
                                        message.c.conversation_id == conversation.c.id
                                    )
                                    .scalar_subquery(),
                                    conversation.c.created_at,
                                )
                                <= cutoff_archive,
                            )
                            .with_for_update(of=conversation)
                        )
                    )
                    .mappings()
                    .first()
                )
                if (
                    stale_active is not None
                    and await self._pending_jobs(session, stale_active["id"]) == 0
                ):
                    await session.execute(
                        update(conversation)
                        .where(conversation.c.id == stale_active["id"])
                        .values(
                            active=False,
                            status="archived",
                            archived_at=now,
                            version=conversation.c.version + 1,
                        )
                    )
                    new_id = await self._insert_active(
                        session,
                        owner_id,
                        stale_active["persona_id"],
                        stale_active["character_id"],
                    )
                    await self._ensure_active_character(
                        session, owner_id, stale_active["character_id"], now
                    )
                    await self._append_conversation_changed(
                        session, owner_id, new_id, now=now
                    )
                    archived_count += 1
        return CleanupResult(
            messages_expired=len(expired),
            conversations_archived=archived_count,
            outbox_events_pruned=pruned_count,
            attachments_expired=attachments_expired,
        )
