"""Encrypted emergency journal with fencing, version checks and local outbox.

Every append is bound to the current writer epoch and expected entity version
and commits the journal entry, entity version, snapshot tombstone (when
deleting), local outbox event and sequence advance in one SQLite transaction.
Temporary interactions are rejected before touching the database.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.mode import (
    EmergencyNotifier,
    StructuredLogNotifier,
    parse_iso,
    to_iso,
)
from pda_persistence.emergency.schema import (
    EMERGENCY_JOURNAL_ACTIONS,
    EMERGENCY_SCOPE_KINDS,
    CorruptionDetected,
    EmergencyError,
    EphemeralJournalForbidden,
    KeyMismatchError,
    StaleEpochError,
    VersionConflictError,
)
from pda_persistence.emergency.snapshot import (
    TRANSIENT_MEDIA_ENTITIES,
    ScopeKind,
    row_aad,
    tombstone_snapshot_records,
)
from pda_persistence.emergency.store import EmergencyStore, FenceToken
from pda_persistence.outbox import OutboxEvent

type JournalAction = Literal["upsert", "delete", "ack", "receipt"]

_JOURNAL_COLUMNS = (
    "sequence, operation_id, owner_id, owner_epoch, scope_kind, character_id, "
    "entity_type, entity_id, action, expected_version, new_version, tombstone, "
    "encrypted_payload, payload_sha256, key_version, created_at, expires_at, "
    "trace_id"
)
_EXPIRING_ENTITY_TYPES: frozenset[str] = frozenset({"conversation", "message"})
_VERSION_PRESERVING_ACTIONS: frozenset[str] = frozenset({"ack", "receipt"})


class JournalValidationError(EmergencyError, ValueError):
    """The journal append arguments are invalid."""


class JournalFrozenError(EmergencyError):
    """The journal is frozen while recovery replays the pending entries."""


@dataclass(frozen=True, slots=True)
class JournalEntry:
    sequence: int
    operation_id: str
    owner_id: str
    owner_epoch: int
    entity_type: str
    entity_id: str
    scope_kind: ScopeKind
    character_id: str | None
    action: JournalAction
    expected_version: int
    new_version: int
    tombstone: bool
    payload: dict[str, Any] | None
    payload_sha256: str
    key_version: int
    created_at: datetime
    expires_at: datetime | None
    trace_id: str


@dataclass(frozen=True, slots=True)
class PurgeResult:
    purged_entries: int
    tombstones_appended: int


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise JournalValidationError(f"{name} is required")
    return value


class EmergencyJournal:
    """Append-only encrypted journal fenced by the emergency writer epoch."""

    def __init__(
        self,
        store: EmergencyStore,
        cipher: EmergencyCipher | None = None,
        *,
        owner_id: str | UUID | None = None,
        notifier: EmergencyNotifier | None = None,
    ) -> None:
        self._store = store
        self._cipher = cipher or store.cipher
        if self._cipher.key_id != store.cipher.key_id:
            raise KeyMismatchError(
                "journal cipher key_id does not match the emergency store"
            )
        self._owner_id = None if owner_id is None else str(owner_id)
        self._notifier: EmergencyNotifier = notifier or StructuredLogNotifier()

    def append(
        self,
        *,
        fence: FenceToken,
        operation_id: str,
        entity_type: str,
        entity_id: str,
        action: str = "upsert",
        payload: Mapping[str, Any] | None = None,
        expected_version: int = 0,
        owner_id: str | UUID | None = None,
        scope_kind: ScopeKind = "owner_shared",
        character_id: str | None = None,
        tombstone: bool = False,
        expires_at: datetime | None = None,
        trace_id: str | UUID | None = None,
        ephemeral: bool = False,
        now: datetime | None = None,
    ) -> JournalEntry:
        if ephemeral:
            raise EphemeralJournalForbidden(
                "temporary interactions must never be journaled"
            )
        operation = _require_text(operation_id, "operation_id")
        entity_type_text = _require_text(entity_type, "entity_type")
        entity_id_text = _require_text(entity_id, "entity_id")
        if entity_type_text in TRANSIENT_MEDIA_ENTITIES:
            raise EphemeralJournalForbidden("transient media must never be journaled")
        if action not in EMERGENCY_JOURNAL_ACTIONS:
            raise JournalValidationError(f"unknown journal action: {action}")
        action_value = cast(JournalAction, action)
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise JournalValidationError("expected_version must be >= 0")
        if scope_kind not in EMERGENCY_SCOPE_KINDS:
            raise JournalValidationError("invalid scope_kind")
        if scope_kind == "character":
            if not isinstance(character_id, str) or not character_id:
                raise JournalValidationError(
                    "character_id is required for character-scoped entries"
                )
        elif character_id is not None:
            raise JournalValidationError(
                "character_id is only valid for character-scoped entries"
            )
        if tombstone and action_value != "delete":
            raise JournalValidationError("tombstone entries require the delete action")
        resolved_owner = self._owner_id if owner_id is None else str(owner_id)
        if not resolved_owner:
            raise JournalValidationError("owner_id is required")
        payload_dict = {} if payload is None else dict(payload)
        try:
            json.dumps(
                payload_dict,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            )
        except (TypeError, ValueError) as exc:
            raise JournalValidationError(
                "journal payload is not JSON serializable"
            ) from exc
        if expires_at is not None and not isinstance(expires_at, datetime):
            raise JournalValidationError("expires_at must be a datetime")
        is_tombstone = bool(tombstone) or action_value == "delete"
        if (
            entity_type_text in _EXPIRING_ENTITY_TYPES
            and not is_tombstone
            and expires_at is None
        ):
            raise JournalValidationError(
                "expires_at is required for non-tombstone conversation/message "
                "journal entries"
            )
        created_at = _as_utc(now or datetime.now(UTC))
        expires_value = None if expires_at is None else _as_utc(expires_at)
        trace_value = str(uuid4()) if trace_id is None else str(trace_id)
        if not trace_value.strip():
            raise JournalValidationError("trace_id must not be empty")
        with self._store.write_transaction() as conn:
            return self._append_locked(
                conn,
                fence=fence,
                operation_id=operation,
                owner_id=resolved_owner,
                entity_type=entity_type_text,
                entity_id=entity_id_text,
                scope_kind=scope_kind,
                character_id=character_id,
                action=action_value,
                expected_version=expected_version,
                payload=payload_dict,
                is_tombstone=is_tombstone,
                created_at=created_at,
                expires_at=expires_value,
                trace_id=trace_value,
            )

    def _append_locked(
        self,
        conn: sqlite3.Connection,
        *,
        fence: FenceToken,
        operation_id: str,
        owner_id: str,
        entity_type: str,
        entity_id: str,
        scope_kind: ScopeKind,
        character_id: str | None,
        action: JournalAction,
        expected_version: int,
        payload: dict[str, Any],
        is_tombstone: bool,
        created_at: datetime,
        expires_at: datetime | None,
        trace_id: str,
    ) -> JournalEntry:
        meta = conn.execute(
            "SELECT owner_epoch, writer_id, journal_sequence, mode "
            "FROM emergency_meta WHERE id = 1"
        ).fetchone()
        if meta is None:
            raise CorruptionDetected("emergency meta row is missing")
        if str(meta[3]) == "recovering":
            raise JournalFrozenError("emergency journal is frozen for replay")
        owner_epoch = int(meta[0])
        writer_id = None if meta[1] is None else str(meta[1])
        journal_sequence = int(meta[2])
        if owner_epoch != fence.owner_epoch or writer_id != fence.writer_id:
            raise StaleEpochError("emergency writer fence is stale")
        existing_row = conn.execute(
            f"SELECT {_JOURNAL_COLUMNS} FROM journal_entries WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if existing_row is not None:
            existing = self._entry_from_row(existing_row)
            if (
                existing.entity_type != entity_type
                or existing.entity_id != entity_id
                or existing.action != action
            ):
                raise JournalValidationError(
                    "operation_id already used for a different journal entry"
                )
            return existing
        version_row = conn.execute(
            "SELECT version, tombstone FROM entity_versions "
            "WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        ).fetchone()
        current_version = int(version_row[0]) if version_row is not None else 0
        was_tombstone = bool(version_row[1]) if version_row is not None else False
        if expected_version != current_version:
            raise VersionConflictError(
                f"expected version {expected_version}, current version "
                f"{current_version}"
            )
        if action == "upsert" and not is_tombstone and was_tombstone:
            raise VersionConflictError("entity is tombstoned and cannot be resurrected")
        if action in _VERSION_PRESERVING_ACTIONS:
            new_version = expected_version
        else:
            new_version = expected_version + 1
        sequence = journal_sequence + 1
        created_iso = to_iso(created_at)
        expires_iso = None if expires_at is None else to_iso(expires_at)
        aad = row_aad(
            table="journal_entries",
            entity_type=entity_type,
            entity_id=entity_id,
            version_or_seq=sequence,
            operation_id=operation_id,
            owner_epoch=fence.owner_epoch,
            key_id=self._cipher.key_id,
        )
        encrypted_payload, payload_sha256 = self._cipher.encrypt_json(payload, aad)
        conn.execute(
            "INSERT INTO journal_entries(sequence, operation_id, owner_id, "
            "owner_epoch, scope_kind, character_id, entity_type, entity_id, "
            "action, expected_version, new_version, tombstone, "
            "encrypted_payload, payload_sha256, key_version, created_at, "
            "expires_at, trace_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sequence,
                operation_id,
                owner_id,
                fence.owner_epoch,
                scope_kind,
                character_id,
                entity_type,
                entity_id,
                action,
                expected_version,
                new_version,
                int(is_tombstone),
                encrypted_payload,
                payload_sha256,
                self._cipher.key_version,
                created_iso,
                expires_iso,
                trace_id,
            ),
        )
        conn.execute(
            "INSERT INTO entity_versions(entity_type, entity_id, version, "
            "tombstone, last_sequence, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(entity_type, entity_id) DO UPDATE SET "
            "version = excluded.version, tombstone = excluded.tombstone, "
            "last_sequence = excluded.last_sequence, "
            "updated_at = excluded.updated_at",
            (
                entity_type,
                entity_id,
                new_version,
                int(is_tombstone),
                sequence,
                created_iso,
            ),
        )
        if is_tombstone:
            tombstone_snapshot_records(
                conn,
                entity_type=entity_type,
                entity_id=entity_id,
                deleted_at=created_iso,
                version=new_version,
            )
        conn.execute(
            "INSERT INTO emergency_outbox(event_id, sequence, owner_id, topic, "
            "entity_type, entity_id, created_at, published_at, retry_state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'pending')",
            (
                str(uuid4()),
                sequence,
                owner_id,
                f"emergency.journal.{action}",
                entity_type,
                entity_id,
                created_iso,
            ),
        )
        conn.execute(
            "UPDATE emergency_meta SET journal_sequence = ?, updated_at = ? "
            "WHERE id = 1",
            (sequence, created_iso),
        )
        return JournalEntry(
            sequence=sequence,
            operation_id=operation_id,
            owner_id=owner_id,
            owner_epoch=fence.owner_epoch,
            entity_type=entity_type,
            entity_id=entity_id,
            scope_kind=scope_kind,
            character_id=character_id,
            action=action,
            expected_version=expected_version,
            new_version=new_version,
            tombstone=is_tombstone,
            payload=dict(payload),
            payload_sha256=payload_sha256,
            key_version=self._cipher.key_version,
            created_at=created_at,
            expires_at=expires_at,
            trace_id=trace_id,
        )

    def purge_expired(self, now: datetime, fence: FenceToken) -> PurgeResult:
        purge_time = _as_utc(now)
        now_iso = to_iso(purge_time)
        purged = 0
        tombstones = 0
        with self._store.write_transaction() as conn:
            meta = conn.execute(
                "SELECT owner_epoch, writer_id FROM emergency_meta WHERE id = 1"
            ).fetchone()
            if meta is None:
                raise CorruptionDetected("emergency meta row is missing")
            if (
                int(meta[0]) != fence.owner_epoch
                or (None if meta[1] is None else str(meta[1])) != fence.writer_id
            ):
                raise StaleEpochError("emergency writer fence is stale")
            rows = conn.execute(
                f"SELECT {_JOURNAL_COLUMNS} FROM journal_entries "
                "WHERE expires_at IS NOT NULL AND expires_at <= ? "
                "AND entity_type IN ('conversation', 'message') "
                "ORDER BY sequence",
                (now_iso,),
            ).fetchall()
            for row in rows:
                entry = self._entry_from_row(row)
                if entry.payload is not None and entry.payload.get("expired") is True:
                    continue
                aad = row_aad(
                    table="journal_entries",
                    entity_type=entry.entity_type,
                    entity_id=entry.entity_id,
                    version_or_seq=entry.sequence,
                    operation_id=entry.operation_id,
                    owner_epoch=entry.owner_epoch,
                    key_id=self._cipher.key_id,
                )
                marker = {"expired": True, "purged_at": now_iso}
                encrypted_payload, payload_sha256 = self._cipher.encrypt_json(
                    marker, aad
                )
                conn.execute(
                    "UPDATE journal_entries SET encrypted_payload = ?, "
                    "payload_sha256 = ?, key_version = ? WHERE sequence = ?",
                    (
                        encrypted_payload,
                        payload_sha256,
                        self._cipher.key_version,
                        entry.sequence,
                    ),
                )
                purged += 1
                if entry.tombstone:
                    continue
                version_row = conn.execute(
                    "SELECT version, tombstone FROM entity_versions "
                    "WHERE entity_type = ? AND entity_id = ?",
                    (entry.entity_type, entry.entity_id),
                ).fetchone()
                current_version = int(version_row[0]) if version_row is not None else 0
                was_tombstone = (
                    bool(version_row[1]) if version_row is not None else False
                )
                if was_tombstone:
                    continue
                self._append_locked(
                    conn,
                    fence=fence,
                    operation_id=f"purge-tombstone:{entry.operation_id}",
                    owner_id=entry.owner_id,
                    entity_type=entry.entity_type,
                    entity_id=entry.entity_id,
                    scope_kind=entry.scope_kind,
                    character_id=entry.character_id,
                    action="delete",
                    expected_version=current_version,
                    payload={
                        "tombstone": True,
                        "reason": "expired",
                        "source_sequence": entry.sequence,
                    },
                    is_tombstone=True,
                    created_at=purge_time,
                    expires_at=None,
                    trace_id=entry.trace_id,
                )
                tombstones += 1
        return PurgeResult(
            purged_entries=purged,
            tombstones_appended=tombstones,
        )

    def entries_after(
        self,
        sequence: int = 0,
        limit: int | None = None,
    ) -> list[JournalEntry]:
        if sequence < 0:
            raise ValueError("sequence must be >= 0")
        if limit is not None and limit < 1:
            raise ValueError("limit must be >= 1")
        sql = (
            f"SELECT {_JOURNAL_COLUMNS} FROM journal_entries "
            "WHERE sequence > ? ORDER BY sequence"
        )
        params: list[object] = [sequence]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._store.read_connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._entry_from_row(row) for row in rows]

    def entries_through(self, sequence: int) -> list[JournalEntry]:
        """Return decrypted entries up to the frozen replay boundary."""
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be >= 0")
        with self._store.read_connection() as conn:
            rows = conn.execute(
                f"SELECT {_JOURNAL_COLUMNS} FROM journal_entries "
                "WHERE sequence <= ? ORDER BY sequence ASC",
                (sequence,),
            ).fetchall()
        return [self._entry_from_row(row) for row in rows]

    def clear_through(self, sequence: int) -> int:
        """Delete replayed entries up to ``sequence`` while recovering.

        Outbox rows cascade with their journal entries. ``journal_sequence``
        stays monotonic so later emergency episodes keep advancing.
        """
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be >= 0")
        with self._store.write_transaction() as conn:
            meta = conn.execute(
                "SELECT mode FROM emergency_meta WHERE id = 1"
            ).fetchone()
            if meta is None:
                raise CorruptionDetected("emergency meta row is missing")
            if str(meta[0]) != "recovering":
                raise EmergencyError("journal clearing requires recovering mode")
            cursor = conn.execute(
                "DELETE FROM journal_entries WHERE sequence <= ?",
                (sequence,),
            )
            return int(cursor.rowcount)

    def _entry_from_row(self, row: tuple[Any, ...]) -> JournalEntry:
        (
            sequence,
            operation_id,
            owner_id,
            owner_epoch,
            scope_kind,
            character_id,
            entity_type,
            entity_id,
            action,
            expected_version,
            new_version,
            tombstone,
            encrypted_payload,
            payload_sha256,
            key_version,
            created_at,
            expires_at,
            trace_id,
        ) = row
        seq = int(sequence)
        if encrypted_payload is None or payload_sha256 is None:
            raise CorruptionDetected("journal payload is missing")
        aad = row_aad(
            table="journal_entries",
            entity_type=str(entity_type),
            entity_id=str(entity_id),
            version_or_seq=seq,
            operation_id=str(operation_id),
            owner_epoch=int(owner_epoch),
            key_id=self._cipher.key_id,
        )
        payload = self._cipher.decrypt_json(
            bytes(encrypted_payload),
            str(payload_sha256),
            aad,
            key_version=int(key_version),
        )
        created = parse_iso(str(created_at))
        if created is None:
            raise CorruptionDetected("journal entry created_at is missing")
        return JournalEntry(
            sequence=seq,
            operation_id=str(operation_id),
            owner_id=str(owner_id),
            owner_epoch=int(owner_epoch),
            entity_type=str(entity_type),
            entity_id=str(entity_id),
            scope_kind=cast(ScopeKind, str(scope_kind)),
            character_id=None if character_id is None else str(character_id),
            action=cast(JournalAction, str(action)),
            expected_version=int(expected_version),
            new_version=int(new_version),
            tombstone=bool(tombstone),
            payload=payload,
            payload_sha256=str(payload_sha256),
            key_version=int(key_version),
            created_at=created,
            expires_at=parse_iso(None if expires_at is None else str(expires_at)),
            trace_id=str(trace_id),
        )


def _as_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        return uuid5(NAMESPACE_URL, f"pda-emergency:{value}")


class EmergencyOutboxRepository:
    """Implements ``OutboxRepository`` on top of the local SQLite outbox."""

    def __init__(self, store: EmergencyStore) -> None:
        self._store = store

    async def poll_unpublished(
        self,
        owner_id: UUID,
        limit: int = 100,
    ) -> list[OutboxEvent]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        with self._store.read_connection() as conn:
            rows = conn.execute(
                "SELECT o.event_id, o.owner_id, o.topic, o.entity_type, "
                "o.entity_id, o.created_at, o.sequence, j.operation_id, "
                "j.action, j.expected_version, j.new_version, j.tombstone, "
                "j.trace_id "
                "FROM emergency_outbox o "
                "JOIN journal_entries j ON j.sequence = o.sequence "
                "WHERE o.owner_id = ? AND o.published_at IS NULL "
                "AND o.retry_state IN ('pending', 'retry') "
                "ORDER BY o.created_at, o.event_id LIMIT ?",
                (str(owner_id), limit),
            ).fetchall()
        events: list[OutboxEvent] = []
        for row in rows:
            (
                event_id,
                row_owner_id,
                topic,
                entity_type,
                entity_id,
                created_at,
                sequence,
                operation_id,
                action,
                expected_version,
                new_version,
                tombstone,
                trace_id,
            ) = row
            created = parse_iso(str(created_at))
            if created is None:
                raise CorruptionDetected("outbox created_at is missing")
            events.append(
                OutboxEvent(
                    event_id=_as_uuid(str(event_id)),
                    owner_id=_as_uuid(str(row_owner_id)),
                    topic=str(topic),
                    entity_type=str(entity_type),
                    entity_id=_as_uuid(str(entity_id)),
                    payload={
                        "sequence": int(sequence),
                        "operation_id": str(operation_id),
                        "entity_type": str(entity_type),
                        "entity_id": str(entity_id),
                        "action": str(action),
                        "expected_version": int(expected_version),
                        "new_version": int(new_version),
                        "tombstone": bool(tombstone),
                    },
                    schema_version=1,
                    created_at=created,
                    trace_id=_as_uuid(str(trace_id)),
                )
            )
        return events

    async def mark_published(self, event_id: UUID, now: datetime) -> None:
        with self._store.write_transaction() as conn:
            conn.execute(
                "UPDATE emergency_outbox SET published_at = ?, "
                "retry_state = 'published' "
                "WHERE event_id = ? AND published_at IS NULL",
                (to_iso(_as_utc(now)), str(event_id)),
            )

    async def mark_retry(self, event_id: UUID, now: datetime) -> None:
        del now
        with self._store.write_transaction() as conn:
            conn.execute(
                "UPDATE emergency_outbox SET retry_state = 'retry' "
                "WHERE event_id = ? AND published_at IS NULL",
                (str(event_id),),
            )
