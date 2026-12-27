"""Independent Vision provider contract and adapters (FR-17, ADR-003)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol
from uuid import UUID

import httpx2

from pda_providers.llm import LLMEndpointBlocked
from pda_providers.openai_compatible import (
    IPResolver,
    OpenAICompatibleConfig,
    SecretSupplier,
    _SSRFSafeTransport,
    validate_provider_endpoint,
)
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull

_PROMPT_MANIFEST_KEYS = frozenset(
    {
        "role",
        "prompt_version",
        "prompt_file",
        "prompt_sha256",
        "input_schema",
        "output_schema",
        "allowed_tool_classes",
        "execution_mode",
    }
)
_HEX_DIGITS = frozenset("0123456789abcdef")


def _load_prompt_bundle(directory: Traversable | Path, *, expected_role: str) -> str:
    manifest_path = directory.joinpath("manifest.json")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read prompt manifest: {exc}") from exc
    if not isinstance(raw, dict):
        raise TypeError("prompt manifest must be a mapping")
    if set(raw) != _PROMPT_MANIFEST_KEYS:
        raise ValueError("prompt manifest fields are invalid")
    if raw["role"] != expected_role:
        raise ValueError("prompt manifest role mismatch")
    version = raw["prompt_version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("prompt_version must be a positive integer")
    prompt_file = raw["prompt_file"]
    if (
        not isinstance(prompt_file, str)
        or not prompt_file
        or prompt_file != Path(prompt_file).name
        or "/" in prompt_file
        or "\\" in prompt_file
    ):
        raise ValueError("prompt_file must be a plain file name")
    digest = raw["prompt_sha256"]
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in _HEX_DIGITS for character in digest)
    ):
        raise ValueError("prompt_sha256 must be a lowercase hex digest")
    for schema_field in ("input_schema", "output_schema"):
        value = raw[schema_field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{schema_field} must be a non-empty string")
    tools = raw["allowed_tool_classes"]
    if not isinstance(tools, list) or any(not isinstance(item, str) for item in tools):
        raise ValueError("allowed_tool_classes must be a list of strings")
    if tools:
        raise ValueError("allowed_tool_classes must be empty")
    if raw["execution_mode"] != "llm":
        raise ValueError("execution_mode must be llm")
    prompt_path = directory.joinpath(prompt_file)
    try:
        prompt_bytes = prompt_path.read_bytes()
        prompt_text = prompt_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read prompt: {exc}") from exc
    if hashlib.sha256(prompt_bytes).hexdigest() != digest:
        raise ValueError("prompt sha256 does not match manifest")
    if not prompt_text.strip():
        raise ValueError("prompt is empty")
    return prompt_text


def load_vision_prompt(resources: Traversable | Path | None = None) -> str:
    directory = (
        resources
        if resources is not None
        else files("pda_providers").joinpath("prompts", "vision")
    )
    return _load_prompt_bundle(directory, expected_role="vision")


DEFAULT_VISION_PROMPT = load_vision_prompt()
MAX_VISION_IMAGE_BYTES = 10 * 1024 * 1024
SUPPORTED_VISION_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


class VisionProviderError(Exception):
    """The vision provider could not analyze the image."""


class VisionQueueFullError(VisionProviderError):
    code = RequestQueueFull.code


class VisionTimeoutError(VisionProviderError):
    pass


class VisionRateLimitError(VisionProviderError):
    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__("Vision provider rate limited the request")
        self.retry_after = retry_after


class VisionAuthenticationError(VisionProviderError):
    pass


class UnsupportedVisionModel(VisionProviderError):
    pass


@dataclass(frozen=True, slots=True)
class VisionCapabilities:
    model: str


@dataclass(frozen=True, slots=True)
class VisionRequest:
    """One image-only request. No conversation history or unrelated data is sent."""

    model: str
    image: bytes = field(repr=False)
    mime: str
    prompt: str = DEFAULT_VISION_PROMPT
    request_id: UUID | None = None
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("A vision model ID is required")
        if not self.image:
            raise ValueError("A vision image is required")
        if len(self.image) > MAX_VISION_IMAGE_BYTES:
            raise ValueError("Vision image exceeds the size limit")
        if self.mime not in SUPPORTED_VISION_MIMES:
            raise ValueError("Unsupported vision image MIME type")
        if not self.prompt.strip():
            raise ValueError("A vision prompt is required")


@dataclass(frozen=True, slots=True)
class VisionResult:
    text: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


class VisionProvider(Protocol):
    async def capabilities(self) -> VisionCapabilities: ...

    async def analyze(self, request: VisionRequest) -> VisionResult: ...


class MockVisionProvider:
    """Deterministic local Vision adapter for tests and CI (NFR-08)."""

    def __init__(
        self,
        *,
        model: str = "mock-vision",
        response: str | None = None,
        failure: type[VisionProviderError] | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("A mock vision model ID is required")
        self._capabilities = VisionCapabilities(model)
        self._response = response
        self._failure = failure
        self.requests: list[VisionRequest] = []

    async def capabilities(self) -> VisionCapabilities:
        return self._capabilities

    async def analyze(self, request: VisionRequest) -> VisionResult:
        if request.model != self._capabilities.model:
            raise UnsupportedVisionModel("Vision model is unavailable")
        self.requests.append(request)
        if self._failure is not None:
            raise self._failure(
                "The mock vision provider reached its configured failure"
            )
        text = (
            self._response
            if self._response is not None
            else f"mock vision analysis of {request.mime} image ({len(request.image)} bytes)"
        )
        return VisionResult(text=text, model=request.model)


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _check_status(response: httpx2.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status in (401, 403):
        raise VisionAuthenticationError("Vision provider rejected authentication")
    if status == 404:
        raise UnsupportedVisionModel("Vision model is unsupported")
    if status == 400:
        try:
            error = response.json().get("error", {})
            code = error.get("code") if isinstance(error, dict) else None
            message = (
                str(error.get("message", "")).casefold()
                if isinstance(error, dict)
                else ""
            )
        except AttributeError, TypeError, ValueError:
            code, message = None, ""
        if code in ("model_not_found", "unsupported_model", "model_not_supported") or (
            "model" in message
            and any(
                phrase in message
                for phrase in (
                    "not found",
                    "does not exist",
                    "unsupported",
                    "not supported",
                )
            )
        ):
            raise UnsupportedVisionModel("Vision model is unsupported")
    if status == 429:
        raise VisionRateLimitError(_retry_after(response.headers.get("Retry-After")))
    if status in (408, 504):
        raise VisionTimeoutError("Vision provider request timed out")
    raise VisionProviderError(f"Vision provider returned HTTP {status}")


def _parse_result(
    response: httpx2.Response, request: VisionRequest, latency_ms: int
) -> VisionResult:
    try:
        body = response.json()
        choices = body["choices"]
        if not isinstance(choices, list) or not choices:
            raise ValueError
        message = choices[0]["message"]
        content = message["content"]
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if not isinstance(content, str):
            raise TypeError("vision response content must be a string")
    except KeyError, TypeError, ValueError:
        raise VisionProviderError(
            "Vision provider returned an invalid response"
        ) from None
    usage = body.get("usage")
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    completion_tokens = (
        usage.get("completion_tokens") if isinstance(usage, dict) else None
    )
    return VisionResult(
        text=content,
        model=request.model,
        prompt_tokens=prompt_tokens if type(prompt_tokens) is int else None,
        completion_tokens=(
            completion_tokens if type(completion_tokens) is int else None
        ),
        latency_ms=latency_ms,
    )


class OpenAICompatibleVisionProvider:
    """Server-side OpenAI-compatible image analysis via chat completions."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        model: str,
        *,
        api_key_supplier: SecretSupplier,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve_ips: IPResolver | None = None,
        request_queue: RequestQueue | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("A vision model ID is required")
        try:
            self._url = validate_provider_endpoint(
                config.base_url, resolve_ips=resolve_ips
            )
        except LLMEndpointBlocked, OSError, ValueError:
            raise VisionProviderError("Vision endpoint is invalid or blocked") from None
        self._config = config
        self._request_queue = request_queue or RequestQueue(config.queue)
        self._key_supplier = api_key_supplier
        self._transport = transport
        self._resolver = resolve_ips
        self._capabilities = VisionCapabilities(model)

    async def capabilities(self) -> VisionCapabilities:
        return self._capabilities

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

    async def analyze(self, request: VisionRequest) -> VisionResult:
        if request.model != self._capabilities.model:
            raise UnsupportedVisionModel("Vision model is unsupported")
        timeout = request.timeout_seconds
        if timeout is None:
            timeout = self._config.timeout_seconds
        if not math.isfinite(timeout) or timeout <= 0:
            raise VisionProviderError("Vision timeout must be finite and positive")
        try:
            return await self._request_queue.submit(
                lambda: self._analyze_request(request, timeout)
            )
        except RequestQueueFull as exc:
            raise VisionQueueFullError("Vision provider request queue is full") from exc

    async def _analyze_request(
        self, request: VisionRequest, timeout: float
    ) -> VisionResult:
        headers: dict[str, str] = {}
        if request.request_id is not None:
            headers["X-Client-Request-Id"] = str(request.request_id)
        key = self._key_supplier()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        encoded = base64.b64encode(request.image).decode("ascii")
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": request.prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{request.mime};base64,{encoded}"
                            },
                        },
                    ],
                }
            ],
        }
        started = perf_counter()
        try:
            async with asyncio.timeout(timeout):
                async with httpx2.AsyncClient(
                    transport=self._transport
                    or _SSRFSafeTransport(resolve_ips=self._resolver),
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx2.Timeout(
                        timeout,
                        connect=min(timeout, self._config.connect_timeout_seconds),
                    ),
                ) as client:
                    response = await client.post(
                        self._url + "/chat/completions", headers=headers, json=payload
                    )
        except TimeoutError, httpx2.TimeoutException:
            raise VisionTimeoutError("Vision request timed out") from None
        except LLMEndpointBlocked:
            raise VisionProviderError("Vision endpoint was blocked") from None
        except httpx2.HTTPError, httpx2.InvalidURL, ValueError:
            raise VisionProviderError("Vision transport failed") from None
        _check_status(response)
        return _parse_result(
            response, request, round((perf_counter() - started) * 1000)
        )
