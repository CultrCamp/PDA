"""Dispatch trusted source bindings through the shared MCP manager and tool policy."""

import asyncio
import logging
import shutil
import sysconfig
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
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
from pda_mcp.protocol import MCPToolErrorResult
from pda_mcp.sources.config import Target
from pda_mcp.sources.productivity import validate_fields
from pda_mcp.sources.profiles import ProfileName, load_server
from pda_mcp.sources.results import validate_result
from pda_mcp.sources.server import SourceServer, tool_effect, tool_fields
from pda_mcp.transports import TransportUnavailable
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    ExecutionReceipt,
    Policy,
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


@dataclass(frozen=True)
class SourceRuntime:
    ttl: int = 300
    timeout: float = 10
    authorize_mail: Callable[[UUID, UUID, str, Target], Awaitable[None]] | None = None
    knowledge: Callable[[UUID, str, str], Awaitable[list[dict[str, str]]]] | None = None


def read_profile(profile: str) -> SourceServer:
    try:
        return load_server(profile)
    except ValueError, OSError, KeyError:
        raise ToolError("tool_definition_changed", 409) from None


async def source_service(
    manager: MCPManager,
    store: ToolStore,
    binding: SourceBinding,
    runtime: SourceRuntime,
) -> ToolService:
    """Bind one server-known tool for both owner calls and scheduled jobs."""
    owner, integration_id, name = binding.owner_id, binding.integration_id, binding.name
    effect = tool_effect(name)
    integration = await manager.get(owner, integration_id)
    profile = binding.profile
    try:
        source = read_profile(profile) if profile else None
    except ToolError:
        # Deny in the policy so a stale schedule produces a traced denial.
        source = None

    async def discover() -> IntegrationTool | None:
        tools = await manager.list_tools(owner, integration_id)
        return next(
            (item for item in tools if item.name == name and item.enabled), None
        )

    discovered = await discover()

    class SourcePolicy(Policy):
        async def evaluate_async(
            self, definition, arguments, principal, *, mail_send=None
        ) -> Literal["allow"]:
            decision = await super().evaluate_async(
                definition, arguments, principal, mail_send=mail_send
            )
            if principal.owner_id != owner or (
                principal.mode == "enforce" and not principal.authenticated
            ):
                raise ToolError("principal_changed")
            if (
                await manager.get(owner, integration_id) != integration
                or await discover() != discovered
            ):
                raise ToolError("tool_definition_changed", 409)
            if arguments.fields.keys() != set(tool_fields(name)):
                raise ToolError("invalid_arguments", 422)
            if profile is not None and source is None:
                raise ToolError("tool_definition_changed", 409)
            if source and profile:
                command = shutil.which(integration.command or "")
                if (
                    integration.kind != IntegrationKind.MCP_STDIO
                    or not command
                    or Path(command).name.lower()
                    not in {"pda-source", "pda-source.exe"}
                    or Path(command).resolve().parent
                    != Path(sysconfig.get_path("scripts")).resolve()
                    or integration.command not in manager.command_allowlist
                    or integration.args != (profile,)
                    or read_profile(profile) != source
                ):
                    raise ToolError("tool_definition_changed", 409)
                if arguments.resource_id != source.resource:
                    raise ToolError("resource_scope_denied")
                try:
                    source.validate(
                        name, {**arguments.fields, "resource": arguments.resource_id}
                    )
                    validate_fields(name, source.target, arguments.fields)
                except TransportUnavailable, ValueError, OverflowError:
                    raise ToolError("invalid_arguments", 422) from None
            if effect == Effect.EMAIL_READ:
                if not runtime.authorize_mail or not source:
                    raise ToolError("mail_account_access_denied")
                try:
                    account_id = UUID(arguments.resource_id)
                except ValueError:
                    raise ToolError("mail_account_access_denied") from None
                await runtime.authorize_mail(owner, account_id, name, source.target)
            return decision

    async def invoke(args: ToolArguments, _: Trace) -> dict[str, JsonValue]:
        assert isinstance(args, SourceArguments)
        params: dict[str, object] = {**args.fields, "resource": args.resource_id}
        if source:
            params["_pda_revision"] = source.revision
            if source.target.endpoint == "knowledge://shared":
                if runtime.knowledge is None:
                    raise ValueError("knowledge_unavailable")
                params["_pda_hits"] = await runtime.knowledge(
                    owner, source.target.options["collection"], args.fields["query"]
                )
        result = await manager.call_tool(
            owner,
            integration_id,
            name,
            params,
            expected_integration=integration,
        )
        if isinstance(result, MCPToolErrorResult):
            return TypeAdapter(dict[str, JsonValue]).validate_python(
                result.as_dict()
            )
        if (
            set(result) != {"source", "resource", "data"}
            or result["source"] != name.partition(".")[0]
            or result["resource"] != args.resource_id
            or not isinstance(result["data"], dict)
        ):
            raise ValueError("invalid_source_response")
        validate_result(name, result["data"])
        return TypeAdapter(dict[str, JsonValue]).validate_python(result)

    revision = content_hash(
        {
            "target": source.revision if source else None,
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
    return ToolService(
        store,
        ToolRegistry([RegisteredTool(definition, invoke)]),
        policy=SourcePolicy(),
        ttl=runtime.ttl,
        timeout=runtime.timeout,
    )


async def run_source_tool(
    manager: MCPManager,
    store: ToolStore,
    reader: PrincipalReader,
    binding: SourceBinding,
    arguments: dict[str, str],
    trace: Trace,
    key: UUID,
    *,
    runtime: SourceRuntime = SourceRuntime(),
) -> ExecutionReceipt:
    service = await source_service(manager, store, binding, runtime)
    tool_id = f"{binding.integration_id}.{binding.name}"
    fields: dict[str, JsonValue] = dict(arguments)
    payload: dict[str, JsonValue] = {
        "resource_id": fields.pop("resource", ""),
        "fields": fields,
    }
    call = await service.prepare(reader, trace, tool_id, payload, key)
    if call.status != "ready":
        raise ToolError("tool_call_already_claimed", 409)
    return await service.execute(reader, call.id, tool_id, payload)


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
    *,
    runtime: SourceRuntime = SourceRuntime(),
) -> ExecutionReceipt | None:
    """Run only the current interval. Worker restarts never replay missed intervals."""
    due = schedule.due_at(now)
    if now < due:
        return None
    key = uuid5(schedule.id, due.isoformat())
    trace = Trace(correlation_id=schedule.id, request_id=uuid4(), job_id=key)
    try:
        return await run_source_tool(
            manager,
            store,
            reader,
            schedule.binding,
            schedule.arguments,
            trace,
            key,
            runtime=runtime,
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
    *,
    runtime: SourceRuntime = SourceRuntime(),
) -> AsyncGenerator[ExecutionReceipt]:
    """Yield dispatched receipts. Cancel the consuming task to stop a running schedule."""
    next_due = schedule.due_at(datetime.now(UTC))
    while True:
        now = datetime.now(UTC)
        if now < next_due:
            await asyncio.sleep((next_due - now).total_seconds())
            continue
        try:
            receipt = await tick_source(
                manager, store, reader, schedule, now, runtime=runtime
            )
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
    profile: ProfileName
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
