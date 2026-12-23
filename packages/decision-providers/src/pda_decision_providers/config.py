"""Provider configuration models (ADR-022, requirements §5.4)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class AuthConfig:
    """Authentication settings for a decision provider."""

    auth_type: str = "none"  # none | bearer_token | service_token | mtls
    token_supplier: object | None = None
    ca_cert_path: str | None = None
    client_cert_path: str | None = None
    client_key_path: str | None = None

    def __post_init__(self) -> None:
        if self.auth_type not in {
            "none",
            "bearer_token",
            "service_token",
            "mtls",
        }:
            raise ValueError(f"Unknown auth_type: {self.auth_type}")


@dataclass(frozen=True, slots=True)
class CircuitBreakerConfig:
    failure_rate_threshold: float = 0.5
    minimum_calls: int = 20
    window_seconds: float = 60.0
    half_open_max_calls: int = 1
    recovery_timeout_seconds: float = 30.0


@dataclass(frozen=True, slots=True)
class RetryConfig:
    max_retries: int = 2
    base_delay_seconds: float = 0.05
    max_delay_seconds: float = 1.0
    jitter: float = 0.1


@dataclass(frozen=True, slots=True)
class FallbackConfig:
    """How to behave when the provider fails or the circuit is open."""

    strategy: str = (
        "default_outcome"  # default_outcome | secondary_provider | fail_fast
    )
    default_outcome: str = "MANUAL_REVIEW"
    secondary_provider_id: str | None = None


@dataclass(frozen=True, slots=True)
class QueueConfig:
    concurrency: int = 1
    buffer_size: int = 20

    def __post_init__(self) -> None:
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if self.buffer_size < 0:
            raise ValueError("buffer_size must be >= 0")


@dataclass(frozen=True, slots=True)
class ShadowConfig:
    """Optional secondary provider that receives a duplicate call in shadow mode."""

    shadow_provider_id: str | None = None


@dataclass(frozen=True, slots=True)
class RestDecisionProviderConfig:
    provider_id: str
    base_url: str
    evaluate_path: str = "/v1/decisions"
    evaluate_mode: str = (
        "evaluate"  # "record" -> POST /v1/decisions, "evaluate" -> :evaluate
    )
    batch_path: str | None = None
    get_path: str | None = None
    timeout_ms: int = 250
    max_timeout_ms: int = 5000
    auth: AuthConfig = field(default_factory=AuthConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    circuit: CircuitBreakerConfig = field(default_factory=CircuitBreakerConfig)
    fallback: FallbackConfig = field(default_factory=FallbackConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    default_caller_service: str | None = None
    pii_features: tuple[str, ...] = ()
    shadow: ShadowConfig = field(default_factory=ShadowConfig)


@dataclass(frozen=True, slots=True)
class TypesafeSystemOneProviderConfig:
    provider_id: str
    base_url: str
    endpoint_path: str = "/typesafe/v1/systemone"
    transport: str = "http_json"  # "http_json" | "grpc"
    timeout_ms: int = 150
    max_timeout_ms: int = 5000
    strict_schema_validation: bool = True
    auth: AuthConfig = field(default_factory=AuthConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    circuit: CircuitBreakerConfig = field(default_factory=CircuitBreakerConfig)
    fallback: FallbackConfig = field(default_factory=FallbackConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    default_caller_service: str | None = None
    pii_features: tuple[str, ...] = ()
    shadow: ShadowConfig = field(default_factory=ShadowConfig)
