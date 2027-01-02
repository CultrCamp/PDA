"""Read-only PostgreSQL audit reader for the operations audit view (Issue #41).

The reader queries the existing append-only audit tables
(``auth_audit``, ``provider_audit``, ``tool_audit``, ``notification_audit``)
and maps each row to a sanitized :class:`AuditRecord`. It never writes,
replays, deletes or mutates audit rows.

Owner isolation is strict:

* ``provider_audit``, ``tool_audit`` and ``notification_audit`` filter
  ``owner_id = :owner_id``.
* ``auth_audit`` filters ``actor_id = :owner_id`` so pre-authentication rows
  with ``actor_id IS NULL`` are never returned.

Mapped records omit raw secrets, endpoints, headers and the free-form
``notification_audit.record.detail`` string; only allow-listed, non-sensitive
metadata keys are forwarded and every record passes through the
:class:`AuditRecord` redaction layer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Float, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pda_logging.logging_audit import AuditRecord
from pda_logging.redaction import sanitize_control_chars
from pda_logging.schema import format_utc_timestamp
from pda_persistence.schema import (
    auth_audit,
    notification_audit,
    provider_audit,
    tool_audit,
)

__all__ = [
    "AuditEntry",
    "AuditIntegrityReport",
    "AuditReadUnavailable",
    "AuditTableIntegrity",
    "PostgresAuditReader",
    "verify_audit_integrity",
]

_DOMAIN_TABLES: dict[str, str] = {
    "auth": "auth_audit",
    "provider": "provider_audit",
    "tool": "tool_audit",
    "notification": "notification_audit",
}

_AUDIT_TABLE_OBJECTS: dict[str, Any] = {
    "auth_audit": auth_audit,
    "provider_audit": provider_audit,
    "tool_audit": tool_audit,
    "notification_audit": notification_audit,
}
_DEFAULT_DOMAINS: tuple[str, ...] = tuple(_DOMAIN_TABLES)

_PROVIDER_METADATA_ALLOWLIST: frozenset[str] = frozenset(
    {
        "adapter_type",
        "capabilities",
        "has_secret",
        "policy_version",
        "previous_version",
        "changed_fields",
        "supports_streaming",
        "supports_usage_reporting",
        "secret_rotated",
        "secret_cleared",
        "deleted_provider_id",
        "provider_key",
        "models_count",
        "voices_count",
        "latency_ms",
        "request_id",
        "previous_epoch",
        "new_epoch",
    }
)

_NOTIFICATION_METADATA_ALLOWLIST: frozenset[str] = frozenset(
    {
        "channel",
        "kind",
        "notification_id",
        "version",
        "changed_fields",
        "previous_version",
        "enabled",
        "has_secret",
        "allow_private_network",
    }
)

_TOOL_METADATA_ALLOWLIST: frozenset[str] = frozenset(
    {
        "usage",
        "outcome",
        "namespace",
        "role",
        "source",
        "policy_version",
    }
)


class AuditReadUnavailable(RuntimeError):
    """The audit tables could not be read."""


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One sanitized audit record plus its occurrence timestamp."""

    record: AuditRecord
    occurred_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        record = self.record
        return {
            "event_id": record.event_id,
            "domain": record.domain,
            "action": record.action,
            "actor_scope": record.actor_scope,
            "object_ref": record.object_ref,
            "outcome": record.outcome,
            "reason": record.reason,
            "trace_id": record.trace_id,
            "job_id": record.job_id,
            "request_id": record.request_id,
            "tool_call_id": record.tool_call_id,
            "policy_version": record.policy_version,
            "metadata": dict(record.metadata),
            "occurred_at": self.occurred_at,
        }


@dataclass(frozen=True, slots=True)
class AuditTableIntegrity:
    """Append-only privilege and row count snapshot for one audit table."""

    domain: str
    table: str
    can_update: bool
    can_delete: bool
    can_truncate: bool
    rows: int

    @property
    def append_only(self) -> bool:
        return not (self.can_update or self.can_delete or self.can_truncate)

    def as_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "table": self.table,
            "append_only": self.append_only,
            "can_update": self.can_update,
            "can_delete": self.can_delete,
            "can_truncate": self.can_truncate,
            "rows": self.rows,
        }


@dataclass(frozen=True, slots=True)
class AuditIntegrityReport:
    """Read-only integrity report over the append-only audit tables."""

    tables: tuple[AuditTableIntegrity, ...]

    @property
    def append_only(self) -> bool:
        return all(table.append_only for table in self.tables)

    def as_dict(self) -> dict[str, Any]:
        return {
            "append_only": self.append_only,
            "tables": [table.as_dict() for table in self.tables],
        }


def _session_factory(
    source: AsyncEngine | async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    if isinstance(source, AsyncEngine):
        return async_sessionmaker(source, expire_on_commit=False)
    if callable(source):
        return source
    raise TypeError("source must be an AsyncEngine or async_sessionmaker")


async def verify_audit_integrity(
    source: AsyncEngine | async_sessionmaker[AsyncSession],
) -> AuditIntegrityReport:
    """Verify append-only privileges and row counts for all audit tables.

    The ``public`` role must have no UPDATE, DELETE or TRUNCATE privilege on
    ``auth_audit``, ``provider_audit``, ``tool_audit`` and
    ``notification_audit`` (migrations 0048 and the auth/tool/provider audit
    REVOKE steps). Row counts are informational and never include row data.
    """

    sessions = _session_factory(source)
    tables: list[AuditTableIntegrity] = []
    try:
        async with sessions() as session:
            for domain, table_name in _DOMAIN_TABLES.items():
                privileges = (
                    await session.execute(
                        select(
                            func.has_table_privilege(
                                "public", table_name, "UPDATE"
                            ),
                            func.has_table_privilege(
                                "public", table_name, "DELETE"
                            ),
                            func.has_table_privilege(
                                "public", table_name, "TRUNCATE"
                            ),
                        )
                    )
                ).one()
                table_object = _AUDIT_TABLE_OBJECTS[table_name]
                rows = (
                    await session.scalar(
                        select(func.count()).select_from(table_object)
                    )
                    or 0
                )
                tables.append(
                    AuditTableIntegrity(
                        domain=domain,
                        table=table_name,
                        can_update=bool(privileges[0]),
                        can_delete=bool(privileges[1]),
                        can_truncate=bool(privileges[2]),
                        rows=int(rows),
                    )
                )
    except (SQLAlchemyError, OSError) as exc:
        raise AuditReadUnavailable("audit tables are unavailable") from exc
    return AuditIntegrityReport(tables=tuple(tables))


def _normalize_domains(domains: Sequence[str] | str | None) -> tuple[str, ...]:
    if domains is None:
        return _DEFAULT_DOMAINS
    if isinstance(domains, str):
        raw: Sequence[str] = (domains,)
    else:
        raw = domains
    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError("audit domains must be strings")
        key = item.strip().lower().removesuffix("_audit")
        if key not in _DOMAIN_TABLES:
            raise ValueError(f"unsupported audit domain: {item!r}")
        if key not in normalized:
            normalized.append(key)
    return tuple(normalized) if normalized else _DEFAULT_DOMAINS


def _normalize_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer between 1 and 500")
    if limit < 1 or limit > 500:
        raise ValueError("limit must be an integer between 1 and 500")
    return limit


def _clean_text(value: object, fallback: str) -> str:
    if isinstance(value, str):
        cleaned = sanitize_control_chars(value).strip()
        if cleaned:
            return cleaned
    return fallback


def _optional_text(value: object) -> str | None:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        cleaned = sanitize_control_chars(value).strip()
        if cleaned:
            return cleaned
    return None


def _pick_metadata(
    raw: object, allowlist: frozenset[str]
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        key: raw[key]
        for key in allowlist
        if key in raw and raw[key] is not None
    }


def _iso(value: object) -> str | None:
    if not isinstance(value, datetime):
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return format_utc_timestamp(aware)


def _sort_key(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.min.replace(tzinfo=UTC)


def _parse_uuid(value: str | None) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None


def _auth_entry(row: Mapping[str, Any]) -> AuditEntry:
    metadata: dict[str, Any] = {}
    for key in ("status_code", "error_code", "assurance_level"):
        if row.get(key) is not None:
            metadata[key] = row[key]
    record = AuditRecord(
        event_id=f"auth:{row['id']}",
        domain="auth",
        action=_clean_text(row.get("event"), "auth.event"),
        actor_scope="owner",
        object_ref=_clean_text(row.get("target_id"), "auth"),
        outcome=_clean_text(row.get("outcome"), "ok"),
        reason=_optional_text(row.get("reason")),
        trace_id=_optional_text(row.get("trace_id")),
        metadata=metadata,
    )
    return AuditEntry(record=record, occurred_at=_iso(row.get("occurred_at")))


def _provider_entry(row: Mapping[str, Any]) -> AuditEntry:
    raw_record = row.get("record")
    record_data: Mapping[str, Any] = (
        raw_record if isinstance(raw_record, Mapping) else {}
    )
    metadata_raw = record_data.get("metadata")
    metadata = _pick_metadata(metadata_raw, _PROVIDER_METADATA_ALLOWLIST)
    metadata_map: Mapping[str, Any] = (
        metadata_raw if isinstance(metadata_raw, Mapping) else {}
    )
    provider_id = row.get("provider_id")
    trace_id = _optional_text(record_data.get("trace_id"))
    request_id = _optional_text(
        record_data.get("request_id") or metadata_map.get("request_id")
    )
    job_id = _optional_text(
        record_data.get("job_id") or metadata_map.get("job_id")
    )
    tool_call_id = _optional_text(
        record_data.get("tool_call_id") or metadata_map.get("tool_call_id")
    )
    policy_version = metadata_map.get("policy_version")
    record = AuditRecord(
        event_id=_clean_text(row.get("event_id"), "provider:event"),
        domain="provider",
        action=_clean_text(
            row.get("action") or record_data.get("action"), "provider.event"
        ),
        actor_scope="owner",
        object_ref=(
            f"provider:{provider_id}" if provider_id is not None else "provider"
        ),
        outcome=_clean_text(record_data.get("outcome"), "ok"),
        reason=_optional_text(record_data.get("error_code")),
        trace_id=trace_id,
        job_id=job_id,
        request_id=request_id,
        tool_call_id=tool_call_id,
        policy_version=(
            str(policy_version) if policy_version is not None else None
        ),
        metadata=metadata,
    )
    return AuditEntry(record=record, occurred_at=_iso(row.get("occurred_at")))


def _tool_entry(row: Mapping[str, Any]) -> AuditEntry:
    raw_record = row.get("record")
    record_data: Mapping[str, Any] = (
        raw_record if isinstance(raw_record, Mapping) else {}
    )
    trace = record_data.get("trace")
    trace_map: Mapping[str, Any] = trace if isinstance(trace, Mapping) else {}
    tool_id = _clean_text(record_data.get("tool_id"), "tool")
    call_id = row.get("call_id")
    event = _clean_text(row.get("event") or record_data.get("event"), "ok")
    trace_id = _optional_text(
        trace_map.get("correlation_id") or trace_map.get("trace_id")
    )
    job_id = _optional_text(trace_map.get("job_id"))
    request_id = _optional_text(trace_map.get("request_id"))
    tool_call_id = _optional_text(
        call_id if call_id is not None else trace_map.get("tool_call_id")
    )
    policy_version = record_data.get("policy_version")
    metadata = _pick_metadata(
        record_data.get("metadata"), _TOOL_METADATA_ALLOWLIST
    )
    occurred: str | None = None
    at = record_data.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        try:
            occurred = format_utc_timestamp(datetime.fromtimestamp(float(at), UTC))
        except (OverflowError, OSError, ValueError):
            occurred = None
    record = AuditRecord(
        event_id=_clean_text(row.get("event_id"), "tool:event"),
        domain="tool",
        action=tool_id,
        actor_scope="owner",
        object_ref=(
            f"tool:{tool_id}"
            if tool_id != "tool"
            else (f"tool_call:{call_id}" if call_id is not None else "tool")
        ),
        outcome=event,
        reason=_optional_text(record_data.get("code")),
        trace_id=trace_id,
        job_id=job_id,
        request_id=request_id,
        tool_call_id=tool_call_id,
        policy_version=(
            str(policy_version) if policy_version is not None else None
        ),
        metadata=metadata,
    )
    return AuditEntry(record=record, occurred_at=occurred)


def _notification_entry(row: Mapping[str, Any]) -> AuditEntry:
    raw_record = row.get("record")
    record_data: Mapping[str, Any] = (
        raw_record if isinstance(raw_record, Mapping) else {}
    )
    # ``detail`` is intentionally excluded: it is free-form and may carry
    # user-visible content that must never cross into the audit view.
    metadata = _pick_metadata(
        record_data, _NOTIFICATION_METADATA_ALLOWLIST
    )
    notification_id = record_data.get("notification_id")
    trace_id = _optional_text(record_data.get("trace_id"))
    if trace_id is None:
        trace_id = _optional_text(record_data.get("correlation_id"))
    request_id = _optional_text(record_data.get("request_id"))
    job_id = _optional_text(record_data.get("job_id"))
    tool_call_id = _optional_text(record_data.get("tool_call_id"))
    record = AuditRecord(
        event_id=_clean_text(row.get("event_id"), "notification:event"),
        domain="notification",
        action=_clean_text(row.get("action"), "notification.event"),
        actor_scope="owner",
        object_ref=(
            f"notification:{notification_id}"
            if notification_id is not None
            else "notification"
        ),
        outcome=_clean_text(record_data.get("outcome"), "ok"),
        trace_id=trace_id,
        job_id=job_id,
        request_id=request_id,
        tool_call_id=tool_call_id,
        metadata=metadata,
    )
    return AuditEntry(record=record, occurred_at=_iso(row.get("occurred_at")))


def _tool_timestamp_desc() -> Any:
    """Newest-first ordering for ``tool_audit`` by JSON ``record.at`` epoch."""

    return func.coalesce(
        tool_audit.c.record["at"].astext.cast(Float), 0.0
    ).desc()


def _row_key(entry: AuditEntry) -> tuple[datetime, str]:
    occurred = None
    if entry.occurred_at is not None:
        try:
            occurred = datetime.fromisoformat(entry.occurred_at)
        except ValueError:
            occurred = None
    return (_sort_key(occurred), entry.record.event_id)


def _record_matches_query(
    record: AuditRecord, query: Mapping[str, str]
) -> bool:
    return any(
        getattr(record, key, None) == value for key, value in query.items()
    )


class PostgresAuditReader:
    """Read-only audit reader over the existing append-only audit tables."""

    def __init__(
        self,
        source: AsyncEngine | async_sessionmaker[AsyncSession],
        owner_id: UUID,
    ) -> None:
        if isinstance(source, AsyncEngine):
            self._sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(
                source, expire_on_commit=False
            )
        elif callable(source):
            self._sessions = source
        else:
            raise TypeError("source must be an AsyncEngine or async_sessionmaker")
        if not isinstance(owner_id, UUID):
            raise TypeError("owner_id must be a UUID")
        self._owner_id = owner_id

    async def _fetch_recent(
        self,
        session: AsyncSession,
        *,
        domains: Sequence[str],
        outcome: str | None,
        limit: int,
    ) -> list[AuditEntry]:
        entries: list[AuditEntry] = []
        for domain in domains:
            if domain == "auth":
                statement = select(
                    auth_audit.c.id,
                    auth_audit.c.event,
                    auth_audit.c.outcome,
                    auth_audit.c.trace_id,
                    auth_audit.c.occurred_at,
                    auth_audit.c.target_id,
                    auth_audit.c.status_code,
                    auth_audit.c.error_code,
                    auth_audit.c.assurance_level,
                    auth_audit.c.reason,
                ).where(auth_audit.c.actor_id == self._owner_id)
                if outcome is not None:
                    statement = statement.where(auth_audit.c.outcome == outcome)
                statement = (
                    statement.order_by(auth_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_auth_entry(row) for row in rows)
            elif domain == "provider":
                statement = select(
                    provider_audit.c.event_id,
                    provider_audit.c.provider_id,
                    provider_audit.c.action,
                    provider_audit.c.occurred_at,
                    provider_audit.c.record,
                ).where(provider_audit.c.owner_id == self._owner_id)
                if outcome is not None:
                    statement = statement.where(
                        provider_audit.c.record["outcome"].astext == outcome
                    )
                statement = (
                    statement.order_by(provider_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_provider_entry(row) for row in rows)
            elif domain == "tool":
                statement = select(
                    tool_audit.c.event_id,
                    tool_audit.c.call_id,
                    tool_audit.c.event,
                    tool_audit.c.record,
                ).where(tool_audit.c.owner_id == self._owner_id)
                if outcome is not None:
                    statement = statement.where(tool_audit.c.event == outcome)
                statement = (
                    statement.order_by(_tool_timestamp_desc()).limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_tool_entry(row) for row in rows)
            elif domain == "notification":
                statement = select(
                    notification_audit.c.event_id,
                    notification_audit.c.action,
                    notification_audit.c.occurred_at,
                    notification_audit.c.record,
                ).where(notification_audit.c.owner_id == self._owner_id)
                if outcome is not None:
                    statement = statement.where(
                        notification_audit.c.record["outcome"].astext == outcome
                    )
                statement = (
                    statement.order_by(notification_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_notification_entry(row) for row in rows)
        return entries

    async def _fetch_correlated(
        self,
        session: AsyncSession,
        *,
        domains: Sequence[str],
        query: Mapping[str, str],
        limit: int,
    ) -> list[AuditEntry]:
        entries: list[AuditEntry] = []
        for domain in domains:
            if domain == "auth":
                trace_uuid = _parse_uuid(query.get("trace_id"))
                if trace_uuid is None:
                    continue
                statement = (
                    select(
                        auth_audit.c.id,
                        auth_audit.c.event,
                        auth_audit.c.outcome,
                        auth_audit.c.trace_id,
                        auth_audit.c.occurred_at,
                        auth_audit.c.target_id,
                        auth_audit.c.status_code,
                        auth_audit.c.error_code,
                        auth_audit.c.assurance_level,
                        auth_audit.c.reason,
                    )
                    .where(
                        auth_audit.c.actor_id == self._owner_id,
                        auth_audit.c.trace_id == trace_uuid,
                    )
                    .order_by(auth_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_auth_entry(row) for row in rows)
            elif domain == "provider":
                conditions = []
                for key, value in query.items():
                    conditions.append(
                        or_(
                            provider_audit.c.record[key].astext == value,
                            provider_audit.c.record["metadata"][key].astext
                            == value,
                        )
                    )
                statement = (
                    select(
                        provider_audit.c.event_id,
                        provider_audit.c.provider_id,
                        provider_audit.c.action,
                        provider_audit.c.occurred_at,
                        provider_audit.c.record,
                    )
                    .where(
                        provider_audit.c.owner_id == self._owner_id,
                        or_(*conditions),
                    )
                    .order_by(provider_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_provider_entry(row) for row in rows)
            elif domain == "tool":
                trace = tool_audit.c.record["trace"]
                conditions = []
                for key, value in query.items():
                    if key == "trace_id":
                        conditions.append(
                            or_(
                                trace["correlation_id"].astext == value,
                                trace["trace_id"].astext == value,
                            )
                        )
                    elif key == "tool_call_id":
                        call_uuid = _parse_uuid(value)
                        call_condition = trace["tool_call_id"].astext == value
                        if call_uuid is not None:
                            call_condition = or_(
                                tool_audit.c.call_id == call_uuid,
                                call_condition,
                            )
                        conditions.append(call_condition)
                    else:
                        conditions.append(trace[key].astext == value)
                statement = (
                    select(
                        tool_audit.c.event_id,
                        tool_audit.c.call_id,
                        tool_audit.c.event,
                        tool_audit.c.record,
                    )
                    .where(
                        tool_audit.c.owner_id == self._owner_id,
                        or_(*conditions),
                    )
                    .order_by(_tool_timestamp_desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_tool_entry(row) for row in rows)
            elif domain == "notification":
                conditions = []
                for key, value in query.items():
                    conditions.append(
                        or_(
                            notification_audit.c.record[key].astext == value,
                            notification_audit.c.record["metadata"][key].astext
                            == value,
                        )
                    )
                statement = (
                    select(
                        notification_audit.c.event_id,
                        notification_audit.c.action,
                        notification_audit.c.occurred_at,
                        notification_audit.c.record,
                    )
                    .where(
                        notification_audit.c.owner_id == self._owner_id,
                        or_(*conditions),
                    )
                    .order_by(notification_audit.c.occurred_at.desc())
                    .limit(limit)
                )
                rows = (await session.execute(statement)).mappings().all()
                entries.extend(_notification_entry(row) for row in rows)
        return entries

    async def query_audit_entries(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
        domains: Sequence[str] | str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]:
        """Return matching audit entries newest-first with timestamps."""

        checked_limit = _normalize_limit(limit)
        selected_domains = _normalize_domains(domains)
        query = {
            key: value
            for key, value in {
                "trace_id": trace_id,
                "job_id": job_id,
                "request_id": request_id,
                "tool_call_id": tool_call_id,
            }.items()
            if isinstance(value, str) and value.strip()
        }
        if outcome is not None and (
            not isinstance(outcome, str) or not outcome.strip()
        ):
            raise ValueError("outcome must be a non-empty string or None")
        try:
            async with self._sessions() as session:
                if query:
                    entries = await self._fetch_correlated(
                        session,
                        domains=selected_domains,
                        query=query,
                        limit=checked_limit,
                    )
                else:
                    entries = await self._fetch_recent(
                        session,
                        domains=selected_domains,
                        outcome=outcome.strip() if outcome is not None else None,
                        limit=checked_limit,
                    )
        except (SQLAlchemyError, OSError) as exc:
            raise AuditReadUnavailable("audit tables are unavailable") from exc
        if query:
            entries = [
                entry
                for entry in entries
                if _record_matches_query(entry.record, query)
            ]
        if outcome is not None:
            expected = outcome.strip()
            entries = [
                entry for entry in entries if entry.record.outcome == expected
            ]
        entries.sort(key=_row_key, reverse=True)
        return entries[:checked_limit]

    async def query_audits(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
        domains: Sequence[str] | str | None = None,
        limit: int = 100,
    ) -> list[AuditRecord]:
        """AuditReaderProtocol-compatible correlation query."""

        entries = await self.query_audit_entries(
            trace_id=trace_id,
            job_id=job_id,
            request_id=request_id,
            tool_call_id=tool_call_id,
            domains=domains,
            limit=limit,
        )
        return [entry.record for entry in entries]

    async def list_recent(
        self,
        *,
        domains: Sequence[str] | str | None = None,
        outcome: str | None = None,
        limit: int = 50,
    ) -> list[AuditEntry]:
        """Return recent audit entries newest-first across selected tables."""

        return await self.query_audit_entries(
            domains=domains,
            outcome=outcome,
            limit=limit,
        )

    async def audit_integrity(self) -> AuditIntegrityReport:
        """Return append-only privilege and row count integrity for audit tables."""

        return await verify_audit_integrity(self._sessions)
