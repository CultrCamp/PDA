"""Routes conversation reads/writes to the temporary in-memory store while temporary mode is active."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pda_attachments import ParsedAttachment
from pda_file_storage import FileStorageProvider
from pda_logging import LogLevel, get_logger
from pda_logging.redaction import classify_exception
from pda_logging.timing import MonotonicTimer
from pda_persistence.chat import (
    AttachmentView,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRole,
    CleanupResult,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnAttachment,
    TurnState,
)
from pda_persistence.ephemeral import EphemeralConversationStore, EphemeralStatus
from pda_persistence.parts import StoredPart
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.realtime import (
    OwnerEvent,
    TransientOwnerEventHub,
    transient_conversation_changed,
)
from pda_persistence.settings import ChatCipher

_RETENTION_LOGGER = get_logger("retention")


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


def _routing_deletion_scope(
    result: CleanupResult | None,
    ephemeral_deleted: int,
) -> dict[str, int]:
    if result is None:
        return {
            "messages": 0,
            "conversations": 0,
            "outbox_events": 0,
            "attachments": 0,
            "ephemeral_conversations": max(0, int(ephemeral_deleted)),
        }
    return {
        "messages": max(0, int(result.messages_expired)),
        "conversations": max(0, int(result.conversations_archived)),
        "outbox_events": max(0, int(result.outbox_events_pruned)),
        "attachments": max(0, int(result.attachments_expired)),
        "ephemeral_conversations": max(0, int(ephemeral_deleted)),
    }


class RoutingChat(PostgresChat):
    """PostgresChat with temporary conversation routing (ADR-011).

    The durable active conversation stays untouched while temporary mode is on;
    temporary conversations are never inserted into durable tables.
    """

    def __init__(
        self,
        session_factory,
        cipher: ChatCipher,
        ephemeral: EphemeralConversationStore,
        file_storage: FileStorageProvider | None = None,
    ) -> None:
        super().__init__(session_factory, cipher, file_storage=file_storage)
        self.ephemeral = ephemeral
        self.transient_events = TransientOwnerEventHub()
        self.ephemeral.add_expire_listener(self._on_ephemeral_expired)

    def _on_ephemeral_expired(self, owner_id: UUID) -> None:
        self.transient_events.publish(
            owner_id,
            transient_conversation_changed(
                owner_id,
                conversation_id=None,
                active=False,
                ephemeral=False,
                event_seq=0,
            ),
        )

    async def ephemeral_status(self, owner_id: UUID) -> EphemeralStatus:
        return await self.ephemeral.status(owner_id)

    async def ephemeral_start(
        self,
        owner_id: UUID,
        *,
        recall_existing_memories: bool = True,
        trace_id: UUID | None = None,
    ) -> EphemeralStatus:
        # Switch only after the durable active conversation has no pending work.
        if await self.active_pending_jobs(owner_id) > 0:
            raise ChatConflict("conversation_busy")
        snapshot = await self.active_snapshot(owner_id)
        status = await self.ephemeral.start(
            owner_id,
            snapshot,
            recall_existing_memories=recall_existing_memories,
        )
        self.transient_events.publish(
            owner_id,
            transient_conversation_changed(
                owner_id,
                conversation_id=status.conversation_id,
                active=True,
                ephemeral=True,
                event_seq=0,
                trace_id=trace_id,
            ),
        )
        return status

    async def ephemeral_recall(self, owner_id: UUID, recall: bool) -> EphemeralStatus:
        return await self.ephemeral.set_recall(owner_id, recall)

    async def ephemeral_stop(
        self, owner_id: UUID, *, trace_id: UUID | None = None
    ) -> EphemeralStatus:
        before = await self.ephemeral.status(owner_id)
        status = await self.ephemeral.stop(owner_id)
        if before.active:
            self.transient_events.publish(
                owner_id,
                transient_conversation_changed(
                    owner_id,
                    conversation_id=None,
                    active=False,
                    ephemeral=False,
                    event_seq=0,
                    trace_id=trace_id,
                ),
            )
        return status

    async def owner_events(
        self, owner_id: UUID, after: int, limit: int
    ) -> list[OwnerEvent]:
        if self._sessions is None:
            return []
        return await super().owner_events(owner_id, after, limit)

    async def ephemeral_expression(self, claim: Claim, expression: dict) -> None:
        if claim.ephemeral and claim.owner_id is not None:
            await self.ephemeral.set_expression(claim.owner_id, expression)

    async def active(self, owner_id: UUID) -> Conversation:
        session = await self.ephemeral.session(owner_id)
        if session is not None:
            return await self.ephemeral.conversation(owner_id, session.id)
        return await super().active(owner_id)

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        if await self.ephemeral.is_ephemeral_conversation(owner_id, conversation_id):
            return await self.ephemeral.conversation(owner_id, conversation_id)
        return await super().conversation(owner_id, conversation_id)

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
        if conversation_id is not None:
            if await self.ephemeral.is_ephemeral_conversation(
                owner_id, conversation_id
            ):
                return await self.ephemeral.messages(
                    owner_id,
                    after,
                    limit,
                    conversation_id=conversation_id,
                    query=query,
                    from_at=from_at,
                    to_at=to_at,
                    to_before=to_before,
                )
        elif not all_conversations and await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.messages(
                owner_id,
                after,
                limit,
                query=query,
                from_at=from_at,
                to_at=to_at,
                to_before=to_before,
            )
        return await super().messages(
            owner_id,
            after,
            limit,
            conversation_id=conversation_id,
            all_conversations=all_conversations,
            query=query,
            from_at=from_at,
            to_at=to_at,
            to_before=to_before,
        )

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.events(owner_id, after, limit)
        return await super().events(owner_id, after, limit)

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.turn_start_cursor(owner_id, turn_id)
        return await super().turn_start_cursor(owner_id, turn_id)

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.submit(
                owner_id, key, text, trace_id, attachment_ids=attachment_ids
            )
        return await super().submit(
            owner_id, key, text, trace_id, attachment_ids=attachment_ids
        )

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
        if await self.ephemeral.is_ephemeral_conversation(owner_id, conversation_id):
            return await self.ephemeral.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=consent,
                persistence=persistence,
                now=now,
            )
        return await super().create_attachment(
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
        if await self.ephemeral.is_ephemeral_conversation(owner_id, conversation_id):
            return await self.ephemeral.list_attachments(owner_id, conversation_id)
        return await super().list_attachments(owner_id, conversation_id)

    async def get_attachment(
        self, owner_id: UUID, attachment_id: UUID
    ) -> AttachmentView:
        if await self.ephemeral.has_active(owner_id):
            try:
                return await self.ephemeral.get_attachment(owner_id, attachment_id)
            except ChatMissing:
                pass
        return await super().get_attachment(owner_id, attachment_id)

    async def attachment_content(
        self, owner_id: UUID, attachment_id: UUID
    ) -> tuple[bytes, AttachmentView]:
        if await self.ephemeral.has_active(owner_id):
            try:
                return await self.ephemeral.attachment_content(owner_id, attachment_id)
            except ChatMissing:
                pass
        return await super().attachment_content(owner_id, attachment_id)

    async def delete_attachment(
        self, owner_id: UUID, attachment_id: UUID, now: datetime | None = None
    ) -> AttachmentView:
        if await self.ephemeral.has_active(owner_id):
            try:
                return await self.ephemeral.delete_attachment(
                    owner_id, attachment_id, now
                )
            except ChatMissing:
                pass
        return await super().delete_attachment(owner_id, attachment_id, now)

    async def attachments_for_turn(
        self, claim: Claim, now: datetime | None = None
    ) -> list[TurnAttachment]:
        if claim.ephemeral:
            return await self.ephemeral.attachments_for_turn(claim, now)
        return await super().attachments_for_turn(claim, now)

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.cancel(owner_id, turn_id)
        return await super().cancel(owner_id, turn_id)

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.job_counts(owner_id)
        return await super().job_counts(owner_id)

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.claim(owner_id, worker_id)
        return await super().claim(owner_id, worker_id)

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        if claim.ephemeral:
            return await self.ephemeral.context(claim)
        return await super().context(claim)

    async def delta(self, claim: Claim, text: str) -> bool:
        if claim.ephemeral:
            return await self.ephemeral.delta(claim, text)
        return await super().delta(claim, text)

    async def voice(self, claim: Claim, text: str) -> bool:
        if claim.ephemeral:
            return await self.ephemeral.voice(claim, text)
        return await super().voice(claim, text)

    async def renew_lease(self, claim: Claim) -> bool:
        if claim.ephemeral:
            return await self.ephemeral.renew_lease(claim)
        return await super().renew_lease(claim)

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[StoredPart, ...] = (),
    ) -> None:
        if claim.ephemeral:
            await self.ephemeral.finish(
                claim, event_type, reply=reply, code=code, parts=parts
            )
            return
        await super().finish(claim, event_type, reply=reply, code=code, parts=parts)

    async def cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        """Emit safe retention cleanup telemetry for durable and temporary stores.

        If durable cleanup succeeds but temporary-store cleanup fails, the
        event records ``outcome="partial"`` rather than ``"ok"``. Events never
        include deleted content, paths or record/conversation identifiers and
        never claim external provider or immediate all-backup deletion
        (``external_deletion_guaranteed`` is always ``False``).
        """
        timer = MonotonicTimer()
        result: CleanupResult | None = None
        ephemeral_deleted = 0
        durable_completed = False
        try:
            result = await super().cleanup_expired(owner_id, now)
            durable_completed = True
            ephemeral_deleted = await self.ephemeral.cleanup_expired()
        except Exception as error:
            _, reason = classify_exception(error)
            scope = _routing_deletion_scope(result, ephemeral_deleted)
            _emit_retention_cleanup(
                stage="routing_ttl",
                event="retention.cleanup.failed",
                outcome="partial" if durable_completed else "failed",
                reason=reason,
                duration_ms=timer.stop(),
                processed_count=sum(scope.values()),
                deleted_count=(
                    scope["messages"]
                    + scope["outbox_events"]
                    + scope["attachments"]
                    + scope["ephemeral_conversations"]
                ),
                deletion_scope=scope,
            )
            raise
        assert result is not None
        scope = _routing_deletion_scope(result, ephemeral_deleted)
        _emit_retention_cleanup(
            stage="routing_ttl",
            event="retention.cleanup.finished",
            outcome="ok",
            reason="completed",
            duration_ms=timer.stop(),
            processed_count=sum(scope.values()),
            deleted_count=(
                scope["messages"]
                + scope["outbox_events"]
                + scope["attachments"]
                + scope["ephemeral_conversations"]
            ),
            deletion_scope=scope,
        )
        return result
