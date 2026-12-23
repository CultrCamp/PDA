"""Typesafe SystemOne `/typesafe/v1/systemone` decision adapter (ADR-022, FR-04/05)."""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Any
from uuid import uuid4

import httpx2

from pda_decision_providers.auth import auth_headers
from pda_decision_providers.base import BaseDecisionProvider
from pda_decision_providers.config import TypesafeSystemOneProviderConfig
from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
    DecisionInvalidInput,
    DecisionProviderUnavailable,
    DecisionTimeout,
    error_for_code,
)
from pda_decision_providers.headers import (
    build_common_headers,
    ensure_timestamp,
    format_timestamp,
)
from pda_decision_providers.metrics import DecisionMetrics
from pda_decision_providers.model import (
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    DecisionOutcome,
    DecisionReason,
    ProviderHealthStatus,
)

_ALLOWED_SEGMENTS = frozenset(
    {
        "TIER_BRONZE",
        "TIER_SILVER",
        "TIER_GOLD",
        "TIER_PLATINUM",
        "STANDARD",
        "PREMIUM",
    }
)

_INT64_MAX = (1 << 63) - 1


class SegmentCode(StrEnum):
    TIER_BRONZE = "TIER_BRONZE"
    TIER_SILVER = "TIER_SILVER"
    TIER_GOLD = "TIER_GOLD"
    TIER_PLATINUM = "TIER_PLATINUM"
    STANDARD = "STANDARD"
    PREMIUM = "PREMIUM"


def parse_int64(value: str) -> int:
    try:
        parsed = int(value, 10)
    except (TypeError, ValueError) as exc:
        raise DecisionInvalidInput(
            "subject.entity_id must be a base-10 integer for SystemOne"
        ) from exc
    if parsed < 0 or parsed > _INT64_MAX:
        raise DecisionInvalidInput("subject.entity_id is outside Int64 range")
    return parsed


def validate_segment(value: Any) -> str:
    if not isinstance(value, str) or value not in _ALLOWED_SEGMENTS:
        raise DecisionInvalidInput("features.segmentCode is not a defined segment_code")
    return value


def build_systemone_body(request: CanonicalDecisionRequest) -> dict[str, Any]:
    features = dict(request.features)
    user_id = parse_int64(request.subject.entity_id)

    segment = validate_segment(features.get("segmentCode"))
    metrics: dict[str, Any] = {}
    flags: list[str] = []
    for key, value in features.items():
        if key in {"segmentCode", "flags"}:
            continue
        if key == "isVerified":
            if not isinstance(value, bool):
                raise DecisionInvalidInput("features.isVerified must be a boolean")
            flags.append("VERIFIED") if value else None
            continue
        metrics[key] = value

    raw_flags = features.get("flags", [])
    if not isinstance(raw_flags, list) or not all(
        isinstance(item, str) for item in raw_flags
    ):
        raise DecisionInvalidInput("features.flags must be a list of strings")
    flags.extend(raw_flags)

    timestamp = ensure_timestamp(request)
    metadata_request_id = request.request_id or request.idempotency_key or str(uuid4())
    body: dict[str, Any] = {
        "metadata": {
            "request_id": metadata_request_id,
            "caller_service": request.caller_service,
            "timestamp": format_timestamp(timestamp),
        },
        "routing": {
            "policy_name": request.target.policy_name,
            "experiment_bucket": request.target.experiment_bucket,
        },
        "payload": {
            "user_id": user_id,
            "segment_code": segment,
            "metrics": metrics,
            "flags": flags,
        },
    }
    return body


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


def parse_systemone_response(
    payload: dict[str, Any], *, provider_id: str, model_version: str | None
) -> CanonicalDecisionResponse:
    try:
        outcome = DecisionOutcome(payload["outcome"])
        score = float(payload.get("score", 0.0))
    except (KeyError, ValueError, TypeError) as exc:
        raise DecisionProviderUnavailable(
            "Decision provider returned an invalid response"
        ) from exc
    if not math.isfinite(score):
        raise DecisionProviderUnavailable("Decision provider returned non-finite score")
    return CanonicalDecisionResponse(
        decision_id=str(payload.get("decision_id") or payload.get("decisionId") or ""),
        provider_id=provider_id,
        model_version=payload.get("model_version", model_version),
        outcome=outcome,
        score=score,
        reasons=_parse_reasons(payload),
        latency_ms=int(payload.get("latency_ms", 0)),
        raw_metadata=payload.get("metadata", {}) or {},
    )


class TypesafeSystemOneProvider(BaseDecisionProvider):
    def __init__(
        self,
        config: TypesafeSystemOneProviderConfig,
        *,
        metrics: DecisionMetrics,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            provider_id=config.provider_id,
            timeout_ms=config.timeout_ms,
            max_timeout_ms=config.max_timeout_ms,
            retry=config.retry,
            circuit=config.circuit,
            fallback=config.fallback,
            queue=config.queue,
            auth=config.auth,
            metrics=metrics,
            pii_features=config.pii_features,
            shadow_provider_id=config.shadow.shadow_provider_id,
        )
        self._config = config
        self._transport = transport

    def _url(self) -> str:
        return f"{self._config.base_url.rstrip('/')}{self._config.endpoint_path}"

    def _headers(self, request: CanonicalDecisionRequest) -> dict[str, str]:
        headers = build_common_headers(
            request,
            include_idempotency=False,
            include_caller_service=False,
        )
        headers.update(auth_headers(self._auth))
        return headers

    async def _send(
        self, request: CanonicalDecisionRequest, *, socket_timeout: float
    ) -> CanonicalDecisionResponse:
        if request.target.policy_name is None:
            raise DecisionInvalidInput(
                "target.policy_name is required for SystemOne routing"
            )
        body = build_systemone_body(request)
        headers = self._headers(request)
        timeout = httpx2.Timeout(timeout=socket_timeout, connect=socket_timeout)
        try:
            async with httpx2.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(self._url(), headers=headers, json=body)
        except httpx2.TimeoutException as exc:
            raise DecisionTimeout("Decision provider request timed out") from exc
        except httpx2.HTTPError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider transport failed"
            ) from exc

        if response.status_code != 200:
            raise _http_error(response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider returned invalid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise DecisionProviderUnavailable(
                "Decision provider returned a non-object response"
            )
        return parse_systemone_response(
            payload,
            provider_id=self.provider_id,
            model_version=request.target.model_version,
        )

    async def _health(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider_id=self.provider_id, healthy=True)


def _http_error(response: httpx2.Response) -> DecisionError:
    status = response.status_code
    if status in (400, 422):
        code = DecisionErrorCode.INVALID_INPUT
    elif status in (401, 403):
        code = DecisionErrorCode.UNAUTHORIZED
    elif status == 404:
        code = DecisionErrorCode.MODEL_NOT_FOUND
    elif status in (408, 504):
        code = DecisionErrorCode.TIMEOUT
    elif status == 429:
        code = DecisionErrorCode.RATE_LIMITED
    elif status in (502, 503):
        code = DecisionErrorCode.PROVIDER_UNAVAILABLE
    else:
        code = DecisionErrorCode.INTERNAL_ERROR
    return error_for_code(code, f"Decision provider returned HTTP {status}")
