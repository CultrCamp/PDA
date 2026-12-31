"""Persistent character speech profiles (CSI-03, issue #46)."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.chat import ChatConflict, ChatMissing, ChatUnavailable
from pda_persistence.db import session_scope
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    character_speech_profile,
)
from pda_speech.profile import CharacterSpeechProfile, SpeechProfileUpdate
from pda_speech.registry import default_profile, profile_from_update

logger = logging.getLogger(__name__)


class SpeechProfileConflict(ChatConflict):
    """A speech profile mutation conflicts with the stored version."""


class SpeechProfileUnavailable(ChatUnavailable):
    """Speech profile persistence is unavailable."""


def _default_stored_profile(character_id: UUID) -> CharacterSpeechProfile:
    return default_profile(character_id).model_copy(update={"version": 0})


class PostgresSpeechProfiles:
    """Owner-fenced, optimistic-locked character speech profile store."""

    def __init__(
        self,
        session_factory,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = session_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise SpeechProfileUnavailable from None

    async def _require_character(
        self,
        session: AsyncSession,
        owner_id: UUID,
        character_id: UUID,
        *,
        lock: bool = False,
    ) -> None:
        statement = select(character_bundle.c.id).where(
            character_bundle.c.id == character_id,
            character_bundle.c.owner_id == owner_id,
        )
        if lock:
            statement = statement.with_for_update()
        if (await session.execute(statement)).first() is None:
            raise ChatMissing

    async def _get(
        self, session: AsyncSession, owner_id: UUID, character_id: UUID
    ) -> CharacterSpeechProfile:
        await self._require_character(session, owner_id, character_id)
        row = (
            (
                await session.execute(
                    select(character_speech_profile).where(
                        character_speech_profile.c.character_id == character_id,
                        character_speech_profile.c.owner_id == owner_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return _default_stored_profile(character_id)
        try:
            profile = CharacterSpeechProfile.model_validate(row["profile"])
            if profile.version != int(row["version"]) or profile.character_id != str(
                character_id
            ):
                raise ValueError("speech profile row does not match payload")
            return profile
        except ValidationError, ValueError:
            logger.warning(
                "speech_profile_corrupted character_id=%s version=%s",
                character_id,
                row["version"],
            )
            return default_profile(character_id).model_copy(
                update={"version": int(row["version"])}
            )

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterSpeechProfile:
        async with self._connection() as session:
            return await self._get(session, owner_id, character_id)

    async def update(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: SpeechProfileUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterSpeechProfile:
        async with self._connection() as session, session.begin():
            await self._require_character(session, owner_id, character_id, lock=True)
            row = (
                (
                    await session.execute(
                        select(character_speech_profile)
                        .where(
                            character_speech_profile.c.character_id == character_id,
                            character_speech_profile.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            current_version = int(row["version"]) if row is not None else 0
            if body.expected_version != current_version:
                raise SpeechProfileConflict("speech_profile_version_conflict")
            # Only the locked version column is authoritative for optimistic
            # concurrency; the stored JSONB payload is never parsed here so a
            # damaged row can be overwritten and recovered from the UI.
            current = default_profile(character_id).model_copy(
                update={"version": current_version}
            )
            updated = profile_from_update(current, body, updated_at=self._clock())
            values = {
                "owner_id": owner_id,
                "version": updated.version,
                "profile": updated.model_dump(mode="json"),
                "updated_at": updated.updated_at,
            }
            if row is None:
                await session.execute(
                    insert(character_speech_profile).values(
                        character_id=character_id, **values
                    )
                )
            else:
                await session.execute(
                    character_speech_profile.update()
                    .where(
                        character_speech_profile.c.character_id == character_id,
                        character_speech_profile.c.owner_id == owner_id,
                    )
                    .values(**values)
                )
            await session.execute(
                auth_audit.insert().values(
                    event="character.speech_profile_updated",
                    outcome="ok",
                    trace_id=trace_id or uuid4(),
                    occurred_at=func.clock_timestamp(),
                    actor_id=owner_id,
                    target_id=str(character_id),
                    status_code=200,
                )
            )
            return updated


class InMemorySpeechProfiles:
    """Process-local speech profile store with the same version contract."""

    def __init__(
        self,
        characters=None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._characters = characters
        self._clock = clock or (lambda: datetime.now(UTC))
        self.profiles: dict[tuple[UUID, UUID], CharacterSpeechProfile] = {}

    async def _require_character(self, owner_id: UUID, character_id: UUID) -> None:
        if self._characters is not None:
            await self._characters.get(owner_id, character_id)

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterSpeechProfile:
        await self._require_character(owner_id, character_id)
        stored = self.profiles.get((owner_id, character_id))
        if stored is None:
            return _default_stored_profile(character_id)
        return stored

    async def update(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: SpeechProfileUpdate,
        *,
        trace_id: UUID | None = None,
    ) -> CharacterSpeechProfile:
        del trace_id
        await self._require_character(owner_id, character_id)
        current = self.profiles.get((owner_id, character_id))
        current_version = current.version if current is not None else 0
        if body.expected_version != current_version:
            raise SpeechProfileConflict("speech_profile_version_conflict")
        if current is None:
            current = _default_stored_profile(character_id)
        updated = profile_from_update(current, body, updated_at=self._clock())
        self.profiles[(owner_id, character_id)] = updated
        return updated
