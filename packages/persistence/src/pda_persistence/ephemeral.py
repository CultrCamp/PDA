"""Non-persistent temporary conversation store (FR-10, ADR-011).

Temporary conversations live only in process memory with a TTL. They never
insert into durable conversation/message/job/outbox tables, so restart recovery
is impossible by design.

Logging privacy contract (LOG-34): entry, exit and cleanup emit only minimal
safe reason codes and integer counts (plus monotonic cleanup duration). Events
never carry conversation or attachment IDs, raw message text, emotion or
relationship changes, owner identifiers, or long-term tracking identifiers
(including ``trace_id``), even when a trace context is active. Ephemeral
content is never persisted to any log sink, regardless of content-capture
toggles.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from pda_attachments import DEFAULT_LIMITS, AttachmentKind, ParsedAttachment
from pda_logging import LogLevel, get_logger
from pda_logging.timing import elapsed_ms
from pda_persistence.chat import (
    CHAT_EVENT,
    ActiveSnapshot,
    AttachmentGone,
    AttachmentStatus,
    AttachmentView,
    ChatCapacity,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRole,
    ChatUnavailable,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnAttachment,
    TurnState,
)
from pda_persistence.parts import StoredPart, TextPart, WidgetRecord
from pda_persistence.postgres import Claim

DEFAULT_EPHEMERAL_TTL_SECONDS = 1800
MAX_EPHEMERAL_PENDING_TURNS = 16
MAX_EPHEMERAL_EVENTS = 2000

EPHEMERAL_LOG_COMPONENT = "ephemeral"
EPHEMERAL_SESSION_ENTERED = "ephemeral.session.entered"
EPHEMERAL_SESSION_EXITED = "ephemeral.session.exited"
EPHEMERAL_CLEANUP_FINISHED = "ephemeral.cleanup.finished"
EPHEMERAL_CLEANUP_FAILED = "ephemeral.cleanup.failed"

_REASON_USER_REQUESTED = "user_requested"
_REASON_TTL_EXPIRED = "ttl_expired"
_REASON_EXPLICIT_DELETE = "explicit_delete"
_REASON_CLEANUP_ERROR = "cleanup_error"
_EPHEMERAL_LOGGER = get_logger(EPHEMERAL_LOG_COMPONENT)


def _emit_ephemeral_event(
    event: str,
    *,
    reason: str,
    count_name: str,
    count: int,
    outcome: str = "ok",
    level: LogLevel = LogLevel.INFO,
    duration_ms: int | None = None,
) -> None:
    """Emit one minimal ephemeral lifecycle event without tracking identifiers.

    ``trace={}`` suppresses the active trace context so no ``trace_id``,
    ``turn_id``, ``job_id``, ``request_id`` or ``span_id`` is attached.
    """

    fields: dict[str, object] = {"reason": reason, count_name: max(0, count)}
    if duration_ms is not None:
        fields["duration_ms"] = max(0, duration_ms)
    try:
        _EPHEMERAL_LOGGER.emit(
            event,
            level=level,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace={},
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break ephemeral paths
        return


@dataclass
class EphemeralAttachment:
    """Attachment kept only in process memory for one temporary session."""

    id: UUID
    conversation_id: UUID
    filename: str
    kind: AttachmentKind
    mime: str
    size: int
    content_hash: str
    consent: bool
    status: AttachmentStatus
    created_at: datetime
    expires_at: datetime | None
    derived_text: str | None
    data: bytes
    message_id: UUID | None = None
    deleted_at: datetime | None = None


class EphemeralStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    active: bool
    recall_existing_memories: bool = True
    conversation_id: UUID | None = None
    expires_at: datetime | None = None
    ttl_seconds: int = DEFAULT_EPHEMERAL_TTL_SECONDS
    expression: dict | None = None


@dataclass
class EphemeralSession:
    id: UUID
    owner_id: UUID
    persona_id: UUID
    persona_name: str
    created_at: datetime
    expires_at: datetime
    core_version: int = 1
    tone: str = "concise and kind"
    system_prompt: str = ""
    personality_expression: str = ""
    character_id: UUID | None = None
    bundle_version: int | None = None
    character: dict | None = None
    recall_existing_memories: bool = True
    version: int = 1
    turns: dict[UUID, Turn] = field(default_factory=dict)
    inputs: dict[UUID, str] = field(default_factory=dict)
    input_sequences: dict[UUID, int] = field(default_factory=dict)
    admitted: dict[UUID, UUID] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)
    events: list[ChatEvent] = field(default_factory=list)
    queue: list[UUID] = field(default_factory=list)
    expression: dict | None = None
    next_event_seq: int = 0
    next_message_seq: int = 0
    lease_owner: UUID | None = None
    lease_until: datetime | None = None
    cancel_requested: bool = False
    attachments: dict[UUID, EphemeralAttachment] = field(default_factory=dict)
    turn_attachments: dict[UUID, list[UUID]] = field(default_factory=dict)


class EphemeralConversationStore:
    """In-memory temporary conversation state shared by API and worker in one process."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_EPHEMERAL_TTL_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ephemeral ttl_seconds must be positive")
        self.ttl_seconds = ttl_seconds
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sessions: dict[UUID, EphemeralSession] = {}
        self._lock = asyncio.Lock()
        self._expire_listeners: list[Callable[[UUID], None]] = []

    def _now(self) -> datetime:
        return self._clock()

    def add_expire_listener(self, callback: Callable[[UUID], None]) -> None:
        self._expire_listeners.append(callback)

    def _notify_expired(self, owner_id: UUID) -> None:
        for callback in list(self._expire_listeners):
            callback(owner_id)

    def _drop_expired(self, owner_id: UUID) -> None:
        session = self._sessions.get(owner_id)
        if session is not None and session.expires_at <= self._now():
            del self._sessions[owner_id]
            _emit_ephemeral_event(
                EPHEMERAL_SESSION_EXITED,
                reason=_REASON_TTL_EXPIRED,
                count_name="active_count",
                count=0,
            )
            self._notify_expired(owner_id)

    def _touch(self, session: EphemeralSession) -> None:
        session.expires_at = self._now() + timedelta(seconds=self.ttl_seconds)

    def _status(self, session: EphemeralSession | None) -> EphemeralStatus:
        if session is None:
            return EphemeralStatus(active=False, ttl_seconds=self.ttl_seconds)
        return EphemeralStatus(
            active=True,
            recall_existing_memories=session.recall_existing_memories,
            conversation_id=session.id,
            expires_at=session.expires_at,
            ttl_seconds=self.ttl_seconds,
            expression=session.expression,
        )

    def _conversation(self, session: EphemeralSession) -> Conversation:
        last_activity = (
            session.messages[-1].created_at if session.messages else session.created_at
        )
        preview = next(
            (
                message.text[:120]
                for message in reversed(session.messages)
                if message.role == "user"
            ),
            None,
        )
        return Conversation(
            id=session.id,
            persona_id=session.persona_id,
            persona_name=session.persona_name,
            created_at=session.created_at,
            version=session.version,
            active=True,
            last_activity=last_activity,
            message_count=len(session.messages),
            preview=preview,
            character_id=session.character_id,
            bundle_version=session.bundle_version,
            character=session.character,
            status="open",
            ephemeral=True,
        )

    def _running(self, session: EphemeralSession) -> bool:
        return any(turn.state == "running" for turn in session.turns.values())

    async def start(
        self,
        owner_id: UUID,
        snapshot: ActiveSnapshot,
        *,
        recall_existing_memories: bool = True,
    ) -> EphemeralStatus:
        async with self._lock:
            self._drop_expired(owner_id)
            existing = self._sessions.get(owner_id)
            if existing is not None and self._running(existing):
                raise ChatConflict("conversation_busy")
            now = self._now()
            session = EphemeralSession(
                id=uuid4(),
                owner_id=owner_id,
                persona_id=snapshot.persona_id,
                persona_name=snapshot.persona_name,
                created_at=now,
                expires_at=now + timedelta(seconds=self.ttl_seconds),
                core_version=snapshot.core_version,
                tone=snapshot.tone,
                system_prompt=snapshot.system_prompt,
                personality_expression=snapshot.personality_expression,
                character_id=snapshot.character_id,
                bundle_version=snapshot.bundle_version,
                character=snapshot.character,
                recall_existing_memories=recall_existing_memories,
            )
            self._sessions[owner_id] = session
            _emit_ephemeral_event(
                EPHEMERAL_SESSION_ENTERED,
                reason=_REASON_USER_REQUESTED,
                count_name="active_count",
                count=1,
            )
            return self._status(session)

    async def status(self, owner_id: UUID) -> EphemeralStatus:
        async with self._lock:
            self._drop_expired(owner_id)
            return self._status(self._sessions.get(owner_id))

    async def has_active(self, owner_id: UUID) -> bool:
        async with self._lock:
            self._drop_expired(owner_id)
            return owner_id in self._sessions

    async def session(self, owner_id: UUID) -> EphemeralSession | None:
        async with self._lock:
            self._drop_expired(owner_id)
            return self._sessions.get(owner_id)

    async def is_ephemeral_conversation(
        self, owner_id: UUID, conversation_id: UUID
    ) -> bool:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            return session is not None and session.id == conversation_id

    async def set_recall(self, owner_id: UUID, recall: bool) -> EphemeralStatus:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            if session is None:
                raise ChatMissing
            session.recall_existing_memories = recall
            return self._status(session)

    async def set_expression(self, owner_id: UUID, expression: dict) -> EphemeralStatus:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            if session is None:
                raise ChatMissing
            session.expression = expression
            return self._status(session)

    async def stop(self, owner_id: UUID) -> EphemeralStatus:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            if session is not None and self._running(session):
                raise ChatConflict("conversation_busy")
            removed = self._sessions.pop(owner_id, None)
            if removed is not None:
                _emit_ephemeral_event(
                    EPHEMERAL_SESSION_EXITED,
                    reason=_REASON_EXPLICIT_DELETE,
                    count_name="active_count",
                    count=0,
                )
            return self._status(None)

    async def cleanup_expired(self) -> int:
        started = time.monotonic()
        async with self._lock:
            now = self._now()
            expired = [
                owner_id
                for owner_id, session in self._sessions.items()
                if session.expires_at <= now
            ]
            purged_count = 0
            try:
                for owner_id in expired:
                    del self._sessions[owner_id]
                    purged_count += 1
                for owner_id in expired:
                    self._notify_expired(owner_id)
            except Exception:
                _emit_ephemeral_event(
                    EPHEMERAL_CLEANUP_FAILED,
                    reason=_REASON_CLEANUP_ERROR,
                    count_name="purged_count",
                    count=purged_count,
                    outcome="failed",
                    level=LogLevel.WARNING,
                    duration_ms=elapsed_ms(started, time.monotonic()),
                )
                raise
            _emit_ephemeral_event(
                EPHEMERAL_CLEANUP_FINISHED,
                reason=_REASON_TTL_EXPIRED,
                count_name="purged_count",
                count=purged_count,
                duration_ms=elapsed_ms(started, time.monotonic()),
            )
            return purged_count

    def _attachment_view(self, attachment: EphemeralAttachment) -> AttachmentView:
        now = self._now()
        expired = attachment.status in ("expired", "deleted") or (
            attachment.expires_at is not None
            and attachment.expires_at <= now
            and attachment.status != "attached"
        )
        return AttachmentView(
            id=attachment.id,
            conversation_id=attachment.conversation_id,
            message_id=attachment.message_id,
            filename=attachment.filename,
            kind=attachment.kind,
            mime=attachment.mime,
            size=attachment.size,
            content_hash=attachment.content_hash,
            consent=attachment.consent,
            persistence=False,
            status=attachment.status,
            expires_at=attachment.expires_at,
            expired=expired,
            created_at=attachment.created_at,
            has_derived=attachment.derived_text is not None,
        )

    def _ephemeral_attachment(
        self, session: EphemeralSession, attachment_id: UUID
    ) -> EphemeralAttachment:
        attachment = session.attachments.get(attachment_id)
        if attachment is None:
            raise ChatMissing
        return attachment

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
        del persistence  # Temporary attachments are never persisted.
        if not consent:
            raise ValueError("consent_required")
        async with self._lock:
            session = self._require(owner_id)
            if session.id != conversation_id:
                raise ChatMissing
            current = now or self._now()
            attachment = EphemeralAttachment(
                id=uuid4(),
                conversation_id=session.id,
                filename=parsed.filename,
                kind=parsed.kind,
                mime=parsed.mime,
                size=parsed.size,
                content_hash=parsed.content_hash,
                consent=True,
                status="uploaded",
                created_at=current,
                expires_at=session.expires_at,
                derived_text=parsed.extracted_text,
                data=data,
            )
            session.attachments[attachment.id] = attachment
            return self._attachment_view(attachment)

    async def list_attachments(
        self, owner_id: UUID, conversation_id: UUID
    ) -> list[AttachmentView]:
        async with self._lock:
            session = self._require(owner_id)
            if session.id != conversation_id:
                raise ChatMissing
            return [
                self._attachment_view(item)
                for item in sorted(
                    session.attachments.values(),
                    key=lambda att: (att.created_at, str(att.id)),
                )
            ]

    async def get_attachment(
        self, owner_id: UUID, attachment_id: UUID
    ) -> AttachmentView:
        async with self._lock:
            session = self._require(owner_id)
            return self._attachment_view(
                self._ephemeral_attachment(session, attachment_id)
            )

    async def attachment_content(
        self, owner_id: UUID, attachment_id: UUID
    ) -> tuple[bytes, AttachmentView]:
        async with self._lock:
            session = self._require(owner_id)
            attachment = self._ephemeral_attachment(session, attachment_id)
            view = self._attachment_view(attachment)
            if attachment.status in ("expired", "deleted") or view.expired:
                raise AttachmentGone
            return attachment.data, view

    async def delete_attachment(
        self, owner_id: UUID, attachment_id: UUID, now: datetime | None = None
    ) -> AttachmentView:
        async with self._lock:
            session = self._require(owner_id)
            attachment = self._ephemeral_attachment(session, attachment_id)
            if attachment.status not in ("expired", "deleted"):
                attachment.status = "deleted"
                attachment.deleted_at = now or self._now()
                attachment.data = b""
                attachment.derived_text = None
            return self._attachment_view(attachment)

    async def attachments_for_turn(
        self, claim: Claim, now: datetime | None = None
    ) -> list[TurnAttachment]:
        async with self._lock:
            assert claim.owner_id is not None
            session = self._require(claim.owner_id)
            current = now or self._now()
            items: list[TurnAttachment] = []
            for attachment_id in session.turn_attachments.get(claim.turn.id, []):
                attachment = session.attachments.get(attachment_id)
                if (
                    attachment is None
                    or attachment.status != "attached"
                    or not attachment.consent
                    or attachment.deleted_at is not None
                    or (
                        attachment.expires_at is not None
                        and attachment.expires_at <= current
                    )
                ):
                    continue
                items.append(
                    TurnAttachment(
                        id=attachment.id,
                        filename=attachment.filename,
                        kind=attachment.kind,
                        mime=attachment.mime,
                        size=attachment.size,
                        consent=attachment.consent,
                        derived_text=attachment.derived_text,
                        image_bytes=(
                            attachment.data if attachment.kind == "image" else None
                        ),
                    )
                )
            return items

    def _require(self, owner_id: UUID) -> EphemeralSession:
        self._drop_expired(owner_id)
        session = self._sessions.get(owner_id)
        if session is None:
            raise ChatMissing
        return session

    async def active(self, owner_id: UUID) -> Conversation:
        async with self._lock:
            return self._conversation(self._require(owner_id))

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        async with self._lock:
            session = self._require(owner_id)
            if session.id != conversation_id:
                raise ChatMissing
            return self._conversation(session)

    def _message_view(self, session: EphemeralSession, message: Message) -> Message:
        update: dict[str, object] = {
            "conversation_id": session.id,
            "state": session.turns[message.turn_id].state,
        }
        attachment_ids = session.turn_attachments.get(message.turn_id)
        if attachment_ids:
            update["attachments"] = tuple(
                self._attachment_view(session.attachments[attachment_id])
                for attachment_id in attachment_ids
                if attachment_id in session.attachments
            )
        return message.model_copy(update=update)

    async def messages(
        self,
        owner_id: UUID,
        after: int,
        limit: int,
        *,
        conversation_id: UUID | None = None,
        query: str | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
        to_before: datetime | None = None,
    ) -> list[Message]:
        async with self._lock:
            session = self._require(owner_id)
            if conversation_id is not None and conversation_id != session.id:
                raise ChatMissing
            items = [
                self._message_view(session, message)
                for message in session.messages
                if message.sequence > after
            ]
            needle = query.lower() if query else None
            if needle is not None:
                items = [item for item in items if needle in item.text.lower()]
            if from_at is not None:
                items = [item for item in items if item.created_at >= from_at]
            if to_at is not None:
                items = [item for item in items if item.created_at <= to_at]
            if to_before is not None:
                items = [item for item in items if item.created_at < to_before]
            return items[:limit]

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        async with self._lock:
            session = self._require(owner_id)
            return [event for event in session.events if event.seq > after][:limit]

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            if session is None:
                return 0
            sequences = [
                event.seq for event in session.events if event.stream_id == turn_id
            ]
            return max(0, min(sequences) - 1) if sequences else 0

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        async with self._lock:
            session = self._require(owner_id)
            counts: dict[TurnState, int] = {}
            for turn in session.turns.values():
                counts[turn.state] = counts.get(turn.state, 0) + 1
            return counts

    def _add_event(
        self,
        session: EphemeralSession,
        turn: Turn,
        event_type: EventType,
        *,
        text: str | None = None,
        payload: dict[str, object] | None = None,
        code: str | None = None,
    ) -> None:
        session.next_event_seq += 1
        session.events.append(
            CHAT_EVENT.validate_python(
                {
                    "event_id": uuid4(),
                    "schema_version": 1,
                    "type": event_type,
                    "occurred_at": self._now(),
                    "trace_id": turn.trace_id,
                    "stream_id": turn.id,
                    "seq": session.next_event_seq,
                    "payload": payload
                    if payload is not None
                    else {"text": text}
                    if event_type in {"chat.delta", "chat.voice"}
                    else {"code": code}
                    if event_type == "chat.failed"
                    else {},
                }
            )
        )
        overflow = len(session.events) - MAX_EPHEMERAL_EVENTS
        if overflow > 0:
            del session.events[:overflow]

    def _add_message(
        self,
        session: EphemeralSession,
        turn: Turn,
        role: ChatRole,
        text: str,
        *,
        parts: tuple[StoredPart, ...] = (),
        attachments: tuple[AttachmentView, ...] = (),
    ) -> Message:
        session.next_message_seq += 1
        message_parts = tuple(
            TextPart(text=part.text) if isinstance(part, TextPart) else part.part
            for part in parts
        )
        message = Message(
            id=uuid4(),
            conversation_id=session.id,
            turn_id=turn.id,
            sequence=session.next_message_seq,
            role=role,
            text=text,
            state=turn.state,
            error_code=None,
            created_at=self._now(),
            version=1,
            parts=message_parts,
            attachments=attachments,
        )
        session.messages.append(message)
        return message

    def _set_turn(
        self,
        session: EphemeralSession,
        turn: Turn,
        state: TurnState,
        *,
        error_code: str | None = None,
    ) -> Turn:
        updated = turn.model_copy(
            update={
                "state": state,
                "version": turn.version + 1,
                "error_code": error_code,
            }
        )
        session.turns[turn.id] = updated
        return updated

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn:
        async with self._lock:
            session = self._require(owner_id)
            prior = session.admitted.get(key)
            if prior is not None:
                if session.inputs[prior] != text:
                    raise ChatConflict
                if set(session.turn_attachments.get(prior, [])) != set(attachment_ids):
                    raise ChatConflict
                return session.turns[prior]
            pending = sum(
                1
                for turn in session.turns.values()
                if turn.state in {"queued", "running"}
            )
            if pending >= MAX_EPHEMERAL_PENDING_TURNS:
                raise ChatCapacity
            unique_ids = list(dict.fromkeys(attachment_ids))
            if len(unique_ids) > DEFAULT_LIMITS.max_per_message:
                raise ChatConflict("attachment_limit")
            now = self._now()
            bound: list[EphemeralAttachment] = []
            for attachment_id in unique_ids:
                attachment = session.attachments.get(attachment_id)
                if (
                    attachment is None
                    or attachment.status != "uploaded"
                    or attachment.message_id is not None
                    or not attachment.consent
                    or attachment.deleted_at is not None
                    or (
                        attachment.expires_at is not None
                        and attachment.expires_at <= now
                    )
                ):
                    raise ChatConflict("attachment_unavailable")
                bound.append(attachment)
            turn = Turn(
                id=uuid4(),
                conversation_id=session.id,
                state="queued",
                trace_id=trace_id,
                version=1,
            )
            session.turns[turn.id] = turn
            session.inputs[turn.id] = text
            session.admitted[key] = turn.id
            message = self._add_message(session, turn, "user", text)
            for attachment in bound:
                attachment.message_id = message.id
                attachment.status = "attached"
                attachment.expires_at = session.expires_at
            if bound:
                views = tuple(self._attachment_view(item) for item in bound)
                session.messages[-1] = message.model_copy(update={"attachments": views})
                session.turn_attachments[turn.id] = [item.id for item in bound]
            session.input_sequences[turn.id] = message.sequence
            session.queue.append(turn.id)
            self._add_event(session, turn, "chat.queued")
            session.version += 1
            self._touch(session)
            return turn

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        async with self._lock:
            session = self._require(owner_id)
            turn = session.turns.get(turn_id)
            if turn is None:
                raise ChatMissing
            if turn.state == "queued":
                updated = self._set_turn(session, turn, "cancelled")
                if turn_id in session.queue:
                    session.queue.remove(turn_id)
                self._add_event(session, updated, "chat.cancelled")
                return updated
            if turn.state == "running" and not session.cancel_requested:
                session.cancel_requested = True
                updated = turn.model_copy(update={"version": turn.version + 1})
                session.turns[turn.id] = updated
                return updated
            return turn

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        async with self._lock:
            self._drop_expired(owner_id)
            session = self._sessions.get(owner_id)
            if session is None:
                return None
            now = self._now()
            running = next(
                (turn for turn in session.turns.values() if turn.state == "running"),
                None,
            )
            if running is not None:
                if session.lease_until is not None and session.lease_until > now:
                    return None
                failed = self._set_turn(
                    session, running, "failed", error_code="worker_interrupted"
                )
                self._add_event(
                    session, failed, "chat.failed", code="worker_interrupted"
                )
                session.lease_owner = None
                session.lease_until = None
                return None
            queued_id = next(
                (
                    turn_id
                    for turn_id in session.queue
                    if session.turns[turn_id].state == "queued"
                ),
                None,
            )
            if queued_id is None:
                return None
            turn = session.turns[queued_id]
            session.queue.remove(queued_id)
            session.lease_owner = worker_id
            session.lease_until = now + timedelta(seconds=8)
            session.cancel_requested = False
            updated = self._set_turn(session, turn, "running")
            self._add_event(session, updated, "chat.started")
            self._touch(session)
            idempotency_key = next(
                (
                    key
                    for key, turn_id in session.admitted.items()
                    if turn_id == updated.id
                ),
                None,
            )
            return Claim(
                turn=updated,
                request_id=uuid4(),
                worker_id=worker_id,
                input_sequence=session.input_sequences[turn.id],
                core_version=session.core_version,
                tone=session.tone,
                system_prompt=session.system_prompt,
                persona_id=session.persona_id,
                character_id=session.character_id,
                personality_expression=session.personality_expression,
                owner_id=owner_id,
                ephemeral=True,
                temporary=True,
                recall_existing_memories=session.recall_existing_memories,
                idempotency_key=idempotency_key,
                character_name=(
                    session.character.get("name")
                    if isinstance(session.character, dict)
                    and isinstance(session.character.get("name"), str)
                    else None
                ),
                bundle_version=session.bundle_version,
            )

    def _lease(self, session: EphemeralSession, claim: Claim) -> bool:
        if (
            session.lease_owner != claim.worker_id
            or session.lease_until is None
            or session.lease_until <= self._now()
            or session.turns.get(claim.turn.id) is None
            or session.turns[claim.turn.id].state != "running"
        ):
            raise ChatUnavailable
        return session.cancel_requested

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        async with self._lock:
            assert claim.owner_id is not None
            session = self._require(claim.owner_id)
            succeeded = {
                turn_id
                for turn_id, turn in session.turns.items()
                if turn.state == "succeeded"
            }
            selected = [
                message
                for message in session.messages
                if message.turn_id == claim.turn.id
                or (
                    message.turn_id in succeeded
                    and session.input_sequences[message.turn_id] < claim.input_sequence
                )
            ]
            return [(message.role, message.text) for message in selected[-20:]]

    async def renew_lease(self, claim: Claim) -> bool:
        async with self._lock:
            assert claim.owner_id is not None
            session = self._require(claim.owner_id)
            cancelled = self._lease(session, claim)
            session.lease_until = self._now() + timedelta(seconds=8)
            self._touch(session)
            return cancelled

    async def _delta(self, claim: Claim, event_type: EventType, text: str) -> bool:
        async with self._lock:
            assert claim.owner_id is not None
            session = self._require(claim.owner_id)
            if self._lease(session, claim):
                return False
            self._add_event(session, claim.turn, event_type, text=text)
            self._touch(session)
            return True

    async def delta(self, claim: Claim, text: str) -> bool:
        return await self._delta(claim, "chat.delta", text)

    async def voice(self, claim: Claim, text: str) -> bool:
        return await self._delta(claim, "chat.voice", text)

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[StoredPart, ...] = (),
    ) -> None:
        async with self._lock:
            assert claim.owner_id is not None
            session = self._require(claim.owner_id)
            cancelled = self._lease(session, claim)
            if cancelled and event_type == "chat.completed":
                event_type, reply, parts = "chat.cancelled", None, ()
            turn = session.turns[claim.turn.id]
            if reply is not None:
                stored = parts or (TextPart(text=reply),)
                self._add_message(session, turn, "assistant", reply, parts=stored)
                for item in stored:
                    if isinstance(item, WidgetRecord):
                        self._add_event(
                            session,
                            turn,
                            "chat.part",
                            payload={"part": item.part.model_dump(mode="json")},
                        )
            state = {
                "chat.completed": "succeeded",
                "chat.failed": "failed",
                "chat.cancelled": "cancelled",
            }[event_type]
            updated = self._set_turn(session, turn, state, error_code=code)
            session.lease_owner = None
            session.lease_until = None
            session.cancel_requested = False
            self._add_event(session, updated, event_type, code=code)
            session.version += 1
            self._touch(session)
