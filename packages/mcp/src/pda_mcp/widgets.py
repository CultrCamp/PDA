"""Sandboxed widget engine for the three ADR-015 render paths.

1. ``template``: a registered Jinja2 template cached from a widget MCP.
2. ``guideline``: model-produced declarative widget JSON rendered by the
   trusted generic renderer.
3. ``generated``: a model-generated Jinja2 template.

Every path uses a ``SandboxedEnvironment`` with autoescape and
``StrictUndefined``, bounded template/data/render sizes, bounded loop
iterations, a wall-clock timeout, and an ``nh3`` allow-list sanitizer. Widgets
are read-only; no script, form, event handler, or external resource survives.

Render failures emit ``widget.render.failed`` diagnostics with one of seven
stages (:class:`WidgetRenderStage`): ``lookup`` (widget/integration lookup),
``mode_check`` (render path and payload contract), ``data`` (data
preparation), ``validate`` (schema/size/depth checks), ``render`` (template
execution), ``sanitize`` (HTML sanitization), and ``persist`` (post-render
storage/notification hook). Safe granular reason codes include
``widget_not_found``, ``widget_lookup_failed``, ``widget_id_required``,
``widget_mode_mismatch``, ``widget_template_required``,
``widget_source_required``, ``widget_payload_not_allowed``,
``widget_data_missing``, ``widget_data_invalid``, ``widget_data_too_large``,
``widget_data_too_deep``, ``widget_source_invalid``, ``widget_source_too_large``,
``widget_source_too_deep``, ``template_required``, ``template_too_large``,
``template_invalid``, ``template_unsafe``, ``render_syntax_error``,
``render_template_error``, ``render_timeout``, ``render_loop_limit``,
``render_too_large``, ``render_failed``, ``sanitize_failed``, and
``persist_failed``. Diagnostics never include template source, raw widget
data, unsanitized HTML, user input, or raw external exception strings.
"""

from __future__ import annotations

import asyncio
import functools
import html as html_lib
import json
import math
import re
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures import wait as wait_futures
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import nh3
from jinja2 import StrictUndefined, TemplateError, TemplateSyntaxError, nodes
from jinja2.filters import make_attrgetter
from jinja2.runtime import Markup, escape
from jinja2.sandbox import SandboxedEnvironment, SecurityError
from jinja2.visitor import NodeTransformer, NodeVisitor
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from pda_logging import LogLevel, get_logger
from pda_logging.timing import MonotonicTimer
from pda_mcp.model import (
    IntegrationRepository,
    WidgetMode,
    WidgetSpec,
    canonical_hash,
    template_hash,
)
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    Trace,
)

MAX_DATA_BYTES = 32768
MAX_SOURCE_BYTES = 32768
MAX_RENDER_BYTES = 16384
MAX_INTERMEDIATE_FILTER_BYTES = MAX_DATA_BYTES * 2
MAX_LOOP_ITERATIONS = 5000
MAX_DATA_DEPTH = 10
DEFAULT_RENDER_TIMEOUT_SECONDS = 2.0
_MIN_CALL_BUDGET = 10_000
_CANCEL_GRACE_SECONDS = 0.5
_MAX_TEMPLATE_BYTES = 65536

type RenderMode = Literal["template", "guideline", "generated"]
type Tone = Literal["neutral", "ok", "warn", "fail"]

_ALLOWED_TAGS = frozenset(
    {
        "section",
        "article",
        "header",
        "footer",
        "div",
        "span",
        "p",
        "br",
        "hr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "strong",
        "em",
        "b",
        "i",
        "u",
        "s",
        "small",
        "code",
        "pre",
        "blockquote",
        "figure",
        "figcaption",
        "a",
    }
)
_ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "title", "role", "aria-label", "aria-hidden"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
    "a": {"href"},
}


class WidgetRenderStage(StrEnum):
    """The seven diagnostic stages of a widget render attempt."""

    LOOKUP = "lookup"
    MODE_CHECK = "mode_check"
    DATA = "data"
    VALIDATE = "validate"
    RENDER = "render"
    SANITIZE = "sanitize"
    PERSIST = "persist"


_WIDGET_LOGGER = get_logger("widget")
_WIDGET_RENDER_FAILED_EVENT = "widget.render.failed"
_WIDGET_RENDER_ACTIVE: ContextVar[bool] = ContextVar(
    "pda_mcp_widget_render_active",
    default=False,
)
_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_WIDGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SAFE_TEMPLATE_HASH_RE = re.compile(r"^[0-9a-fA-F]{1,128}$")
_TEMPLATE_HASH_LOG_CHARS = 12


class WidgetRenderError(ValueError):
    """A widget request failed validation, rendering, or sanitization.

    ``code`` remains the existing stable exception code. ``stage`` and
    ``reason`` carry optional diagnostic context for ``widget.render.failed``
    structured logs without changing the exception contract.
    """

    def __init__(
        self,
        code: str,
        *,
        stage: WidgetRenderStage | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.stage = stage
        self.reason = reason or code


def _annotate_failure(
    exc: WidgetRenderError,
    stage: WidgetRenderStage,
    reason: str | None = None,
) -> WidgetRenderError:
    if exc.stage is None:
        exc.stage = stage
    if reason is not None and exc.reason == exc.code:
        exc.reason = reason
    return exc


def _safe_reason(value: str | None) -> str:
    if isinstance(value, str) and _SAFE_REASON_RE.match(value):
        return value
    return "render_failed"


def _safe_widget_id(widget_id: str | None, *, is_generated: bool) -> str:
    if widget_id is not None and _SAFE_WIDGET_ID_RE.match(widget_id):
        return widget_id
    if is_generated:
        return "generated"
    return "none"


def _safe_template_hash(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or not _SAFE_TEMPLATE_HASH_RE.match(candidate):
        return None
    return candidate[:_TEMPLATE_HASH_LOG_CHARS]


def _unexpected_reason(stage: WidgetRenderStage) -> str:
    if stage is WidgetRenderStage.LOOKUP:
        return "widget_lookup_failed"
    if stage is WidgetRenderStage.SANITIZE:
        return "sanitize_failed"
    if stage is WidgetRenderStage.PERSIST:
        return "persist_failed"
    return "render_failed"


def _emit_widget_render_failed(
    *,
    stage: WidgetRenderStage,
    reason: str,
    duration_ms: int,
    mode: str,
    widget_id: str | None,
    is_generated: bool,
    widget_version: int | None = None,
    template_hash: str | None = None,
) -> None:
    safe_duration = max(0, int(duration_ms))
    safe_reason = _safe_reason(reason)
    fields: dict[str, object] = {
        "stage": stage.value,
        "widget_id": _safe_widget_id(widget_id, is_generated=is_generated),
        "is_generated": is_generated,
        "mode": mode if mode in {"template", "guideline", "generated"} else "unknown",
        "reason": safe_reason,
        "duration_ms": safe_duration,
    }
    if (
        widget_version is not None
        and isinstance(widget_version, int)
        and not isinstance(widget_version, bool)
        and widget_version >= 0
    ):
        fields["widget_version"] = widget_version
    safe_hash = _safe_template_hash(template_hash)
    if safe_hash is not None:
        fields["template_hash"] = safe_hash
    _WIDGET_LOGGER.emit(
        _WIDGET_RENDER_FAILED_EVENT,
        level=LogLevel.WARNING,
        message="widget render failed",
        outcome="failed",
        reason=safe_reason,
        duration_ms=safe_duration,
        fields=fields,
    )


@dataclass(slots=True)
class _WidgetRenderDiagnostics:
    mode: str
    widget_id: str | None
    is_generated: bool
    stage: WidgetRenderStage = WidgetRenderStage.LOOKUP
    widget_version: int | None = None
    template_hash: str | None = None

    def emit_failure(
        self,
        *,
        stage: WidgetRenderStage | None,
        reason: str,
        duration_ms: int,
    ) -> None:
        _emit_widget_render_failed(
            stage=stage or self.stage,
            reason=reason,
            duration_ms=duration_ms,
            mode=self.mode,
            widget_id=self.widget_id,
            is_generated=self.is_generated,
            widget_version=self.widget_version,
            template_hash=self.template_hash,
        )


class WidgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: RenderMode = "template"
    widget_id: str | None = None
    template: str | None = None
    source: dict[str, object] | None = None
    data: dict[str, object] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RenderedWidget:
    widget_id: str | None
    mode: RenderMode
    html: str
    template_hash: str
    version: int = 1
    template: str | None = None
    guideline: str | None = None
    source: dict[str, object] | None = None
    data: dict[str, object] = field(default_factory=dict)


class _LoopBudget:
    __slots__ = (
        "_cancelled",
        "call_limit",
        "call_remaining",
        "deadline",
        "limit",
        "remaining",
    )

    def __init__(
        self,
        limit: int,
        deadline: float | None = None,
        call_limit: int | None = None,
    ) -> None:
        self.limit = limit
        self.remaining = limit
        self.call_limit = (
            call_limit if call_limit is not None else max(limit, _MIN_CALL_BUDGET)
        )
        self.call_remaining = self.call_limit
        self.deadline = deadline
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def check_deadline(self) -> None:
        if self._cancelled.is_set():
            raise WidgetRenderError("render_timeout")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise WidgetRenderError("render_timeout")

    def tick(self) -> None:
        self.check_deadline()
        self.remaining -= 1
        if self.remaining < 0:
            raise WidgetRenderError("render_loop_limit")

    def tick_call(self) -> None:
        self.check_deadline()
        self.call_remaining -= 1
        if self.call_remaining < 0:
            raise WidgetRenderError("render_loop_limit")


class _TrackedList(list[object]):
    def __init__(self, items: list[object], budget: _LoopBudget) -> None:
        super().__init__(items)
        self._budget = budget

    def __iter__(self) -> Iterator[object]:
        for item in super().__iter__():
            self._budget.tick()
            yield item


class _TrackedIterator[T]:
    """Iterator over tracked data that charges one loop tick per item."""

    __slots__ = ("_budget", "_iterator")

    def __init__(self, iterator: Iterator[T], budget: _LoopBudget) -> None:
        self._iterator = iterator
        self._budget = budget

    def __iter__(self) -> _TrackedIterator[T]:
        return self

    def __next__(self) -> T:
        item = next(self._iterator)
        self._budget.tick()
        return item


class _TrackedDict:
    __slots__ = ("_budget", "_data")

    def __init__(self, items: dict[str, object], budget: _LoopBudget) -> None:
        self._data = items
        self._budget = budget

    def __getitem__(self, key: str) -> object:
        self._budget.check_deadline()
        return self._data[key]

    def get(self, key: str, default: object = None) -> object:
        self._budget.check_deadline()
        return self._data.get(key, default)

    def __len__(self) -> int:
        return len(self._data)

    def __iter__(self) -> Iterator[str]:
        return _TrackedIterator(iter(self._data), self._budget)

    def keys(self) -> Iterator[str]:
        return _TrackedIterator(iter(self._data), self._budget)

    def values(self) -> Iterator[object]:
        return _TrackedIterator(iter(self._data.values()), self._budget)

    def items(self) -> Iterator[tuple[str, object]]:
        return _TrackedIterator(iter(self._data.items()), self._budget)


_BOUNDED_ITER_FILTER = "__pda_bounded_iter__"
_BOUNDED_CONCAT_FILTER = "__pda_bounded_concat__"
_INTERNAL_FILTERS = frozenset({_BOUNDED_ITER_FILTER, _BOUNDED_CONCAT_FILTER})


def _bounded_iter(value: object, budget: _LoopBudget) -> Iterator[object]:
    if isinstance(value, (_TrackedList, _TrackedDict, _TrackedIterator)):
        yield from value
        return
    for item in cast(Iterable[object], value):
        budget.tick()
        yield item


class _ForbiddenFilterChecker(NodeVisitor):
    """Reject templates that reference internal sandbox filters."""

    def visit_Filter(self, node: nodes.Filter) -> None:
        if node.name in _INTERNAL_FILTERS:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_For(self, node: nodes.For) -> None:
        if node.recursive:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_Name(self, node: nodes.Name) -> None:
        if node.name in _INTERNAL_FILTERS:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_Const(self, node: nodes.Const) -> None:
        if node.value in _INTERNAL_FILTERS:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)


class _ForIterTransformer(NodeTransformer):
    def visit_For(self, node: nodes.For) -> nodes.Node:
        self.generic_visit(node)
        node.iter = nodes.Filter(
            node.iter,
            _BOUNDED_ITER_FILTER,
            [],
            [],
            None,
            None,
        )
        return node

    def visit_Concat(self, node: nodes.Concat) -> nodes.Node:
        self.generic_visit(node)
        if len(node.nodes) == 1:
            return node.nodes[0]
        if not node.nodes:
            return node
        first, *rest = node.nodes
        return nodes.Filter(
            first,
            _BOUNDED_CONCAT_FILTER,
            rest,
            [],
            None,
            None,
        )


_FORMAT_SPEC_RE = re.compile(
    r"%(?:\([^)]*\))?[-+#0 ]*(\*|\d+)?(?:\.(\*|\d+))?[hlL]?[diouxXeEfFgGcrsa%b%]"
)


def _check_format_size(
    value: object,
    format_args: tuple[Any, ...],
) -> None:
    if isinstance(value, str):
        text = value
    elif isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("latin-1")
    else:
        text = str(value)
    positional = list(format_args)
    index = 0
    for match in _FORMAT_SPEC_RE.finditer(text):
        spec = match.group(0)
        if spec.endswith("%"):
            continue
        width, precision = match.group(1), match.group(2)
        if spec.startswith("%("):
            for token in (width, precision):
                if (
                    token
                    and token != "*"
                    and int(token) > MAX_INTERMEDIATE_FILTER_BYTES
                ):
                    raise WidgetRenderError("render_too_large")
            continue
        for token in (width, precision):
            if token == "*":
                if index < len(positional):
                    argument = positional[index]
                    index += 1
                    if (
                        isinstance(argument, int)
                        and not isinstance(argument, bool)
                        and abs(argument) > MAX_INTERMEDIATE_FILTER_BYTES
                    ):
                        raise WidgetRenderError("render_too_large")
            elif token is not None and int(token) > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
        index += 1


def _check_intermediate_size(value: str | bytes | bytearray) -> None:
    if isinstance(value, str):
        if (
            len(value) > MAX_INTERMEDIATE_FILTER_BYTES
            or len(value.encode("utf-8")) > MAX_INTERMEDIATE_FILTER_BYTES
        ):
            raise WidgetRenderError("render_too_large")
    elif len(value) > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")


def _raw_iter(value: object) -> Iterator[object]:
    if isinstance(value, _TrackedList):
        return list.__iter__(value)
    if isinstance(value, _TrackedDict):
        return iter(value._data)
    if isinstance(value, _TrackedIterator):
        return cast(Iterator[object], value._iterator)
    return iter(cast(Iterable[object], value))


_REPR_DEPTH_LIMIT = 64


def _escaped_length(text: str) -> int:
    return (
        len(text)
        + 4 * text.count("&")
        + 3 * text.count("<")
        + 3 * text.count(">")
        + 4 * text.count("'")
        + 4 * text.count('"')
    )


def _repr_length_of_str(value: str, budget: _LoopBudget) -> int:
    quote = "'"
    if "'" in value and '"' not in value:
        quote = '"'
    total = 2
    for index, char in enumerate(value):
        if index % 4096 == 0:
            budget.check_deadline()
        if char == quote or char == "\\" or char in "\n\r\t":
            total += 2
        elif char.isprintable():
            total += 1
        else:
            code = ord(char)
            if code < 0x100:
                total += 4
            elif code < 0x10000:
                total += 6
            else:
                total += 10
    return total


def _bytes_repr_length(value: bytes | bytearray, budget: _LoopBudget) -> int:
    total = 3 if isinstance(value, bytes) else 14
    for index, byte in enumerate(value):
        if index % 4096 == 0:
            budget.check_deadline()
        if 0x20 <= byte <= 0x7E:
            total += 2 if byte in (0x22, 0x27, 0x5C) else 1
        elif byte in (0x09, 0x0A, 0x0D):
            total += 2
        else:
            total += 4
    return total


class _BoundedLengthEstimator:
    """Estimate str()/repr() size without allocating the rendered text."""

    __slots__ = ("_budget", "_cache", "_seen")

    def __init__(self, budget: _LoopBudget) -> None:
        self._budget = budget
        self._cache: dict[tuple[str, int], int] = {}
        self._seen: set[int] = set()

    def estimate(self, value: object, *, repr_mode: bool) -> int:
        return self._estimate(value, repr_mode=repr_mode, depth=0)

    def _estimate(self, value: object, *, repr_mode: bool, depth: int) -> int:
        self._budget.check_deadline()
        if depth > _REPR_DEPTH_LIMIT:
            raise WidgetRenderError("render_too_large")
        if isinstance(value, str):
            if not repr_mode:
                return len(value)
            if isinstance(value, Markup):
                key = ("markup", id(value))
                cached = self._cache.get(key)
                if cached is not None:
                    return cached
                length = 8 + _repr_length_of_str(str(value), self._budget)
                self._cache[key] = length
                return length
            key = ("str", id(value))
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            length = _repr_length_of_str(value, self._budget)
            self._cache[key] = length
            return length
        if isinstance(value, (bytes, bytearray)):
            key = ("bytes", id(value))
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            length = _bytes_repr_length(value, self._budget)
            self._cache[key] = length
            return length
        if isinstance(value, (int, float, bool)) or value is None:
            return len(str(value))
        if isinstance(value, _TrackedDict):
            return self._estimate_mapping(
                value._data.items(), len(value._data), id(value), depth
            )
        if isinstance(value, dict):
            return self._estimate_mapping(value.items(), len(value), id(value), depth)
        if isinstance(value, (_TrackedList, list)):
            raw: Iterable[object] = (
                list.__iter__(value) if isinstance(value, _TrackedList) else iter(value)
            )
            return self._estimate_sequence(
                raw, len(value), id(value), depth, tuple_mode=False
            )
        if isinstance(value, tuple):
            return self._estimate_sequence(
                iter(value), len(value), id(value), depth, tuple_mode=True
            )
        if isinstance(value, (set, frozenset)):
            return self._estimate_set(value, depth)
        key = ("obj", id(value))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        attrs = getattr(value, "__dict__", None)
        if isinstance(attrs, dict):
            total = 32
            for attr_value in attrs.values():
                total += self._estimate(attr_value, repr_mode=True, depth=depth + 1)
                if total > MAX_INTERMEDIATE_FILTER_BYTES:
                    raise WidgetRenderError("render_too_large")
            self._cache[key] = total
            return total
        return 128

    def _estimate_mapping(
        self,
        items: Iterable[tuple[object, object]],
        count: int,
        obj_id: int,
        depth: int,
    ) -> int:
        key = ("dict", obj_id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if obj_id in self._seen:
            return 5
        self._seen.add(obj_id)
        try:
            total = 2 + 4 * count
            for map_key, map_value in items:
                self._budget.check_deadline()
                total += self._estimate(map_key, repr_mode=True, depth=depth + 1)
                total += self._estimate(map_value, repr_mode=True, depth=depth + 1)
                if total > MAX_INTERMEDIATE_FILTER_BYTES:
                    raise WidgetRenderError("render_too_large")
        finally:
            self._seen.remove(obj_id)
        self._cache[key] = total
        return total

    def _estimate_sequence(
        self,
        iterator: Iterable[object],
        count: int,
        obj_id: int,
        depth: int,
        *,
        tuple_mode: bool,
    ) -> int:
        key = ("tuple" if tuple_mode else "list", obj_id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if obj_id in self._seen:
            return 5
        self._seen.add(obj_id)
        try:
            if tuple_mode:
                if count == 0:
                    total = 2
                elif count == 1:
                    total = 4
                else:
                    total = 2 + 2 * (count - 1)
            else:
                total = 2 + 2 * max(count - 1, 0)
            for item in iterator:
                self._budget.check_deadline()
                total += self._estimate(item, repr_mode=True, depth=depth + 1)
                if total > MAX_INTERMEDIATE_FILTER_BYTES:
                    raise WidgetRenderError("render_too_large")
        finally:
            self._seen.remove(obj_id)
        self._cache[key] = total
        return total

    def _estimate_set(self, value: set[object] | frozenset[object], depth: int) -> int:
        obj_id = id(value)
        key = ("set", obj_id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if obj_id in self._seen:
            return 5
        self._seen.add(obj_id)
        try:
            count = len(value)
            if isinstance(value, frozenset):
                total = 16 + 2 * max(count - 1, 0)
            else:
                total = 5 if count == 0 else 2 + 2 * max(count - 1, 0)
            for item in value:
                self._budget.check_deadline()
                total += self._estimate(item, repr_mode=True, depth=depth + 1)
                if total > MAX_INTERMEDIATE_FILTER_BYTES:
                    raise WidgetRenderError("render_too_large")
        finally:
            self._seen.remove(obj_id)
        self._cache[key] = total
        return total


def _soft_str_bounded(value: object, budget: _LoopBudget) -> str:
    if isinstance(value, str):
        if (
            len(value) > MAX_INTERMEDIATE_FILTER_BYTES
            or len(value.encode("utf-8")) > MAX_INTERMEDIATE_FILTER_BYTES
        ):
            raise WidgetRenderError("render_too_large")
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        if _bytes_repr_length(value, budget) > MAX_INTERMEDIATE_FILTER_BYTES:
            raise WidgetRenderError("render_too_large")
        return str(value)
    estimator = _BoundedLengthEstimator(budget)
    if estimator.estimate(value, repr_mode=False) > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")
    return str(value)


def _escape_bounded(text: str, budget: _LoopBudget) -> str:
    if _escaped_length(text) > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")
    return str(escape(text))


def _check_replace_filter_size(
    value: object,
    old: object,
    new: object,
    count: object,
    budget: _LoopBudget,
) -> None:
    budget.check_deadline()
    s_has_html = hasattr(value, "__html__")
    old_has_html = hasattr(old, "__html__")
    new_has_html = hasattr(new, "__html__")
    escape_s = old_has_html or (new_has_html and not s_has_html)
    if isinstance(value, str):
        if (
            len(value) > MAX_INTERMEDIATE_FILTER_BYTES
            or len(value.encode("utf-8")) > MAX_INTERMEDIATE_FILTER_BYTES
        ):
            raise WidgetRenderError("render_too_large")
        s_markup = isinstance(value, Markup) or escape_s
        subject = (
            _escape_bounded(str(value), budget)
            if escape_s and not s_has_html
            else str(value)
        )
    else:
        raw_text = _soft_str_bounded(value, budget)
        s_markup = escape_s
        subject = _escape_bounded(raw_text, budget) if escape_s else raw_text
    old_text = _soft_str_bounded(old, budget)
    new_text = _soft_str_bounded(new, budget)
    if s_markup and not new_has_html:
        new_text = _escape_bounded(new_text, budget)
    _check_replace_size(subject, old_text, new_text, count, budget)


def _check_replace_size(
    sequence: object,
    old: object,
    new: object,
    count: object,
    budget: _LoopBudget,
) -> None:
    budget.check_deadline()
    if count is None:
        count_value = -1
    elif isinstance(count, int):
        count_value = count
    else:
        return
    base = len(sequence) if isinstance(sequence, (str, bytes, bytearray)) else 0
    if base > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")
    if isinstance(sequence, str):
        if not isinstance(old, str) or not isinstance(new, str):
            return
        occurrences = base + 1 if len(old) == 0 else sequence.count(old)
        new_len = len(new)
    elif isinstance(sequence, (bytes, bytearray)):
        if not isinstance(old, (bytes, bytearray)) or not isinstance(
            new, (bytes, bytearray)
        ):
            return
        occurrences = base + 1 if len(old) == 0 else sequence.count(bytes(old))
        new_len = len(new)
    else:
        return
    if count_value >= 0:
        occurrences = min(occurrences, count_value)
    result_len = base + occurrences * (new_len - len(old))
    if result_len > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")


def _resolve_join_attribute(
    env: _WidgetSandboxEnvironment,
    attribute: object,
    iterable: object,
    budget: _LoopBudget,
) -> list[object]:
    getter = make_attrgetter(env, cast(str | int, attribute))
    resolved: list[object] = []
    for item in _raw_iter(iterable):
        budget.check_deadline()
        resolved.append(getter(item))
        if len(resolved) > MAX_INTERMEDIATE_FILTER_BYTES:
            raise WidgetRenderError("render_too_large")
    return resolved


def _check_join_size(
    separator: object,
    iterable: object,
    budget: _LoopBudget,
    *,
    stringify: bool = False,
) -> object:
    budget.check_deadline()
    if isinstance(separator, str):
        text_mode = True
        separator_text: str | None = separator
        sep_len = len(separator)
        sep_has_html = hasattr(separator, "__html__")
    elif isinstance(separator, (bytes, bytearray)):
        text_mode = False
        separator_text = None
        sep_len = len(separator)
        sep_has_html = False
    else:
        text_mode = True
        separator_text = _soft_str_bounded(separator, budget)
        sep_len = len(separator_text)
        sep_has_html = hasattr(separator_text, "__html__")
    materialized: list[object] | None = None
    copy_items = False
    if isinstance(iterable, _TrackedList):
        materialized = list(list.__iter__(iterable))
        iterator: Iterator[object] = iter(materialized)
    elif isinstance(iterable, _TrackedDict):
        materialized = list(iterable._data)
        iterator = iter(materialized)
    elif isinstance(iterable, (list, tuple, dict)):
        iterator = iter(cast(Iterable[object], iterable))
    elif (isinstance(iterable, str) and text_mode) or (
        isinstance(iterable, (bytes, bytearray)) and not text_mode
    ):
        iterator = iter(iterable)
    else:
        materialized = []
        copy_items = True
        iterator = _raw_iter(iterable)
    estimator = _BoundedLengthEstimator(budget)
    item_info: list[tuple[object, int, bool, bool]] = []
    total_raw = 0
    count = 0
    any_html = sep_has_html
    for item in iterator:
        budget.check_deadline()
        if copy_items and materialized is not None:
            materialized.append(item)
            if len(materialized) > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
        count += 1
        item_has_html = hasattr(item, "__html__")
        any_html = any_html or item_has_html
        if text_mode:
            is_str = isinstance(item, str)
            if is_str:
                raw_len = len(item)
            elif stringify:
                raw_len = estimator.estimate(item, repr_mode=False)
            else:
                raw_len = 0
            if raw_len > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
            total_raw += raw_len
            if total_raw + sep_len * max(count - 1, 0) > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
            item_info.append((item, raw_len, item_has_html, is_str))
        elif isinstance(item, (bytes, bytearray)):
            raw_len = len(item)
            total_raw += raw_len
            if total_raw + sep_len * max(count - 1, 0) > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
            item_info.append((item, raw_len, False, False))
        else:
            item_info.append((item, 0, False, False))
    if text_mode and any_html:
        escaped_sep_len = (
            sep_len if sep_has_html else _escaped_length(cast(str, separator_text))
        )
        total_escaped = 0
        for item, raw_len, item_has_html, is_str in item_info:
            if item_has_html:
                item_escaped = len(item) if isinstance(item, str) else raw_len
            elif is_str:
                item_escaped = _escaped_length(cast(str, item))
            elif stringify:
                item_escaped = _escaped_length(str(item))
            else:
                item_escaped = 0
            total_escaped += item_escaped
            if (
                total_escaped + escaped_sep_len * max(count - 1, 0)
                > MAX_INTERMEDIATE_FILTER_BYTES
            ):
                raise WidgetRenderError("render_too_large")
    return materialized if materialized is not None else iterable


def _check_translate_size(
    owner: str | bytes | bytearray,
    table: object,
    budget: _LoopBudget,
) -> None:
    budget.check_deadline()
    if not isinstance(owner, str) or not isinstance(table, Mapping):
        return
    max_replacement = 1
    for replacement in table.values():
        if isinstance(replacement, str):
            max_replacement = max(max_replacement, len(replacement))
        elif isinstance(replacement, int) or replacement is None:
            continue
        else:
            return
    if len(owner) * max_replacement > MAX_INTERMEDIATE_FILTER_BYTES:
        raise WidgetRenderError("render_too_large")


def _bounded_concat(values: Iterable[object], budget: _LoopBudget) -> str:
    parts: list[str] = []
    total_chars = 0
    total_bytes = 0
    has_html = False
    for value in values:
        budget.check_deadline()
        part = value if isinstance(value, str) else str(value)
        if hasattr(part, "__html__"):
            has_html = True
        total_chars += len(part)
        total_bytes += len(part.encode("utf-8"))
        if total_chars > MAX_RENDER_BYTES or total_bytes > MAX_RENDER_BYTES:
            raise WidgetRenderError("render_too_large")
        parts.append(part)
    budget.check_deadline()
    if has_html:
        return Markup("").join(parts)
    return "".join(parts)


def _check_concat_operands(
    left: object,
    right: object,
    budget: _LoopBudget,
) -> None:
    if isinstance(left, str) and isinstance(right, str):
        total_chars = len(left) + len(right)
        total_bytes = len(left.encode("utf-8")) + len(right.encode("utf-8"))
        if total_chars > MAX_RENDER_BYTES or total_bytes > MAX_RENDER_BYTES:
            raise WidgetRenderError("render_too_large")
    elif isinstance(left, (bytes, bytearray)) and isinstance(right, (bytes, bytearray)):
        if len(left) + len(right) > MAX_RENDER_BYTES:
            raise WidgetRenderError("render_too_large")
    elif (isinstance(left, list) and isinstance(right, list)) or (
        isinstance(left, tuple) and isinstance(right, tuple)
    ):
        total = len(left) + len(right)
        if total > MAX_RENDER_BYTES or total > budget.limit:
            raise WidgetRenderError("render_too_large")


def _bounded_filter(
    name: str,
    fn: Callable[..., Any],
    budget: _LoopBudget,
    env: _WidgetSandboxEnvironment,
) -> Callable[..., Any]:
    pass_offset = 1 if hasattr(fn, "jinja_pass_arg") else 0
    missing = object()

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        budget.check_deadline()
        if name in {"center", "indent"}:
            default_width = 80 if name == "center" else 4
            width_index = pass_offset + 1
            width = (
                args[width_index]
                if len(args) > width_index
                else kwargs.get("width", default_width)
            )
            if isinstance(width, int) and width > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
        elif name == "format":
            value = (
                args[pass_offset]
                if len(args) > pass_offset
                else kwargs.get("value", missing)
            )
            if value is not missing:
                _check_format_size(value, args[pass_offset + 1 :])
                if kwargs:
                    estimator = _BoundedLengthEstimator(budget)
                    total = 0
                    for key, kw_value in kwargs.items():
                        budget.check_deadline()
                        total += len(str(key)) + 4
                        if isinstance(kw_value, str):
                            total += len(kw_value)
                        else:
                            total += estimator.estimate(kw_value, repr_mode=False)
                        if total > MAX_INTERMEDIATE_FILTER_BYTES:
                            raise WidgetRenderError("render_too_large")
        elif name == "replace":
            value = (
                args[pass_offset]
                if len(args) > pass_offset
                else kwargs.get("s", missing)
            )
            old = (
                args[pass_offset + 1]
                if len(args) > pass_offset + 1
                else kwargs.get("old", missing)
            )
            new = (
                args[pass_offset + 2]
                if len(args) > pass_offset + 2
                else kwargs.get("new", missing)
            )
            count = (
                args[pass_offset + 3]
                if len(args) > pass_offset + 3
                else kwargs.get("count")
            )
            if value is not missing and old is not missing and new is not missing:
                _check_replace_filter_size(value, old, new, count, budget)
        elif name == "join":
            value = (
                args[pass_offset]
                if len(args) > pass_offset
                else kwargs.get("value", missing)
            )
            if value is not missing:
                attribute = (
                    args[pass_offset + 2]
                    if len(args) > pass_offset + 2
                    else kwargs.get("attribute")
                )
                separator_raw = (
                    args[pass_offset + 1]
                    if len(args) > pass_offset + 1
                    else kwargs.get("d", "")
                )
                if isinstance(separator_raw, str):
                    separator = separator_raw
                else:
                    separator = _soft_str_bounded(separator_raw, budget)
                if attribute is not None:
                    resolved = _resolve_join_attribute(env, attribute, value, budget)
                    checked = _check_join_size(
                        separator, resolved, budget, stringify=True
                    )
                    new_value = checked if checked is not resolved else resolved
                    if len(args) > pass_offset:
                        new_args = list(args)
                        new_args[pass_offset] = new_value
                        if len(new_args) > pass_offset + 2:
                            new_args[pass_offset + 2] = None
                        else:
                            kwargs = dict(kwargs)
                            kwargs.pop("attribute", None)
                        args = tuple(new_args)
                    else:
                        kwargs = dict(kwargs)
                        kwargs["value"] = new_value
                        kwargs.pop("attribute", None)
                else:
                    checked = _check_join_size(separator, value, budget, stringify=True)
                    if checked is not value:
                        if len(args) > pass_offset:
                            args = (
                                *args[:pass_offset],
                                checked,
                                *args[pass_offset + 1 :],
                            )
                        else:
                            kwargs = dict(kwargs)
                            kwargs["value"] = checked
        result = fn(*args, **kwargs)
        budget.check_deadline()
        if isinstance(result, (str, bytes, bytearray)):
            _check_intermediate_size(result)
        elif isinstance(result, (list, tuple)) and len(result) > budget.limit:
            raise WidgetRenderError("render_loop_limit")
        return result

    return wrapper


_UNSAFE_STR_METHODS = frozenset(
    {"format", "format_map", "ljust", "rjust", "center", "zfill", "expandtabs"}
)


class _WidgetSandboxEnvironment(SandboxedEnvironment):
    intercepted_binops = frozenset({"*", "%", "**", "+"})

    def __init__(self, budget: _LoopBudget, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._budget = budget
        self.filters = {
            name: _bounded_filter(name, fn, budget, self)
            for name, fn in self.filters.items()
            if name not in _INTERNAL_FILTERS
        }
        # Bound Jinja's output/filter-block concatenation at the intermediate cap
        # before joining so oversized output fails before allocation.
        object.__setattr__(self, "concat", self._concat_chunks)

    def _concat_chunks(self, iterable: Iterable[object]) -> str:
        chunks: list[str] = []
        total_chars = 0
        total_bytes = 0
        for chunk in iterable:
            self._budget.check_deadline()
            text = chunk if isinstance(chunk, str) else str(chunk)
            total_chars += len(text)
            total_bytes += len(text.encode("utf-8"))
            if (
                total_chars > MAX_INTERMEDIATE_FILTER_BYTES
                or total_bytes > MAX_INTERMEDIATE_FILTER_BYTES
            ):
                raise WidgetRenderError("render_too_large")
            chunks.append(text)
        self._budget.check_deadline()
        return "".join(chunks)

    def getattr(self, obj: Any, attribute: str) -> Any:
        self._budget.check_deadline()
        return super().getattr(obj, attribute)

    def getitem(self, obj: Any, argument: str | Any) -> Any:
        self._budget.check_deadline()
        return super().getitem(obj, argument)

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        if isinstance(obj, (str, bytes, bytearray)) and attr in _UNSAFE_STR_METHODS:
            return False
        if isinstance(obj, int) and attr == "to_bytes":
            return False
        return super().is_safe_attribute(obj, attr, value)

    def wrap_str_format(self, value: Any) -> Callable[..., str] | None:
        # Jinja2 wraps str.format/format_map before is_safe_attribute runs, so
        # decline the wrapper to let is_safe_attribute reject those methods.
        if isinstance(getattr(value, "__self__", None), str) and getattr(
            value, "__name__", None
        ) in {"format", "format_map"}:
            return None
        return super().wrap_str_format(value)

    def _parse(
        self, source: str, name: str | None, filename: str | None
    ) -> nodes.Template:
        parsed = super()._parse(source, name, filename)
        _ForbiddenFilterChecker().visit(parsed)
        return cast(nodes.Template, _ForIterTransformer().visit(parsed))

    def _check_multiplication(self, left: object, right: object) -> None:
        if isinstance(left, int) and isinstance(right, int):
            if isinstance(left, bool) or isinstance(right, bool):
                return
            if left.bit_length() + right.bit_length() > 4096:
                raise WidgetRenderError("render_too_large")
            return
        if isinstance(left, (str, bytes, bytearray, list, tuple)) and isinstance(
            right, int
        ):
            sequence, count = left, right
        elif isinstance(right, (str, bytes, bytearray, list, tuple)) and isinstance(
            left, int
        ):
            sequence, count = right, left
        else:
            return
        length = len(sequence) * max(count, 0)
        if isinstance(sequence, (str, bytes, bytearray)):
            byte_length = (
                len(sequence.encode("utf-8"))
                if isinstance(sequence, str)
                else len(sequence)
            ) * max(count, 0)
            if length > MAX_RENDER_BYTES or byte_length > MAX_RENDER_BYTES:
                raise WidgetRenderError("render_too_large")
        elif length > self._budget.limit:
            raise WidgetRenderError("render_loop_limit")

    def _prepare_call(self, obj: Any, args: tuple[Any, ...]) -> tuple[Any, ...]:
        owner = getattr(obj, "__self__", None)
        name = getattr(obj, "__name__", None)
        if not isinstance(name, str) or not isinstance(owner, (str, bytes, bytearray)):
            return args
        self._budget.check_deadline()
        if name == "replace" and len(args) >= 2:
            count = args[2] if len(args) > 2 else -1
            _check_replace_size(owner, args[0], args[1], count, self._budget)
        elif name == "join" and args:
            checked = _check_join_size(
                owner,
                args[0],
                self._budget,
                stringify=isinstance(owner, Markup),
            )
            if checked is not args[0]:
                return (checked, *args[1:])
        elif name == "translate" and args:
            _check_translate_size(owner, args[0], self._budget)
        return args

    def call(self, context: Any, obj: Any, *args: Any, **kwargs: Any) -> Any:
        self._budget.tick_call()
        prepared = self._prepare_call(obj, args)
        result = super().call(context, obj, *prepared, **kwargs)
        self._budget.check_deadline()
        if isinstance(result, (str, bytes, bytearray)):
            _check_intermediate_size(result)
        elif isinstance(result, (list, tuple)) and len(result) > self._budget.limit:
            raise WidgetRenderError("render_loop_limit")
        return result

    def call_binop(self, context: Any, operator: str, left: Any, right: Any) -> Any:
        self._budget.check_deadline()
        if operator == "*":
            if isinstance(
                left, (str, bytes, bytearray, list, tuple, int)
            ) and isinstance(right, int):
                self._check_multiplication(left, right)
            elif isinstance(
                right, (str, bytes, bytearray, list, tuple, int)
            ) and isinstance(left, int):
                self._check_multiplication(right, left)
        elif operator == "+":
            _check_concat_operands(left, right, self._budget)
        elif operator == "%" and isinstance(left, (str, bytes, bytearray)):
            format_args = right if isinstance(right, tuple) else (right,)
            _check_format_size(left, format_args)
        elif (
            operator == "**"
            and isinstance(left, (int, float))
            and isinstance(right, (int, float))
        ):
            if (
                isinstance(left, int)
                and isinstance(right, int)
                and abs(left) > 1
                and right > 0
                and left.bit_length() * right > 4096
            ):
                raise WidgetRenderError("render_too_large")
            if abs(right) > 10_000 and abs(left) not in (0, 1):
                raise WidgetRenderError("render_too_large")
        result = super().call_binop(context, operator, left, right)
        self._budget.check_deadline()
        if isinstance(result, (str, bytes, bytearray)):
            _check_intermediate_size(result)
        elif isinstance(result, (list, tuple)) and len(result) > self._budget.limit:
            raise WidgetRenderError("render_loop_limit")
        return result


def _environment(budget: _LoopBudget) -> SandboxedEnvironment:
    env = _WidgetSandboxEnvironment(budget, autoescape=True, undefined=StrictUndefined)

    def bounded_range(*args: int) -> _TrackedList:
        budget.check_deadline()
        values = range(*args)
        if len(values) > MAX_LOOP_ITERATIONS:
            raise WidgetRenderError("render_loop_limit")
        return _TrackedList(list(values), budget)

    def bounded_concat(*values: object) -> str:
        return _bounded_concat(values, budget)

    globals_map = cast(dict[str, Any], env.globals)
    globals_map["range"] = bounded_range
    globals_map.pop("lipsum", None)
    env.filters[_BOUNDED_ITER_FILTER] = lambda value: _bounded_iter(value, budget)
    env.filters[_BOUNDED_CONCAT_FILTER] = bounded_concat
    return env


def sanitize_html(value: str) -> str:
    """Sanitize rendered widget HTML with a strict read-only allow-list."""
    cleaned = nh3.clean(
        value,
        tags=set(_ALLOWED_TAGS),
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes={"http", "https", "mailto"},
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
    if len(cleaned.encode("utf-8")) > MAX_RENDER_BYTES:
        raise WidgetRenderError("render_too_large")
    return cleaned


def _json_bytes(value: object) -> int:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise WidgetRenderError("widget_data_invalid") from exc
    return len(encoded.encode("utf-8"))


def _check_depth(value: object, depth: int = 0) -> None:
    if depth > MAX_DATA_DEPTH:
        raise WidgetRenderError("widget_data_too_deep")
    if isinstance(value, dict):
        for item in value.values():
            _check_depth(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_depth(item, depth + 1)


def _validate_data(data: Mapping[str, object]) -> None:
    if not isinstance(data, dict):
        raise WidgetRenderError("widget_data_invalid")
    _check_depth(data)
    if _json_bytes(data) > MAX_DATA_BYTES:
        raise WidgetRenderError("widget_data_too_large")


def _wrap(value: object, budget: _LoopBudget, depth: int = 0) -> object:
    if depth > MAX_DATA_DEPTH:
        raise WidgetRenderError("widget_data_too_deep")
    if isinstance(value, dict):
        return _TrackedDict(
            {str(key): _wrap(item, budget, depth + 1) for key, item in value.items()},
            budget,
        )
    if isinstance(value, (list, tuple)):
        return _TrackedList([_wrap(item, budget, depth + 1) for item in value], budget)
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, float) and not math.isfinite(value):
            raise WidgetRenderError("widget_data_invalid")
        return value
    raise WidgetRenderError("widget_data_invalid")


def _render_jinja(
    template: str,
    data: Mapping[str, object],
    *,
    timeout: float,
    loop_limit: int,
) -> str:
    if not isinstance(template, str) or not template.strip():
        raise WidgetRenderError(
            "template_required",
            stage=WidgetRenderStage.VALIDATE,
            reason="template_required",
        )
    if len(template.encode("utf-8")) > _MAX_TEMPLATE_BYTES:
        raise WidgetRenderError(
            "template_too_large",
            stage=WidgetRenderStage.VALIDATE,
            reason="template_too_large",
        )
    try:
        _validate_data(data)
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.DATA
            if exc.code == "widget_data_invalid"
            else WidgetRenderStage.VALIDATE,
        )
        raise
    budget = _LoopBudget(loop_limit, time.monotonic() + timeout)
    try:
        wrapped = _wrap(data, budget)
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.DATA
            if exc.code == "widget_data_invalid"
            else WidgetRenderStage.VALIDATE,
        )
        raise
    if not isinstance(wrapped, _TrackedDict):
        raise WidgetRenderError(
            "widget_data_invalid",
            stage=WidgetRenderStage.DATA,
            reason="widget_data_invalid",
        )
    context = {key: wrapped._data[key] for key in wrapped._data}
    env = _environment(budget)

    def work() -> str:
        budget.check_deadline()
        try:
            compiled = env.from_string(template)
        except TemplateSyntaxError as exc:
            raise WidgetRenderError(
                "template_invalid",
                stage=WidgetRenderStage.RENDER,
                reason="render_syntax_error",
            ) from exc
        except SecurityError as exc:
            raise WidgetRenderError(
                "template_unsafe",
                stage=WidgetRenderStage.RENDER,
                reason="template_unsafe",
            ) from exc
        budget.check_deadline()
        try:
            rendered = compiled.render(context)
        except SecurityError as exc:
            raise WidgetRenderError(
                "render_failed",
                stage=WidgetRenderStage.RENDER,
                reason="template_unsafe",
            ) from exc
        except TemplateError as exc:
            raise WidgetRenderError(
                "render_failed",
                stage=WidgetRenderStage.RENDER,
                reason="render_template_error",
            ) from exc
        budget.check_deadline()
        return rendered

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(work)
    timed_out = False
    try:
        rendered = future.result(timeout=timeout)
    except FutureTimeout as exc:
        timed_out = True
        budget.cancel()
        future.cancel()
        wait_futures([future], timeout=_CANCEL_GRACE_SECONDS)
        raise WidgetRenderError(
            "render_timeout",
            stage=WidgetRenderStage.RENDER,
            reason="render_timeout",
        ) from exc
    except WidgetRenderError as exc:
        _annotate_failure(exc, WidgetRenderStage.RENDER)
        raise
    except SecurityError as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.RENDER,
            reason="template_unsafe",
        ) from exc
    except TemplateError as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.RENDER,
            reason="render_template_error",
        ) from exc
    except (TypeError, ValueError, KeyError) as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.RENDER,
            reason="render_failed",
        ) from exc
    except Exception as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.RENDER,
            reason="render_failed",
        ) from exc
    finally:
        if timed_out and not future.done():
            executor.shutdown(wait=False, cancel_futures=True)
        else:
            executor.shutdown(wait=True, cancel_futures=True)
    if not isinstance(rendered, str):
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.RENDER,
            reason="render_failed",
        )
    if len(rendered.encode("utf-8")) > MAX_RENDER_BYTES:
        raise WidgetRenderError(
            "render_too_large",
            stage=WidgetRenderStage.RENDER,
            reason="render_too_large",
        )
    try:
        return sanitize_html(rendered)
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.SANITIZE,
            "render_too_large" if exc.code == "render_too_large" else "sanitize_failed",
        )
        raise
    except Exception as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.SANITIZE,
            reason="sanitize_failed",
        ) from exc


def render_template(
    template: str,
    data: Mapping[str, object],
    *,
    timeout: float = DEFAULT_RENDER_TIMEOUT_SECONDS,
    loop_limit: int = MAX_LOOP_ITERATIONS,
) -> str:
    """Render one Jinja2 template under sandbox and resource limits."""
    timer = MonotonicTimer()
    try:
        return _render_jinja(template, data, timeout=timeout, loop_limit=loop_limit)
    except WidgetRenderError as exc:
        if not _WIDGET_RENDER_ACTIVE.get():
            _emit_widget_render_failed(
                stage=exc.stage or WidgetRenderStage.RENDER,
                reason=exc.reason or exc.code,
                duration_ms=timer.elapsed_ms(),
                mode="generated",
                widget_id=None,
                is_generated=True,
            )
        raise


class _TextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["text"] = "text"
    text: str = Field(max_length=4000)


class _MetricItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(max_length=200)
    value: str = Field(max_length=200)
    tone: Tone = "neutral"


class _MetricsBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["metrics"] = "metrics"
    items: tuple[_MetricItem, ...] = Field(max_length=20)


class _TableBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["table"] = "table"
    columns: tuple[str, ...] = Field(max_length=12)
    rows: tuple[tuple[str, ...], ...] = Field(max_length=100)


class _ListBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["list"] = "list"
    items: tuple[str, ...] = Field(max_length=100)


class _BadgeBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["badge"] = "badge"
    label: str = Field(max_length=200)
    tone: Tone = "neutral"


type _Block = Annotated[
    _TextBlock | _MetricsBlock | _TableBlock | _ListBlock | _BadgeBlock,
    Field(discriminator="type"),
]


class _DeclarativeWidget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    title: str | None = Field(default=None, max_length=200)
    subtitle: str | None = Field(default=None, max_length=400)
    blocks: tuple[_Block, ...] = Field(max_length=50)


def _resolve_refs(value: object, data: Mapping[str, object], depth: int = 0) -> object:
    if depth > MAX_DATA_DEPTH:
        raise WidgetRenderError("widget_source_too_deep")
    if isinstance(value, dict):
        if set(value.keys()) == {"$ref"}:
            path = value.get("$ref")
            if not isinstance(path, str) or not path:
                raise WidgetRenderError("widget_source_invalid")
            current: object = data
            for segment in path.split("."):
                if isinstance(current, Mapping) and segment in current:
                    current = current[segment]
                elif (
                    isinstance(current, list)
                    and segment.isdigit()
                    and int(segment) < len(current)
                ):
                    current = current[int(segment)]
                else:
                    raise WidgetRenderError("widget_data_missing")
            if isinstance(current, str):
                return current
            if isinstance(current, (int, float, bool)):
                return str(current)
            if current is None:
                return ""
            raise WidgetRenderError("widget_data_missing")
        return {
            str(key): _resolve_refs(item, data, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_resolve_refs(item, data, depth + 1) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise WidgetRenderError("widget_source_invalid")


def _escape(value: str) -> str:
    return html_lib.escape(value, quote=True)


def _render_declarative(
    source: Mapping[str, object],
    data: Mapping[str, object],
) -> str:
    if not isinstance(source, dict):
        raise WidgetRenderError(
            "widget_source_invalid",
            stage=WidgetRenderStage.VALIDATE,
            reason="widget_source_invalid",
        )
    try:
        _validate_data(data)
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.DATA
            if exc.code == "widget_data_invalid"
            else WidgetRenderStage.VALIDATE,
        )
        raise
    try:
        _check_depth(source)
    except WidgetRenderError as exc:
        _annotate_failure(exc, WidgetRenderStage.VALIDATE, "widget_source_too_deep")
        raise
    try:
        source_bytes = _json_bytes(source)
    except WidgetRenderError as exc:
        _annotate_failure(exc, WidgetRenderStage.VALIDATE, "widget_source_invalid")
        raise
    if source_bytes > MAX_SOURCE_BYTES:
        raise WidgetRenderError(
            "widget_source_too_large",
            stage=WidgetRenderStage.VALIDATE,
            reason="widget_source_too_large",
        )
    try:
        resolved = _resolve_refs(source, data)
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.DATA
            if exc.code == "widget_data_missing"
            else WidgetRenderStage.VALIDATE,
        )
        raise
    try:
        widget = _DeclarativeWidget.model_validate(resolved)
    except ValidationError as exc:
        raise WidgetRenderError(
            "widget_source_invalid",
            stage=WidgetRenderStage.VALIDATE,
            reason="widget_source_invalid",
        ) from exc
    parts: list[str] = ['<section class="pda-widget" data-widget-mode="guideline">']
    if widget.title:
        parts.append(
            f'<header class="pda-widget-header"><h3>{_escape(widget.title)}</h3>'
        )
        if widget.subtitle:
            parts.append(
                f'<p class="pda-widget-subtitle">{_escape(widget.subtitle)}</p>'
            )
        parts.append("</header>")
    elif widget.subtitle:
        parts.append(
            f'<header class="pda-widget-header"><p class="pda-widget-subtitle">{_escape(widget.subtitle)}</p></header>'
        )
    for block in widget.blocks:
        if isinstance(block, _TextBlock):
            parts.append(f'<p class="pda-widget-text">{_escape(block.text)}</p>')
        elif isinstance(block, _BadgeBlock):
            parts.append(
                f'<span class="pda-widget-badge pda-tone-{block.tone}">{_escape(block.label)}</span>'
            )
        elif isinstance(block, _ListBlock):
            items = "".join(f"<li>{_escape(item)}</li>" for item in block.items)
            parts.append(f'<ul class="pda-widget-list">{items}</ul>')
        elif isinstance(block, _MetricsBlock):
            metrics = "".join(
                f'<div class="pda-widget-metric pda-tone-{item.tone}">'
                f'<span class="pda-widget-metric-label">{_escape(item.label)}</span>'
                f'<strong class="pda-widget-metric-value">{_escape(item.value)}</strong>'
                "</div>"
                for item in block.items
            )
            parts.append(f'<div class="pda-widget-metrics">{metrics}</div>')
        elif isinstance(block, _TableBlock):
            columns = len(block.columns)
            for row in block.rows:
                if len(row) != columns:
                    raise WidgetRenderError(
                        "widget_source_invalid",
                        stage=WidgetRenderStage.VALIDATE,
                        reason="widget_source_invalid",
                    )
            header = "".join(f"<th>{_escape(column)}</th>" for column in block.columns)
            body = "".join(
                "<tr>" + "".join(f"<td>{_escape(cell)}</td>" for cell in row) + "</tr>"
                for row in block.rows
            )
            parts.append(
                f'<table class="pda-widget-table"><thead><tr>{header}</tr></thead>'
                f"<tbody>{body}</tbody></table>"
            )
    parts.append("</section>")
    try:
        return sanitize_html("".join(parts))
    except WidgetRenderError as exc:
        _annotate_failure(
            exc,
            WidgetRenderStage.SANITIZE,
            "render_too_large" if exc.code == "render_too_large" else "sanitize_failed",
        )
        raise
    except Exception as exc:
        raise WidgetRenderError(
            "render_failed",
            stage=WidgetRenderStage.SANITIZE,
            reason="sanitize_failed",
        ) from exc


def render_declarative(
    source: Mapping[str, object],
    data: Mapping[str, object],
) -> str:
    """Render model-produced declarative widget JSON with the trusted renderer."""
    timer = MonotonicTimer()
    try:
        return _render_declarative(source, data)
    except WidgetRenderError as exc:
        if not _WIDGET_RENDER_ACTIVE.get():
            _emit_widget_render_failed(
                stage=exc.stage or WidgetRenderStage.VALIDATE,
                reason=exc.reason or exc.code,
                duration_ms=timer.elapsed_ms(),
                mode="guideline",
                widget_id=None,
                is_generated=False,
            )
        raise


class WidgetEngine:
    """Resolve and render widgets for one owner using the three ADR-015 paths."""

    def __init__(
        self,
        repository: IntegrationRepository | None = None,
        *,
        timeout_seconds: float = DEFAULT_RENDER_TIMEOUT_SECONDS,
        loop_limit: int = MAX_LOOP_ITERATIONS,
    ) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Widget render timeout must be positive")
        self.repository = repository
        self.timeout_seconds = timeout_seconds
        self.loop_limit = loop_limit

    async def _find_widget(
        self, owner_id: UUID, widget_id: str
    ) -> tuple[WidgetSpec, object] | None:
        if self.repository is None:
            return None
        for integration in await self.repository.list_integrations(owner_id):
            if not integration.enabled:
                continue
            for spec in await self.repository.list_widgets(owner_id, integration.id):
                if spec.enabled and spec.widget_id == widget_id:
                    return spec, integration
        return None

    async def render(self, owner_id: UUID, request: WidgetRequest) -> RenderedWidget:
        diagnostics = _WidgetRenderDiagnostics(
            mode=request.mode,
            widget_id=request.widget_id,
            is_generated=request.mode == "generated",
        )
        timer = MonotonicTimer()
        token = _WIDGET_RENDER_ACTIVE.set(True)
        try:
            if request.mode == "template":
                return await self._render_registered(owner_id, request, diagnostics)
            if request.mode == "guideline":
                return await self._render_guideline(owner_id, request, diagnostics)
            return await self._render_generated(request, diagnostics)
        except WidgetRenderError as exc:
            diagnostics.emit_failure(
                stage=exc.stage,
                reason=exc.reason or exc.code,
                duration_ms=timer.elapsed_ms(),
            )
            raise
        except Exception:
            diagnostics.emit_failure(
                stage=diagnostics.stage,
                reason=_unexpected_reason(diagnostics.stage),
                duration_ms=timer.elapsed_ms(),
            )
            raise
        finally:
            _WIDGET_RENDER_ACTIVE.reset(token)

    async def _render_registered(
        self,
        owner_id: UUID,
        request: WidgetRequest,
        diagnostics: _WidgetRenderDiagnostics,
    ) -> RenderedWidget:
        diagnostics.stage = WidgetRenderStage.LOOKUP
        if not request.widget_id:
            raise WidgetRenderError(
                "widget_id_required",
                stage=WidgetRenderStage.LOOKUP,
                reason="widget_id_required",
            )
        if request.template is not None or request.source is not None:
            raise WidgetRenderError(
                "widget_payload_not_allowed",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_payload_not_allowed",
            )
        found = await self._find_widget(owner_id, request.widget_id)
        if found is None:
            raise WidgetRenderError(
                "widget_not_found",
                stage=WidgetRenderStage.LOOKUP,
                reason="widget_not_found",
            )
        spec, _integration = found
        diagnostics.widget_id = spec.widget_id
        diagnostics.widget_version = spec.version
        diagnostics.stage = WidgetRenderStage.MODE_CHECK
        if spec.mode is not WidgetMode.TEMPLATE:
            raise WidgetRenderError(
                "widget_mode_mismatch",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_mode_mismatch",
            )
        if not spec.template:
            raise WidgetRenderError(
                "widget_mode_mismatch",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_template_required",
            )
        diagnostics.template_hash = spec.template_hash or template_hash(spec.template)
        diagnostics.stage = WidgetRenderStage.DATA
        html = await self._render_jinja_async(spec.template, request.data)
        return RenderedWidget(
            widget_id=spec.widget_id,
            mode="template",
            html=html,
            template_hash=spec.template_hash or template_hash(spec.template),
            version=spec.version,
            template=spec.template,
            data=dict(request.data),
        )

    async def _render_guideline(
        self,
        owner_id: UUID,
        request: WidgetRequest,
        diagnostics: _WidgetRenderDiagnostics,
    ) -> RenderedWidget:
        diagnostics.stage = WidgetRenderStage.MODE_CHECK
        if request.source is None:
            raise WidgetRenderError(
                "widget_source_required",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_source_required",
            )
        if request.template is not None:
            raise WidgetRenderError(
                "widget_payload_not_allowed",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_payload_not_allowed",
            )
        guideline: str | None = None
        version = 1
        if request.widget_id is not None:
            diagnostics.stage = WidgetRenderStage.LOOKUP
            found = await self._find_widget(owner_id, request.widget_id)
            if found is None:
                raise WidgetRenderError(
                    "widget_not_found",
                    stage=WidgetRenderStage.LOOKUP,
                    reason="widget_not_found",
                )
            spec, _integration = found
            diagnostics.widget_id = spec.widget_id
            diagnostics.widget_version = spec.version
            diagnostics.template_hash = spec.template_hash or None
            diagnostics.stage = WidgetRenderStage.MODE_CHECK
            if spec.mode is not WidgetMode.GUIDELINE:
                raise WidgetRenderError(
                    "widget_mode_mismatch",
                    stage=WidgetRenderStage.MODE_CHECK,
                    reason="widget_mode_mismatch",
                )
            if not spec.guideline:
                raise WidgetRenderError(
                    "widget_mode_mismatch",
                    stage=WidgetRenderStage.MODE_CHECK,
                    reason="widget_source_required",
                )
            guideline = spec.guideline
            version = spec.version
        try:
            diagnostics.template_hash = canonical_hash(request.source)
        except Exception:  # noqa: BLE001 - diagnostic metadata is best effort
            diagnostics.template_hash = None
        diagnostics.stage = WidgetRenderStage.DATA
        html = await self._render_declarative_async(request.source, request.data)
        return RenderedWidget(
            widget_id=request.widget_id,
            mode="guideline",
            html=html,
            template_hash=canonical_hash(request.source),
            version=version,
            guideline=guideline,
            source=dict(request.source),
            data=dict(request.data),
        )

    async def _render_generated(
        self,
        request: WidgetRequest,
        diagnostics: _WidgetRenderDiagnostics,
    ) -> RenderedWidget:
        diagnostics.stage = WidgetRenderStage.MODE_CHECK
        if request.template is None:
            raise WidgetRenderError(
                "widget_template_required",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_template_required",
            )
        if request.widget_id is not None or request.source is not None:
            raise WidgetRenderError(
                "widget_payload_not_allowed",
                stage=WidgetRenderStage.MODE_CHECK,
                reason="widget_payload_not_allowed",
            )
        diagnostics.template_hash = template_hash(request.template)
        diagnostics.stage = WidgetRenderStage.DATA
        html = await self._render_jinja_async(request.template, request.data)
        return RenderedWidget(
            widget_id=None,
            mode="generated",
            html=html,
            template_hash=template_hash(request.template),
            version=1,
            template=request.template,
            data=dict(request.data),
        )

    async def _render_jinja_async(
        self, template: str, data: Mapping[str, object]
    ) -> str:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    render_template,
                    template,
                    data,
                    timeout=self.timeout_seconds,
                    loop_limit=self.loop_limit,
                ),
                timeout=self.timeout_seconds + 0.1,
            )
        except TimeoutError as exc:
            raise WidgetRenderError(
                "render_timeout",
                stage=WidgetRenderStage.RENDER,
                reason="render_timeout",
            ) from exc
        except WidgetRenderError:
            raise
        except Exception as exc:
            raise WidgetRenderError(
                "render_failed",
                stage=WidgetRenderStage.RENDER,
                reason="render_failed",
            ) from exc

    async def _render_declarative_async(
        self, source: Mapping[str, object], data: Mapping[str, object]
    ) -> str:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(render_declarative, source, data),
                timeout=self.timeout_seconds,
            )
        except TimeoutError as exc:
            raise WidgetRenderError(
                "render_timeout",
                stage=WidgetRenderStage.RENDER,
                reason="render_timeout",
            ) from exc
        except WidgetRenderError:
            raise
        except Exception as exc:
            raise WidgetRenderError(
                "render_failed",
                stage=WidgetRenderStage.RENDER,
                reason="render_failed",
            ) from exc


class WidgetRenderArguments(ToolArguments):
    """Server render tool arguments: widget id/data plus the mode-specific payload."""

    model_config = ToolArguments.model_config
    mode: RenderMode = "template"
    widget_id: str | None = None
    template: str | None = None
    source: dict[str, Any] | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _ignore_legacy_placement(cls, data: object) -> object:
        if isinstance(data, dict) and "placement" in data:
            cleaned = dict(data)
            cleaned.pop("placement")
            return cleaned
        return data


def build_widget_render_tool(
    engine: WidgetEngine,
    owner_id: UUID | Callable[[], Awaitable[UUID]],
    *,
    resource_id: str = "widget",
    roles: frozenset[str] = frozenset({"owner"}),
    definition: ToolDefinition | None = None,
    on_rendered: Callable[[RenderedWidget], None] | None = None,
    compact: bool = False,
) -> RegisteredTool:
    """Register the server-side render tool under the widget audit namespace."""

    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, Any]:
        del trace
        args = cast(WidgetRenderArguments, arguments)
        if isinstance(owner_id, UUID):
            resolved_owner = owner_id
        else:
            resolved_owner = await owner_id()
        try:
            rendered = await engine.render(
                resolved_owner,
                WidgetRequest(
                    mode=args.mode,
                    widget_id=args.widget_id,
                    template=args.template,
                    source=args.source,
                    data=dict(args.data),
                ),
            )
        except WidgetRenderError as exc:
            if exc.code == "render_timeout":
                raise TimeoutError("Widget render timed out") from exc
            raise
        if on_rendered is not None:
            persist_timer = MonotonicTimer()
            try:
                on_rendered(rendered)
            except Exception:
                _emit_widget_render_failed(
                    stage=WidgetRenderStage.PERSIST,
                    reason="persist_failed",
                    duration_ms=persist_timer.elapsed_ms(),
                    mode=rendered.mode,
                    widget_id=rendered.widget_id,
                    is_generated=rendered.mode == "generated",
                    widget_version=rendered.version,
                    template_hash=rendered.template_hash,
                )
                raise
        if compact:
            return {
                "widget_id": rendered.widget_id,
                "mode": rendered.mode,
                "template_hash": rendered.template_hash,
                "version": rendered.version,
                "rendered": True,
            }
        return {
            "widget_id": rendered.widget_id,
            "mode": rendered.mode,
            "html": rendered.html,
            "template_hash": rendered.template_hash,
            "version": rendered.version,
        }

    if definition is None:
        definition = ToolDefinition(
            tool_id="widget.render",
            effect=Effect.SERVER_READ,
            argument_type=WidgetRenderArguments,
            roles=roles,
            resources=frozenset({resource_id}),
            enabled=True,
            transport="native",
            audit_namespace="widget",
        )
    return RegisteredTool(
        definition=definition,
        invoke=invoke,
        description=(
            "Render a read-only widget on the server using a registered widget "
            "template or guideline. Provide widget_id and data (and source for a "
            "guideline) without resource_id. Never invent a widget or template."
        ),
    )


__all__ = [
    "DEFAULT_RENDER_TIMEOUT_SECONDS",
    "MAX_DATA_BYTES",
    "MAX_INTERMEDIATE_FILTER_BYTES",
    "MAX_LOOP_ITERATIONS",
    "MAX_RENDER_BYTES",
    "MAX_SOURCE_BYTES",
    "RenderedWidget",
    "WidgetEngine",
    "WidgetRenderArguments",
    "WidgetRenderError",
    "WidgetRenderStage",
    "WidgetRequest",
    "build_widget_render_tool",
    "render_declarative",
    "render_template",
    "sanitize_html",
]
