from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_logging import LogLevel, get_logger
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
from pda_persistence.db import session_scope
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    chat_job,
    conversation,
    persona_traits,
    personality_base_version,
    personality_calibration,
    personality_state,
    personality_version,
)


def _row_traits(row) -> PersonalityTraits:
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


PERSONALITY_STATE_CHANGE_EVENT = "personality.state.changed"
PERSONALITY_APPLY_SKIPPED_EVENT = "personality.apply.skipped"
PERSONALITY_COMMIT_BOUNDARY = "transaction_commit"
_TRIGGER_BY_EDITOR: dict[str, str] = {
    "user": "user_edit",
    "experience": "experience",
    "neutral_calibration": "neutral_calibration",
}
_SAFE_TRIGGERS = frozenset(
    {"user_edit", "experience", "neutral_calibration", "restore", "unknown"}
)
_SAFE_COMMIT_BOUNDARIES = frozenset(
    {"transaction_commit", "turn_commit", "temporary"}
)
_TRAIT_COLLECTION_FIELDS = ("tone_tags", "tastes", "habits")
_RELATIONSHIP_FIELDS = ("warmth", "playfulness", "formality")
_PERSONALITY_SKIP_REASONS = frozenset(
    {
        "not_owner",
        "duplicate",
        "temporary",
        "clamped",
        "character_missing",
        "persona_missing",
        "no_change",
        "not_eligible",
    }
)
_PERSONALITY_LOGGER = get_logger("personality")


@dataclass(frozen=True, slots=True)
class PersonalityStateChange:
    previous_values: dict[str, object]
    new_values: dict[str, object]
    trigger: str
    state_version: int
    commit_boundary: str = PERSONALITY_COMMIT_BOUNDARY


def _text_change_metadata(
    value: str, *, previous_length: int | None = None
) -> dict[str, object]:
    metadata: dict[str, object] = {"changed": True, "length": len(value)}
    if previous_length is not None:
        metadata["length_delta"] = len(value) - previous_length
    return metadata


def _collection_change_metadata(
    values: tuple[str, ...], *, previous_count: int | None = None
) -> dict[str, object]:
    metadata: dict[str, object] = {"changed": True, "count": len(values)}
    if previous_count is not None:
        metadata["count_delta"] = len(values) - previous_count
    return metadata


def personality_traits_delta(
    previous: PersonalityTraits, current: PersonalityTraits
) -> tuple[dict[str, object], dict[str, object]]:
    """Return delta-only safe values for changed mutable trait fields.

    Numeric relationship fields keep their values. Free-text trait collections
    are represented only by change metadata and item counts, never by the raw
    labels, so conversation-derived text never reaches log output.
    """
    previous_values: dict[str, object] = {}
    new_values: dict[str, object] = {}
    for name in _TRAIT_COLLECTION_FIELDS:
        before = tuple(getattr(previous, name))
        after = tuple(getattr(current, name))
        if before == after:
            continue
        previous_values[name] = _collection_change_metadata(before)
        new_values[name] = _collection_change_metadata(
            after, previous_count=len(before)
        )
    for name in _RELATIONSHIP_FIELDS:
        before = round(float(getattr(previous.relationship, name)), 6)
        after = round(float(getattr(current.relationship, name)), 6)
        if before == after:
            continue
        previous_values[name] = before
        new_values[name] = after
    return previous_values, new_values


def personality_base_delta(
    previous_tone: str,
    previous_system_prompt: str,
    tone: str,
    system_prompt: str,
) -> tuple[dict[str, object], dict[str, object]]:
    """Return delta-only safe metadata for changed base tone and prompt fields.

    The raw tone and system prompt text are never included in the returned
    values; only change flags and lengths are exposed.
    """
    previous_values: dict[str, object] = {}
    new_values: dict[str, object] = {}
    if previous_tone != tone:
        previous_values["tone"] = _text_change_metadata(previous_tone)
        new_values["tone"] = _text_change_metadata(
            tone, previous_length=len(previous_tone)
        )
    if previous_system_prompt != system_prompt:
        previous_values["system_prompt"] = _text_change_metadata(previous_system_prompt)
        new_values["system_prompt"] = _text_change_metadata(
            system_prompt, previous_length=len(previous_system_prompt)
        )
    return previous_values, new_values


def _personality_trigger(editor: str, *, restored: bool = False) -> str:
    if restored:
        return "restore"
    trigger = _TRIGGER_BY_EDITOR.get(editor, "unknown")
    return trigger if trigger in _SAFE_TRIGGERS else "unknown"


def emit_personality_state_changed(
    previous_values: dict[str, object],
    new_values: dict[str, object],
    *,
    trigger: str,
    state_version: int,
    commit_boundary: str = PERSONALITY_COMMIT_BOUNDARY,
    temporary: bool = False,
) -> None:
    """Emit one delta-only ``personality.state.changed`` event.

    No-op changes (``changed_field_count == 0``) are emitted only at ``debug``
    with ``outcome="noop"`` and ``reason="no_state_change"``. Temporary or
    ephemeral changes are never emitted.
    """
    if temporary:
        return
    safe_trigger = trigger if trigger in _SAFE_TRIGGERS else "unknown"
    safe_boundary = (
        commit_boundary
        if commit_boundary in _SAFE_COMMIT_BOUNDARIES
        else "unknown"
    )
    changed_field_count = len(previous_values)
    fields: dict[str, object] = {
        "previous_values": dict(previous_values),
        "new_values": dict(new_values),
        "changed_field_count": changed_field_count,
        "trigger": safe_trigger,
        "state_version": int(state_version),
        "commit_boundary": safe_boundary,
    }
    try:
        if changed_field_count > 0:
            _PERSONALITY_LOGGER.emit(
                PERSONALITY_STATE_CHANGE_EVENT,
                level=LogLevel.INFO,
                message="personality state changed",
                outcome="ok",
                fields=fields,
            )
            return
        _PERSONALITY_LOGGER.emit(
            PERSONALITY_STATE_CHANGE_EVENT,
            level=LogLevel.DEBUG,
            message="personality state unchanged",
            outcome="noop",
            reason="no_state_change",
            fields=fields,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break persistence
        return


def emit_personality_apply_skipped(
    *,
    reason: str,
    trigger: str = "experience",
    state_version: int = 0,
    clamped: bool = False,
    temporary: bool = False,
) -> None:
    """Emit a bounded personality skip/denied outcome without raw text.

    Raw prompts, trait labels, experience suggestions and conversation text
    are never accepted by this function or written to log fields.
    """

    safe_reason = reason if reason in _PERSONALITY_SKIP_REASONS else "unknown"
    safe_trigger = trigger if trigger in _SAFE_TRIGGERS else "unknown"
    safe_version = (
        max(0, state_version)
        if isinstance(state_version, int) and not isinstance(state_version, bool)
        else 0
    )
    if safe_reason == "not_owner":
        outcome = "denied"
    elif safe_reason in {"character_missing", "persona_missing"}:
        outcome = "failed"
    elif safe_reason == "clamped":
        outcome = "clamped"
    else:
        outcome = "skipped"
    if outcome in {"denied", "failed"}:
        level = LogLevel.WARNING
    elif safe_reason in {"temporary", "no_change"}:
        level = LogLevel.TRACE
    else:
        level = LogLevel.INFO
    fields: dict[str, object] = {
        "reason": safe_reason,
        "trigger": safe_trigger,
        "state_version": safe_version,
        "clamped": bool(clamped or safe_reason == "clamped"),
        "commit_boundary": "temporary" if temporary else "turn_commit",
    }
    try:
        _PERSONALITY_LOGGER.emit(
            PERSONALITY_APPLY_SKIPPED_EVENT,
            level=level,
            message="personality apply skipped",
            outcome=outcome,
            reason=safe_reason,
            fields=fields,
            trace={} if temporary else None,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break persistence
        return


class PostgresPersonalityStore:
    """Versioned mutable traits, user-owned base history and neutral calibration."""

    def __init__(
        self,
        session_factory,
        chat: PostgresChat,
        *,
        clock=None,
    ) -> None:
        self._sessions = session_factory
        self._chat = chat
        self._cipher = chat._cipher
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except (
            SQLAlchemyError,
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
        session: AsyncSession,
        owner_id: UUID,
        character_id: UUID,
        *,
        lock: bool = False,
        emit_missing: bool = False,
    ) -> tuple[UUID, int]:
        statement = select(
            character_bundle.c.persona_id, character_bundle.c.version
        ).where(
            character_bundle.c.id == character_id,
            character_bundle.c.owner_id == owner_id,
        )
        if lock:
            statement = statement.with_for_update()
        row = (await session.execute(statement)).mappings().first()
        if row is None:
            if emit_missing:
                emit_personality_apply_skipped(reason="character_missing")
            raise PersonalityConflict("character_missing")
        return row["persona_id"], int(row["version"])

    async def _ensure_state(
        self, session: AsyncSession, persona_id: UUID, now: datetime
    ) -> None:
        found = await session.scalar(
            select(personality_state.c.persona_id).where(
                personality_state.c.persona_id == persona_id
            )
        )
        if found is not None:
            return
        await session.execute(
            insert(personality_version)
            .values(
                id=uuid4(),
                persona_id=persona_id,
                version=1,
                parent_version=None,
                editor="user",
                reason="initial",
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=["persona_id", "version"])
        )
        await session.execute(
            insert(personality_state)
            .values(persona_id=persona_id, version=1, updated_at=now)
            .on_conflict_do_nothing(index_elements=["persona_id"])
        )

    async def _ensure_base(
        self,
        session: AsyncSession,
        persona_id: UUID,
        now: datetime,
        *,
        emit_missing: bool = False,
    ) -> None:
        traits = (
            (
                await session.execute(
                    select(
                        persona_traits.c.tone,
                        persona_traits.c.base_system_prompt_cipher,
                        persona_traits.c.base_system_prompt_key_version,
                        persona_traits.c.version,
                    ).where(persona_traits.c.persona_id == persona_id)
                )
            )
            .mappings()
            .first()
        )
        if traits is None:
            if emit_missing:
                emit_personality_apply_skipped(reason="persona_missing")
            raise PersonalityConflict("persona_missing")
        await session.execute(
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
                created_at=now,
            )
            .on_conflict_do_nothing(index_elements=["persona_id", "version"])
        )

    def _state_from_row(self, row) -> PersonalityState:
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
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(session, owner_id, character_id)
            await self._ensure_state(session, persona_id, now)
            row = (
                (
                    await session.execute(
                        select(personality_state).where(
                            personality_state.c.persona_id == persona_id
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
            return self._state_from_row(row)

    def _version_from_row(self, row) -> PersonalityVersion:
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
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(session, owner_id, character_id)
            await self._ensure_state(session, persona_id, now)
            rows = (
                (
                    await session.execute(
                        select(personality_version)
                        .where(personality_version.c.persona_id == persona_id)
                        .order_by(personality_version.c.version.desc())
                        .limit(bounded)
                    )
                )
                .mappings()
                .all()
            )
        return [self._version_from_row(row) for row in rows]

    async def version(
        self, owner_id: UUID, character_id: UUID, version: int
    ) -> PersonalityVersion | None:
        now = self._clock()
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(session, owner_id, character_id)
            await self._ensure_state(session, persona_id, now)
            row = (
                (
                    await session.execute(
                        select(personality_version).where(
                            personality_version.c.persona_id == persona_id,
                            personality_version.c.version == version,
                        )
                    )
                )
                .mappings()
                .first()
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
        temporary: bool = False,
    ) -> PersonalityState:
        change: PersonalityStateChange | None = None
        result: PersonalityState | None = None
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(
                session, owner_id, character_id, emit_missing=True
            )
            await self._ensure_state(session, persona_id, now)
            row = (
                (
                    await session.execute(
                        select(personality_state)
                        .where(personality_state.c.persona_id == persona_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
            current = self._state_from_row(row)
            if current.version != expected_version:
                if current.version == expected_version + 1 and current.traits == traits:
                    # Idempotent replay of an already committed update: no new
                    # commit happened, so no state change event is emitted.
                    emit_personality_apply_skipped(
                        reason="duplicate",
                        trigger=_personality_trigger(editor),
                        state_version=current.version,
                    )
                    return current
                raise PersonalityConflict("personality_version_conflict")
            new_version = current.version + 1
            await session.execute(
                personality_version.insert().values(
                    id=uuid4(),
                    persona_id=persona_id,
                    version=new_version,
                    parent_version=current.version,
                    tone_tags=list(traits.tone_tags),
                    tastes=list(traits.tastes),
                    habits=list(traits.habits),
                    relationship_warmth=traits.relationship.warmth,
                    relationship_playfulness=traits.relationship.playfulness,
                    relationship_formality=traits.relationship.formality,
                    editor=editor,
                    reason=reason,
                    created_at=now,
                )
            )
            updated = (
                (
                    await session.execute(
                        update(personality_state)
                        .where(personality_state.c.persona_id == persona_id)
                        .values(
                            version=new_version,
                            tone_tags=list(traits.tone_tags),
                            tastes=list(traits.tastes),
                            habits=list(traits.habits),
                            relationship_warmth=traits.relationship.warmth,
                            relationship_playfulness=traits.relationship.playfulness,
                            relationship_formality=traits.relationship.formality,
                            updated_at=now,
                        )
                        .returning(personality_state)
                    )
                )
                .mappings()
                .first()
            )
            assert updated is not None
            result = self._state_from_row(updated)
            previous_values, new_values = personality_traits_delta(
                current.traits, traits
            )
            change = PersonalityStateChange(
                previous_values=previous_values,
                new_values=new_values,
                trigger=_personality_trigger(
                    editor, restored=reason.startswith("restored from ")
                ),
                state_version=new_version,
            )
        assert result is not None and change is not None
        emit_personality_state_changed(
            change.previous_values,
            change.new_values,
            trigger=change.trigger,
            state_version=change.state_version,
            commit_boundary=change.commit_boundary,
            temporary=temporary,
        )
        return result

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
        temporary: bool = False,
    ) -> tuple[PersonalityState, bool]:
        change: PersonalityStateChange | None = None
        result: PersonalityState | None = None
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(
                session, owner_id, character_id, emit_missing=True
            )
            await self._ensure_state(session, persona_id, now)
            row = (
                (
                    await session.execute(
                        select(personality_state)
                        .where(personality_state.c.persona_id == persona_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
            current = self._state_from_row(row)
            duplicate = await session.scalar(
                select(
                    exists(
                        select(1).where(
                            personality_version.c.source_event_id == event_id
                        )
                    )
                )
            )
            if duplicate:
                # Duplicate replay does not commit a new state change. The
                # engine layer emits the single ``duplicate`` skip event.
                return current, False
            if current.version != expected_version:
                raise PersonalityConflict("personality_version_conflict")
            new_version = current.version + 1
            await session.execute(
                personality_version.insert().values(
                    id=uuid4(),
                    persona_id=persona_id,
                    version=new_version,
                    parent_version=current.version,
                    tone_tags=list(traits.tone_tags),
                    tastes=list(traits.tastes),
                    habits=list(traits.habits),
                    relationship_warmth=traits.relationship.warmth,
                    relationship_playfulness=traits.relationship.playfulness,
                    relationship_formality=traits.relationship.formality,
                    editor="experience",
                    reason=reason,
                    source_event_id=event_id,
                    created_at=now,
                )
            )
            updated = (
                (
                    await session.execute(
                        update(personality_state)
                        .where(personality_state.c.persona_id == persona_id)
                        .values(
                            version=new_version,
                            tone_tags=list(traits.tone_tags),
                            tastes=list(traits.tastes),
                            habits=list(traits.habits),
                            relationship_warmth=traits.relationship.warmth,
                            relationship_playfulness=traits.relationship.playfulness,
                            relationship_formality=traits.relationship.formality,
                            window_started_at=window_started_at,
                            window_warmth_delta=float(window_delta.get("warmth", 0.0)),
                            window_playfulness_delta=float(
                                window_delta.get("playfulness", 0.0)
                            ),
                            window_formality_delta=float(
                                window_delta.get("formality", 0.0)
                            ),
                            updated_at=now,
                        )
                        .returning(personality_state)
                    )
                )
                .mappings()
                .first()
            )
            assert updated is not None
            result = self._state_from_row(updated)
            previous_values, new_values = personality_traits_delta(
                current.traits, traits
            )
            change = PersonalityStateChange(
                previous_values=previous_values,
                new_values=new_values,
                trigger="experience",
                state_version=new_version,
            )
        assert result is not None and change is not None
        emit_personality_state_changed(
            change.previous_values,
            change.new_values,
            trigger=change.trigger,
            state_version=change.state_version,
            commit_boundary=change.commit_boundary,
            temporary=temporary,
        )
        return result, True

    def _decrypt_base(
        self, persona_id: UUID, cipher: bytes | None, key_version: int | None
    ) -> str:
        if cipher is None:
            return ""
        assert key_version is not None
        return self._cipher.decrypt(
            cipher, key_version, b"persona-system-prompt:" + persona_id.bytes
        )

    def _base_from_row(self, row) -> BasePersonalityVersion:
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
        async with self._connection() as session, session.begin():
            persona_id, _ = await self._persona(session, owner_id, character_id)
            await self._ensure_base(session, persona_id, now)
            rows = (
                (
                    await session.execute(
                        select(personality_base_version)
                        .where(personality_base_version.c.persona_id == persona_id)
                        .order_by(personality_base_version.c.version.desc())
                        .limit(bounded)
                    )
                )
                .mappings()
                .all()
            )
        return [self._base_from_row(row) for row in rows]

    async def _write_base(
        self,
        session: AsyncSession,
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
        emit_missing: bool = False,
    ) -> tuple[BasePersonalityVersion, PersonalityStateChange]:
        await self._ensure_base(
            session, persona_id, now, emit_missing=emit_missing
        )
        traits = (
            (
                await session.execute(
                    select(
                        persona_traits.c.tone,
                        persona_traits.c.version,
                        persona_traits.c.base_system_prompt_cipher,
                        persona_traits.c.base_system_prompt_key_version,
                    )
                    .where(persona_traits.c.persona_id == persona_id)
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if traits is None:
            raise PersonalityConflict("persona_missing")
        parent_version = int(traits["version"])
        previous_tone = str(traits["tone"])
        previous_prompt = self._decrypt_base(
            persona_id,
            traits["base_system_prompt_cipher"],
            traits["base_system_prompt_key_version"],
        )
        new_version = parent_version + 1
        await self._chat.write_personality_base(session, persona_id, system_prompt)
        await session.execute(
            update(persona_traits)
            .where(persona_traits.c.persona_id == persona_id)
            .values(tone=tone, version=new_version)
        )
        saved = (
            (
                await session.execute(
                    select(
                        persona_traits.c.base_system_prompt_cipher,
                        persona_traits.c.base_system_prompt_key_version,
                    ).where(persona_traits.c.persona_id == persona_id)
                )
            )
            .mappings()
            .first()
        )
        assert saved is not None
        await session.execute(
            personality_base_version.insert().values(
                persona_id=persona_id,
                version=new_version,
                parent_version=parent_version,
                tone=tone,
                system_prompt_cipher=saved["base_system_prompt_cipher"],
                system_prompt_key_version=saved["base_system_prompt_key_version"],
                editor=editor,
                reason=reason,
                created_at=now,
            )
        )
        character_version = await session.scalar(
            update(character_bundle)
            .where(character_bundle.c.id == character_id)
            .values(version=character_bundle.c.version + 1)
            .returning(character_bundle.c.version)
        )
        assert character_version is not None
        await session.execute(
            auth_audit.insert().values(
                event=audit_event,
                outcome="ok",
                trace_id=trace_id,
                occurred_at=func.clock_timestamp(),
                actor_id=owner_id,
                target_id=str(character_id),
                status_code=200,
            )
        )
        previous_values, new_values = personality_base_delta(
            previous_tone, previous_prompt, tone, system_prompt
        )
        change = PersonalityStateChange(
            previous_values=previous_values,
            new_values=new_values,
            trigger=_personality_trigger(
                editor,
                restored=audit_event == "character.personality_restored",
            ),
            state_version=new_version,
        )
        return (
            BasePersonalityVersion(
                persona_id=persona_id,
                version=new_version,
                parent_version=parent_version,
                tone=tone,
                system_prompt=system_prompt,
                editor=editor,
                reason=reason,
                character_version=int(character_version),
                created_at=now,
            ),
            change,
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
        result: BasePersonalityVersion | None = None
        change: PersonalityStateChange | None = None
        async with self._connection() as session, session.begin():
            persona_id, character_version = await self._persona(
                session, owner_id, character_id, lock=True, emit_missing=True
            )
            await session.execute(
                select(conversation.c.id)
                .where(
                    conversation.c.character_id == character_id,
                    conversation.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            if await session.scalar(select(_busy_jobs(character_id, owner_id))):
                raise PersonalityConflict("conversation_busy")
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            result, change = await self._write_base(
                session,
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
                emit_missing=True,
            )
        assert result is not None and change is not None
        emit_personality_state_changed(
            change.previous_values,
            change.new_values,
            trigger=change.trigger,
            state_version=change.state_version,
            commit_boundary=change.commit_boundary,
        )
        return result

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
        result: BasePersonalityVersion | None = None
        change: PersonalityStateChange | None = None
        async with self._connection() as session, session.begin():
            persona_id, character_version = await self._persona(
                session, owner_id, character_id, lock=True, emit_missing=True
            )
            await self._ensure_base(session, persona_id, now, emit_missing=True)
            target = (
                (
                    await session.execute(
                        select(personality_base_version).where(
                            personality_base_version.c.persona_id == persona_id,
                            personality_base_version.c.version == target_version,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if target is None:
                raise PersonalityConflict("personality_version_missing")
            await session.execute(
                select(conversation.c.id)
                .where(
                    conversation.c.character_id == character_id,
                    conversation.c.owner_id == owner_id,
                )
                .with_for_update()
            )
            if await session.scalar(select(_busy_jobs(character_id, owner_id))):
                raise PersonalityConflict("conversation_busy")
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            prompt = self._decrypt_base(
                persona_id,
                target["system_prompt_cipher"],
                target["system_prompt_key_version"],
            )
            result, change = await self._write_base(
                session,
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
                emit_missing=True,
            )
        assert result is not None and change is not None
        emit_personality_state_changed(
            change.previous_values,
            change.new_values,
            trigger=change.trigger,
            state_version=change.state_version,
            commit_boundary=change.commit_boundary,
        )
        return result

    def _calibration_from_row(self, row) -> NeutralCalibrationRecord:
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
        async with self._connection() as session, session.begin():
            await self._persona(session, owner_id, character_id)
            inserted = (
                (
                    await session.execute(
                        insert(personality_calibration)
                        .values(
                            id=calibration_id,
                            owner_id=owner_id,
                            character_id=character_id,
                            idempotency_key=idempotency_key,
                            request_hash=request_hash,
                            status="running",
                            expected_version=request.expected_version,
                            input_tone=request.tone,
                            input_system_prompt_cipher=input_cipher,
                            input_system_prompt_key_version=input_key,
                            created_at=now,
                        )
                        .on_conflict_do_nothing(
                            index_elements=["owner_id", "idempotency_key"]
                        )
                        .returning(personality_calibration)
                    )
                )
                .mappings()
                .first()
            )
            if inserted is not None:
                return self._calibration_from_row(inserted), True
            existing = (
                (
                    await session.execute(
                        select(personality_calibration).where(
                            personality_calibration.c.owner_id == owner_id,
                            personality_calibration.c.idempotency_key
                            == idempotency_key,
                        )
                    )
                )
                .mappings()
                .first()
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
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        update(personality_calibration)
                        .where(personality_calibration.c.id == calibration_id)
                        .values(
                            status=status,
                            proposed_tone=proposed_tone,
                            proposed_system_prompt_cipher=proposed_cipher,
                            proposed_system_prompt_key_version=proposed_key,
                            applied_character_version=applied_character_version,
                            applied_base_version=applied_base_version,
                            emotion_event_id=emotion_event_id,
                            error_code=error_code,
                            completed_at=now,
                        )
                        .returning(personality_calibration)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PersonalityConflict("calibration_missing")
            return self._calibration_from_row(row)

    async def calibrations(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[NeutralCalibrationRecord]:
        bounded = max(1, min(limit, 200))
        async with self._connection() as session:
            await self._persona(session, owner_id, character_id)
            rows = (
                (
                    await session.execute(
                        select(personality_calibration)
                        .where(
                            personality_calibration.c.owner_id == owner_id,
                            personality_calibration.c.character_id == character_id,
                        )
                        .order_by(
                            personality_calibration.c.created_at.desc(),
                            personality_calibration.c.id.desc(),
                        )
                        .limit(bounded)
                    )
                )
                .mappings()
                .all()
            )
        return [self._calibration_from_row(row) for row in rows]
