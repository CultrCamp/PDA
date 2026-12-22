from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap

from pda_memory.model import (
    BaseEditor,
    BasePersonalityVersion,
    NeutralCalibrationRecord,
    NeutralCalibrationRequest,
    PersonalityConflict,
    PersonalityEditor,
    PersonalityState,
    PersonalityTraits,
    PersonalityUnavailable,
    PersonalityVersion,
    RelationshipDelta,
    RelationshipExpression,
)
from pda_persistence.postgres import PostgresChat


def _row_traits(row: asyncpg.Record) -> PersonalityTraits:
    return PersonalityTraits(
        tone_tags=tuple(row["tone_tags"] or ()),
        tastes=tuple(row["tastes"] or ()),
        habits=tuple(row["habits"] or ()),
        relationship=RelationshipExpression(
            warmth=float(row["relationship_warmth"]),
            playfulness=float(row["relationship_playfulness"]),
            formality=float(row["relationship_formality"]),
        ),
    )


class PostgresPersonalityStore:
    """Versioned mutable traits, user-owned base history and neutral calibration."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        chat: PostgresChat,
        *,
        clock=None,
    ) -> None:
        self._pool = pool
        self._chat = chat
        self._cipher = chat._cipher
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except (
            asyncpg.PostgresError,
            OSError,
            TimeoutError,
            InvalidTag,
            InvalidUnwrap,
            KeyError,
            ValueError,
        ):
            raise PersonalityUnavailable from None

    async def _persona(
        self,
        connection: asyncpg.Connection,
        owner_id: UUID,
        character_id: UUID,
        *,
        lock: bool = False,
    ) -> tuple[UUID, int]:
        suffix = " FOR UPDATE" if lock else ""
        row = await connection.fetchrow(
            f"""SELECT persona_id, version FROM character_bundle
                WHERE id=$1 AND owner_id=$2{suffix}""",
            character_id,
            owner_id,
        )
        if row is None:
            raise PersonalityConflict("character_missing")
        return row["persona_id"], int(row["version"])

    async def _ensure_state(
        self, connection: asyncpg.Connection, persona_id: UUID, now: datetime
    ) -> None:
        exists = await connection.fetchval(
            "SELECT 1 FROM personality_state WHERE persona_id=$1", persona_id
        )
        if exists is not None:
            return
        await connection.execute(
            """INSERT INTO personality_version
                   (id, persona_id, version, parent_version, editor, reason, created_at)
               VALUES ($1, $2, 1, NULL, 'user', 'initial', $3)
               ON CONFLICT (persona_id, version) DO NOTHING""",
            uuid4(),
            persona_id,
            now,
        )
        await connection.execute(
            """INSERT INTO personality_state (persona_id, version, updated_at)
               VALUES ($1, 1, $2) ON CONFLICT (persona_id) DO NOTHING""",
            persona_id,
            now,
        )

    async def _ensure_base(
        self, connection: asyncpg.Connection, persona_id: UUID, now: datetime
    ) -> None:
        traits = await connection.fetchrow(
            """SELECT tone, base_system_prompt_cipher, base_system_prompt_key_version,
                      version
               FROM persona_traits WHERE persona_id=$1""",
            persona_id,
        )
        if traits is None:
            raise PersonalityConflict("persona_missing")
        await connection.execute(
            """INSERT INTO personality_base_version
                   (persona_id, version, parent_version, tone,
                    system_prompt_cipher, system_prompt_key_version,
                    editor, reason, created_at)
               VALUES ($1, $2, NULL, $3, $4, $5, $6, $7, $8)
               ON CONFLICT (persona_id, version) DO NOTHING""",
            persona_id,
            int(traits["version"]),
            traits["tone"],
            traits["base_system_prompt_cipher"],
            traits["base_system_prompt_key_version"],
            "initial" if int(traits["version"]) == 1 else "user",
            "initial" if int(traits["version"]) == 1 else "migrated current base",
            now,
        )

    def _state_from_row(self, row: asyncpg.Record) -> PersonalityState:
        return PersonalityState(
            persona_id=row["persona_id"],
            version=int(row["version"]),
            traits=_row_traits(row),
            updated_at=row["updated_at"],
            window_started_at=row["window_started_at"],
            window_delta=RelationshipDelta(
                warmth=float(row["window_warmth_delta"]),
                playfulness=float(row["window_playfulness_delta"]),
                formality=float(row["window_formality_delta"]),
            ),
        )

    async def current(self, owner_id: UUID, character_id: UUID) -> PersonalityState:
        now = self._clock()
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_state(connection, persona_id, now)
            row = await connection.fetchrow(
                "SELECT * FROM personality_state WHERE persona_id=$1", persona_id
            )
            assert row is not None
            return self._state_from_row(row)

    def _version_from_row(self, row: asyncpg.Record) -> PersonalityVersion:
        return PersonalityVersion(
            persona_id=row["persona_id"],
            version=int(row["version"]),
            parent_version=row["parent_version"],
            traits=_row_traits(row),
            editor=row["editor"],
            reason=row["reason"],
            source_event_id=row["source_event_id"],
            created_at=row["created_at"],
        )

    async def history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[PersonalityVersion]:
        now = self._clock()
        bounded = max(1, min(limit, 200))
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_state(connection, persona_id, now)
            rows = await connection.fetch(
                """SELECT * FROM personality_version WHERE persona_id=$1
                   ORDER BY version DESC LIMIT $2""",
                persona_id,
                bounded,
            )
        return [self._version_from_row(row) for row in rows]

    async def version(
        self, owner_id: UUID, character_id: UUID, version: int
    ) -> PersonalityVersion | None:
        now = self._clock()
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_state(connection, persona_id, now)
            row = await connection.fetchrow(
                "SELECT * FROM personality_version WHERE persona_id=$1 AND version=$2",
                persona_id,
                version,
            )
            return None if row is None else self._version_from_row(row)

    async def update(
        self,
        owner_id: UUID,
        character_id: UUID,
        expected_version: int,
        traits: PersonalityTraits,
        *,
        editor: PersonalityEditor,
        reason: str,
        now: datetime,
    ) -> PersonalityState:
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_state(connection, persona_id, now)
            row = await connection.fetchrow(
                "SELECT * FROM personality_state WHERE persona_id=$1 FOR UPDATE",
                persona_id,
            )
            assert row is not None
            current = self._state_from_row(row)
            if current.version != expected_version:
                if current.version == expected_version + 1 and current.traits == traits:
                    return current
                raise PersonalityConflict("personality_version_conflict")
            new_version = current.version + 1
            await connection.execute(
                """INSERT INTO personality_version
                       (id, persona_id, version, parent_version, tone_tags, tastes,
                        habits, relationship_warmth, relationship_playfulness,
                        relationship_formality, editor, reason, created_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)""",
                uuid4(),
                persona_id,
                new_version,
                current.version,
                list(traits.tone_tags),
                list(traits.tastes),
                list(traits.habits),
                traits.relationship.warmth,
                traits.relationship.playfulness,
                traits.relationship.formality,
                editor,
                reason,
                now,
            )
            updated = await connection.fetchrow(
                """UPDATE personality_state
                   SET version=$2, tone_tags=$3, tastes=$4, habits=$5,
                       relationship_warmth=$6, relationship_playfulness=$7,
                       relationship_formality=$8, updated_at=$9
                   WHERE persona_id=$1 RETURNING *""",
                persona_id,
                new_version,
                list(traits.tone_tags),
                list(traits.tastes),
                list(traits.habits),
                traits.relationship.warmth,
                traits.relationship.playfulness,
                traits.relationship.formality,
                now,
            )
            assert updated is not None
            return self._state_from_row(updated)

    async def apply_experience(
        self,
        owner_id: UUID,
        character_id: UUID,
        event_id: UUID,
        traits: PersonalityTraits,
        *,
        window_started_at: datetime,
        window_delta: dict[str, float],
        expected_version: int,
        reason: str,
        now: datetime,
    ) -> tuple[PersonalityState, bool]:
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_state(connection, persona_id, now)
            row = await connection.fetchrow(
                "SELECT * FROM personality_state WHERE persona_id=$1 FOR UPDATE",
                persona_id,
            )
            assert row is not None
            current = self._state_from_row(row)
            duplicate = await connection.fetchval(
                "SELECT 1 FROM personality_version WHERE source_event_id=$1",
                event_id,
            )
            if duplicate is not None:
                return current, False
            if current.version != expected_version:
                raise PersonalityConflict("personality_version_conflict")
            new_version = current.version + 1
            await connection.execute(
                """INSERT INTO personality_version
                       (id, persona_id, version, parent_version, tone_tags, tastes,
                        habits, relationship_warmth, relationship_playfulness,
                        relationship_formality, editor, reason, source_event_id,
                        created_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,'experience',$11,$12,$13)""",
                uuid4(),
                persona_id,
                new_version,
                current.version,
                list(traits.tone_tags),
                list(traits.tastes),
                list(traits.habits),
                traits.relationship.warmth,
                traits.relationship.playfulness,
                traits.relationship.formality,
                reason,
                event_id,
                now,
            )
            updated = await connection.fetchrow(
                """UPDATE personality_state
                   SET version=$2, tone_tags=$3, tastes=$4, habits=$5,
                       relationship_warmth=$6, relationship_playfulness=$7,
                       relationship_formality=$8, window_started_at=$9,
                       window_warmth_delta=$10, window_playfulness_delta=$11,
                       window_formality_delta=$12, updated_at=$13
                   WHERE persona_id=$1 RETURNING *""",
                persona_id,
                new_version,
                list(traits.tone_tags),
                list(traits.tastes),
                list(traits.habits),
                traits.relationship.warmth,
                traits.relationship.playfulness,
                traits.relationship.formality,
                window_started_at,
                float(window_delta.get("warmth", 0.0)),
                float(window_delta.get("playfulness", 0.0)),
                float(window_delta.get("formality", 0.0)),
                now,
            )
            assert updated is not None
            return self._state_from_row(updated), True

    def _decrypt_base(
        self, persona_id: UUID, cipher: bytes | None, key_version: int | None
    ) -> str:
        if cipher is None:
            return ""
        assert key_version is not None
        return self._cipher.decrypt(
            cipher, key_version, b"persona-system-prompt:" + persona_id.bytes
        )

    def _base_from_row(self, row: asyncpg.Record) -> BasePersonalityVersion:
        return BasePersonalityVersion(
            persona_id=row["persona_id"],
            version=int(row["version"]),
            parent_version=row["parent_version"],
            tone=row["tone"],
            system_prompt=self._decrypt_base(
                row["persona_id"],
                row["system_prompt_cipher"],
                row["system_prompt_key_version"],
            ),
            editor=row["editor"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    async def base_history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[BasePersonalityVersion]:
        now = self._clock()
        bounded = max(1, min(limit, 200))
        async with self._connection() as connection, connection.transaction():
            persona_id, _ = await self._persona(connection, owner_id, character_id)
            await self._ensure_base(connection, persona_id, now)
            rows = await connection.fetch(
                """SELECT * FROM personality_base_version WHERE persona_id=$1
                   ORDER BY version DESC LIMIT $2""",
                persona_id,
                bounded,
            )
        return [self._base_from_row(row) for row in rows]

    async def _write_base(
        self,
        connection: asyncpg.Connection,
        owner_id: UUID,
        persona_id: UUID,
        character_id: UUID,
        tone: str,
        system_prompt: str,
        *,
        editor: BaseEditor,
        reason: str,
        trace_id: UUID,
        now: datetime,
        audit_event: str,
    ) -> BasePersonalityVersion:
        await self._ensure_base(connection, persona_id, now)
        traits = await connection.fetchrow(
            """SELECT tone, version FROM persona_traits
               WHERE persona_id=$1 FOR UPDATE""",
            persona_id,
        )
        if traits is None:
            raise PersonalityConflict("persona_missing")
        parent_version = int(traits["version"])
        new_version = parent_version + 1
        await self._chat.write_personality_base(connection, persona_id, system_prompt)
        await connection.execute(
            """UPDATE persona_traits SET tone=$2, version=$3 WHERE persona_id=$1""",
            persona_id,
            tone,
            new_version,
        )
        saved = await connection.fetchrow(
            """SELECT base_system_prompt_cipher, base_system_prompt_key_version
               FROM persona_traits WHERE persona_id=$1""",
            persona_id,
        )
        assert saved is not None
        await connection.execute(
            """INSERT INTO personality_base_version
                   (persona_id, version, parent_version, tone,
                    system_prompt_cipher, system_prompt_key_version,
                    editor, reason, created_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
            persona_id,
            new_version,
            parent_version,
            tone,
            saved["base_system_prompt_cipher"],
            saved["base_system_prompt_key_version"],
            editor,
            reason,
            now,
        )
        character_version = await connection.fetchval(
            """UPDATE character_bundle SET version=version+1
               WHERE id=$1 RETURNING version""",
            character_id,
        )
        await connection.execute(
            """INSERT INTO auth_audit
                   (event, outcome, trace_id, occurred_at, actor_id, target_id, status_code)
               VALUES ($1, 'ok', $2, clock_timestamp(), $3, $4, 200)""",
            audit_event,
            trace_id,
            owner_id,
            str(character_id),
        )
        return BasePersonalityVersion(
            persona_id=persona_id,
            version=new_version,
            parent_version=parent_version,
            tone=tone,
            system_prompt=system_prompt,
            editor=editor,
            reason=reason,
            character_version=int(character_version),
            created_at=now,
        )

    async def apply_base(
        self,
        owner_id: UUID,
        character_id: UUID,
        expected_version: int,
        tone: str,
        system_prompt: str,
        *,
        editor: BaseEditor,
        reason: str,
        trace_id: UUID,
        now: datetime,
    ) -> BasePersonalityVersion:
        async with self._connection() as connection, connection.transaction():
            persona_id, character_version = await self._persona(
                connection, owner_id, character_id, lock=True
            )
            await connection.fetch(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c
                   ON c.id=j.conversation_id
                   WHERE c.character_id=$1 AND c.owner_id=$2
                     AND j.state IN ('queued','running'))""",
                character_id,
                owner_id,
            ):
                raise PersonalityConflict("conversation_busy")
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            return await self._write_base(
                connection,
                owner_id,
                persona_id,
                character_id,
                tone,
                system_prompt,
                editor=editor,
                reason=reason,
                trace_id=trace_id,
                now=now,
                audit_event="character.personality_calibrated"
                if editor == "neutral_calibration"
                else "character.personality_updated",
            )

    async def restore_base(
        self,
        owner_id: UUID,
        character_id: UUID,
        target_version: int,
        expected_version: int,
        *,
        trace_id: UUID,
        now: datetime,
    ) -> BasePersonalityVersion:
        async with self._connection() as connection, connection.transaction():
            persona_id, character_version = await self._persona(
                connection, owner_id, character_id, lock=True
            )
            await self._ensure_base(connection, persona_id, now)
            target = await connection.fetchrow(
                """SELECT * FROM personality_base_version
                   WHERE persona_id=$1 AND version=$2""",
                persona_id,
                target_version,
            )
            if target is None:
                raise PersonalityConflict("personality_version_missing")
            await connection.fetch(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c
                   ON c.id=j.conversation_id
                   WHERE c.character_id=$1 AND c.owner_id=$2
                     AND j.state IN ('queued','running'))""",
                character_id,
                owner_id,
            ):
                raise PersonalityConflict("conversation_busy")
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            prompt = self._decrypt_base(
                persona_id,
                target["system_prompt_cipher"],
                target["system_prompt_key_version"],
            )
            return await self._write_base(
                connection,
                owner_id,
                persona_id,
                character_id,
                target["tone"],
                prompt,
                editor="user",
                reason=f"restored from v{target_version}",
                trace_id=trace_id,
                now=now,
                audit_event="character.personality_restored",
            )

    def _calibration_from_row(self, row: asyncpg.Record) -> NeutralCalibrationRecord:
        calibration_id = row["id"]
        input_prompt = self._decrypt_with_binding(
            row["input_system_prompt_cipher"],
            row["input_system_prompt_key_version"],
            b"personality-calibration-input:" + calibration_id.bytes,
        )
        proposed_prompt = (
            self._decrypt_with_binding(
                row["proposed_system_prompt_cipher"],
                row["proposed_system_prompt_key_version"],
                b"personality-calibration-proposed:" + calibration_id.bytes,
            )
            if row["proposed_tone"] is not None
            else None
        )
        return NeutralCalibrationRecord(
            id=calibration_id,
            owner_id=row["owner_id"],
            character_id=row["character_id"],
            idempotency_key=row["idempotency_key"],
            status=row["status"],
            expected_version=int(row["expected_version"]),
            input_tone=row["input_tone"],
            input_system_prompt=input_prompt,
            proposed_tone=row["proposed_tone"],
            proposed_system_prompt=proposed_prompt,
            applied_character_version=row["applied_character_version"],
            applied_base_version=row["applied_base_version"],
            emotion_event_id=row["emotion_event_id"],
            error_code=row["error_code"],
            created_at=row["created_at"],
            completed_at=row["completed_at"],
        )

    def _decrypt_with_binding(
        self, cipher: bytes | None, key_version: int | None, binding: bytes
    ) -> str:
        if cipher is None:
            return ""
        assert key_version is not None
        return self._cipher.decrypt(cipher, key_version, binding)

    async def begin_calibration(
        self,
        owner_id: UUID,
        character_id: UUID,
        idempotency_key: UUID,
        request_hash: bytes,
        request: NeutralCalibrationRequest,
        *,
        now: datetime,
    ) -> tuple[NeutralCalibrationRecord, bool]:
        calibration_id = uuid4()
        input_cipher, input_key = (
            self._cipher.encrypt(
                request.system_prompt,
                b"personality-calibration-input:" + calibration_id.bytes,
            )
            if request.system_prompt
            else (None, None)
        )
        async with self._connection() as connection, connection.transaction():
            await self._persona(connection, owner_id, character_id)
            inserted = await connection.fetchrow(
                """INSERT INTO personality_calibration
                       (id, owner_id, character_id, idempotency_key, request_hash,
                        status, expected_version, input_tone,
                        input_system_prompt_cipher, input_system_prompt_key_version,
                        created_at)
                   VALUES ($1,$2,$3,$4,$5,'running',$6,$7,$8,$9,$10)
                   ON CONFLICT (owner_id, idempotency_key) DO NOTHING
                   RETURNING *""",
                calibration_id,
                owner_id,
                character_id,
                idempotency_key,
                request_hash,
                request.expected_version,
                request.tone,
                input_cipher,
                input_key,
                now,
            )
            if inserted is not None:
                return self._calibration_from_row(inserted), True
            existing = await connection.fetchrow(
                """SELECT * FROM personality_calibration
                   WHERE owner_id=$1 AND idempotency_key=$2""",
                owner_id,
                idempotency_key,
            )
            assert existing is not None
            if existing["request_hash"] != request_hash:
                raise PersonalityConflict("calibration_request_conflict")
            return self._calibration_from_row(existing), False

    async def finish_calibration(
        self,
        calibration_id: UUID,
        *,
        status: str,
        proposed_tone: str | None = None,
        proposed_system_prompt: str | None = None,
        applied_character_version: int | None = None,
        applied_base_version: int | None = None,
        emotion_event_id: UUID | None = None,
        error_code: str | None = None,
        now: datetime,
    ) -> NeutralCalibrationRecord:
        proposed_cipher: bytes | None = None
        proposed_key: int | None = None
        if proposed_system_prompt:
            proposed_cipher, proposed_key = self._cipher.encrypt(
                proposed_system_prompt,
                b"personality-calibration-proposed:" + calibration_id.bytes,
            )
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """UPDATE personality_calibration
                   SET status=$2, proposed_tone=$3,
                       proposed_system_prompt_cipher=$4,
                       proposed_system_prompt_key_version=$5,
                       applied_character_version=$6, applied_base_version=$7,
                       emotion_event_id=$8, error_code=$9, completed_at=$10
                   WHERE id=$1 RETURNING *""",
                calibration_id,
                status,
                proposed_tone,
                proposed_cipher,
                proposed_key,
                applied_character_version,
                applied_base_version,
                emotion_event_id,
                error_code,
                now,
            )
            if row is None:
                raise PersonalityConflict("calibration_missing")
            return self._calibration_from_row(row)

    async def calibrations(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[NeutralCalibrationRecord]:
        bounded = max(1, min(limit, 200))
        async with self._connection() as connection:
            await self._persona(connection, owner_id, character_id)
            rows = await connection.fetch(
                """SELECT * FROM personality_calibration
                   WHERE owner_id=$1 AND character_id=$2
                   ORDER BY created_at DESC, id DESC LIMIT $3""",
                owner_id,
                character_id,
                bounded,
            )
        return [self._calibration_from_row(row) for row in rows]
