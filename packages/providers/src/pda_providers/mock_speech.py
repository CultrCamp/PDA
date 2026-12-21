"""Deterministic synthetic speech; no external service or recorded audio."""

import asyncio
import struct
from collections.abc import AsyncGenerator

from pda_providers.speech import (
    AudioSource,
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
)


class MockSTTProvider:
    def __init__(
        self,
        text: str = "synthetic transcript",
        *,
        failure: str | None = None,
        delay_seconds: float = 0,
    ) -> None:
        self.text = text
        self.failure = failure
        self.delay_seconds = delay_seconds

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(supports_language=True)

    async def transcribe(self, source: AudioSource) -> str:
        await asyncio.sleep(self.delay_seconds)
        if self.failure:
            raise SpeechProviderError(self.failure)
        return self.text


class MockTTSProvider:
    def __init__(self, *, failure: str | None = None, delay_seconds: float = 0) -> None:
        self.failure = failure
        self.delay_seconds = delay_seconds

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=("alloy",))

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        await asyncio.sleep(self.delay_seconds)
        if self.failure:
            raise SpeechProviderError(self.failure)
        if (
            (request.voice is not None and request.voice != "alloy")
            or request.language is not None
            or request.style is not None
        ):
            raise SpeechProviderError("unsupported_option")
        if not request.text.strip():
            raise SpeechProviderError("invalid_request")
        yield b"".join(
            struct.pack("<h", 1000 if i % 48 < 24 else -1000) for i in range(2400)
        )
