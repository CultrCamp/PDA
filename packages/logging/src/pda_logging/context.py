"""Context propagation with ``ContextVar`` and ``TraceCarrier`` (LOG-03).

Request, turn, job, tool call, provider request and parallel branch execution
context is carried exclusively in a :class:`contextvars.ContextVar`. No
implicit module globals or thread-local storage hold trace state, so context is
visible only inside the task, thread, or copied :class:`contextvars.Context`
where it was explicitly bound.

ID inheritance rules
--------------------

* :func:`start_trace` issues a new ``trace_id`` and ``span_id`` when the caller
  did not supply them. It never fills in ``turn_id``, ``job_id``,
  ``request_id``, ``tool_call_id``, ``external_request_id``, ``attempt``,
  ``retry_index`` or ``parallel_branch_id``.
* :func:`child_span` keeps the current ``trace_id`` and all existing non-span
  context (for example ``turn_id``, ``job_id``, ``request_id``), sets
  ``parent_span_id`` to the current ``span_id`` and issues a new ``span_id``.
* :func:`retry_span` issues a new ``span_id`` while keeping the current
  ``trace_id`` and ``turn_id``, and records ``retry_index`` (and optionally
  ``attempt``).
* :func:`spawn_branch` copies the current context, issues an independent
  ``span_id`` and ``parallel_branch_id``, and shares the parent ``trace_id``.
  Each branch has its own copied context, so cancellation, failure, or context
  mutation in one branch never pollutes siblings or the parent. Callers must
  call :func:`spawn_branch` once per parallel branch; a single returned
  :class:`contextvars.Context` is not reused concurrently across threads or
  tasks.
* :func:`to_thread_with_context` and :func:`run_in_executor_with_context`
  offload a single callable to a worker thread and copy the caller's context
  as-is: ``trace_id``, ``span_id`` and ``parallel_branch_id`` stay unchanged
  and no ``parallel_branch_id`` is created for non-branch offloads. Use
  :func:`spawn_branch` (or :func:`run_in_branch`) when a parallel branch is
  intended.
* :func:`trace_scope` binds a carrier, or merges updates onto the current
  carrier, and restores the previous binding on exit.

Non-fabrication rules
---------------------

Fields are populated only when the value actually exists for the execution.
Missing IDs stay ``None`` and are omitted by :meth:`TraceCarrier.to_dict` by
default. This module never copies one ID into another field, never invents a
placeholder string such as ``"-"``, and never creates an ID for a resource that
has not been created (for example, an API request that has no job yet has no
``job_id``). ``parallel_branch_id`` is only assigned by :func:`spawn_branch`.
"""

from __future__ import annotations

import asyncio
import functools
import secrets
import uuid
from collections.abc import Callable, Coroutine, Generator
from concurrent.futures import Executor
from contextlib import AbstractContextManager, contextmanager
from contextvars import Context, ContextVar, Token, copy_context
from dataclasses import dataclass, replace
from typing import Any, cast

__all__ = [
    "TraceCarrier",
    "bind_trace",
    "child_span",
    "clear_trace",
    "create_task_with_context",
    "get_trace",
    "get_trace_dict",
    "new_branch_id",
    "new_span_id",
    "new_trace_id",
    "reset_trace",
    "retry_span",
    "run_in_branch",
    "run_in_executor_with_context",
    "spawn_branch",
    "start_trace",
    "to_thread_with_context",
    "trace_scope",
]

_ID_FIELDS: tuple[str, ...] = (
    "trace_id",
    "turn_id",
    "job_id",
    "request_id",
    "span_id",
    "parent_span_id",
    "tool_call_id",
    "external_request_id",
    "parallel_branch_id",
)
_COUNTER_FIELDS: tuple[str, ...] = ("attempt", "retry_index")
_FIELD_NAMES: tuple[str, ...] = (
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

_TRACE: ContextVar[TraceCarrier | None] = ContextVar(
    "pda_logging_trace",
    default=None,
)


def _validate_counter(name: str, value: object, *, allow_none: bool) -> None:
    if value is None:
        if allow_none:
            return
        raise ValueError(f"{name} must be a non-negative integer")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        if allow_none:
            raise ValueError(f"{name} must be a non-negative integer or None")
        raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class TraceCarrier:
    """Immutable execution context snapshot for structured logs and audit.

    Every field is optional and defaults to ``None``. A field is set only when
    the corresponding ID or counter actually exists for the current execution;
    missing values are never fabricated, copied from another field, or replaced
    with placeholder strings. :meth:`to_dict` produces the mapping stored in
    ``EventEnvelope.trace``.
    """

    trace_id: str | None = None
    turn_id: str | None = None
    job_id: str | None = None
    request_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    tool_call_id: str | None = None
    external_request_id: str | None = None
    attempt: int | None = None
    retry_index: int | None = None
    parallel_branch_id: str | None = None

    def __post_init__(self) -> None:
        for name in _ID_FIELDS:
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or not value.strip()
            ):
                raise ValueError(f"{name} must be a non-empty string or None")
        for name in _COUNTER_FIELDS:
            _validate_counter(name, getattr(self, name), allow_none=True)

    def to_dict(self, *, omit_none: bool = True) -> dict[str, Any]:
        """Return a fresh mapping suitable for ``EventEnvelope.trace``.

        With ``omit_none=True`` (the default), fields whose value is ``None``
        are omitted. With ``omit_none=False``, every field is included and
        missing values appear as ``None``. No field is ever filled with a
        fabricated or borrowed value.
        """

        result: dict[str, Any] = {}
        for name in _FIELD_NAMES:
            value = getattr(self, name)
            if omit_none and value is None:
                continue
            result[name] = value
        return result

    def with_updates(self, **updates: Any) -> TraceCarrier:
        """Return a copy with ``updates`` applied.

        Unknown field names raise :class:`TypeError`. Passing ``None``
        explicitly clears a field; omitted fields are preserved unchanged.
        """

        unknown = sorted(set(updates) - set(_FIELD_NAMES))
        if unknown:
            raise TypeError(
                f"unknown TraceCarrier fields: {', '.join(unknown)}"
            )
        return replace(self, **updates)


def new_trace_id() -> str:
    """Return a new opaque trace identifier."""

    return uuid.uuid4().hex


def new_span_id() -> str:
    """Return a new opaque span identifier."""

    return uuid.uuid4().hex


def new_branch_id() -> str:
    """Return a new opaque parallel branch identifier."""

    return secrets.token_hex(8)


def get_trace() -> TraceCarrier | None:
    """Return the active :class:`TraceCarrier`, or ``None`` if unbound."""

    return _TRACE.get()


def get_trace_dict() -> dict[str, Any] | None:
    """Return the active carrier as a fresh envelope mapping, or ``None``."""

    carrier = _TRACE.get()
    if carrier is None:
        return None
    return carrier.to_dict()


def bind_trace(carrier: TraceCarrier) -> Token[TraceCarrier | None]:
    """Bind ``carrier`` in the current context and return the reset token."""

    if not isinstance(carrier, TraceCarrier):
        raise TypeError("carrier must be a TraceCarrier")
    return _TRACE.set(carrier)


def reset_trace(token: Token[TraceCarrier | None]) -> None:
    """Restore the binding that preceded the matching :func:`bind_trace`."""

    _TRACE.reset(token)


def clear_trace() -> None:
    """Unbind the active carrier in the current context."""

    _TRACE.set(None)


def trace_scope(
    carrier: TraceCarrier | None = None,
    **updates: Any,
) -> AbstractContextManager[TraceCarrier]:
    """Bind a carrier or merge updates onto the active trace, then restore.

    * ``trace_scope(carrier)`` binds ``carrier`` (optionally with ``updates``
      merged onto it).
    * ``trace_scope(**updates)`` merges ``updates`` onto the active carrier.
      If no trace is active, the updates form a new carrier without inventing
      any fields that were not passed.
    * ``trace_scope()`` re-binds the active carrier as a no-op scope and raises
      :class:`ValueError` when no trace is active.

    The previous binding is always restored, including on exception or
    cancellation.
    """

    @contextmanager
    def _manager() -> Generator[TraceCarrier]:
        if carrier is not None:
            if not isinstance(carrier, TraceCarrier):
                raise TypeError("carrier must be a TraceCarrier")
            target = carrier.with_updates(**updates) if updates else carrier
        else:
            current = get_trace()
            if current is None:
                if not updates:
                    raise ValueError(
                        "trace_scope requires a TraceCarrier, updates, "
                        "or an active trace"
                    )
                target = TraceCarrier(**updates)
            else:
                target = current.with_updates(**updates) if updates else current
        token = bind_trace(target)
        try:
            yield target
        finally:
            reset_trace(token)

    return _manager()


def start_trace(**fields: Any) -> TraceCarrier:
    """Create a root carrier, issuing only missing trace/span IDs.

    ``trace_id`` and ``span_id`` are generated when absent or ``None``.
    Every other field is copied from ``fields`` as provided: ``turn_id``,
    ``job_id``, ``request_id``, ``tool_call_id``, ``external_request_id``,
    ``attempt``, ``retry_index`` and ``parallel_branch_id`` stay ``None`` when
    not supplied. The returned carrier is not bound; bind it explicitly with
    :func:`bind_trace` or :func:`trace_scope`.
    """

    values = dict(fields)
    if values.get("trace_id") is None:
        values["trace_id"] = new_trace_id()
    if values.get("span_id") is None:
        values["span_id"] = new_span_id()
    return TraceCarrier(**values)


def _require_trace(operation: str) -> TraceCarrier:
    carrier = get_trace()
    if carrier is None:
        raise RuntimeError(f"{operation} requires an active trace")
    return carrier


def _reject_reserved(
    operation: str,
    updates: dict[str, Any],
    reserved: frozenset[str],
) -> None:
    blocked = sorted(set(updates) & reserved)
    if blocked:
        raise ValueError(
            f"{operation} does not allow overriding: {', '.join(blocked)}"
        )


def child_span(**updates: Any) -> AbstractContextManager[TraceCarrier]:
    """Open a child span under the active trace and restore on exit.

    The child inherits ``trace_id`` and all existing non-span context such as
    ``turn_id``, ``job_id`` and ``request_id``. It receives a fresh ``span_id``
    and ``parent_span_id`` set to the current ``span_id`` (``None`` if the
    parent had none; no placeholder is invented). Overriding ``trace_id``,
    ``span_id`` or ``parent_span_id`` via ``updates`` is rejected. Requires an
    active trace.
    """

    @contextmanager
    def _manager() -> Generator[TraceCarrier]:
        current = _require_trace("child_span")
        _reject_reserved(
            "child_span",
            updates,
            frozenset({"trace_id", "span_id", "parent_span_id"}),
        )
        target = current.with_updates(
            span_id=new_span_id(),
            parent_span_id=current.span_id,
            **updates,
        )
        token = bind_trace(target)
        try:
            yield target
        finally:
            reset_trace(token)

    return _manager()


def retry_span(
    retry_index: int,
    *,
    attempt: int | None = None,
    **updates: Any,
) -> AbstractContextManager[TraceCarrier]:
    """Open a retry span with a fresh ``span_id`` under the same turn.

    ``trace_id`` and ``turn_id`` are preserved. ``retry_index`` is set to the
    supplied non-negative integer, and ``attempt`` replaces the current attempt
    when provided (when ``None``, the existing attempt is preserved). The
    previous binding is restored on exit. Overriding ``trace_id``, ``turn_id``,
    ``span_id`` or ``parent_span_id`` via ``updates`` is rejected. Requires an
    active trace.
    """

    _validate_counter("retry_index", retry_index, allow_none=False)
    if attempt is not None:
        _validate_counter("attempt", attempt, allow_none=False)

    @contextmanager
    def _manager() -> Generator[TraceCarrier]:
        current = _require_trace("retry_span")
        _reject_reserved(
            "retry_span",
            updates,
            frozenset({"trace_id", "turn_id", "span_id", "parent_span_id"}),
        )
        span_fields: dict[str, Any] = {
            "span_id": new_span_id(),
            "parent_span_id": current.span_id,
            "retry_index": retry_index,
        }
        if attempt is not None:
            span_fields["attempt"] = attempt
        target = current.with_updates(**span_fields, **updates)
        token = bind_trace(target)
        try:
            yield target
        finally:
            reset_trace(token)

    return _manager()


def spawn_branch(**updates: Any) -> tuple[Context, TraceCarrier]:
    """Create an isolated copy of the current context for a parallel branch.

    The returned :class:`contextvars.Context` has an independent ``span_id``
    and ``parallel_branch_id``, shares the parent ``trace_id``, and sets
    ``parent_span_id`` to the parent's ``span_id``. The parent context is not
    modified. Run the branch with ``ctx.run(...)`` or pass it to
    ``asyncio.create_task(..., context=ctx)``; mutations, failures, and
    cancellation inside the branch do not affect the parent or siblings.
    Overriding ``trace_id``, ``span_id``, ``parent_span_id`` or
    ``parallel_branch_id`` via ``updates`` is rejected. Requires an active
    trace.

    Each parallel branch must call :func:`spawn_branch` once. A returned
    :class:`contextvars.Context` cannot be entered concurrently, so do not
    share one ``Context`` across multiple threads or tasks; call
    :func:`spawn_branch` again for every sibling branch.
    """

    current = _require_trace("spawn_branch")
    _reject_reserved(
        "spawn_branch",
        updates,
        frozenset(
            {"trace_id", "span_id", "parent_span_id", "parallel_branch_id"}
        ),
    )
    branch = current.with_updates(
        span_id=new_span_id(),
        parent_span_id=current.span_id,
        parallel_branch_id=new_branch_id(),
        **updates,
    )
    ctx = copy_context()
    ctx.run(_TRACE.set, branch)
    return ctx, branch


def run_in_branch[T](
    func: Callable[..., T],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Run a synchronous callable in an isolated parallel branch context."""

    ctx, _ = spawn_branch()
    return ctx.run(func, *args, **kwargs)


def create_task_with_context[T](
    coro: Coroutine[Any, Any, T],
    *,
    name: str | None = None,
    **updates: Any,
) -> asyncio.Task[T]:
    """Schedule ``coro`` as a task in an isolated parallel branch context.

    The task receives a fresh ``span_id`` and ``parallel_branch_id`` while
    sharing the parent ``trace_id``. Cancelling or failing the task does not
    alter the parent or sibling branches.
    """

    ctx, _ = spawn_branch(**updates)
    return asyncio.create_task(coro, name=name, context=ctx)


async def to_thread_with_context[T](
    func: Callable[..., T],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Run ``func`` in a worker thread with the caller's context copied.

    The worker observes the caller's exact :class:`TraceCarrier`: ``trace_id``,
    ``span_id`` and ``parallel_branch_id`` are unchanged, and no
    ``parallel_branch_id`` is created because this is not a parallel branch.
    Mutations inside the worker stay in the copied context. Call
    :func:`spawn_branch` (or :func:`run_in_branch`) explicitly when a parallel
    branch is intended.
    """

    ctx = copy_context()
    return cast(T, await asyncio.to_thread(ctx.run, func, *args, **kwargs))


async def run_in_executor_with_context[T](
    executor: Executor | None,
    func: Callable[..., T],
    /,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Run ``func`` in ``executor`` with the caller's context copied.

    The executor callable observes the caller's exact :class:`TraceCarrier`:
    ``trace_id``, ``span_id`` and ``parallel_branch_id`` are unchanged, and no
    ``parallel_branch_id`` is created because this is not a parallel branch.
    ``executor=None`` uses the event loop's default executor.
    """

    ctx = copy_context()
    loop = asyncio.get_running_loop()
    call = functools.partial(ctx.run, func, *args, **kwargs)
    return cast(T, await loop.run_in_executor(executor, call))
