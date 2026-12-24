"""Routes conversation reads/writes to the temporary in-memory store while temporary mode is active."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pda_persistence.chat import (
    ChatConflict,
    ChatEvent,
    ChatRole,
    CleanupResult,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnState,
)
from pda_persistence.ephemeral import EphemeralConversationStore, EphemeralStatus
from pda_persistence.parts import StoredPart
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.settings import ChatCipher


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
    ) -> None:
        super().__init__(session_factory, cipher)
        self.ephemeral = ephemeral

    async def ephemeral_status(self, owner_id: UUID) -> EphemeralStatus:
        return await self.ephemeral.status(owner_id)

    async def ephemeral_start(
        self, owner_id: UUID, *, recall_existing_memories: bool = True
    ) -> EphemeralStatus:
        # Switch only after the durable active conversation has no pending work.
        if await self.active_pending_jobs(owner_id) > 0:
            raise ChatConflict("conversation_busy")
        snapshot = await self.active_snapshot(owner_id)
        return await self.ephemeral.start(
            owner_id,
            snapshot,
            recall_existing_memories=recall_existing_memories,
        )

    async def ephemeral_recall(self, owner_id: UUID, recall: bool) -> EphemeralStatus:
        return await self.ephemeral.set_recall(owner_id, recall)

    async def ephemeral_stop(self, owner_id: UUID) -> EphemeralStatus:
        return await self.ephemeral.stop(owner_id)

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
                )
        elif not all_conversations and await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.messages(
                owner_id, after, limit, query=query, from_at=from_at, to_at=to_at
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
        )

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.events(owner_id, after, limit)
        return await super().events(owner_id, after, limit)

    async def submit(
        self, owner_id: UUID, key: UUID, text: str, trace_id: UUID
    ) -> Turn:
        if await self.ephemeral.has_active(owner_id):
            return await self.ephemeral.submit(owner_id, key, text, trace_id)
        return await super().submit(owner_id, key, text, trace_id)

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
        result = await super().cleanup_expired(owner_id, now)
        await self.ephemeral.cleanup_expired()
        return result
