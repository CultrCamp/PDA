"""Widget template and guideline validation (ADR-015, ADR-016)."""

from __future__ import annotations

import json
from typing import Any

from jinja2 import StrictUndefined, TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment, SecurityError

from pda_mcp.model import WidgetMode, WidgetSpec, template_hash

_MAX_TEMPLATE_BYTES = 65536
_MAX_GUIDELINE_BYTES = 16384
_MAX_SCHEMA_BYTES = 32768

# Size, time and loop limits are enforced by the validator/renderer rather than
# Jinja2 itself: templates are size-checked here before parsing, and rendering
# limits belong to the widget engine (ADR-015, #59).
_ENVIRONMENT = SandboxedEnvironment(
    autoescape=True,
    undefined=StrictUndefined,
)


class TemplateValidationError(ValueError):
    """A widget template or guideline is malformed or unsafe."""


def validate_template(template: str) -> str:
    """Validate a Jinja2 widget template against the sandbox rules (ADR-015)."""
    if not isinstance(template, str) or not template.strip():
        raise TemplateValidationError("template_required")
    if len(template.encode()) > _MAX_TEMPLATE_BYTES:
        raise TemplateValidationError("template_too_large")
    try:
        parsed = _ENVIRONMENT.parse(template)
    except TemplateSyntaxError as exc:
        raise TemplateValidationError("template_invalid") from exc
    except SecurityError as exc:  # pragma: no cover - parse-time sandbox guard
        raise TemplateValidationError("template_unsafe") from exc
    # Static validation only: compile the AST without executing the template.
    _ENVIRONMENT.compile(parsed, raw=True)
    return template


def validate_guideline(guideline: str) -> str:
    if not isinstance(guideline, str) or not guideline.strip():
        raise TemplateValidationError("guideline_required")
    if len(guideline.encode()) > _MAX_GUIDELINE_BYTES:
        raise TemplateValidationError("guideline_too_large")
    return guideline


def _validate_schema(schema: Any) -> dict[str, object]:
    if schema is None:
        return {}
    if not isinstance(schema, dict):
        raise TemplateValidationError("params_schema_invalid")
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode()) > _MAX_SCHEMA_BYTES:
        raise TemplateValidationError("params_schema_too_large")
    return schema


def _version(raw: dict[str, object]) -> int:
    value = raw.get("version", 1)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TemplateValidationError("widget_version_invalid")
    try:
        return int(value)
    except ValueError as exc:
        raise TemplateValidationError("widget_version_invalid") from exc


def validate_widget_spec(raw: dict[str, object]) -> WidgetSpec:
    """Validate one discovered widget definition before caching it."""
    mode = WidgetMode(str(raw.get("mode", "template")))
    params_schema = _validate_schema(raw.get("params_schema"))
    placement = str(raw.get("placement", "inline"))
    version = _version(raw)
    if mode is WidgetMode.TEMPLATE:
        template = validate_template(str(raw.get("template", "")))
        spec = WidgetSpec(
            widget_id=str(raw.get("widget_id", "")),
            mode=mode,
            template=template,
            params_schema=params_schema,
            placement=placement,  # type: ignore[arg-type]
            version=version,
            template_hash=template_hash(template),
            enabled=bool(raw.get("enabled", True)),
        )
    else:
        guideline = validate_guideline(str(raw.get("guideline", "")))
        spec = WidgetSpec(
            widget_id=str(raw.get("widget_id", "")),
            mode=mode,
            guideline=guideline,
            params_schema=params_schema,
            placement=placement,  # type: ignore[arg-type]
            version=version,
            template_hash=template_hash(guideline),
            enabled=bool(raw.get("enabled", True)),
        )
    return spec
