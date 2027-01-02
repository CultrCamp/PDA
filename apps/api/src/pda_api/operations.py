"""Read-only operations and audit views for ``/settings/operations`` (Issue #41).

The routes installed here only read existing state: provider usage/quota,
provider queue/slot snapshots, sanitized operational log events and the
existing append-only audit tables. Every route requires the owner dependency
and returns ``Cache-Control: no-store``. Raw log content, secrets, file paths
and the isolated content sink are never exposed.
"""

import inspect
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from pda_api.provider_service import ProviderAPISettings, ProviderService
from pda_api.server_locale import current_locale
from pda_logging.audit_view import (
    KNOWN_LOG_COMPONENTS,
    OperationalLogRingBuffer,
    query_operational_logs,
)
from pda_logging.logging_audit import AuditRecord
from pda_logging.schema import parse_level
from pda_persistence.audit_read import (
    AuditEntry,
    AuditReadUnavailable,
    PostgresAuditReader,
)
from pda_persistence.i18n import translate_server_message
from pda_persistence.providers import (
    ProviderNotFound,
    ProviderRepository,
    ProviderUnavailable,
    ProviderView,
    UsagePolicyConfig,
    UsageSummary,
)
from pda_providers.request_queues import QueueStats, snapshot_request_queues

type Authorize = Callable[[Request], Awaitable[UUID]]

_COMPONENT_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_AUDIT_DOMAINS = ("auth", "provider", "tool", "notification")
_DEFAULT_SLOT: dict[str, Any] = {
    "lifecycle_state": "uninitialized",
    "request_id": None,
    "owner_epoch": 0,
    "unknown_reason": None,
}
_DEFAULT_QUEUE = QueueStats(depth=0, inflight=0, rejected=0)


def _clean_query(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


async def _call_maybe_async(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = func(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _provider_store(request: Request) -> ProviderRepository | None:
    store = getattr(request.app.state, "providers_store", None)
    return store if store is not None else None


def _provider_settings(request: Request) -> ProviderAPISettings:
    settings = getattr(request.app.state, "providers_settings", None)
    if isinstance(settings, ProviderAPISettings):
        return settings
    return ProviderAPISettings()


def _quota_view(policy: UsagePolicyConfig, window_usage: float) -> dict[str, Any]:
    threshold = policy.threshold
    if policy.mode == "unlimited" or threshold is None:
        state = "unlimited"
        remaining: float | None = None
        ratio: float | None = None
    else:
        limit = float(threshold)
        reached = window_usage >= limit
        ratio = (
            window_usage / limit
            if limit > 0
            else (1.0 if reached else 0.0)
        )
        remaining = max(0.0, limit - window_usage)
        if policy.mode == "hard":
            state = "blocked" if reached else "ok"
        else:
            state = "warning" if reached else "ok"
    return {
        "window_usage": window_usage,
        "state": state,
        "remaining": remaining,
        "ratio": ratio,
        "policy": {
            "mode": policy.mode,
            "metric": policy.metric,
            "window": policy.window,
            "threshold": threshold,
            "currency": policy.currency,
            "version": policy.version,
        },
    }


async def _provider_quota(
    repo: ProviderRepository, owner_id: UUID, provider: ProviderView
) -> dict[str, Any]:
    policy = provider.usage_policy
    usage = await repo.windowed_usage(
        owner_id,
        provider.id,
        metric=policy.metric,
        window=policy.window,
    )
    quota = _quota_view(policy, float(usage))
    return {
        "provider_id": str(provider.id),
        "provider_key": provider.provider_key,
        **quota,
    }


def _slot_default(provider_id: UUID) -> dict[str, Any]:
    return {
        "provider_id": str(provider_id),
        **_DEFAULT_SLOT,
    }


async def _slot_view(
    request: Request,
    repo: ProviderRepository,
    owner_id: UUID,
    provider: ProviderView,
) -> dict[str, Any]:
    if not provider.enabled or "llm" not in provider.capabilities:
        return _slot_default(provider.id)
    service = ProviderService(repo, settings=_provider_settings(request))
    try:
        slot = await service.inspect_slot(owner_id, provider.id)
    except (ProviderNotFound, ProviderUnavailable, AttributeError, OSError, ValueError):
        return _slot_default(provider.id)
    return {
        "provider_id": str(provider.id),
        "lifecycle_state": slot.lifecycle_state,
        "request_id": str(slot.request_id) if slot.request_id is not None else None,
        "owner_epoch": slot.owner_epoch,
        "unknown_reason": slot.unknown_reason,
    }


def _provider_metadata(provider: ProviderView) -> dict[str, Any]:
    return {
        "id": str(provider.id),
        "provider_key": provider.provider_key,
        "adapter_type": provider.adapter_type,
        "capabilities": list(provider.capabilities),
        "enabled": provider.enabled,
        "is_default": provider.is_default,
        "allow_fallback": provider.allow_fallback,
        "fallback_order": provider.fallback_order,
        "policy_version": provider.policy_version,
        "has_secret": provider.has_secret,
    }


def _parse_domains(domain: str | None) -> list[str] | None:
    cleaned = _clean_query(domain)
    if cleaned is None:
        return None
    domains: list[str] = []
    for token in cleaned.split(","):
        key = token.strip().lower()
        if not key:
            continue
        key = key.removesuffix("_audit")
        if key not in _AUDIT_DOMAINS:
            raise HTTPException(422)
        if key not in domains:
            domains.append(key)
    return domains or None


def _audit_reader(
    request: Request, owner_id: UUID
) -> Any | None:
    reader = getattr(request.app.state, "audit_reader", None)
    if reader is None:
        reader = getattr(request.app.state, "audit_read", None)
    if reader is None:
        sessions = getattr(request.app.state, "audit_sessions", None)
        if sessions is None:
            sessions = getattr(request.app.state, "db_sessions", None)
        if sessions is not None:
            reader = PostgresAuditReader(sessions, owner_id)
    return reader


def _flatten_records(raw: Any) -> list[AuditRecord]:
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        records: list[AuditRecord] = []
        for value in raw.values():
            if isinstance(value, Sequence) and not isinstance(
                value, (str, bytes)
            ):
                records.extend(
                    item for item in value if isinstance(item, AuditRecord)
                )
        return records
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [item for item in raw if isinstance(item, AuditRecord)]
    return []


def _audit_unavailable_response(request: Request) -> Response:
    message = translate_server_message(
        "operations.audit_unavailable", current_locale(request.app)
    )
    error_response = getattr(request.app.state, "error_response", None)
    if callable(error_response):
        response = error_response(request, 503, "audit_unavailable", message)
        if isinstance(response, Response):
            return response
    return JSONResponse(
        {
            "code": "audit_unavailable",
            "message": message,
            "trace_id": str(getattr(request.state, "trace_id", "")),
        },
        status_code=503,
    )


def _audit_dict(
    record: AuditRecord, occurred_at: str | None = None
) -> dict[str, Any]:
    return AuditEntry(record=record, occurred_at=occurred_at).as_dict()


def _entry_dict(entry: Any) -> dict[str, Any]:
    if isinstance(entry, AuditEntry):
        return entry.as_dict()
    if isinstance(entry, AuditRecord):
        return _audit_dict(entry)
    if isinstance(entry, Mapping):
        return dict(entry)
    record = getattr(entry, "record", None)
    if isinstance(record, AuditRecord):
        occurred = getattr(entry, "occurred_at", None)
        return _audit_dict(record, occurred if isinstance(occurred, str) else None)
    return _audit_dict(record) if isinstance(record, AuditRecord) else {}


def _apply_audit_filters(
    entries: Sequence[Any],
    *,
    domains: Sequence[str] | None,
    outcome: str | None,
    limit: int,
    correlation: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entry in entries:
        item = _entry_dict(entry)
        if not item:
            continue
        if correlation and not any(
            item.get(key) == value for key, value in correlation.items()
        ):
            continue
        if domains is not None and item.get("domain") not in domains:
            continue
        if outcome is not None and item.get("outcome") != outcome:
            continue
        items.append(item)
        if len(items) >= limit:
            break
    return items


def install_operations(app: FastAPI, owner: Authorize) -> None:
    """Install the read-only ``/api/v1/ops/*`` operational views."""

    Owner = Annotated[UUID, Depends(owner)]

    @app.exception_handler(AuditReadUnavailable)
    async def audit_read_unavailable(
        request: Request, _exc: AuditReadUnavailable
    ) -> Response:
        return _audit_unavailable_response(request)

    @app.get("/api/v1/ops/usage")
    async def ops_usage(
        request: Request,
        response: Response,
        owner_id: Owner,
        provider_id: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        repo = _provider_store(request)
        if repo is None:
            return {
                "summary": UsageSummary().model_dump(mode="json"),
                "quotas": [],
            }
        try:
            providers = await repo.list_providers(owner_id)
            if provider_id is not None:
                providers = [p for p in providers if p.id == provider_id]
            summary = await repo.usage_summary(
                owner_id, provider_id=provider_id, limit=limit
            )
            quotas = [
                await _provider_quota(repo, owner_id, provider)
                for provider in providers
            ]
        except ProviderUnavailable:
            raise HTTPException(503) from None
        return {
            "summary": summary.model_dump(mode="json"),
            "quotas": quotas,
        }

    @app.get("/api/v1/ops/providers")
    async def ops_providers(
        request: Request,
        response: Response,
        owner_id: Owner,
        provider_id: UUID | None = None,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        repo = _provider_store(request)
        if repo is None:
            return {"items": []}
        try:
            providers = await repo.list_providers(owner_id)
        except ProviderUnavailable:
            raise HTTPException(503) from None
        if provider_id is not None:
            providers = [p for p in providers if p.id == provider_id]
            if not providers:
                raise HTTPException(404)
        queues = snapshot_request_queues([provider.id for provider in providers])
        items: list[dict[str, Any]] = []
        for provider in providers:
            queue = queues.get(provider.id, _DEFAULT_QUEUE)
            try:
                usage = await repo.usage_summary(
                    owner_id, provider_id=provider.id, limit=0
                )
            except ProviderUnavailable:
                raise HTTPException(503) from None
            try:
                quota = await _provider_quota(repo, owner_id, provider)
            except ProviderUnavailable:
                raise HTTPException(503) from None
            items.append(
                {
                    **_provider_metadata(provider),
                    "queue": {
                        "depth": queue.depth,
                        "inflight": queue.inflight,
                        "rejected": queue.rejected,
                    },
                    "slot": await _slot_view(request, repo, owner_id, provider),
                    "quota": quota,
                    "usage": usage.model_dump(mode="json"),
                }
            )
        return {"items": items}

    @app.get("/api/v1/ops/audit")
    async def ops_audit(
        request: Request,
        response: Response,
        owner_id: Owner,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
        domain: str | None = None,
        outcome: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        domains = _parse_domains(domain)
        cleaned_outcome = _clean_query(outcome)
        query_ids = {
            "trace_id": _clean_query(trace_id),
            "job_id": _clean_query(job_id),
            "request_id": _clean_query(request_id),
            "tool_call_id": _clean_query(tool_call_id),
        }
        correlation = {
            key: value for key, value in query_ids.items() if value is not None
        }
        reader = _audit_reader(request, owner_id)
        operational_log_file = getattr(
            request.app.state, "operational_log_file", None
        )
        ring_buffer = getattr(
            request.app.state, "operational_log_ring_buffer", None
        )
        if not isinstance(ring_buffer, OperationalLogRingBuffer):
            ring_buffer = None

        if correlation:
            entries: list[Any] = []
            if reader is not None:
                query_entries = getattr(reader, "query_audit_entries", None)
                if callable(query_entries):
                    entries = await _call_maybe_async(
                        query_entries,
                        trace_id=correlation.get("trace_id"),
                        job_id=correlation.get("job_id"),
                        request_id=correlation.get("request_id"),
                        tool_call_id=correlation.get("tool_call_id"),
                        domains=domains,
                        outcome=cleaned_outcome,
                        limit=limit,
                    )
                else:
                    raw = await _call_maybe_async(
                        reader.query_audits,
                        trace_id=correlation.get("trace_id"),
                        job_id=correlation.get("job_id"),
                        request_id=correlation.get("request_id"),
                        tool_call_id=correlation.get("tool_call_id"),
                    )
                    entries = _flatten_records(raw)
            items = _apply_audit_filters(
                entries,
                domains=domains,
                outcome=cleaned_outcome,
                limit=limit,
                correlation=correlation,
            )
            try:
                logs = query_operational_logs(
                    operational_log_file=operational_log_file,
                    ring_buffer=ring_buffer,
                    trace_id=correlation.get("trace_id"),
                    job_id=correlation.get("job_id"),
                    request_id=correlation.get("request_id"),
                    tool_call_id=correlation.get("tool_call_id"),
                    limit=min(limit, 500),
                )
            except (TypeError, ValueError):
                raise HTTPException(422) from None
            return {
                "items": items,
                "operational_events": list(logs.items),
                "operational_log_source": logs.source,
                "operational_log_unavailable": logs.unavailable,
            }

        logs = query_operational_logs(
            operational_log_file=operational_log_file,
            ring_buffer=ring_buffer,
            limit=min(limit, 500),
        )
        recent_entries: list[Any] = []
        if reader is not None:
            list_recent = getattr(reader, "list_recent", None)
            if callable(list_recent):
                recent_entries = await _call_maybe_async(
                    list_recent,
                    domains=domains,
                    outcome=cleaned_outcome,
                    limit=limit,
                )
            else:
                raw = await _call_maybe_async(reader.query_audits)
                recent_entries = _flatten_records(raw)
        items = _apply_audit_filters(
            recent_entries,
            domains=domains,
            outcome=cleaned_outcome,
            limit=limit,
        )
        return {
            "items": items,
            "operational_events": list(logs.items),
            "operational_log_source": logs.source,
            "operational_log_unavailable": logs.unavailable,
        }

    @app.get("/api/v1/ops/audit/integrity")
    async def ops_audit_integrity(
        request: Request,
        response: Response,
        owner_id: Owner,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        reader = _audit_reader(request, owner_id)
        integrity = getattr(reader, "audit_integrity", None)
        if reader is None or not callable(integrity):
            return {"append_only": None, "tables": [], "unavailable": True}
        report = await _call_maybe_async(integrity)
        payload = (
            report.as_dict()
            if callable(getattr(report, "as_dict", None))
            else dict(report)
        )
        return {**payload, "unavailable": False}

    @app.get("/api/v1/ops/logs")
    async def ops_logs(
        request: Request,
        response: Response,
        owner_id: Owner,
        component: Annotated[list[str] | None, Query()] = None,
        components: str | None = None,
        level: str | None = None,
        outcome: str | None = None,
        trace_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        cursor: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        del owner_id
        response.headers["Cache-Control"] = "no-store"
        selected: list[str] = []
        raw_components: list[str] = []
        for item in component or []:
            raw_components.extend(item.split(","))
        if components:
            raw_components.extend(components.split(","))
        for token in raw_components:
            name = token.strip()
            if not name:
                continue
            if (
                not _COMPONENT_PATTERN.fullmatch(name)
                or name not in KNOWN_LOG_COMPONENTS
            ):
                raise HTTPException(422)
            if name not in selected:
                selected.append(name)
        levels: list[str] = []
        if level is not None:
            for token in level.split(","):
                name = token.strip()
                if not name:
                    continue
                try:
                    parsed = parse_level(name).value
                except ValueError:
                    raise HTTPException(422) from None
                if parsed not in levels:
                    levels.append(parsed)
        operational_log_file = getattr(
            request.app.state, "operational_log_file", None
        )
        ring_buffer = getattr(
            request.app.state, "operational_log_ring_buffer", None
        )
        if not isinstance(ring_buffer, OperationalLogRingBuffer):
            ring_buffer = None
        try:
            result = query_operational_logs(
                operational_log_file=operational_log_file,
                ring_buffer=ring_buffer,
                components=selected or None,
                levels=levels or None,
                outcome=_clean_query(outcome),
                trace_id=_clean_query(trace_id),
                limit=limit,
                cursor=cursor,
            )
        except (TypeError, ValueError):
            raise HTTPException(422) from None
        return {
            "items": list(result.items),
            "next_cursor": result.next_cursor,
            "source": result.source,
            "unavailable": result.unavailable,
            "components": result.components,
            "known_components": result.known_components,
        }
