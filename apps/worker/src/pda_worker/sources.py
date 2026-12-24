"""Dispatch trusted source bindings through the shared MCP manager and tool policy."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PositiveInt,
    TypeAdapter,
)

from pda_mcp.manager import MCPManager
from pda_mcp.model import Identifier, IntegrationKind, IntegrationTool
from pda_mcp.sources.server import tool_effect, tool_fields
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    ExecutionReceipt,
    Principal,
    PrincipalReader,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    ToolStore,
    Trace,
    content_hash,
)


@dataclass(frozen=True)
class SourceBinding:
    """Server configuration for one tool. Never derive grants from MCP discovery."""

    owner_id: UUID
    integration_id: UUID
    name: str
    roles: frozenset[str]
    resources: frozenset[str]
    profile: str | None = None


class SourceArguments(ToolArguments):
    fields: dict[str, str]


async def run_source_tool(
    manager: MCPManager,
    store: ToolStore,
    reader: PrincipalReader,
    binding: SourceBinding,
    arguments: dict[str, str],
    trace: Trace,
    key: UUID,
) -> ExecutionReceipt:
    owner, integration_id, name = binding.owner_id, binding.integration_id, binding.name
    effect = tool_effect(name)
    integration = await manager.get(owner, integration_id)
    if binding.profile is not None and (
        integration.kind != IntegrationKind.MCP_STDIO
        or Path(integration.command or "").name not in {"pda-source", "pda-source.exe"}
        or integration.args != (binding.profile,)
    ):
        raise ToolError("tool_definition_changed", 409)
    if set(arguments) != {"resource", *tool_fields(name)}:
        raise ToolError("invalid_arguments", 422)

    async def discover() -> IntegrationTool | None:
        tools = await manager.list_tools(owner, integration_id)
        return next(
            (item for item in tools if item.name == name and item.enabled), None
        )

    discovered = await discover()

    async def principal(*, revalidate: bool = False) -> Principal:
        actor = await reader(revalidate=revalidate)
        if actor.owner_id != owner or (
            actor.mode == "enforce" and not actor.authenticated
        ):
            raise ToolError("principal_changed")
        if revalidate and (
            await manager.get(owner, integration_id) != integration
            or await discover() != discovered
        ):
            raise ToolError("tool_definition_changed", 409)
        return actor

    async def invoke(args: ToolArguments, _: Trace) -> dict[str, JsonValue]:
        assert isinstance(args, SourceArguments)
        result = await manager.call_tool(
            owner,
            integration_id,
            name,
            {**args.fields, "resource": args.resource_id},
            expected_integration=integration,
        )
        if (
            set(result) != {"source", "resource", "data"}
            or result["source"] != name.partition(".")[0]
            or result["resource"] != args.resource_id
            or not isinstance(result["data"], dict)
        ):
            raise ValueError("invalid_source_response")
        return TypeAdapter(dict[str, JsonValue]).validate_python(result)

    revision = content_hash(
        {
            "integration": integration.model_dump(mode="json"),
            "schema": discovered.schema_hash if discovered else None,
        }
    )
    definition = ToolDefinition(
        tool_id=f"{integration_id}.{name}",
        effect=effect,
        argument_type=SourceArguments,
        roles=binding.roles,
        resources=binding.resources,
        revision=int(revision, 16) + 1,
        enabled=integration.enabled and discovered is not None,
        transport="mcp",
        mail_read_state_preserved=effect == Effect.EMAIL_READ,
    )
    service = ToolService(store, ToolRegistry([RegisteredTool(definition, invoke)]))
    fields: dict[str, JsonValue] = dict(arguments)
    payload: dict[str, JsonValue] = {
        "resource_id": fields.pop("resource", ""),
        "fields": fields,
    }
    call = await service.prepare(principal, trace, definition.tool_id, payload, key)
    if call.status != "ready":
        raise ToolError("tool_call_already_claimed", 409)
    return await service.execute(principal, call.id, definition.tool_id, payload)


@dataclass(frozen=True)
class SourceSchedule:
    id: UUID
    binding: SourceBinding
    arguments: dict[str, str]
    start: datetime
    interval_seconds: int | None = None

    def due_at(self, now: datetime) -> datetime:
        if now.utcoffset() is None or self.start.utcoffset() is None:
            raise ValueError("timezone_required")
        start = self.start.astimezone(UTC)
        if self.interval_seconds is None:
            return start
        if self.interval_seconds <= 0:
            raise ValueError("invalid_interval")
        interval = timedelta(seconds=self.interval_seconds)
        elapsed = now.astimezone(UTC) - start
        return start + max(0, elapsed // interval) * interval


async def tick_source(
    manager: MCPManager,
    store: ToolStore,
    reader: PrincipalReader,
    schedule: SourceSchedule,
    now: datetime,
) -> ExecutionReceipt | None:
    """Run only the current interval. Worker restarts never replay missed intervals."""
    due = schedule.due_at(now)
    if now < due:
        return None
    key = uuid5(schedule.id, due.isoformat())
    trace = Trace(correlation_id=schedule.id, request_id=uuid4(), job_id=key)
    try:
        return await run_source_tool(
            manager, store, reader, schedule.binding, schedule.arguments, trace, key
        )
    except ToolError as exc:
        if exc.code == "tool_call_already_claimed":
            return None
        raise


async def run_source_schedule(
    manager: MCPManager,
    store: ToolStore,
    reader: PrincipalReader,
    schedule: SourceSchedule,
) -> AsyncGenerator[ExecutionReceipt]:
    """Yield dispatched receipts. Cancel the consuming task to stop a running schedule."""
    next_due = schedule.due_at(datetime.now(UTC))
    while True:
        now = datetime.now(UTC)
        if now < next_due:
            await asyncio.sleep((next_due - now).total_seconds())
            continue
        try:
            receipt = await tick_source(manager, store, reader, schedule, now)
        except Exception:  # noqa: BLE001 - keep independent schedules alive after a failed tick.
            # Isolation includes disabled integrations and transient storage failures.
            # Never log arguments or retry a potentially claimed occurrence.
            logging.getLogger(__name__).warning(
                "mcp_schedule_skipped id=%s", schedule.id
            )
        else:
            if receipt is not None:
                yield receipt
        if schedule.interval_seconds is None:
            return
        next_due = schedule.due_at(now) + timedelta(seconds=schedule.interval_seconds)


class ScheduleSpec(BaseModel):
    """One trusted server-side grant, separate from MCP discovery and client input."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    id: UUID
    owner_id: UUID
    integration_id: UUID
    profile: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    name: Identifier
    resource: Identifier
    fields: dict[str, str] = Field(default_factory=dict)
    start: AwareDatetime
    interval_seconds: PositiveInt | None = None

    def schedule(self) -> SourceSchedule:
        if set(self.fields) != set(tool_fields(self.name)):
            raise ValueError("invalid_schedule_arguments")
        binding = SourceBinding(
            self.owner_id,
            self.integration_id,
            self.name,
            frozenset({"scheduler"}),
            frozenset({self.resource}),
            self.profile,
        )
        return SourceSchedule(
            self.id,
            binding,
            {**self.fields, "resource": self.resource},
            self.start,
            self.interval_seconds,
        )


def load_schedules(path: Path | None) -> list[SourceSchedule]:
    if path is None:
        return []
    try:
        specs = TypeAdapter(list[ScheduleSpec]).validate_json(path.read_bytes())
        if len({s.id for s in specs}) != len(specs):
            raise ValueError("duplicate_schedule")
        return [spec.schedule() for spec in specs]
    except ValueError, OSError:
        raise ValueError("invalid_mcp_schedule_file") from None
