"""Tests for ContextVar trace propagation and TraceCarrier (LOG-03)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from pda_logging import EventEnvelope, LogLevel
from pda_logging import context as context_module
from pda_logging.context import (
    TraceCarrier,
    bind_trace,
    child_span,
    clear_trace,
    create_task_with_context,
    get_trace,
    get_trace_dict,
    new_branch_id,
    new_span_id,
    new_trace_id,
    reset_trace,
    retry_span,
    run_in_branch,
    run_in_executor_with_context,
    spawn_branch,
    start_trace,
    to_thread_with_context,
    trace_scope,
)

TIMESTAMP = "2026-12-31T00:00:00Z"

ALL_FIELDS = (
    "trace_id",
    "turn_id",
    "job_id",
    "request_id",
    "span_id",
    "parent_span_id",
    "tool_call_id",
    "external_request_id",
    "attempt",
    "retry_index",
    "parallel_branch_id",
)


@pytest.fixture(autouse=True)
def _isolate_trace_context() -> Iterator[None]:
    clear_trace()
    yield
    clear_trace()


def _envelope(trace: dict[str, Any] | None) -> EventEnvelope:
    return EventEnvelope(
        timestamp=TIMESTAMP,
        level=LogLevel.INFO,
        component="api",
        trace=trace,
        event="test.event",
        message="test",
        outcome="ok",
    )


def _current() -> TraceCarrier:
    carrier = get_trace()
    assert carrier is not None
    return carrier


def test_module_docstring_documents_inheritance_and_non_fabrication() -> None:
    doc = context_module.__doc__ or ""
    assert "ID inheritance rules" in doc
    assert "Non-fabrication rules" in doc
    assert '"-"' in doc


def test_trace_carrier_field_order_matches_field_names_constant() -> None:
    assert tuple(TraceCarrier.__dataclass_fields__) == ALL_FIELDS
    assert context_module._FIELD_NAMES == ALL_FIELDS


def test_trace_carrier_defaults_are_none_and_slots_frozen() -> None:
    carrier = TraceCarrier()
    for name in ALL_FIELDS:
        assert getattr(carrier, name) is None
    assert not hasattr(carrier, "__dict__")
    assert carrier.to_dict() == {}
    assert carrier.to_dict(omit_none=False) == dict.fromkeys(ALL_FIELDS)
    assert tuple(carrier.to_dict(omit_none=False)) == ALL_FIELDS

    attr_name = "trace_id"
    with pytest.raises(FrozenInstanceError):
        setattr(carrier, attr_name, "mutated")


def test_trace_carrier_with_updates_returns_copy_and_validates() -> None:
    original = TraceCarrier(trace_id="trace-1", span_id="span-1")
    updated = original.with_updates(job_id="job-1", attempt=0)
    assert updated is not original
    assert updated.trace_id == "trace-1"
    assert updated.span_id == "span-1"
    assert updated.job_id == "job-1"
    assert updated.attempt == 0
    assert original.job_id is None
    assert original.attempt is None

    cleared = updated.with_updates(job_id=None)
    assert cleared.job_id is None
    assert "job_id" not in cleared.to_dict()

    with pytest.raises(TypeError):
        original.with_updates(not_a_field="x")

    with pytest.raises(ValueError):
        TraceCarrier(trace_id="")
    with pytest.raises(ValueError):
        TraceCarrier(job_id="   ")
    bad_request_id: Any = 123
    with pytest.raises(ValueError):
        TraceCarrier(request_id=bad_request_id)
    with pytest.raises(ValueError):
        TraceCarrier(attempt=True)
    with pytest.raises(ValueError):
        TraceCarrier(retry_index=-1)


def test_id_generators_are_unique_non_empty_and_not_placeholders() -> None:
    trace_ids = {new_trace_id() for _ in range(50)}
    span_ids = {new_span_id() for _ in range(50)}
    branch_ids = {new_branch_id() for _ in range(50)}
    assert len(trace_ids) == 50
    assert len(span_ids) == 50
    assert len(branch_ids) == 50
    for value in trace_ids | span_ids | branch_ids:
        assert isinstance(value, str)
        assert value.strip()
        assert value != "-"


def test_bind_get_reset_and_clear_trace() -> None:
    assert get_trace() is None
    assert get_trace_dict() is None

    carrier = start_trace(request_id="req-1")
    token = bind_trace(carrier)
    assert get_trace() is carrier
    assert get_trace_dict() == carrier.to_dict()
    reset_trace(token)
    assert get_trace() is None

    bind_trace(carrier)
    clear_trace()
    assert get_trace() is None

    bad_carrier: Any = "not-a-carrier"
    with pytest.raises(TypeError):
        bind_trace(bad_carrier)


def test_trace_scope_binds_merges_and_restores() -> None:
    carrier = start_trace(request_id="req-1")
    with trace_scope(carrier) as scoped:
        assert scoped is carrier
        assert get_trace() is carrier
    assert get_trace() is None

    with trace_scope(carrier, turn_id="turn-1") as merged:
        assert merged.trace_id == carrier.trace_id
        assert merged.span_id == carrier.span_id
        assert merged.request_id == "req-1"
        assert merged.turn_id == "turn-1"

    with trace_scope(start_trace(request_id="req-1")):
        parent = get_trace()
        assert parent is not None
        with trace_scope(turn_id="turn-1", job_id="job-1") as child:
            assert child.trace_id == parent.trace_id
            assert child.span_id == parent.span_id
            assert child.request_id == "req-1"
            assert child.turn_id == "turn-1"
            assert child.job_id == "job-1"
        assert get_trace() is parent
        assert _current().turn_id is None
    assert get_trace() is None


def test_trace_scope_restores_on_exception_and_handles_missing_trace() -> None:
    with pytest.raises(ValueError), trace_scope():
        pass

    with trace_scope(job_id="job-1") as scoped:
        assert scoped.trace_id is None
        assert scoped.span_id is None
        assert scoped.job_id == "job-1"
        assert scoped.to_dict() == {"job_id": "job-1"}

    carrier = start_trace(turn_id="turn-1")
    with trace_scope(carrier):
        with (
            pytest.raises(RuntimeError, match="boom"),
            trace_scope(job_id="job-2"),
        ):
            assert _current().job_id == "job-2"
            raise RuntimeError("boom")
        assert get_trace() is carrier

    bad_carrier: Any = "not-a-carrier"
    with pytest.raises(TypeError), trace_scope(bad_carrier):
        pass


def test_start_trace_issues_only_missing_ids_and_does_not_bind() -> None:
    carrier = start_trace(request_id="req-1")
    assert carrier.trace_id is not None
    assert carrier.span_id is not None
    assert carrier.trace_id != carrier.span_id
    assert carrier.request_id == "req-1"
    for name in (
        "turn_id",
        "job_id",
        "parent_span_id",
        "tool_call_id",
        "external_request_id",
        "attempt",
        "retry_index",
        "parallel_branch_id",
    ):
        assert getattr(carrier, name) is None

    assert set(carrier.to_dict()) == {"trace_id", "span_id", "request_id"}
    assert "-" not in carrier.to_dict().values()
    assert get_trace() is None

    supplied = start_trace(trace_id="trace-x", span_id="span-x", job_id="job-x")
    assert supplied.trace_id == "trace-x"
    assert supplied.span_id == "span-x"
    assert supplied.job_id == "job-x"
    assert supplied.turn_id is None
    assert "turn_id" not in supplied.to_dict()

    explicit_none = start_trace(job_id=None, tool_call_id=None)
    assert explicit_none.job_id is None
    assert explicit_none.tool_call_id is None
    assert explicit_none.trace_id is not None
    assert explicit_none.span_id is not None

    with pytest.raises(TypeError):
        start_trace(unknown_id="x")


def test_child_span_inherits_context_and_assigns_fresh_span() -> None:
    parent = start_trace(turn_id="turn-1", job_id="job-1", request_id="req-1")
    with trace_scope(parent):
        with child_span(tool_call_id="tool-1") as child:
            assert child.trace_id == parent.trace_id
            assert child.span_id is not None
            assert child.span_id != parent.span_id
            assert child.parent_span_id == parent.span_id
            assert child.turn_id == "turn-1"
            assert child.job_id == "job-1"
            assert child.request_id == "req-1"
            assert child.tool_call_id == "tool-1"
            assert get_trace() is child

            with child_span() as grandchild:
                assert grandchild.trace_id == parent.trace_id
                assert grandchild.parent_span_id == child.span_id
                assert grandchild.span_id not in {parent.span_id, child.span_id}
                assert grandchild.tool_call_id == "tool-1"

        assert get_trace() is parent

        with pytest.raises(RuntimeError, match="boom"), child_span():
            raise RuntimeError("boom")
        assert get_trace() is parent
    assert get_trace() is None


def test_child_span_does_not_fabricate_or_allow_span_overrides() -> None:
    parent = TraceCarrier(trace_id="trace-1", request_id="req-1")
    with trace_scope(parent):
        with child_span() as child:
            assert child.trace_id == "trace-1"
            assert child.parent_span_id is None
            assert child.span_id is not None
            for name in (
                "turn_id",
                "job_id",
                "tool_call_id",
                "external_request_id",
                "attempt",
                "retry_index",
                "parallel_branch_id",
            ):
                assert getattr(child, name) is None
            assert set(child.to_dict()) == {
                "trace_id",
                "span_id",
                "request_id",
            }

        for reserved in ("trace_id", "span_id", "parent_span_id"):
            with pytest.raises(ValueError), child_span(
                **{reserved: "override"}
            ):
                pass

    with pytest.raises(RuntimeError), child_span():
        pass


def test_retry_span_keeps_turn_and_trace_with_fresh_span() -> None:
    parent = start_trace(turn_id="turn-1", request_id="req-1", attempt=0)
    with trace_scope(parent):
        with retry_span(1) as retry:
            assert retry.trace_id == parent.trace_id
            assert retry.turn_id == "turn-1"
            assert retry.span_id is not None
            assert retry.span_id != parent.span_id
            assert retry.parent_span_id == parent.span_id
            assert retry.retry_index == 1
            assert retry.attempt == 0
            assert retry.request_id == "req-1"
            assert get_trace() is retry

            with retry_span(2, attempt=1, tool_call_id="tool-1") as retry2:
                assert retry2.trace_id == parent.trace_id
                assert retry2.turn_id == "turn-1"
                assert retry2.span_id not in {parent.span_id, retry.span_id}
                assert retry2.parent_span_id == retry.span_id
                assert retry2.retry_index == 2
                assert retry2.attempt == 1
                assert retry2.tool_call_id == "tool-1"

            assert get_trace() is retry

        assert get_trace() is parent
    assert get_trace() is None


def test_retry_span_does_not_fabricate_missing_ids_and_validates() -> None:
    parent = start_trace(turn_id="turn-1")
    with trace_scope(parent):
        with retry_span(0) as retry:
            assert retry.attempt is None
            assert retry.retry_index == 0
            assert retry.turn_id == "turn-1"
            assert retry.trace_id == parent.trace_id
            for name in (
                "job_id",
                "tool_call_id",
                "external_request_id",
                "parallel_branch_id",
            ):
                assert getattr(retry, name) is None
            assert set(retry.to_dict()) == {
                "trace_id",
                "turn_id",
                "span_id",
                "parent_span_id",
                "retry_index",
            }

        bad_indices: tuple[Any, ...] = (-1, True, "1", None)
        for bad_index in bad_indices:
            with pytest.raises(ValueError), retry_span(bad_index):
                pass

        bad_attempts: tuple[Any, ...] = (-1, True, "1")
        for bad_attempt in bad_attempts:
            with pytest.raises(ValueError), retry_span(1, attempt=bad_attempt):
                pass

        for reserved in ("trace_id", "turn_id", "span_id", "parent_span_id"):
            overrides: dict[str, Any] = {reserved: "override"}
            with pytest.raises(ValueError), retry_span(1, **overrides):
                pass

    with pytest.raises(RuntimeError), retry_span(1):
        pass


def test_spawn_branch_shares_trace_and_isolates_branch_state() -> None:
    parent = start_trace(turn_id="turn-1", request_id="req-1")
    with trace_scope(parent):
        ctx_a, branch_a = spawn_branch(tool_call_id="tool-a")
        ctx_b, branch_b = spawn_branch(tool_call_id="tool-b")

        assert branch_a.trace_id == parent.trace_id
        assert branch_b.trace_id == parent.trace_id
        assert branch_a.span_id is not None
        assert branch_b.span_id is not None
        assert len({parent.span_id, branch_a.span_id, branch_b.span_id}) == 3
        assert branch_a.parent_span_id == parent.span_id
        assert branch_b.parent_span_id == parent.span_id
        assert branch_a.parallel_branch_id is not None
        assert branch_b.parallel_branch_id is not None
        assert branch_a.parallel_branch_id != branch_b.parallel_branch_id
        assert branch_a.turn_id == "turn-1"
        assert branch_b.turn_id == "turn-1"
        assert branch_a.request_id == "req-1"
        assert branch_b.request_id == "req-1"
        assert branch_a.tool_call_id == "tool-a"
        assert branch_b.tool_call_id == "tool-b"

        assert ctx_a.run(get_trace) == branch_a
        assert ctx_b.run(get_trace) == branch_b
        assert get_trace() is parent

        def mutate_and_clear() -> TraceCarrier | None:
            with trace_scope(job_id="branch-job"):
                mutated = get_trace()
                assert mutated is not None
                assert mutated.job_id == "branch-job"
                assert mutated.trace_id == parent.trace_id
            clear_trace()
            return get_trace()

        assert ctx_a.run(mutate_and_clear) is None
        assert ctx_b.run(get_trace) == branch_b
        assert get_trace() is parent

        def fail() -> None:
            with trace_scope(job_id="failing-branch"):
                raise RuntimeError("branch failed")

        with pytest.raises(RuntimeError, match="branch failed"):
            ctx_b.run(fail)
        assert ctx_a.run(get_trace) is None
        assert get_trace() is parent

        # Branch updates still cannot override shared or branch-owned IDs.
        for reserved in (
            "trace_id",
            "span_id",
            "parent_span_id",
            "parallel_branch_id",
        ):
            with pytest.raises(ValueError):
                spawn_branch(**{reserved: "override"})

    with pytest.raises(RuntimeError):
        spawn_branch()


def test_run_in_branch_is_isolated_and_restores_parent() -> None:
    parent = start_trace(turn_id="turn-1")
    with trace_scope(parent):
        observed: list[TraceCarrier | None] = []

        def work() -> str:
            carrier = get_trace()
            observed.append(carrier)
            with trace_scope(job_id="branch-job"):
                assert _current().job_id == "branch-job"
            return "done"

        assert run_in_branch(work) == "done"
        branch = observed[0]
        assert branch is not None
        assert branch.trace_id == parent.trace_id
        assert branch.span_id != parent.span_id
        assert branch.parent_span_id == parent.span_id
        assert branch.parallel_branch_id is not None
        assert branch.turn_id == "turn-1"
        assert branch.job_id is None
        assert get_trace() is parent

        def fail() -> None:
            raise RuntimeError("branch boom")

        with pytest.raises(RuntimeError, match="branch boom"):
            run_in_branch(fail)
        assert get_trace() is parent


def test_asyncio_create_task_receives_explicit_context_copy() -> None:
    async def scenario() -> None:
        parent = start_trace(turn_id="turn-1")
        with trace_scope(parent):
            ctx, branch = spawn_branch(tool_call_id="tool-1")

            async def read_trace() -> TraceCarrier | None:
                return get_trace()

            async def mutate() -> TraceCarrier | None:
                with trace_scope(job_id="task-job"):
                    mutated = get_trace()
                    assert mutated is not None
                    assert mutated.job_id == "task-job"
                return get_trace()

            task = asyncio.create_task(read_trace(), context=ctx)
            assert await task == branch

            copied = copy_context()
            task_from_copy = asyncio.create_task(read_trace(), context=copied)
            assert await task_from_copy is parent

            task_mutating = asyncio.create_task(mutate(), context=copy_context())
            assert await task_mutating is parent

            task_mutating_branch = asyncio.create_task(
                mutate(), context=ctx
            )
            assert await task_mutating_branch == branch

            assert get_trace() is parent

    asyncio.run(scenario())


def test_create_task_with_context_propagates_and_isolates_cancellation() -> None:
    async def scenario() -> None:
        parent = start_trace(turn_id="turn-1", request_id="req-1")
        with trace_scope(parent):
            seen: dict[str, TraceCarrier | None] = {}
            gate = asyncio.Event()

            async def worker(key: str, wait_for_gate: bool) -> TraceCarrier | None:
                seen[key] = get_trace()
                if wait_for_gate:
                    await gate.wait()
                else:
                    await asyncio.Event().wait()
                return get_trace()

            cancelled_task = create_task_with_context(
                worker("cancelled", wait_for_gate=False),
                name="cancelled-branch",
                tool_call_id="tool-cancelled",
            )
            sibling_task = create_task_with_context(
                worker("sibling", wait_for_gate=True),
                name="sibling-branch",
                tool_call_id="tool-sibling",
            )

            await asyncio.sleep(0)
            cancelled_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled_task

            gate.set()
            sibling_result = await sibling_task

            cancelled_branch = seen["cancelled"]
            sibling_branch = seen["sibling"]
            assert cancelled_branch is not None
            assert sibling_branch is not None
            assert sibling_result == sibling_branch

            assert cancelled_branch.trace_id == parent.trace_id
            assert sibling_branch.trace_id == parent.trace_id
            assert cancelled_branch.span_id != parent.span_id
            assert sibling_branch.span_id != parent.span_id
            assert cancelled_branch.span_id != sibling_branch.span_id
            assert (
                cancelled_branch.parallel_branch_id
                != sibling_branch.parallel_branch_id
            )
            assert cancelled_branch.parent_span_id == parent.span_id
            assert sibling_branch.parent_span_id == parent.span_id
            assert cancelled_branch.turn_id == "turn-1"
            assert sibling_branch.turn_id == "turn-1"
            assert cancelled_branch.tool_call_id == "tool-cancelled"
            assert sibling_branch.tool_call_id == "tool-sibling"
            assert cancelled_task.cancelled()
            assert not sibling_task.cancelled()
            assert get_trace() is parent

    asyncio.run(scenario())


def test_create_task_with_context_sibling_isolation_on_branch_exception() -> None:
    async def scenario() -> None:
        parent = start_trace(turn_id="turn-1", request_id="req-1")
        with trace_scope(parent):
            observed: dict[str, TraceCarrier | None] = {}
            sibling_release = asyncio.Event()

            async def failing() -> None:
                observed["failing"] = get_trace()
                nested_ctx, nested_branch = spawn_branch(tool_call_id="nested")
                observed["nested"] = nested_ctx.run(get_trace)
                assert nested_branch.tool_call_id == "nested"
                with trace_scope(job_id="failing-job"):
                    observed["failing_scoped"] = get_trace()
                raise RuntimeError("branch boom")

            async def sibling() -> TraceCarrier | None:
                observed["sibling_before"] = get_trace()
                with trace_scope(job_id="sibling-job"):
                    observed["sibling_scoped"] = get_trace()
                await sibling_release.wait()
                observed["sibling_after"] = get_trace()
                return get_trace()

            failing_task = create_task_with_context(
                failing(),
                name="failing-branch",
                tool_call_id="tool-failing",
            )
            sibling_task = create_task_with_context(
                sibling(),
                name="sibling-branch",
                tool_call_id="tool-sibling",
            )

            with pytest.raises(RuntimeError, match="branch boom"):
                await failing_task
            assert failing_task.done()
            assert not failing_task.cancelled()

            sibling_release.set()
            sibling_result = await sibling_task

            failing_branch = observed["failing"]
            nested_branch = observed["nested"]
            sibling_before = observed["sibling_before"]
            sibling_scoped = observed["sibling_scoped"]
            sibling_after = observed["sibling_after"]
            assert failing_branch is not None
            assert nested_branch is not None
            assert sibling_before is not None
            assert sibling_scoped is not None

            assert failing_branch.trace_id == parent.trace_id
            assert failing_branch.span_id != parent.span_id
            assert failing_branch.parent_span_id == parent.span_id
            assert failing_branch.parallel_branch_id is not None
            assert failing_branch.tool_call_id == "tool-failing"

            # Nested branch extends the failing branch, not the parent.
            assert nested_branch.trace_id == parent.trace_id
            assert nested_branch.parent_span_id == failing_branch.span_id
            assert nested_branch.span_id not in {
                parent.span_id,
                failing_branch.span_id,
            }
            assert nested_branch.parallel_branch_id is not None
            assert (
                nested_branch.parallel_branch_id
                != failing_branch.parallel_branch_id
            )
            assert nested_branch.turn_id == "turn-1"
            assert nested_branch.request_id == "req-1"

            # The failing branch's scoped mutation did not leak anywhere.
            failing_scoped = observed["failing_scoped"]
            assert failing_scoped is not None
            assert failing_scoped.job_id == "failing-job"
            assert failing_scoped.parallel_branch_id == (
                failing_branch.parallel_branch_id
            )

            # Sibling context is untouched by the failure and its own scope
            # mutation is restored before the sibling returns.
            assert sibling_result is sibling_before
            assert sibling_before.trace_id == parent.trace_id
            assert sibling_before.span_id not in {
                parent.span_id,
                failing_branch.span_id,
                nested_branch.span_id,
            }
            assert sibling_before.parent_span_id == parent.span_id
            assert sibling_before.parallel_branch_id is not None
            assert sibling_before.parallel_branch_id not in {
                failing_branch.parallel_branch_id,
                nested_branch.parallel_branch_id,
            }
            assert sibling_before.tool_call_id == "tool-sibling"
            assert sibling_before.job_id is None
            assert sibling_scoped is not None
            assert sibling_scoped.job_id == "sibling-job"
            assert sibling_after is sibling_before
            assert sibling_after.job_id is None
            assert get_trace() is parent

    asyncio.run(scenario())


def test_to_thread_and_executor_helpers_preserve_caller_carrier() -> None:
    async def scenario() -> None:
        def work() -> TraceCarrier | None:
            carrier = get_trace()
            with trace_scope(job_id="thread-job"):
                assert _current().job_id == "thread-job"
            return carrier

        # Non-branch offloads do not require an active trace.
        assert await to_thread_with_context(work) is None
        assert await run_in_executor_with_context(None, work) is None

        parent = start_trace(turn_id="turn-1")
        with trace_scope(parent):
            observed = await to_thread_with_context(work)
            assert observed is parent
            assert observed.span_id == parent.span_id
            assert observed.parallel_branch_id is None
            assert observed.job_id is None
            assert get_trace() is parent

            executor_observed = await run_in_executor_with_context(None, work)
            assert executor_observed is parent
            assert executor_observed.span_id == parent.span_id
            assert executor_observed.parallel_branch_id is None
            assert get_trace() is parent

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool_observed = await run_in_executor_with_context(pool, work)
                assert pool_observed is parent
                assert pool_observed.span_id == parent.span_id
                assert pool_observed.parallel_branch_id is None
                assert get_trace() is parent

                def fail() -> None:
                    raise RuntimeError("executor boom")

                with pytest.raises(RuntimeError, match="executor boom"):
                    await run_in_executor_with_context(pool, fail)
                assert get_trace() is parent

            # A caller already inside a branch keeps its exact branch carrier.
            ctx, branch = spawn_branch(tool_call_id="tool-thread")
            assert ctx.run(get_trace) == branch
            with trace_scope(branch):
                branch_observed = await to_thread_with_context(work)
                assert branch_observed is branch
                assert branch_observed.span_id == branch.span_id
                assert (
                    branch_observed.parallel_branch_id
                    == branch.parallel_branch_id
                )
                assert branch_observed.tool_call_id == "tool-thread"
                executor_branch_observed = await run_in_executor_with_context(
                    None, work
                )
                assert executor_branch_observed is branch
                assert (
                    executor_branch_observed.parallel_branch_id
                    == branch.parallel_branch_id
                )
                assert get_trace() is branch
            assert get_trace() is parent

            # Explicit branch context run through a thread still works.
            explicit = await asyncio.to_thread(ctx.run, work)
            assert explicit == branch
            assert get_trace() is parent

    asyncio.run(scenario())


def test_threading_thread_and_thread_pool_receive_copied_context() -> None:
    parent = start_trace(turn_id="turn-1")
    with trace_scope(parent):
        ctx, branch = spawn_branch(tool_call_id="tool-thread")
        results: list[TraceCarrier | None] = []

        def target() -> None:
            results.append(ctx.run(get_trace))

        thread = threading.Thread(target=target)
        thread.start()
        thread.join()
        assert results == [branch]
        assert get_trace() is parent

        def work() -> TraceCarrier | None:
            carrier = get_trace()
            with trace_scope(job_id="pool-job"):
                assert _current().job_id == "pool-job"
            return carrier

        contexts = [spawn_branch()[0] for _ in range(2)]
        branches = [ctx.run(get_trace) for ctx in contexts]
        expected_branches = [item for item in branches if item is not None]
        assert len(expected_branches) == 2
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(ctx.run, work) for ctx in contexts]
            observed = [future.result() for future in futures]

        assert observed == branches
        observed_branches = [item for item in observed if item is not None]
        assert len(observed_branches) == 2
        assert {item.span_id for item in observed_branches} == {
            item.span_id for item in expected_branches
        }
        assert (
            observed_branches[0].parallel_branch_id
            != observed_branches[1].parallel_branch_id
        )
        assert get_trace() is parent

    assert get_trace() is None


def test_missing_ids_are_never_fabricated_or_copied_between_fields() -> None:
    carrier = start_trace(request_id="req-1")
    with trace_scope(carrier), child_span() as child:
        assert child.request_id == "req-1"
        for name in (
            "turn_id",
            "job_id",
            "tool_call_id",
            "external_request_id",
            "parallel_branch_id",
        ):
            assert getattr(child, name) is None
            assert name not in child.to_dict()
        assert child.attempt is None
        assert child.retry_index is None
        assert "attempt" not in child.to_dict()
        assert "retry_index" not in child.to_dict()
        assert child.to_dict(omit_none=False)["job_id"] is None
        assert "-" not in child.to_dict().values()
        assert child.to_dict()["request_id"] == "req-1"

    with trace_scope(carrier):
        ctx, branch = spawn_branch()
        assert branch.trace_id == carrier.trace_id
        assert branch.job_id is None
        assert branch.turn_id is None
        assert branch.tool_call_id is None
        assert branch.external_request_id is None
        assert branch.request_id == "req-1"
        assert branch.parallel_branch_id is not None
        assert ctx.run(get_trace) == branch
        assert "-" not in branch.to_dict().values()

    with trace_scope(carrier), retry_span(0) as retry:
        assert retry.trace_id == carrier.trace_id
        assert retry.turn_id is None
        assert retry.job_id is None
        assert retry.tool_call_id is None
        assert retry.external_request_id is None
        assert retry.attempt is None
        assert retry.parallel_branch_id is None
        assert "job_id" not in retry.to_dict()
        assert "attempt" not in retry.to_dict()
        assert "-" not in retry.to_dict().values()

    no_ids = TraceCarrier()
    assert no_ids.to_dict() == {}
    assert all(value is None for value in no_ids.to_dict(omit_none=False).values())
    assert "-" not in no_ids.to_dict(omit_none=False).values()


def test_to_dict_is_a_fresh_snapshot_and_integrates_with_event_envelope() -> None:
    carrier = start_trace(turn_id="turn-1", request_id="req-1")
    snapshot = carrier.to_dict()
    snapshot["trace_id"] = "mutated"
    assert carrier.trace_id != "mutated"

    with trace_scope(carrier):
        envelope = _envelope(get_trace_dict())

    assert envelope.trace == carrier.to_dict()
    assert envelope.trace is not None
    assert "job_id" not in envelope.trace
    assert "tool_call_id" not in envelope.trace
    assert envelope.to_dict()["trace"] == carrier.to_dict()

    parsed = json.loads(envelope.to_json())
    assert parsed["trace"] == carrier.to_dict()
    assert EventEnvelope.from_dict(envelope.to_dict()) == envelope

    empty = _envelope(get_trace_dict())
    assert empty.trace is None
    assert empty.to_dict()["trace"] is None


def test_spawn_branch_requires_trace_and_helpers_require_trace() -> None:
    with pytest.raises(RuntimeError):
        spawn_branch()
    with pytest.raises(RuntimeError), child_span():
        pass
    with pytest.raises(RuntimeError), retry_span(0):
        pass

    def work() -> None:
        pass

    with pytest.raises(RuntimeError):
        run_in_branch(work)

    async def scenario() -> None:
        async def coro() -> None:
            pass

        coroutine = coro()
        try:
            with pytest.raises(RuntimeError):
                create_task_with_context(coroutine)
        finally:
            coroutine.close()

        # Non-branch offloads copy the unbound context instead of failing.
        def read() -> TraceCarrier | None:
            return get_trace()

        assert await to_thread_with_context(read) is None
        assert await run_in_executor_with_context(None, read) is None

    asyncio.run(scenario())


def test_helpers_propagate_exceptions_without_leaking_context() -> None:
    parent = start_trace(turn_id="turn-1")
    with trace_scope(parent):

        def fail() -> None:
            raise ValueError("sync failure")

        with pytest.raises(ValueError, match="sync failure"):
            run_in_branch(fail)
        assert get_trace() is parent

    async def scenario() -> None:
        with trace_scope(parent):

            async def fail_async() -> None:
                raise ValueError("async failure")

            task = create_task_with_context(fail_async())
            with pytest.raises(ValueError, match="async failure"):
                await task
            assert get_trace() is parent

            def fail_thread() -> None:
                raise ValueError("thread failure")

            with pytest.raises(ValueError, match="thread failure"):
                await to_thread_with_context(fail_thread)
            assert get_trace() is parent

            with pytest.raises(ValueError, match="thread failure"):
                await run_in_executor_with_context(None, fail_thread)
            assert get_trace() is parent

    asyncio.run(scenario())


def test_callable_typing_smoke() -> None:
    callback: Callable[[], int] = lambda: 42
    with trace_scope(start_trace()):
        assert run_in_branch(callback) == 42
