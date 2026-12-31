"""External configuration loader for decision providers (ADR-022, NFR-04)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pda_decision_providers.config import (
    AuthConfig,
    AuthType,
    CircuitBreakerConfig,
    EvaluateMode,
    FallbackConfig,
    FallbackStrategy,
    QueueConfig,
    RestDecisionProviderConfig,
    RetryConfig,
    ShadowConfig,
    SystemOneTransport,
    TypesafeSystemOneProviderConfig,
)


@dataclass(frozen=True, slots=True)
class DecisionConfig:
    rest: tuple[RestDecisionProviderConfig, ...] = ()
    systemone: tuple[TypesafeSystemOneProviderConfig, ...] = ()
    model_routes: tuple[tuple[str, str], ...] = ()


def _auth(raw: dict[str, Any]) -> AuthConfig:
    return AuthConfig(
        auth_type=AuthType(raw.get("auth_type", "none")),
        ca_cert_path=raw.get("ca_cert_path"),
        client_cert_path=raw.get("client_cert_path"),
        client_key_path=raw.get("client_key_path"),
    )


def _retry(raw: dict[str, Any]) -> RetryConfig:
    return RetryConfig(
        max_retries=raw.get("max_retries", 2),
        base_delay_seconds=raw.get("base_delay_seconds", 0.05),
        max_delay_seconds=raw.get("max_delay_seconds", 1.0),
        jitter=raw.get("jitter", 0.1),
    )


def _circuit(raw: dict[str, Any]) -> CircuitBreakerConfig:
    return CircuitBreakerConfig(
        failure_rate_threshold=raw.get("failure_rate_threshold", 0.5),
        minimum_calls=raw.get("minimum_calls", 20),
        window_seconds=raw.get("window_seconds", 60.0),
        half_open_max_calls=raw.get("half_open_max_calls", 1),
        recovery_timeout_seconds=raw.get("recovery_timeout_seconds", 30.0),
    )


def _fallback(raw: dict[str, Any]) -> FallbackConfig:
    return FallbackConfig(
        strategy=FallbackStrategy(raw.get("strategy", "default_outcome")),
        default_outcome=raw.get("default_outcome", "MANUAL_REVIEW"),
        secondary_provider_id=raw.get("secondary_provider_id"),
    )


def _queue(raw: object, provider_id: str) -> QueueConfig:
    if not isinstance(raw, dict):
        raise ValueError(f"{provider_id}: queue must be a JSON object")  # noqa: TRY004
    try:
        return QueueConfig(
            **{key: raw[key] for key in ("concurrency", "buffer_size") if key in raw}
        )
    except ValueError as exc:
        raise ValueError(f"{provider_id}: invalid queue setting: {exc}") from exc


def _shadow(raw: dict[str, Any]) -> ShadowConfig:
    return ShadowConfig(shadow_provider_id=raw.get("shadow_provider_id"))


def parse_config(raw: dict[str, Any]) -> DecisionConfig:
    """Parse a JSON-compatible dict into typed provider configuration."""
    rest: list[RestDecisionProviderConfig] = []
    for item in raw.get("decision_providers", {}).values():
        if item.get("type") == "rest_decisions_v1":
            rest.append(
                RestDecisionProviderConfig(
                    provider_id=item["provider_id"],
                    base_url=item["base_url"],
                    evaluate_path=item.get("evaluate_path", "/v1/decisions"),
                    health_path=item.get("health_path"),
                    evaluate_mode=EvaluateMode(item.get("evaluate_mode", "evaluate")),
                    timeout_ms=item.get("timeout_ms", 250),
                    max_timeout_ms=item.get("max_timeout_ms", 5000),
                    auth=_auth(item.get("auth", {})),
                    retry=_retry(item.get("retry", {})),
                    circuit=_circuit(item.get("circuit", {})),
                    fallback=_fallback(item.get("fallback", {})),
                    queue=_queue(item.get("queue", {}), item["provider_id"]),
                    default_caller_service=item.get("default_caller_service"),
                    pii_features=tuple(item.get("pii_features", ())),
                    shadow=_shadow(item.get("shadow", {})),
                )
            )
    systemone: list[TypesafeSystemOneProviderConfig] = []
    for item in raw.get("decision_providers", {}).values():
        if item.get("type") == "typesafe_systemone_v1":
            systemone.append(
                TypesafeSystemOneProviderConfig(
                    provider_id=item["provider_id"],
                    base_url=item["base_url"],
                    endpoint_path=item.get("endpoint_path", "/typesafe/v1/systemone"),
                    health_path=item.get("health_path"),
                    transport=SystemOneTransport(item.get("transport", "http_json")),
                    timeout_ms=item.get("timeout_ms", 150),
                    max_timeout_ms=item.get("max_timeout_ms", 5000),
                    strict_schema_validation=item.get("strict_schema_validation", True),
                    auth=_auth(item.get("auth", {})),
                    retry=_retry(item.get("retry", {})),
                    circuit=_circuit(item.get("circuit", {})),
                    fallback=_fallback(item.get("fallback", {})),
                    queue=_queue(item.get("queue", {}), item["provider_id"]),
                    default_caller_service=item.get("default_caller_service"),
                    pii_features=tuple(item.get("pii_features", ())),
                    shadow=_shadow(item.get("shadow", {})),
                )
            )
    routes = tuple(
        (model_id, provider_id)
        for model_id, provider_id in raw.get("model_routes", {}).items()
    )
    return DecisionConfig(
        rest=tuple(rest), systemone=tuple(systemone), model_routes=routes
    )


def load_config(path: Path) -> DecisionConfig:
    """Load a JSON configuration file into typed provider configuration."""
    return parse_config(json.loads(path.read_text(encoding="utf-8")))
