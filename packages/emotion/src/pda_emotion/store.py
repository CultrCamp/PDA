from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from pda_emotion.engine import (
    DEFAULT_EXPRESSION_INTENSITY,
    apply_emotion,
    build_snapshot,
    clamp_expression_intensity,
    default_stored,
)
from pda_emotion.model import (
    ApplyOutcome,
    EmotionEventRecord,
    EmotionLimits,
    EmotionProposal,
    EmotionSnapshot,
    EmotionSource,
    StoredEmotion,
)


class EmotionStore(Protocol):
    async def apply(
        self,
        persona_id: UUID,
        event_id: UUID,
        proposal: EmotionProposal,
        *,
        source: EmotionSource,
        context_ref: UUID | None,
        temporary: bool,
        limits: EmotionLimits,
        instance_id: UUID,
        now: datetime,
        trace_id: UUID | None = None,
    ) -> ApplyOutcome: ...

    async def snapshot(self, persona_id: UUID) -> EmotionSnapshot: ...

    async def snapshot_for_owner(self, owner_id: UUID) -> EmotionSnapshot: ...

    async def history(
        self, persona_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]: ...

    async def history_for_owner(
        self, owner_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]: ...

    async def get_expression_intensity(self, owner_id: UUID) -> float: ...

    async def set_expression_intensity(self, owner_id: UUID, value: float) -> float: ...


class InMemoryEmotionStore:
    """Process-local store used by unit tests and the loopback preview."""

    def __init__(
        self,
        *,
        limits: EmotionLimits | None = None,
        clock: Callable[[], datetime] | None = None,
        persona_id: UUID | None = None,
        expression_intensity: float = DEFAULT_EXPRESSION_INTENSITY,
    ) -> None:
        self.limits = limits or EmotionLimits()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._states: dict[UUID, StoredEmotion] = {}
        self._events: dict[UUID, list[EmotionEventRecord]] = {}
        self._event_ids: set[UUID] = set()
        self._owner_instances: dict[UUID, UUID] = {}
        self._owner_epochs: dict[UUID, int] = {}
        self._owner_lease_until: dict[UUID, datetime] = {}
        self._personas: dict[UUID, UUID] = {}
        self._default_persona = persona_id
        self._intensity: dict[UUID, float] = {}
        self._default_intensity = expression_intensity
        self._lock = asyncio.Lock()

    def set_persona(self, owner_id: UUID, persona_id: UUID) -> None:
        self._personas[owner_id] = persona_id

    def _persona_for(self, owner_id: UUID) -> UUID:
        mapped = self._personas.get(owner_id)
        if mapped is not None:
            return mapped
        if self._default_persona is not None:
            self._personas[owner_id] = self._default_persona
            return self._default_persona
        generated = uuid5(NAMESPACE_URL, f"pda:emotion-persona:{owner_id}")
        self._personas[owner_id] = generated
        return generated

    def _stored(self, persona_id: UUID, now: datetime) -> StoredEmotion:
        stored = self._states.get(persona_id)
        if stored is None:
            stored = default_stored(now)
            self._states[persona_id] = stored
        return stored

    async def apply(
        self,
        persona_id: UUID,
        event_id: UUID,
        proposal: EmotionProposal,
        *,
        source: EmotionSource,
        context_ref: UUID | None,
        temporary: bool,
        limits: EmotionLimits,
        instance_id: UUID,
        now: datetime,
        trace_id: UUID | None = None,
    ) -> ApplyOutcome:
        del trace_id  # process-local store publishes no durable owner events
        async with self._lock:
            stored = self._stored(persona_id, now)
            if temporary:
                transition = apply_emotion(stored, proposal, now=now, limits=limits)
                return ApplyOutcome(
                    applied=False,
                    reason="temporary",
                    snapshot=build_snapshot(
                        persona_id, transition.stored, limits, now=now
                    ),
                )

            current_instance = self._owner_instances.get(persona_id)
            lease_until = self._owner_lease_until.get(persona_id)
            epoch = self._owner_epochs.get(persona_id, 0)
            lease_expired = lease_until is None or now >= lease_until
            if (
                current_instance is not None
                and current_instance != instance_id
                and not lease_expired
            ):
                return ApplyOutcome(
                    applied=False,
                    reason="not_owner",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )
            if current_instance != instance_id:
                epoch += 1
            self._owner_instances[persona_id] = instance_id
            self._owner_epochs[persona_id] = epoch
            self._owner_lease_until[persona_id] = now + timedelta(
                seconds=limits.owner_lease_seconds
            )

            if event_id in self._event_ids:
                return ApplyOutcome(
                    applied=False,
                    reason="duplicate",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )

            transition = apply_emotion(stored, proposal, now=now, limits=limits)
            self._states[persona_id] = transition.stored
            self._event_ids.add(event_id)
            record = EmotionEventRecord(
                event_id=event_id,
                persona_id=persona_id,
                source=source,
                context_ref=context_ref,
                validated_delta=transition.validated_delta,
                expression=transition.hint,
                reason=proposal.reason,
                occurred_at=now,
                owner_epoch=epoch,
            )
            self._events.setdefault(persona_id, []).append(record)
            return ApplyOutcome(
                applied=True,
                reason="applied",
                snapshot=build_snapshot(persona_id, transition.stored, limits, now=now),
            )

    async def snapshot(self, persona_id: UUID) -> EmotionSnapshot:
        now = self._clock()
        stored = self._stored(persona_id, now)
        return build_snapshot(persona_id, stored, self.limits, now=now)

    async def snapshot_for_owner(self, owner_id: UUID) -> EmotionSnapshot:
        return await self.snapshot(self._persona_for(owner_id))

    async def history(
        self, persona_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        items = self._events.get(persona_id, [])
        return list(reversed(items[-max(1, limit) :]))

    async def history_for_owner(
        self, owner_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        return await self.history(self._persona_for(owner_id), limit)

    async def get_expression_intensity(self, owner_id: UUID) -> float:
        return self._intensity.get(owner_id, self._default_intensity)

    async def set_expression_intensity(self, owner_id: UUID, value: float) -> float:
        clamped = clamp_expression_intensity(value)
        self._intensity[owner_id] = clamped
        return clamped
