"""OpenAI-compatible HTTP LLM provider adapter (ADR-003, FR-06/09/14)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx2

from pda_providers.connection import ProviderConnectionConfig as OpenAICompatibleConfig
from pda_providers.http_support import (
    IPResolver,
    SecretSupplier,
    SSRFSafeNetworkBackend,  # noqa: F401 - compatibility re-export
    _SSRFSafeTransport,
    resolve_and_validate_host,  # noqa: F401 - compatibility re-export
    validate_provider_endpoint,
)
from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCapabilities,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestActive,
    LLMRequestQueueFull,
    LLMStreamGuard,
    LLMTextDelta,
    LLMTimeout,
    LLMUsage,
    UnsupportedLLMModel,
)
from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull


@dataclass(slots=True)
class _ActiveStream:
    cancelled: bool = False
    response: httpx2.Response | None = None


def _parse_error_code(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str):
            return code
    return None


def _classify_http_error(status_code: int, body: bytes) -> LLMProviderError:
    error_code = _parse_error_code(body)
    if status_code in (401, 403):
        return LLMAuthenticationError("Provider rejected credentials")
    if status_code == 404 or (status_code == 400 and error_code == "model_not_found"):
        return UnsupportedLLMModel("Model is unavailable for text streaming")
    if status_code == 429:
        return LLMRateLimited("Provider rate limit exceeded")
    if status_code in (408, 504):
        return LLMTimeout("Provider request timed out")
    return LLMProviderError(f"Provider returned HTTP {status_code}")


def _extract_usage(payload: dict[str, Any]) -> LLMUsage | None:
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, dict):
        return None
    prompt = raw_usage.get("prompt_tokens")
    completion = raw_usage.get("completion_tokens")
    total = raw_usage.get("total_tokens")
    prompt_int = (
        prompt if isinstance(prompt, int) and not isinstance(prompt, bool) else None
    )
    completion_int = (
        completion
        if isinstance(completion, int) and not isinstance(completion, bool)
        else None
    )
    total_int = (
        total if isinstance(total, int) and not isinstance(total, bool) else None
    )
    if prompt_int is None and completion_int is None and total_int is None:
        return None
    return LLMUsage(
        prompt_tokens=prompt_int,
        completion_tokens=completion_int,
        total_tokens=total_int,
        measured=True,
    )


class OpenAICompatibleLLMProvider:
    """Server-side OpenAI-compatible HTTP provider (`GET /models`, `POST /chat/completions`)."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        api_key_supplier: SecretSupplier,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolve_ips: IPResolver | None = None,
        request_queue: RequestQueue | None = None,
    ) -> None:
        self._config = config
        self._api_key_supplier = api_key_supplier
        self._transport = transport
        self._resolve_ips = resolve_ips
        self._base_url = validate_provider_endpoint(
            config.base_url,
            resolve_ips=resolve_ips,
        )
        self._active: dict[UUID, _ActiveStream] = {}
        self._scheduled: set[UUID] = set()
        self._request_queue = request_queue or RequestQueue(config.queue)

    def update_queue_config(self, config: QueueConfig) -> None:
        self._request_queue.update_config(config)

    def __repr__(self) -> str:
        return f"OpenAICompatibleLLMProvider(base_url={self._base_url!r})"

    def _headers(self, *, request_id: UUID | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "pda-ai-companion/1.0",
        }
        api_key = self._api_key_supplier()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if request_id is not None:
            headers["X-Client-Request-Id"] = str(request_id)
        return headers

    def _client(self) -> httpx2.AsyncClient:
        timeout = httpx2.Timeout(
            timeout=self._config.timeout_seconds,
            connect=self._config.connect_timeout_seconds,
        )
        transport = self._transport or _SSRFSafeTransport(
            resolve_ips=self._resolve_ips,
        )
        return httpx2.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def capabilities(self) -> LLMCapabilities:
        try:
            return await self._request_queue.submit(self._capabilities)
        except RequestQueueFull as exc:
            raise LLMRequestQueueFull(str(exc)) from exc

    async def _capabilities(self) -> LLMCapabilities:
        base_url = validate_provider_endpoint(
            self._config.base_url,
            resolve_ips=self._resolve_ips,
        )
        try:
            async with self._client() as client:
                response = await client.get(
                    f"{base_url}/models",
                    headers=self._headers(),
                )
        except LLMEndpointBlocked:
            raise
        except httpx2.TimeoutException as exc:
            raise LLMTimeout("Provider models discovery timed out") from exc
        except httpx2.HTTPError as exc:
            raise LLMProviderError("Provider models discovery failed") from exc

        if response.status_code != 200:
            raise _classify_http_error(response.status_code, response.content)

        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMProviderError("Provider returned invalid models JSON") from exc

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise LLMProviderError("Provider models response missing data list")

        models = frozenset(
            item["id"].strip()
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
        )
        return LLMCapabilities(
            text_models=models,
            supports_streaming=self._config.supports_streaming,
            supports_remote_cancel=False,
            supports_usage_reporting=self._config.include_stream_usage,
        )

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        return self.stream_with_guard(request, lambda start: start())

    async def stream_with_guard(
        self, request: LLMRequest, guard: LLMStreamGuard
    ) -> AsyncGenerator[LLMEvent]:
        request_id = request.request_id
        if request_id in self._scheduled:
            raise LLMRequestActive("A stream with this request ID is already active")
        self._scheduled.add(request_id)
        try:
            async with self._request_queue.stream(
                lambda: guard(lambda: self._stream(request))
            ) as events:
                async for event in events:
                    yield event
        except RequestQueueFull as exc:
            raise LLMRequestQueueFull(str(exc)) from exc
        finally:
            self._scheduled.remove(request_id)

    async def _stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if not self._config.supports_streaming:
            raise UnsupportedLLMModel("Streaming is disabled for this provider")
        request_id = request.request_id
        base_url = validate_provider_endpoint(
            self._config.base_url,
            resolve_ips=self._resolve_ips,
        )
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": message.role, "content": message.text}
                for message in request.messages
            ],
            "stream": True,
        }
        if self._config.include_stream_usage:
            body["stream_options"] = {"include_usage": True}

        state = _ActiveStream()
        self._active[request_id] = state
        received_delta = False
        saw_done = False
        remote_id: str | None = None
        usage: LLMUsage | None = None

        try:
            async with self._client() as client:
                try:
                    async with client.stream(
                        "POST",
                        f"{base_url}/chat/completions",
                        headers={
                            **self._headers(request_id=request_id),
                            "Content-Type": "application/json",
                            "Accept": "text/event-stream",
                        },
                        json=body,
                    ) as response:
                        state.response = response
                        if response.status_code != 200:
                            raw_error = await response.aread()
                            raise _classify_http_error(response.status_code, raw_error)

                        async for line in response.aiter_lines():
                            if state.cancelled:
                                raise LLMProviderError(
                                    "Local stream closed; remote termination unconfirmed"
                                )
                            stripped = line.strip()
                            if not stripped or stripped.startswith(":"):
                                continue
                            if not stripped.startswith("data:"):
                                continue
                            data_text = stripped[5:].strip()
                            if data_text == "[DONE]":
                                saw_done = True
                                break
                            try:
                                chunk = json.loads(data_text)
                            except ValueError as exc:
                                raise LLMProviderError(
                                    "Provider emitted invalid SSE JSON"
                                ) from exc
                            if not isinstance(chunk, dict):
                                raise LLMProviderError(
                                    "Provider emitted non-object SSE frame"
                                )
                            if "error" in chunk and chunk["error"] is not None:
                                if not received_delta:
                                    err_obj = chunk["error"]
                                    code = (
                                        err_obj.get("code")
                                        if isinstance(err_obj, dict)
                                        else None
                                    )
                                    if code == "model_not_found":
                                        raise UnsupportedLLMModel(
                                            "Model is unavailable for text streaming"
                                        )
                                    if code == "rate_limit_exceeded":
                                        raise LLMRateLimited(
                                            "Provider rate limit exceeded"
                                        )
                                raise LLMProviderError("Provider stream reported error")

                            if isinstance(chunk.get("id"), str) and chunk["id"]:
                                remote_id = chunk["id"]
                            chunk_usage = _extract_usage(chunk)
                            if chunk_usage is not None:
                                usage = chunk_usage

                            choices = chunk.get("choices")
                            if isinstance(choices, list) and choices:
                                first = choices[0]
                                if isinstance(first, dict):
                                    delta = first.get("delta")
                                    if isinstance(delta, dict):
                                        content = delta.get("content")
                                        if isinstance(content, str) and content:
                                            received_delta = True
                                            yield LLMTextDelta(request_id, content)
                except LLMEndpointBlocked:
                    raise
                except httpx2.TimeoutException as exc:
                    raise LLMTimeout("Provider stream timed out") from exc
                except httpx2.HTTPError as exc:
                    raise LLMProviderError("Provider stream transport failed") from exc
                except asyncio.CancelledError:
                    raise
        finally:
            self._active.pop(request_id, None)

        if state.cancelled:
            raise LLMProviderError(
                "Local stream closed; remote termination unconfirmed"
            )
        if not saw_done:
            raise LLMProviderError("Provider stream ended before [DONE]")

        yield LLMCompleted(request_id, usage=usage, remote_id=remote_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        """Close local HTTP stream if active; remote termination remains UNCONFIRMED."""
        state = self._active.get(request_id)
        if state is not None:
            state.cancelled = True
            if state.response is not None:
                with suppress(httpx2.HTTPError, RuntimeError, OSError):
                    await state.response.aclose()
        return CancelResult.UNCONFIRMED
