"""REST `/v1/decisions` decision provider adapter (ADR-022, FR-02/03/06/07/10)."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx2

from pda_decision_providers.auth import auth_headers, build_tls_context
from pda_decision_providers.base import BaseDecisionProvider
from pda_decision_providers.config import EvaluateMode, RestDecisionProviderConfig
from pda_decision_providers.errors import (
    DecisionProviderUnavailable,
    DecisionTimeout,
    DecisionUnauthorized,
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
    CanonicalDecisionAudit,
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    DecisionOutcome,
    ProviderHealthStatus,
)
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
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


class RestDecisionProvider(BaseDecisionProvider):
    def __init__(
        self,
        config: RestDecisionProviderConfig,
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

    def update_config(self, config: RestDecisionProviderConfig) -> None:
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

    def _evaluate_url(self) -> str:
        base = self._config.base_url.rstrip("/")
        path = self._config.evaluate_path.rstrip("/")
        if self._config.evaluate_mode is EvaluateMode.EVALUATE:
            return f"{base}{path}:evaluate"
        return f"{base}{path}"

    def _batch_url(self) -> str:
        base = self._config.base_url.rstrip("/")
        path = self._config.evaluate_path.rstrip("/")
        return f"{base}{path}:batchEvaluate"

    def _decision_url(self, decision_id: str) -> str:
        base = self._config.base_url.rstrip("/")
        path = self._config.evaluate_path.rstrip("/")
        return f"{base}{path}/{decision_id}"

    def _headers(
        self, request: CanonicalDecisionRequest, *, request_id: str
    ) -> dict[str, str]:
        headers = build_common_headers(
            request,
            request_id=request_id,
            include_idempotency=True,
            include_caller_service=True,
            default_caller_service=self._config.default_caller_service,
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
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        socket_timeout: float,
    ) -> httpx2.Response:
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

    def _decode(self, response: httpx2.Response) -> dict[str, Any]:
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
        return payload

    async def _send(
        self, request: CanonicalDecisionRequest, *, socket_timeout: float
    ) -> CanonicalDecisionResponse:
        request_id = resolve_request_id(request)
        headers = self._headers(request, request_id=request_id)
        body = build_rest_body(request)
        body["timestamp"] = format_timestamp(ensure_timestamp(request))
        response = await self._post(self._evaluate_url(), headers, body, socket_timeout)
        if response.status_code in (401, 403):
            self._refresh_token()
            headers = self._headers(request, request_id=request_id)
            response = await self._post(
                self._evaluate_url(), headers, body, socket_timeout
            )
        payload = self._decode(response)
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

    async def batch_evaluate(
        self, requests: list[CanonicalDecisionRequest]
    ) -> list[CanonicalDecisionResponse]:
        if not requests:
            return []
        batch = tuple(requests)
        return await self._submit(lambda: self._batch_evaluate(batch))

    async def _batch_evaluate(
        self, requests: tuple[CanonicalDecisionRequest, ...]
    ) -> list[CanonicalDecisionResponse]:
        first = requests[0]
        request_id = resolve_request_id(first)
        headers = self._headers(first, request_id=request_id)
        body = {
            "requests": [
                {
                    **build_rest_body(item),
                    "timestamp": format_timestamp(ensure_timestamp(item)),
                }
                for item in requests
            ]
        }
        socket_timeout = self._clamp_timeout(first) / 1000
        response = await self._post(self._batch_url(), headers, body, socket_timeout)
        payload = self._decode(response)
        raw_items = payload.get("responses")
        if not isinstance(raw_items, list):
            raise DecisionProviderUnavailable(
                "Decision provider batch response missing responses list"
            )
        return [
            parse_decision_response(
                item,
                provider_id=self.provider_id,
                model_version=request.target.model_version,
            )
            for item, request in zip(raw_items, requests, strict=True)
        ]

    async def get_decision(self, decision_id: str) -> CanonicalDecisionAudit:
        return await self._submit(lambda: self._get_decision(decision_id))

    async def _get_decision(self, decision_id: str) -> CanonicalDecisionAudit:
        headers = {"Accept": "application/json"}
        headers.update(auth_headers(self._auth))
        url = self._decision_url(decision_id)
        transport = await self._validated_transport(url)
        try:
            async with self._client(self._timeout_ms / 1000, transport) as client:
                response = await client.get(url, headers=headers)
        except httpx2.TimeoutException as exc:
            raise DecisionTimeout("Decision provider audit request timed out") from exc
        except httpx2.HTTPError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider transport failed"
            ) from exc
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
        try:
            outcome = DecisionOutcome(payload["outcome"])
        except (KeyError, ValueError) as exc:
            raise DecisionProviderUnavailable(
                "Decision provider audit returned an invalid outcome"
            ) from exc
        return CanonicalDecisionAudit(
            decision_id=str(payload.get("decision_id") or decision_id),
            provider_id=self.provider_id,
            outcome=outcome,
            raw_metadata=payload.get("metadata", {}) or {},
        )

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
