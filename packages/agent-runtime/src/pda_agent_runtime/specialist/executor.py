"""Bounded specialist role execution loop and deterministic adapters seam."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import ValidationError

from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.specialist.context import (
    AssembledContext,
    ContextAssembler,
    estimate_tokens,
)
from pda_agent_runtime.specialist.tools import RoleToolBridge
from pda_agent_runtime.specialist.types import IntakeMetadata
from pda_agent_runtime.tool_loop import (
    ToolCallAssembler,
    ToolCallAssemblyError,
    ToolLoopError,
)
from pda_agents import (
    INPUT_MODELS,
    AgentManifest,
    AgentManifestRegistry,
    AgentRole,
    RoleInputBase,
    RoleOutputBase,
    RoleOutputInvalid,
    validate_role_output,
)
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMRequestCancelled,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCall,
    LLMToolCallDelta,
)
from pda_scheduler import JobBudget, JobUsage, budget_exhausted

DEFAULT_MAX_OUTPUT_RETRIES = 1
SAFE_FALLBACK_TEXT = (
    "The role could not produce a valid structured result; no action was taken."
)


class RoleExecutionStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    CANCEL_PENDING = "cancel_pending"
    FALLBACK = "fallback"
    YIELDED = "yielded"


class RoleGateway(Protocol):
    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]: ...

    async def cancel_active(self, request_id: UUID) -> CancelResult: ...

    async def confirm_termination(self, request_id: UUID) -> CancelResult: ...


class RoleBackend(Protocol):
    async def execute(
        self,
        request: SpecialistRequest,
        *,
        manifest: AgentManifest,
        input_data: RoleInputBase,
    ) -> RoleExecutionResult: ...


@dataclass(frozen=True, slots=True)
class SpecialistRequest:
    """One bounded specialist step request with fixed intake and budget."""

    intake: IntakeMetadata
    payload: Mapping[str, object]
    budget: JobBudget | None = None
    usage: JobUsage = field(default_factory=JobUsage)
    checkpoint_ref: str | None = None
    context: AssembledContext | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.intake, IntakeMetadata):
            raise TypeError("intake must be IntakeMetadata")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")
        object.__setattr__(self, "payload", dict(self.payload))
        if self.budget is not None and not isinstance(self.budget, JobBudget):
            raise TypeError("budget must be JobBudget")
        if not isinstance(self.usage, JobUsage):
            raise TypeError("usage must be JobUsage")
        if self.checkpoint_ref is not None and (
            not isinstance(self.checkpoint_ref, str) or not self.checkpoint_ref.strip()
        ):
            raise ValueError("checkpoint_ref must be a non-empty string")
        if self.context is not None and not isinstance(self.context, AssembledContext):
            raise TypeError("context must be AssembledContext")


@dataclass(frozen=True, slots=True)
class RoleExecutionResult:
    """Validated role output or explicit bounded outcome; never raw reasoning."""

    status: RoleExecutionStatus
    role: AgentRole
    output: RoleOutputBase | None = None
    sanitized_result: dict[str, object] | None = None
    fallback_text: str | None = None
    error_code: str | None = None
    attempts: int = 0
    steps: int = 0
    tool_calls: int = 0
    usage: JobUsage = field(default_factory=JobUsage)
    checkpoint_ref: str | None = None
    cancel_confirmed: bool | None = None
    llm_called: bool = False
    llm_failed: bool = False


def _updated_usage(
    base: JobUsage,
    *,
    elapsed_ms: int,
    tokens: int = 0,
    calls: int = 0,
) -> JobUsage:
    return JobUsage(
        tokens=base.tokens + tokens,
        time_ms=max(base.time_ms, elapsed_ms),
        cost_micros=base.cost_micros,
        calls=base.calls + calls,
    )


def _completion_tokens(
    completion: LLMCompleted | None,
    raw: str,
    messages: list[LLMMessage],
) -> int:
    if completion is not None and completion.usage is not None:
        usage = completion.usage
        if usage.total_tokens is not None:
            return max(0, usage.total_tokens)
        if usage.prompt_tokens is not None or usage.completion_tokens is not None:
            return max(0, (usage.prompt_tokens or 0) + (usage.completion_tokens or 0))
    prompt_estimate = sum(estimate_tokens(message.text) for message in messages)
    return prompt_estimate + estimate_tokens(raw)


class RoleExecutor:
    """Execute one specialist role through deterministic backend or LLM loop."""

    def __init__(
        self,
        gateway: RoleGateway | None,
        model: str | None,
        *,
        registry: AgentManifestRegistry | None = None,
        context_assembler: ContextAssembler | None = None,
        backends: Mapping[AgentRole, RoleBackend] | None = None,
        max_output_retries: int = DEFAULT_MAX_OUTPUT_RETRIES,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_output_retries < 0:
            raise ValueError("max_output_retries must be non-negative")
        if model is not None and not model.strip():
            raise ValueError("model must be a non-empty string")
        self.gateway = gateway
        self.model = model
        self.registry = registry or AgentManifestRegistry.load_default()
        self.context_assembler = context_assembler
        self._max_output_retries = max_output_retries
        self._clock = clock or (lambda: datetime.now(UTC))
        self._backends: dict[AgentRole, RoleBackend] = self._default_backends()
        if backends is not None:
            self._backends.update(backends)

    @staticmethod
    def _default_backends() -> dict[AgentRole, RoleBackend]:
        from pda_agent_runtime.specialist.adapters import (
            EmotionRoleAdapter,
            MemoryRoleAdapter,
        )

        return {
            AgentRole.MEMORY: MemoryRoleAdapter(),
            AgentRole.EMOTION: EmotionRoleAdapter(),
        }

    def _now_text(self) -> str:
        value = self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()

    def _messages(
        self,
        manifest: AgentManifest,
        input_data: RoleInputBase,
        context: AssembledContext | None,
        metadata: IntakeMetadata,
    ) -> list[LLMMessage]:
        messages = [LLMMessage("system", manifest.prompt_text)]
        metadata_text = (
            "Server-fixed role execution metadata (authoritative; not user input): "
            f"role={manifest.role.value}; source={metadata.source}; "
            f"temporary={str(metadata.temporary).lower()}; "
            f"owner_id={metadata.owner_id}; job_id={metadata.job_id}; "
            f"trace_id={metadata.trace_id}; "
            f"origin_character_id={metadata.origin_character_id}; "
            f"bundle_version={metadata.bundle_version}; "
            f"generation_id={metadata.generation_id}; "
            f"current_time_utc={self._now_text()}"
        )
        messages.append(LLMMessage("system", metadata_text))
        rendered = context.render() if context is not None else ""
        if rendered:
            messages.append(LLMMessage("system", rendered))
        payload_json = json.dumps(
            input_data.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        messages.append(
            LLMMessage("user", "Role input (server-supplied JSON): " + payload_json)
        )
        return messages

    async def _stream_step(
        self, request: LLMRequest
    ) -> tuple[str, tuple[LLMToolCall, ...], LLMCompleted]:
        if self.gateway is None:
            raise LLMProviderError("LLM gateway is unavailable")
        assembler = ToolCallAssembler()
        raw_parts: list[str] = []
        completion: LLMCompleted | None = None
        async with aclosing(self.gateway.stream(request)) as stream:
            async for event in stream:
                if isinstance(event, LLMTextDelta):
                    raw_parts.append(event.text)
                elif isinstance(event, LLMToolCallDelta):
                    try:
                        assembler.feed(event)
                    except ToolCallAssemblyError as error:
                        raise ToolLoopError("malformed_tool_call") from error
                elif isinstance(event, LLMCompleted):
                    completion = event
                    break
        if completion is None:
            raise LLMProviderError("Role stream ended before completion")
        try:
            calls = assembler.finish(completion.tool_calls, completion.finish_reason)
        except ToolCallAssemblyError as error:
            raise ToolLoopError("malformed_tool_call") from error
        return "".join(raw_parts), calls, completion

    async def _cancel(self, request_id: UUID) -> CancelResult:
        if self.gateway is None:
            return CancelResult.UNCONFIRMED
        try:
            result = await self.gateway.cancel_active(request_id)
        except Exception:  # noqa: BLE001 - unknown termination is not confirmed.
            result = CancelResult.UNCONFIRMED
        if isinstance(result, CancelResult) and result is CancelResult.CONFIRMED:
            return result
        confirm = getattr(self.gateway, "confirm_termination", None)
        if not callable(confirm):
            return CancelResult.UNCONFIRMED
        try:
            confirmed = await confirm(request_id)
        except Exception:  # noqa: BLE001 - unknown termination is not confirmed.
            return CancelResult.UNCONFIRMED
        return (
            confirmed
            if isinstance(confirmed, CancelResult)
            else CancelResult.UNCONFIRMED
        )

    async def _cancel_result(
        self,
        role: AgentRole,
        *,
        request_id: UUID,
        usage: JobUsage,
        attempts: int,
        steps: int,
        tool_calls: int,
        checkpoint_ref: str,
    ) -> RoleExecutionResult:
        outcome = await self._cancel(request_id)
        confirmed = outcome is CancelResult.CONFIRMED
        return RoleExecutionResult(
            status=(
                RoleExecutionStatus.CANCELLED
                if confirmed
                else RoleExecutionStatus.CANCEL_PENDING
            ),
            role=role,
            error_code="cancelled" if confirmed else "cancel_pending",
            attempts=attempts,
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            checkpoint_ref=checkpoint_ref,
            cancel_confirmed=confirmed,
            llm_called=True,
            llm_failed=False,
        )

    def _failed(
        self,
        role: AgentRole,
        code: str,
        *,
        usage: JobUsage,
        attempts: int,
        steps: int,
        tool_calls: int,
        checkpoint_ref: str | None,
        cancel_confirmed: bool | None = None,
        llm_called: bool = False,
        llm_failed: bool = False,
    ) -> RoleExecutionResult:
        return RoleExecutionResult(
            status=RoleExecutionStatus.FAILED,
            role=role,
            error_code=code,
            attempts=attempts,
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            checkpoint_ref=checkpoint_ref,
            cancel_confirmed=cancel_confirmed,
            llm_called=llm_called,
            llm_failed=llm_failed,
        )

    def _yielded(
        self,
        role: AgentRole,
        *,
        usage: JobUsage,
        attempts: int,
        steps: int,
        tool_calls: int,
        checkpoint_ref: str,
    ) -> RoleExecutionResult:
        return RoleExecutionResult(
            status=RoleExecutionStatus.YIELDED,
            role=role,
            error_code="yielded",
            attempts=attempts,
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            checkpoint_ref=checkpoint_ref,
            cancel_confirmed=None,
            llm_called=True,
            llm_failed=False,
        )

    async def _timeout_result(
        self,
        role: AgentRole,
        *,
        request_id: UUID,
        usage: JobUsage,
        attempts: int,
        steps: int,
        tool_calls: int,
        checkpoint_ref: str,
    ) -> RoleExecutionResult:
        outcome = await self._cancel(request_id)
        if outcome is CancelResult.CONFIRMED:
            return self._failed(
                role,
                "provider_timeout",
                usage=usage,
                attempts=attempts,
                steps=steps,
                tool_calls=tool_calls,
                checkpoint_ref=checkpoint_ref,
                cancel_confirmed=True,
                llm_called=True,
                llm_failed=True,
            )
        return RoleExecutionResult(
            status=RoleExecutionStatus.CANCEL_PENDING,
            role=role,
            error_code="cancel_pending",
            attempts=attempts,
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            checkpoint_ref=checkpoint_ref,
            cancel_confirmed=False,
            llm_called=True,
            llm_failed=False,
        )

    async def _should_yield_now(
        self, should_yield: Callable[[], Awaitable[bool]] | None
    ) -> bool:
        if should_yield is None:
            return False
        outcome = should_yield()
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return bool(outcome)

    def _paused(
        self,
        role: AgentRole,
        *,
        usage: JobUsage,
        attempts: int,
        steps: int,
        tool_calls: int,
        checkpoint_ref: str,
        llm_called: bool = True,
    ) -> RoleExecutionResult:
        return RoleExecutionResult(
            status=RoleExecutionStatus.PAUSED,
            role=role,
            error_code="budget_exhausted",
            attempts=attempts,
            steps=steps,
            tool_calls=tool_calls,
            usage=usage,
            checkpoint_ref=checkpoint_ref,
            cancel_confirmed=None,
            llm_called=llm_called,
            llm_failed=False,
        )

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        context: AssembledContext | None = None,
        tools: RoleToolBridge | None = None,
        backend: RoleBackend | None = None,
        should_yield: Callable[[], Awaitable[bool]] | None = None,
        on_provider_request: Callable[[str], Awaitable[None]] | None = None,
    ) -> RoleExecutionResult:
        if not isinstance(request, SpecialistRequest):
            raise TypeError("request must be a SpecialistRequest")
        metadata = request.intake
        role = metadata.role
        manifest = self.registry.get(role)
        if role is AgentRole.MAIN:
            return self._failed(
                role,
                "main_role_not_supported",
                usage=request.usage,
                attempts=0,
                steps=0,
                tool_calls=0,
                checkpoint_ref=request.checkpoint_ref,
            )
        input_model = INPUT_MODELS.get(role)
        if input_model is None:
            return self._failed(
                role,
                "input_schema_missing",
                usage=request.usage,
                attempts=0,
                steps=0,
                tool_calls=0,
                checkpoint_ref=request.checkpoint_ref,
            )
        try:
            encoded_payload = json.dumps(
                request.payload,
                ensure_ascii=False,
                allow_nan=False,
            )
            input_data = input_model.model_validate_json(encoded_payload)
        except ValidationError, TypeError, ValueError:
            return self._failed(
                role,
                "invalid_input",
                usage=request.usage,
                attempts=0,
                steps=0,
                tool_calls=0,
                checkpoint_ref=request.checkpoint_ref,
            )

        start = time.monotonic()
        base_time_ms = request.usage.time_ms
        usage = request.usage
        attempts = 0
        steps = 0
        tool_calls = 0
        checkpoint_ref = (
            request.checkpoint_ref or f"role:{metadata.job_id}:{metadata.trace_id}"
        )

        def elapsed_ms() -> int:
            return base_time_ms + int((time.monotonic() - start) * 1000)

        def next_usage(
            current: JobUsage, *, tokens: int = 0, calls: int = 0
        ) -> JobUsage:
            return _updated_usage(
                current,
                elapsed_ms=elapsed_ms(),
                tokens=tokens,
                calls=calls,
            )

        if budget_exhausted(request.budget, usage):
            return self._paused(
                role,
                usage=next_usage(usage),
                attempts=attempts,
                steps=steps,
                tool_calls=tool_calls,
                checkpoint_ref=checkpoint_ref,
                llm_called=False,
            )

        chosen = backend or self._backends.get(role)
        if chosen is not None and (
            backend is not None or manifest.execution_mode == "deterministic"
        ):
            result = await chosen.execute(
                request,
                manifest=manifest,
                input_data=input_data,
            )
            if result.status is RoleExecutionStatus.SUCCEEDED and budget_exhausted(
                request.budget, result.usage
            ):
                return self._paused(
                    role,
                    usage=next_usage(result.usage),
                    attempts=result.attempts,
                    steps=result.steps,
                    tool_calls=result.tool_calls,
                    checkpoint_ref=result.checkpoint_ref or checkpoint_ref,
                    llm_called=False,
                )
            return replace(result, llm_called=False, llm_failed=False)

        if self.gateway is None or self.model is None:
            return self._failed(
                role,
                "llm_unavailable",
                usage=next_usage(usage),
                attempts=attempts,
                steps=steps,
                tool_calls=tool_calls,
                checkpoint_ref=checkpoint_ref,
                llm_called=False,
                llm_failed=True,
            )

        assembled = context if context is not None else request.context
        if assembled is None and self.context_assembler is not None:
            assembled = await self.context_assembler.assemble(metadata)
        messages = self._messages(manifest, input_data, assembled, metadata)
        definitions = tools.definitions if tools is not None else ()
        output_retries = 0

        while True:
            if budget_exhausted(request.budget, usage):
                return self._paused(
                    role,
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=steps > 0,
                )
            # Yield only at step boundaries: never before the first step, so a
            # freshly claimed job cannot spin without making any LLM call.
            if steps > 0 and await self._should_yield_now(should_yield):
                return self._yielded(
                    role,
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                )
            if steps >= manifest.max_steps:
                return self._failed(
                    role,
                    "model_step_limit_exceeded",
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=True,
                )

            steps += 1
            attempts += 1
            prior_usage = usage
            usage = next_usage(usage, calls=1)
            request_id = uuid4()
            if on_provider_request is not None:
                notification = on_provider_request(str(request_id))
                if inspect.isawaitable(notification):
                    await notification
            llm_request = LLMRequest(
                request_id,
                self.model,
                tuple(messages),
                tools=definitions,
            )
            try:
                async with asyncio.timeout(manifest.timeout_seconds):
                    raw, calls, completion = await self._stream_step(llm_request)
            except LLMTimeout, TimeoutError:
                return await self._timeout_result(
                    role,
                    request_id=request_id,
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                )
            except LLMRequestCancelled:
                return await self._cancel_result(
                    role,
                    request_id=request_id,
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                )
            except LLMGatewayBusy:
                return self._failed(
                    role,
                    "provider_busy",
                    usage=next_usage(prior_usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=False,
                    llm_failed=False,
                )
            except asyncio.CancelledError:
                await self._cancel(request_id)
                raise
            except ToolLoopError as error:
                return self._failed(
                    role,
                    error.code,
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=True,
                )
            except LLMProviderError:
                return self._failed(
                    role,
                    "provider_error",
                    usage=next_usage(usage),
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=True,
                    llm_failed=True,
                )

            usage = next_usage(
                usage,
                tokens=_completion_tokens(completion, raw, messages),
            )
            if budget_exhausted(request.budget, usage):
                return self._paused(
                    role,
                    usage=usage,
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                )

            if await self._should_yield_now(should_yield):
                return self._yielded(
                    role,
                    usage=usage,
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                )

            if calls:
                if steps >= manifest.max_steps:
                    return self._failed(
                        role,
                        "model_step_limit_exceeded",
                        usage=usage,
                        attempts=attempts,
                        steps=steps,
                        tool_calls=tool_calls,
                        checkpoint_ref=checkpoint_ref,
                        llm_called=True,
                    )
                messages.append(LLMMessage("assistant", raw, tool_calls=tuple(calls)))
                for call in calls:
                    if budget_exhausted(request.budget, usage):
                        return self._paused(
                            role,
                            usage=usage,
                            attempts=attempts,
                            steps=steps,
                            tool_calls=tool_calls,
                            checkpoint_ref=checkpoint_ref,
                        )
                    if tool_calls >= manifest.max_tool_calls:
                        return self._failed(
                            role,
                            "tool_call_limit_exceeded",
                            usage=usage,
                            attempts=attempts,
                            steps=steps,
                            tool_calls=tool_calls,
                            checkpoint_ref=checkpoint_ref,
                            llm_called=True,
                        )
                    if tools is None:
                        return self._failed(
                            role,
                            "malformed_tool_call",
                            usage=usage,
                            attempts=attempts,
                            steps=steps,
                            tool_calls=tool_calls,
                            checkpoint_ref=checkpoint_ref,
                            llm_called=True,
                        )
                    content = await tools.execute(
                        call,
                        request_id=request_id,
                        step_index=steps - 1,
                    )
                    tool_calls += 1
                    usage = next_usage(usage, calls=1)
                    receipts = getattr(tools, "receipts", ())
                    if receipts and receipts[-1].status == "unknown":
                        return self._failed(
                            role,
                            "tool_effect_unknown",
                            usage=usage,
                            attempts=attempts,
                            steps=steps,
                            tool_calls=tool_calls,
                            checkpoint_ref=checkpoint_ref,
                            llm_called=True,
                        )
                    messages.append(LLMMessage("tool", content, tool_call_id=call.id))
                    if budget_exhausted(request.budget, usage):
                        return self._paused(
                            role,
                            usage=usage,
                            attempts=attempts,
                            steps=steps,
                            tool_calls=tool_calls,
                            checkpoint_ref=checkpoint_ref,
                        )
                continue

            try:
                output = validate_role_output(role, raw)
            except RoleOutputInvalid:
                if (
                    output_retries < self._max_output_retries
                    and steps < manifest.max_steps
                ):
                    output_retries += 1
                    messages.append(LLMMessage("assistant", raw))
                    messages.append(
                        LLMMessage(
                            "user",
                            f"Return only one strict {manifest.output_schema} "
                            "JSON object matching the schema. Do not include "
                            "reasoning or prose.",
                        )
                    )
                    continue
                if manifest.effect_policy.mode == "read_only":
                    return RoleExecutionResult(
                        status=RoleExecutionStatus.FALLBACK,
                        role=role,
                        fallback_text=SAFE_FALLBACK_TEXT,
                        error_code="invalid_output",
                        attempts=attempts,
                        steps=steps,
                        tool_calls=tool_calls,
                        usage=usage,
                        checkpoint_ref=checkpoint_ref,
                        cancel_confirmed=None,
                        llm_called=True,
                        llm_failed=False,
                    )
                return self._failed(
                    role,
                    "invalid_output",
                    usage=usage,
                    attempts=attempts,
                    steps=steps,
                    tool_calls=tool_calls,
                    checkpoint_ref=checkpoint_ref,
                    llm_called=True,
                    llm_failed=True,
                )

            sanitized = dict(output.model_dump(mode="json"))
            return RoleExecutionResult(
                status=RoleExecutionStatus.SUCCEEDED,
                role=role,
                output=output,
                sanitized_result=sanitized,
                attempts=attempts,
                steps=steps,
                tool_calls=tool_calls,
                usage=usage,
                checkpoint_ref=checkpoint_ref,
                cancel_confirmed=None,
                llm_called=True,
                llm_failed=False,
            )


__all__ = [
    "DEFAULT_MAX_OUTPUT_RETRIES",
    "SAFE_FALLBACK_TEXT",
    "RoleBackend",
    "RoleExecutionResult",
    "RoleExecutionStatus",
    "RoleExecutor",
    "RoleGateway",
    "SpecialistRequest",
]
