from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

from pda_memory.model import (
    BaseEditor,
    BasePersonalityVersion,
    MemoryAccessScope,
    MemoryConflict,
    MemoryDeletionEvent,
    MemoryExport,
    MemoryLink,
    MemoryMissing,
    MemoryQuery,
    MemoryRecord,
    MemoryRevision,
    MemoryTombstone,
    NeutralCalibrationRecord,
    NeutralCalibrationRequest,
    PersonalityConflict,
    PersonalityEditor,
    PersonalityState,
    PersonalityTraits,
    PersonalityVersion,
    RelationshipDelta,
)


def normalize_content(content: str) -> str:
    return " ".join(content.split()).casefold()


class MemoryStore(Protocol):
    async def get(self, owner_id: UUID, memory_id: UUID) -> MemoryRecord | None: ...

    async def find_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None: ...

    async def find_deleted_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None: ...

    async def create(
        self,
        owner_id: UUID,
        record: MemoryRecord,
        revision: MemoryRevision,
        *,
        now: datetime,
    ) -> MemoryRecord: ...

    async def update(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        fields: Mapping[str, Any],
        revision: MemoryRevision | None,
        now: datetime,
    ) -> MemoryRecord: ...

    async def delete(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        now: datetime,
    ) -> MemoryRecord: ...

    async def add_link(self, owner_id: UUID, link: MemoryLink) -> MemoryLink: ...

    async def links(self, owner_id: UUID, memory_id: UUID) -> list[MemoryLink]: ...

    async def revisions(
        self, owner_id: UUID, memory_id: UUID
    ) -> list[MemoryRevision]: ...

    async def list_records(
        self,
        owner_id: UUID,
        query: MemoryQuery,
        *,
        allowed_character_id: UUID | None,
        now: datetime,
        character_id: UUID | None = None,
    ) -> list[MemoryRecord]: ...

    async def touch(
        self, owner_id: UUID, memory_ids: list[UUID], now: datetime
    ) -> None: ...

    async def export(
        self, owner_id: UUID, now: datetime, *, scope: MemoryAccessScope | None = None
    ) -> MemoryExport: ...


class PersonalityStore(Protocol):
    async def current(self, owner_id: UUID, character_id: UUID) -> PersonalityState: ...

    async def history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[PersonalityVersion]: ...

    async def version(
        self, owner_id: UUID, character_id: UUID, version: int
    ) -> PersonalityVersion | None: ...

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
    ) -> PersonalityState: ...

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
    ) -> tuple[PersonalityState, bool]: ...

    async def base_history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[BasePersonalityVersion]: ...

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
    ) -> BasePersonalityVersion: ...

    async def restore_base(
        self,
        owner_id: UUID,
        character_id: UUID,
        target_version: int,
        expected_version: int,
        *,
        trace_id: UUID,
        now: datetime,
    ) -> BasePersonalityVersion: ...

    async def begin_calibration(
        self,
        owner_id: UUID,
        character_id: UUID,
        idempotency_key: UUID,
        request_hash: bytes,
        request: NeutralCalibrationRequest,
        *,
        now: datetime,
    ) -> tuple[NeutralCalibrationRecord, bool]: ...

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
    ) -> NeutralCalibrationRecord: ...

    async def calibrations(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[NeutralCalibrationRecord]: ...


class InMemoryMemoryStore:
    """Process-local memory store for unit tests and the loopback API."""

    def __init__(self, *, clock=None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._memories: dict[UUID, MemoryRecord] = {}
        self._normalized_content: dict[UUID, str] = {}
        self._revisions: dict[UUID, list[MemoryRevision]] = {}
        self._links: list[MemoryLink] = []
        self._tombstones: dict[UUID, MemoryTombstone] = {}
        self.outbox: list[MemoryDeletionEvent] = []
        self._lock = asyncio.Lock()

    async def get(self, owner_id: UUID, memory_id: UUID) -> MemoryRecord | None:
        record = self._memories.get(memory_id)
        if record is None or record.owner_id != owner_id:
            return None
        return record

    async def find_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None:
        target = normalize_content(content)
        candidates = [
            record
            for record in self._memories.values()
            if record.owner_id == owner_id
            and record.status == "active"
            and record.scope_kind == scope_kind
            and record.character_id == character_id
            and record.area == area
            and record.type == type
            and self._normalized_content.get(
                record.id, normalize_content(record.content)
            )
            == target
        ]
        return (
            min(candidates, key=lambda item: (item.created_at, str(item.id)))
            if candidates
            else None
        )

    async def find_deleted_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None:
        target = normalize_content(content)
        candidates = [
            record
            for record in self._memories.values()
            if record.owner_id == owner_id
            and record.status == "deleted"
            and record.scope_kind == scope_kind
            and record.character_id == character_id
            and record.area == area
            and record.type == type
            and self._normalized_content.get(
                record.id, normalize_content(record.content)
            )
            == target
        ]
        return (
            min(candidates, key=lambda item: (item.created_at, str(item.id)))
            if candidates
            else None
        )

    async def create(
        self,
        owner_id: UUID,
        record: MemoryRecord,
        revision: MemoryRevision,
        *,
        now: datetime,
    ) -> MemoryRecord:
        del now
        async with self._lock:
            if record.owner_id != owner_id:
                raise MemoryConflict("memory_owner_mismatch")
            self._memories[record.id] = record
            self._normalized_content[record.id] = normalize_content(record.content)
            self._revisions[record.id] = [revision]
            return record

    async def update(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        fields: Mapping[str, Any],
        revision: MemoryRevision | None,
        now: datetime,
    ) -> MemoryRecord:
        async with self._lock:
            record = self._memories.get(memory_id)
            if record is None or record.owner_id != owner_id:
                raise MemoryMissing
            if record.version != expected_version:
                raise MemoryConflict("memory_version_conflict")
            updated = record.model_copy(
                update={
                    **dict(fields),
                    "version": record.version + 1,
                    "updated_at": now,
                }
            )
            self._memories[memory_id] = updated
            if "content" in fields:
                self._normalized_content[memory_id] = normalize_content(
                    str(fields["content"])
                )
            if revision is not None:
                self._revisions.setdefault(memory_id, []).append(revision)
            return updated

    async def delete(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        now: datetime,
    ) -> MemoryRecord:
        async with self._lock:
            record = self._memories.get(memory_id)
            if record is None or record.owner_id != owner_id:
                raise MemoryMissing
            if record.version != expected_version:
                raise MemoryConflict("memory_version_conflict")
            updated = record.model_copy(
                update={
                    "status": "deleted",
                    "content": "",
                    "version": record.version + 1,
                    "updated_at": now,
                }
            )
            self._memories[memory_id] = updated
            # Deletion propagates to revisions, provenance and links before the
            # tombstone is marked propagated. Derived index/cache consumers read
            # the outbox event.
            self._revisions.pop(memory_id, None)
            self._links = [
                link
                for link in self._links
                if link.from_memory_id != memory_id and link.to_memory_id != memory_id
            ]
            self._tombstones[memory_id] = MemoryTombstone(
                entity_id=memory_id,
                deleted_at=now,
                scope=record.scope_kind,
                version=updated.version,
                propagation_state="propagated",
            )
            self.outbox.append(
                MemoryDeletionEvent(
                    event_id=uuid4(),
                    owner_id=owner_id,
                    entity_id=memory_id,
                    version=updated.version,
                    scope_kind=record.scope_kind,
                    character_id=record.character_id,
                    created_at=now,
                )
            )
            return updated

    async def add_link(self, owner_id: UUID, link: MemoryLink) -> MemoryLink:
        del owner_id
        async with self._lock:
            for existing in self._links:
                if (
                    existing.from_memory_id == link.from_memory_id
                    and existing.to_memory_id == link.to_memory_id
                    and existing.kind == link.kind
                ):
                    return existing
            self._links.append(link)
            return link

    async def links(self, owner_id: UUID, memory_id: UUID) -> list[MemoryLink]:
        record = await self.get(owner_id, memory_id)
        if record is None:
            raise MemoryMissing
        return [
            link
            for link in self._links
            if link.from_memory_id == memory_id or link.to_memory_id == memory_id
        ]

    async def revisions(self, owner_id: UUID, memory_id: UUID) -> list[MemoryRevision]:
        record = await self.get(owner_id, memory_id)
        if record is None:
            raise MemoryMissing
        return list(self._revisions.get(memory_id, []))

    async def list_records(
        self,
        owner_id: UUID,
        query: MemoryQuery,
        *,
        allowed_character_id: UUID | None,
        now: datetime,
        character_id: UUID | None = None,
    ) -> list[MemoryRecord]:
        needle = query.query.casefold() if query.query else None
        result: list[MemoryRecord] = []
        for record in self._memories.values():
            if record.owner_id != owner_id:
                continue
            if record.status not in query.statuses:
                continue
            if query.layers and record.layer not in query.layers:
                continue
            if query.types and record.type not in query.types:
                continue
            if query.areas and record.area not in query.areas:
                continue
            if query.scope_kind is not None and record.scope_kind != query.scope_kind:
                continue
            if query.pinned is not None and record.pinned != query.pinned:
                continue
            if character_id is not None:
                # Character memory view: only memories owned by the selected character.
                if (
                    record.scope_kind != "character"
                    or record.character_id != character_id
                ):
                    continue
            elif record.scope_kind == "owner_shared":
                if not query.include_shared:
                    continue
            elif (
                allowed_character_id is None
                or record.character_id != allowed_character_id
            ):
                continue
            if (
                not query.include_expired
                and record.expires_at is not None
                and record.expires_at <= now
            ):
                continue
            if query.valid_at is not None:
                at = query.valid_at
                if record.valid_from is not None and record.valid_from > at:
                    continue
                if record.valid_to is not None and record.valid_to < at:
                    continue
            if needle is not None and needle not in record.content.casefold():
                continue
            result.append(record)
        result.sort(
            key=lambda item: (
                not item.pinned,
                -item.importance,
                -item.updated_at.timestamp(),
                str(item.id),
            )
        )
        return result[: query.limit]

    async def touch(
        self, owner_id: UUID, memory_ids: list[UUID], now: datetime
    ) -> None:
        async with self._lock:
            for memory_id in memory_ids:
                record = self._memories.get(memory_id)
                if record is not None and record.owner_id == owner_id:
                    self._memories[memory_id] = record.model_copy(
                        update={"last_accessed": now}
                    )

    async def export(
        self, owner_id: UUID, now: datetime, *, scope: MemoryAccessScope | None = None
    ) -> MemoryExport:
        scoped_records = tuple(
            record
            for record in self._memories.values()
            if record.owner_id == owner_id and (scope is None or scope.allows(record))
        )
        all_ids = {record.id for record in scoped_records}
        records = tuple(
            record for record in scoped_records if record.status != "deleted"
        )
        active_ids = {record.id for record in records}
        return MemoryExport(
            exported_at=now,
            memories=records,
            revisions=tuple(
                revision
                for memory_id in active_ids
                for revision in self._revisions.get(memory_id, [])
            ),
            links=tuple(
                link
                for link in self._links
                if link.from_memory_id in active_ids and link.to_memory_id in active_ids
            ),
            tombstones=tuple(
                self._tombstones[memory_id]
                for memory_id in all_ids
                if memory_id in self._tombstones
            ),
        )


class InMemoryPersonalityStore:
    """Process-local personality store for unit tests and loopback API."""

    def __init__(
        self,
        *,
        persona_id: UUID | None = None,
        base_tone: str = "concise and kind",
        base_system_prompt: str = "",
        busy: bool = False,
        clock=None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._default_persona = persona_id
        self._base_tone = base_tone
        self._base_system_prompt = base_system_prompt
        self._busy = busy
        self._states: dict[tuple[UUID, UUID], PersonalityState] = {}
        self._history: dict[tuple[UUID, UUID], list[PersonalityVersion]] = {}
        self._base_current: dict[tuple[UUID, UUID], tuple[int, str, str]] = {}
        self._base_history: dict[tuple[UUID, UUID], list[BasePersonalityVersion]] = {}
        self._character_version: dict[tuple[UUID, UUID], int] = {}
        self._calibrations: dict[UUID, NeutralCalibrationRecord] = {}
        self._calibration_keys: dict[tuple[UUID, UUID], tuple[bytes, UUID]] = {}
        self._source_events: set[UUID] = set()
        self._lock = asyncio.Lock()

    @staticmethod
    def _key(owner_id: UUID, character_id: UUID) -> tuple[UUID, UUID]:
        return (owner_id, character_id)

    def _persona_for(self, character_id: UUID) -> UUID:
        if self._default_persona is not None:
            return self._default_persona
        return character_id

    def _ensure(
        self, owner_id: UUID, character_id: UUID, now: datetime
    ) -> PersonalityState:
        key = self._key(owner_id, character_id)
        persona_id = self._persona_for(character_id)
        state = self._states.get(key)
        if state is None:
            state = PersonalityState(
                persona_id=persona_id,
                version=1,
                traits=PersonalityTraits(),
                updated_at=now,
            )
            self._states[key] = state
            self._history[key] = [
                PersonalityVersion(
                    persona_id=persona_id,
                    version=1,
                    parent_version=None,
                    traits=state.traits,
                    editor="user",
                    reason="initial",
                    created_at=now,
                )
            ]
        if key not in self._base_current:
            self._base_current[key] = (
                1,
                self._base_tone,
                self._base_system_prompt,
            )
            self._base_history[key] = [
                BasePersonalityVersion(
                    persona_id=persona_id,
                    version=1,
                    parent_version=None,
                    tone=self._base_tone,
                    system_prompt=self._base_system_prompt,
                    editor="initial",
                    reason="initial",
                    created_at=now,
                )
            ]
        self._character_version.setdefault(key, 1)
        return state

    async def current(self, owner_id: UUID, character_id: UUID) -> PersonalityState:
        async with self._lock:
            return self._ensure(owner_id, character_id, self._clock())

    async def history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[PersonalityVersion]:
        async with self._lock:
            self._ensure(owner_id, character_id, self._clock())
            items = self._history.get(self._key(owner_id, character_id), [])
            return list(reversed(items[-max(1, min(limit, 200)) :]))

    async def version(
        self, owner_id: UUID, character_id: UUID, version: int
    ) -> PersonalityVersion | None:
        async with self._lock:
            self._ensure(owner_id, character_id, self._clock())
            for item in self._history.get(self._key(owner_id, character_id), []):
                if item.version == version:
                    return item
            return None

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
        async with self._lock:
            key = self._key(owner_id, character_id)
            state = self._ensure(owner_id, character_id, now)
            if state.version != expected_version:
                if state.version == expected_version + 1 and state.traits == traits:
                    return state
                raise PersonalityConflict("personality_version_conflict")
            new_version = state.version + 1
            updated = state.model_copy(
                update={"version": new_version, "traits": traits, "updated_at": now}
            )
            self._states[key] = updated
            self._history.setdefault(key, []).append(
                PersonalityVersion(
                    persona_id=state.persona_id,
                    version=new_version,
                    parent_version=state.version,
                    traits=traits,
                    editor=editor,
                    reason=reason,
                    created_at=now,
                )
            )
            return updated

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
        async with self._lock:
            key = self._key(owner_id, character_id)
            state = self._ensure(owner_id, character_id, now)
            if event_id in self._source_events:
                return state, False
            if state.version != expected_version:
                raise PersonalityConflict("personality_version_conflict")
            new_version = state.version + 1
            delta = RelationshipDelta(**window_delta)
            updated = state.model_copy(
                update={
                    "version": new_version,
                    "traits": traits,
                    "updated_at": now,
                    "window_started_at": window_started_at,
                    "window_delta": delta,
                }
            )
            self._states[key] = updated
            self._source_events.add(event_id)
            self._history.setdefault(key, []).append(
                PersonalityVersion(
                    persona_id=state.persona_id,
                    version=new_version,
                    parent_version=state.version,
                    traits=traits,
                    editor="experience",
                    reason=reason,
                    source_event_id=event_id,
                    created_at=now,
                )
            )
            return updated, True

    async def base_history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[BasePersonalityVersion]:
        async with self._lock:
            self._ensure(owner_id, character_id, self._clock())
            items = self._base_history.get(self._key(owner_id, character_id), [])
            return list(reversed(items[-max(1, min(limit, 200)) :]))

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
        del trace_id
        async with self._lock:
            key = self._key(owner_id, character_id)
            state = self._ensure(owner_id, character_id, now)
            if self._busy:
                raise PersonalityConflict("conversation_busy")
            character_version = self._character_version[key]
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            current_version, current_tone, current_prompt = self._base_current[key]
            if (
                character_version == expected_version
                and current_tone == tone
                and current_prompt == system_prompt
            ):
                # Idempotent apply when a retry reaches the same state.
                pass
            new_version = current_version + 1
            self._base_current[key] = (new_version, tone, system_prompt)
            new_character_version = character_version + 1
            self._character_version[key] = new_character_version
            item = BasePersonalityVersion(
                persona_id=state.persona_id,
                version=new_version,
                parent_version=current_version,
                tone=tone,
                system_prompt=system_prompt,
                editor=editor,
                reason=reason,
                character_version=new_character_version,
                created_at=now,
            )
            self._base_history.setdefault(key, []).append(item)
            return item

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
        del trace_id
        async with self._lock:
            key = self._key(owner_id, character_id)
            self._ensure(owner_id, character_id, now)
            if self._busy:
                raise PersonalityConflict("conversation_busy")
            character_version = self._character_version[key]
            if character_version != expected_version:
                raise PersonalityConflict("character_version_conflict")
            target = next(
                (
                    item
                    for item in self._base_history.get(key, [])
                    if item.version == target_version
                ),
                None,
            )
            if target is None:
                raise PersonalityConflict("personality_version_missing")
            current_version, _, _ = self._base_current[key]
            new_version = current_version + 1
            self._base_current[key] = (
                new_version,
                target.tone,
                target.system_prompt,
            )
            new_character_version = character_version + 1
            self._character_version[key] = new_character_version
            item = BasePersonalityVersion(
                persona_id=target.persona_id,
                version=new_version,
                parent_version=current_version,
                tone=target.tone,
                system_prompt=target.system_prompt,
                editor="user",
                reason=f"restored from v{target_version}",
                character_version=new_character_version,
                created_at=now,
            )
            self._base_history.setdefault(key, []).append(item)
            return item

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
        async with self._lock:
            key = (owner_id, idempotency_key)
            prior = self._calibration_keys.get(key)
            if prior is not None:
                prior_hash, calibration_id = prior
                if prior_hash != request_hash:
                    raise PersonalityConflict("calibration_request_conflict")
                return self._calibrations[calibration_id], False
            calibration_id = uuid4()
            record = NeutralCalibrationRecord(
                id=calibration_id,
                owner_id=owner_id,
                character_id=character_id,
                idempotency_key=idempotency_key,
                status="running",
                expected_version=request.expected_version,
                input_tone=request.tone,
                input_system_prompt=request.system_prompt,
                created_at=now,
            )
            self._calibrations[calibration_id] = record
            self._calibration_keys[key] = (request_hash, calibration_id)
            return record, True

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
        async with self._lock:
            record = self._calibrations[calibration_id]
            updated = record.model_copy(
                update={
                    "status": status,
                    "proposed_tone": proposed_tone,
                    "proposed_system_prompt": proposed_system_prompt,
                    "applied_character_version": applied_character_version,
                    "applied_base_version": applied_base_version,
                    "emotion_event_id": emotion_event_id,
                    "error_code": error_code,
                    "completed_at": now,
                }
            )
            self._calibrations[calibration_id] = updated
            return updated

    async def calibrations(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[NeutralCalibrationRecord]:
        async with self._lock:
            items = [
                record
                for record in self._calibrations.values()
                if record.owner_id == owner_id and record.character_id == character_id
            ]
            items.sort(key=lambda item: (item.created_at, str(item.id)), reverse=True)
            return items[: max(1, min(limit, 200))]
