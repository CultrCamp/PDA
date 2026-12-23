"""REST `/v1/decisions` decision provider adapter (ADR-022, FR-02/03/06/07/10)."""

from __future__ import annotations

import math
import re
from typing import Any

import httpx2

from pda_decision_providers.auth import auth_headers
from pda_decision_providers.base import BaseDecisionProvider
from pda_decision_providers.config import RestDecisionProviderConfig
from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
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

_CAMEL_TO_SNAKE = re.compile(r"(?<!^)(?=[A-Z])")


def _to_snake(name: str) -> str:
    return _CAMEL_TO_SNAKE.sub("_", name).lower()


def _context(features: dict[str, Any]) -> dict[str, Any]:
    return {_to_snake(key): value for key, value in features.items()}


def build_rest_body(request: CanonicalDecisionRequest) -> dict[str, Any]:
    target = request.target
    subject = request.subject
    options: dict[str, Any] = {
        "explain": request.options.explain,
        "shadow_mode": request.options.shadow_mode,
    }
    body: dict[str, Any] = {
        "model_id": target.model_id,
        "subject": {
            "entity_type": subject.entity_type,
            "entity_id": subject.entity_id,
        },
        "context": _context(request.features),
        "options": options,
    }
    if target.model_version:
        body["model_version"] = target.model_version
    if target.policy_name:
        body["policy_name"] = target.policy_name
    if target.experiment_bucket:
        body["context"]["experiment_bucket"] = target.experiment_bucket
    if request.options.timeout_ms is not None:
        options["timeout_ms"] = request.options.timeout_ms
    return body


def classify_status(status: int) -> DecisionErrorCode:
    if status in (400, 422):
        return DecisionErrorCode.INVALID_INPUT
    if status in (401, 403):
        return DecisionErrorCode.UNAUTHORIZED
    if status == 404:
        return DecisionErrorCode.MODEL_NOT_FOUND
    if status in (408, 504):
        return DecisionErrorCode.TIMEOUT
    if status == 429:
        return DecisionErrorCode.RATE_LIMITED
    if status in (502, 503):
        return DecisionErrorCode.PROVIDER_UNAVAILABLE
    return DecisionErrorCode.INTERNAL_ERROR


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


def parse_rest_response(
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


class RestDecisionProvider(BaseDecisionProvider):
    def __init__(
        self,
        config: RestDecisionProviderConfig,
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

    def _evaluate_url(self) -> str:
        base = self._config.base_url.rstrip("/")
        path = self._config.evaluate_path.rstrip("/")
        if self._config.evaluate_mode == "evaluate":
            return f"{base}{path}:evaluate"
        return f"{base}{path}"

    def _headers(self, request: CanonicalDecisionRequest) -> dict[str, str]:
        headers = build_common_headers(
            request,
            include_idempotency=True,
            include_caller_service=True,
            default_caller_service=self._config.default_caller_service,
        )
        headers.update(auth_headers(self._auth))
        return headers

    async def _send(
        self, request: CanonicalDecisionRequest, *, socket_timeout: float
    ) -> CanonicalDecisionResponse:
        headers = self._headers(request)
        body = build_rest_body(request)
        body.setdefault("options", {})["timestamp"] = format_timestamp(
            ensure_timestamp(request)
        )
        timeout = httpx2.Timeout(timeout=socket_timeout, connect=socket_timeout)
        try:
            async with httpx2.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._evaluate_url(), headers=headers, json=body
                )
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
        return parse_rest_response(
            payload,
            provider_id=self.provider_id,
            model_version=request.target.model_version,
        )

    async def _health(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider_id=self.provider_id, healthy=True)


def _http_error(response: httpx2.Response) -> DecisionError:
    code = classify_status(response.status_code)
    error = error_for_code(
        code, f"Decision provider returned HTTP {response.status_code}"
    )
    if code == DecisionErrorCode.RATE_LIMITED:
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
