"""Emergency local store schema, migrations, and error hierarchy (FR-19/20, #37).

The emergency store uses its own SQLite migration history, independent from the
PostgreSQL migrations, so local recovery state can be validated on its own.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar

EMERGENCY_SCHEMA_VERSION = 1
EMERGENCY_MODES = frozenset(
    {"normal", "emergency", "read_only", "recovering", "blocked"}
)
EMERGENCY_SCOPE_KINDS = frozenset({"owner_shared", "character", "system"})
EMERGENCY_JOURNAL_ACTIONS = frozenset({"upsert", "delete", "ack", "receipt"})
# Short aliases used by the snapshot/journal modules.
SCOPE_KINDS = EMERGENCY_SCOPE_KINDS
JOURNAL_ACTIONS = EMERGENCY_JOURNAL_ACTIONS


class EmergencyError(Exception):
    """Base error for emergency local store operations."""


class SchemaMismatchError(EmergencyError):
    """Emergency SQLite schema or migration checksum does not match."""


class KeyMismatchError(EmergencyError):
    """Emergency encryption key ring does not match the stored key identity."""


class CorruptionDetected(EmergencyError):
    """Emergency store integrity or authenticated encryption failed."""


class UnsafeFilesystemError(EmergencyError):
    """Emergency store is on a filesystem that cannot safely host SQLite WAL."""


class PermissionDeniedError(EmergencyError):
    """Emergency store path or file permissions are unsafe."""


class LowDiskError(EmergencyError):
    """Emergency store does not have enough free local disk space."""


class OwnershipUnavailableError(EmergencyError):
    """Emergency single-writer ownership could not be acquired or reached."""


class StaleEpochError(EmergencyError):
    """A writer presented an ownership epoch older than the current owner."""


class VersionConflictError(EmergencyError):
    """An entity version check failed without overwriting the stored version."""


class EphemeralJournalForbidden(EmergencyError):
    """Ephemeral conversation/message data cannot be journaled without expiry."""


@dataclass(frozen=True, slots=True)
class EmergencyMigration:
    """One ordered emergency SQLite schema migration."""

    version: int
    name: str
    sql: str
    checksum: str


def migration_checksum(sql: str) -> str:
    """Return the deterministic SHA-256 checksum of a migration's SQL text."""
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def _migration(version: int, name: str, sql: str) -> EmergencyMigration:
    normalized_sql = sql.strip()
    return EmergencyMigration(
        version=version,
        name=name,
        sql=normalized_sql,
        checksum=migration_checksum(normalized_sql),
    )


_MIGRATION_V1_SQL = """
CREATE TABLE emergency_schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE emergency_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('normal','emergency','read_only','recovering','blocked')),
    owner_epoch INTEGER NOT NULL DEFAULT 0 CHECK (owner_epoch >= 0),
    writer_id TEXT,
    last_snapshot_version INTEGER NOT NULL DEFAULT 0,
    last_snapshot_at TEXT,
    last_snapshot_sha256 TEXT,
    last_sync_at TEXT,
    journal_sequence INTEGER NOT NULL DEFAULT 0,
    key_id TEXT NOT NULL,
    key_version INTEGER NOT NULL CHECK (key_version > 0),
    auth_checked_at TEXT,
    policy_checked_at TEXT,
    settings_checked_at TEXT,
    secret_checked_at TEXT,
    auth_revocation_high_water INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE snapshot_records (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    scope_kind TEXT NOT NULL CHECK (scope_kind IN ('owner_shared','character','system')),
    character_id TEXT,
    version INTEGER NOT NULL CHECK (version >= 1),
    snapshot_version INTEGER NOT NULL CHECK (snapshot_version >= 0),
    tombstone INTEGER NOT NULL DEFAULT 0 CHECK (tombstone IN (0,1)),
    payload BLOB,
    payload_sha256 TEXT,
    key_version INTEGER NOT NULL CHECK (key_version > 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (entity_type, entity_id),
    CHECK (scope_kind <> 'character' OR character_id IS NOT NULL),
    CHECK (
        (tombstone = 1 AND payload IS NULL AND payload_sha256 IS NULL)
        OR (tombstone = 0 AND payload IS NOT NULL AND payload_sha256 IS NOT NULL)
    )
);

CREATE TABLE entity_versions (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 0),
    tombstone INTEGER NOT NULL DEFAULT 0 CHECK (tombstone IN (0,1)),
    last_sequence INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (entity_type, entity_id)
);

CREATE TABLE journal_entries (
    sequence INTEGER PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    owner_id TEXT NOT NULL,
    owner_epoch INTEGER NOT NULL CHECK (owner_epoch > 0),
    scope_kind TEXT NOT NULL CHECK (scope_kind IN ('owner_shared','character','system')),
    character_id TEXT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('upsert','delete','ack','receipt')),
    expected_version INTEGER NOT NULL CHECK (expected_version >= 0),
    new_version INTEGER NOT NULL CHECK (new_version >= 0),
    tombstone INTEGER NOT NULL DEFAULT 0 CHECK (tombstone IN (0,1)),
    encrypted_payload BLOB NOT NULL,
    payload_sha256 TEXT NOT NULL,
    key_version INTEGER NOT NULL CHECK (key_version > 0),
    created_at TEXT NOT NULL,
    expires_at TEXT,
    trace_id TEXT NOT NULL,
    CHECK (scope_kind <> 'character' OR character_id IS NOT NULL),
    CHECK (
        (action IN ('upsert','delete') AND new_version = expected_version + 1)
        OR (action IN ('ack','receipt') AND new_version = expected_version)
    ),
    CHECK (tombstone = 0 OR action = 'delete'),
    CHECK (
        tombstone = 1
        OR entity_type NOT IN ('conversation','message')
        OR expires_at IS NOT NULL
    )
);

CREATE TABLE emergency_outbox (
    event_id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL REFERENCES journal_entries(sequence) ON DELETE CASCADE,
    owner_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    published_at TEXT,
    retry_state TEXT NOT NULL DEFAULT 'pending' CHECK (retry_state IN ('pending','retry','published'))
);

CREATE TABLE snapshot_dirty (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    marked_at TEXT NOT NULL,
    PRIMARY KEY (entity_type, entity_id)
);

CREATE INDEX snapshot_records_scope
    ON snapshot_records (owner_id, scope_kind, character_id);

CREATE INDEX snapshot_records_snapshot
    ON snapshot_records (snapshot_version);

CREATE INDEX journal_entries_entity
    ON journal_entries (entity_type, entity_id, sequence);

CREATE INDEX journal_entries_expiry
    ON journal_entries (expires_at)
    WHERE expires_at IS NOT NULL;

CREATE INDEX emergency_outbox_pending
    ON emergency_outbox (retry_state, sequence)
    WHERE retry_state <> 'published';
"""

EMERGENCY_MIGRATIONS: tuple[EmergencyMigration, ...] = (
    _migration(1, "emergency_core", _MIGRATION_V1_SQL),
)


def to_iso(value: datetime) -> str:
    """Format a datetime as a UTC ISO-8601 timestamp."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    """Parse a stored UTC ISO-8601 timestamp."""
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp must be a non-empty ISO string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class EmergencyMeta(dict[str, Any]):
    """Emergency meta row supporting both mapping and attribute access."""

    _ALIASES: ClassVar[dict[str, str]] = {
        "snapshot_version": "last_snapshot_version",
        "snapshot_at": "last_snapshot_at",
        "snapshot_sha256": "last_snapshot_sha256",
    }

    def __getattr__(self, name: str) -> Any:
        key = self._ALIASES.get(name, name)
        try:
            return self[key]
        except KeyError:
            raise AttributeError(name) from None


def read_emergency_meta(conn: sqlite3.Connection) -> EmergencyMeta:
    """Read the singleton emergency meta row from a SQLite connection."""
    cursor = conn.execute("SELECT * FROM emergency_meta WHERE id = 1")
    row = cursor.fetchone()
    if row is None:
        raise CorruptionDetected("emergency meta row is missing")
    description = cursor.description
    if description is None:
        raise CorruptionDetected("emergency meta row is invalid")
    columns = [column[0] for column in description]
    return EmergencyMeta(dict(zip(columns, row, strict=True)))
