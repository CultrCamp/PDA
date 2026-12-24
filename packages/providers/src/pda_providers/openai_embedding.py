"""Server-side OpenAI-compatible embeddings."""

import asyncio
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import perf_counter
from typing import Any

import httpx2

from pda_providers.embedding import (
    EmbeddingAuthError,
    EmbeddingCapabilities,
    EmbeddingDimensionMismatchError,
    EmbeddingMetric,
    EmbeddingProviderError,
    EmbeddingQueueFullError,
    EmbeddingRateLimitError,
    EmbeddingRequest,
    EmbeddingResult,
    EmbeddingTimeoutError,
    UnsupportedEmbeddingModel,
)
from pda_providers.llm import LLMEndpointBlocked
from pda_providers.openai_compatible import (
    IPResolver,
    OpenAICompatibleConfig,
    SecretSupplier,
    _SSRFSafeTransport,
    validate_provider_endpoint,
)
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            return max(0.0, (deadline - datetime.now(UTC)).total_seconds())
        except TypeError, ValueError, OverflowError:
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _is_model_error(response: httpx2.Response) -> bool:
    try:
        error = response.json()["error"]
        if error.get("code") in (
            "model_not_found",
            "unsupported_model",
            "model_not_supported",
        ):
            return True
        message = error.get("message", "").casefold()
        return "model" in message and any(
            phrase in message
            for phrase in (
                "not found",
                "does not exist",
                "unsupported",
                "not supported",
            )
        )
    except AttributeError, KeyError, TypeError, ValueError:
        return False


def _check_status(response: httpx2.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status in (401, 403):
        raise EmbeddingAuthError("Embedding provider rejected authentication")
    if status == 404 or (status == 400 and _is_model_error(response)):
        raise UnsupportedEmbeddingModel("Embedding model is unsupported")
    if status == 429:
        raise EmbeddingRateLimitError(_retry_after(response.headers.get("Retry-After")))
    raise EmbeddingProviderError(f"Embedding provider returned HTTP {status}")


def _parse_vector(
    raw: Any, dimensions: int, metric: EmbeddingMetric
) -> tuple[float, ...]:
    if not isinstance(raw, list) or len(raw) != dimensions:
        raise EmbeddingDimensionMismatchError(
            "Embedding vector has unexpected dimensions"
        )
    try:
        if any(type(value) not in (int, float) for value in raw):
            raise ValueError
        vector = tuple(float(value) for value in raw)
        if not all(math.isfinite(value) for value in vector):
            raise ValueError
    except OverflowError, ValueError:
        raise EmbeddingDimensionMismatchError(
            "Embedding vector has invalid values"
        ) from None
    if metric == "cosine":
        scale = max(map(abs, vector))
        if scale:
            scaled = tuple(value / scale for value in vector)
            norm = math.hypot(*scaled)
            return tuple(value / norm for value in scaled)
    return vector


def _parse_result(
    response: httpx2.Response,
    request: EmbeddingRequest,
    dimensions: int,
    metric: EmbeddingMetric,
    latency_ms: int,
) -> EmbeddingResult:
    try:
        body = response.json()
        data = body["data"]
        if not isinstance(data, list) or len(data) != len(request.texts):
            raise ValueError
        ordered = sorted(data, key=lambda item: item["index"])
        for index, item in enumerate(ordered):
            if type(item["index"]) is not int or item["index"] != index:
                raise ValueError
        vectors = tuple(
            _parse_vector(item["embedding"], dimensions, metric) for item in ordered
        )
    except KeyError, TypeError, ValueError:
        raise EmbeddingProviderError(
            "Embedding provider returned an invalid batch"
        ) from None
    usage = body.get("usage")
    tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    return EmbeddingResult(
        vectors,
        request.model,
        dimensions,
        tokens if type(tokens) is int else None,
        latency_ms,
    )


class OpenAICompatibleEmbeddingProvider:
    def __init__(
        self,
        config: OpenAICompatibleConfig,
        model: str,
        dimensions: int,
        *,
        api_key_supplier: SecretSupplier,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve_ips: IPResolver | None = None,
        distance_metric: EmbeddingMetric = "cosine",
        supports_dimensions_param: bool = False,
        request_queue: RequestQueue | None = None,
    ) -> None:
        if not model.strip() or dimensions < 1:
            raise ValueError("Embedding model and positive dimensions are required")
        try:
            self._url = validate_provider_endpoint(
                config.base_url, resolve_ips=resolve_ips
            )
        except LLMEndpointBlocked, OSError, ValueError:
            raise EmbeddingProviderError(
                "Embedding endpoint is invalid or blocked"
            ) from None
        self._config = config
        self._request_queue = request_queue or RequestQueue(config.queue)
        self._key_supplier = api_key_supplier
        self._transport = transport
        self._resolver = resolve_ips
        self._capabilities = EmbeddingCapabilities(
            "openai_compatible",
            model,
            dimensions,
            distance_metric=distance_metric,
            supports_dimensions_param=supports_dimensions_param,
        )

    def capabilities(self) -> EmbeddingCapabilities:
        return self._capabilities

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        capabilities = self._capabilities
        if not request.texts or len(request.texts) > capabilities.max_batch_size:
            raise EmbeddingProviderError("Invalid embedding batch size")
        if request.model != capabilities.model:
            raise UnsupportedEmbeddingModel("Embedding model is unsupported")

        payload: dict[str, str | tuple[str, ...] | int] = {
            "model": request.model,
            "input": request.texts,
        }
        dimensions = capabilities.dimensions
        if request.dimensions is not None:
            if request.dimensions < 1 or (
                request.dimensions != dimensions
                and not capabilities.supports_dimensions_param
            ):
                raise EmbeddingDimensionMismatchError(
                    "Embedding dimensions are unsupported"
                )
            dimensions = request.dimensions
            if capabilities.supports_dimensions_param:
                payload["dimensions"] = dimensions

        timeout = request.timeout_seconds
        if timeout is None:
            timeout = self._config.timeout_seconds
        if not math.isfinite(timeout) or timeout <= 0:
            raise EmbeddingProviderError(
                "Embedding timeout must be finite and positive"
            )

        try:
            return await self._request_queue.submit(
                lambda: self._embed_request(request, payload, dimensions, timeout)
            )
        except RequestQueueFull as exc:
            raise EmbeddingQueueFullError(
                "Embedding provider request queue is full"
            ) from exc

    async def _embed_request(
        self,
        request: EmbeddingRequest,
        payload: dict[str, str | tuple[str, ...] | int],
        dimensions: int,
        timeout: float,
    ) -> EmbeddingResult:
        headers = {}
        if request.request_id is not None:
            headers["X-Client-Request-Id"] = str(request.request_id)
        key = self._key_supplier()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        started = perf_counter()
        try:
            async with asyncio.timeout(timeout):
                async with httpx2.AsyncClient(
                    transport=self._transport
                    or _SSRFSafeTransport(resolve_ips=self._resolver),
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx2.Timeout(
                        timeout,
                        connect=min(timeout, self._config.connect_timeout_seconds),
                    ),
                ) as client:
                    response = await client.post(
                        self._url + "/embeddings", headers=headers, json=payload
                    )
        except TimeoutError, httpx2.TimeoutException:
            raise EmbeddingTimeoutError("Embedding request timed out") from None
        except LLMEndpointBlocked:
            raise EmbeddingProviderError("Embedding endpoint was blocked") from None
        except httpx2.HTTPError, httpx2.InvalidURL, ValueError:
            raise EmbeddingProviderError("Embedding transport failed") from None

        _check_status(response)
        return _parse_result(
            response,
            request,
            dimensions,
            self._capabilities.distance_metric,
            round((perf_counter() - started) * 1000),
        )
