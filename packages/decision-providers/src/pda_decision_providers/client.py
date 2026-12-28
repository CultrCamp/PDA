"""Unified decision entry point (ADR-022, FR-01/OCP)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from pathlib import Path

import httpx2

from pda_decision_providers.config import (
    RestDecisionProviderConfig,
    TypesafeSystemOneProviderConfig,
)
from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
    DecisionModelNotFound,
    DecisionProviderUnavailable,
)
from pda_decision_providers.loader import DecisionConfig, load_config
from pda_decision_providers.metrics import DecisionMetrics, process_decision_metrics
from pda_decision_providers.model import (
    CanonicalDecisionAudit,
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    ProviderHealthStatus,
)
from pda_decision_providers.provider import (
    DecisionProviderAdapter,
    FailoverAwareProvider,
)
from pda_decision_providers.rest import RestDecisionProvider
from pda_decision_providers.systemone import TypesafeSystemOneProvider
from pda_security.safe_destination import SafeDestinationValidator

logger = logging.getLogger(__name__)


class DecisionClient:
    """Routes canonical decision requests to registered provider adapters."""

    def __init__(
        self,
        *,
        metrics: DecisionMetrics | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        validator: SafeDestinationValidator | None = None,
        allow_private_network: bool = False,
    ) -> None:
        self._metrics = metrics if metrics is not None else process_decision_metrics
        self._transport = transport
        self._validator = validator or SafeDestinationValidator()
        self._allow_private_network = allow_private_network
        self._providers: dict[str, DecisionProviderAdapter] = {}
        self._model_routes: dict[str, str] = {}

    @property
    def metrics(self) -> DecisionMetrics:
        return self._metrics

    @property
    def provider_ids(self) -> tuple[str, ...]:
        return tuple(self._providers)

    def remove_provider(self, provider_id: str) -> None:
        self._providers.pop(provider_id, None)
        self._model_routes = {
            model_id: routed
            for model_id, routed in self._model_routes.items()
            if routed != provider_id
        }

    def set_model_routes(self, routes: dict[str, str]) -> None:
        self._model_routes = dict(routes)

    def set_provider_routes(self, provider_id: str, model_ids: tuple[str, ...]) -> None:
        self._model_routes = {
            model_id: routed
            for model_id, routed in self._model_routes.items()
            if routed != provider_id
        }
        for model_id in model_ids:
            self._model_routes[model_id] = provider_id

    def register(
        self,
        adapter: DecisionProviderAdapter,
        *,
        model_ids: tuple[str, ...] = (),
    ) -> None:
        self._providers[adapter.provider_id] = adapter
        for model_id in model_ids:
            self._model_routes[model_id] = adapter.provider_id

    def register_rest(
        self, config: RestDecisionProviderConfig, *, model_ids: tuple[str, ...] = ()
    ) -> RestDecisionProvider:
        adapter = RestDecisionProvider(
            config,
            metrics=self._metrics,
            transport=self._transport,
            validator=self._validator,
            allow_private_network=self._allow_private_network,
        )
        self.register(adapter, model_ids=model_ids)
        return adapter

    def register_systemone(
        self,
        config: TypesafeSystemOneProviderConfig,
        *,
        model_ids: tuple[str, ...] = (),
    ) -> TypesafeSystemOneProvider:
        adapter = TypesafeSystemOneProvider(
            config,
            metrics=self._metrics,
            transport=self._transport,
            validator=self._validator,
            allow_private_network=self._allow_private_network,
        )
        self.register(adapter, model_ids=model_ids)
        return adapter

    def apply_config(self, config: DecisionConfig) -> None:
        """Apply a parsed config; update existing providers in place (hot reload)."""
        routes = dict(config.model_routes)
        for rest_config in config.rest:
            existing = self._providers.get(rest_config.provider_id)
            if isinstance(existing, RestDecisionProvider):
                existing.update_config(rest_config)
            else:
                self.register_rest(
                    rest_config,
                    model_ids=tuple(
                        model
                        for model, provider in routes.items()
                        if provider == rest_config.provider_id
                    ),
                )
        for systemone_config in config.systemone:
            existing = self._providers.get(systemone_config.provider_id)
            if isinstance(existing, TypesafeSystemOneProvider):
                existing.update_config(systemone_config)
            else:
                self.register_systemone(
                    systemone_config,
                    model_ids=tuple(
                        model
                        for model, provider in routes.items()
                        if provider == systemone_config.provider_id
                    ),
                )
        for model_id, provider_id in routes.items():
            self._model_routes[model_id] = provider_id

    def reload_config(self, path: Path) -> None:
        """Reload provider configuration from disk without a restart."""
        self.apply_config(load_config(path))

    def _resolve(self, request: CanonicalDecisionRequest) -> DecisionProviderAdapter:
        provider_id = request.target.provider_id
        adapter = self._providers.get(provider_id)
        if adapter is None:
            routed = self._model_routes.get(request.target.model_id)
            if routed is not None:
                adapter = self._providers.get(routed)
        if adapter is None:
            raise DecisionProviderUnavailable(
                f"No decision provider registered for {provider_id!r}"
            )
        return adapter

    async def evaluate(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse:
        adapter = self._resolve(request)
        response = await self._evaluate_with_failover(adapter, request)
        if request.options.shadow_mode:
            self._spawn_shadow(adapter, request)
        return response

    async def _evaluate_with_failover(
        self,
        adapter: DecisionProviderAdapter,
        request: CanonicalDecisionRequest,
    ) -> CanonicalDecisionResponse:
        try:
            return await adapter.evaluate(request)
        except DecisionError as exc:
            if exc.code is DecisionErrorCode.QUEUE_FULL:
                raise
            secondary_id = self._secondary_provider_id(adapter)
            if secondary_id is None:
                raise
            secondary = self._providers.get(secondary_id)
            if secondary is None:
                raise
            fallback = dataclasses.replace(
                request,
                target=dataclasses.replace(request.target, provider_id=secondary_id),
            )
            return await secondary.evaluate(fallback)

    def _spawn_shadow(
        self,
        adapter: DecisionProviderAdapter,
        request: CanonicalDecisionRequest,
    ) -> None:
        shadow_id = self._shadow_provider_id(adapter)
        if shadow_id is None:
            return
        shadow = self._providers.get(shadow_id)
        if shadow is None:
            return
        shadow_request = dataclasses.replace(
            request,
            target=dataclasses.replace(request.target, provider_id=shadow_id),
            options=dataclasses.replace(request.options, shadow_mode=False),
        )

        async def _run() -> None:
            try:
                result = await shadow.evaluate(shadow_request)
                logger.info(
                    "decision_shadow_result trace_id=%s request_id=%s "
                    "shadow_provider_id=%s outcome=%s",
                    request.trace_id,
                    request.request_id,
                    shadow_id,
                    result.outcome,
                )
            except Exception:  # noqa: BLE001 - shadow must never affect primary
                logger.debug(
                    "decision_shadow_failed request_id=%s shadow_provider_id=%s",
                    request.request_id,
                    shadow_id,
                )

        try:
            asyncio.get_running_loop().create_task(_run())
        except RuntimeError:
            pass

    def _secondary_provider_id(self, adapter: DecisionProviderAdapter) -> str | None:
        if isinstance(adapter, FailoverAwareProvider):
            value = adapter.secondary_provider_id()
            return value if isinstance(value, str) and value else None
        return None

    def _shadow_provider_id(self, adapter: DecisionProviderAdapter) -> str | None:
        if isinstance(adapter, FailoverAwareProvider):
            value = adapter.shadow_provider_id()
            return value if isinstance(value, str) and value else None
        return None

    async def batch_evaluate(
        self, requests: list[CanonicalDecisionRequest]
    ) -> list[CanonicalDecisionResponse]:
        return [await self.evaluate(request) for request in requests]

    async def get_decision(self, decision_id: str) -> CanonicalDecisionAudit:
        for adapter in self._providers.values():
            try:
                return await adapter.get_decision(decision_id)
            except DecisionError as exc:
                if exc.code is DecisionErrorCode.INVALID_INPUT:
                    continue
                raise
        raise DecisionModelNotFound(f"Decision {decision_id!r} not found")

    async def health_check(self, provider_id: str) -> ProviderHealthStatus:
        adapter = self._providers.get(provider_id)
        if adapter is None:
            raise DecisionProviderUnavailable(
                f"No decision provider registered for {provider_id!r}"
            )
        return await adapter.health_check()
