"""Sandboxed widget engine: three render paths, limits, sanitization, tool (ADR-015)."""

from __future__ import annotations

import asyncio
import threading
import time
import tracemalloc
from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.widgets import (
    MAX_LOOP_ITERATIONS,
    RenderedWidget,
    WidgetEngine,
    WidgetRenderArguments,
    WidgetRenderError,
    WidgetRequest,
    _environment,
    _LoopBudget,
    build_widget_render_tool,
    render_declarative,
    render_template,
    sanitize_html,
)
from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import Principal, ToolRegistry, Trace

HTTP_HOST = "mcp.example.test"


def _assert_render_error_with_small_peak(
    template: str,
    code: str,
    *,
    data: dict[str, object] | None = None,
    peak_limit: int = 4_000_000,
) -> None:
    tracemalloc.start()
    try:
        with pytest.raises(WidgetRenderError, match=code):
            render_template(template, data or {})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < peak_limit


def _assert_render_too_large_with_small_peak(
    template: str, *, peak_limit: int = 4_000_000
) -> None:
    _assert_render_error_with_small_peak(
        template, "render_too_large", peak_limit=peak_limit
    )


def _render_binop(operator: str, left: object, right: object) -> object:
    budget = _LoopBudget(MAX_LOOP_ITERATIONS)
    env = _environment(budget)
    return env.call_binop(None, operator, left, right)  # type: ignore[arg-type]


def _manager(store: InMemoryIntegrationStore) -> MCPManager:
    manager = MCPManager(store, http_allowlist=frozenset({HTTP_HOST}))

    async def discover(integration, config):
        return [{"inputSchema": {"type": "object"}, "name": "status"}]

    async def widgets(integration, config):
        return [
            {
                "widget_id": "card",
                "mode": "template",
                "template": "<section><p>{{ state }}</p></section>",
                "version": 3,
            },
            {
                "widget_id": "guide",
                "mode": "guideline",
                "guideline": "render status cards",
            },
        ]

    manager.discover = discover
    manager.discover_widgets = widgets
    return manager


def _integration() -> IntegrationCreate:
    return IntegrationCreate(
        label="monitoring",
        kind=IntegrationKind.MCP_HTTP,
        endpoint=f"https://{HTTP_HOST}/mcp",
    )


def test_registered_template_path_resolves_widget_and_metadata() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = _manager(store)
        owner = uuid4()
        await manager.register(owner, _integration())
        engine = WidgetEngine(store)
        rendered = await engine.render(
            owner,
            WidgetRequest(
                mode="template",
                widget_id="card",
                data={"state": "<b>ok</b>"},
            ),
        )
        assert rendered.mode == "template"
        assert not hasattr(rendered, "placement")
        assert "placement" not in RenderedWidget.__dataclass_fields__
        assert rendered.version == 3
        assert rendered.widget_id == "card"
        assert rendered.html == "<section><p>&lt;b&gt;ok&lt;/b&gt;</p></section>"
        assert rendered.template == "<section><p>{{ state }}</p></section>"

        # Missing widget, wrong mode and disabled integration fail closed.
        with pytest.raises(WidgetRenderError, match="widget_not_found"):
            await engine.render(
                owner, WidgetRequest(mode="template", widget_id="missing")
            )
        with pytest.raises(WidgetRenderError, match="widget_mode_mismatch"):
            await engine.render(
                owner, WidgetRequest(mode="template", widget_id="guide")
            )
        await manager.update(
            owner,
            (await manager.list_integrations(owner))[0].id,
            IntegrationUpdate(enabled=False),
        )
        with pytest.raises(WidgetRenderError, match="widget_not_found"):
            await engine.render(owner, WidgetRequest(mode="template", widget_id="card"))

    asyncio.run(exercise())


def test_guideline_path_renders_declarative_json_with_data_refs() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = _manager(store)
        owner = uuid4()
        await manager.register(owner, _integration())
        engine = WidgetEngine(store)
        source = {
            "title": "서버 상태",
            "blocks": [
                {"type": "badge", "label": {"$ref": "status"}, "tone": "ok"},
                {
                    "type": "metrics",
                    "items": [{"label": "CPU", "value": {"$ref": "cpu"}}],
                },
                {"type": "list", "items": [{"$ref": "notes.0"}, "직접 값"]},
                {
                    "type": "table",
                    "columns": ["이름", "값"],
                    "rows": [[{"$ref": "rows.0.name"}, {"$ref": "rows.0.value"}]],
                },
                {"type": "text", "text": {"$ref": "danger"}},
            ],
        }
        data = {
            "status": "정상",
            "cpu": 12,
            "notes": ["첫 메모"],
            "rows": [{"name": "a", "value": "b"}],
            "danger": "<script>alert(1)</script>",
        }
        rendered = await engine.render(
            owner,
            WidgetRequest(
                mode="guideline",
                widget_id="guide",
                source=source,
                data=data,
            ),
        )
        assert rendered.mode == "guideline"
        assert not hasattr(rendered, "placement")
        assert rendered.guideline == "render status cards"
        assert rendered.widget_id == "guide"
        assert rendered.source == source
        assert rendered.data == data
        assert "정상" in rendered.html and "CPU" in rendered.html
        assert "<script" not in rendered.html
        assert "&lt;script&gt;" in rendered.html

        with pytest.raises(WidgetRenderError, match="widget_data_missing"):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="guideline",
                    widget_id="guide",
                    source={"blocks": [{"type": "text", "text": {"$ref": "nope"}}]},
                    data={},
                ),
            )

    asyncio.run(exercise())


def test_generated_template_path_stores_source_and_data() -> None:
    async def exercise() -> None:
        engine = WidgetEngine()
        rendered = await engine.render(
            uuid4(),
            WidgetRequest(
                mode="generated",
                template="<p>{{ value }}</p>",
                data={"value": "ok"},
            ),
        )
        assert rendered.mode == "generated"
        assert rendered.widget_id is None
        assert not hasattr(rendered, "placement")
        assert rendered.html == "<p>ok</p>"
        assert rendered.template == "<p>{{ value }}</p>"
        assert rendered.data == {"value": "ok"}
        assert len(rendered.template_hash) == 64

        with pytest.raises(WidgetRenderError, match="widget_template_required"):
            await engine.render(uuid4(), WidgetRequest(mode="generated"))

    asyncio.run(exercise())


def test_sanitizer_removes_scripts_event_handlers_and_unsafe_urls() -> None:
    dirty = (
        '<div onclick="alert(1)" style="background:url(x)">'
        "<script>alert(1)</script>"
        '<a href="javascript:alert(1)">bad</a>'
        '<a href="https://example.invalid/ok">good</a>'
        "<iframe src='https://evil.invalid'></iframe>"
        '<img src="x" onerror="alert(1)">'
        "</div>"
    )
    cleaned = sanitize_html(dirty)
    assert "<script" not in cleaned
    assert "onclick" not in cleaned
    assert "onerror" not in cleaned
    assert "<iframe" not in cleaned
    assert "<img" not in cleaned
    assert "javascript:" not in cleaned
    assert 'href="https://example.invalid/ok"' in cleaned
    assert 'rel="noopener noreferrer"' in cleaned


def test_template_autoescape_and_double_encoding_stay_text() -> None:
    html = render_template(
        "<p>{{ value }}</p>",
        {"value": "&lt;script&gt;alert(1)&lt;/script&gt;"},
    )
    assert html == "<p>&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;</p>"

    raw = render_template(
        "<p>{{ value }}</p>",
        {"value": "<img src=x onerror=alert(1)>"},
    )
    assert raw == "<p>&lt;img src=x onerror=alert(1)&gt;</p>"

    # A template trying to bypass autoescape with |safe is still sanitized.
    safe = render_template(
        "<p>{{ value|safe }}</p>", {"value": "<script>alert(1)</script>ok"}
    )
    assert safe == "<p>ok</p>"


def test_template_injection_and_strict_undefined_fail() -> None:
    with pytest.raises(WidgetRenderError, match="render_failed"):
        render_template("{{ ''.__class__.__mro__[1].__subclasses__() }}", {})
    with pytest.raises(WidgetRenderError, match="render_failed"):
        render_template("<p>{{ missing_variable }}</p>", {})


def test_template_limits_reject_loops_size_and_missing_data() -> None:
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template("{% for i in range(100000) %}{{ i }}{% endfor %}", {})
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template(
            "{% for i in range(100) %}{% for j in range(100) %}{% endfor %}{% endfor %}",
            {},
        )
    with pytest.raises(WidgetRenderError, match="template_too_large"):
        render_template("x" * 65537, {})
    with pytest.raises(WidgetRenderError, match="widget_data_too_large"):
        render_template("<p>{{ x }}</p>", {"x": "y" * 33000})
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("z" * 20000, {})
    with pytest.raises(WidgetRenderError, match="widget_data_too_deep"):
        deep: object = 1
        for _ in range(12):
            deep = {"x": deep}
        render_template("<p>x</p>", {"root": deep})


def test_render_timeout_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(template: str, data: object, **kwargs: object) -> str:
        del template, data, kwargs
        time.sleep(0.5)
        return "<p>late</p>"

    monkeypatch.setattr("pda_mcp.widgets.render_template", slow)

    async def exercise() -> None:
        engine = WidgetEngine(timeout_seconds=0.05)
        with pytest.raises(WidgetRenderError, match="render_timeout"):
            await engine.render(
                uuid4(),
                WidgetRequest(mode="generated", template="<p>x</p>"),
            )

    asyncio.run(exercise())


def test_template_multiplication_is_bounded_before_allocating() -> None:
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ 'a' * 100000000 }}", {})
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{% for c in 'a' * 100000000 %}{% endfor %}", {})
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template("{{ [1] * 100000 }}", {})
    assert time.monotonic() - started < 0.5


def test_bytes_and_bytearray_multiplication_is_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak("{{ ('a'.encode()) * 20000000 }}")
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        _render_binop("*", bytearray(b"a"), 20_000_000)
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_string_and_bytes_methods_are_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak(
        "{{ ('a' * 4000).replace('a', 'b' * 4000) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ ('a' * 4000)|replace('a', 'b' * 4000) }}"
    )
    _assert_render_too_large_with_small_peak("{{ ('a' * 16000).join(['b'] * 1000) }}")
    _assert_render_too_large_with_small_peak("{{ (['b'] * 1000)|join('a' * 16000) }}")
    _assert_render_too_large_with_small_peak(
        "{{ (('a' * 4000).encode()).replace('a'.encode(), ('b' * 4000).encode()) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ (('a' * 16000).encode()).join(['b'.encode()] * 1000) }}"
    )
    assert (
        render_template("{{ 'a-b'.replace('-', '+') }} {{ '-'.join(['a', 'b']) }}", {})
        == "a+b a-b"
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_bytes_percent_format_is_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak("{{ ('%20000000d'.encode()) % 1 }}")
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_join_rejects_nested_container_repr_amplification() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak("{{ ([['a' * 50] * 500] * 200)|join }}")
    _assert_render_too_large_with_small_peak("{{ ([['a'] * 5000] * 5000)|join }}")
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_join_attribute_resolution_is_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_error_with_small_peak(
        "{{ (items * 1000)|join(',', attribute='x') }}",
        "render_too_large",
        data={"items": [{"x": "a" * 16000}]},
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_replace_filter_precheck_matches_escaping_and_bytes_normalization() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak(
        "{{ ('&' * 3000)|replace('amp', ('b' * 3000)|safe) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ (('a' * 4000).encode())|replace('a', 'b' * 4000) }}"
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_replace_filter_keyword_arguments_are_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak(
        "{{ ('a'|center(3000))|replace(old=' ', new='b'|center(3000)) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ ('a'|center(16000))|replace(old=' ', new='b'|center(16000)) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ ['a'*4000]|map('replace', old='a', new='b'*4000)|first }}"
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_format_filter_keyword_mapping_values_are_bounded() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_too_large_with_small_peak(
        "{{ '%s'|format(x=([['a' * 50] * 500] * 200)) }}"
    )
    _assert_render_too_large_with_small_peak(
        "{{ '%s'|format(x=([['a'] * 5000] * 5000)) }}"
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_join_materializes_mixed_type_iterators_without_truncation() -> None:
    assert (
        render_template(
            "{{ values.values()|join(',') }}",
            {"values": {"a": "x", "b": 1, "c": "y"}},
        )
        == "x,1,y"
    )
    assert render_template("{{ ['a', 1, 'b']|join(',') }}", {}) == "a,1,b"
    assert (
        render_template(
            "{{ ','.join(values.values()) }}",
            {"values": {"a": "x", "b": "y"}},
        )
        == "x,y"
    )


def test_int_to_bytes_is_blocked_before_allocation() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    _assert_render_error_with_small_peak("{{ (1).to_bytes(10) }}", "render_failed")
    _assert_render_error_with_small_peak(
        "{{ (1).to_bytes(2000000000) }}", "render_failed"
    )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_concat_operator_and_tilde_reject_oversized_intermediates() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set x = 'a' * 16000 %}{% set y = x ~ x %}{{ y|length }}", {}
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set x = 'a' * 16000 %}{% set y = x + x %}{{ y|length }}", {}
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set x = 'a' * 16000 %}{% set y = x.encode() + x.encode() %}"
            "{{ y|length }}",
            {},
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set a = [1] * 3000 %}{% set b = [1] * 3000 %}"
            "{% set c = a + b %}{{ c|length }}",
            {},
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set a = (1,) * 3000 %}{% set b = (2,) * 3000 %}"
            "{% set c = a + b %}{{ c|length }}",
            {},
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set ns = namespace(x='a') %}{% for i in range(20) %}"
            "{% set ns.x = ns.x ~ ns.x %}{% endfor %}{{ ns.x|length }}",
            {},
        )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_concat_preserves_autoescape_and_safe_values() -> None:
    assert (
        render_template("<p>{{ a ~ b }}</p>", {"a": "<b>", "b": "x"})
        == "<p>&lt;b&gt;x</p>"
    )
    assert (
        render_template("<p>{{ a + b }}</p>", {"a": "<b>", "b": "x"})
        == "<p>&lt;b&gt;x</p>"
    )
    assert render_template("{{ 1 + 2 }}", {}) == "3"
    assert render_template("{{ [1, 2] + [3] }}", {}) == "[1, 2, 3]"
    safe = render_template("<p>{{ (a|safe) ~ b }}</p>", {"a": "<b>", "b": "<i>"})
    assert "<b>&lt;i&gt;" in safe
    assert "<i>" not in safe


def test_loop_budget_counts_for_iterations_not_range_calls() -> None:
    assert render_template("{% for i in range(5000) %}{% endfor %}", {}) == ""
    assert render_template("{% for c in 'a' * 5000 %}{% endfor %}", {}) == ""
    assert (
        render_template(
            "{% for i in range(100) %}{% for j in range(49) %}{% endfor %}{% endfor %}",
            {},
        )
        == ""
    )
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template("{% for c in 'a' * 5001 %}{% endfor %}", {})
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template(
            "{% for i in range(100) %}{% for j in range(50) %}{% endfor %}{% endfor %}",
            {},
        )


def test_loop_budget_cancel_stops_cooperative_checks() -> None:
    budget = _LoopBudget(MAX_LOOP_ITERATIONS, time.monotonic() + 60)
    budget.cancel()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        budget.check_deadline()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        budget.tick()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        budget.tick_call()


def test_timeout_cancels_runaway_concat_loop_promptly() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        render_template(
            "{% set s = 'x' * 1000 %}"
            "{% for c in 'a' * 16000 %}{% set t = s ~ s %}{% endfor %}",
            {},
            timeout=0.01,
            loop_limit=100_000,
        )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_recursive_for_loop_is_rejected() -> None:
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template(
            "{% for a in range(1) recursive %}"
            "{{ loop('abc') if loop.depth < 2 else '' }}"
            "{% endfor %}",
            {},
        )


def test_chained_replace_and_allocating_filters_are_bounded() -> None:
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{{ ('a' * 16000)|replace('a','aa')|replace('a','aa')"
            "|replace('a','aa')|replace('a','aa')|replace('a','aa') }}",
            {},
        )
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ 'a'|center(5000000) }}", {})
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ 'a\nb'|indent(5000000) }}", {})
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ '%5000000d'|format(1) }}", {})


def test_intermediate_filter_allows_truncate_pipeline_on_allowed_data() -> None:
    html = render_template("{{ text|upper|truncate(20) }}", {"text": "a" * 16500})
    assert html == "A" * 17 + "..."


def test_literal_and_string_for_loops_consume_loop_budget() -> None:
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template("{% for c in 'a' * 6000 %}{% endfor %}", {})
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template(
            "{% for x in 'a' * 100 %}{% for y in 'b' * 60 %}{% endfor %}{% endfor %}",
            {},
        )


def _assert_no_lingering_threads(before: set[threading.Thread]) -> None:
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        lingering = [
            thread
            for thread in threading.enumerate()
            if thread not in before and thread.is_alive()
        ]
        if not lingering:
            break
        time.sleep(0.01)
    assert not [
        thread
        for thread in threading.enumerate()
        if thread not in before and thread.is_alive()
    ]


def test_internal_bounded_iter_filter_guard_cannot_be_shadowed_for_loop_limit() -> None:
    """Template variables cannot shadow the internal __pda_bounded_iter__ guard."""
    with pytest.raises(WidgetRenderError, match="render_loop_limit"):
        render_template(
            "{% for a in range(1) %}{% set _bounded_iter = loop.cycle %}"
            "{% for y in 'x' * 6000 %}{{ y }}{% endfor %}{% endfor %}",
            {},
        )
    # The literal review payload also fails closed (loop is undefined at top level).
    with pytest.raises(WidgetRenderError, match="render_failed"):
        render_template(
            "{% set _bounded_iter = loop.cycle %}"
            "{% for y in 'x' * 6000 %}{{ y }}{% endfor %}",
            {},
        )


def test_internal_bounded_iter_filter_guard_cannot_be_shadowed_for_timeout() -> None:
    """Template variables cannot shadow the internal __pda_bounded_iter__ guard."""
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        render_template(
            "{% set s = 'x' * 16000 %}{% set t = 'y' * 16000 %}"
            "{% for a in range(1) %}{% set _bounded_iter = loop.cycle %}"
            "{% for y in s %}{% for z in t %}{% endfor %}{% endfor %}{% endfor %}",
            {},
            timeout=0.02,
            loop_limit=30_000_000,
        )
    assert time.monotonic() - started < 1.0
    _assert_no_lingering_threads(before)


def test_internal_bounded_iter_filter_reference_is_rejected() -> None:
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template("{{ 'x'|__pda_bounded_iter__ }}", {})
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template("{% filter __pda_bounded_iter__ %}x{% endfilter %}", {})
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template("{% set __pda_bounded_iter__ = 1 %}", {})
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template("{{ 'x'|__pda_bounded_concat__ }}", {})
    with pytest.raises(WidgetRenderError, match="template_unsafe"):
        render_template("{% set __pda_bounded_concat__ = 1 %}", {})


def test_dict_items_loop_does_not_double_tick() -> None:
    data: dict[str, object] = {"items": {f"k{i}": i for i in range(2600)}}
    html = render_template(
        "{% for k, v in items.items() %}{{ k }}{% endfor %}",
        data,
    )
    assert html.startswith("k0k1k2")
    assert html.endswith("k2599")
    assert len(html) == sum(len(f"k{i}") for i in range(2600))


def test_timeout_stops_worker_thread() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_timeout"):
        render_template(
            "{% for i in range(5000) %}{% for j in range(5000) %}{% endfor %}{% endfor %}",
            {},
            timeout=0.02,
            loop_limit=30_000_000,
        )
    assert time.monotonic() - started < 1.0
    _assert_no_lingering_threads(before)


def test_percent_format_operator_is_bounded() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ '%4000000000d' % 1 }}", {})
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_str_format_and_padding_methods_are_blocked() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    for template in (
        "{{ '{:500000000d}'.format(1) }}",
        "{{ 'a'.ljust(500000000) }}",
        "{{ 'a'.rjust(500000000) }}",
        "{{ 'a'.zfill(500000000) }}",
        "{{ 'a'.center(500000000) }}",
        "{{ 'a'.expandtabs(500000000) }}",
        "{{ '{a}'.format_map({'a': 1}) }}",
    ):
        with pytest.raises(WidgetRenderError, match="render_failed"):
            render_template(template, {})
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_integer_doubling_via_namespace_is_bounded() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template(
            "{% set ns = namespace(x=2) %}"
            "{% for _ in range(64) %}{% set ns.x = ns.x * ns.x %}{% endfor %}"
            "{{ ns.x }}",
            {},
        )
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)


def test_exponentiation_is_bounded_before_allocating() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_too_large"):
        render_template("{{ 2 ** 200000000 }}", {})
    assert time.monotonic() - started < 0.5
    _assert_no_lingering_threads(before)
    assert render_template("{{ 2 ** 10 }}", {}) == "1024"


def test_recursive_macro_enforces_budget_and_timeout() -> None:
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(WidgetRenderError, match="render_loop_limit|render_timeout"):
        render_template(
            "{% macro f(n) %}{% if n > 0 %}{{ f(n - 1) }}{{ f(n - 1) }}"
            "{% endif %}{% endmacro %}{{ f(22) }}",
            {},
        )
    assert time.monotonic() - started < 1.0
    _assert_no_lingering_threads(before)


def test_declarative_renderer_rejects_invalid_blocks_and_shapes() -> None:
    with pytest.raises(WidgetRenderError, match="widget_source_invalid"):
        render_declarative({"blocks": [{"type": "script", "text": "x"}]}, {})
    with pytest.raises(WidgetRenderError, match="widget_source_invalid"):
        render_declarative(
            {"blocks": [{"type": "table", "columns": ["a"], "rows": [["x", "y"]]}]},
            {},
        )
    with pytest.raises(WidgetRenderError, match="widget_source_invalid"):
        render_declarative({"blocks": [], "extra": 1}, {})


def test_render_tool_runs_through_policy_audit_and_widget_namespace() -> None:
    async def exercise() -> None:
        engine = WidgetEngine()
        owner = uuid4()
        tool = build_widget_render_tool(engine, owner)
        assert tool.definition.tool_id == "widget.render"
        assert tool.definition.audit_namespace == "widget"
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry([tool]))
        principal = Principal(
            owner_id=owner, session_id=uuid4(), mode="enforce", authenticated=True
        )

        async def reader(*, revalidate: bool = False) -> Principal:
            del revalidate
            return principal

        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        arguments: dict[str, JsonValue] = {
            "resource_id": "widget",
            "mode": "generated",
            "template": "<p>{{ value }}</p>",
            "data": {"value": "<b>x</b>"},
            "placement": "screen",
        }
        call = await service.prepare(reader, trace, "widget.render", arguments, uuid4())
        receipt = await service.execute(reader, call.id, "widget.render", arguments)
        assert receipt.status == "succeeded"
        assert receipt.result is not None
        assert receipt.result["html"] == "<p>&lt;b&gt;x&lt;/b&gt;</p>"
        assert receipt.result["mode"] == "generated"
        assert "placement" not in receipt.result
        assert any(a.namespace == "widget" for a in store.audit)

    asyncio.run(exercise())


def test_render_tool_arguments_omit_placement_and_still_forbid_other_extras() -> None:
    schema = WidgetRenderArguments.model_json_schema()
    assert "placement" not in schema["properties"]
    assert "placement" not in WidgetRequest.model_fields

    arguments = WidgetRenderArguments.model_validate(
        {
            "resource_id": "widget",
            "mode": "generated",
            "template": "<p>x</p>",
            "placement": "screen",
        }
    )
    assert not hasattr(arguments, "placement")
    with pytest.raises(ValidationError):
        WidgetRenderArguments.model_validate(
            {
                "resource_id": "widget",
                "mode": "generated",
                "template": "<p>x</p>",
                "extra": True,
            }
        )
