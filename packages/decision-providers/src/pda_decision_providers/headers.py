"""Request header, idempotency and trace helpers (ADR-022, requirements §4.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from pda_decision_providers.model import CanonicalDecisionRequest

_REQUEST_ID_HEADER = "X-Request-Id"
_TRACE_ID_HEADER = "X-Trace-Id"
_IDEMPOTENCY_HEADER = "Idempotency-Key"
_CALLER_SERVICE_HEADER = "X-Caller-Service"


def resolve_request_id(request: CanonicalDecisionRequest) -> str:
    """Return the request's ID, generating a UUID v4 only when absent.

    Callers resolve this once per attempt and reuse it for both the header
    and the body so the two never diverge.
    """
    return request.request_id or str(uuid4())


def ensure_idempotency_key(request: CanonicalDecisionRequest) -> str:
    return request.idempotency_key or str(uuid4())


def ensure_timestamp(request: CanonicalDecisionRequest) -> datetime:
    return request.timestamp or datetime.now(UTC)


def format_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_common_headers(
    request: CanonicalDecisionRequest,
    *,
    request_id: str,
    include_idempotency: bool,
    include_caller_service: bool = False,
    default_caller_service: str | None = None,
) -> dict[str, str]:
    headers = {
        _REQUEST_ID_HEADER: request_id,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if request.trace_id:
        headers[_TRACE_ID_HEADER] = request.trace_id
    if include_idempotency:
        headers[_IDEMPOTENCY_HEADER] = ensure_idempotency_key(request)
    if include_caller_service:
        caller = request.caller_service or default_caller_service
        if caller:
            headers[_CALLER_SERVICE_HEADER] = caller
    return headers
