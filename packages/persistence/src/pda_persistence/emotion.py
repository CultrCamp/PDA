from __future__ import annotations

import json
import math
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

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
    ExpressionHint,
    RelationshipWindow,
    StoredEmotion,
)
from pda_persistence.db import session_scope
from pda_persistence.realtime import append_owner_event
from pda_persistence.schema import (
    conversation,
    emotion_engine_owner,
    emotion_event,
    emotion_state,
    persona,
    relationship_state,
    settings,
)

_OWNER_SCOPE = "owner"
_EXPRESSION_KEY = "expression_intensity"


class EmotionUnavailable(Exception):
    """Emotion persistence is unavailable."""


class PostgresEmotionStore:
    def __init__(
        self,
        session_factory,
        *,
        limits: EmotionLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_factory
        self.limits = limits or EmotionLimits()
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise EmotionUnavailable from None

    async def _persona_for_owner(self, session: AsyncSession, owner_id: UUID) -> UUID:
        persona_id = await session.scalar(
            select(conversation.c.persona_id)
            .where(conversation.c.owner_id == owner_id, conversation.c.active.is_(True))
            .limit(1)
        )
        if persona_id is None:
            persona_id = await session.scalar(
                select(persona.c.id).where(persona.c.owner_id == owner_id).limit(1)
            )
        if persona_id is None:
            raise EmotionUnavailable
        return persona_id

    def _decode_hint(self, raw: object) -> ExpressionHint | None:
        if raw is None:
            return None
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(parsed, dict):
            return None
        return ExpressionHint.model_validate(parsed)

    def _stored_from_row(self, row, now: datetime) -> StoredEmotion:
        if row is None:
            return default_stored(now)
        return StoredEmotion(
            emotion=_emotion_from_row(row),
            relationship=_relationship_from_row(row),
            hint=self._decode_hint(row["expression_hint"]),
            window=RelationshipWindow(
                started_at=row["window_started_at"],
                affection_delta=float(row["window_affection_delta"] or 0.0),
                familiarity_delta=float(row["window_familiarity_delta"] or 0.0),
            ),
            version=max(int(row["emotion_version"]), int(row["relationship_version"])),
            updated_at=row["last_event_at"],
        )

    async def _load(
        self, session: AsyncSession, persona_id: UUID, now: datetime
    ) -> StoredEmotion:
        row = (
            (
                await session.execute(
                    select(
                        emotion_state.c.valence,
                        emotion_state.c.arousal,
                        emotion_state.c.dominance,
                        emotion_state.c.energy,
                        emotion_state.c.expression_hint,
                        emotion_state.c.last_event_at,
                        emotion_state.c.version.label("emotion_version"),
                        relationship_state.c.affection,
                        relationship_state.c.familiarity,
                        relationship_state.c.window_started_at,
                        relationship_state.c.window_affection_delta,
                        relationship_state.c.window_familiarity_delta,
                        relationship_state.c.version.label("relationship_version"),
                    )
                    .join(
                        relationship_state,
                        relationship_state.c.persona_id == emotion_state.c.persona_id,
                    )
                    .where(emotion_state.c.persona_id == persona_id)
                )
            )
            .mappings()
            .first()
        )
        return self._stored_from_row(row, now)

    async def snapshot(self, persona_id: UUID) -> EmotionSnapshot:
        now = self._clock()
        async with self._connection() as session:
            stored = await self._load(session, persona_id, now)
        return build_snapshot(persona_id, stored, self.limits, now=now)

    async def snapshot_for_owner(self, owner_id: UUID) -> EmotionSnapshot:
        now = self._clock()
        async with self._connection() as session:
            persona_id = await self._persona_for_owner(session, owner_id)
            stored = await self._load(session, persona_id, now)
        return build_snapshot(persona_id, stored, self.limits, now=now)

    async def history(
        self, persona_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        bounded = max(1, min(limit, 200))
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            emotion_event.c.event_id,
                            emotion_event.c.persona_id,
                            emotion_event.c.source,
                            emotion_event.c.context_ref,
                            emotion_event.c.validated_delta,
                            emotion_event.c.expression,
                            emotion_event.c.reason,
                            emotion_event.c.occurred_at,
                            emotion_event.c.owner_epoch,
                        )
                        .where(emotion_event.c.persona_id == persona_id)
                        .order_by(
                            emotion_event.c.occurred_at.desc(),
                            emotion_event.c.event_id.desc(),
                        )
                        .limit(bounded)
                    )
                )
                .mappings()
                .all()
            )
        return [self._event_from_row(row) for row in rows]

    async def history_for_owner(
        self, owner_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        async with self._connection() as session:
            persona_id = await self._persona_for_owner(session, owner_id)
        return await self.history(persona_id, limit)

    def _event_from_row(self, row) -> EmotionEventRecord:
        raw_delta = row["validated_delta"]
        delta = json.loads(raw_delta) if isinstance(raw_delta, str) else raw_delta
        expression = self._decode_hint(row["expression"])
        return EmotionEventRecord(
            event_id=row["event_id"],
            persona_id=row["persona_id"],
            source=row["source"],
            context_ref=row["context_ref"],
            validated_delta={str(k): float(v) for k, v in (delta or {}).items()},
            expression=expression,
            reason=row["reason"],
            occurred_at=row["occurred_at"],
            owner_epoch=row["owner_epoch"],
        )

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
        async with self._connection() as session, session.begin():
            if temporary:
                stored = await self._load(session, persona_id, now)
                transition = apply_emotion(stored, proposal, now=now, limits=limits)
                return ApplyOutcome(
                    applied=False,
                    reason="temporary",
                    snapshot=build_snapshot(
                        persona_id, transition.stored, limits, now=now
                    ),
                )

            await session.execute(
                insert(emotion_state)
                .values(persona_id=persona_id, last_event_at=now)
                .on_conflict_do_nothing(index_elements=["persona_id"])
            )
            await session.execute(
                insert(relationship_state)
                .values(
                    persona_id=persona_id,
                    window_started_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["persona_id"])
            )

            owner = (
                (
                    await session.execute(
                        select(
                            emotion_engine_owner.c.instance_id,
                            emotion_engine_owner.c.owner_epoch,
                            emotion_engine_owner.c.lease_until,
                        )
                        .where(emotion_engine_owner.c.singleton.is_(True))
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if owner is None:
                epoch = 1
                await session.execute(
                    emotion_engine_owner.insert().values(
                        singleton=True,
                        instance_id=instance_id,
                        owner_epoch=epoch,
                        lease_until=now + timedelta(seconds=limits.owner_lease_seconds),
                        updated_at=now,
                    )
                )
            elif owner["instance_id"] != instance_id and owner["lease_until"] > now:
                stored = await self._load(session, persona_id, now)
                return ApplyOutcome(
                    applied=False,
                    reason="not_owner",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )
            else:
                epoch = int(owner["owner_epoch"])
                if owner["instance_id"] != instance_id:
                    epoch += 1
                await session.execute(
                    update(emotion_engine_owner)
                    .where(emotion_engine_owner.c.singleton.is_(True))
                    .values(
                        instance_id=instance_id,
                        owner_epoch=epoch,
                        lease_until=now + timedelta(seconds=limits.owner_lease_seconds),
                        updated_at=now,
                    )
                )

            existing = await session.scalar(
                select(emotion_event.c.event_id).where(
                    emotion_event.c.event_id == event_id
                )
            )
            if existing is not None:
                stored = await self._load(session, persona_id, now)
                return ApplyOutcome(
                    applied=False,
                    reason="duplicate",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )

            stored = await self._load(session, persona_id, now)
            transition = apply_emotion(stored, proposal, now=now, limits=limits)
            updated = transition.stored
            hint_json = (
                transition.hint.model_dump(exclude_none=True)
                if transition.hint is not None
                else None
            )
            await session.execute(
                update(emotion_state)
                .where(emotion_state.c.persona_id == persona_id)
                .values(
                    valence=updated.emotion.valence,
                    arousal=updated.emotion.arousal,
                    dominance=updated.emotion.dominance,
                    energy=updated.emotion.energy,
                    expression_hint=hint_json,
                    last_event_at=now,
                    version=emotion_state.c.version + 1,
                )
            )
            await session.execute(
                update(relationship_state)
                .where(relationship_state.c.persona_id == persona_id)
                .values(
                    affection=updated.relationship.affection,
                    familiarity=updated.relationship.familiarity,
                    window_started_at=updated.window.started_at,
                    window_affection_delta=updated.window.affection_delta,
                    window_familiarity_delta=updated.window.familiarity_delta,
                    updated_at=now,
                    version=relationship_state.c.version + 1,
                )
            )
            await session.execute(
                emotion_event.insert().values(
                    event_id=event_id,
                    persona_id=persona_id,
                    context_ref=context_ref,
                    source=source,
                    validated_delta=dict(transition.validated_delta),
                    expression=hint_json,
                    reason=proposal.reason,
                    occurred_at=now,
                    owner_epoch=epoch,
                )
            )
            snapshot = build_snapshot(persona_id, updated, limits, now=now)
            owner_id = await session.scalar(
                select(persona.c.owner_id).where(persona.c.id == persona_id).limit(1)
            )
            if owner_id is None:
                raise EmotionUnavailable
            await append_owner_event(
                session,
                owner_id,
                "emotion.updated",
                stream_id=owner_id,
                payload={
                    "persona_id": str(persona_id),
                    "version": snapshot.version,
                    "updated_at": snapshot.updated_at.isoformat(),
                    "emotion": snapshot.emotion.model_dump(mode="json"),
                    "relationship": snapshot.relationship.model_dump(mode="json"),
                    "expression": snapshot.expression.model_dump(mode="json"),
                },
                trace_id=trace_id or uuid4(),
                occurred_at=now,
                dedup_key=f"emotion.updated:{event_id}",
            )
            return ApplyOutcome(
                applied=True,
                reason="applied",
                snapshot=snapshot,
            )

    async def get_expression_intensity(self, owner_id: UUID) -> float:
        del owner_id  # single owner product; scope is owner
        async with self._connection() as session:
            raw = await session.scalar(
                select(settings.c.value).where(
                    settings.c.scope == _OWNER_SCOPE,
                    settings.c.key == _EXPRESSION_KEY,
                )
            )
        if raw is None:
            return DEFAULT_EXPRESSION_INTENSITY
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(parsed, dict):
            value = parsed.get("value")
        else:
            value = parsed
        if not isinstance(value, (int, float)):
            return DEFAULT_EXPRESSION_INTENSITY
        try:
            numeric = float(value)
        except OverflowError:
            return DEFAULT_EXPRESSION_INTENSITY
        if not math.isfinite(numeric):
            return DEFAULT_EXPRESSION_INTENSITY
        return max(0.0, min(1.0, numeric))

    async def set_expression_intensity(self, owner_id: UUID, value: float) -> float:
        del owner_id  # single owner product; scope is owner
        clamped = clamp_expression_intensity(value)
        now = self._clock()
        async with self._connection() as session, session.begin():
            statement = insert(settings).values(
                scope=_OWNER_SCOPE,
                key=_EXPRESSION_KEY,
                value={"value": clamped},
                schema_version=1,
                version=1,
                updated_at=now,
            )
            statement = statement.on_conflict_do_update(
                index_elements=["scope", "key"],
                set_={
                    "value": statement.excluded.value,
                    "version": settings.c.version + 1,
                    "updated_at": statement.excluded.updated_at,
                },
            )
            await session.execute(statement)
        return clamped


def _emotion_from_row(row):
    from pda_emotion.model import EmotionState

    return EmotionState(
        valence=float(row["valence"]),
        arousal=float(row["arousal"]),
        dominance=float(row["dominance"]),
        energy=float(row["energy"]),
    )


def _relationship_from_row(row):
    from pda_emotion.model import RelationshipState

    return RelationshipState(
        affection=float(row["affection"]),
        familiarity=float(row["familiarity"]),
    )
