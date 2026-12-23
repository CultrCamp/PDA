"""Deterministic embeddings for local tests."""

import asyncio
import math
import random
import re
from hashlib import sha256
from itertools import pairwise

from pda_providers.embedding import (
    EmbeddingCapabilities,
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    EmbeddingRequest,
    EmbeddingResult,
    UnsupportedEmbeddingModel,
)


def _vector(text: str, dimensions: int) -> tuple[float, ...]:
    tokens = re.findall(r"\w+", text.casefold())
    features = tokens + [" ".join(pair) for pair in pairwise(tokens)]
    values = [0.0] * dimensions
    for feature in features or [text]:
        rng = random.Random(sha256(feature.encode()).digest())
        direction = [rng.uniform(-1, 1) for _ in values]
        norm = math.hypot(*direction)
        for index, value in enumerate(direction):
            values[index] += value / norm
    norm = math.hypot(*values)
    if norm == 0:
        return (1.0,) + (0.0,) * (dimensions - 1)
    return tuple(value / norm for value in values)


class MockEmbeddingProvider:
    def __init__(
        self,
        dimensions: int = 64,
        *,
        fail_with: Exception | None = None,
        fail_on_call: int | None = None,
        override_dimensions: int | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        if dimensions < 1:
            raise ValueError("Embedding dimensions must be positive")
        self._capabilities = EmbeddingCapabilities("mock", "mock", dimensions)
        self.fail_with = fail_with
        self.fail_on_call = fail_on_call
        self.override_dimensions = override_dimensions
        self.delay_seconds = delay_seconds
        self.call_count = 0
        self.recorded_texts: list[tuple[str, ...]] = []

    def capabilities(self) -> EmbeddingCapabilities:
        return self._capabilities

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        self.call_count += 1
        self.recorded_texts.append(request.texts)
        call = self.call_count
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_with is not None and self.fail_on_call in (None, call):
            raise self.fail_with
        if not request.texts:
            raise EmbeddingProviderError("Embedding batch must contain text")
        if request.model != self._capabilities.model:
            raise UnsupportedEmbeddingModel("Embedding model is unsupported")
        dimensions = self._capabilities.dimensions
        if request.dimensions not in (None, dimensions):
            raise EmbeddingDimensionMismatchError("Embedding dimensions do not match")
        if self.override_dimensions is not None:
            dimensions = self.override_dimensions
        return EmbeddingResult(
            tuple(_vector(text, dimensions) for text in request.texts),
            request.model,
            dimensions,
        )
