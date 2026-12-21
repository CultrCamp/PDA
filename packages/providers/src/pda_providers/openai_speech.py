"""Bounded server-only OpenAI compatible speech adapters."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

import httpx2

from pda_providers.openai_compatible import (
    IPResolver,
    OpenAICompatibleConfig,
    SecretSupplier,
    _SSRFSafeTransport,
    validate_provider_endpoint,
)
from pda_providers.speech import (
    AudioSource,
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
)


class _SpeechHTTP:
    def __init__(
        self,
        config: OpenAICompatibleConfig,
        model: str,
        *,
        api_key_supplier: SecretSupplier,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve_ips: IPResolver | None = None,
        capabilities: SpeechCapabilities | None = None,
        max_audio_bytes: int = 24_000_000,
    ) -> None:
        if not model.strip() or max_audio_bytes <= 0:
            raise ValueError("model and positive audio bound required")
        self.config = config
        self.model = model
        self.key_supplier = api_key_supplier
        self.transport = transport
        self.resolver = resolve_ips
        self.limit = max_audio_bytes
        self.options = capabilities or SpeechCapabilities(
            voices=("alloy",),
            supports_language=isinstance(self, OpenAICompatibleSTTProvider),
        )
        self.url = validate_provider_endpoint(
            config.base_url,
            allowed_local_hosts=config.allowed_local_hosts,
            resolve_ips=resolve_ips,
        )

    async def _post(self, path: str, request_id, **kwargs) -> bytes:
        return b"".join(
            [chunk async for chunk in self._stream(path, request_id, **kwargs)]
        )

    async def capabilities(self) -> SpeechCapabilities:
        return self.options

    async def _stream(self, path: str, request_id, **kwargs) -> AsyncGenerator[bytes]:
        transport = self.transport or _SSRFSafeTransport(
            allowed_local_hosts=self.config.allowed_local_hosts,
            resolve_ips=self.resolver,
        )
        headers = {"X-Client-Request-Id": str(request_id)}
        key = self.key_supplier()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                async with (
                    httpx2.AsyncClient(
                        transport=transport,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=httpx2.Timeout(
                            self.config.timeout_seconds,
                            connect=self.config.connect_timeout_seconds,
                        ),
                    ) as client,
                    client.stream(
                        "POST", self.url.rstrip("/") + path, headers=headers, **kwargs
                    ) as response,
                ):
                    if response.status_code != 200:
                        code = {
                            401: "authentication",
                            403: "authentication",
                            404: "unsupported_model",
                            429: "rate_limit",
                            400: "invalid_request",
                        }.get(response.status_code, "provider_error")
                        raise SpeechProviderError(code)
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > self.limit:
                            raise SpeechProviderError("response_too_large")
                        yield chunk
        except TimeoutError, httpx2.TimeoutException:
            raise SpeechProviderError("timeout") from None
        except httpx2.HTTPError:
            raise SpeechProviderError("transport_error") from None


class OpenAICompatibleSTTProvider(_SpeechHTTP):
    async def transcribe(self, source: AudioSource) -> str:
        import json

        if (
            not source.audio
            or len(source.audio) > self.limit
            or source.audio[:4] != b"RIFF"
            or source.audio[8:12] != b"WAVE"
        ):
            raise SpeechProviderError("invalid_audio")
        data = {"model": self.model, "response_format": "json"}
        if source.language:
            if not self.options.supports_language:
                raise SpeechProviderError("unsupported_option")
            data["language"] = source.language
        body = await self._post(
            "/audio/transcriptions",
            source.request_id,
            data=data,
            files={"file": ("audio.wav", source.audio, "audio/wav")},
        )
        try:
            text = json.loads(body)["text"]
            if not isinstance(text, str):
                raise TypeError
            return text
        except ValueError, KeyError, TypeError:
            raise SpeechProviderError("invalid_response") from None


class OpenAICompatibleTTSProvider(_SpeechHTTP):
    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        if not request.text.strip() or len(request.text) > 4096:
            raise SpeechProviderError("invalid_request")
        if (
            request.voice not in self.options.voices
            or request.language is not None
            or (request.style is not None and not self.options.supports_style)
        ):
            raise SpeechProviderError("unsupported_option")
        payload = {
            "model": self.model,
            "input": request.text,
            "voice": request.voice,
            "response_format": "pcm",
        }
        if request.style is not None:
            payload["instructions"] = request.style
        pending = b""
        emitted = False
        async with aclosing(
            self._stream("/audio/speech", request.request_id, json=payload)
        ) as stream:
            async for chunk in stream:
                pending += chunk
                aligned = len(pending) - len(pending) % 2
                if aligned:
                    emitted = True
                    yield pending[:aligned]
                    pending = pending[aligned:]
        if pending or not emitted:
            raise SpeechProviderError("invalid_audio")
