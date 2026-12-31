"""Code-owned provider adapters. External settings never load arbitrary plugins."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, cast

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
from pda_providers.vision import (
    OpenAICompatibleVisionProvider,
    UnsupportedVisionModel,
    VisionProvider,
)
from pda_request_queue import RequestQueue


@dataclass(frozen=True, slots=True)
class AdapterContext:
    config: ProviderConnectionConfig
    api_key_supplier: Callable[[], str | None]
    transport: httpx2.AsyncBaseTransport | None = None
    request_queue: RequestQueue | None = None


@dataclass(frozen=True, slots=True)
class AdapterTestResult:
    models: list[str] = field(default_factory=list)
    voices: list[str] = field(default_factory=list)
    supports_streaming: bool = False
    supports_remote_cancel: bool = False
    supports_usage_reporting: bool = False


class ProviderAdapter(Protocol):
    supported_capabilities: frozenset[str]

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

    def create_vision(self, context: AdapterContext, model: str) -> VisionProvider: ...

    def speech_capabilities(
        self,
        capability: str,
        *,
        cached_voices: tuple[str, ...] = (),
        voice: str | None = None,
    ) -> SpeechCapabilities: ...

    async def test(
        self,
        context: AdapterContext,
        *,
        capability_models: Mapping[Any, str],
        cached_voices: tuple[str, ...] = (),
    ) -> AdapterTestResult: ...


class OpenAICompatibleAdapter:
    supported_capabilities = frozenset({"llm", "stt", "tts", "embedding", "vision"})

    def create_llm(self, context: AdapterContext) -> LLMProvider:
        return OpenAICompatibleLLMProvider(
            context.config,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
            request_queue=context.request_queue,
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
            request_queue=context.request_queue,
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
            request_queue=context.request_queue,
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
            request_queue=context.request_queue,
        )

    def create_vision(self, context: AdapterContext, model: str) -> VisionProvider:
        return OpenAICompatibleVisionProvider(
            context.config,
            model,
            api_key_supplier=context.api_key_supplier,
            transport=context.transport,
            request_queue=context.request_queue,
        )

    def speech_capabilities(
        self,
        capability: str,
        *,
        cached_voices: tuple[str, ...] = (),
        voice: str | None = None,
    ) -> SpeechCapabilities:
        if capability == "tts":
            return SpeechCapabilities(
                voices=(voice,) if voice else (),
                supports_style=True,
            )
        if capability == "stt":
            return SpeechCapabilities(supports_language=True)
        raise ValueError("Unsupported speech capability")

    async def test(
        self,
        context: AdapterContext,
        *,
        capability_models: Mapping[Any, str],
        cached_voices: tuple[str, ...] = (),
    ) -> AdapterTestResult:
        adapter = self.create_llm(context)
        caps = await adapter.capabilities()
        return AdapterTestResult(
            models=sorted(caps.text_models),
            supports_streaming=caps.supports_streaming,
            supports_remote_cancel=caps.supports_remote_cancel,
            supports_usage_reporting=caps.supports_usage_reporting,
        )


class TypecastAdapter:
    supported_capabilities = frozenset({"tts"})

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
            request_queue=context.request_queue,
        )

    def create_vision(self, context: AdapterContext, model: str) -> VisionProvider:
        del context, model
        raise UnsupportedVisionModel("TypeCast provides TTS only")

    def speech_capabilities(
        self,
        capability: str,
        *,
        cached_voices: tuple[str, ...] = (),
        voice: str | None = None,
    ) -> SpeechCapabilities:
        if capability != "tts":
            raise ValueError("TypeCast supports TTS only")
        return SpeechCapabilities(
            voices=cached_voices,
            supports_language=True,
            supports_style=True,
            supports_timing=False,
            sample_rate=32_000,
            audio_format="pcm_s16le",
        )

    async def test(
        self,
        context: AdapterContext,
        *,
        capability_models: Mapping[Any, str],
        cached_voices: tuple[str, ...] = (),
    ) -> AdapterTestResult:
        capabilities = self.speech_capabilities("tts", cached_voices=cached_voices)
        provider = cast(
            TypeCastTTSProvider,
            self.create_tts(
                context,
                capability_models.get("tts", ""),
                capabilities,
            ),
        )
        voices = await provider.list_voices()
        return AdapterTestResult(
            voices=voices,
            supports_streaming=True,
            supports_remote_cancel=False,
            supports_usage_reporting=False,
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
