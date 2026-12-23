"""Code-owned provider adapters. External settings never load arbitrary plugins."""

from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

import httpx2

from pda_providers.connection import ProviderConnectionConfig
from pda_providers.embedding import (
    EmbeddingProvider,
    UnsupportedEmbeddingModel,
    UnsupportedOnDeviceEmbeddingError,
)
from pda_providers.llm import LLMProvider, UnsupportedLLMModel
from pda_providers.openai_compatible import OpenAICompatibleLLMProvider
from pda_providers.openai_embedding import OpenAICompatibleEmbeddingProvider
from pda_providers.openai_speech import (
    OpenAICompatibleSTTProvider,
    OpenAICompatibleTTSProvider,
)
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    STTProvider,
    TTSProvider,
)
from pda_providers.typecast_speech import TypeCastTTSProvider


@dataclass(frozen=True, slots=True)
class AdapterContext:
    config: ProviderConnectionConfig
    api_key_supplier: Callable[[], str | None]
    transport: httpx2.AsyncBaseTransport | None = None


class ProviderAdapter(Protocol):
    def create_llm(self, context: AdapterContext) -> LLMProvider: ...

    def create_embedding(
        self, context: AdapterContext, model: str, dimensions: int
    ) -> EmbeddingProvider: ...

    def create_stt(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> STTProvider: ...

    def create_tts(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> TTSProvider: ...


class OpenAICompatibleAdapter:
    def create_llm(self, context: AdapterContext) -> LLMProvider:
        return OpenAICompatibleLLMProvider(
            context.config,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
        )

    def create_embedding(
        self, context: AdapterContext, model: str, dimensions: int
    ) -> EmbeddingProvider:
        return OpenAICompatibleEmbeddingProvider(
            context.config,
            model,
            dimensions,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
        )

    def create_stt(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> STTProvider:
        return OpenAICompatibleSTTProvider(
            context.config,
            model,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
            capabilities=capabilities,
        )

    def create_tts(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> TTSProvider:
        return OpenAICompatibleTTSProvider(
            context.config,
            model,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
            capabilities=capabilities,
        )


class TypecastAdapter:
    def create_llm(self, context: AdapterContext) -> LLMProvider:
        raise UnsupportedLLMModel("TypeCast provides TTS only")

    def create_embedding(
        self, context: AdapterContext, model: str, dimensions: int
    ) -> EmbeddingProvider:
        raise UnsupportedEmbeddingModel("TypeCast provides TTS only")

    def create_stt(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> STTProvider:
        raise SpeechProviderError("not_configured")

    def create_tts(
        self, context: AdapterContext, model: str, capabilities: SpeechCapabilities
    ) -> TTSProvider:
        return TypeCastTTSProvider(
            context.config,
            model,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
            capabilities=capabilities,
        )


class OnDeviceAdapter:
    def create_embedding(
        self, context: AdapterContext, model: str, dimensions: int
    ) -> EmbeddingProvider:
        raise UnsupportedOnDeviceEmbeddingError("On-device embeddings are unavailable")


ADAPTERS: MappingProxyType[str, ProviderAdapter] = MappingProxyType(
    {"openai_compatible": OpenAICompatibleAdapter(), "typecast": TypecastAdapter()}
)


def get_adapter(adapter_type: str) -> ProviderAdapter:
    try:
        return ADAPTERS[adapter_type]
    except KeyError:
        raise ValueError("Unsupported provider adapter") from None
