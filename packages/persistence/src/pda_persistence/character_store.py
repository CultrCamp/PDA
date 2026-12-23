from __future__ import annotations

import builtins
from hashlib import sha256
from uuid import UUID, uuid4

import asyncpg

from pda_persistence.characters import (
    CharacterBundle,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceUpdate,
    bundle_from_row,
)
from pda_persistence.chat import ChatMissing
from pda_persistence.postgres import PostgresChat


class PostgresCharacters:
    """Uses the chat transaction boundary, owner fencing and storage error model."""

    def __init__(self, chat: PostgresChat) -> None:
        self.chat = chat

    async def list(self, owner_id: UUID) -> builtins.list[CharacterBundle]:
        async with self.chat._connection() as connection:
            rows = await connection.fetch(
                "SELECT id FROM character_bundle WHERE owner_id=$1 ORDER BY name, id",
                owner_id,
            )
        return [await self.get(owner_id, row["id"]) for row in rows]

    async def _get(
        self, connection: asyncpg.Connection, owner_id: UUID, character_id: UUID
    ) -> CharacterBundle:
        row = await connection.fetchrow(
            """SELECT b.*, p.core_version, t.tone, t.base_system_prompt_cipher, t.base_system_prompt_key_version FROM character_bundle b
            JOIN persona p ON p.id=b.persona_id JOIN persona_traits t ON t.persona_id=p.id
            WHERE b.owner_id=$1 AND b.id=$2""",
            owner_id,
            character_id,
        )
        if row is None:
            raise ChatMissing
        return bundle_from_row(
            dict(row), system_prompt=self.chat.personality_base(row, row["persona_id"])
        )

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as connection:
            return await self._get(connection, owner_id, character_id)

    async def _audit(
        self,
        connection: asyncpg.Connection,
        owner_id: UUID,
        character_id: UUID,
        event: str,
        trace_id: UUID,
    ) -> None:
        await connection.execute(
            """INSERT INTO auth_audit(event,outcome,trace_id,occurred_at,actor_id,target_id,status_code)
            VALUES($1,'ok',$2,clock_timestamp(),$3,$4,200)""",
            event,
            trace_id,
            owner_id,
            str(character_id),
        )

    async def active(self, owner_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as connection:
            character_id = await connection.fetchval(
                "SELECT character_id FROM conversation WHERE owner_id=$1 AND active",
                owner_id,
            )
        if character_id is None:
            raise CharacterConflict("character_mapping_required")
        return await self.get(owner_id, character_id)

    async def create(
        self,
        owner_id: UUID,
        body: CharacterCreate,
        *,
        idempotency_key: UUID | None = None,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        character_id = uuid4()
        request_key = idempotency_key or uuid4()
        request_hash = sha256(
            body.model_dump_json(
                exclude={"system_prompt"} if not body.system_prompt else set()
            ).encode()
        ).digest()
        async with self.chat._connection() as connection, connection.transaction():
            # Same bootstrap lock as legacy conversation provisioning, across processes.
            await connection.execute("SELECT pg_advisory_xact_lock(8162292)")
            prior = await connection.fetchrow(
                "SELECT character_id, request_hash FROM character_registration WHERE owner_id=$1 AND idempotency_key=$2",
                owner_id,
                request_key,
            )
            if prior is not None:
                if prior["request_hash"] != request_hash:
                    raise CharacterConflict("character_request_conflict")
                return await self._get(connection, owner_id, prior["character_id"])

            if not await connection.fetchval(
                "SELECT EXISTS(SELECT 1 FROM owner WHERE id=$1)", owner_id
            ):
                raise ChatMissing
            if body.provider_id is not None:
                provider = await connection.fetchrow(
                    "SELECT enabled, capabilities FROM provider WHERE id=$1 AND owner_id=$2 FOR SHARE",
                    body.provider_id,
                    owner_id,
                )
                if (
                    provider is None
                    or not provider["enabled"]
                    or "tts" not in provider["capabilities"]
                ):
                    raise CharacterConflict("voice_source_unavailable")
            elif body.voice is not None or body.style is not None:
                raise CharacterConflict("voice_source_required")
            persona_id = body.legacy_persona_id
            if persona_id is not None:
                legacy = await connection.fetchrow(
                    """SELECT p.id, p.name, p.core_version, t.tone, t.base_system_prompt_cipher, t.base_system_prompt_key_version FROM persona p
                    JOIN persona_traits t ON t.persona_id=p.id WHERE p.id=$1 AND p.owner_id=$2 FOR UPDATE OF p""",
                    persona_id,
                    owner_id,
                )
                if legacy is None:
                    raise ChatMissing
                if legacy["core_version"] != 1 or legacy["tone"] != body.tone:
                    raise CharacterConflict("legacy_personality_mismatch")
                if await connection.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM character_bundle WHERE persona_id=$1)",
                    persona_id,
                ):
                    raise CharacterConflict("persona_already_bound")
                if (
                    legacy["base_system_prompt_cipher"] is not None
                    and self.chat.personality_base(legacy, persona_id)
                    != body.system_prompt
                ):
                    raise CharacterConflict("legacy_personality_mismatch")
                # Never reassign work which may already have an external effect.
                await connection.fetch(
                    "SELECT id FROM conversation WHERE persona_id=$1 FOR UPDATE",
                    persona_id,
                )
                if await connection.fetchval(
                    """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c
                    ON c.id=j.conversation_id WHERE c.persona_id=$1 AND j.state IN ('queued','running'))""",
                    persona_id,
                ):
                    raise CharacterConflict("conversation_busy")
            else:
                persona_id = uuid4()
                await connection.execute(
                    "INSERT INTO persona(id,owner_id,name,core_version) VALUES($1,$2,$3,1)",
                    persona_id,
                    owner_id,
                    body.name,
                )
                await connection.execute(
                    "INSERT INTO persona_traits(persona_id,tone) VALUES($1,$2)",
                    persona_id,
                    body.tone,
                )
            await self.chat.write_personality_base(
                connection, persona_id, body.system_prompt, initial_only=True
            )
            traits = await connection.fetchrow(
                """SELECT version, tone, base_system_prompt_cipher,
                          base_system_prompt_key_version
                   FROM persona_traits WHERE persona_id=$1""",
                persona_id,
            )
            assert traits is not None
            await connection.execute(
                """INSERT INTO personality_base_version
                       (persona_id, version, parent_version, tone,
                        system_prompt_cipher, system_prompt_key_version,
                        editor, reason)
                   VALUES ($1,$2,NULL,$3,$4,$5,$6,$7)
                   ON CONFLICT (persona_id, version) DO NOTHING""",
                persona_id,
                int(traits["version"]),
                traits["tone"],
                traits["base_system_prompt_cipher"],
                traits["base_system_prompt_key_version"],
                "initial" if int(traits["version"]) == 1 else "user",
                "initial" if int(traits["version"]) == 1 else "migrated current base",
            )
            await connection.execute(
                """INSERT INTO character_bundle(id,owner_id,persona_id,name,model_id,rig_path,provider_id,voice,voice_style)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
                character_id,
                owner_id,
                persona_id,
                body.name,
                body.model_id,
                body.rig_path or f"/models/{body.model_id}/rig.json",
                body.provider_id,
                body.voice,
                body.style,
            )
            if body.legacy_persona_id is not None:
                await connection.execute(
                    "UPDATE conversation SET character_id=$1 WHERE persona_id=$2",
                    character_id,
                    persona_id,
                )
            elif not await connection.fetchval(
                "SELECT EXISTS(SELECT 1 FROM conversation WHERE owner_id=$1)", owner_id
            ):
                await connection.execute(
                    "INSERT INTO conversation(id,owner_id,persona_id,character_id) VALUES($1,$2,$3,$4)",
                    uuid4(),
                    owner_id,
                    persona_id,
                    character_id,
                )
            await connection.execute(
                "INSERT INTO character_registration(owner_id,idempotency_key,character_id,request_hash) VALUES($1,$2,$3,$4)",
                owner_id,
                request_key,
                character_id,
                request_hash,
            )
            await self._audit(
                connection,
                owner_id,
                character_id,
                "character.mapped"
                if body.legacy_persona_id is not None
                else "character.created",
                trace_id or uuid4(),
            )
            return await self._get(connection, owner_id, character_id)

    async def update_model(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: ModelUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as connection, connection.transaction():
            await connection.fetch(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c ON c.id=j.conversation_id
                WHERE c.character_id=$1 AND c.owner_id=$2 AND j.state IN ('queued','running'))""",
                character_id,
                owner_id,
            ):
                raise CharacterConflict("conversation_busy")
            updated = await connection.fetchval(
                """UPDATE character_bundle SET model_id=$3, rig_path=$4, version=version+1
                WHERE id=$1 AND owner_id=$2 AND version=$5 RETURNING id""",
                character_id,
                owner_id,
                body.model_id,
                body.rig_path,
                body.expected_version,
            )
            if updated is None:
                existing = await self._get(connection, owner_id, character_id)
                if (
                    existing.version == body.expected_version + 1
                    and existing.live2d.model_id == body.model_id
                    and existing.live2d.rig_path == body.rig_path
                ):
                    return existing
                raise CharacterConflict("character_version_conflict")
            await self._audit(
                connection,
                owner_id,
                character_id,
                "character.model_updated",
                trace_id or uuid4(),
            )
            return await self._get(connection, owner_id, character_id)

    async def update_personality(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: PersonalityUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as connection, connection.transaction():
            await connection.fetch(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c ON c.id=j.conversation_id
                WHERE c.character_id=$1 AND c.owner_id=$2 AND j.state IN ('queued','running'))""",
                character_id,
                owner_id,
            ):
                raise CharacterConflict("conversation_busy")
            await connection.fetchval(
                "SELECT id FROM character_bundle WHERE id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            current = await self._get(connection, owner_id, character_id)
            if current.version != body.expected_version:
                if (
                    current.version == body.expected_version + 1
                    and current.personality.tone == body.tone
                    and current.personality.system_prompt == body.system_prompt
                ):
                    return current
                raise CharacterConflict("character_version_conflict")
            parent = await connection.fetchval(
                "SELECT version FROM persona_traits WHERE persona_id=$1 FOR UPDATE",
                current.persona_id,
            )
            assert parent is not None
            await connection.execute(
                "UPDATE persona_traits SET tone=$2, version=version+1 WHERE persona_id=$1",
                current.persona_id,
                body.tone,
            )
            await self.chat.write_personality_base(
                connection, current.persona_id, body.system_prompt
            )
            saved = await connection.fetchrow(
                """SELECT version, base_system_prompt_cipher,
                          base_system_prompt_key_version
                   FROM persona_traits WHERE persona_id=$1""",
                current.persona_id,
            )
            assert saved is not None
            await connection.execute(
                """INSERT INTO personality_base_version
                       (persona_id, version, parent_version, tone,
                        system_prompt_cipher, system_prompt_key_version,
                        editor, reason)
                   VALUES ($1,$2,$3,$4,$5,$6,'user',$7)""",
                current.persona_id,
                int(saved["version"]),
                int(parent),
                body.tone,
                saved["base_system_prompt_cipher"],
                saved["base_system_prompt_key_version"],
                "user edit",
            )
            await connection.execute(
                "UPDATE character_bundle SET version=version+1 WHERE id=$1 AND owner_id=$2",
                character_id,
                owner_id,
            )
            await self._audit(
                connection,
                owner_id,
                character_id,
                "character.personality_updated",
                trace_id or uuid4(),
            )
            return await self._get(connection, owner_id, character_id)

    async def update_voice(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: VoiceUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as connection, connection.transaction():
            await connection.fetch(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c ON c.id=j.conversation_id
                WHERE c.character_id=$1 AND c.owner_id=$2 AND j.state IN ('queued','running'))""",
                character_id,
                owner_id,
            ):
                raise CharacterConflict("conversation_busy")
            await connection.fetchval(
                "SELECT id FROM character_bundle WHERE id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            current = await self._get(connection, owner_id, character_id)
            if current.version != body.expected_version:
                if (
                    current.version == body.expected_version + 1
                    and current.voice.provider_id == body.provider_id
                    and current.voice.voice == body.voice
                    and current.voice.style == body.style
                ):
                    return current
                raise CharacterConflict("character_version_conflict")
            if body.provider_id is not None:
                provider = await connection.fetchrow(
                    "SELECT enabled, capabilities FROM provider WHERE id=$1 AND owner_id=$2 FOR SHARE",
                    body.provider_id,
                    owner_id,
                )
                if (
                    provider is None
                    or not provider["enabled"]
                    or "tts" not in provider["capabilities"]
                ):
                    raise CharacterConflict("voice_source_unavailable")
            elif body.voice is not None or body.style is not None:
                raise CharacterConflict("voice_source_required")
            await connection.execute(
                """UPDATE character_bundle
                SET provider_id=$3, voice=$4, voice_style=$5, version=version+1
                WHERE id=$1 AND owner_id=$2""",
                character_id,
                owner_id,
                body.provider_id,
                body.voice,
                body.style,
            )
            await self._audit(
                connection,
                owner_id,
                character_id,
                "character.voice_updated",
                trace_id or uuid4(),
            )
            return await self._get(connection, owner_id, character_id)

    async def activate(
        self,
        owner_id: UUID,
        character_id: UUID,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        """Make the given character the single active character.

        Rebinds the single active conversation to the target character's
        persona/character pair. The character's conversation is created when it
        does not exist yet. Switching is rejected while either the current or
        the target conversation has queued/running jobs.
        """
        async with self.chat._connection() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(8162292)")
            bundle = await self._get(connection, owner_id, character_id)
            target = await connection.fetchrow(
                "SELECT id FROM conversation WHERE character_id=$1 AND owner_id=$2 FOR UPDATE",
                character_id,
                owner_id,
            )
            if target is None:
                # Every character owns its conversation; create it inactive first.
                target_id = uuid4()
                await connection.execute(
                    """INSERT INTO conversation(id,owner_id,persona_id,character_id,active)
                    VALUES($1,$2,$3,$4,false)""",
                    target_id,
                    owner_id,
                    bundle.persona_id,
                    character_id,
                )
            else:
                target_id = target["id"]
            current_active = await connection.fetchrow(
                "SELECT id FROM conversation WHERE owner_id=$1 AND active FOR UPDATE",
                owner_id,
            )
            busy = await connection.fetchval(
                """SELECT EXISTS(SELECT 1 FROM chat_job j JOIN conversation c ON c.id=j.conversation_id
                WHERE c.owner_id=$1 AND c.id = ANY($2::uuid[]) AND j.state IN ('queued','running'))""",
                owner_id,
                [target_id] + ([current_active["id"]] if current_active else []),
            )
            if busy:
                raise CharacterConflict("conversation_busy")
            if current_active is not None and current_active["id"] == target_id:
                return bundle
            if current_active is not None:
                await connection.execute(
                    "UPDATE conversation SET active=false, version=version+1 WHERE id=$1",
                    current_active["id"],
                )
            await connection.execute(
                "UPDATE conversation SET active=true, version=version+1 WHERE id=$1",
                target_id,
            )
            await self._audit(
                connection,
                owner_id,
                character_id,
                "character.activated",
                trace_id or uuid4(),
            )
            return bundle
