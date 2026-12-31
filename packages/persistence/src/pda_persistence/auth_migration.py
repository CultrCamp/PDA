"""Idempotent single-transaction migration of legacy ``auth_state`` JSONB (#463).

The normalized authentication tables (ADR-036, revision 0045) replace the
single ``auth_state`` JSONB aggregate. This module migrates the legacy
aggregate inside a transaction owned by the caller (Alembic ``op.get_bind()``
or ``AsyncConnection.run_sync``), verifies the result before committing,
records one audit event and drops ``auth_state`` only after verification
succeeds.
"""

from __future__ import annotations

import base64
import binascii
import math
import re
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from sqlalchemy import Connection, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from pda_persistence.schema import (
    auth_attempt,
    auth_audit,
    auth_challenge,
    auth_meta,
    auth_revocation,
    auth_session,
    device,
    device_key,
    owner,
    passkey_credential,
    recovery_code,
    session_token,
    setup_token,
)

# The legacy aggregate is intentionally absent from ``schema.py``: revision
# 0047 drops it in the same verified transaction. This local table definition
# keeps the migration module self-contained and still recreatable in tests.
_legacy_metadata = sa.MetaData()
auth_state = sa.Table(
    "auth_state",
    _legacy_metadata,
    sa.Column(
        "singleton",
        sa.Boolean(),
        primary_key=True,
        server_default=sa.text("true"),
    ),
    sa.Column("state", JSONB(), nullable=False),
    sa.CheckConstraint("singleton", name="auth_state_singleton_check"),
    sa.CheckConstraint("state->>'schema_version' = '1'", name="auth_state_state_check"),
)

NORMALIZED_AUTH_TABLES = frozenset(
    {
        "owner",
        "passkey_credential",
        "device",
        "device_key",
        "auth_session",
        "session_token",
        "auth_challenge",
        "recovery_code",
        "setup_token",
        "auth_attempt",
        "auth_revocation",
        "auth_meta",
        "auth_audit",
    }
)

_ZERO_ROW_TABLES = (
    auth_session,
    session_token,
    auth_challenge,
    auth_attempt,
    device,
    device_key,
    auth_revocation,
)

_AUDIT_COLUMNS = (
    "id",
    "event",
    "outcome",
    "trace_id",
    "occurred_at",
    "actor_id",
    "session_id",
    "target_id",
    "status_code",
    "error_code",
    "device_id",
    "credential_id",
    "key_id",
    "assurance_level",
    "reason",
)

_BASE64URL = re.compile(r"^[A-Za-z0-9_-]+$")


class AuthMigrationError(RuntimeError):
    """The legacy authentication state cannot be migrated safely."""


@dataclass(frozen=True, slots=True)
class AuthStateMigrationReport:
    already_migrated: bool = False
    revision: str = "0047"
    owner_id: UUID | None = None
    credentials: int = 0
    recovery_codes: int = 0
    setup_tokens: int = 0
    discarded_sessions: int = 0
    discarded_challenges: int = 0
    discarded_attempts: int = 0
    audit_inserted: bool = False


@dataclass(slots=True)
class _ExpectedMigration:
    owner_id: UUID | None
    owner_created_at: datetime | None = None
    owner_event_sequence: int = 0
    credentials: list[dict[str, Any]] = field(default_factory=list)
    recovery_codes: list[dict[str, Any]] = field(default_factory=list)
    setup_tokens: list[dict[str, Any]] = field(default_factory=list)
    discarded_sessions: int = 0
    discarded_challenges: int = 0
    discarded_attempts: int = 0
    reason: str = ""
    trace_id: UUID = field(default_factory=lambda: uuid5(NAMESPACE_URL, "pda:auth"))
    audit_values: dict[str, Any] = field(default_factory=dict)
    discarded_secrets: tuple[str, ...] = ()
    audit_forbidden: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def migrate_auth_state_to_normalized(
    connection: Connection,
    *,
    now: datetime | None = None,
    revision: str = "0047",
    _verify_hook: Callable[[Connection], None] | None = None,
) -> AuthStateMigrationReport:
    """Migrate ``auth_state`` JSONB into normalized tables in one transaction.

    The caller owns the transaction: the function never commits or rolls back.
    Any raised :class:`AuthMigrationError` leaves the decision to roll back to
    the caller's transaction context (Alembic or ``engine.begin()``).
    """
    moment = _normalize_now(now)
    inspector = sa.inspect(connection)
    table_names = set(inspector.get_table_names())

    if "auth_state" not in table_names:
        _verify_noop_target(connection, table_names)
        return AuthStateMigrationReport(already_migrated=True, revision=revision)

    missing = NORMALIZED_AUTH_TABLES - table_names
    if missing:
        raise AuthMigrationError(
            f"normalized auth tables are missing: {sorted(missing)}"
        )

    state = _read_auth_state(connection)
    expected = _build_expected(state, moment, revision)
    before_audit = _audit_snapshot(connection)

    _ensure_owner(connection, expected, moment)
    _apply_normalized_rows(connection, expected)
    _ensure_auth_meta(connection)
    audit_inserted, inserted_id = _ensure_audit_row(connection, expected)

    if _verify_hook is not None:
        _verify_hook(connection)

    _verify_migrated(
        connection,
        expected,
        moment,
        before_audit=before_audit,
        inserted_id=inserted_id,
        audit_inserted=audit_inserted,
    )

    auth_state.drop(connection)

    return AuthStateMigrationReport(
        already_migrated=False,
        revision=revision,
        owner_id=expected.owner_id,
        credentials=len(expected.credentials),
        recovery_codes=len(expected.recovery_codes),
        setup_tokens=len(expected.setup_tokens),
        discarded_sessions=expected.discarded_sessions,
        discarded_challenges=expected.discarded_challenges,
        discarded_attempts=expected.discarded_attempts,
        audit_inserted=audit_inserted,
    )


# ---------------------------------------------------------------------------
# Input parsing
# ---------------------------------------------------------------------------


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _read_auth_state(connection: Connection) -> dict[str, Any]:
    # The legacy aggregate is consumed with a data-modifying statement instead
    # of a plain SELECT. ``auth_state`` is dropped after verification in this
    # same transaction, so removing the row is never observable on its own and
    # any failure rolls the whole transaction back. Consuming the row also
    # avoids keeping an open relation reference for the rest of the
    # transaction, which would otherwise block the DROP TABLE below.
    result = connection.execute(
        sa.delete(auth_state)
        .where(auth_state.c.singleton.is_(True))
        .returning(auth_state.c.state)
    )
    try:
        row = result.first()
    finally:
        result.close()
    if row is None:
        raise AuthMigrationError("auth_state singleton row is missing")
    state = row[0]
    if not isinstance(state, dict):
        raise AuthMigrationError("auth_state state must be a JSON object")
    if state.get("schema_version") != 1:
        raise AuthMigrationError("auth_state schema_version must be 1")
    return state


def _verify_noop_target(connection: Connection, table_names: set[str]) -> None:
    missing = NORMALIZED_AUTH_TABLES - table_names
    if missing:
        raise AuthMigrationError(
            f"normalized auth tables are missing: {sorted(missing)}"
        )
    result = connection.execute(
        select(auth_meta.c.singleton).where(auth_meta.c.singleton.is_(True))
    )
    try:
        row = result.first()
    finally:
        result.close()
    if row is None:
        raise AuthMigrationError("auth_meta singleton row is missing")


def _fetch_all_mappings(connection: Connection, statement: Any) -> list[dict[str, Any]]:
    result = connection.execute(statement)
    try:
        return [dict(row) for row in result.mappings().all()]
    finally:
        result.close()


def _fetch_scalar_one(connection: Connection, statement: Any) -> Any:
    result = connection.execute(statement)
    try:
        return result.scalar_one()
    finally:
        result.close()


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise AuthMigrationError(f"{name} must be an object")
    return value


def _require_list(value: Any, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise AuthMigrationError(f"{name} must be a list")
    return value


def _require_field(mapping: Mapping[str, Any], field_name: str, context: str) -> Any:
    if field_name not in mapping:
        raise AuthMigrationError(f"{context} is missing {field_name}")
    return mapping[field_name]


def _parse_uuid(value: Any, name: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise AuthMigrationError(f"{name} must be a UUID string")
    try:
        return UUID(value)
    except ValueError as exc:
        raise AuthMigrationError(f"{name} is not a valid UUID") from exc


def _parse_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AuthMigrationError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise AuthMigrationError(f"{name} must be finite")
    return number


def _parse_timestamp(value: Any, name: str) -> datetime:
    number = _parse_number(value, name)
    try:
        return datetime.fromtimestamp(number, tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise AuthMigrationError(f"{name} is out of range") from exc


def _parse_int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AuthMigrationError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise AuthMigrationError(f"{name} must be at least {minimum}")
    return value


def _decode_base64url(value: Any, name: str) -> bytes:
    if not isinstance(value, str) or not _BASE64URL.match(value):
        raise AuthMigrationError(f"{name} is not base64url encoded")
    if len(value) % 4 == 1:
        raise AuthMigrationError(f"{name} has an invalid base64url length")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, binascii.Error) as exc:
        raise AuthMigrationError(f"{name} is not valid base64url") from exc


# ---------------------------------------------------------------------------
# Minimal CBOR reader for COSE public key inspection
# ---------------------------------------------------------------------------


class _CborDecodeError(ValueError):
    pass


def _read_cbor_uint(data: bytes, offset: int, additional: int) -> tuple[int, int]:
    if additional < 24:
        return additional, offset
    sizes = {24: 1, 25: 2, 26: 4, 27: 8}
    size = sizes.get(additional)
    if size is None:
        raise _CborDecodeError("unsupported CBOR length encoding")
    end = offset + size
    if end > len(data):
        raise _CborDecodeError("truncated CBOR length")
    return int.from_bytes(data[offset:end], "big"), end


def _decode_cbor_item(data: bytes, offset: int) -> tuple[Any, int]:
    if offset >= len(data):
        raise _CborDecodeError("unexpected end of CBOR data")
    initial = data[offset]
    offset += 1
    major = initial >> 5
    additional = initial & 0x1F

    if major in (0, 1):
        value, offset = _read_cbor_uint(data, offset, additional)
        return (value if major == 0 else -1 - value), offset
    if major in (2, 3):
        length, offset = _read_cbor_uint(data, offset, additional)
        end = offset + length
        if end > len(data):
            raise _CborDecodeError("truncated CBOR string")
        raw = data[offset:end]
        if major == 2:
            return bytes(raw), end
        try:
            return raw.decode("utf-8"), end
        except UnicodeDecodeError as exc:
            raise _CborDecodeError("invalid CBOR text string") from exc
    if major == 4:
        length, offset = _read_cbor_uint(data, offset, additional)
        items: list[Any] = []
        for _ in range(length):
            item, offset = _decode_cbor_item(data, offset)
            items.append(item)
        return items, offset
    if major == 5:
        length, offset = _read_cbor_uint(data, offset, additional)
        mapping: dict[Any, Any] = {}
        for _ in range(length):
            key, offset = _decode_cbor_item(data, offset)
            value, offset = _decode_cbor_item(data, offset)
            if not isinstance(key, (int, str, bytes)):
                raise _CborDecodeError("unsupported CBOR map key")
            mapping[key] = value
        return mapping, offset
    if major == 6:
        _, offset = _decode_cbor_item(data, offset)
        return _decode_cbor_item(data, offset)
    if major == 7:
        if additional == 20:
            return False, offset
        if additional == 21:
            return True, offset
        if additional in (22, 23):
            return None, offset
        if additional < 24:
            return additional, offset
        if additional == 24:
            if offset >= len(data):
                raise _CborDecodeError("truncated CBOR simple value")
            return data[offset], offset + 1
        float_formats = {25: (">e", 2), 26: (">f", 4), 27: (">d", 8)}
        float_format = float_formats.get(additional)
        if float_format is None:
            raise _CborDecodeError("unsupported CBOR simple value")
        fmt, size = float_format
        end = offset + size
        if end > len(data):
            raise _CborDecodeError("truncated CBOR float")
        return struct.unpack(fmt, data[offset:end])[0], end
    raise _CborDecodeError("unsupported CBOR major type")


def _decode_cbor(data: bytes) -> Any:
    value, offset = _decode_cbor_item(data, 0)
    if offset != len(data):
        raise _CborDecodeError("trailing bytes after CBOR item")
    return value


def _validate_cose_public_key(cose: bytes) -> Mapping[Any, Any]:
    try:
        decoded = _decode_cbor(cose)
    except _CborDecodeError as exc:
        raise AuthMigrationError("credential COSE public key is malformed") from exc
    if not isinstance(decoded, dict):
        raise AuthMigrationError("credential COSE public key is not a map")
    if -4 in decoded or "d" in decoded or b"d" in decoded:
        raise AuthMigrationError(
            "credential COSE public key contains a private key parameter"
        )
    return decoded


def _parse_credential(
    key: str,
    credential: Mapping[str, Any],
    owner_id: UUID,
    now: datetime,
) -> dict[str, Any]:
    if credential.get("id") != key:
        raise AuthMigrationError("credential key does not match credential id")
    data = _decode_base64url(
        _require_field(credential, "data", f"credential {key}"), "credential data"
    )
    if len(data) < 18:
        raise AuthMigrationError("credential data is too short")
    aaguid_bytes = data[:16]
    credential_id_length = int.from_bytes(data[16:18], "big")
    start = 18
    end = start + credential_id_length
    if credential_id_length == 0 or end > len(data):
        raise AuthMigrationError("credential data credential id length is invalid")
    credential_id = data[start:end]
    cose_public_key = data[end:]
    if not cose_public_key:
        raise AuthMigrationError("credential data has no COSE public key")
    _validate_cose_public_key(cose_public_key)
    if _decode_base64url(key, "credential id") != credential_id:
        raise AuthMigrationError("credential id does not match credential data")

    sign_count = _parse_int(
        _require_field(credential, "counter", f"credential {key}"),
        "credential counter",
        minimum=0,
    )
    flags = _parse_int(
        _require_field(credential, "flags", f"credential {key}"),
        "credential flags",
        minimum=0,
    )
    label = _require_field(credential, "label", f"credential {key}")
    if not isinstance(label, str) or not 1 <= len(label) <= 80:
        raise AuthMigrationError("credential label must be 1..80 characters")
    revoked = credential.get("revoked", False)
    if not isinstance(revoked, bool):
        raise AuthMigrationError("credential revoked flag must be a boolean")

    backup_eligible: bool | None = None
    backup_state: bool | None = None
    if flags > 0:
        backup_eligible = bool(flags & 0x08)
        backup_state = bool(flags & 0x10)

    return {
        "id": uuid5(NAMESPACE_URL, f"pda:passkey_credential:{key}"),
        "owner_id": owner_id,
        "credential_id": key,
        "public_key": cose_public_key,
        "aaguid": UUID(bytes=aaguid_bytes),
        "transports": [],
        "sign_count": sign_count,
        "flags": flags,
        "backup_eligible": backup_eligible,
        "backup_state": backup_state,
        "label": label,
        "created_at": now,
        "last_used_at": None,
        "revoked_at": now if revoked else None,
        "revoked_reason": "legacy_revoked" if revoked else None,
    }


def _parse_recovery_codes(
    entries: list[Any],
    owner_id: UUID | None,
    now: datetime,
) -> list[dict[str, Any]]:
    now_ts = now.timestamp()
    rows: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise AuthMigrationError("recovery entry must be an object")
        if entry.get("used"):
            continue
        expires_value = _require_field(entry, "expires", "recovery entry")
        expires_ts = _parse_number(expires_value, "recovery expires")
        if not expires_ts > now_ts:
            continue
        if owner_id is None:
            raise AuthMigrationError("valid recovery codes require an owner_id")
        salt = _require_field(entry, "salt", "recovery entry")
        digest = _require_field(entry, "digest", "recovery entry")
        if not isinstance(salt, str) or not salt:
            raise AuthMigrationError("recovery salt must be a non-empty string")
        if not isinstance(digest, str) or not digest:
            raise AuthMigrationError("recovery digest must be a non-empty string")
        rows.append(
            {
                "id": uuid5(
                    NAMESPACE_URL,
                    f"pda:recovery_code:{owner_id}:{index}:{salt}:{digest}",
                ),
                "owner_id": owner_id,
                "generation": 1,
                "salt": salt,
                "digest": digest,
                "created_at": now,
                "expires_at": _parse_timestamp(expires_ts, "recovery expires"),
                "used_at": None,
                "revoked_at": None,
            }
        )
    return rows


def _parse_setup_tokens(
    state: Mapping[str, Any], owner_id: UUID | None
) -> list[dict[str, Any]]:
    if owner_id is not None:
        return []
    setup_hash = state.get("setup_hash")
    if not setup_hash:
        return []
    if not isinstance(setup_hash, str):
        raise AuthMigrationError("setup_hash must be a string")
    setup_expires = state.get("setup_expires")
    if setup_expires is None:
        return []
    expires_ts = _parse_number(setup_expires, "setup_expires")
    if not expires_ts > 0:
        return []
    return [
        {
            "token_hash": setup_hash,
            "expires_at": _parse_timestamp(expires_ts, "setup_expires"),
            "consumed_at": None,
        }
    ]


def _discarded_secret_markers(state: Mapping[str, Any]) -> tuple[str, ...]:
    markers: list[str] = []
    sessions = state.get("sessions")
    if isinstance(sessions, Mapping):
        for key, item in sessions.items():
            if isinstance(key, str) and key:
                markers.append(key)
            if isinstance(item, Mapping):
                for field_name in ("secret_hash", "csrf_hash"):
                    value = item.get(field_name)
                    if isinstance(value, str) and value:
                        markers.append(value)
    challenges = state.get("challenges")
    if isinstance(challenges, Mapping):
        for key in challenges:
            if isinstance(key, str) and key:
                markers.append(key)
    credentials = state.get("credentials")
    if isinstance(credentials, Mapping):
        for item in credentials.values():
            if isinstance(item, Mapping):
                data = item.get("data")
                if isinstance(data, str) and data:
                    markers.append(data)
    return tuple(dict.fromkeys(markers))


def _audit_forbidden_markers(
    state: Mapping[str, Any],
    discarded_secrets: tuple[str, ...],
) -> tuple[str, ...]:
    markers = list(discarded_secrets)
    setup_hash = state.get("setup_hash")
    if isinstance(setup_hash, str) and setup_hash:
        markers.append(setup_hash)
    recovery = state.get("recovery")
    if isinstance(recovery, list):
        for entry in recovery:
            if isinstance(entry, Mapping):
                for field_name in ("salt", "digest"):
                    value = entry.get(field_name)
                    if isinstance(value, str) and value:
                        markers.append(value)
    return tuple(dict.fromkeys(markers))


def _build_expected(
    state: Mapping[str, Any], now: datetime, revision: str
) -> _ExpectedMigration:
    owner_raw = state.get("owner_id")
    owner_id = None if owner_raw is None else _parse_uuid(owner_raw, "owner_id")

    credentials_raw = _require_mapping(state.get("credentials"), "credentials")
    if credentials_raw and owner_id is None:
        raise AuthMigrationError("credentials require an owner_id")
    credential_rows: list[dict[str, Any]] = []
    for key in sorted(credentials_raw):
        if not isinstance(key, str):
            raise AuthMigrationError("credential key must be a string")
        credential = credentials_raw[key]
        if not isinstance(credential, Mapping):
            raise AuthMigrationError("credential entry must be an object")
        assert owner_id is not None
        credential_rows.append(_parse_credential(key, credential, owner_id, now))

    recovery_entries = _require_list(state.get("recovery"), "recovery")
    recovery_rows = _parse_recovery_codes(recovery_entries, owner_id, now)
    setup_rows = _parse_setup_tokens(state, owner_id)

    sessions = _require_mapping(state.get("sessions"), "sessions")
    challenges = _require_mapping(state.get("challenges"), "challenges")
    attempts = _require_mapping(state.get("attempts"), "attempts")
    discarded_attempts = 0
    for entries in attempts.values():
        if not isinstance(entries, list):
            raise AuthMigrationError("attempts entries must be lists")
        discarded_attempts += len(entries)

    owner_label = str(owner_id) if owner_id is not None else "none"
    reason = (
        f"migrated owner={owner_label} credentials={len(credential_rows)} "
        f"recovery={len(recovery_rows)} setup={len(setup_rows)}; "
        f"discarded sessions={len(sessions)} challenges={len(challenges)} "
        f"attempts={discarded_attempts}"
    )
    trace_id = uuid5(NAMESPACE_URL, f"pda:auth_migration:{revision}")
    discarded_secrets = _discarded_secret_markers(state)
    audit_forbidden = _audit_forbidden_markers(state, discarded_secrets)
    return _ExpectedMigration(
        owner_id=owner_id,
        credentials=credential_rows,
        recovery_codes=recovery_rows,
        setup_tokens=setup_rows,
        discarded_sessions=len(sessions),
        discarded_challenges=len(challenges),
        discarded_attempts=discarded_attempts,
        reason=reason,
        trace_id=trace_id,
        audit_values={
            "event": "auth.migrated",
            "outcome": "ok",
            "trace_id": trace_id,
            "occurred_at": now,
            "actor_id": owner_id,
            "session_id": None,
            "target_id": "auth_state",
            "status_code": 200,
            "error_code": None,
            "device_id": None,
            "credential_id": None,
            "key_id": None,
            "assurance_level": None,
            "reason": reason,
        },
        discarded_secrets=discarded_secrets,
        audit_forbidden=audit_forbidden,
    )


# ---------------------------------------------------------------------------
# Applying rows
# ---------------------------------------------------------------------------


def _ensure_owner(
    connection: Connection, expected: _ExpectedMigration, now: datetime
) -> None:
    rows = _fetch_all_mappings(
        connection,
        select(
            owner.c.id,
            owner.c.singleton,
            owner.c.created_at,
            owner.c.event_sequence,
        ),
    )
    if expected.owner_id is None:
        if rows:
            raise AuthMigrationError(
                "owner table is not empty while auth_state has no owner_id"
            )
        return
    if len(rows) > 1:
        raise AuthMigrationError("owner table must contain at most one row")
    if rows:
        row = rows[0]
        if row["id"] != expected.owner_id:
            raise AuthMigrationError("owner table contains a different owner id")
        if row["singleton"] is not True:
            raise AuthMigrationError("owner row must be the singleton")
        expected.owner_created_at = row["created_at"]
        expected.owner_event_sequence = int(row["event_sequence"])
        connection.execute(
            update(owner)
            .where(owner.c.id == expected.owner_id)
            .values(display_name=None, updated_at=now)
        )
        return
    connection.execute(
        owner.insert().values(
            id=expected.owner_id,
            singleton=True,
            created_at=now,
            display_name=None,
            updated_at=now,
            event_sequence=0,
        )
    )
    expected.owner_created_at = now
    expected.owner_event_sequence = 0


def _normalize_credential_row(row: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    normalized["public_key"] = bytes(row["public_key"])
    normalized["transports"] = list(row["transports"] or [])
    return normalized


def _credential_signature(
    row: Mapping[str, Any], *, include_created_at: bool
) -> tuple[Any, ...]:
    fields = (
        "id",
        "owner_id",
        "credential_id",
        "public_key",
        "aaguid",
        "transports",
        "sign_count",
        "flags",
        "backup_eligible",
        "backup_state",
        "label",
        "last_used_at",
        "revoked_at",
        "revoked_reason",
    )
    values = [row[field_name] for field_name in fields]
    if include_created_at:
        values.append(row["created_at"])
    return tuple(values)


def _recovery_signature(
    row: Mapping[str, Any], *, include_created_at: bool
) -> tuple[Any, ...]:
    fields = (
        "id",
        "owner_id",
        "generation",
        "salt",
        "digest",
        "expires_at",
        "used_at",
        "revoked_at",
    )
    values = [row[field_name] for field_name in fields]
    if include_created_at:
        values.append(row["created_at"])
    return tuple(values)


def _setup_signature(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        row["token_hash"],
        row["expires_at"],
        row["consumed_at"],
    )


def _reconcile_existing_rows(
    existing: list[dict[str, Any]],
    expected_rows: list[dict[str, Any]],
    *,
    name: str,
    key_field: str,
    signature: Callable[..., tuple[Any, ...]],
    has_created_at: bool,
) -> None:
    if len(existing) != len(expected_rows):
        raise AuthMigrationError(f"{name} is not empty and does not match auth_state")
    existing_by_key = {row[key_field]: row for row in existing}
    expected_by_key = {row[key_field]: row for row in expected_rows}
    if existing_by_key.keys() != expected_by_key.keys():
        raise AuthMigrationError(f"{name} is not empty and does not match auth_state")
    for key, expected in expected_by_key.items():
        current = existing_by_key[key]
        if has_created_at:
            current_signature = signature(current, include_created_at=False)
            expected_signature = signature(expected, include_created_at=False)
        else:
            current_signature = signature(current)
            expected_signature = signature(expected)
        if current_signature != expected_signature:
            raise AuthMigrationError(
                f"{name} is not empty and does not match auth_state"
            )
        if has_created_at:
            expected["created_at"] = current["created_at"]


def _apply_normalized_rows(
    connection: Connection, expected: _ExpectedMigration
) -> None:
    existing_credentials = [
        _normalize_credential_row(row)
        for row in _fetch_all_mappings(connection, select(passkey_credential))
    ]
    existing_recovery = _fetch_all_mappings(connection, select(recovery_code))
    existing_setup = _fetch_all_mappings(connection, select(setup_token))
    has_existing = bool(existing_credentials or existing_recovery or existing_setup)
    if has_existing:
        _reconcile_existing_rows(
            existing_credentials,
            expected.credentials,
            name="passkey_credential",
            key_field="id",
            signature=_credential_signature,
            has_created_at=True,
        )
        _reconcile_existing_rows(
            existing_recovery,
            expected.recovery_codes,
            name="recovery_code",
            key_field="id",
            signature=_recovery_signature,
            has_created_at=True,
        )
        _reconcile_existing_rows(
            existing_setup,
            expected.setup_tokens,
            name="setup_token",
            key_field="token_hash",
            signature=_setup_signature,
            has_created_at=False,
        )
        return
    if expected.credentials:
        connection.execute(passkey_credential.insert(), expected.credentials)
    if expected.recovery_codes:
        connection.execute(recovery_code.insert(), expected.recovery_codes)
    if expected.setup_tokens:
        connection.execute(setup_token.insert(), expected.setup_tokens)


def _ensure_auth_meta(connection: Connection) -> None:
    connection.execute(
        pg_insert(auth_meta)
        .values(
            singleton=True,
            schema_version=1,
            revocation_high_water=0,
            restore_guard_at=None,
        )
        .on_conflict_do_nothing(index_elements=["singleton"])
    )


def _audit_snapshot(connection: Connection) -> list[tuple[Any, ...]]:
    statement = select(*(auth_audit.c[name] for name in _AUDIT_COLUMNS)).order_by(
        auth_audit.c.id
    )
    result = connection.execute(statement)
    try:
        return [tuple(row) for row in result.all()]
    finally:
        result.close()


def _ensure_audit_row(
    connection: Connection, expected: _ExpectedMigration
) -> tuple[bool, int]:
    existing = _fetch_all_mappings(
        connection,
        select(*(auth_audit.c[name] for name in _AUDIT_COLUMNS)).where(
            auth_audit.c.trace_id == expected.trace_id
        ),
    )
    if len(existing) > 1:
        raise AuthMigrationError("multiple migration audit rows share one trace_id")
    if existing:
        row = existing[0]
        if row["event"] != expected.audit_values["event"]:
            raise AuthMigrationError("migration trace_id collides with another event")
        for name in _AUDIT_COLUMNS:
            if name in ("id", "occurred_at"):
                continue
            if row[name] != expected.audit_values[name]:
                raise AuthMigrationError("existing migration audit row does not match")
        if row["occurred_at"] is None:
            raise AuthMigrationError("existing migration audit row has no timestamp")
        return False, int(row["id"])
    inserted_id = _fetch_scalar_one(
        connection,
        auth_audit.insert().values(**expected.audit_values).returning(auth_audit.c.id),
    )
    return True, int(inserted_id)


# ---------------------------------------------------------------------------
# Pre-commit verification
# ---------------------------------------------------------------------------


def _verify_owner(
    connection: Connection, expected: _ExpectedMigration, now: datetime
) -> None:
    rows = _fetch_all_mappings(
        connection,
        select(
            owner.c.id,
            owner.c.singleton,
            owner.c.created_at,
            owner.c.display_name,
            owner.c.updated_at,
            owner.c.event_sequence,
        ),
    )
    if expected.owner_id is None:
        if rows:
            raise AuthMigrationError(
                "owner table is not empty while auth_state has no owner_id"
            )
        return
    if len(rows) != 1:
        raise AuthMigrationError("expected exactly one owner row after migration")
    row = rows[0]
    if row["id"] != expected.owner_id or row["singleton"] is not True:
        raise AuthMigrationError("owner row identity mismatch after migration")
    if row["created_at"] != expected.owner_created_at:
        raise AuthMigrationError("owner created_at mismatch after migration")
    if row["display_name"] is not None:
        raise AuthMigrationError("owner display_name mismatch after migration")
    if row["updated_at"] != now:
        raise AuthMigrationError("owner updated_at mismatch after migration")
    if int(row["event_sequence"]) != expected.owner_event_sequence:
        raise AuthMigrationError("owner event_sequence mismatch after migration")


def _verify_credentials(
    connection: Connection, expected: _ExpectedMigration
) -> list[dict[str, Any]]:
    rows = [
        _normalize_credential_row(row)
        for row in _fetch_all_mappings(connection, select(passkey_credential))
    ]
    if len(rows) != len(expected.credentials):
        raise AuthMigrationError("passkey_credential count mismatch after migration")
    by_id = {row["id"]: row for row in rows}
    for expected_row in expected.credentials:
        row = by_id.get(expected_row["id"])
        if row is None:
            raise AuthMigrationError("passkey_credential row is missing")
        if _credential_signature(row, include_created_at=True) != _credential_signature(
            expected_row, include_created_at=True
        ):
            raise AuthMigrationError("passkey_credential fields mismatch")
        _validate_cose_public_key(row["public_key"])
    return rows


def _verify_setup_tokens(
    connection: Connection, expected: _ExpectedMigration
) -> list[dict[str, Any]]:
    rows = _fetch_all_mappings(connection, select(setup_token))
    if len(rows) != len(expected.setup_tokens):
        raise AuthMigrationError("setup_token count mismatch after migration")
    expected_by_hash = {row["token_hash"]: row for row in expected.setup_tokens}
    for row in rows:
        expected_row = expected_by_hash.get(row["token_hash"])
        if expected_row is None:
            raise AuthMigrationError("unexpected setup_token row after migration")
        if _setup_signature(row) != _setup_signature(expected_row):
            raise AuthMigrationError("setup_token fields mismatch after migration")
    return rows


def _verify_recovery_codes(
    connection: Connection, expected: _ExpectedMigration
) -> list[dict[str, Any]]:
    rows = _fetch_all_mappings(connection, select(recovery_code))
    if len(rows) != len(expected.recovery_codes):
        raise AuthMigrationError("recovery_code count mismatch after migration")
    actual_signatures = sorted(
        (_recovery_signature(row, include_created_at=True) for row in rows),
        key=lambda values: values[0],
    )
    expected_signatures = sorted(
        (
            _recovery_signature(row, include_created_at=True)
            for row in expected.recovery_codes
        ),
        key=lambda values: values[0],
    )
    if actual_signatures != expected_signatures:
        raise AuthMigrationError("recovery_code fields mismatch after migration")
    return rows


def _verify_zero_tables(connection: Connection) -> None:
    for table in _ZERO_ROW_TABLES:
        count = _fetch_scalar_one(
            connection, select(sa.func.count()).select_from(table)
        )
        if int(count) != 0:
            raise AuthMigrationError(
                f"{table.name} must be empty after migration, found {count}"
            )


def _verify_auth_meta(connection: Connection) -> None:
    rows = _fetch_all_mappings(connection, select(auth_meta))
    if len(rows) != 1:
        raise AuthMigrationError("auth_meta must contain exactly one singleton row")
    row = rows[0]
    if (
        row["singleton"] is not True
        or row["schema_version"] != 1
        or row["revocation_high_water"] != 0
        or row["restore_guard_at"] is not None
    ):
        raise AuthMigrationError("auth_meta singleton does not match migration state")


def _verify_audit(
    connection: Connection,
    expected: _ExpectedMigration,
    *,
    before_audit: list[tuple[Any, ...]],
    inserted_id: int,
    audit_inserted: bool,
) -> None:
    after = _audit_snapshot(connection)
    if audit_inserted:
        if len(after) != len(before_audit) + 1:
            raise AuthMigrationError("auth_audit row count changed unexpectedly")
        remaining = [row for row in after if row[0] != inserted_id]
        if remaining != before_audit:
            raise AuthMigrationError("existing auth_audit rows were modified")
    elif after != before_audit:
        raise AuthMigrationError("existing auth_audit rows were modified")

    rows = _fetch_all_mappings(
        connection,
        select(*(auth_audit.c[name] for name in _AUDIT_COLUMNS)).where(
            auth_audit.c.id == inserted_id
        ),
    )
    if not rows:
        raise AuthMigrationError("migration audit row is missing")
    row = rows[0]
    for name in _AUDIT_COLUMNS:
        if name == "id":
            continue
        if name == "occurred_at":
            if row[name] is None:
                raise AuthMigrationError("migration audit occurred_at is missing")
            continue
        if row[name] != expected.audit_values[name]:
            raise AuthMigrationError(f"migration audit field {name} mismatch")


def _verify_no_plaintext_secrets(
    connection: Connection,
    expected: _ExpectedMigration,
    *,
    credential_rows: list[dict[str, Any]],
    setup_rows: list[dict[str, Any]],
    recovery_rows: list[dict[str, Any]],
) -> None:
    text_values: list[str] = []
    byte_values: list[bytes] = []
    for row in credential_rows:
        for name in ("credential_id", "label", "revoked_reason"):
            value = row.get(name)
            if isinstance(value, str) and value:
                text_values.append(value)
        byte_values.append(bytes(row["public_key"]))
    for row in setup_rows:
        value = row.get("token_hash")
        if isinstance(value, str) and value:
            text_values.append(value)
    for row in recovery_rows:
        for name in ("salt", "digest"):
            value = row.get(name)
            if isinstance(value, str) and value:
                text_values.append(value)
    owner_rows = _fetch_all_mappings(connection, select(owner.c.display_name))
    for owner_row in owner_rows:
        value = owner_row["display_name"]
        if isinstance(value, str) and value:
            text_values.append(value)

    for marker in expected.discarded_secrets:
        if not marker:
            continue
        for value in text_values:
            if marker in value:
                raise AuthMigrationError("discarded secret material leaked into rows")
        marker_bytes = marker.encode("utf-8", errors="ignore")
        if not marker_bytes:
            continue
        for value in byte_values:
            if marker_bytes in value:
                raise AuthMigrationError("discarded secret material leaked into rows")

    reason = str(expected.audit_values["reason"])
    for marker in expected.audit_forbidden:
        if marker and marker in reason:
            raise AuthMigrationError("secret material leaked into migration audit")


def _verify_migrated(
    connection: Connection,
    expected: _ExpectedMigration,
    now: datetime,
    *,
    before_audit: list[tuple[Any, ...]],
    inserted_id: int,
    audit_inserted: bool,
) -> None:
    _verify_owner(connection, expected, now)
    credential_rows = _verify_credentials(connection, expected)
    setup_rows = _verify_setup_tokens(connection, expected)
    recovery_rows = _verify_recovery_codes(connection, expected)
    _verify_zero_tables(connection)
    _verify_auth_meta(connection)
    _verify_audit(
        connection,
        expected,
        before_audit=before_audit,
        inserted_id=inserted_id,
        audit_inserted=audit_inserted,
    )
    _verify_no_plaintext_secrets(
        connection,
        expected,
        credential_rows=credential_rows,
        setup_rows=setup_rows,
        recovery_rows=recovery_rows,
    )
