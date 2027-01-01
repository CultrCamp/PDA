"""Specialist job worker bridging durable scheduler leases and role execution."""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotUnavailable
from pda_agent_runtime.specialist.adapters import PersonaBindingResolver
from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    SpecialistRequest,
)
from pda_agent_runtime.specialist.tools import RoleToolBridge
from pda_agent_runtime.specialist.types import IntakeMetadata
from pda_agents import (
    INPUT_MODELS,
    AgentManifest,
    AgentManifestRegistry,
    AgentRole,
    UnknownAgentRole,
    coerce_role,
)
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mcp.model import MCPServerUnavailable
from pda_persistence.integrations import IntegrationUnavailable
from pda_scheduler import (
    AgentRunStart,
    AgentRunStatus,
    Job,
    JobConflict,
    JobLease,
    JobState,
    JobUnavailable,
    LeaseLost,
    Priority,
    PriorityJobScheduler,
    effective_priority,
)
from pda_security.service import ToolService
from pda_security.tools import ToolError
from pda_worker.reconciler import SlotInspector

logger = logging.getLogger(__name__)


async def run_sync[**P, T](
    func: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run blocking scheduler/repository calls off-loop without orphaning threads.

    Cancelling the awaiting task must not leave a background thread blocked on
    a repository future that is torn down during shutdown, so cancellation waits
    for the in-flight thread call to finish before propagating.
    """
    task = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(Exception):
            await task
        raise


UNSUPPORTED_JOB_KIND = "unsupported_job_kind"
INTAKE_RESERVED_KEYS: frozenset[str] = frozenset(
    {
        "temporary",
        "origin_character_id",
        "bundle_version",
        "generation_id",
        "persona_id",
        "scope_kind",
        "source",
    }
)
RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "provider_error",
        "provider_timeout",
        "provider_busy",
        "llm_unavailable",
        "timeout",
        "rate_limited",
        "integration_unavailable",
        "tool_unavailable",
        "tool_storage_unavailable",
        "transport_unavailable",
    }
)


class AgentRunRecorder(Protocol):
    def begin_agent_run(
        self, run: AgentRunStart, *, now: datetime | None = None
    ) -> str: ...

    def set_provider_request(self, run_id: str, provider_request_id: str) -> None: ...

    def finish_agent_run(
        self,
        run_id: str,
        *,
        status: AgentRunStatus,
        sanitized_result: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> None: ...


class SpecialistExecutor(Protocol):
    registry: AgentManifestRegistry

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Callable[[], Awaitable[bool]] | None = None,
        on_provider_request: Callable[[str], Awaitable[None]] | None = None,
        tools: RoleToolBridge | None = None,
    ) -> RoleExecutionResult: ...


def _discover_runs(repository: object) -> AgentRunRecorder | None:
    required = ("begin_agent_run", "set_provider_request", "finish_agent_run")
    if all(callable(getattr(repository, name, None)) for name in required):
        return cast(AgentRunRecorder, repository)
    return None


def _parse_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except TypeError, ValueError, AttributeError:
        return None


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _failed_result(request: SpecialistRequest, error_code: str) -> RoleExecutionResult:
    return RoleExecutionResult(
        status=RoleExecutionStatus.FAILED,
        role=request.intake.role,
        error_code=error_code,
        usage=request.usage,
        checkpoint_ref=request.checkpoint_ref,
    )


def _role_payload(role: AgentRole, payload: Mapping[str, object]) -> dict[str, object]:
    """Strip intake-only keys that the strict role input schema would reject.

    A few role schemas (memory, emotion) legitimately declare some of these
    names as their own input fields, so keep any key the schema accepts.
    """
    input_model = INPUT_MODELS.get(role)
    declared = (
        frozenset(input_model.model_fields) if input_model is not None else frozenset()
    )
    return {
        key: value
        for key, value in payload.items()
        if key not in INTAKE_RESERVED_KEYS or key in declared
    }


class SpecialistWorker:
    """Claim and execute one specialist job per tick with durable bookkeeping."""

    def __init__(
        self,
        scheduler: PriorityJobScheduler,
        owner_id: UUID,
        executor: SpecialistExecutor,
        *,
        worker_id: str | None = None,
        runs: AgentRunRecorder | None = None,
        clock: Callable[[], datetime] | None = None,
        should_yield: Callable[[], Awaitable[bool]] | None = None,
        lease_renew_interval_seconds: float | None = None,
        kinds: Collection[str | AgentRole] | None = None,
        slot_stores: Iterable[SlotInspector] = (),
        tool_service: ToolService | None = None,
        principal_mode: Literal["enforce", "disabled"] = "enforce",
        tool_classes: Mapping[str, str] | None = None,
        result_allowlists: Mapping[str, Collection[str] | None] | None = None,
        persona_binding: PersonaBindingResolver | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._owner_id = owner_id
        self._executor = executor
        self._tool_service = tool_service
        self._principal_mode = principal_mode
        self._tool_classes = dict(tool_classes or {})
        self._result_allowlists = result_allowlists
        self._persona_binding = persona_binding
        self._worker_id = worker_id or f"specialist-{uuid4()}"
        self._runs = runs if runs is not None else _discover_runs(scheduler.repository)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._should_yield = should_yield
        self._kinds: frozenset[str] | None = (
            None
            if kinds is None
            else frozenset(
                item.value if isinstance(item, AgentRole) else str(item)
                for item in kinds
            )
        )
        if lease_renew_interval_seconds is None:
            lease_renew_interval_seconds = max(0.05, scheduler.policy.lease_seconds / 3)
        if lease_renew_interval_seconds <= 0:
            raise ValueError("lease_renew_interval_seconds must be positive")
        self._lease_renew_interval_seconds = lease_renew_interval_seconds
        self._slot_stores: tuple[SlotInspector, ...] = tuple(slot_stores)
        self._deterministic_kinds: frozenset[str] = frozenset(
            role.value
            for role, manifest in self._executor.registry.manifests().items()
            if manifest.execution_mode == "deterministic"
        )
        self._active_priority: Priority | None = None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def active_priority(self) -> Priority | None:
        return self._active_priority

    def _now(self, now: datetime | None = None) -> datetime:
        value = now if now is not None else self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _llm_slot_blocked(self) -> bool:
        if self._slot_stores:
            for store in self._slot_stores:
                try:
                    reader = getattr(store, "state", None)
                    state = reader() if callable(reader) else store.inspect()
                except LLMSlotUnavailable:
                    logger.warning("specialist_slot_inspect_unavailable")
                    return True
                except Exception as exc:  # noqa: BLE001 - slot inspection fails closed.
                    exception_class, reason = classify_exception(exc)
                    logger.warning(
                        "specialist_slot_inspect_failed exception_class=%s reason=%s",
                        exception_class,
                        reason,
                    )
                    return True
                if state.lifecycle_state in {"active", "unknown"}:
                    return True
            return False
        gateway = getattr(self._executor, "gateway", None)
        slot_state_getter = getattr(gateway, "slot_state", None)
        if not callable(slot_state_getter):
            return False
        try:
            state = slot_state_getter()
        except LLMSlotUnavailable:
            logger.warning("specialist_slot_inspect_unavailable")
            return True
        except Exception as exc:  # noqa: BLE001 - slot inspection fails closed.
            exception_class, reason = classify_exception(exc)
            logger.warning(
                "specialist_slot_inspect_failed exception_class=%s reason=%s",
                exception_class,
                reason,
            )
            return True
        return getattr(state, "lifecycle_state", None) in {"active", "unknown"}

    def _claimable_kinds(self) -> tuple[bool, Collection[str] | None]:
        if not self._llm_slot_blocked():
            return True, self._kinds
        if self._kinds is None:
            kinds = self._deterministic_kinds
        else:
            kinds = self._deterministic_kinds & self._kinds
        if not kinds:
            return False, kinds
        return True, kinds

    def next_priority(self, *, now: datetime | None = None) -> Priority | None:
        """Return the highest claimable effective priority without claiming."""
        claimable, kinds = self._claimable_kinds()
        if not claimable:
            return None
        resolved_now = self._now(now)
        with self._scheduler.repository.transaction():
            jobs = self._scheduler.repository.list_jobs(
                states=(JobState.QUEUED, JobState.RETRY_WAIT),
                kinds=kinds,
            )
        best: Priority | None = None
        for job in jobs:
            if job.next_attempt_at is not None and job.next_attempt_at > resolved_now:
                continue
            if job.due_at is not None and job.due_at > resolved_now:
                continue
            waited = max((resolved_now - job.created_at).total_seconds(), 0.0)
            effective = effective_priority(
                job.priority_base, waited, self._scheduler.policy
            )
            if best is None or effective.rank < best.rank:
                best = effective
        return best

    async def tick(self) -> bool:
        claimable, kinds = await run_sync(self._claimable_kinds)
        if not claimable:
            return False
        claimed = await run_sync(self._scheduler.claim, self._worker_id, kinds=kinds)
        if claimed is None:
            return False
        job, lease = claimed
        self._active_priority = job.priority_effective
        try:
            try:
                role = coerce_role(job.kind)
            except UnknownAgentRole:
                await self._fail_unsupported(lease)
                return True
            if role is AgentRole.MAIN:
                await self._fail_unsupported(lease)
                return True
            try:
                return await self._process(job, lease, role)
            except LeaseLost:
                logger.warning(
                    "specialist_lease_lost job_id=%s kind=%s epoch=%s",
                    job.id,
                    job.kind,
                    lease.epoch,
                )
                return True
        finally:
            self._active_priority = None

    async def _fail_unsupported(self, lease: JobLease) -> None:
        try:
            await run_sync(
                self._scheduler.fail,
                lease,
                error_code=UNSUPPORTED_JOB_KIND,
                retryable=False,
            )
        except LeaseLost:
            logger.warning(
                "specialist_lease_lost job_id=%s kind=unsupported",
                lease.job_id,
            )

    async def _build_request(self, job: Job, role: AgentRole) -> SpecialistRequest:
        payload = dict(job.payload)
        job_uuid = _parse_uuid(job.id) or uuid5(
            NAMESPACE_URL, f"pda:specialist-job:{job.id}"
        )
        if job.trace_id is not None:
            trace_uuid = _parse_uuid(job.trace_id) or uuid5(
                NAMESPACE_URL, f"pda:job-trace:{job.trace_id}"
            )
        else:
            trace_uuid = job_uuid
        temporary_value = payload.get("temporary")
        temporary = temporary_value if isinstance(temporary_value, bool) else False
        origin_character_id = _parse_uuid(payload.get("origin_character_id"))
        persona_id = _parse_uuid(payload.get("persona_id"))
        if origin_character_id is not None and persona_id is not None:
            bound_persona: UUID | None = None
            if self._persona_binding is not None:
                try:
                    bound_persona = await self._persona_binding.persona_for_character(
                        self._owner_id, origin_character_id
                    )
                except Exception:  # noqa: BLE001 - binding lookup fails closed.
                    bound_persona = None
            if bound_persona != persona_id:
                logger.warning("specialist_persona_binding_rejected job_id=%s", job.id)
                persona_id = None
        metadata = IntakeMetadata(
            owner_id=self._owner_id,
            job_id=job_uuid,
            trace_id=trace_uuid,
            role=role,
            source="scheduler",
            temporary=temporary,
            origin_character_id=origin_character_id,
            bundle_version=_optional_text(payload.get("bundle_version")),
            generation_id=_optional_text(payload.get("generation_id")),
            persona_id=persona_id,
        )
        return SpecialistRequest(
            intake=metadata,
            payload=_role_payload(role, payload),
            budget=job.budget,
            usage=job.usage,
            checkpoint_ref=job.checkpoint_ref,
        )

    async def _begin_run(
        self, job: Job, role: AgentRole, manifest: AgentManifest
    ) -> str | None:
        if self._runs is None:
            return None
        input_refs = (job.checkpoint_ref,) if job.checkpoint_ref is not None else ()
        run = AgentRunStart(
            trace_id=job.trace_id or job.id,
            job_id=job.id,
            role=role.value,
            prompt_version=manifest.prompt_version,
            prompt_sha256=manifest.prompt_sha256,
            input_refs=input_refs,
        )
        return await run_sync(self._runs.begin_agent_run, run)

    async def _record_initial_provider_request(
        self, run_id: str | None, job: Job
    ) -> None:
        if run_id is None or self._runs is None or job.request_id is None:
            return
        await run_sync(self._runs.set_provider_request, run_id, job.request_id)

    async def _record_real_provider_request(
        self,
        run_id: str | None,
        lease: JobLease,
        real_request_id: str,
    ) -> None:
        try:
            if run_id is not None and self._runs is not None:
                await run_sync(self._runs.set_provider_request, run_id, real_request_id)
        except Exception as exc:  # noqa: BLE001 - request recording is best effort.
            exception_class, reason = classify_exception(exc)
            logger.warning(
                "specialist_provider_request_record_failed job_id=%s "
                "exception_class=%s reason=%s",
                lease.job_id,
                exception_class,
                reason,
            )

        def update() -> None:
            with self._scheduler.repository.transaction():
                current = self._scheduler.repository.get(lease.job_id)
                if current is None or current.state is not JobState.RUNNING:
                    return
                if (
                    current.lease_owner != lease.owner
                    or current.lease_epoch != lease.epoch
                ):
                    return
                if current.request_id == real_request_id:
                    return
                self._scheduler.repository.put(
                    replace(
                        current,
                        request_id=real_request_id,
                        updated_at=self._now(),
                    )
                )

        try:
            await run_sync(update)
        except Exception as exc:  # noqa: BLE001 - request recording is best effort.
            exception_class, reason = classify_exception(exc)
            logger.warning(
                "specialist_job_request_record_failed job_id=%s "
                "exception_class=%s reason=%s",
                lease.job_id,
                exception_class,
                reason,
            )

    async def _finish_run(
        self, run_id: str | None, result: RoleExecutionResult
    ) -> None:
        if run_id is None or self._runs is None:
            return
        if result.status is RoleExecutionStatus.FALLBACK or result.llm_failed:
            status = AgentRunStatus.FAILED
            sanitized = None
            error_code = result.error_code or (
                "llm_fallback"
                if result.status is RoleExecutionStatus.FALLBACK
                else "llm_failed"
            )
        elif result.status is RoleExecutionStatus.SUCCEEDED:
            status = AgentRunStatus.SUCCEEDED
            sanitized = result.sanitized_result
            error_code = None
        elif result.status in {
            RoleExecutionStatus.CANCELLED,
            RoleExecutionStatus.CANCEL_PENDING,
            RoleExecutionStatus.YIELDED,
        }:
            status = AgentRunStatus.CANCELLED
            sanitized = None
            error_code = result.error_code
        else:
            status = AgentRunStatus.FAILED
            sanitized = None
            error_code = result.error_code
        await run_sync(
            self._runs.finish_agent_run,
            run_id,
            status=status,
            sanitized_result=sanitized,
            error_code=error_code,
        )

    async def _execute_role(
        self,
        request: SpecialistRequest,
        kwargs: Mapping[str, Any],
    ) -> RoleExecutionResult:
        try:
            return await self._executor.execute(request, **kwargs)
        except asyncio.CancelledError:
            raise
        except LLMGatewayBusy:
            return _failed_result(request, "provider_busy")
        except ToolError as exc:
            return _failed_result(request, exc.code)
        except MCPServerUnavailable as exc:
            return _failed_result(request, exc.code)
        except IntegrationUnavailable:
            return _failed_result(request, "integration_unavailable")
        except Exception as exc:  # noqa: BLE001 - job boundary records failure safely.
            exception_class, reason = classify_exception(exc)
            logger.error(
                "specialist_execution_failed job_id=%s role=%s exception_class=%s "
                "reason=%s traceback=%s",
                request.intake.job_id,
                request.intake.role.value,
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )
            return _failed_result(request, "specialist_execution_error")

    async def _renew_loop(
        self,
        lease: JobLease,
        stop: asyncio.Event,
        lost: asyncio.Event,
    ) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=self._lease_renew_interval_seconds
                )
                return
            except TimeoutError:
                pass
            if stop.is_set():
                return
            try:
                await run_sync(self._scheduler.renew_lease, lease)
            except LeaseLost:
                lost.set()
                return
            except Exception as exc:  # noqa: BLE001 - lease renewal is retried.
                exception_class, reason = classify_exception(exc)
                logger.warning(
                    "specialist_lease_renew_failed job_id=%s exception_class=%s "
                    "reason=%s",
                    lease.job_id,
                    exception_class,
                    reason,
                )

    def _build_tool_bridge(
        self,
        manifest: AgentManifest,
        request: SpecialistRequest,
    ) -> RoleToolBridge | None:
        if self._tool_service is None:
            return None
        return RoleToolBridge(
            self._tool_service,
            manifest,
            request.intake,
            tool_classes=self._tool_classes,
            result_allowlists=self._result_allowlists,
            mode=self._principal_mode,
        )

    async def _execute_with_renewal(
        self,
        request: SpecialistRequest,
        lease: JobLease,
        run_id: str | None,
        *,
        manifest: AgentManifest,
    ) -> tuple[RoleExecutionResult, bool]:
        async def on_provider_request(real_request_id: str) -> None:
            await self._record_real_provider_request(run_id, lease, real_request_id)

        kwargs: dict[str, Any] = {"on_provider_request": on_provider_request}
        if self._should_yield is not None:
            kwargs["should_yield"] = self._should_yield
        try:
            tools = self._build_tool_bridge(manifest, request)
        except Exception as exc:  # noqa: BLE001 - job boundary records failure safely.
            exception_class, reason = classify_exception(exc)
            logger.error(
                "specialist_tool_bridge_failed job_id=%s role=%s exception_class=%s "
                "reason=%s traceback=%s",
                request.intake.job_id,
                request.intake.role.value,
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )
            return _failed_result(request, "tool_bridge_failed"), False
        if tools is not None:
            kwargs["tools"] = tools
        stop = asyncio.Event()
        lost = asyncio.Event()
        renewal = asyncio.create_task(self._renew_loop(lease, stop, lost))
        execute_task = asyncio.create_task(self._execute_role(request, kwargs))
        lost_task = asyncio.create_task(lost.wait())
        try:
            await asyncio.wait(
                {execute_task, lost_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if lost.is_set():
                execute_task.cancel()
                with suppress(asyncio.CancelledError):
                    await execute_task
                return _failed_result(request, "lease_lost"), True
            result = execute_task.result()
            return result, False
        except asyncio.CancelledError:
            execute_task.cancel()
            with suppress(asyncio.CancelledError):
                await execute_task
            raise
        finally:
            stop.set()
            lost_task.cancel()
            renewal.cancel()
            with suppress(asyncio.CancelledError):
                await lost_task
            with suppress(asyncio.CancelledError):
                await renewal

    async def _process(self, job: Job, lease: JobLease, role: AgentRole) -> bool:
        manifest = self._executor.registry.get(role)
        run_id = await self._begin_run(job, role, manifest)
        await self._record_initial_provider_request(run_id, job)
        current = await run_sync(self._scheduler.get, job.id)
        if current.state is JobState.CANCEL_PENDING:
            result = RoleExecutionResult(
                status=RoleExecutionStatus.CANCELLED,
                role=role,
                error_code="cancelled",
                usage=job.usage,
                checkpoint_ref=job.checkpoint_ref,
                cancel_confirmed=True,
            )
            lease_lost = False
        else:
            request = await self._build_request(job, role)
            result, lease_lost = await self._execute_with_renewal(
                request, lease, run_id, manifest=manifest
            )
        if lease_lost:
            await self._finish_run(run_id, result)
            return True
        try:
            await self._apply_result(job, lease, result, run_id)
        except LeaseLost:
            await self._finish_run(
                run_id,
                RoleExecutionResult(
                    status=RoleExecutionStatus.FAILED,
                    role=role,
                    error_code="lease_lost",
                    usage=result.usage,
                    checkpoint_ref=result.checkpoint_ref or job.checkpoint_ref,
                ),
            )
            raise
        await self._finish_run(run_id, result)
        return True

    async def _apply_result(
        self,
        job: Job,
        lease: JobLease,
        result: RoleExecutionResult,
        run_id: str | None,
    ) -> bool:
        if result.status in {
            RoleExecutionStatus.SUCCEEDED,
            RoleExecutionStatus.FALLBACK,
        }:
            await run_sync(
                self._scheduler.complete,
                lease,
                usage=result.usage,
                checkpoint_ref=result.checkpoint_ref,
                result_ref=f"agent-run:{run_id}" if run_id is not None else None,
            )
            return True

        if result.status is RoleExecutionStatus.PAUSED:
            checkpoint_ref = (
                result.checkpoint_ref
                or job.checkpoint_ref
                or f"role:{job.id}:{job.trace_id or job.id}"
            )
            await run_sync(
                self._scheduler.checkpoint,
                lease,
                checkpoint_ref=checkpoint_ref,
                usage=result.usage,
            )
            return True

        if result.status is RoleExecutionStatus.YIELDED:
            checkpoint_ref = (
                result.checkpoint_ref
                or job.checkpoint_ref
                or f"role:{job.id}:{job.trace_id or job.id}"
            )
            await run_sync(
                self._scheduler.yield_job,
                lease,
                checkpoint_ref=checkpoint_ref,
                usage=result.usage,
            )
            return True

        if result.status is RoleExecutionStatus.CANCELLED:
            current = await run_sync(self._scheduler.get, job.id)
            if current.state is JobState.RUNNING:
                try:
                    await run_sync(
                        self._scheduler.request_cancel,
                        job.id,
                        reason="cancelled",
                    )
                except JobConflict, JobUnavailable:
                    return True
            if current.state in {JobState.RUNNING, JobState.CANCEL_PENDING}:
                try:
                    await run_sync(self._scheduler.confirm_cancelled, lease)
                except JobUnavailable:
                    logger.warning(
                        "specialist_cancel_confirm_skipped job_id=%s",
                        job.id,
                    )
            return True

        if result.status is RoleExecutionStatus.CANCEL_PENDING:
            current = await run_sync(self._scheduler.get, job.id)
            if current.state is JobState.RUNNING:
                try:
                    await run_sync(
                        self._scheduler.request_cancel,
                        job.id,
                        reason="cancel_pending",
                    )
                except JobConflict, JobUnavailable:
                    return True
            return True

        error_code = result.error_code or "specialist_failed"
        retryable = error_code in RETRYABLE_ERROR_CODES
        await run_sync(
            self._scheduler.fail,
            lease,
            error_code=error_code,
            retryable=retryable,
            usage=result.usage,
        )
        return True


__all__ = [
    "RETRYABLE_ERROR_CODES",
    "UNSUPPORTED_JOB_KIND",
    "AgentRunRecorder",
    "SpecialistExecutor",
    "SpecialistWorker",
]
