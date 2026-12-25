from __future__ import annotations

import builtins
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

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
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    character_registration,
    chat_job,
    conversation,
    owner,
    persona,
    persona_traits,
    personality_base_version,
    provider,
)


def _busy_jobs(character_id: UUID, owner_id: UUID):
    return exists(
        select(1)
        .select_from(chat_job)
        .join(conversation, conversation.c.id == chat_job.c.conversation_id)
        .where(
            conversation.c.character_id == character_id,
            conversation.c.owner_id == owner_id,
            chat_job.c.state.in_(("queued", "running")),
        )
    )


class PostgresCharacters:
    """Uses the chat transaction boundary, owner fencing and storage error model."""

    def __init__(self, chat: PostgresChat) -> None:
        self.chat = chat

    async def list(self, owner_id: UUID) -> builtins.list[CharacterBundle]:
        async with self.chat._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(character_bundle.c.id)
                        .where(character_bundle.c.owner_id == owner_id)
                        .order_by(character_bundle.c.name, character_bundle.c.id)
                    )
                )
                .scalars()
                .all()
            )
        return [await self.get(owner_id, character_id) for character_id in rows]

    async def _get(
        self, session: AsyncSession, owner_id: UUID, character_id: UUID
    ) -> CharacterBundle:
        row = (
            (
                await session.execute(
                    select(
                        character_bundle,
                        persona.c.core_version,
                        persona_traits.c.tone,
                        persona_traits.c.base_system_prompt_cipher,
                        persona_traits.c.base_system_prompt_key_version,
                    )
                    .join(persona, persona.c.id == character_bundle.c.persona_id)
                    .join(
                        persona_traits,
                        persona_traits.c.persona_id == persona.c.id,
                    )
                    .where(
                        character_bundle.c.owner_id == owner_id,
                        character_bundle.c.id == character_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ChatMissing
        return bundle_from_row(
            dict(row),
            system_prompt=self.chat.personality_base(row, row["persona_id"]),
        )

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as session:
            return await self._get(session, owner_id, character_id)

    async def _audit(
        self,
        session: AsyncSession,
        owner_id: UUID,
        character_id: UUID,
        event: str,
        trace_id: UUID,
    ) -> None:
        await session.execute(
            auth_audit.insert().values(
                event=event,
                outcome="ok",
                trace_id=trace_id,
                occurred_at=func.clock_timestamp(),
                actor_id=owner_id,
                target_id=str(character_id),
                status_code=200,
            )
        )

    async def active(self, owner_id: UUID) -> CharacterBundle:
        async with self.chat._connection() as session:
            character_id = await session.scalar(
                select(conversation.c.character_id).where(
                    conversation.c.owner_id == owner_id,
                    conversation.c.active.is_(True),
                )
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
        async with self.chat._connection() as session, session.begin():
            # Same bootstrap lock as legacy conversation provisioning, across processes.
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
            prior = (
                (
                    await session.execute(
                        select(
                            character_registration.c.character_id,
                            character_registration.c.request_hash,
                        ).where(
                            character_registration.c.owner_id == owner_id,
                            character_registration.c.idempotency_key == request_key,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if prior is not None:
                if prior["request_hash"] != request_hash:
                    raise CharacterConflict("character_request_conflict")
                return await self._get(session, owner_id, prior["character_id"])

            if not await session.scalar(
                select(exists(select(1).where(owner.c.id == owner_id)))
            ):
                raise ChatMissing
            if body.provider_id is not None:
                provider_row = (
                    (
                        await session.execute(
                            select(provider.c.enabled, provider.c.capabilities)
                            .where(
                                provider.c.id == body.provider_id,
                                provider.c.owner_id == owner_id,
                            )
                            .with_for_update(read=True)
                        )
                    )
                    .mappings()
                    .first()
                )
                if (
                    provider_row is None
                    or not provider_row["enabled"]
                    or "tts" not in provider_row["capabilities"]
                ):
                    raise CharacterConflict("voice_source_unavailable")
            elif body.voice is not None or body.style is not None:
                raise CharacterConflict("voice_source_required")
            persona_id = body.legacy_persona_id
            if persona_id is not None:
                legacy = (
                    (
                        await session.execute(
                            select(
                                persona.c.id,
                                persona.c.name,
                                persona.c.core_version,
                                persona_traits.c.tone,
                                persona_traits.c.base_system_prompt_cipher,
                                persona_traits.c.base_system_prompt_key_version,
                            )
                            .join(
                                persona_traits,
                                persona_traits.c.persona_id == persona.c.id,
                            )
                            .where(
                                persona.c.id == persona_id,
                                persona.c.owner_id == owner_id,
                            )
                            .with_for_update(of=persona)
                        )
                    )
                    .mappings()
                    .first()
                )
                if legacy is None:
                    raise ChatMissing
                if legacy["core_version"] != 1 or legacy["tone"] != body.tone:
                    raise CharacterConflict("legacy_personality_mismatch")
                if await session.scalar(
                    select(
                        exists(
                            select(1).where(character_bundle.c.persona_id == persona_id)
                        )
                    )
                ):
                    raise CharacterConflict("persona_already_bound")
                if (
                    legacy["base_system_prompt_cipher"] is not None
                    and self.chat.personality_base(legacy, persona_id)
                    != body.system_prompt
                ):
                    raise CharacterConflict("legacy_personality_mismatch")
                # Never reassign work which may already have an external effect.
                await session.execute(
                    select(conversation.c.id)
                    .where(conversation.c.persona_id == persona_id)
                    .with_for_update()
                )
                if await session.scalar(
                    select(
                        exists(
                            select(1)
                            .select_from(chat_job)
                            .join(
                                conversation,
                                conversation.c.id == chat_job.c.conversation_id,
                            )
                            .where(
                                conversation.c.persona_id == persona_id,
                                chat_job.c.state.in_(("queued", "running")),
                            )
                        )
                    )
                ):
                    raise CharacterConflict("conversation_busy")
            else:
                persona_id = uuid4()
                await session.execute(
                    persona.insert().values(
                        id=persona_id,
                        owner_id=owner_id,
                        name=body.name,
                        core_version=1,
                    )
                )
                await session.execute(
                    persona_traits.insert().values(
                        persona_id=persona_id, tone=body.tone
                    )
                )
            await self.chat.write_personality_base(
                session, persona_id, body.system_prompt, initial_only=True
            )
            traits = (
                (
                    await session.execute(
                        select(
                            persona_traits.c.version,
                            persona_traits.c.tone,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                        ).where(persona_traits.c.persona_id == persona_id)
                    )
                )
                .mappings()
                .first()
            )
            assert traits is not None
            base_statement = (
                insert(personality_base_version)
                .values(
                    persona_id=persona_id,
                    version=int(traits["version"]),
                    parent_version=None,
                    tone=traits["tone"],
                    system_prompt_cipher=traits["base_system_prompt_cipher"],
                    system_prompt_key_version=traits["base_system_prompt_key_version"],
                    editor="initial" if int(traits["version"]) == 1 else "user",
                    reason=(
                        "initial"
                        if int(traits["version"]) == 1
                        else "migrated current base"
                    ),
                )
                .on_conflict_do_nothing(index_elements=["persona_id", "version"])
            )
            await session.execute(base_statement)
            await session.execute(
                character_bundle.insert().values(
                    id=character_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    name=body.name,
                    model_id=body.model_id,
                    rig_path=body.rig_path or f"/models/{body.model_id}/rig.json",
                    provider_id=body.provider_id,
                    voice=body.voice,
                    voice_style=body.style,
                )
            )
            if body.legacy_persona_id is not None:
                await session.execute(
                    update(conversation)
                    .where(conversation.c.persona_id == persona_id)
                    .values(character_id=character_id)
                )
            elif not await session.scalar(
                select(exists(select(1).where(conversation.c.owner_id == owner_id)))
            ):
                await session.execute(
                    conversation.insert().values(
                        id=uuid4(),
                        owner_id=owner_id,
                        persona_id=persona_id,
                        character_id=character_id,
                    )
                )
            await session.execute(
                character_registration.insert().values(
                    owner_id=owner_id,
                    idempotency_key=request_key,
                    character_id=character_id,
                    request_hash=request_hash,
                )
            )
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.mapped"
                if body.legacy_persona_id is not None
                else "character.created",
                trace_id or uuid4(),
            )
            return await self._get(session, owner_id, character_id)

    async def update_model(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: ModelUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as session, session.begin():
            await session.execute(
                select(conversation.c.id)
                .where(
                    conversation.c.character_id == character_id,
                    conversation.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            if await session.scalar(select(_busy_jobs(character_id, owner_id))):
                raise CharacterConflict("conversation_busy")
            updated = await session.scalar(
                update(character_bundle)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                    character_bundle.c.version == body.expected_version,
                )
                .values(
                    model_id=body.model_id,
                    rig_path=body.rig_path,
                    version=character_bundle.c.version + 1,
                )
                .returning(character_bundle.c.id)
            )
            if updated is None:
                existing = await self._get(session, owner_id, character_id)
                if (
                    existing.version == body.expected_version + 1
                    and existing.live2d.model_id == body.model_id
                    and existing.live2d.rig_path == body.rig_path
                ):
                    return existing
                raise CharacterConflict("character_version_conflict")
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.model_updated",
                trace_id or uuid4(),
            )
            return await self._get(session, owner_id, character_id)

    async def update_personality(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: PersonalityUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as session, session.begin():
            await session.execute(
                select(conversation.c.id)
                .where(
                    conversation.c.character_id == character_id,
                    conversation.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            if await session.scalar(select(_busy_jobs(character_id, owner_id))):
                raise CharacterConflict("conversation_busy")
            await session.execute(
                select(character_bundle.c.id)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            current = await self._get(session, owner_id, character_id)
            if current.version != body.expected_version:
                if (
                    current.version == body.expected_version + 1
                    and current.personality.tone == body.tone
                    and current.personality.system_prompt == body.system_prompt
                ):
                    return current
                raise CharacterConflict("character_version_conflict")
            parent = await session.scalar(
                select(persona_traits.c.version)
                .where(persona_traits.c.persona_id == current.persona_id)
                .with_for_update()
            )
            assert parent is not None
            await session.execute(
                update(persona_traits)
                .where(persona_traits.c.persona_id == current.persona_id)
                .values(
                    tone=body.tone,
                    version=persona_traits.c.version + 1,
                )
            )
            await self.chat.write_personality_base(
                session, current.persona_id, body.system_prompt
            )
            saved = (
                (
                    await session.execute(
                        select(
                            persona_traits.c.version,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                        ).where(persona_traits.c.persona_id == current.persona_id)
                    )
                )
                .mappings()
                .first()
            )
            assert saved is not None
            await session.execute(
                personality_base_version.insert().values(
                    persona_id=current.persona_id,
                    version=int(saved["version"]),
                    parent_version=int(parent),
                    tone=body.tone,
                    system_prompt_cipher=saved["base_system_prompt_cipher"],
                    system_prompt_key_version=saved["base_system_prompt_key_version"],
                    editor="user",
                    reason="user edit",
                )
            )
            await session.execute(
                update(character_bundle)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .values(version=character_bundle.c.version + 1)
            )
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.personality_updated",
                trace_id or uuid4(),
            )
            return await self._get(session, owner_id, character_id)

    async def update_voice(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: VoiceUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterBundle:
        async with self.chat._connection() as session, session.begin():
            await session.execute(
                select(conversation.c.id)
                .where(
                    conversation.c.character_id == character_id,
                    conversation.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            if await session.scalar(select(_busy_jobs(character_id, owner_id))):
                raise CharacterConflict("conversation_busy")
            await session.execute(
                select(character_bundle.c.id)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            current = await self._get(session, owner_id, character_id)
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
                provider_row = (
                    (
                        await session.execute(
                            select(provider.c.enabled, provider.c.capabilities)
                            .where(
                                provider.c.id == body.provider_id,
                                provider.c.owner_id == owner_id,
                            )
                            .with_for_update(read=True)
                        )
                    )
                    .mappings()
                    .first()
                )
                if (
                    provider_row is None
                    or not provider_row["enabled"]
                    or "tts" not in provider_row["capabilities"]
                ):
                    raise CharacterConflict("voice_source_unavailable")
            elif body.voice is not None or body.style is not None:
                raise CharacterConflict("voice_source_required")
            await session.execute(
                update(character_bundle)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .values(
                    provider_id=body.provider_id,
                    voice=body.voice,
                    voice_style=body.style,
                    version=character_bundle.c.version + 1,
                )
            )
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.voice_updated",
                trace_id or uuid4(),
            )
            return await self._get(session, owner_id, character_id)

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
        async with self.chat._connection() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
            bundle = await self._get(session, owner_id, character_id)
            target = (
                await session.execute(
                    select(conversation.c.id)
                    .where(
                        conversation.c.character_id == character_id,
                        conversation.c.owner_id == owner_id,
                    )
                    .with_for_update()
                )
            ).first()
            if target is None:
                # Every character owns its conversation; create it inactive first.
                target_id = uuid4()
                await session.execute(
                    conversation.insert().values(
                        id=target_id,
                        owner_id=owner_id,
                        persona_id=bundle.persona_id,
                        character_id=character_id,
                        active=False,
                    )
                )
            else:
                target_id = target[0]
            current_active = (
                await session.execute(
                    select(conversation.c.id)
                    .where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(True),
                    )
                    .with_for_update()
                )
            ).first()
            target_ids = [target_id] + ([current_active[0]] if current_active else [])
            busy = await session.scalar(
                select(
                    exists(
                        select(1)
                        .select_from(chat_job)
                        .join(
                            conversation,
                            conversation.c.id == chat_job.c.conversation_id,
                        )
                        .where(
                            conversation.c.owner_id == owner_id,
                            conversation.c.id.in_(target_ids),
                            chat_job.c.state.in_(("queued", "running")),
                        )
                    )
                )
            )
            if busy:
                raise CharacterConflict("conversation_busy")
            if current_active is not None and current_active[0] == target_id:
                return bundle
            if current_active is not None:
                await session.execute(
                    update(conversation)
                    .where(conversation.c.id == current_active[0])
                    .values(
                        active=False,
                        version=conversation.c.version + 1,
                    )
                )
            await session.execute(
                update(conversation)
                .where(conversation.c.id == target_id)
                .values(active=True, version=conversation.c.version + 1)
            )
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.activated",
                trace_id or uuid4(),
            )
            return bundle
