"""Typesafe SystemOne `/typesafe/v1/systemone` decision adapter (ADR-022, FR-04/05)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import httpx2

from pda_decision_providers.auth import auth_headers, build_tls_context
from pda_decision_providers.base import BaseDecisionProvider
from pda_decision_providers.config import (
    SystemOneTransport,
    TypesafeSystemOneProviderConfig,
)
from pda_decision_providers.errors import (
    DecisionInvalidInput,
    DecisionProviderUnavailable,
    DecisionTimeout,
    DecisionUnauthorized,
    UnsupportedError,
)
from pda_decision_providers.headers import (
    build_common_headers,
    ensure_timestamp,
    format_timestamp,
    resolve_request_id,
)
from pda_decision_providers.mapping import http_error, parse_decision_response
from pda_decision_providers.metrics import DecisionMetrics
from pda_decision_providers.model import (
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    ProviderHealthStatus,
)
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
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


def build_systemone_body(
    request: CanonicalDecisionRequest, *, request_id: str | None = None
) -> dict[str, Any]:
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
            if value:
                flags.append("VERIFIED")
            continue
        metrics[key] = value

    raw_flags = features.get("flags", [])
    if not isinstance(raw_flags, list) or not all(
        isinstance(item, str) for item in raw_flags
    ):
        raise DecisionInvalidInput("features.flags must be a list of strings")
    flags.extend(raw_flags)

    timestamp = ensure_timestamp(request)
    metadata_request_id = (
        request_id or request.request_id or request.idempotency_key or str(uuid4())
    )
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


class TypesafeSystemOneProvider(BaseDecisionProvider):
    def __init__(
        self,
        config: TypesafeSystemOneProviderConfig,
        *,
        metrics: DecisionMetrics,
        transport: httpx2.AsyncBaseTransport | None = None,
        validator: SafeDestinationValidator | None = None,
        allow_private_network: bool = False,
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
        self._validator = validator or SafeDestinationValidator()
        self._allow_private_network = allow_private_network
        self._tls = build_tls_context(config.auth)

    def update_config(self, config: TypesafeSystemOneProviderConfig) -> None:
        """Apply new endpoint/limits/resilience settings without a restart."""
        self._config = config
        self._timeout_ms = config.timeout_ms
        self._max_timeout_ms = config.max_timeout_ms
        self._shadow_provider_id = config.shadow.shadow_provider_id
        self.update_queue_config(config.queue)
        self.update_retry_config(config.retry)
        self.update_fallback_config(config.fallback)
        self.update_circuit_config(config.circuit)
        self.update_auth_config(config.auth)
        self._tls = build_tls_context(config.auth)

    def _url(self) -> str:
        return f"{self._config.base_url.rstrip('/')}{self._config.endpoint_path}"

    def _headers(
        self, request: CanonicalDecisionRequest, *, request_id: str
    ) -> dict[str, str]:
        headers = build_common_headers(
            request,
            request_id=request_id,
            include_idempotency=False,
            include_caller_service=False,
        )
        headers.update(auth_headers(self._auth))
        return headers

    async def _validated_transport(self, url: str) -> httpx2.AsyncBaseTransport | None:
        try:
            destination = await self._validator.validate_url(
                url, allow_private_network=self._allow_private_network
            )
        except UnsafeDestinationError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider endpoint is not allowed"
            ) from exc
        if self._transport is not None:
            return self._transport
        return PinnedTransport(
            pinned_ip=destination.pinned_ip,
            host=destination.host,
            port=destination.port,
            ssl_context=self._tls,
        )

    def _client(
        self,
        socket_timeout: float,
        transport: httpx2.AsyncBaseTransport | None,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            timeout=httpx2.Timeout(timeout=socket_timeout, connect=socket_timeout),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            verify=self._tls if self._tls is not None else True,
        )

    async def _post(
        self,
        headers: dict[str, str],
        body: dict[str, Any],
        socket_timeout: float,
    ) -> httpx2.Response:
        url = self._url()
        transport = await self._validated_transport(url)
        try:
            async with self._client(socket_timeout, transport) as client:
                return await client.post(url, headers=headers, json=body)
        except httpx2.TimeoutException as exc:
            raise DecisionTimeout("Decision provider request timed out") from exc
        except httpx2.HTTPError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider transport failed"
            ) from exc

    async def _send(
        self, request: CanonicalDecisionRequest, *, socket_timeout: float
    ) -> CanonicalDecisionResponse:
        if self._config.transport is SystemOneTransport.GRPC:
            raise UnsupportedError(
                "Native gRPC transport is not available in this build"
            )
        if request.target.policy_name is None:
            raise DecisionInvalidInput(
                "target.policy_name is required for SystemOne routing"
            )
        request_id = resolve_request_id(request)
        body = build_systemone_body(request, request_id=request_id)
        headers = self._headers(request, request_id=request_id)
        response = await self._post(headers, body, socket_timeout)
        if response.status_code in (401, 403):
            self._refresh_token()
            headers = self._headers(request, request_id=request_id)
            response = await self._post(headers, body, socket_timeout)
        if response.status_code != 200:
            raise http_error(response)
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
        return parse_decision_response(
            payload,
            provider_id=self.provider_id,
            model_version=request.target.model_version,
        )

    def _refresh_token(self) -> None:
        supplier = self._auth.token_supplier
        refresh = getattr(supplier, "refresh", None)
        if callable(refresh):
            refresh()

    async def _health(self) -> ProviderHealthStatus:
        headers = {"Accept": "application/json"}
        headers.update(auth_headers(self._auth))
        timeout = min(self._config.timeout_ms / 1000, 10.0)
        url = self._config.base_url.rstrip("/")
        transport = await self._validated_transport(url)
        try:
            async with asyncio.timeout(timeout):
                async with self._client(timeout, transport) as client:
                    response = await client.get(url, headers=headers)
        except (TimeoutError, httpx2.TimeoutException) as exc:
            raise DecisionTimeout("Decision provider health check timed out") from exc
        except httpx2.HTTPError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider health check transport failed"
            ) from exc
        if response.status_code in (401, 403):
            raise DecisionUnauthorized("Decision provider rejected credentials")
        if response.status_code >= 500:
            raise DecisionProviderUnavailable(
                f"Decision provider returned HTTP {response.status_code}"
            )
        return ProviderHealthStatus(
            provider_id=self.provider_id,
            healthy=200 <= response.status_code < 300,
        )
