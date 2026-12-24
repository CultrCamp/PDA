"""Seam: widget audit namespace on tool audit records (ADR-016, FR-11)."""

from __future__ import annotations

from uuid import uuid4

from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
)


class Arguments(ToolArguments):
    value: str


def _service(tools: list[RegisteredTool]) -> ToolService:
    return ToolService(MemoryToolStore(), ToolRegistry(tools))


def _trace() -> Trace:
    return Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())


def _principal() -> Principal:
    return Principal(
        owner_id=uuid4(), session_id=uuid4(), mode="enforce", authenticated=True
    )


async def _invoke(arguments, context):
    return {"ok": True}


def test_widget_namespace_is_recorded_on_tool_audit() -> None:
    tool = RegisteredTool(
        ToolDefinition(
            tool_id="monitoring.widget.render",
            effect=Effect.SERVER_READ,
            argument_type=Arguments,
            roles=frozenset({"owner"}),
            resources=frozenset({"widget-1"}),
            audit_namespace="widget",
        ),
        _invoke,
    )
    service = _service([tool])
    principal = _principal()
    record = service.audit(
        principal,
        _trace(),
        "monitoring.widget.render",
        "proposed",
        "allow",
        namespace="widget",
    )
    assert record.namespace == "widget"


def test_default_audit_namespace_is_tool() -> None:
    service = _service([])
    record = service.audit(_principal(), _trace(), "fixture", "proposed", "allow")
    assert record.namespace == "tool"


def test_definition_fingerprint_includes_audit_namespace() -> None:
    base = ToolDefinition(
        tool_id="fixture",
        effect=Effect.SERVER_READ,
        argument_type=Arguments,
        roles=frozenset({"owner"}),
        resources=frozenset({"doc-1"}),
    )
    widget = base.model_copy(update={"audit_namespace": "widget"})
    assert base.fingerprint() != widget.fingerprint()
