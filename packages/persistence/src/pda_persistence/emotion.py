from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg

from pda_emotion.engine import (
    DEFAULT_EXPRESSION_INTENSITY,
    apply_emotion,
    build_snapshot,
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

_OWNER_SCOPE = "owner"
_EXPRESSION_KEY = "expression_intensity"


class EmotionUnavailable(Exception):
    """Emotion persistence is unavailable."""


class PostgresEmotionStore:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        limits: EmotionLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._pool = pool
        self.limits = limits or EmotionLimits()
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except (asyncpg.PostgresError, OSError, TimeoutError, ValueError):
            raise EmotionUnavailable from None

    async def _persona_for_owner(
        self, connection: asyncpg.Connection, owner_id: UUID
    ) -> UUID:
        persona_id = await connection.fetchval(
            """SELECT persona_id FROM conversation
               WHERE owner_id = $1 AND active LIMIT 1""",
            owner_id,
        )
        if persona_id is None:
            persona_id = await connection.fetchval(
                "SELECT id FROM persona WHERE owner_id = $1 LIMIT 1", owner_id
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

    def _stored_from_row(self, row: asyncpg.Record | None, now: datetime) -> StoredEmotion:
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
        self, connection: asyncpg.Connection, persona_id: UUID, now: datetime
    ) -> StoredEmotion:
        row = await connection.fetchrow(
            """SELECT e.valence, e.arousal, e.dominance, e.energy,
                      e.expression_hint, e.last_event_at,
                      e.version AS emotion_version,
                      r.affection, r.familiarity, r.window_started_at,
                      r.window_affection_delta, r.window_familiarity_delta,
                      r.version AS relationship_version
               FROM emotion_state e
               JOIN relationship_state r ON r.persona_id = e.persona_id
               WHERE e.persona_id = $1""",
            persona_id,
        )
        return self._stored_from_row(row, now)

    async def snapshot(self, persona_id: UUID) -> EmotionSnapshot:
        now = self._clock()
        async with self._connection() as connection:
            stored = await self._load(connection, persona_id, now)
        return build_snapshot(persona_id, stored, self.limits, now=now)

    async def snapshot_for_owner(self, owner_id: UUID) -> EmotionSnapshot:
        now = self._clock()
        async with self._connection() as connection:
            persona_id = await self._persona_for_owner(connection, owner_id)
            stored = await self._load(connection, persona_id, now)
        return build_snapshot(persona_id, stored, self.limits, now=now)

    async def history(
        self, persona_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        bounded = max(1, min(limit, 200))
        async with self._connection() as connection:
            rows = await connection.fetch(
                """SELECT event_id, persona_id, source, context_ref,
                          validated_delta, expression, reason, occurred_at,
                          owner_epoch
                   FROM emotion_event WHERE persona_id = $1
                   ORDER BY occurred_at DESC, event_id DESC LIMIT $2""",
                persona_id,
                bounded,
            )
        return [self._event_from_row(row) for row in rows]

    async def history_for_owner(
        self, owner_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        async with self._connection() as connection:
            persona_id = await self._persona_for_owner(connection, owner_id)
        return await self.history(persona_id, limit)

    def _event_from_row(self, row: asyncpg.Record) -> EmotionEventRecord:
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
    ) -> ApplyOutcome:
        async with self._connection() as connection, connection.transaction():
            await connection.execute(
                """INSERT INTO emotion_state (persona_id, last_event_at)
                   VALUES ($1, $2) ON CONFLICT (persona_id) DO NOTHING""",
                persona_id,
                now,
            )
            await connection.execute(
                """INSERT INTO relationship_state (persona_id, window_started_at, updated_at)
                   VALUES ($1, $2, $2) ON CONFLICT (persona_id) DO NOTHING""",
                persona_id,
                now,
            )

            if temporary:
                stored = await self._load(connection, persona_id, now)
                transition = apply_emotion(stored, proposal, now=now, limits=limits)
                return ApplyOutcome(
                    applied=False,
                    reason="temporary",
                    snapshot=build_snapshot(
                        persona_id, transition.stored, limits, now=now
                    ),
                )

            owner = await connection.fetchrow(
                """SELECT instance_id, owner_epoch, lease_until
                   FROM emotion_engine_owner WHERE singleton FOR UPDATE"""
            )
            if owner is None:
                epoch = 1
                await connection.execute(
                    """INSERT INTO emotion_engine_owner
                           (singleton, instance_id, owner_epoch, lease_until, updated_at)
                       VALUES (true, $1, $2, $3, $4)""",
                    instance_id,
                    epoch,
                    now + timedelta(seconds=limits.owner_lease_seconds),
                    now,
                )
            elif owner["instance_id"] != instance_id and owner["lease_until"] > now:
                stored = await self._load(connection, persona_id, now)
                return ApplyOutcome(
                    applied=False,
                    reason="not_owner",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )
            else:
                epoch = int(owner["owner_epoch"])
                if owner["instance_id"] != instance_id:
                    epoch += 1
                await connection.execute(
                    """UPDATE emotion_engine_owner
                       SET instance_id = $1, owner_epoch = $2, lease_until = $3,
                           updated_at = $4
                       WHERE singleton""",
                    instance_id,
                    epoch,
                    now + timedelta(seconds=limits.owner_lease_seconds),
                    now,
                )

            existing = await connection.fetchval(
                "SELECT event_id FROM emotion_event WHERE event_id = $1", event_id
            )
            if existing is not None:
                stored = await self._load(connection, persona_id, now)
                return ApplyOutcome(
                    applied=False,
                    reason="duplicate",
                    snapshot=build_snapshot(persona_id, stored, limits, now=now),
                )

            stored = await self._load(connection, persona_id, now)
            transition = apply_emotion(stored, proposal, now=now, limits=limits)
            updated = transition.stored
            hint_json = (
                json.dumps(transition.hint.model_dump(exclude_none=True))
                if transition.hint is not None
                else None
            )
            await connection.execute(
                """UPDATE emotion_state
                   SET valence = $2, arousal = $3, dominance = $4, energy = $5,
                       expression_hint = $6::jsonb, last_event_at = $7,
                       version = version + 1
                   WHERE persona_id = $1""",
                persona_id,
                updated.emotion.valence,
                updated.emotion.arousal,
                updated.emotion.dominance,
                updated.emotion.energy,
                hint_json,
                now,
            )
            await connection.execute(
                """UPDATE relationship_state
                   SET affection = $2, familiarity = $3,
                       window_started_at = $4, window_affection_delta = $5,
                       window_familiarity_delta = $6, updated_at = $7,
                       version = version + 1
                   WHERE persona_id = $1""",
                persona_id,
                updated.relationship.affection,
                updated.relationship.familiarity,
                updated.window.started_at,
                updated.window.affection_delta,
                updated.window.familiarity_delta,
                now,
            )
            await connection.execute(
                """INSERT INTO emotion_event
                       (event_id, persona_id, context_ref, source, validated_delta,
                        expression, reason, occurred_at, owner_epoch)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8, $9)""",
                event_id,
                persona_id,
                context_ref,
                source,
                json.dumps(transition.validated_delta),
                hint_json,
                proposal.reason,
                now,
                epoch,
            )
            return ApplyOutcome(
                applied=True,
                reason="applied",
                snapshot=build_snapshot(persona_id, updated, limits, now=now),
            )

    async def get_expression_intensity(self, owner_id: UUID) -> float:
        del owner_id  # single owner product; scope is owner
        async with self._connection() as connection:
            raw = await connection.fetchval(
                """SELECT value FROM settings
                   WHERE scope = $1 AND key = $2""",
                _OWNER_SCOPE,
                _EXPRESSION_KEY,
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
        return max(0.0, min(1.0, float(value)))

    async def set_expression_intensity(self, owner_id: UUID, value: float) -> float:
        del owner_id  # single owner product; scope is owner
        clamped = max(0.0, min(1.0, float(value)))
        now = self._clock()
        async with self._connection() as connection, connection.transaction():
            await connection.execute(
                """INSERT INTO settings
                       (scope, key, value, schema_version, version, updated_at)
                   VALUES ($1, $2, $3::jsonb, 1, 1, $4)
                   ON CONFLICT (scope, key) DO UPDATE
                   SET value = EXCLUDED.value,
                       version = settings.version + 1,
                       updated_at = EXCLUDED.updated_at""",
                _OWNER_SCOPE,
                _EXPRESSION_KEY,
                json.dumps({"value": clamped}),
                now,
            )
        return clamped


def _emotion_from_row(row: asyncpg.Record):
    from pda_emotion.model import EmotionState

    return EmotionState(
        valence=float(row["valence"]),
        arousal=float(row["arousal"]),
        dominance=float(row["dominance"]),
        energy=float(row["energy"]),
    )


def _relationship_from_row(row: asyncpg.Record):
    from pda_emotion.model import RelationshipState

    return RelationshipState(
        affection=float(row["affection"]),
        familiarity=float(row["familiarity"]),
    )
