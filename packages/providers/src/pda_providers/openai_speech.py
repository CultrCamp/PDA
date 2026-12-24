"""Bounded server-only OpenAI compatible speech adapters."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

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
from pda_providers.speech_text import speech_text_diagnostics
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull

logger = logging.getLogger(__name__)

_ERROR_BODY_LIMIT = 4096
_PCM_CONTENT_TYPES = frozenset(
    {
        "audio/pcm",
        "audio/l16",
        "audio/x-l16",
        "audio/x-pcm",
        "audio/raw",
        "application/octet-stream",
        "binary/octet-stream",
    }
)
_REDACTIONS = (
    (re.compile(r"(?i)(bearer\s+)\S+"), r"\1[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]+"), "[redacted]"),
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "[redacted]"),
)


def _redact(text: str, terms: tuple[str, ...] = ()) -> str:
    for term in terms:
        if len(term) >= 2:
            text = text.replace(term, "[redacted]")
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text[:300]


def _error_message(body: bytes) -> str | None:
    try:
        parsed = json.loads(body)
    except ValueError, UnicodeDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    error = parsed.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    message = parsed.get("message")
    return message if isinstance(message, str) else None


async def _read_bounded(response: httpx2.Response) -> bytes:
    data = bytearray()
    async for chunk in response.aiter_bytes():
        remaining = _ERROR_BODY_LIMIT - len(data)
        if remaining <= 0:
            break
        data.extend(chunk[:remaining])
    return bytes(data)


def _is_pcm_content_type(content_type: str) -> bool:
    if not content_type or content_type in _PCM_CONTENT_TYPES:
        return True
    return content_type.startswith("audio/") and (
        "pcm" in content_type or "l16" in content_type
    )


def _log_field(value: str) -> str:
    return "".join(char if char.isprintable() else "?" for char in value)[:64]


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
        request_queue: RequestQueue | None = None,
    ) -> None:
        if not model.strip() or max_audio_bytes <= 0:
            raise ValueError("model and positive audio bound required")
        self.config = config
        self._request_queue = request_queue or RequestQueue(config.queue)
        self.model = model
        self.key_supplier = api_key_supplier
        self.transport = transport
        self.resolver = resolve_ips
        self.limit = max_audio_bytes
        self.options = capabilities or SpeechCapabilities(
            supports_language=isinstance(self, OpenAICompatibleSTTProvider),
        )
        self.url = validate_provider_endpoint(
            config.base_url,
            resolve_ips=resolve_ips,
        )

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

    async def _post(self, path: str, request_id: UUID, **kwargs) -> bytes:
        async with self._queued_stream(path, request_id, **kwargs) as stream:
            return b"".join([chunk async for chunk in stream])

    async def capabilities(self) -> SpeechCapabilities:
        return self.options

    @asynccontextmanager
    async def _queued_stream(
        self, path: str, request_id: UUID, **kwargs
    ) -> AsyncGenerator[AsyncGenerator[bytes]]:
        try:
            async with self._request_queue.stream(
                lambda: self._stream(path, request_id, **kwargs)
            ) as stream:
                yield stream
        except RequestQueueFull as exc:
            raise SpeechProviderError(exc.code) from exc

    async def _stream(
        self,
        path: str,
        request_id: UUID,
        *,
        audio: bool = False,
        redact_terms: tuple[str, ...] = (),
        request_context: str = "",
        **kwargs,
    ) -> AsyncGenerator[bytes]:
        transport = self.transport or _SSRFSafeTransport(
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
                        if response.status_code == 400:
                            message = _error_message(await _read_bounded(response))
                            logger.warning(
                                "speech provider rejected request: status=400 request_id=%s%s message=%s",
                                request_id,
                                f" {request_context}" if request_context else "",
                                _redact(message, redact_terms)
                                if message is not None
                                else "[unavailable]",
                            )
                        code = {
                            401: "authentication",
                            403: "authentication",
                            404: "unsupported_model",
                            429: "rate_limit",
                            400: "invalid_request",
                        }.get(response.status_code, "provider_error")
                        raise SpeechProviderError(code)
                    if audio:
                        content_type = (
                            response.headers.get("content-type", "")
                            .split(";", 1)[0]
                            .strip()
                            .lower()
                        )
                        if (
                            content_type.startswith("text/")
                            or content_type.endswith("+json")
                            or content_type in {"application/json", "text/json"}
                        ):
                            message = _error_message(await _read_bounded(response))
                            if message is not None:
                                logger.warning(
                                    "speech provider returned JSON body: request_id=%s%s message=%s",
                                    request_id,
                                    f" {request_context}" if request_context else "",
                                    _redact(message, redact_terms),
                                )
                            raise SpeechProviderError("invalid_response")
                        if not _is_pcm_content_type(content_type):
                            raise SpeechProviderError("unsupported_format")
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
            (request.voice is not None and request.voice not in self.options.voices)
            or request.language is not None
            or (request.style is not None and not self.options.supports_style)
        ):
            raise SpeechProviderError("unsupported_option")
        payload: dict[str, str] = {
            "model": self.model,
            "input": request.text,
            "response_format": "pcm",
        }
        if request.voice is not None:
            payload["voice"] = request.voice
        if request.style is not None:
            payload["instructions"] = request.style
        voice_log = (
            _log_field(request.voice) if request.voice is not None else "[unset]"
        )
        request_context = (
            f"model={_log_field(self.model)} voice={voice_log} "
            f"response_format=pcm sample_rate={self.options.sample_rate} "
            f"{speech_text_diagnostics(request.text)}"
        )
        pending = b""
        emitted = False
        async with self._queued_stream(
            "/audio/speech",
            request.request_id,
            audio=True,
            redact_terms=(request.text,),
            request_context=request_context,
            json=payload,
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
