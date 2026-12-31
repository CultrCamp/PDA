"""Runtime wiring for decision providers registered in the unified provider store."""

from __future__ import annotations

import logging
from uuid import UUID

import httpx2

from pda_decision_providers.client import DecisionClient
from pda_decision_providers.config import (
    AuthConfig,
    AuthType,
    EvaluateMode,
    FallbackConfig,
    FallbackStrategy,
    RestDecisionProviderConfig,
    ShadowConfig,
    SystemOneTransport,
    TypesafeSystemOneProviderConfig,
)
from pda_decision_providers.loader import DecisionConfig
from pda_decision_providers.metrics import DecisionMetrics, process_decision_metrics
from pda_decision_providers.rest import RestDecisionProvider
from pda_decision_providers.systemone import TypesafeSystemOneProvider
from pda_logging.redaction import classify_exception
from pda_persistence.providers import (
    DecisionProviderOptions,
    ProviderRepository,
    ProviderView,
    default_decision_options,
    is_decision_adapter_type,
)
from pda_security.safe_destination import SafeDestinationValidator

logger = logging.getLogger(__name__)


def _options(item: ProviderView) -> DecisionProviderOptions:
    return item.decision_options or default_decision_options(item.adapter_type)


def build_decision_provider_config(
    item: ProviderView,
    secret: str | None,
) -> RestDecisionProviderConfig | TypesafeSystemOneProviderConfig:
    """Translate a registered provider row into a decision adapter config."""
    if not is_decision_adapter_type(item.adapter_type):
        raise ValueError("Provider is not a decision provider")
    options = _options(item)
    path = options.path or default_decision_options(item.adapter_type).path
    timeout_ms = max(1, round(item.timeout_seconds * 1000))
    auth = AuthConfig(
        auth_type=AuthType(options.auth_type),
        token_supplier=lambda value=secret: value,
        ca_cert_path=options.ca_cert_path,
        client_cert_path=options.client_cert_path,
        client_key_path=options.client_key_path,
    )
    fallback = FallbackConfig(
        strategy=FallbackStrategy(options.fallback_strategy),
        default_outcome=options.default_outcome,
        secondary_provider_id=options.secondary_provider_key,
    )
    shadow = ShadowConfig(shadow_provider_id=options.shadow_provider_key)
    queue = item.queue.to_config()
    if item.adapter_type == "rest_decisions_v1":
        return RestDecisionProviderConfig(
            provider_id=item.provider_key,
            base_url=item.endpoint,
            evaluate_path=path,
            health_path=options.health_path,
            evaluate_mode=EvaluateMode(options.evaluate_mode),
            timeout_ms=timeout_ms,
            max_timeout_ms=max(timeout_ms, 5000),
            auth=auth,
            fallback=fallback,
            queue=queue,
            pii_features=tuple(options.pii_features),
            shadow=shadow,
        )
    return TypesafeSystemOneProviderConfig(
        provider_id=item.provider_key,
        base_url=item.endpoint,
        endpoint_path=path,
        health_path=options.health_path,
        transport=SystemOneTransport.HTTP_JSON,
        timeout_ms=timeout_ms,
        max_timeout_ms=max(timeout_ms, 5000),
        auth=auth,
        fallback=fallback,
        queue=queue,
        pii_features=tuple(options.pii_features),
        shadow=shadow,
    )


def create_decision_adapter(
    config: RestDecisionProviderConfig | TypesafeSystemOneProviderConfig,
    *,
    metrics: DecisionMetrics | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> RestDecisionProvider | TypesafeSystemOneProvider:
    selected_metrics = metrics if metrics is not None else DecisionMetrics()
    if isinstance(config, RestDecisionProviderConfig):
        return RestDecisionProvider(
            config,
            metrics=selected_metrics,
            transport=transport,
            validator=validator,
            allow_private_network=allow_private_network,
        )
    return TypesafeSystemOneProvider(
        config,
        metrics=selected_metrics,
        transport=transport,
        validator=validator,
        allow_private_network=allow_private_network,
    )


class DecisionProviderRuntime:
    """Keeps one DecisionClient synchronized with enabled registered providers."""

    def __init__(
        self,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        metrics: DecisionMetrics | None = None,
        validator: SafeDestinationValidator | None = None,
        allow_private_network: bool = False,
    ) -> None:
        self._validator = validator or SafeDestinationValidator()
        self._allow_private_network = allow_private_network
        self._client = DecisionClient(
            metrics=metrics if metrics is not None else process_decision_metrics,
            transport=transport,
            validator=self._validator,
            allow_private_network=allow_private_network,
        )

    @property
    def client(self) -> DecisionClient:
        return self._client

    @property
    def validator(self) -> SafeDestinationValidator:
        return self._validator

    @property
    def allow_private_network(self) -> bool:
        return self._allow_private_network

    def remove_provider(self, provider_key: str) -> None:
        self._client.remove_provider(provider_key)

    def upsert_provider(self, item: ProviderView, secret: str | None) -> None:
        if not is_decision_adapter_type(item.adapter_type) or not item.enabled:
            self._client.remove_provider(item.provider_key)
            return
        config = build_decision_provider_config(item, secret)
        routes = {
            model_id: item.provider_key for model_id in _options(item).model_routes
        }
        if isinstance(config, RestDecisionProviderConfig):
            decision_config = DecisionConfig(
                rest=(config,), model_routes=tuple(routes.items())
            )
        else:
            decision_config = DecisionConfig(
                systemone=(config,), model_routes=tuple(routes.items())
            )
        self._client.apply_config(decision_config)
        self._client.set_provider_routes(
            item.provider_key, tuple(_options(item).model_routes)
        )

    async def sync(self, repository: ProviderRepository, owner_id: UUID) -> None:
        items = await repository.list_providers(owner_id)
        decision_items = [
            item
            for item in items
            if is_decision_adapter_type(item.adapter_type) and item.enabled
        ]
        wanted = {item.provider_key for item in decision_items}
        for provider_id in self._client.provider_ids:
            if provider_id not in wanted:
                self._client.remove_provider(provider_id)

        rest: list[RestDecisionProviderConfig] = []
        systemone: list[TypesafeSystemOneProviderConfig] = []
        routes: dict[str, str] = {}
        for item in decision_items:
            try:
                secret = await repository.read_secret(owner_id, item.id)
                config = build_decision_provider_config(item, secret)
            except Exception as exc:  # noqa: BLE001 - provider config is best effort.
                exception_class, reason = classify_exception(exc)
                logger.error(
                    "decision_provider_config_invalid provider_key=%s "
                    "exception_class=%s reason=%s",
                    item.provider_key,
                    exception_class,
                    reason,
                )
                self._client.remove_provider(item.provider_key)
                continue
            for model_id in _options(item).model_routes:
                routes[model_id] = item.provider_key
            if isinstance(config, RestDecisionProviderConfig):
                rest.append(config)
            else:
                systemone.append(config)

        self._client.apply_config(
            DecisionConfig(
                rest=tuple(rest),
                systemone=tuple(systemone),
                model_routes=tuple(routes.items()),
            )
        )
        self._client.set_model_routes(routes)
