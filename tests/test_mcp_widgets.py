"""Seam: widget template/guideline discovery, validation, cache and auto-apply (ADR-015/016)."""

from __future__ import annotations

import asyncio
import logging
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
    WidgetMode,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.templates import (
    TemplateValidationError,
    validate_guideline,
    validate_template,
    validate_widget_spec,
)
from pda_mcp.widgets import WidgetEngine, WidgetRequest

HTTP_HOST = "mcp.example.test"


def _manager() -> MCPManager:
    return MCPManager(
        InMemoryIntegrationStore(),
        http_allowlist=frozenset({HTTP_HOST}),
    )


def _http(**overrides: object) -> IntegrationCreate:
    data: dict[str, object] = {
        "label": "monitoring",
        "kind": IntegrationKind.MCP_HTTP,
        "endpoint": f"https://{HTTP_HOST}/mcp",
    }
    data.update(overrides)
    return IntegrationCreate.model_validate(data)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "{{ unclosed",
        "{% for x in %}",
    ],
)
def test_template_validation_rejects_malformed_or_empty_templates(bad: str) -> None:
    with pytest.raises(TemplateValidationError):
        validate_template(bad)


def test_template_validation_accepts_safe_sandboxed_template() -> None:
    assert validate_template("<p>{{ state }}</p>") == "<p>{{ state }}</p>"


def test_template_validation_rejects_oversized_payloads() -> None:
    with pytest.raises(TemplateValidationError, match="template_too_large"):
        validate_template("x" * 65537)
    with pytest.raises(TemplateValidationError, match="guideline_too_large"):
        validate_guideline("x" * 16385)


def test_widget_placement_is_removed_and_legacy_key_is_ignored() -> None:
    import pda_mcp
    from pda_mcp import model as mcp_model
    from pda_mcp.model import WidgetSpec

    assert not hasattr(mcp_model, "WidgetPlacement")
    assert "WidgetPlacement" not in mcp_model.__all__
    assert not hasattr(pda_mcp, "WidgetPlacement")
    assert "WidgetPlacement" not in pda_mcp.__all__
    assert "placement" not in WidgetSpec.model_fields

    model_spec = WidgetSpec.model_validate(
        {
            "widget_id": "card",
            "mode": "template",
            "template": "<p>{{ state }}</p>",
            "placement": "screen",
        }
    )
    assert not hasattr(model_spec, "placement")
    assert "placement" not in model_spec.model_dump(mode="json")

    for legacy in ("inline", "screen", "arbitrary"):
        spec = validate_widget_spec(
            {
                "widget_id": "card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
                "placement": legacy,
            }
        )
        assert not hasattr(spec, "placement")
        assert "placement" not in spec.model_dump(mode="json")

    with pytest.raises(ValueError):
        WidgetSpec.model_validate(
            {
                "widget_id": "card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
                "unknown": True,
            }
        )


def test_widget_spec_requires_exactly_one_payload_for_its_mode() -> None:
    with pytest.raises(ValueError):
        validate_widget_spec(
            {"widget_id": "w", "mode": "template", "guideline": "only guideline"}
        )
    with pytest.raises(ValueError):
        validate_widget_spec({"widget_id": "w", "mode": "guideline"})
    spec = validate_widget_spec(
        {"widget_id": "w", "mode": "guideline", "guideline": "show a table"}
    )
    assert spec.mode is WidgetMode.GUIDELINE
    assert spec.template is None


def test_template_hash_changes_with_content_and_drives_auto_apply() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        version = {"template": "<p>v1</p>"}

        async def discover(integration, config):
            return [{"inputSchema": {"type": "object"}, "name": "status"}]

        async def widgets(integration, config):
            return [
                {
                    "widget_id": "card",
                    "mode": "template",
                    "template": version["template"],
                }
            ]

        manager.discover = discover
        manager.discover_widgets = widgets
        created = await manager.register(owner, _http())
        first = (await manager.list_widgets(owner, created.id))[0]
        # Changing the template content updates the cached hash without approval.
        version["template"] = "<p>v2</p>"
        await manager.update(owner, created.id, IntegrationUpdate(label="monitoring"))
        second = (await manager.list_widgets(owner, created.id))[0]
        assert second.template_hash != first.template_hash
        assert second.template == "<p>v2</p>"

    asyncio.run(exercise())


def test_invalid_discovered_widget_is_skipped_and_not_cached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [{"inputSchema": {"type": "object"}, "name": "status"}]

        async def widgets(integration, config):
            return [
                {
                    "widget_id": "card",
                    "mode": "template",
                    "template": "{{ unclosed",
                }
            ]

        manager.discover = discover
        manager.discover_widgets = widgets
        with caplog.at_level(logging.WARNING):
            created = await manager.register(owner, _http())
        # An invalid MCP widget definition does not block registration.
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        assert await manager.list_widgets(owner, created.id) == []
        assert any(
            "mcp_widget_definition_rejected" in record.getMessage()
            for record in caplog.records
        )

    asyncio.run(exercise())


def test_discovered_template_with_concat_and_full_loop_budget_renders() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = MCPManager(store, http_allowlist=frozenset({HTTP_HOST}))
        owner = uuid4()

        async def discover(integration, config):
            return [{"inputSchema": {"type": "object"}, "name": "status"}]

        async def widgets(integration, config):
            return [
                {
                    "widget_id": "card",
                    "mode": "template",
                    "template": (
                        "{% for i in range(5000) %}{% endfor %}<p>{{ a ~ b }}</p>"
                    ),
                }
            ]

        manager.discover = discover
        manager.discover_widgets = widgets
        created = await manager.register(owner, _http())
        assert created.id
        engine = WidgetEngine(store)
        rendered = await engine.render(
            owner,
            WidgetRequest(
                mode="template",
                widget_id="card",
                data={"a": "<b>", "b": "x"},
            ),
        )
        assert rendered.html == "<p>&lt;b&gt;x</p>"

    asyncio.run(exercise())
