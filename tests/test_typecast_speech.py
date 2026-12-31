import asyncio
import json
import logging
import struct
from uuid import uuid4

import httpx2
import pytest

from pda_providers.openai_compatible import OpenAICompatibleConfig
from pda_providers.speech import SpeechCapabilities, SpeechProviderError, SpeechRequest
from pda_providers.typecast_speech import (
    USER_AGENT,
    TypeCastTTSProvider,
    parse_voice_ids,
)
from pda_request_queue import QueueConfig, RequestQueue

AUDIO_WAV = {"content-type": "audio/wav"}


def make_wav(pcm: bytes, *, extra_chunks: bytes = b"") -> bytes:
    fmt_payload = struct.pack("<HHIIHH", 1, 1, 32000, 64000, 2, 16)
    chunks = b"fmt " + struct.pack("<I", len(fmt_payload)) + fmt_payload + extra_chunks
    body = b"WAVE" + chunks + b"data" + struct.pack("<I", len(pcm)) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


def make_provider(
    handler=None,
    *,
    model: str = "ssfm-v31",
    capabilities: SpeechCapabilities | None = None,
    key: str | None = "key-123",
    **kwargs,
) -> TypeCastTTSProvider:
    if handler is None:

        def handler(_):
            return httpx2.Response(
                200, content=make_wav(b"\x01\x02"), headers=AUDIO_WAV
            )

    return TypeCastTTSProvider(
        OpenAICompatibleConfig("https://api.typecast.ai"),
        model,
        api_key_supplier=lambda: key,
        transport=httpx2.MockTransport(handler),
        capabilities=capabilities,
        **kwargs,
    )


async def collect(provider, request=None):
    return [
        chunk
        async for chunk in provider.synthesize(
            request or SpeechRequest(uuid4(), "hello", voice="voice-1")
        )
    ]


def voice_caps(**overrides) -> SpeechCapabilities:
    values = {
        "voices": ("voice-1",),
        "supports_language": True,
        "supports_style": True,
        "supports_timing": False,
        "sample_rate": 32_000,
        "audio_format": "pcm_s16le",
    }
    values.update(overrides)
    return SpeechCapabilities(**values)


def test_wav_header_is_stripped_and_raw_pcm_is_streamed():
    pcm = b"\x01\x02\x03\x04\x05\x06"
    provider = make_provider(
        lambda _: httpx2.Response(200, content=make_wav(pcm), headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    assert asyncio.run(collect(provider)) == [pcm]


def test_wav_header_split_across_network_chunks_is_parsed():
    pcm = b"\x01\x02\x03\x04"
    header = make_wav(pcm)

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield header[:20]
            yield header[20:]

    provider = make_provider(
        lambda _: httpx2.Response(200, stream=Stream(), headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    assert asyncio.run(collect(provider)) == [pcm]


def test_wav_non_data_chunks_are_skipped():
    pcm = b"\x07\x08"
    extra = b"LIST" + struct.pack("<I", 4) + b"INFO"
    provider = make_provider(
        lambda _: httpx2.Response(
            200, content=make_wav(pcm, extra_chunks=extra), headers=AUDIO_WAV
        ),
        capabilities=voice_caps(),
    )
    assert asyncio.run(collect(provider)) == [pcm]


def test_missing_riff_wave_magic_is_invalid_response():
    provider = make_provider(
        lambda _: httpx2.Response(
            200, content=b"NOT_A_WAV_FILE" * 4, headers=AUDIO_WAV
        ),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(collect(provider))


def test_missing_data_chunk_within_header_bound_is_invalid_response():
    content = (
        b"RIFF\x00\x00\x00\x00WAVE"
        b"fmt "
        + struct.pack("<I", 16)
        + struct.pack("<HHIIHH", 1, 1, 32000, 64000, 2, 16)
    )
    provider = make_provider(
        lambda _: httpx2.Response(200, content=content, headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(collect(provider))


def test_oversized_header_is_invalid_response():
    content = b"RIFF\x00\x00\x00\x00WAVE" + b"JUNK" + struct.pack("<I", 5000)
    provider = make_provider(
        lambda _: httpx2.Response(200, content=content + b"x" * 64, headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(collect(provider))


@pytest.mark.parametrize("pcm", [b"", b"\x01"])
def test_odd_trailing_or_zero_pcm_is_invalid_audio(pcm):
    provider = make_provider(
        lambda _: httpx2.Response(200, content=make_wav(pcm), headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="invalid_audio"):
        asyncio.run(collect(provider))


def test_audio_limit_is_enforced():
    provider = make_provider(capabilities=voice_caps(), max_audio_bytes=1)
    with pytest.raises(SpeechProviderError, match="response_too_large"):
        asyncio.run(collect(provider))


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "authentication"),
        (403, "authentication"),
        (402, "quota_exhausted"),
        (404, "unsupported_model"),
        (429, "rate_limit"),
        (400, "invalid_request"),
        (422, "invalid_request"),
        (500, "provider_error"),
    ],
)
def test_http_failure_is_explicit(status, code):
    provider = make_provider(
        lambda _: httpx2.Response(status, json={"error": {"message": "failed"}}),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match=code):
        asyncio.run(collect(provider))


def test_read_timeout_is_explicit():
    def handler(_):
        raise httpx2.ReadTimeout("timeout")

    provider = make_provider(handler, capabilities=voice_caps())
    with pytest.raises(SpeechProviderError, match="timeout"):
        asyncio.run(collect(provider))


def test_partial_stream_failure_preserves_received_chunks():
    class FailingStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield make_wav(b"\x01\x02")
            raise httpx2.ReadError("lost connection")

    provider = make_provider(
        lambda _: httpx2.Response(200, stream=FailingStream(), headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )
    received = []

    async def run():
        async for chunk in provider.synthesize(
            SpeechRequest(uuid4(), "hello", voice="voice-1")
        ):
            received.append(chunk)

    with pytest.raises(SpeechProviderError, match="transport_error"):
        asyncio.run(run())
    assert received == [b"\x01\x02"]


def test_json_body_with_200_is_invalid_response():
    provider = make_provider(
        lambda _: httpx2.Response(
            200, json={"error": {"message": "synthetic failure"}}
        ),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(collect(provider))


def test_non_wav_content_type_is_unsupported_format():
    provider = make_provider(
        lambda _: httpx2.Response(
            200,
            content=make_wav(b"\x01\x02"),
            headers={"content-type": "audio/mpeg"},
        ),
        capabilities=voice_caps(),
    )
    with pytest.raises(SpeechProviderError, match="unsupported_format"):
        asyncio.run(collect(provider))


def test_wav_content_type_with_parameters_is_accepted():
    provider = make_provider(
        lambda _: httpx2.Response(
            200,
            content=make_wav(b"\x01\x02"),
            headers={"content-type": "audio/wav; rate=32000; channels=1"},
        ),
        capabilities=voice_caps(),
    )
    assert asyncio.run(collect(provider)) == [b"\x01\x02"]


def test_payload_shape_and_language_mapping():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, content=make_wav(b"\x01\x02"), headers=AUDIO_WAV)

    provider = make_provider(handler, capabilities=voice_caps())
    asyncio.run(collect(provider))
    assert seen[0] == {
        "voice_id": "voice-1",
        "text": "hello",
        "model": "ssfm-v31",
        "output": {"audio_format": "wav"},
    }
    assert "prompt" not in seen[0]

    asyncio.run(
        collect(
            provider,
            SpeechRequest(uuid4(), "hello", voice="voice-1", language="ko"),
        )
    )
    assert seen[1]["language"] == "kor"
    asyncio.run(
        collect(
            provider,
            SpeechRequest(uuid4(), "hello", voice="voice-1", language="unknown-x"),
        )
    )
    assert seen[2]["language"] == "unknown-x"


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("ko-KR", "kor"),
        ("en-US", "eng"),
        ("ja-JP", "jpn"),
        ("zh-CN", "zho"),
        ("ko_KR", "kor"),
        ("kor", "kor"),
    ],
)
def test_bcp47_language_tag_is_normalized_to_iso639_3(language, expected):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, content=make_wav(b"\x01\x02"), headers=AUDIO_WAV)

    provider = make_provider(handler, capabilities=voice_caps())
    asyncio.run(
        collect(
            provider,
            SpeechRequest(uuid4(), "hello", voice="voice-1", language=language),
        )
    )
    assert seen[0]["language"] == expected


def test_style_maps_to_preset_prompt():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, content=make_wav(b"\x01\x02"), headers=AUDIO_WAV)

    provider = make_provider(handler, capabilities=voice_caps())
    asyncio.run(
        collect(
            provider,
            SpeechRequest(uuid4(), "hello", voice="voice-1", style=" Happy "),
        )
    )
    assert seen[0]["prompt"] == {
        "emotion_type": "preset",
        "emotion_preset": "happy",
    }
    assert "emotion_intensity" not in seen[0]["prompt"]
    assert "target_lufs" not in seen[0]
    assert "tempo" not in seen[0]


def test_validation_rejects_before_network_call():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(200, content=make_wav(b"\x01\x02"), headers=AUDIO_WAV)

    provider = make_provider(handler, capabilities=voice_caps())
    bad_requests = [
        SpeechRequest(uuid4(), "   ", voice="voice-1"),
        SpeechRequest(uuid4(), "x" * 2001, voice="voice-1"),
        SpeechRequest(uuid4(), "hello"),
        SpeechRequest(uuid4(), "hello", voice="unknown"),
        SpeechRequest(uuid4(), "hello", voice="voice-1", style="unknown"),
    ]
    for request in bad_requests:
        with pytest.raises(SpeechProviderError) as raised:
            asyncio.run(collect(provider, request))
        assert raised.value.code in {"invalid_request", "unsupported_option"}
    assert calls == []

    v21 = make_provider(handler, model="ssfm-v21", capabilities=voice_caps())
    with pytest.raises(SpeechProviderError, match="unsupported_option"):
        asyncio.run(
            collect(
                v21,
                SpeechRequest(uuid4(), "hello", voice="voice-1", style="whisper"),
            )
        )
    assert calls == []
    asyncio.run(
        collect(
            v21,
            SpeechRequest(uuid4(), "hello", voice="voice-1", style="sad"),
        )
    )
    assert len(calls) == 1


def test_closing_synthesis_immediately_closes_http_stream():
    closed = []

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield make_wav(b"\x01\x02")
            yield b"\x03\x04"

        async def aclose(self):
            closed.append(True)

    provider = make_provider(
        lambda _: httpx2.Response(200, stream=Stream(), headers=AUDIO_WAV),
        capabilities=voice_caps(),
    )

    async def run():
        generator = provider.synthesize(
            SpeechRequest(uuid4(), "hello", voice="voice-1")
        )
        assert await anext(generator) == b"\x01\x02"
        await generator.aclose()
        assert closed == [True]

    asyncio.run(run())


@pytest.mark.parametrize("end", ["exhaust", "close", "cancel"])
def test_typecast_synthesis_holds_shared_queue_until_the_stream_closes(end):
    from contextlib import aclosing

    async def run():
        first_chunk = asyncio.Event()
        finish = asyncio.Event()
        calls = []
        pcm = b"\x01\x02\x03\x04"
        wav = make_wav(pcm)

        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield wav[:20]
                yield wav[20:]

            async def aclose(self):
                calls.append("closed")

        def handler(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/v3/voices"):
                return httpx2.Response(200, json={"voices": [{"voice_id": "voice-1"}]})
            return httpx2.Response(200, stream=Stream(), headers=AUDIO_WAV)

        queue = RequestQueue(QueueConfig(buffer_size=0))
        provider = make_provider(
            handler, capabilities=voice_caps(), request_queue=queue
        )

        async def consume():
            async with aclosing(
                provider.synthesize(SpeechRequest(uuid4(), "hello", voice="voice-1"))
            ) as chunks:
                assert await anext(chunks) == pcm
                first_chunk.set()
                await finish.wait()
                if end == "exhaust":
                    assert [chunk async for chunk in chunks] == []

        speech = asyncio.create_task(consume())
        await asyncio.wait_for(first_chunk.wait(), timeout=1)
        with pytest.raises(SpeechProviderError, match="REQUEST_QUEUE_FULL"):
            await asyncio.wait_for(
                collect(
                    provider,
                    SpeechRequest(uuid4(), "next", voice="voice-1"),
                ),
                timeout=1,
            )
        with pytest.raises(SpeechProviderError, match="REQUEST_QUEUE_FULL"):
            await asyncio.wait_for(provider.list_voices(), timeout=1)
        assert calls == ["/v1/text-to-speech/stream"]

        if end == "cancel":
            speech.cancel()
            with pytest.raises(asyncio.CancelledError):
                await speech
        else:
            finish.set()
            await asyncio.wait_for(speech, timeout=1)

        assert await asyncio.wait_for(provider.list_voices(), timeout=1) == ["voice-1"]
        assert calls[-1] == "/v3/voices"

    asyncio.run(run())


def test_typecast_list_voices_rejects_when_queue_is_full():
    async def run():
        calls = []
        started = asyncio.Event()
        finish = asyncio.Event()

        def handler(request):
            calls.append(request.url.path)
            return httpx2.Response(200, json={"voices": [{"voice_id": "voice-1"}]})

        queue = RequestQueue(QueueConfig(concurrency=1, buffer_size=0))
        provider = make_provider(handler, request_queue=queue)

        async def hold():
            started.set()
            await finish.wait()

        task = asyncio.create_task(queue.submit(hold))
        await asyncio.wait_for(started.wait(), timeout=1)
        with pytest.raises(SpeechProviderError, match="REQUEST_QUEUE_FULL"):
            await asyncio.wait_for(provider.list_voices(), timeout=1)
        assert calls == []
        finish.set()
        await task
        assert await provider.list_voices() == ["voice-1"]
        assert calls == ["/v3/voices"]

    asyncio.run(run())


def test_backend_400_logs_redacted_error_message(caplog):
    secret = "typecast-secret-key"
    user_text = "private user sentence"

    def handler(_):
        return httpx2.Response(
            400,
            json={
                "error": {
                    "message": f"rejected {user_text} with {secret} Bearer abcdef"
                }
            },
        )

    provider = make_provider(handler, capabilities=voice_caps(), key=secret)
    with (
        caplog.at_level(logging.WARNING, logger="pda_providers.typecast_speech"),
        pytest.raises(SpeechProviderError, match="invalid_request"),
    ):
        asyncio.run(
            collect(
                provider,
                SpeechRequest(uuid4(), user_text, voice="voice-1"),
            )
        )
    logged = caplog.text
    assert "rejected" in logged
    assert user_text not in logged
    assert secret not in logged
    assert "Bearer abcdef" not in logged
    assert "[redacted]" in logged


def test_backend_400_logs_request_diagnostics_without_user_text(caplog):
    user_text = "잘 자요. 좋은 꿈 꾸세요. 🌙"

    def handler(_):
        return httpx2.Response(
            400,
            json={"error": {"message": "Please ensure input text is valid"}},
        )

    provider = make_provider(handler, capabilities=voice_caps())
    with (
        caplog.at_level(logging.WARNING, logger="pda_providers.typecast_speech"),
        pytest.raises(SpeechProviderError, match="invalid_request"),
    ):
        asyncio.run(
            collect(
                provider,
                SpeechRequest(uuid4(), user_text, voice="voice-1"),
            )
        )
    logged = caplog.text
    assert "model=ssfm-v31" in logged
    assert "voice=voice-1" in logged
    assert "sample_rate=32000" in logged
    assert f"text_len={len(user_text)}" in logged
    assert "non_speech=[U+1F319]" in logged
    assert user_text not in logged
    assert "잘 자요" not in logged
    assert "좋은 꿈" not in logged


def test_default_capabilities_declaration():
    caps = asyncio.run(make_provider().capabilities())
    assert caps.voices == ()
    assert caps.supports_language is True
    assert caps.supports_style is True
    assert caps.supports_timing is False
    assert caps.sample_rate == 32000
    assert caps.audio_format == "pcm_s16le"


def test_list_voices_sends_expected_headers_and_parses_ids():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(
            200,
            json={
                "voices": [
                    {"voice_id": "voice-b", "voice_name": "Bravo"},
                    {"voice_id": "voice-a"},
                    {"voice_id": "voice-a"},
                    {"voice_id": "voice.c_1-2"},
                ]
            },
        )

    provider = make_provider(handler, key="key-123")
    voices = asyncio.run(provider.list_voices())
    assert voices == ["voice-a", "voice-b", "voice.c_1-2"]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/v3/voices"
    assert seen[0].headers["X-API-KEY"] == "key-123"
    assert seen[0].headers["User-Agent"] == USER_AGENT
    assert seen[0].headers["X-Client-Request-Id"]


@pytest.mark.parametrize(
    "payload",
    [
        {"voices": [{"voice_id": "bad voice"}]},
        {"voices": [{"voice_name": "missing id"}]},
        {"voices": [{"voice_id": "a" * 201}]},
        {"voices": ["not-a-dict"]},
        {"voices": "not-a-list"},
        {},
    ],
)
def test_list_voices_rejects_invalid_payload_shape(payload):
    provider = make_provider(
        lambda _: httpx2.Response(200, json=payload), key="key-123"
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(provider.list_voices())


def test_parse_voice_ids_accepts_top_level_list_and_dedupes():
    payload = [{"voice_id": "b"}, {"voice_id": "a"}, {"voice_id": "b"}]
    assert parse_voice_ids(payload) == ["a", "b"]


def test_list_voices_rejects_more_than_limit():
    payload = {"voices": [{"voice_id": f"v{i}"} for i in range(1001)]}
    provider = make_provider(
        lambda _: httpx2.Response(200, json=payload), key="key-123"
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(provider.list_voices())


def test_list_voices_non_json_content_type_is_invalid_response():
    provider = make_provider(
        lambda _: httpx2.Response(
            200, content=b'{"voices": []}', headers={"content-type": "text/plain"}
        ),
        key="key-123",
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(provider.list_voices())


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "authentication"),
        (422, "invalid_request"),
        (500, "provider_error"),
    ],
)
def test_list_voices_http_failure_is_explicit(status, code):
    provider = make_provider(
        lambda _: httpx2.Response(status, json={"error": {"message": "failed"}}),
        key="key-123",
    )
    with pytest.raises(SpeechProviderError, match=code):
        asyncio.run(provider.list_voices())


def test_metadata_endpoint_is_rejected():
    from pda_providers.llm import LLMEndpointBlocked

    with pytest.raises(LLMEndpointBlocked):
        TypeCastTTSProvider(
            OpenAICompatibleConfig("http://169.254.169.254/v1"),
            "ssfm-v31",
            api_key_supplier=lambda: None,
        )
