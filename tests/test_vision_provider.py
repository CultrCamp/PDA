"""Independent Vision provider contract, mock and OpenAI-compatible adapter tests (FR-17, NFR-08)."""

import asyncio
import base64
import hashlib
import json
from importlib.resources import files
from pathlib import Path
from uuid import UUID

import httpx2
import pytest

from pda_providers.adapters import AdapterContext, TypecastAdapter, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.vision import (
    DEFAULT_VISION_PROMPT,
    VISION_PROMPT_BUNDLE,
    MockVisionProvider,
    OpenAICompatibleVisionProvider,
    UnsupportedVisionModel,
    VisionAuthenticationError,
    VisionProviderError,
    VisionQueueFullError,
    VisionRateLimitError,
    VisionRequest,
    VisionTimeoutError,
    load_vision_prompt,
    load_vision_prompt_bundle,
)

KEY = "private-vision-key"
PNG = b"\x89PNG\r\n\x1a\nsynthetic-image-bytes"
MIME = "image/png"


def request(
    *,
    model: str = "vision-model",
    image: bytes = PNG,
    mime: str = MIME,
    prompt: str = DEFAULT_VISION_PROMPT,
    request_id: UUID | None = None,
) -> VisionRequest:
    return VisionRequest(
        model=model,
        image=image,
        mime=mime,
        prompt=prompt,
        request_id=request_id,
    )


def provider_for(handler, *, url="https://vision.example/v1", **options):
    return OpenAICompatibleVisionProvider(
        ProviderConnectionConfig(url, **options),
        "vision-model",
        api_key_supplier=lambda: KEY,
        transport=httpx2.MockTransport(handler),
    )


def test_mock_vision_provider_returns_text_and_records_request() -> None:
    provider = MockVisionProvider(model="mock-vision", response="OCR: synthetic text")
    result = asyncio.run(provider.analyze(request(model="mock-vision")))
    assert result.text == "OCR: synthetic text"
    assert result.model == "mock-vision"
    assert len(provider.requests) == 1
    assert provider.requests[0].image == PNG
    assert provider.requests[0].mime == MIME
    assert provider.requests[0].prompt == DEFAULT_VISION_PROMPT
    with pytest.raises(UnsupportedVisionModel):
        asyncio.run(provider.analyze(request(model="other-model")))


def test_mock_vision_provider_can_inject_failure() -> None:
    provider = MockVisionProvider(model="mock-vision", failure=VisionProviderError)
    with pytest.raises(VisionProviderError):
        asyncio.run(provider.analyze(request(model="mock-vision")))


def test_openai_compatible_vision_sends_only_image_and_fixed_prompt() -> None:
    captured: list[httpx2.Request] = []

    def respond(http_request: httpx2.Request) -> httpx2.Response:
        captured.append(http_request)
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": "A synthetic chart."}}
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5},
            },
        )

    provider = provider_for(respond)
    result = asyncio.run(provider.analyze(request(request_id=None)))
    assert result.text == "A synthetic chart."
    assert result.prompt_tokens == 12
    assert result.completion_tokens == 5
    assert len(captured) == 1
    http_request = captured[0]
    assert str(http_request.url) == "https://vision.example/v1/chat/completions"
    assert http_request.headers["Authorization"] == f"Bearer {KEY}"
    payload = json.loads(http_request.content)
    assert payload["model"] == "vision-model"
    messages = payload["messages"]
    assert len(messages) == 1
    content = messages[0]["content"]
    assert content[0] == {"type": "text", "text": DEFAULT_VISION_PROMPT}
    encoded = base64.b64encode(PNG).decode("ascii")
    assert content[1]["image_url"]["url"] == f"data:{MIME};base64,{encoded}"
    # Only one image and the fixed prompt: no conversation or extra attachments.
    assert len(content) == 2
    assert "messages" not in json.dumps(content[1])


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, VisionAuthenticationError),
        (403, VisionAuthenticationError),
        (404, UnsupportedVisionModel),
        (429, VisionRateLimitError),
        (408, VisionTimeoutError),
        (504, VisionTimeoutError),
        (500, VisionProviderError),
    ],
)
def test_openai_compatible_vision_maps_http_errors(status, error) -> None:
    def respond(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"message": "failed"}})

    provider = provider_for(respond)
    with pytest.raises(error):
        asyncio.run(provider.analyze(request()))


def test_openai_compatible_vision_rejects_unknown_model_and_bad_payload() -> None:
    def respond(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"choices": []})

    provider = provider_for(respond)
    with pytest.raises(UnsupportedVisionModel):
        asyncio.run(provider.analyze(request(model="unknown-model")))
    with pytest.raises(VisionProviderError):
        asyncio.run(provider.analyze(request()))


def test_openai_compatible_vision_queue_and_timeout() -> None:
    async def slow(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(0.2)
        return httpx2.Response(200, json={"choices": [{"message": {"content": "x"}}]})

    provider = provider_for(slow, timeout_seconds=0.01)
    with pytest.raises(VisionTimeoutError):
        asyncio.run(provider.analyze(request()))

    async def exercise_queue() -> None:
        provider = provider_for(
            lambda _request: httpx2.Response(
                200, json={"choices": [{"message": {"content": "ok"}}]}
            )
        )
        from pda_request_queue import QueueConfig

        provider.update_queue_config(QueueConfig(concurrency=1, buffer_size=0))
        started = asyncio.Event()

        async def blocker() -> None:
            started.set()
            await asyncio.sleep(0.2)

        task = asyncio.create_task(provider._request_queue.submit(blocker))
        await started.wait()
        with pytest.raises(VisionQueueFullError):
            await provider.analyze(request())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise_queue())


def test_vision_request_validates_inputs() -> None:
    with pytest.raises(ValueError):
        VisionRequest(model="m", image=b"", mime=MIME)
    with pytest.raises(ValueError):
        VisionRequest(model="m", image=PNG, mime="text/html")
    with pytest.raises(ValueError):
        VisionRequest(model="m", image=PNG, mime=MIME, prompt=" ")
    with pytest.raises(ValueError):
        VisionRequest(model="", image=PNG, mime=MIME)


def test_adapter_creates_vision_provider_and_typecast_is_unsupported() -> None:
    context = AdapterContext(
        ProviderConnectionConfig("https://vision.example/v1"),
        lambda: KEY,
    )
    adapter = get_adapter("openai_compatible")
    provider = adapter.create_vision(context, "vision-model")
    assert isinstance(provider, OpenAICompatibleVisionProvider)
    capabilities = asyncio.run(provider.capabilities())
    assert capabilities.model == "vision-model"
    with pytest.raises(UnsupportedVisionModel):
        TypecastAdapter().create_vision(context, "vision-model")


def test_vision_prompt_manifest_and_hash_are_verified(tmp_path: Path) -> None:
    root = files("pda_providers").joinpath("prompts", "vision")
    manifest = json.loads(root.joinpath("manifest.json").read_text(encoding="utf-8"))
    prompt_bytes = root.joinpath("prompt.md").read_bytes()
    normalized = prompt_bytes.replace(b"\r\n", b"\n")
    prompt_text = normalized.decode("utf-8")

    assert manifest["role"] == "vision"
    assert manifest["prompt_version"] == 1
    assert manifest["prompt_file"] == "prompt.md"
    assert manifest["prompt_sha256"] == hashlib.sha256(normalized).hexdigest()
    assert manifest["input_schema"] == "VisionRequest"
    assert manifest["output_schema"] == "VisionResult"
    assert manifest["allowed_tool_classes"] == []
    assert manifest["execution_mode"] == "llm"
    assert DEFAULT_VISION_PROMPT == prompt_text
    assert load_vision_prompt() == prompt_text
    assert VISION_PROMPT_BUNDLE.role == "vision"
    assert VISION_PROMPT_BUNDLE.prompt_version == manifest["prompt_version"]
    assert VISION_PROMPT_BUNDLE.prompt_file == manifest["prompt_file"]
    assert VISION_PROMPT_BUNDLE.prompt_sha256 == manifest["prompt_sha256"]
    assert VISION_PROMPT_BUNDLE.input_schema == "VisionRequest"
    assert VISION_PROMPT_BUNDLE.output_schema == "VisionResult"
    assert VISION_PROMPT_BUNDLE.allowed_tool_classes == ()
    assert VISION_PROMPT_BUNDLE.execution_mode == "llm"
    assert VISION_PROMPT_BUNDLE.prompt_text == prompt_text
    assert load_vision_prompt_bundle() == VISION_PROMPT_BUNDLE

    def write_case(
        name: str, *, prompt: bytes = prompt_bytes, **changes: object
    ) -> Path:
        directory = tmp_path / name
        directory.mkdir()
        (directory / "prompt.md").write_bytes(prompt)
        data = dict(manifest)
        data.update(changes)
        (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
        return directory

    with pytest.raises(ValueError):
        load_vision_prompt(write_case("bad-hash", prompt_sha256="0" * 64))
    with pytest.raises(ValueError):
        load_vision_prompt(write_case("bad-role", role="main"))
    with pytest.raises(ValueError):
        load_vision_prompt(write_case("tools", allowed_tool_classes=["server_read"]))
    with pytest.raises(ValueError):
        load_vision_prompt(write_case("traversal", prompt_file="../prompt.md"))
    missing = write_case("missing")
    data = dict(manifest)
    del data["prompt_version"]
    (missing / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_vision_prompt(missing)
