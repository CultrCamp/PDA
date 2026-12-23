import asyncio
import json
import math

import httpx2
import pytest

from pda_persistence.providers import IMPLEMENTED_CAPABILITIES
from pda_providers import EmbeddingRequest, MockEmbeddingProvider, OnDeviceAdapter
from pda_providers.adapters import AdapterContext, TypecastAdapter, get_adapter
from pda_providers.embedding import (
    EmbeddingAuthError,
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    EmbeddingRateLimitError,
    EmbeddingTimeoutError,
    UnsupportedEmbeddingModel,
    UnsupportedOnDeviceEmbeddingError,
)
from pda_providers.openai_compatible import OpenAICompatibleConfig
from pda_providers.openai_embedding import OpenAICompatibleEmbeddingProvider

KEY = "private-api-key"
INPUT = "private input text"


def provider_for(handler, *, url="https://embeddings.example/v1"):
    return OpenAICompatibleEmbeddingProvider(
        OpenAICompatibleConfig(url),
        "test-model",
        2,
        api_key_supplier=lambda: KEY,
        transport=httpx2.MockTransport(handler),
    )


def test_mock_vectors_preserve_order_and_shared_terms():
    provider = MockEmbeddingProvider()
    texts = ("apple orchard harvest", "apple orchard fruit", "ocean coral reef")
    model = provider.capabilities().model
    result = asyncio.run(provider.embed(EmbeddingRequest(texts, model)))
    reverse = asyncio.run(provider.embed(EmbeddingRequest(texts[::-1], model)))
    assert result.vectors == reverse.vectors[::-1]
    assert all(math.hypot(*vector) == pytest.approx(1) for vector in result.vectors)
    first, similar, unrelated = result.vectors
    assert math.sumprod(first, similar) > math.sumprod(first, unrelated)


@pytest.mark.parametrize("error", [EmbeddingTimeoutError(), EmbeddingRateLimitError(3)])
def test_mock_injects_failure_on_selected_call(error):
    provider = MockEmbeddingProvider(
        1, fail_with=error, fail_on_call=2, override_dimensions=3
    )
    request = EmbeddingRequest((INPUT,), provider.capabilities().model)
    result = asyncio.run(provider.embed(request))
    assert result.dimensions == len(result.vectors[0]) == 3
    with pytest.raises(type(error)):
        asyncio.run(provider.embed(request))
    assert provider.call_count == 2
    assert provider.recorded_texts == [(INPUT,), (INPUT,)]


def test_http_orders_vectors_and_normalizes_cosine():
    def respond(request):
        assert str(request.url) == "https://embeddings.example/v1/embeddings"
        assert request.method == "POST"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        assert json.loads(request.content) == {
            "input": [INPUT, "second"],
            "model": "test-model",
        }
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0, 0]},
                    {"index": 0, "embedding": [3, 4]},
                ],
                "usage": {"total_tokens": 8},
            },
        )

    result = asyncio.run(
        provider_for(respond).embed(EmbeddingRequest((INPUT, "second"), "test-model"))
    )
    assert result.vectors == ((0.6, 0.8), (0, 0))
    assert result.usage_tokens == 8


def no_network(request):
    pytest.fail("Unexpected HTTP request")


def test_http_rejects_blocked_endpoint():
    with pytest.raises(EmbeddingProviderError, match="endpoint"):
        provider_for(no_network, url="http://169.254.169.254")


def test_http_rejects_empty_batch():
    with pytest.raises(EmbeddingProviderError):
        asyncio.run(provider_for(no_network).embed(EmbeddingRequest((), "test-model")))


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (401, "", EmbeddingAuthError),
        (403, "", EmbeddingAuthError),
        (404, "", UnsupportedEmbeddingModel),
        (400, "model_not_found", UnsupportedEmbeddingModel),
        (429, "", EmbeddingRateLimitError),
        (500, "", EmbeddingProviderError),
    ],
)
def test_http_maps_errors_without_sensitive_data(status, code, error):
    def respond(request):
        return httpx2.Response(
            status,
            headers={"Retry-After": "2.5"},
            json={
                "error": {"code": code, "message": f"{INPUT} {KEY}"},
            },
        )

    with pytest.raises(error) as exc:
        asyncio.run(
            provider_for(respond).embed(EmbeddingRequest((INPUT,), "test-model"))
        )
    assert KEY not in str(exc.value)
    assert INPUT not in str(exc.value)
    if isinstance(exc.value, EmbeddingRateLimitError):
        assert exc.value.retry_after == 2.5


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx2.ReadTimeout, EmbeddingTimeoutError),
        (httpx2.ConnectError, EmbeddingProviderError),
    ],
)
def test_http_maps_transport_errors(failure, error):
    def respond(request):
        raise failure(f"{KEY} {INPUT}")

    with pytest.raises(error) as exc:
        asyncio.run(
            provider_for(respond).embed(EmbeddingRequest((INPUT,), "test-model"))
        )
    assert KEY not in str(exc.value)
    assert INPUT not in str(exc.value)
    assert exc.value.__suppress_context__


@pytest.mark.parametrize("vector", [[1], [1, math.nan], [1, math.inf]])
def test_http_rejects_wrong_dimensions_and_nonfinite_values(vector):
    def respond(request):
        body = json.dumps({"data": [{"index": 0, "embedding": vector}]})
        return httpx2.Response(200, content=body.encode())

    with pytest.raises(EmbeddingDimensionMismatchError):
        asyncio.run(
            provider_for(respond).embed(EmbeddingRequest((INPUT,), "test-model"))
        )


def test_openai_adapter_creates_embedding_provider():
    context = AdapterContext(
        OpenAICompatibleConfig("https://embeddings.example/v1"), lambda: KEY
    )
    provider = get_adapter("openai_compatible").create_embedding(
        context, "test-model", 2
    )
    assert isinstance(provider, OpenAICompatibleEmbeddingProvider)
    assert provider.capabilities().dimensions == 2


def test_adapters_report_unavailable_embeddings():
    context = AdapterContext(
        OpenAICompatibleConfig("https://embeddings.example/v1"), lambda: KEY
    )
    with pytest.raises(UnsupportedEmbeddingModel):
        TypecastAdapter().create_embedding(context, "test-model", 2)
    with pytest.raises(UnsupportedOnDeviceEmbeddingError):
        OnDeviceAdapter().create_embedding(context, "test-model", 2)


def test_embedding_is_an_implemented_capability():
    assert "embedding" in IMPLEMENTED_CAPABILITIES
