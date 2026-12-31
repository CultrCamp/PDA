"""Server-only TypeCast TTS adapter (WAV streaming over HTTPS).

Uses the shared provider connection configuration and HTTP safety helpers; no
OpenAI API semantics or adapter internals are implied.

TypeCast attribution header policy: the User-Agent below is a tool token, not
personal data. If another agent or tool rewrites this integration, it MUST
update ``generated_by`` to its own identifier.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx2

from pda_providers.connection import ProviderConnectionConfig
from pda_providers.http_support import (
    IPResolver,
    SecretSupplier,
    _SSRFSafeTransport,
    error_message,
    log_field,
    read_bounded,
    redact,
    validate_provider_endpoint,
)
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
)
from pda_providers.speech_text import speech_text_diagnostics
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull

logger = logging.getLogger(__name__)

USER_AGENT = (
    "typecast-direct/1 httpx2 typecast-integration/1 "
    "(source=api-docs; generated_by=opencode)"
)

_MAX_HEADER_BYTES = 4096
_MAX_VOICES_BODY_BYTES = 4 * 1024 * 1024
_MAX_VOICES = 1000
_VOICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")

_WAV_CONTENT_TYPES = frozenset(
    {
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/vnd.wave",
        "application/octet-stream",
    }
)
_JSON_CONTENT_TYPES = frozenset({"application/json", "text/json"})

_BASE_PRESETS = frozenset(
    {"normal", "happy", "sad", "angry", "whisper", "toneup", "tonedown"}
)
_MODEL_PRESETS = {"ssfm-v21": frozenset({"normal", "happy", "sad", "angry"})}

# SpeechRequest.language can carry BCP-47 tags (e.g. "ko-KR", "en_US") from
# character speech profiles and STT speech options. The primary language subtag
# is mapped from ISO 639-1 (or ISO 639-3) to ISO 639-3 for TypeCast; unknown
# codes pass through unchanged.
_LANGUAGE_ALIASES = {
    "ko": "kor",
    "kor": "kor",
    "en": "eng",
    "eng": "eng",
    "ja": "jpn",
    "jpn": "jpn",
    "zh": "zho",
    "zho": "zho",
}


def _language_code(language: str) -> str:
    code = language.strip()
    primary = re.split(r"[-_]", code, maxsplit=1)[0].lower()
    return _LANGUAGE_ALIASES.get(primary, code)


def _allowed_presets(model: str) -> frozenset[str]:
    return _MODEL_PRESETS.get(model, _BASE_PRESETS)


def _status_error_code(status_code: int) -> str:
    return {
        400: "invalid_request",
        422: "invalid_request",
        401: "authentication",
        403: "authentication",
        402: "quota_exhausted",
        404: "unsupported_model",
        429: "rate_limit",
    }.get(status_code, "provider_error")


def _is_json_content_type(content_type: str) -> bool:
    return content_type in _JSON_CONTENT_TYPES or content_type.endswith("+json")


class _WavHeaderStripper:
    """Strips a RIFF/WAVE header from a streamed body, returning raw PCM.

    Scans chunks from offset 12 (id(4) + size(4 LE) + payload) instead of
    assuming a fixed 44-byte header. Data may arrive across arbitrary network
    chunk boundaries.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._done = False

    @property
    def done(self) -> bool:
        return self._done

    def feed(self, chunk: bytes) -> bytes:
        if self._done:
            return chunk
        self._buffer.extend(chunk)
        if len(self._buffer) < 12:
            if len(self._buffer) > _MAX_HEADER_BYTES:
                raise SpeechProviderError("invalid_response")
            return b""
        if self._buffer[:4] != b"RIFF" or self._buffer[8:12] != b"WAVE":
            raise SpeechProviderError("invalid_response")
        offset = 12
        while len(self._buffer) - offset >= 8:
            chunk_id = bytes(self._buffer[offset : offset + 4])
            size = int.from_bytes(self._buffer[offset + 4 : offset + 8], "little")
            header_end = offset + 8
            if chunk_id == b"data":
                if header_end > _MAX_HEADER_BYTES:
                    raise SpeechProviderError("invalid_response")
                self._done = True
                data = bytes(self._buffer[header_end:])
                self._buffer.clear()
                return data
            next_offset = header_end + size + (size & 1)
            if next_offset > _MAX_HEADER_BYTES:
                raise SpeechProviderError("invalid_response")
            if len(self._buffer) < next_offset:
                break
            offset = next_offset
        if len(self._buffer) > _MAX_HEADER_BYTES or offset > _MAX_HEADER_BYTES:
            raise SpeechProviderError("invalid_response")
        return b""


def parse_voice_ids(payload: object) -> list[str]:
    """Extract validated, unique, sorted voice IDs from a /v3/voices body."""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        raw = payload.get("voices")
        if raw is None:
            raw = payload.get("data")
        if raw is None:
            raw = payload.get("items")
        items = raw
    else:
        raise SpeechProviderError("invalid_response")
    if not isinstance(items, list):
        raise SpeechProviderError("invalid_response")
    voices: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise SpeechProviderError("invalid_response")
        voice_id = item.get("voice_id")
        if not isinstance(voice_id, str) or not _VOICE_ID_PATTERN.fullmatch(voice_id):
            raise SpeechProviderError("invalid_response")
        voices.add(voice_id)
    if len(voices) > _MAX_VOICES:
        raise SpeechProviderError("invalid_response")
    return sorted(voices)


class TypeCastTTSProvider:
    def __init__(
        self,
        config: ProviderConnectionConfig,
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
            voices=(),
            supports_language=True,
            supports_style=True,
            supports_timing=False,
            sample_rate=32_000,
            audio_format="pcm_s16le",
        )
        self.url = validate_provider_endpoint(
            config.base_url,
            resolve_ips=resolve_ips,
        )

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

    async def capabilities(self) -> SpeechCapabilities:
        return self.options

    def _headers(self, request_id: UUID, key: str | None) -> dict[str, str]:
        headers = {
            "X-Client-Request-Id": str(request_id),
            "User-Agent": USER_AGENT,
        }
        if key:
            headers["X-API-KEY"] = key
        return headers

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        if not request.text.strip() or len(request.text) > 2000:
            raise SpeechProviderError("invalid_request")
        if request.voice is None or request.voice not in self.options.voices:
            raise SpeechProviderError("unsupported_option")
        if request.language is not None and not self.options.supports_language:
            raise SpeechProviderError("unsupported_option")
        style = None
        if request.style is not None:
            style = request.style.strip().lower()
            if not self.options.supports_style or style not in _allowed_presets(
                self.model
            ):
                raise SpeechProviderError("unsupported_option")
        payload: dict[str, object] = {
            "voice_id": request.voice,
            "text": request.text,
            "model": self.model,
            "output": {"audio_format": "wav"},
        }
        if request.language is not None:
            payload["language"] = _language_code(request.language)
        if style is not None:
            payload["prompt"] = {
                "emotion_type": "preset",
                "emotion_preset": style,
            }
        request_context = (
            f"model={log_field(self.model)} voice={log_field(request.voice)} "
            f"sample_rate={self.options.sample_rate} "
            f"{speech_text_diagnostics(request.text)}"
        )
        stripper = _WavHeaderStripper()
        pending = b""
        emitted = False
        async with self._queued_stream(
            "/v1/text-to-speech/stream",
            request.request_id,
            redact_terms=(request.text,),
            request_context=request_context,
            json=payload,
        ) as stream:
            async for raw in stream:
                data = stripper.feed(raw)
                if not data:
                    continue
                pending += data
                aligned = len(pending) - len(pending) % 2
                if aligned:
                    emitted = True
                    yield pending[:aligned]
                    pending = pending[aligned:]
        if not stripper.done:
            raise SpeechProviderError("invalid_response")
        if pending or not emitted:
            raise SpeechProviderError("invalid_audio")

    @asynccontextmanager
    async def _queued_stream(
        self,
        path: str,
        request_id: UUID,
        **kwargs,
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
        redact_terms: tuple[str, ...] = (),
        request_context: str = "",
        json: dict[str, object] | None = None,
    ) -> AsyncGenerator[bytes]:
        transport = self.transport or _SSRFSafeTransport(
            resolve_ips=self.resolver,
        )
        key = self.key_supplier()
        terms = (*redact_terms, key) if key else redact_terms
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
                        "POST",
                        self.url.rstrip("/") + path,
                        headers=self._headers(request_id, key),
                        json=json,
                    ) as response,
                ):
                    if response.status_code != 200:
                        if response.status_code in {400, 422}:
                            message = error_message(await read_bounded(response))
                            logger.warning(
                                "typecast speech provider rejected request: status=%d request_id=%s%s message=%s",
                                response.status_code,
                                request_id,
                                f" {request_context}" if request_context else "",
                                redact(message, terms)
                                if message is not None
                                else "[unavailable]",
                            )
                        raise SpeechProviderError(
                            _status_error_code(response.status_code)
                        )
                    content_type = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if content_type.startswith("text/") or _is_json_content_type(
                        content_type
                    ):
                        message = error_message(await read_bounded(response))
                        if message is not None:
                            logger.warning(
                                "typecast speech provider returned JSON body: request_id=%s%s message=%s",
                                request_id,
                                f" {request_context}" if request_context else "",
                                redact(message, terms),
                            )
                        raise SpeechProviderError("invalid_response")
                    if content_type not in _WAV_CONTENT_TYPES:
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

    async def list_voices(self, *, request_id: UUID | None = None) -> list[str]:
        rid = request_id if request_id is not None else uuid4()
        try:
            return await self._request_queue.submit(lambda: self._list_voices(rid))
        except RequestQueueFull as exc:
            raise SpeechProviderError(exc.code) from exc

    async def _list_voices(self, rid: UUID) -> list[str]:
        url = validate_provider_endpoint(
            self.config.base_url,
            resolve_ips=self.resolver,
        )
        self.url = url
        transport = self.transport or _SSRFSafeTransport(
            resolve_ips=self.resolver,
        )
        key = self.key_supplier()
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
                        "GET",
                        url.rstrip("/") + "/v3/voices",
                        headers=self._headers(rid, key),
                    ) as response,
                ):
                    if response.status_code != 200:
                        raise SpeechProviderError(
                            _status_error_code(response.status_code)
                        )
                    content_type = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if not _is_json_content_type(content_type):
                        raise SpeechProviderError("invalid_response")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > _MAX_VOICES_BODY_BYTES:
                            raise SpeechProviderError("response_too_large")
        except TimeoutError, httpx2.TimeoutException:
            raise SpeechProviderError("timeout") from None
        except httpx2.HTTPError:
            raise SpeechProviderError("transport_error") from None
        try:
            payload = json.loads(body)
        except ValueError, UnicodeDecodeError:
            raise SpeechProviderError("invalid_response") from None
        return parse_voice_ids(payload)
