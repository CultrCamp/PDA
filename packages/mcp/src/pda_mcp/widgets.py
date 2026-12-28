"""Sandboxed widget engine for the three ADR-015 render paths.

1. ``template``: a registered Jinja2 template cached from a widget MCP.
2. ``guideline``: model-produced declarative widget JSON rendered by the
   trusted generic renderer.
3. ``generated``: a model-generated Jinja2 template.

Every path uses a ``SandboxedEnvironment`` with autoescape and
``StrictUndefined``, bounded template/data/render sizes, bounded loop
iterations, a wall-clock timeout, and an ``nh3`` allow-list sanitizer. Widgets
are read-only; no script, form, event handler, or external resource survives.
"""

from __future__ import annotations

import asyncio
import functools
import html as html_lib
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import nh3
from jinja2 import StrictUndefined, TemplateError, TemplateSyntaxError, nodes
from jinja2.sandbox import SandboxedEnvironment, SecurityError
from jinja2.visitor import NodeTransformer, NodeVisitor
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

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


class WidgetRenderError(ValueError):
    """A widget request failed validation, rendering, or sanitization."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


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
    __slots__ = ("deadline", "limit", "remaining")

    def __init__(self, limit: int, deadline: float | None = None) -> None:
        self.limit = limit
        self.remaining = limit
        self.deadline = deadline

    def check_deadline(self) -> None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise WidgetRenderError("render_timeout")

    def tick(self) -> None:
        self.check_deadline()
        self.remaining -= 1
        if self.remaining < 0:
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
        return self._data[key]

    def get(self, key: str, default: object = None) -> object:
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


def _bounded_iter(value: object, budget: _LoopBudget) -> Iterator[object]:
    if isinstance(value, (_TrackedList, _TrackedDict, _TrackedIterator)):
        yield from value
        return
    for item in cast(Iterable[object], value):
        budget.tick()
        yield item


class _ForbiddenFilterChecker(NodeVisitor):
    """Reject templates that reference the internal bounded-iterator filter."""

    def visit_Filter(self, node: nodes.Filter) -> None:
        if node.name == _BOUNDED_ITER_FILTER:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_For(self, node: nodes.For) -> None:
        if node.recursive:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_Name(self, node: nodes.Name) -> None:
        if node.name == _BOUNDED_ITER_FILTER:
            raise WidgetRenderError("template_unsafe")
        self.generic_visit(node)

    def visit_Const(self, node: nodes.Const) -> None:
        if node.value == _BOUNDED_ITER_FILTER:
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


_FORMAT_SPEC_RE = re.compile(
    r"%(?:\([^)]*\))?[-+#0 ]*(\*|\d+)?(?:\.(\*|\d+))?[hlL]?[diouxXeEfFgGcrsa%]"
)


def _check_format_size(
    value: object,
    format_args: tuple[Any, ...],
) -> None:
    text = value if isinstance(value, str) else str(value)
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


def _check_intermediate_size(value: str) -> None:
    if (
        len(value) > MAX_INTERMEDIATE_FILTER_BYTES
        or len(value.encode("utf-8")) > MAX_INTERMEDIATE_FILTER_BYTES
    ):
        raise WidgetRenderError("render_too_large")


def _bounded_filter(
    name: str,
    fn: Callable[..., Any],
    budget: _LoopBudget,
) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        budget.check_deadline()
        if name in {"center", "indent"}:
            default_width = 80 if name == "center" else 4
            width = args[1] if len(args) > 1 else kwargs.get("width", default_width)
            if isinstance(width, int) and width > MAX_INTERMEDIATE_FILTER_BYTES:
                raise WidgetRenderError("render_too_large")
        elif name == "format" and args:
            _check_format_size(args[0], args[1:])
        result = fn(*args, **kwargs)
        budget.check_deadline()
        if isinstance(result, str):
            _check_intermediate_size(result)
        elif isinstance(result, (list, tuple)) and len(result) > budget.limit:
            raise WidgetRenderError("render_loop_limit")
        return result

    return wrapper


_UNSAFE_STR_METHODS = frozenset(
    {"format", "format_map", "ljust", "rjust", "center", "zfill", "expandtabs"}
)


class _WidgetSandboxEnvironment(SandboxedEnvironment):
    intercepted_binops = frozenset({"*", "%", "**"})

    def __init__(self, budget: _LoopBudget, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._budget = budget
        self.filters = {
            name: _bounded_filter(name, fn, budget)
            for name, fn in self.filters.items()
            if name != _BOUNDED_ITER_FILTER
        }

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        if isinstance(obj, str) and attr in _UNSAFE_STR_METHODS:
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
        if isinstance(left, (str, list, tuple)) and isinstance(right, int):
            sequence, count = left, right
        elif isinstance(right, (str, list, tuple)) and isinstance(left, int):
            sequence, count = right, left
        else:
            return
        length = len(sequence) * max(count, 0)
        if isinstance(sequence, str):
            if length > MAX_RENDER_BYTES:
                raise WidgetRenderError("render_too_large")
        elif length > self._budget.limit:
            raise WidgetRenderError("render_loop_limit")

    def call(self, context: Any, obj: Any, *args: Any, **kwargs: Any) -> Any:
        self._budget.tick()
        return super().call(context, obj, *args, **kwargs)

    def call_binop(self, context: Any, operator: str, left: Any, right: Any) -> Any:
        self._budget.check_deadline()
        if operator == "*":
            if isinstance(left, (str, list, tuple, int)) and isinstance(right, int):
                self._check_multiplication(left, right)
            elif isinstance(right, (str, list, tuple, int)) and isinstance(left, int):
                self._check_multiplication(right, left)
        elif operator == "%" and isinstance(left, str):
            format_args = right if isinstance(right, tuple) else (right,)
            _check_format_size(left, format_args)
            result = super().call_binop(context, operator, left, right)
            if isinstance(result, str):
                _check_intermediate_size(result)
            return result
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
        return super().call_binop(context, operator, left, right)


def _environment(budget: _LoopBudget) -> SandboxedEnvironment:
    env = _WidgetSandboxEnvironment(budget, autoescape=True, undefined=StrictUndefined)

    def bounded_range(*args: int) -> _TrackedList:
        values = range(*args)
        if len(values) > MAX_LOOP_ITERATIONS:
            raise WidgetRenderError("render_loop_limit")
        return _TrackedList(list(values), budget)

    globals_map = cast(dict[str, Any], env.globals)
    globals_map["range"] = bounded_range
    globals_map.pop("lipsum", None)
    env.filters[_BOUNDED_ITER_FILTER] = lambda value: _bounded_iter(value, budget)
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
        raise WidgetRenderError("template_required")
    if len(template.encode("utf-8")) > _MAX_TEMPLATE_BYTES:
        raise WidgetRenderError("template_too_large")
    _validate_data(data)
    budget = _LoopBudget(loop_limit, time.monotonic() + timeout)
    context = _wrap(data, budget)
    if not isinstance(context, _TrackedDict):
        raise WidgetRenderError("widget_data_invalid")
    env = _environment(budget)

    def work() -> str:
        budget.check_deadline()
        try:
            compiled = env.from_string(template)
        except TemplateSyntaxError as exc:
            raise WidgetRenderError("template_invalid") from exc
        except SecurityError as exc:
            raise WidgetRenderError("template_unsafe") from exc
        budget.check_deadline()
        rendered = compiled.render(context)
        budget.check_deadline()
        return rendered

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(work)
    try:
        rendered = future.result(timeout=timeout)
    except FutureTimeout as exc:
        future.cancel()
        raise WidgetRenderError("render_timeout") from exc
    except WidgetRenderError:
        raise
    except (SecurityError, TemplateError, TypeError, ValueError, KeyError) as exc:
        raise WidgetRenderError("render_failed") from exc
    except Exception as exc:
        raise WidgetRenderError("render_failed") from exc
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if not isinstance(rendered, str):
        raise WidgetRenderError("render_failed")
    if len(rendered.encode("utf-8")) > MAX_RENDER_BYTES:
        raise WidgetRenderError("render_too_large")
    return sanitize_html(rendered)


def render_template(
    template: str,
    data: Mapping[str, object],
    *,
    timeout: float = DEFAULT_RENDER_TIMEOUT_SECONDS,
    loop_limit: int = MAX_LOOP_ITERATIONS,
) -> str:
    """Render one Jinja2 template under sandbox and resource limits."""
    return _render_jinja(template, data, timeout=timeout, loop_limit=loop_limit)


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


def render_declarative(
    source: Mapping[str, object],
    data: Mapping[str, object],
) -> str:
    """Render model-produced declarative widget JSON with the trusted renderer."""
    if not isinstance(source, dict):
        raise WidgetRenderError("widget_source_invalid")
    _validate_data(data)
    _check_depth(source)
    if _json_bytes(source) > MAX_SOURCE_BYTES:
        raise WidgetRenderError("widget_source_too_large")
    resolved = _resolve_refs(source, data)
    try:
        widget = _DeclarativeWidget.model_validate(resolved)
    except ValidationError as exc:
        raise WidgetRenderError("widget_source_invalid") from exc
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
                    raise WidgetRenderError("widget_source_invalid")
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
    return sanitize_html("".join(parts))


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
            if not integration.enabled or not integration.widget_enabled:
                continue
            for spec in await self.repository.list_widgets(owner_id, integration.id):
                if spec.enabled and spec.widget_id == widget_id:
                    return spec, integration
        return None

    async def render(self, owner_id: UUID, request: WidgetRequest) -> RenderedWidget:
        if request.mode == "template":
            return await self._render_registered(owner_id, request)
        if request.mode == "guideline":
            return await self._render_guideline(owner_id, request)
        return await self._render_generated(request)

    async def _render_registered(
        self, owner_id: UUID, request: WidgetRequest
    ) -> RenderedWidget:
        if not request.widget_id:
            raise WidgetRenderError("widget_id_required")
        if request.template is not None or request.source is not None:
            raise WidgetRenderError("widget_payload_not_allowed")
        found = await self._find_widget(owner_id, request.widget_id)
        if found is None:
            raise WidgetRenderError("widget_not_found")
        spec, _integration = found
        if spec.mode is not WidgetMode.TEMPLATE or not spec.template:
            raise WidgetRenderError("widget_mode_mismatch")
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
        self, owner_id: UUID, request: WidgetRequest
    ) -> RenderedWidget:
        if request.source is None:
            raise WidgetRenderError("widget_source_required")
        if request.template is not None:
            raise WidgetRenderError("widget_payload_not_allowed")
        guideline: str | None = None
        version = 1
        if request.widget_id is not None:
            found = await self._find_widget(owner_id, request.widget_id)
            if found is None:
                raise WidgetRenderError("widget_not_found")
            spec, _integration = found
            if spec.mode is not WidgetMode.GUIDELINE or not spec.guideline:
                raise WidgetRenderError("widget_mode_mismatch")
            guideline = spec.guideline
            version = spec.version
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

    async def _render_generated(self, request: WidgetRequest) -> RenderedWidget:
        if request.template is None:
            raise WidgetRenderError("widget_template_required")
        if request.widget_id is not None or request.source is not None:
            raise WidgetRenderError("widget_payload_not_allowed")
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
            raise WidgetRenderError("render_timeout") from exc
        except WidgetRenderError:
            raise
        except Exception as exc:
            raise WidgetRenderError("render_failed") from exc

    async def _render_declarative_async(
        self, source: Mapping[str, object], data: Mapping[str, object]
    ) -> str:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(render_declarative, source, data),
                timeout=self.timeout_seconds,
            )
        except TimeoutError as exc:
            raise WidgetRenderError("render_timeout") from exc
        except WidgetRenderError:
            raise
        except Exception as exc:
            raise WidgetRenderError("render_failed") from exc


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
            on_rendered(rendered)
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
            "Render a read-only widget on the server using a registered template, "
            "a guideline source, or a generated template. Provide widget_id and data "
            "(and source/template when required) without resource_id."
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
    "WidgetRequest",
    "build_widget_render_tool",
    "render_declarative",
    "render_template",
    "sanitize_html",
]
