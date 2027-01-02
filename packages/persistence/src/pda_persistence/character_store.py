from __future__ import annotations

import builtins
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.characters import (
    ActiveCharacterMeta,
    ActiveCharacterState,
    CharacterActivate,
    CharacterBundle,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceUpdate,
    activation_request_hash,
    bundle_from_row,
)
from pda_persistence.chat import ChatMissing
from pda_persistence.postgres import PostgresChat
from pda_persistence.realtime import append_owner_event
from pda_persistence.schema import (
    active_character,
    auth_audit,
    character_activation,
    character_bundle,
    character_registration,
    chat_job,
    conversation,
    outbox,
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
                        select(
                            character_bundle,
                            persona.c.core_version,
                            persona_traits.c.tone,
                            persona_traits.c.base_system_prompt_cipher,
                            persona_traits.c.base_system_prompt_key_version,
                        )
                        .join(
                            persona,
                            persona.c.id == character_bundle.c.persona_id,
                        )
                        .join(
                            persona_traits,
                            persona_traits.c.persona_id == persona.c.id,
                        )
                        .where(character_bundle.c.owner_id == owner_id)
                        .order_by(character_bundle.c.name, character_bundle.c.id)
                    )
                )
                .mappings()
                .all()
            )
            return [
                bundle_from_row(
                    dict(row),
                    system_prompt=self.chat.personality_base(row, row["persona_id"]),
                )
                for row in rows
            ]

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

    async def _active_state(
        self, session: AsyncSession, owner_id: UUID
    ) -> ActiveCharacterState:
        row = (
            (
                await session.execute(
                    select(
                        active_character.c.character_id,
                        active_character.c.bundle_version,
                        active_character.c.generation_id,
                        active_character.c.epoch,
                        active_character.c.version.label("active_version"),
                        active_character.c.updated_at,
                        character_bundle.c.id,
                        character_bundle.c.name,
                        character_bundle.c.version,
                        character_bundle.c.persona_id,
                        character_bundle.c.model_id,
                        character_bundle.c.rig_path,
                        character_bundle.c.provider_id,
                        character_bundle.c.voice,
                        character_bundle.c.voice_style,
                        character_bundle.c.voice_style_description,
                        persona.c.core_version,
                        persona_traits.c.tone,
                        persona_traits.c.base_system_prompt_cipher,
                        persona_traits.c.base_system_prompt_key_version,
                    )
                    .join(
                        character_bundle,
                        (character_bundle.c.id == active_character.c.character_id)
                        & (character_bundle.c.owner_id == active_character.c.owner_id),
                    )
                    .join(persona, persona.c.id == character_bundle.c.persona_id)
                    .join(
                        persona_traits,
                        persona_traits.c.persona_id == persona.c.id,
                    )
                    .where(active_character.c.owner_id == owner_id)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise CharacterConflict("character_mapping_required")
        bundle = bundle_from_row(
            dict(row),
            system_prompt=self.chat.personality_base(row, row["persona_id"]),
        )
        return ActiveCharacterState(
            character=bundle,
            active=ActiveCharacterMeta(
                character_id=row["character_id"],
                bundle_version=int(row["bundle_version"]),
                generation_id=row["generation_id"],
                epoch=int(row["epoch"]),
                version=int(row["active_version"]),
                updated_at=row["updated_at"],
            ),
        )

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        async with self.chat._connection() as session:
            return await self._active_state(session, owner_id)

    async def active_generation_id(self, owner_id: UUID) -> UUID | None:
        """Return only the durable active generation without loading or decrypting."""
        async with self.chat._connection() as session:
            return await session.scalar(
                select(active_character.c.generation_id).where(
                    active_character.c.owner_id == owner_id
                )
            )

    async def active(self, owner_id: UUID) -> CharacterBundle:
        return (await self.active_state(owner_id)).character

    async def replay_activation(
        self, owner_id: UUID, idempotency_key: UUID, request_hash: bytes
    ) -> ActiveCharacterState | None:
        async with self.chat._connection() as session:
            prior_hash = await session.scalar(
                select(character_activation.c.request_hash).where(
                    character_activation.c.owner_id == owner_id,
                    character_activation.c.idempotency_key == idempotency_key,
                )
            )
            if prior_hash is None:
                return None
            if bytes(prior_hash) != request_hash:
                raise CharacterConflict("character_request_conflict")
            return await self._active_state(session, owner_id)

    async def _sync_active_bundle_version(
        self,
        session: AsyncSession,
        owner_id: UUID,
        character_id: UUID,
        version: int,
    ) -> None:
        await session.execute(
            update(active_character)
            .where(
                active_character.c.owner_id == owner_id,
                active_character.c.character_id == character_id,
            )
            .values(
                bundle_version=version,
                version=active_character.c.version + 1,
                updated_at=func.now(),
            )
        )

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
                    voice_style_description=body.voice_style_description,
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
            active_conversation = await session.scalar(
                select(conversation.c.id).where(
                    conversation.c.owner_id == owner_id,
                    conversation.c.active.is_(True),
                    conversation.c.character_id == character_id,
                )
            )
            if active_conversation is not None:
                await self.chat._ensure_active_character(
                    session, owner_id, character_id, datetime.now(UTC)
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
            # Serialize every character bundle mutation with create/activate so
            # conversation, bundle and active-character locks share one order.
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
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
            await self._sync_active_bundle_version(
                session, owner_id, character_id, body.expected_version + 1
            )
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
            # Serialize every character bundle mutation with create/activate so
            # conversation, bundle and active-character locks share one order.
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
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
            has_voice_style_description = (
                "voice_style_description" in body.model_fields_set
            )
            if current.version != body.expected_version:
                if (
                    current.version == body.expected_version + 1
                    and current.personality.tone == body.tone
                    and current.personality.system_prompt == body.system_prompt
                    and (
                        not has_voice_style_description
                        or current.voice.voice_style_description
                        == body.voice_style_description
                    )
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
            personality_values: dict[str, object] = {
                "version": character_bundle.c.version + 1
            }
            if has_voice_style_description:
                personality_values["voice_style_description"] = (
                    body.voice_style_description
                )
            await session.execute(
                update(character_bundle)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .values(**personality_values)
            )
            await self._sync_active_bundle_version(
                session, owner_id, character_id, current.version + 1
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
            # Serialize every character bundle mutation with create/activate so
            # conversation, bundle and active-character locks share one order.
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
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
            has_voice_style_description = (
                "voice_style_description" in body.model_fields_set
            )
            if current.version != body.expected_version:
                if (
                    current.version == body.expected_version + 1
                    and current.voice.provider_id == body.provider_id
                    and current.voice.voice == body.voice
                    and current.voice.style == body.style
                    and (
                        not has_voice_style_description
                        or current.voice.voice_style_description
                        == body.voice_style_description
                    )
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
            voice_values: dict[str, object] = {
                "provider_id": body.provider_id,
                "voice": body.voice,
                "voice_style": body.style,
                "version": character_bundle.c.version + 1,
            }
            if has_voice_style_description:
                voice_values["voice_style_description"] = body.voice_style_description
            await session.execute(
                update(character_bundle)
                .where(
                    character_bundle.c.id == character_id,
                    character_bundle.c.owner_id == owner_id,
                )
                .values(**voice_values)
            )
            await self._sync_active_bundle_version(
                session, owner_id, character_id, current.version + 1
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
        body: CharacterActivate,
        *,
        idempotency_key: UUID,
        trace_id: UUID | None = None,
        prevalidated_bundle_version: int | None = None,
        now: datetime | None = None,
    ) -> ActiveCharacterState:
        """Atomically switch the owner's single active character bundle.

        The active character row is the single writer source of truth. Every
        successful switch advances the durable epoch/generation, stops queued
        chat turns, requests cancellation for running turns without releasing
        their LLM slots, and emits non-sensitive durable events in the same
        transaction. A repeated idempotency key replays the durable state with
        no additional effects.
        """
        occurred_at = now or datetime.now(UTC)
        trace = trace_id or uuid4()
        request_hash = activation_request_hash(character_id, body)
        async with self.chat._connection() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
            prior_hash = await session.scalar(
                select(character_activation.c.request_hash).where(
                    character_activation.c.owner_id == owner_id,
                    character_activation.c.idempotency_key == idempotency_key,
                )
            )
            if prior_hash is not None:
                if bytes(prior_hash) != request_hash:
                    raise CharacterConflict("character_request_conflict")
                return await self._active_state(session, owner_id)
            active_row = (
                (
                    await session.execute(
                        select(active_character)
                        .where(active_character.c.owner_id == owner_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if active_row is None:
                # Legacy unmapped owners have no active_character row yet; the
                # first explicit activation binds it from version/epoch 1.
                if body.expected_version != 1 or body.expected_epoch != 1:
                    raise CharacterConflict("active_character_conflict")
            elif (
                int(active_row["version"]) != body.expected_version
                or int(active_row["epoch"]) != body.expected_epoch
            ):
                raise CharacterConflict("active_character_conflict")
            target_row = (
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
                            character_bundle.c.id == character_id,
                            character_bundle.c.owner_id == owner_id,
                        )
                        .with_for_update(of=character_bundle)
                    )
                )
                .mappings()
                .first()
            )
            if target_row is None:
                raise ChatMissing
            bundle = bundle_from_row(
                dict(target_row),
                system_prompt=self.chat.personality_base(
                    target_row, target_row["persona_id"]
                ),
            )
            if (
                body.expected_bundle_version is not None
                and bundle.version != body.expected_bundle_version
            ) or (
                prevalidated_bundle_version is not None
                and bundle.version != prevalidated_bundle_version
            ):
                raise CharacterConflict("character_version_conflict")
            target = (
                await session.execute(
                    select(
                        conversation.c.id,
                        conversation.c.event_sequence,
                    )
                    .where(
                        conversation.c.character_id == character_id,
                        conversation.c.owner_id == owner_id,
                    )
                    .order_by(
                        conversation.c.active.desc(),
                        conversation.c.created_at.desc(),
                    )
                    .limit(1)
                    .with_for_update()
                )
            ).first()
            if target is None:
                target_id = uuid4()
                target_event_seq = 0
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
                target_event_seq = int(target[1])
            current_active = (
                await session.execute(
                    select(conversation.c.id, conversation.c.version)
                    .where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(True),
                    )
                    .with_for_update()
                )
            ).first()
            previous = (
                None
                if active_row is None
                else {
                    "character_id": str(active_row["character_id"]),
                    "bundle_version": int(active_row["bundle_version"]),
                    "generation_id": str(active_row["generation_id"]),
                    "epoch": int(active_row["epoch"]),
                }
            )
            if (
                active_row is not None
                and current_active is not None
                and current_active[0] == target_id
                and active_row["character_id"] == character_id
                and int(active_row["bundle_version"]) == bundle.version
            ):
                await session.execute(
                    character_activation.insert().values(
                        owner_id=owner_id,
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        character_id=character_id,
                        bundle_version=bundle.version,
                        generation_id=active_row["generation_id"],
                        epoch=int(active_row["epoch"]),
                        active_version=int(active_row["version"]),
                        created_at=occurred_at,
                    )
                )
                return await self._active_state(session, owner_id)
            await self.chat.cancel_for_character_switch(
                session, owner_id, now=occurred_at, trace_id=trace
            )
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
            new_generation = uuid4()
            if active_row is None:
                new_epoch = 1
                new_version = 1
                await session.execute(
                    active_character.insert().values(
                        owner_id=owner_id,
                        character_id=character_id,
                        bundle_version=bundle.version,
                        generation_id=new_generation,
                        epoch=new_epoch,
                        version=new_version,
                        updated_at=occurred_at,
                    )
                )
            else:
                new_epoch = int(active_row["epoch"]) + 1
                new_version = int(active_row["version"]) + 1
                updated = await session.scalar(
                    update(active_character)
                    .where(
                        active_character.c.owner_id == owner_id,
                        active_character.c.version == body.expected_version,
                        active_character.c.epoch == body.expected_epoch,
                    )
                    .values(
                        character_id=character_id,
                        bundle_version=bundle.version,
                        generation_id=new_generation,
                        epoch=new_epoch,
                        version=new_version,
                        updated_at=occurred_at,
                    )
                    .returning(active_character.c.owner_id)
                )
                if updated is None:
                    raise CharacterConflict("active_character_conflict")
            payload = {
                "character_id": str(character_id),
                "bundle_version": bundle.version,
                "persona_id": str(bundle.persona_id),
                "generation_id": str(new_generation),
                "epoch": new_epoch,
                "active_version": new_version,
                "conversation_id": str(target_id),
                "event_seq": target_event_seq,
                "previous": previous,
            }
            await append_owner_event(
                session,
                owner_id,
                "character.changed",
                stream_id=owner_id,
                payload=payload,
                trace_id=trace,
                occurred_at=occurred_at,
            )
            await self.chat._append_conversation_changed(
                session,
                owner_id,
                target_id,
                now=occurred_at,
                trace_id=trace,
                event_seq=target_event_seq,
            )
            await session.execute(
                outbox.insert().values(
                    event_id=uuid4(),
                    owner_id=owner_id,
                    topic="character.changed",
                    entity_type="character",
                    entity_id=character_id,
                    payload=payload,
                    schema_version=1,
                    created_at=occurred_at,
                    trace_id=trace,
                )
            )
            await session.execute(
                character_activation.insert().values(
                    owner_id=owner_id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    character_id=character_id,
                    bundle_version=bundle.version,
                    generation_id=new_generation,
                    epoch=new_epoch,
                    active_version=new_version,
                    created_at=occurred_at,
                )
            )
            await self._audit(
                session,
                owner_id,
                character_id,
                "character.activated",
                trace,
            )
            return await self._active_state(session, owner_id)
