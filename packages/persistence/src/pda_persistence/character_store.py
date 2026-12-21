from __future__ import annotations

import builtins
from uuid import UUID, uuid4

from pda_persistence.characters import CharacterBundle, CharacterCreate, ModelUpdate
from pda_persistence.chat import ChatConflict, ChatMissing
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

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as connection:
            row = await connection.fetchrow(
                """SELECT b.*, p.core_version, t.tone FROM character_bundle b
                JOIN persona p ON p.id=b.persona_id JOIN persona_traits t ON t.persona_id=p.id
                WHERE b.owner_id=$1 AND b.id=$2""",
                owner_id,
                character_id,
            )
        if row is None:
            raise ChatMissing
        return CharacterBundle(
            id=row["id"],
            name=row["name"],
            version=row["version"],
            persona_id=row["persona_id"],
            live2d={
                "character_id": character_id,
                "model_id": row["model_id"],
                "rig_path": row["rig_path"],
            },
            personality={
                "character_id": character_id,
                "core_version": row["core_version"],
                "tone": row["tone"],
            },
            voice={
                "character_id": character_id,
                "provider_id": row["provider_id"],
                "voice": row["voice"],
            },
        )

    async def active(self, owner_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as connection:
            character_id = await connection.fetchval(
                "SELECT character_id FROM conversation WHERE owner_id=$1 AND active",
                owner_id,
            )
        if character_id is None:
            raise ChatConflict("character_mapping_required")
        return await self.get(owner_id, character_id)

    async def create(self, owner_id: UUID, body: CharacterCreate) -> CharacterBundle:
        character_id = uuid4()
        async with self.chat._connection() as connection, connection.transaction():
            # Same bootstrap lock as legacy conversation provisioning, across processes.
            await connection.execute("SELECT pg_advisory_xact_lock(8162292)")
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
                    raise ChatConflict("voice_source_unavailable")
            elif body.voice is not None:
                raise ChatConflict("voice_source_required")
            persona_id = body.legacy_persona_id
            if persona_id is not None:
                legacy = await connection.fetchrow(
                    """SELECT p.id, p.name, p.core_version, t.tone FROM persona p
                    JOIN persona_traits t ON t.persona_id=p.id WHERE p.id=$1 AND p.owner_id=$2 FOR UPDATE OF p""",
                    persona_id,
                    owner_id,
                )
                if legacy is None:
                    raise ChatMissing
                if legacy["core_version"] != 1 or legacy["tone"] != body.tone:
                    raise ChatConflict("legacy_personality_mismatch")
                if await connection.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM character_bundle WHERE persona_id=$1)",
                    persona_id,
                ):
                    raise ChatConflict("persona_already_bound")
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
                    raise ChatConflict("conversation_busy")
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
            await connection.execute(
                """INSERT INTO character_bundle(id,owner_id,persona_id,name,model_id,rig_path,provider_id,voice)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8)""",
                character_id,
                owner_id,
                persona_id,
                body.name,
                body.model_id,
                f"/models/{body.model_id}/rig.json",
                body.provider_id,
                body.voice,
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
        return await self.get(owner_id, character_id)

    async def update_model(
        self, owner_id: UUID, character_id: UUID, body: ModelUpdate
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
                raise ChatConflict("conversation_busy")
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
                raise ChatConflict("character_version_conflict")
        return await self.get(owner_id, character_id)
