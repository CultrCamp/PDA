import asyncio
from uuid import uuid4

from pda_providers.mock_speech import MockTTSProvider
from pda_providers.speech import SpeechRequest


def test_mock_speech_emits_nonzero_pcm():
    async def run():
        return b"".join(
            [
                chunk
                async for chunk in MockTTSProvider().synthesize(
                    SpeechRequest(uuid4(), "hello")
                )
            ]
        )

    audio = asyncio.run(run())
    assert len(audio) == 4800
    assert any(audio)


def test_stt_adapter_transcribes_multipart_response():
    import httpx2

    from pda_providers.openai_compatible import OpenAICompatibleConfig
    from pda_providers.openai_speech import OpenAICompatibleSTTProvider
    from pda_providers.speech import AudioSource

    def handler(request):
        assert request.url.path == "/v1/audio/transcriptions"
        assert b'name="model"' in request.content
        return httpx2.Response(200, json={"text": "hello"})

    provider = OpenAICompatibleSTTProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured-model",
        api_key_supplier=lambda: "test",
        transport=httpx2.MockTransport(handler),
        resolve_ips=lambda _: {"93.184.216.34"},
    )
    assert (
        asyncio.run(provider.transcribe(AudioSource(uuid4(), b"RIFF0000WAVE")))
        == "hello"
    )


def test_tts_streams_aligned_pcm_before_reading_next_network_chunk():
    import httpx2

    from pda_providers.openai_compatible import OpenAICompatibleConfig
    from pda_providers.openai_speech import OpenAICompatibleTTSProvider

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b"\x01\x02\x03"
            assert received
            yield b"\x04"

    received = []
    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, stream=Stream())),
    )

    async def run():
        async for chunk in provider.synthesize(SpeechRequest(uuid4(), "hello")):
            received.append(chunk)

    asyncio.run(run())
    assert received == [b"\x01\x02", b"\x03\x04"]


import httpx2
import pytest

from pda_providers.openai_compatible import OpenAICompatibleConfig
from pda_providers.openai_speech import (
    OpenAICompatibleSTTProvider,
    OpenAICompatibleTTSProvider,
)
from pda_providers.speech import AudioSource, SpeechProviderError
from pda_request_queue import QueueConfig, RequestQueue


def speech_provider(
    cls=OpenAICompatibleTTSProvider, *, status=200, content=b"\x01\x02", **kwargs
):
    return cls(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(status, content=content)
        ),
        **kwargs,
    )


async def collect(provider, request=None):
    return [
        chunk
        async for chunk in provider.synthesize(
            request or SpeechRequest(uuid4(), "hello")
        )
    ]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "authentication"),
        (403, "authentication"),
        (404, "unsupported_model"),
        (429, "rate_limit"),
        (400, "invalid_request"),
    ],
)
def test_http_failure_is_explicit(status, code):
    with pytest.raises(SpeechProviderError, match=code):
        asyncio.run(collect(speech_provider(status=status)))


@pytest.mark.parametrize("content", [b"", b"\x01"])
def test_invalid_pcm_does_not_complete(content):
    with pytest.raises(SpeechProviderError, match="invalid_audio"):
        asyncio.run(collect(speech_provider(content=content)))


def test_audio_limit_is_enforced():
    with pytest.raises(SpeechProviderError, match="response_too_large"):
        asyncio.run(collect(speech_provider(max_audio_bytes=1)))


def test_malformed_transcription_is_rejected():
    provider = speech_provider(OpenAICompatibleSTTProvider, content=b"not json")
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(provider.transcribe(AudioSource(uuid4(), b"RIFF0000WAVE")))


@pytest.mark.parametrize(
    "option", [{"voice": "unknown"}, {"language": "ko"}, {"style": "happy"}]
)
def test_unsupported_speech_options_are_rejected(option):
    with pytest.raises(SpeechProviderError, match="unsupported_option"):
        asyncio.run(
            collect(speech_provider(), SpeechRequest(uuid4(), "hello", **option))
        )


def test_mock_tts_declares_and_enforces_no_language_support():
    provider = MockTTSProvider()
    caps = asyncio.run(provider.capabilities())
    assert caps.supports_language is False
    with pytest.raises(SpeechProviderError, match="unsupported_option"):
        asyncio.run(collect(provider, SpeechRequest(uuid4(), "hello", language="ko")))


def test_metadata_endpoint_is_rejected():
    from pda_providers.llm import LLMEndpointBlocked

    with pytest.raises(LLMEndpointBlocked):
        OpenAICompatibleTTSProvider(
            OpenAICompatibleConfig("http://169.254.169.254/v1"),
            "configured",
            api_key_supplier=lambda: None,
        )


def test_transport_timeout_is_explicit():
    def handler(_):
        raise httpx2.ReadTimeout("timeout")

    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(SpeechProviderError, match="timeout"):
        asyncio.run(collect(provider))


def test_partial_stream_failure_is_not_success():
    class FailingStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b"\x01\x02"
            raise httpx2.ReadError("lost connection")

    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(200, stream=FailingStream())
        ),
    )
    received = []

    async def run():
        async for chunk in provider.synthesize(SpeechRequest(uuid4(), "hello")):
            received.append(chunk)

    with pytest.raises(SpeechProviderError, match="transport_error"):
        asyncio.run(run())
    assert received == [b"\x01\x02"]


def test_closing_synthesis_immediately_closes_http_stream():
    closed = []

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b"\x01\x02"
            yield b"\x03\x04"

        async def aclose(self):
            closed.append(True)

    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, stream=Stream())),
    )

    async def run():
        generator = provider.synthesize(SpeechRequest(uuid4(), "hello"))
        assert await anext(generator) == b"\x01\x02"
        await generator.aclose()
        assert closed == [True]

    asyncio.run(run())


@pytest.mark.parametrize("end", ["exhaust", "close", "cancel"])
def test_tts_holds_shared_queue_until_the_http_stream_closes(end):
    from contextlib import aclosing

    async def run():
        first_chunk = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b"\x01\x02"
                yield b"\x03\x04"

            async def aclose(self):
                calls.append("closed")

        def respond(request):
            if request.url.path.endswith("/audio/speech"):
                calls.append("speech")
                return httpx2.Response(200, stream=Stream())
            assert request.url.path.endswith("/audio/transcriptions")
            calls.append("transcription")
            return httpx2.Response(200, json={"text": "hello"})

        config = OpenAICompatibleConfig("https://example.com/v1")
        transport = httpx2.MockTransport(respond)
        queue = RequestQueue(QueueConfig(buffer_size=1))
        tts = OpenAICompatibleTTSProvider(
            config,
            "tts",
            api_key_supplier=lambda: None,
            transport=transport,
            request_queue=queue,
        )
        stt = OpenAICompatibleSTTProvider(
            config,
            "stt",
            api_key_supplier=lambda: None,
            transport=transport,
            request_queue=queue,
        )
        audio = AudioSource(uuid4(), b"RIFF0000WAVE")

        async def consume():
            async with aclosing(
                tts.synthesize(SpeechRequest(uuid4(), "hello"))
            ) as chunks:
                assert await anext(chunks) == b"\x01\x02"
                first_chunk.set()
                await finish.wait()
                if end == "exhaust":
                    assert [chunk async for chunk in chunks] == [b"\x03\x04"]

        speech = asyncio.create_task(consume())
        await asyncio.wait_for(first_chunk.wait(), timeout=1)
        transcription = asyncio.create_task(stt.transcribe(audio))
        await asyncio.sleep(0)
        assert calls == ["speech"]

        with pytest.raises(SpeechProviderError, match="REQUEST_QUEUE_FULL"):
            await asyncio.wait_for(collect(tts), timeout=1)
        with pytest.raises(SpeechProviderError, match="REQUEST_QUEUE_FULL"):
            await asyncio.wait_for(stt.transcribe(audio), timeout=1)
        assert calls == ["speech"]

        if end == "cancel":
            speech.cancel()
            with pytest.raises(asyncio.CancelledError):
                await speech
        else:
            finish.set()
            await asyncio.wait_for(speech, timeout=1)

        assert await asyncio.wait_for(transcription, timeout=1) == "hello"
        assert calls == ["speech", "closed", "transcription"]

    asyncio.run(run())


def test_tts_voice_parameter_is_omitted_when_unset_and_sent_when_configured():
    import json

    from pda_providers.speech import SpeechCapabilities

    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(
            200, content=b"\x01\x02", headers={"content-type": "audio/pcm"}
        )

    def provider(**kwargs):
        return OpenAICompatibleTTSProvider(
            OpenAICompatibleConfig("https://example.com/v1"),
            "configured",
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
            **kwargs,
        )

    asyncio.run(collect(provider()))
    assert seen[0]["model"] == "configured"
    assert "voice" not in seen[0]

    configured = provider(
        capabilities=SpeechCapabilities(voices=("custom",), supports_style=True)
    )
    asyncio.run(collect(configured, SpeechRequest(uuid4(), "hello", voice="custom")))
    assert seen[1]["voice"] == "custom"


def test_tts_accepts_pcm_content_type_with_parameters():
    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(
                200,
                content=b"\x01\x02",
                headers={"content-type": "audio/L16;rate=24000;channels=1"},
            )
        ),
    )
    assert asyncio.run(collect(provider)) == [b"\x01\x02"]


@pytest.mark.parametrize("content_type", ["audio/mpeg", "audio/wav", "audio/ogg"])
def test_tts_rejects_non_pcm_content_types(content_type):
    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(
                200,
                content=b"\x01\x02",
                headers={"content-type": content_type},
            )
        ),
    )
    with pytest.raises(SpeechProviderError, match="unsupported_format"):
        asyncio.run(collect(provider))


def test_tts_rejects_json_error_body_returned_with_200():
    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(
                200, json={"error": {"message": "synthetic failure"}}
            )
        ),
    )
    with pytest.raises(SpeechProviderError, match="invalid_response"):
        asyncio.run(collect(provider))


def test_backend_400_logs_redacted_error_message(caplog):
    import logging

    secret = "sk-supersecret1234567890"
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

    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "configured",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(handler),
    )
    with (
        caplog.at_level(logging.WARNING, logger="pda_providers.openai_speech"),
        pytest.raises(SpeechProviderError, match="invalid_request"),
    ):
        asyncio.run(collect(provider, SpeechRequest(uuid4(), user_text)))
    logged = caplog.text
    assert "rejected" in logged
    assert user_text not in logged
    assert secret not in logged
    assert "Bearer abcdef" not in logged
    assert "[redacted]" in logged


def test_backend_400_logs_request_diagnostics_without_user_text(caplog):
    import logging

    from pda_providers.speech import SpeechCapabilities

    user_text = "잘 자요. 좋은 꿈 꾸세요. 🌙"

    def handler(_):
        return httpx2.Response(
            400,
            json={"error": {"message": "Please ensure input text is valid"}},
        )

    provider = OpenAICompatibleTTSProvider(
        OpenAICompatibleConfig("https://example.com/v1"),
        "cosyvoice-v3",
        api_key_supplier=lambda: None,
        transport=httpx2.MockTransport(handler),
        capabilities=SpeechCapabilities(voices=("xunanchuan_v3.1",)),
    )
    with (
        caplog.at_level(logging.WARNING, logger="pda_providers.openai_speech"),
        pytest.raises(SpeechProviderError, match="invalid_request"),
    ):
        asyncio.run(
            collect(
                provider,
                SpeechRequest(
                    uuid4(),
                    user_text,
                    voice="xunanchuan_v3.1",
                ),
            )
        )
    logged = caplog.text
    assert "model=cosyvoice-v3" in logged
    assert "voice=xunanchuan_v3.1" in logged
    assert "response_format=pcm" in logged
    assert "sample_rate=24000" in logged
    assert f"text_len={len(user_text)}" in logged
    assert "non_speech=[U+1F319]" in logged
    assert user_text not in logged
    assert "잘 자요" not in logged
    assert "좋은 꿈" not in logged
