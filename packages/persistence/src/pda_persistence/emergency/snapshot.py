"""Versioned encrypted emergency snapshots of the minimal operating set.

Only the data needed for restricted local operation is allowed into the
snapshot.  Full history, vectors, attachments and secret values are rejected;
secret references are allowed.  Rebuilds are atomic and budgeted; a budget
violation fails and notifies instead of silently truncating.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Literal, cast

from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.mode import (
    EmergencyNotifier,
    StructuredLogNotifier,
    to_iso,
)
from pda_persistence.emergency.schema import (
    EMERGENCY_SCOPE_KINDS,
    CorruptionDetected,
    EmergencyError,
    KeyMismatchError,
)
from pda_persistence.emergency.store import EmergencyStore

type ScopeKind = Literal["owner_shared", "character", "system"]

ALLOWED_SNAPSHOT_ENTITIES: frozenset[str] = frozenset(
    {
        # Persona core/traits and the active character bundle.
        "persona",
        "persona_core",
        "persona_traits",
        "character",
        "character_bundle",
        "active_character",
        # Character emotion and relationships.
        "emotion",
        "emotion_state",
        "relationship",
        "relationships",
        # Selective memory with explicit scope.
        "memory",
        "memory_revision",
        "memory_item",
        # Settings and policy.
        "settings",
        "owner_settings",
        "config",
        "policy",
        "tool_policy",
        "usage_policy",
        # Auth, devices and revocations.
        "auth",
        "auth_owner",
        "auth_meta",
        "auth_session",
        "passkey_credential",
        "device",
        "device_key",
        "auth_revocation",
        "revocation",
        # Push and monitoring configuration.
        "push_config",
        "push_subscription",
        "notification_config",
        "notifications",
        "monitoring",
        "monitoring_config",
        # Provider/secret references (never values) and MCP references.
        "provider",
        "secret_ref",
        "mcp",
        "mcp_ref",
        "mcp_server",
        "mcp_schedule",
        # Schedules, non-terminal jobs, unpublished outbox and tombstones.
        "schedule",
        "job",
        "outbox",
        "tombstone",
    }
)

EXCLUDED_SNAPSHOT_ENTITIES: frozenset[str] = frozenset(
    {
        "message",
        "message_part",
        "conversation_history",
        "attachment",
        "widget",
        "knowledge_document",
        "knowledge_chunk",
        "embedding",
        "search_vector",
        "emotion_event",
        "usage_ledger",
        "gateway_request",
        "provider_audit",
        "tool_call",
        "tool_audit",
        "worker_heartbeat",
        "delivery_log",
        "audit_log",
        "context_capture",
        "realtime_event",
        "mail_body",
        "job_attempt_output",
    }
)

TRANSIENT_MEDIA_ENTITIES: frozenset[str] = frozenset(
    {
        "audio_chunk",
        "tts_timing",
        "staging_cue",
        "live2d_expression_cue",
        "ephemeral_audio",
        "ephemeral_staging",
    }
)

FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "embedding",
        "search_vector",
        "raw_secret",
        "secret_value",
        "api_key",
        "access_token",
        "refresh_token",
        "password",
        "client_secret",
        "private_key",
        "token",
    }
)

DEFAULT_MAX_PAYLOAD_BYTES = 64 * 1024
DEFAULT_MAX_RECORDS = 1024
DEFAULT_MAX_TOTAL_BYTES = 4 * 1024 * 1024


class SnapshotError(EmergencyError):
    """Base error for emergency snapshot projection failures."""


class SnapshotExcludedError(SnapshotError):
    """An entity type or payload key is not allowed into the snapshot."""


class SnapshotValidationError(SnapshotError):
    """A snapshot entity failed structural validation."""


class SnapshotBudgetExceeded(SnapshotError):
    """The snapshot exceeded its payload, record or total byte budget."""


@dataclass(frozen=True, slots=True)
class SnapshotEntity:
    entity_type: str
    entity_id: str
    payload: Mapping[str, Any]
    scope_kind: ScopeKind = "owner_shared"
    character_id: str | None = None
    entity_version: int = 1
    tombstone: bool = False
    owner_id: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    snapshot_version: int
    entity_type: str
    entity_id: str
    owner_id: str
    scope_kind: ScopeKind
    character_id: str | None
    entity_version: int
    tombstone: bool
    payload: dict[str, Any] | None
    payload_sha256: str | None
    key_version: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class SnapshotSummary:
    snapshot_version: int
    record_count: int
    total_encrypted_bytes: int
    sha256: str
    snapshot_at: datetime


def snapshot_operation_id(snapshot_version: int) -> str:
    return f"snapshot:{snapshot_version}"


def row_aad(
    *,
    table: str,
    entity_type: str,
    entity_id: str,
    version_or_seq: int,
    operation_id: str,
    owner_epoch: int,
    key_id: str,
) -> str:
    """Bind a row to its table, identity, version/sequence, epoch and key."""
    return json.dumps(
        [
            table,
            entity_type,
            entity_id,
            int(version_or_seq),
            operation_id,
            int(owner_epoch),
            key_id,
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    )


def snapshot_aad(
    cipher: EmergencyCipher,
    *,
    snapshot_version: int,
    entity_type: str,
    entity_id: str,
) -> str:
    return row_aad(
        table="snapshot_records",
        entity_type=entity_type,
        entity_id=entity_id,
        version_or_seq=snapshot_version,
        operation_id=snapshot_operation_id(snapshot_version),
        owner_epoch=0,
        key_id=cipher.key_id,
    )


def _check_payload_keys(value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in FORBIDDEN_PAYLOAD_KEYS:
                raise SnapshotExcludedError(f"forbidden snapshot payload key: {key}")
            _check_payload_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_payload_keys(item)


def _canonical_payload_bytes(payload: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SnapshotValidationError(
            "snapshot payload is not JSON serializable"
        ) from exc


def tombstone_snapshot_records(
    conn: sqlite3.Connection,
    *,
    entity_type: str,
    entity_id: str,
    deleted_at: str,
    version: int | None = None,
) -> int:
    """Mark current snapshot records for an entity as tombstones."""
    if version is None:
        cursor = conn.execute(
            "UPDATE snapshot_records SET tombstone = 1, payload = NULL, "
            "payload_sha256 = NULL, updated_at = ? "
            "WHERE entity_type = ? AND entity_id = ?",
            (deleted_at, entity_type, entity_id),
        )
    else:
        cursor = conn.execute(
            "UPDATE snapshot_records SET tombstone = 1, payload = NULL, "
            "payload_sha256 = NULL, version = ?, updated_at = ? "
            "WHERE entity_type = ? AND entity_id = ?",
            (version, deleted_at, entity_type, entity_id),
        )
    return int(cursor.rowcount)


class SnapshotProjector:
    """Track dirty entities and rebuild the versioned encrypted snapshot."""

    def __init__(
        self,
        store: EmergencyStore,
        cipher: EmergencyCipher | None = None,
        *,
        owner_id: str = "owner",
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_records: int = DEFAULT_MAX_RECORDS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        notifier: EmergencyNotifier | None = None,
    ) -> None:
        if max_payload_bytes < 1:
            raise ValueError("max_payload_bytes must be >= 1")
        if max_records < 1:
            raise ValueError("max_records must be >= 1")
        if max_total_bytes < 1:
            raise ValueError("max_total_bytes must be >= 1")
        if not isinstance(owner_id, str) or not owner_id:
            raise ValueError("owner_id must not be empty")
        self._store = store
        self._cipher = cipher or store.cipher
        if self._cipher.key_id != store.cipher.key_id:
            raise KeyMismatchError(
                "snapshot cipher key_id does not match the emergency store"
            )
        self._owner_id = owner_id
        self._max_payload_bytes = max_payload_bytes
        self._max_records = max_records
        self._max_total_bytes = max_total_bytes
        self._notifier: EmergencyNotifier = notifier or StructuredLogNotifier()

    # ------------------------------------------------------------------
    # Dirty tracking
    # ------------------------------------------------------------------
    def mark_dirty(
        self,
        entity_type: str,
        entity_id: str,
        *,
        now: datetime | None = None,
    ) -> None:
        self._validate_entity_type(entity_type)
        if not isinstance(entity_id, str) or not entity_id:
            raise SnapshotValidationError("entity_id is required")
        marked_at = to_iso(now or datetime.now(UTC))
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO snapshot_dirty(entity_type, entity_id, marked_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(entity_type, entity_id) DO UPDATE SET "
                "marked_at = excluded.marked_at",
                (entity_type, entity_id, marked_at),
            )

    def mark_from_outbox_event(
        self,
        event: object,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Mark the event's entity dirty when its type is snapshot-eligible."""
        entity_type = getattr(event, "entity_type", None)
        entity_id = getattr(event, "entity_id", None)
        if not isinstance(entity_type, str) or entity_id is None:
            return False
        if entity_type not in ALLOWED_SNAPSHOT_ENTITIES:
            return False
        self.mark_dirty(entity_type, str(entity_id), now=now)
        return True

    def dirty_entities(self) -> list[tuple[str, str]]:
        with self._store.read_connection() as conn:
            rows = conn.execute(
                "SELECT entity_type, entity_id FROM snapshot_dirty "
                "ORDER BY marked_at, entity_type, entity_id"
            ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def clear_dirty(self) -> int:
        with self._store.write_transaction() as conn:
            cursor = conn.execute("DELETE FROM snapshot_dirty")
            return int(cursor.rowcount)

    # ------------------------------------------------------------------
    # Snapshot rebuild and read-back
    # ------------------------------------------------------------------
    def rebuild(
        self,
        entities: Iterable[SnapshotEntity],
        *,
        now: datetime | None = None,
    ) -> SnapshotSummary:
        snapshot_time = now or datetime.now(UTC)
        if snapshot_time.tzinfo is None:
            snapshot_time = snapshot_time.replace(tzinfo=UTC)
        snapshot_time = snapshot_time.astimezone(UTC)
        materialized = list(entities)
        try:
            if len(materialized) > self._max_records:
                raise SnapshotBudgetExceeded(
                    f"snapshot record budget exceeded: {len(materialized)} "
                    f"> {self._max_records}"
                )
            validated: list[tuple[SnapshotEntity, dict[str, Any], str]] = []
            seen: set[tuple[str, str]] = set()
            for entity in materialized:
                payload, owner_id = self._validate_entity(entity)
                key = (entity.entity_type, entity.entity_id)
                if key in seen:
                    raise SnapshotValidationError(
                        f"duplicate snapshot entity: {key[0]}:{key[1]}"
                    )
                seen.add(key)
                validated.append((entity, payload, owner_id))
            with self._store.write_transaction() as conn:
                return self._rebuild_locked(conn, validated, snapshot_time)
        except SnapshotBudgetExceeded as exc:
            self._notifier.notify(
                "snapshot_rejected",
                reason="snapshot_budget_exceeded",
                details={"detail": str(exc)},
            )
            raise

    def _rebuild_locked(
        self,
        conn: sqlite3.Connection,
        entities: list[tuple[SnapshotEntity, dict[str, Any], str]],
        snapshot_time: datetime,
    ) -> SnapshotSummary:
        meta_row = conn.execute(
            "SELECT last_snapshot_version, key_id FROM emergency_meta WHERE id = 1"
        ).fetchone()
        if meta_row is None:
            raise CorruptionDetected("emergency meta row is missing")
        if str(meta_row[1]) != self._cipher.key_id:
            raise KeyMismatchError(
                "snapshot cipher key_id does not match the emergency database"
            )
        new_version = int(meta_row[0]) + 1
        now_iso = to_iso(snapshot_time)
        rows: list[tuple[object, ...]] = []
        total_bytes = 0
        hasher = sha256()
        for entity, payload, owner_id in sorted(
            entities,
            key=lambda item: (item[0].entity_type, item[0].entity_id),
        ):
            if entity.tombstone:
                encrypted_payload: bytes | None = None
                payload_sha256: str | None = None
            else:
                aad = snapshot_aad(
                    self._cipher,
                    snapshot_version=new_version,
                    entity_type=entity.entity_type,
                    entity_id=entity.entity_id,
                )
                encrypted_payload, payload_sha256 = self._cipher.encrypt_json(
                    payload, aad
                )
                total_bytes += len(encrypted_payload)
                if total_bytes > self._max_total_bytes:
                    raise SnapshotBudgetExceeded(
                        f"snapshot byte budget exceeded: {total_bytes} "
                        f"> {self._max_total_bytes}"
                    )
            hasher.update(
                (
                    f"{entity.entity_type}\x1f{entity.entity_id}\x1f"
                    f"{entity.entity_version}\x1f{int(entity.tombstone)}\x1f"
                    f"{payload_sha256 or ''}\n"
                ).encode()
            )
            rows.append(
                (
                    entity.entity_type,
                    entity.entity_id,
                    owner_id,
                    entity.scope_kind,
                    entity.character_id,
                    entity.entity_version,
                    new_version,
                    int(entity.tombstone),
                    encrypted_payload,
                    payload_sha256,
                    self._cipher.key_version,
                    now_iso,
                )
            )
        conn.execute("DELETE FROM snapshot_records")
        conn.executemany(
            "INSERT INTO snapshot_records(entity_type, entity_id, owner_id, "
            "scope_kind, character_id, version, snapshot_version, tombstone, "
            "payload, payload_sha256, key_version, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        digest = hasher.hexdigest()
        conn.execute(
            "UPDATE emergency_meta SET last_snapshot_version = ?, "
            "last_snapshot_sha256 = ?, last_snapshot_at = ?, updated_at = ? "
            "WHERE id = 1",
            (new_version, digest, now_iso, now_iso),
        )
        conn.execute("DELETE FROM snapshot_dirty")
        return SnapshotSummary(
            snapshot_version=new_version,
            record_count=len(rows),
            total_encrypted_bytes=total_bytes,
            sha256=digest,
            snapshot_at=snapshot_time,
        )

    def load_snapshot(self) -> list[SnapshotRecord]:
        with self._store.read_connection() as conn:
            rows = conn.execute(
                "SELECT entity_type, entity_id, owner_id, scope_kind, "
                "character_id, version, snapshot_version, tombstone, payload, "
                "payload_sha256, key_version, updated_at FROM snapshot_records "
                "ORDER BY entity_type, entity_id"
            ).fetchall()
        records: list[SnapshotRecord] = []
        for row in rows:
            (
                entity_type,
                entity_id,
                owner_id,
                scope_kind,
                character_id,
                version,
                snapshot_version,
                tombstone,
                payload,
                payload_sha256,
                key_version,
                updated_at,
            ) = row
            snapshot_version_value = int(snapshot_version)
            is_tombstone = bool(tombstone)
            if is_tombstone:
                decoded: dict[str, Any] | None = None
                checksum: str | None = None
            else:
                if payload is None or payload_sha256 is None:
                    raise CorruptionDetected("snapshot payload is missing")
                aad = snapshot_aad(
                    self._cipher,
                    snapshot_version=snapshot_version_value,
                    entity_type=str(entity_type),
                    entity_id=str(entity_id),
                )
                decoded = self._cipher.decrypt_json(
                    bytes(payload),
                    str(payload_sha256),
                    aad,
                    key_version=int(key_version),
                )
                checksum = str(payload_sha256)
            records.append(
                SnapshotRecord(
                    snapshot_version=snapshot_version_value,
                    entity_type=str(entity_type),
                    entity_id=str(entity_id),
                    owner_id=str(owner_id),
                    scope_kind=cast(ScopeKind, str(scope_kind)),
                    character_id=(None if character_id is None else str(character_id)),
                    entity_version=int(version),
                    tombstone=is_tombstone,
                    payload=decoded,
                    payload_sha256=checksum,
                    key_version=int(key_version),
                    updated_at=str(updated_at),
                )
            )
        return records

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def _validate_entity_type(self, entity_type: str) -> None:
        if entity_type in TRANSIENT_MEDIA_ENTITIES:
            raise SnapshotExcludedError(
                f"transient media is excluded from emergency snapshots: {entity_type}"
            )
        if entity_type in EXCLUDED_SNAPSHOT_ENTITIES:
            raise SnapshotExcludedError(
                f"entity type is excluded from emergency snapshots: {entity_type}"
            )
        if entity_type not in ALLOWED_SNAPSHOT_ENTITIES:
            raise SnapshotExcludedError(
                f"entity type is not allowed in emergency snapshots: {entity_type}"
            )

    def _validate_entity(self, entity: SnapshotEntity) -> tuple[dict[str, Any], str]:
        self._validate_entity_type(entity.entity_type)
        if not isinstance(entity.entity_id, str) or not entity.entity_id:
            raise SnapshotValidationError("entity_id is required")
        if entity.scope_kind not in EMERGENCY_SCOPE_KINDS:
            raise SnapshotValidationError("invalid snapshot scope_kind")
        if entity.scope_kind == "character":
            if not isinstance(entity.character_id, str) or not entity.character_id:
                raise SnapshotValidationError(
                    "character_id is required for character-scoped snapshot rows"
                )
        elif entity.character_id is not None:
            raise SnapshotValidationError(
                "character_id is only valid for character-scoped snapshot rows"
            )
        if entity.entity_version < 1:
            raise SnapshotValidationError("entity_version must be >= 1")
        owner_id = self._owner_id if entity.owner_id is None else entity.owner_id
        if not isinstance(owner_id, str) or not owner_id:
            raise SnapshotValidationError("owner_id is required")
        payload = dict(entity.payload)
        _check_payload_keys(payload)
        if entity.tombstone:
            payload.setdefault("tombstone", True)
        size = len(_canonical_payload_bytes(payload))
        if size > self._max_payload_bytes:
            raise SnapshotBudgetExceeded(
                f"snapshot payload budget exceeded: {size} > {self._max_payload_bytes}"
            )
        return payload, owner_id
