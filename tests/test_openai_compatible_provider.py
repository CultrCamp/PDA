import asyncio
import json
from contextlib import aclosing
from typing import Literal
from uuid import uuid4

import httpx2
import pytest

from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMMessage,
    LLMNamedToolChoice,
    LLMProvider,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestActive,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCall,
    LLMToolCallDelta,
    LLMToolDefinition,
    LLMUsage,
    UnsupportedLLMModel,
)
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
    validate_provider_endpoint,
)


def make_request(model: str = "dynamic-model-alpha") -> LLMRequest:
    return LLMRequest(
        uuid4(),
        model,
        (
            LLMMessage("system", "Stay concise."),
            LLMMessage("user", "Hello from synthetic test"),
        ),
    )


def _sse_stream(*chunks: str) -> bytes:
    return "".join(f"data: {chunk}\n\n" for chunk in chunks).encode("utf-8")


def test_llm_stream_and_model_discovery_share_the_request_queue() -> None:
    from pda_request_queue import QueueConfig, RequestQueueFull

    class ResponseStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_stream('{"choices":[{"delta":{"content":"first"}}]}')
            yield _sse_stream("[DONE]")

        async def aclose(self) -> None:
            calls.append("closed")

    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        if request.method == "POST":
            return httpx2.Response(200, stream=ResponseStream())
        return httpx2.Response(200, json={"data": [{"id": "model"}]})

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(
                "https://llm.example.test/v1", queue=QueueConfig(buffer_size=1)
            ),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        async with aclosing(provider.stream(make_request())) as stream:
            assert isinstance(await anext(stream), LLMTextDelta)
            models = asyncio.create_task(provider.capabilities())
            await asyncio.sleep(0)
            assert calls == ["POST"]
            with pytest.raises(RequestQueueFull) as rejected:
                async with asyncio.timeout(1):
                    await provider.capabilities()
            assert rejected.value.code == "REQUEST_QUEUE_FULL"
            assert isinstance(await anext(stream), LLMCompleted)
            assert calls == ["POST", "closed"]
        assert (await asyncio.wait_for(models, timeout=1)).text_models == {"model"}
        assert calls == ["POST", "closed", "GET"]

    asyncio.run(run())


def test_duplicate_stream_is_rejected_while_first_attempt_is_queued() -> None:
    async def run() -> None:
        discovering = asyncio.Event()
        release_discovery = asyncio.Event()
        calls: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request.method)
            if request.method == "GET":
                discovering.set()
                await release_discovery.wait()
                return httpx2.Response(200, json={"data": [{"id": "model"}]})
            return httpx2.Response(200, content=_sse_stream("[DONE]"))

        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig("https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        request = make_request()

        async def consume() -> list[LLMEvent]:
            return [event async for event in provider.stream(request)]

        handle = asyncio.create_task(provider.capabilities())
        await asyncio.wait_for(discovering.wait(), timeout=1)
        queued = asyncio.create_task(consume())
        await asyncio.sleep(0)

        with pytest.raises(LLMRequestActive):
            async with asyncio.timeout(1):
                await consume()
        release_discovery.set()
        await asyncio.wait_for(asyncio.gather(handle, queued), timeout=1)
        assert calls == ["GET", "POST"]

    asyncio.run(run())


def test_capabilities_discovers_active_models_from_endpoint() -> None:
    seen_headers: dict[str, str] = {}
    seen_urls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        seen_urls.append(str(request.url))
        seen_headers.update(dict(request.headers))
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "gpt-compat-a", "object": "model"},
                    {"id": "gpt-compat-b", "object": "model"},
                    {"id": "  ", "object": "model"},
                ],
            },
        )

    async def run() -> None:
        secret = "sk-synthetic-never-expose-999"
        provider: LLMProvider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1/"),
            api_key_supplier=lambda: secret,
            transport=httpx2.MockTransport(handler),
        )
        assert secret not in repr(provider)
        caps = await provider.capabilities()
        assert caps.text_models == frozenset({"gpt-compat-a", "gpt-compat-b"})
        assert caps.supports_streaming is True
        assert caps.supports_remote_cancel is False
        assert seen_urls == ["https://llm.example.test/v1/models"]
        assert seen_headers.get("authorization") == f"Bearer {secret}"

    asyncio.run(run())


def test_stream_parses_sse_deltas_usage_and_done() -> None:
    captured_body: dict[str, object] = {}
    captured_headers: dict[str, str] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://llm.example.test/v1/chat/completions"
        captured_body.update(json.loads(request.content))
        captured_headers.update(dict(request.headers))
        payload = _sse_stream(
            json.dumps(
                {
                    "id": "chatcmpl-123",
                    "choices": [
                        {"index": 0, "delta": {"role": "assistant", "content": "안녕"}}
                    ],
                }
            ),
            json.dumps(
                {
                    "id": "chatcmpl-123",
                    "choices": [{"index": 0, "delta": {"content": "하세요"}}],
                }
            ),
            json.dumps(
                {
                    "id": "chatcmpl-123",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 12,
                        "completion_tokens": 5,
                        "total_tokens": 17,
                    },
                }
            ),
            "[DONE]",
        )
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=payload,
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: "sk-synthetic-test",
            transport=httpx2.MockTransport(handler),
        )
        req = make_request("custom-model-1")
        events = [event async for event in provider.stream(req)]
        assert events == [
            LLMTextDelta(req.request_id, "안녕"),
            LLMTextDelta(req.request_id, "하세요"),
            LLMCompleted(
                req.request_id,
                usage=LLMUsage(
                    prompt_tokens=12,
                    completion_tokens=5,
                    total_tokens=17,
                    measured=True,
                ),
                remote_id="chatcmpl-123",
                finish_reason="stop",
            ),
        ]
        assert captured_body["model"] == "custom-model-1"
        assert captured_body["stream"] is True
        assert captured_body["stream_options"] == {"include_usage": True}
        assert captured_headers.get("x-client-request-id") == str(req.request_id)

    asyncio.run(run())


def test_stream_without_done_marker_raises_and_never_completes() -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        payload = _sse_stream(
            json.dumps(
                {
                    "id": "chatcmpl-partial",
                    "choices": [{"index": 0, "delta": {"content": "partial"}}],
                }
            )
        )
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=payload
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: "sk-synthetic-test",
            transport=httpx2.MockTransport(handler),
        )
        req = make_request()
        events = []
        with pytest.raises(LLMProviderError):
            async for event in provider.stream(req):
                events.append(event)
        assert events == [LLMTextDelta(req.request_id, "partial")]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (404, {"error": {"code": "model_not_found"}}, UnsupportedLLMModel),
        (400, {"error": {"code": "model_not_found"}}, UnsupportedLLMModel),
        (429, {"error": {"message": "rate limit"}}, LLMRateLimited),
        (
            401,
            {"error": {"message": "invalid key sk-leak-check"}},
            LLMAuthenticationError,
        ),
        (403, {"error": {"message": "forbidden"}}, LLMAuthenticationError),
        (408, {"error": {"message": "timeout"}}, LLMTimeout),
        (504, {"error": {"message": "gateway timeout"}}, LLMTimeout),
        (302, {}, LLMProviderError),
        (500, {"error": {"message": "internal"}}, LLMProviderError),
    ],
)
def test_http_error_classification_and_secret_redaction(
    status: int, body: dict[str, object], expected: type[LLMProviderError]
) -> None:
    secret = "sk-leak-check"

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        headers = (
            {"location": "https://evil.example.test/steal"} if status == 302 else {}
        )
        return httpx2.Response(status, json=body, headers=headers)

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: secret,
            transport=httpx2.MockTransport(handler),
        )
        req = make_request()
        with pytest.raises(expected) as exc_info:
            async for _ in provider.stream(req):
                pass
        assert secret not in str(exc_info.value)

    asyncio.run(run())


def test_rate_limit_preserves_retry_after_header() -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429,
            json={"error": {"message": "rate limit"}},
            headers={"Retry-After": "3"},
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: "sk-synthetic-test",
            transport=httpx2.MockTransport(handler),
        )
        with pytest.raises(LLMRateLimited) as exc_info:
            async for _ in provider.stream(make_request()):
                pass
        assert exc_info.value.retry_after == 3.0

    asyncio.run(run())


def test_transport_timeout_maps_to_llm_timeout() -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: "sk-test",
            transport=httpx2.MockTransport(handler),
        )
        with pytest.raises(LLMTimeout):
            async for _ in provider.stream(make_request()):
                pass

    asyncio.run(run())


def test_cancel_returns_unconfirmed_and_stops_local_stream() -> None:
    gate = asyncio.Event()

    class HangingStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_stream(
                json.dumps(
                    {
                        "id": "chatcmpl-hang",
                        "choices": [{"index": 0, "delta": {"content": "first"}}],
                    }
                )
            )
            await gate.wait()

        async def aclose(self) -> None:
            gate.set()

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=HangingStream(),
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: "sk-test",
            transport=httpx2.MockTransport(handler),
        )
        req = make_request()
        async with aclosing(provider.stream(req)) as stream:
            first = await anext(stream)
            assert first == LLMTextDelta(req.request_id, "first")
            with pytest.raises(LLMRequestActive):
                await anext(provider.stream(req))
            # OpenAI chat completions has no remote cancel confirmation API.
            assert await provider.cancel(req.request_id) is CancelResult.UNCONFIRMED
            with pytest.raises(LLMProviderError):
                await anext(stream)

    asyncio.run(asyncio.wait_for(run(), timeout=3))


@pytest.mark.parametrize(
    ("url", "should_pass"),
    [
        ("https://api.example.test/v1", True),
        ("https://api.example.test:8443/openai/v1/", True),
        ("http://api.example.test/v1", True),
        ("https://user:pass@api.example.test/v1", False),
        ("https://api.example.test/v1?foo=bar", False),
        ("https://api.example.test/v1#frag", False),
        ("https://127.0.0.1:11434/v1", True),
        ("http://127.0.0.1:11434/v1", True),
        ("http://localhost:11434/v1", True),
        ("https://10.0.0.5/v1", True),
        ("http://ollama.lan:11434/v1", True),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://169.254.169.254/v1", False),
        ("http://metadata.google.internal/v1", False),
        ("ftp://api.example.test/v1", False),
    ],
)
def test_endpoint_ssrf_validation(url: str, should_pass: bool) -> None:
    if should_pass:
        normalized = validate_provider_endpoint(url)
        assert not normalized.endswith("/")
    else:
        with pytest.raises(LLMEndpointBlocked):
            validate_provider_endpoint(url)


def test_dns_resolution_to_private_ip_is_allowed_but_metadata_ip_is_blocked() -> None:
    def private_resolver(_host: str) -> set[str]:
        return {"10.0.0.42"}

    assert (
        validate_provider_endpoint(
            "https://ollama.lan/v1",
            resolve_ips=private_resolver,
        )
        == "https://ollama.lan/v1"
    )

    def metadata_resolver(_host: str) -> set[str]:
        return {"169.254.169.254"}

    with pytest.raises(LLMEndpointBlocked):
        validate_provider_endpoint(
            "https://rebind.example.test/v1",
            resolve_ips=metadata_resolver,
        )


def test_ssrf_network_backend_pins_validated_ip_and_blocks_rebind() -> None:
    import httpcore2

    from pda_providers.openai_compatible import SSRFSafeNetworkBackend

    connected: list[tuple[str, int]] = []

    class _FakeBackend(httpcore2.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            connected.append((host, port))
            return httpcore2.AsyncMockStream([])

        async def sleep(self, seconds: float) -> None:
            pass

    async def run() -> None:
        ok_backend = SSRFSafeNetworkBackend(
            inner=_FakeBackend(),
            resolve_ips=lambda _host: {"93.184.216.34"},
        )
        await ok_backend.connect_tcp("api.example.test", 443)
        assert connected == [("93.184.216.34", 443)]

        local_backend = SSRFSafeNetworkBackend(
            inner=_FakeBackend(),
            resolve_ips=lambda _host: {"127.0.0.1"},
        )
        await local_backend.connect_tcp("ollama.lan", 11434)
        assert connected[-1] == ("127.0.0.1", 11434)

        blocked_backend = SSRFSafeNetworkBackend(
            inner=_FakeBackend(),
            resolve_ips=lambda _host: {"169.254.169.254"},
        )
        with pytest.raises(LLMEndpointBlocked):
            await blocked_backend.connect_tcp("rebind.example.test", 443)

    asyncio.run(run())


def test_unresolvable_host_reports_endpoint_unresolved_code() -> None:
    from pda_providers.http_support import resolve_and_validate_host

    def failing_resolver(_host: str) -> set[str]:
        raise OSError("getaddrinfo failed")

    async def run() -> None:
        with pytest.raises(LLMEndpointBlocked) as excinfo:
            await resolve_and_validate_host(
                "api.typecase.ai", 443, resolve_ips=failing_resolver
            )
        assert excinfo.value.code == "endpoint_unresolved"

        with pytest.raises(LLMEndpointBlocked) as excinfo:
            await resolve_and_validate_host(
                "api.typecase.ai", 443, resolve_ips=lambda _host: set()
            )
        assert excinfo.value.code == "endpoint_unresolved"

        with pytest.raises(LLMEndpointBlocked) as excinfo:
            validate_provider_endpoint(
                "https://api.typecase.ai", resolve_ips=failing_resolver
            )
        assert excinfo.value.code == "endpoint_unresolved"

        with pytest.raises(LLMEndpointBlocked) as excinfo:
            validate_provider_endpoint("https://169.254.169.254/v1")
        assert excinfo.value.code == "endpoint_blocked"

    asyncio.run(run())


def test_local_source_without_api_key_omits_auth_header() -> None:
    seen_headers: dict[str, str] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        seen_headers.update(dict(request.headers))
        return httpx2.Response(
            200,
            json={"object": "list", "data": [{"id": "llama-local"}]},
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(
                base_url="http://127.0.0.1:11434/v1",
            ),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        caps = await provider.capabilities()
        assert caps.text_models == frozenset({"llama-local"})
        assert "authorization" not in {k.lower() for k in seen_headers}

    asyncio.run(run())


def test_tool_calling_request_serializes_openai_chat_completions_schema() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.update(json.loads(request.content))
        payload = _sse_stream(
            json.dumps(
                {
                    "id": "chatcmpl-schema",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                }
            ),
            "[DONE]",
        )
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=payload,
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        request = LLMRequest(
            uuid4(),
            "gpt-tool",
            (
                LLMMessage("system", "sys"),
                LLMMessage("user", "weather?"),
                LLMMessage(
                    "assistant",
                    "",
                    tool_calls=(
                        LLMToolCall("call_1", "get_weather", '{"city":"Seoul"}'),
                    ),
                ),
                LLMMessage("tool", '{"temp":20}', tool_call_id="call_1"),
                LLMMessage("assistant", "done"),
            ),
            tools=(
                LLMToolDefinition(
                    "get_weather",
                    "Weather lookup",
                    {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                    strict=True,
                ),
                LLMToolDefinition("ping"),
            ),
            tool_choice=LLMNamedToolChoice("get_weather"),
            parallel_tool_calls=False,
        )
        events = [event async for event in provider.stream(request)]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(run())
    assert captured["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "weather?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": '{"city":"Seoul"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": '{"temp":20}',
        },
        {"role": "assistant", "content": "done"},
    ]
    assert captured["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Weather lookup",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
                "strict": True,
            },
        },
        {"type": "function", "function": {"name": "ping", "parameters": {}}},
    ]
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "get_weather"},
    }
    assert captured["parallel_tool_calls"] is False


@pytest.mark.parametrize("choice", ["auto", "none", "required"])
def test_tool_choice_modes_serialize_as_strings(
    choice: Literal["auto", "none", "required"],
) -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.update(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_stream("[DONE]"),
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        request = LLMRequest(
            uuid4(),
            "gpt-tool",
            (LLMMessage("user", "ping"),),
            tools=(LLMToolDefinition("ping"),),
            tool_choice=choice,
        )
        events = [event async for event in provider.stream(request)]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(run())
    assert captured["tool_choice"] == choice
    assert "parallel_tool_calls" not in captured


def test_requests_without_tools_omit_tool_fields() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.update(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_stream("[DONE]"),
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        events = [event async for event in provider.stream(make_request())]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(run())
    assert "tools" not in captured
    assert "tool_choice" not in captured
    assert "parallel_tool_calls" not in captured


def test_stream_aggregates_parallel_tool_call_deltas() -> None:
    chunks = (
        {
            "id": "chatcmpl-tool",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "content": "확인할게요",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": ""},
                            }
                        ],
                    },
                }
            ],
        },
        {
            "id": "chatcmpl-tool",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '{"city":'}}
                        ]
                    },
                }
            ],
        },
        {
            "id": "chatcmpl-tool",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"Seoul"}'}}
                        ]
                    },
                }
            ],
        },
        {
            "id": "chatcmpl-tool",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 1,
                                "id": "call_b",
                                "type": "function",
                                "function": {
                                    "name": "list_files",
                                    "arguments": "{}",
                                },
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {
                "prompt_tokens": 20,
                "completion_tokens": 8,
                "total_tokens": 28,
            },
        },
        "[DONE]",
    )

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        payload = _sse_stream(
            *(
                chunk if isinstance(chunk, str) else json.dumps(chunk)
                for chunk in chunks
            )
        )
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=payload,
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        request = LLMRequest(
            uuid4(),
            "gpt-tool",
            (LLMMessage("user", "weather and files"),),
            tools=(
                LLMToolDefinition("get_weather"),
                LLMToolDefinition("list_files"),
            ),
        )
        events = [event async for event in provider.stream(request)]
        rid = request.request_id
        assert events == [
            LLMTextDelta(rid, "확인할게요"),
            LLMToolCallDelta(
                rid,
                index=0,
                id="call_a",
                name="get_weather",
                arguments="",
            ),
            LLMToolCallDelta(rid, index=0, arguments='{"city":'),
            LLMToolCallDelta(rid, index=0, arguments='"Seoul"}'),
            LLMToolCallDelta(
                rid,
                index=1,
                id="call_b",
                name="list_files",
                arguments="{}",
            ),
            LLMCompleted(
                rid,
                usage=LLMUsage(
                    prompt_tokens=20,
                    completion_tokens=8,
                    total_tokens=28,
                    measured=True,
                ),
                remote_id="chatcmpl-tool",
                finish_reason="tool_calls",
                tool_calls=(
                    LLMToolCall("call_a", "get_weather", '{"city":"Seoul"}'),
                    LLMToolCall("call_b", "list_files", "{}"),
                ),
            ),
        ]

    asyncio.run(run())


def _tool_chunk(
    delta: dict[str, object], finish_reason: object = None
) -> dict[str, object]:
    choice: dict[str, object] = {"index": 0, "delta": delta}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    return {"id": "chatcmpl-tool", "choices": [choice]}


@pytest.mark.parametrize(
    ("chunks", "message"),
    [
        (
            [_tool_chunk({"tool_calls": {"index": 0}}), "[DONE]"],
            "invalid tool_calls delta",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "f", "arguments": "{}"},
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "invalid tool call index",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "",
                                "type": "function",
                                "function": {"name": "f", "arguments": "{}"},
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "invalid tool call id",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "web_search",
                                "function": {"name": "f", "arguments": "{}"},
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "unsupported tool call type",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "function",
                                "function": [],
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "invalid tool call function",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "f", "arguments": {}},
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "invalid tool call arguments",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "function",
                                "function": {"arguments": "{}"},
                            }
                        ]
                    },
                    "tool_calls",
                ),
                "[DONE]",
            ],
            "incomplete tool call",
        ),
        (
            [_tool_chunk({}, "tool_calls"), "[DONE]"],
            "reported tool_calls without tool calls",
        ),
        (
            [
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "f", "arguments": "{}"},
                            }
                        ]
                    }
                ),
                _tool_chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_b",
                                "function": {"arguments": "{}"},
                            }
                        ]
                    }
                ),
                "[DONE]",
            ],
            "changed a tool call ID mid-stream",
        ),
        (
            [_tool_chunk({}, 123), "[DONE]"],
            "invalid finish_reason",
        ),
    ],
)
def test_malformed_tool_call_streams_raise_provider_error(
    chunks: list[dict[str, object] | str], message: str
) -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        payload = _sse_stream(
            *(
                chunk if isinstance(chunk, str) else json.dumps(chunk)
                for chunk in chunks
            )
        )
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=payload,
        )

    async def run() -> None:
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(base_url="https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        request = LLMRequest(
            uuid4(),
            "gpt-tool",
            (LLMMessage("user", "call a tool"),),
            tools=(LLMToolDefinition("f"),),
        )
        events: list[LLMEvent] = []
        with pytest.raises(LLMProviderError, match=message):
            async for event in provider.stream(request):
                events.append(event)
        assert not any(isinstance(event, LLMCompleted) for event in events)

    asyncio.run(run())
