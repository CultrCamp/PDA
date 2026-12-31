"""Contracts for batched embedding providers."""

from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from pda_request_queue import RequestQueueFull

EmbeddingMetric = Literal["cosine", "l2", "ip"]


class EmbeddingProviderError(Exception):
    pass


class EmbeddingQueueFullError(EmbeddingProviderError):
    code = RequestQueueFull.code


class EmbeddingTimeoutError(EmbeddingProviderError):
    pass


class EmbeddingRateLimitError(EmbeddingProviderError):
    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__("Embedding provider rate limited the request")
        self.retry_after = retry_after


class EmbeddingAuthError(EmbeddingProviderError):
    pass


class UnsupportedEmbeddingModel(EmbeddingProviderError):
    pass


class EmbeddingDimensionMismatchError(EmbeddingProviderError):
    pass


class UnsupportedOnDeviceEmbeddingError(EmbeddingProviderError):
    pass


@dataclass(frozen=True, slots=True)
class EmbeddingCapabilities:
    provider_id: str
    model: str
    dimensions: int
    max_batch_size: int = 32
    max_input_tokens: int = 8192
    distance_metric: EmbeddingMetric = "cosine"
    supports_dimensions_param: bool = False
    is_on_device: bool = False


@dataclass(frozen=True, slots=True)
class EmbeddingRequest:
    texts: tuple[str, ...]
    model: str
    dimensions: int | None = None
    request_id: UUID | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    vectors: tuple[tuple[float, ...], ...]
    model: str
    dimensions: int
    usage_tokens: int | None = None
    latency_ms: int | None = None


class EmbeddingProvider(Protocol):
    def capabilities(self) -> EmbeddingCapabilities: ...

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult: ...
