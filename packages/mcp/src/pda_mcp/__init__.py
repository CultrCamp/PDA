"""Single MCP manager with per-integration widget capability (ADR-016, FR-11)."""

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationLabelConflict,
    IntegrationMissing,
    IntegrationRepository,
    IntegrationSource,
    IntegrationTool,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerUnavailable,
    ToolSpec,
    TransportKind,
    WidgetMode,
    WidgetPlacement,
    WidgetSpec,
    canonical_hash,
    template_hash,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.templates import (
    TemplateValidationError,
    validate_guideline,
    validate_template,
    validate_widget_spec,
)

__all__ = [
    "InMemoryIntegrationStore",
    "Integration",
    "IntegrationCreate",
    "IntegrationKind",
    "IntegrationLabelConflict",
    "IntegrationMissing",
    "IntegrationRepository",
    "IntegrationSource",
    "IntegrationTool",
    "IntegrationTransportDenied",
    "IntegrationUpdate",
    "MCPManager",
    "MCPServerUnavailable",
    "TemplateValidationError",
    "ToolSpec",
    "TransportKind",
    "WidgetMode",
    "WidgetPlacement",
    "WidgetSpec",
    "canonical_hash",
    "template_hash",
    "validate_guideline",
    "validate_template",
    "validate_widget_spec",
]
