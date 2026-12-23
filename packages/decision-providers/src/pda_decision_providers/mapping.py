"""Shared response parsing and HTTP error classification for adapters."""

from __future__ import annotations

import math
from typing import Any

import httpx2

from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
    DecisionProviderUnavailable,
    error_for_code,
)
from pda_decision_providers.model import (
    CanonicalDecisionResponse,
    DecisionOutcome,
    DecisionReason,
)

_HTTP_STATUS_CODES: dict[int, DecisionErrorCode] = {
    400: DecisionErrorCode.INVALID_INPUT,
    422: DecisionErrorCode.INVALID_INPUT,
    401: DecisionErrorCode.UNAUTHORIZED,
    403: DecisionErrorCode.UNAUTHORIZED,
    404: DecisionErrorCode.MODEL_NOT_FOUND,
    408: DecisionErrorCode.TIMEOUT,
    504: DecisionErrorCode.TIMEOUT,
    429: DecisionErrorCode.RATE_LIMITED,
    502: DecisionErrorCode.PROVIDER_UNAVAILABLE,
    503: DecisionErrorCode.PROVIDER_UNAVAILABLE,
    500: DecisionErrorCode.INTERNAL_ERROR,
}


def classify_http_status(status: int) -> DecisionErrorCode:
    """Map an HTTP status code to a canonical decision error code."""
    return _HTTP_STATUS_CODES.get(status, DecisionErrorCode.INTERNAL_ERROR)


def http_error(response: httpx2.Response) -> DecisionError:
    code = classify_http_status(response.status_code)
    error = error_for_code(
        code, f"Decision provider returned HTTP {response.status_code}"
    )
    if code is DecisionErrorCode.RATE_LIMITED:
        error.retry_after_seconds = _retry_after(response.headers.get("Retry-After"))
    return error


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def parse_decision_response(
    payload: dict[str, Any], *, provider_id: str, model_version: str | None
) -> CanonicalDecisionResponse:
    """Parse a provider response body into the canonical response model.

    A malformed provider body is a provider defect, not a client error, so it
    surfaces as ``DECISION_PROVIDER_UNAVAILABLE``.
    """
    try:
        outcome = DecisionOutcome(payload["outcome"])
        score = float(payload.get("score", 0.0))
        decision_id = str(payload.get("decision_id") or payload.get("decisionId") or "")
        latency_ms = int(payload.get("latency_ms", 0))
    except (KeyError, ValueError, TypeError) as exc:
        raise DecisionProviderUnavailable(
            "Decision provider returned an invalid response"
        ) from exc
    if not math.isfinite(score):
        raise DecisionProviderUnavailable("Decision provider returned non-finite score")
    if not decision_id:
        raise DecisionProviderUnavailable("Decision provider omitted decision_id")
    return CanonicalDecisionResponse(
        decision_id=decision_id,
        provider_id=provider_id,
        model_version=payload.get("model_version", model_version),
        outcome=outcome,
        score=score,
        reasons=_parse_reasons(payload),
        latency_ms=latency_ms,
        raw_metadata=payload.get("metadata", {}) or {},
    )


def _parse_reasons(payload: dict[str, Any]) -> tuple[DecisionReason, ...]:
    raw = payload.get("reasons")
    if not isinstance(raw, list):
        return ()
    reasons: list[DecisionReason] = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("code"), str):
            reasons.append(
                DecisionReason(
                    code=item["code"],
                    description=str(item.get("description", "")),
                )
            )
    return tuple(reasons)
