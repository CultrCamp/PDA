from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from pda_attachments import AttachmentKind
from pda_persistence.parts import MessagePart, WidgetPart

type TurnState = Literal["queued", "running", "succeeded", "failed", "cancelled"]
type AttachmentStatus = Literal["uploaded", "attached", "expired", "deleted"]


class AttachmentGone(Exception):
    """The attachment original was expired or deleted and is no longer available."""


class AttachmentStorageUnavailable(Exception):
    """The attachment file storage provider is unavailable or unconfigured."""


class AttachmentView(BaseModel):
    """Public attachment metadata; never contains original bytes or derived text."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    conversation_id: UUID | None = None
    message_id: UUID | None = None
    filename: str | None = None
    kind: AttachmentKind
    mime: str
    size: int
    content_hash: str
    consent: bool
    persistence: bool
    status: AttachmentStatus
    expires_at: datetime | None = None
    expired: bool = False
    created_at: datetime
    has_derived: bool = False


@dataclass(frozen=True, slots=True)
class TurnAttachment:
    """Decrypted attachment data for one chat turn (worker-internal)."""

    id: UUID
    filename: str | None
    kind: AttachmentKind
    mime: str
    size: int
    consent: bool
    derived_text: str | None = None
    image_bytes: bytes | None = None


type ChatRole = Literal["user", "assistant"]
type WorkerStatus = Literal["ready", "blocked"]
type WorkerReadiness = Literal["ready", "blocked", "stale", "missing"]
type EventType = Literal[
    "chat.queued",
    "chat.started",
    "chat.delta",
    "chat.voice",
    "chat.part",
    "chat.completed",
    "chat.failed",
    "chat.cancelled",
]


type ConversationStatus = Literal["open", "archived"]


class Conversation(BaseModel):
    id: UUID
    persona_id: UUID
    persona_name: str
    created_at: datetime
    version: int
    active: bool = True
    last_activity: datetime | None = None
    message_count: int = 0
    preview: str | None = None
    character_id: UUID | None = None
    bundle_version: int | None = None
    character: dict | None = None
    status: ConversationStatus = "open"
    archived_at: datetime | None = None
    ephemeral: bool = False


class Message(BaseModel):
    id: UUID
    conversation_id: UUID | None = None
    turn_id: UUID
    sequence: int
    role: ChatRole
    text: str
    state: TurnState
    error_code: str | None
    created_at: datetime
    version: int
    expires_at: datetime | None = None
    expired: bool = False
    parts: tuple[MessagePart, ...] = ()
    attachments: tuple[AttachmentView, ...] = ()


class Turn(BaseModel):
    id: UUID
    conversation_id: UUID
    state: TurnState
    trace_id: UUID
    version: int
    character_generation_id: UUID | None = None
    created_at: datetime | None = None


class ActiveSnapshot(BaseModel):
    """Persona/character snapshot copied into a temporary conversation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    persona_id: UUID
    persona_name: str
    core_version: int = 1
    tone: str = "concise and kind"
    system_prompt: str = ""
    personality_expression: str = ""
    character_id: UUID | None = None
    bundle_version: int | None = None
    character: dict | None = None


class CleanupResult(BaseModel):
    messages_expired: int = 0
    conversations_archived: int = 0
    outbox_events_pruned: int = 0
    attachments_expired: int = 0


class WorkerHealth(BaseModel):
    status: WorkerStatus | None
    heartbeat_age_seconds: float | None

    @property
    def readiness_state(self) -> WorkerReadiness:
        if self.status is None:
            return "missing"
        age = self.heartbeat_age_seconds
        if age is None or not (0 <= age < 15):
            return "stale"
        if self.status == "blocked":
            return "blocked"
        return "ready"

    @property
    def ready(self) -> bool:
        return self.readiness_state == "ready"


class LifecyclePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeltaPayload(LifecyclePayload):
    text: str


class FailurePayload(LifecyclePayload):
    code: str


class PartPayload(LifecyclePayload):
    part: WidgetPart


class ChatEventFields(BaseModel):
    event_id: UUID
    schema_version: Literal[1]
    occurred_at: datetime
    trace_id: UUID
    stream_id: UUID
    seq: int


class ChatLifecycle(ChatEventFields):
    type: Literal["chat.queued", "chat.started", "chat.completed", "chat.cancelled"]
    payload: LifecyclePayload


class ChatDelta(ChatEventFields):
    type: Literal["chat.delta"]
    payload: DeltaPayload


class ChatVoice(ChatEventFields):
    type: Literal["chat.voice"]
    payload: DeltaPayload


class ChatPart(ChatEventFields):
    type: Literal["chat.part"]
    payload: PartPayload


class ChatFailure(ChatEventFields):
    type: Literal["chat.failed"]
    payload: FailurePayload


type ChatEvent = Annotated[
    ChatLifecycle | ChatDelta | ChatVoice | ChatPart | ChatFailure,
    Field(discriminator="type"),
]

CHAT_EVENT = TypeAdapter(ChatEvent)


class ChatMissing(Exception):
    """The owner or requested resource does not exist."""


class ChatConflict(Exception):
    """A mutation conflicts with a previous admission."""


class ChatCapacity(Exception):
    """The conversation queue is full."""


class ChatUnavailable(Exception):
    """Required storage is unavailable."""


class ChatRepository(Protocol):
    async def active(self, owner_id: UUID) -> Conversation: ...

    async def conversations(
        self, owner_id: UUID, limit: int, *, after: int = 0
    ) -> list[Conversation]: ...

    async def conversation(
        self, owner_id: UUID, conversation_id: UUID
    ) -> Conversation: ...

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
    ) -> list[Message]: ...

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn: ...

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn: ...

    async def events(
        self, owner_id: UUID, after: int, limit: int
    ) -> list[ChatEvent]: ...

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        """Return an exclusive cursor for the turn's first event.

        The cursor is ``max(0, min(seq) - 1)`` for the turn's events, or ``0``
        when the turn has no events. It can be passed directly to
        ``events(after=cursor)`` without skipping the turn's first remaining
        event.
        """
        ...


class ChatDiagnostics(Protocol):
    async def worker_health(self) -> WorkerHealth: ...

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]: ...
