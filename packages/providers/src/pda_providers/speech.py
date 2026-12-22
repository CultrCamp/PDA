"""Independent speech provider contracts (FR-06/09)."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SpeechCapabilities:
    voices: tuple[str, ...] = ()
    supports_language: bool = False
    supports_style: bool = False
    supports_timing: bool = False
    sample_rate: int = 24000
    audio_format: str = "pcm_s16le"


@dataclass(frozen=True, slots=True)
class AudioSource:
    request_id: UUID
    audio: bytes = field(repr=False)
    language: str | None = None


@dataclass(frozen=True, slots=True)
class SpeechRequest:
    request_id: UUID
    text: str = field(repr=False)
    voice: str | None = None
    language: str | None = None
    style: str | None = None


class SpeechProviderError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class STTProvider(Protocol):
    async def capabilities(self) -> SpeechCapabilities: ...
    async def transcribe(self, source: AudioSource) -> str: ...


class TTSProvider(Protocol):
    async def capabilities(self) -> SpeechCapabilities: ...
    def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]: ...
