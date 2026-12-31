"""Exercise worker dispatch at the MCP transport boundary."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationTool, IntegrationUpdate
from pda_mcp.protocol import MCPToolErrorResult
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_persistence.tools import MemoryToolStore
from pda_security.tools import Principal, ToolError, Trace
from pda_worker.sources import (
    SourceBinding,
    SourceSchedule,
    run_source_schedule,
    run_source_tool,
    tick_source,
)


async def setup_source(name: str, results: dict):
    manager = MCPManager(
        InMemoryIntegrationStore(),
        transport_factory=lambda _, _secret: MockMCPTransport(
            tools=[{"name": name}], results=results
        ),
    )
    owner = uuid4()
    integration = await manager.register(
        owner, IntegrationCreate(label="source", endpoint="https://source.test/mcp")
    )
    binding = SourceBinding(
        owner, integration.id, name, frozenset({"monitor"}), frozenset({"site"})
    )

    async def reader(*, revalidate: bool = False) -> Principal:
        return Principal(
            owner_id=owner,
            session_id=None,
            mode="enforce",
            authenticated=True,
            source="agent",
            role="monitor",
        )

    return manager, MemoryToolStore(), reader, binding


def test_worker_returns_scoped_receipt_and_redacted_audit() -> None:
    async def exercise() -> None:
        result = {"source": "http", "resource": "site", "data": {"status_code": 200}}
        context = await setup_source("http.read", {"http.read": result})
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        receipt = await run_source_tool(*context, {"resource": "site"}, trace, uuid4())
        assert receipt.status == "succeeded"
        assert receipt.result == result
        audit = context[1].audit
        assert [entry.event for entry in audit] == ["proposed", "claimed", "succeeded"]
        assert all(
            entry.trace == trace and "site" not in entry.model_dump_json()
            for entry in audit
        )

    asyncio.run(exercise())


def test_error_tool_result_is_returned_without_shape_validation() -> None:
    async def exercise() -> None:
        class ErrorTransport(MockMCPTransport):
            async def call_tool(self, name, arguments):
                del name, arguments
                return MCPToolErrorResult(
                    content=({"type": "text", "text": "source_scope_denied"},)
                )

        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: ErrorTransport(
                tools=[{"name": "http.read"}]
            ),
        )
        owner = uuid4()
        integration = await manager.register(
            owner, IntegrationCreate(label="source", endpoint="https://source.test/mcp")
        )
        binding = SourceBinding(
            owner,
            integration.id,
            "http.read",
            frozenset({"monitor"}),
            frozenset({"site"}),
        )

        async def reader(*, revalidate: bool = False) -> Principal:
            return Principal(
                owner_id=owner,
                session_id=None,
                mode="enforce",
                authenticated=True,
                source="agent",
                role="monitor",
            )

        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        receipt = await run_source_tool(
            manager,
            MemoryToolStore(),
            reader,
            binding,
            {"resource": "site"},
            trace,
            uuid4(),
        )
        assert receipt.status == "succeeded"
        assert receipt.result == {
            "isError": True,
            "content": [{"type": "text", "text": "source_scope_denied"}],
        }

    asyncio.run(exercise())


def test_periodic_ticks_claim_only_one_call_per_due_time_across_workers() -> None:
    async def exercise() -> None:
        result = {"source": "http", "resource": "site", "data": {"status_code": 200}}
        manager, store, reader, binding = await setup_source(
            "http.read", {"http.read": result}
        )
        start = datetime(2026, 12, 24, tzinfo=UTC)
        schedule = SourceSchedule(uuid4(), binding, {"resource": "site"}, start, 60)

        async def tick(seconds: int):
            return await tick_source(
                manager, store, reader, schedule, start + timedelta(seconds=seconds)
            )

        assert await tick(-1) is None
        receipts = await asyncio.gather(tick(0), tick(0), tick(59))
        assert [r.result for r in receipts if r] == [result]
        later = await tick(60)
        assert later and later.status == "succeeded"
        assert len({r.trace.job_id for r in store.audit if r.event == "claimed"}) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "results",
    [
        {},
        {"http.read": {"source": "knowledge", "resource": "site", "data": {}}},
        {"http.read": {"source": "http", "resource": "elsewhere", "data": {}}},
        {"http.read": {"source": "http", "resource": "site", "data": "invalid"}},
    ],
)
def test_lost_or_invalid_result_is_unknown_and_never_replayed(results: dict) -> None:
    async def exercise() -> None:
        manager, store, reader, binding = await setup_source("http.read", results)
        now = datetime.now(UTC)
        schedule = SourceSchedule(uuid4(), binding, {"resource": "site"}, now, 30)
        receipt = await tick_source(manager, store, reader, schedule, now)
        assert receipt and receipt.status == "unknown" and receipt.result is None
        assert await tick_source(manager, store, reader, schedule, now) is None
        assert [a.event for a in store.audit] == ["proposed", "claimed", "unknown"]

    asyncio.run(exercise())


def test_one_shot_write_does_not_repeat_after_transport_failure() -> None:
    async def exercise() -> None:
        manager, store, reader, binding = await setup_source("home.control", {})
        now = datetime.now(UTC)
        schedule = SourceSchedule(
            uuid4(), binding, {"resource": "site", "state": "on"}, now
        )
        receipt = await tick_source(manager, store, reader, schedule, now)
        assert receipt and receipt.status == "unknown"
        assert (
            await tick_source(manager, store, reader, schedule, now + timedelta(days=1))
            is None
        )
        assert [a.event for a in store.audit] == ["proposed", "claimed", "unknown"]

    asyncio.run(exercise())


def test_periodic_worker_waits_for_next_slot_and_cancels_cleanly() -> None:
    async def exercise() -> None:
        result = {"source": "knowledge", "resource": "site", "data": {"results": []}}
        manager, store, reader, binding = await setup_source(
            "knowledge.search", {"knowledge.search": result}
        )
        schedule = SourceSchedule(
            uuid4(),
            binding,
            {"resource": "site", "query": "scope"},
            datetime.now(UTC),
            60,
        )
        stream = run_source_schedule(manager, store, reader, schedule)
        assert (await anext(stream)).result == result
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert [a.event for a in store.audit] == ["proposed", "claimed", "succeeded"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "patch",
    [
        IntegrationUpdate(enabled=False),
        IntegrationUpdate(endpoint="https://source.test/changed"),
    ],
)
def test_disable_or_reconfigure_before_dispatch_denies_the_old_binding(
    patch: IntegrationUpdate,
) -> None:
    async def exercise() -> None:
        manager, store, reader, binding = await setup_source("http.read", {})

        async def changing_reader(*, revalidate: bool = False) -> Principal:
            if revalidate:
                await manager.update(binding.owner_id, binding.integration_id, patch)
            return await reader(revalidate=revalidate)

        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        with pytest.raises(ToolError, match="tool_definition_changed"):
            await run_source_tool(
                manager,
                store,
                changing_reader,
                binding,
                {"resource": "site"},
                trace,
                uuid4(),
            )
        assert [a.event for a in store.audit] == ["proposed", "denied"]

    asyncio.run(exercise())


def test_request_cannot_expand_configured_resource_scope() -> None:
    async def exercise() -> None:
        context = await setup_source("knowledge.search", {})
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        with pytest.raises(ToolError, match="resource_scope_denied"):
            await run_source_tool(
                *context, {"resource": "other", "query": "scope"}, trace, uuid4()
            )
        assert [a.event for a in context[1].audit] == ["denied"]

    asyncio.run(exercise())


def test_schema_rediscovery_invalidates_in_flight_request() -> None:
    async def exercise() -> None:
        manager, store, reader, binding = await setup_source("http.read", {})

        async def changing_reader(*, revalidate: bool = False) -> Principal:
            if revalidate:
                await manager.repository.replace_tools(
                    binding.owner_id,
                    binding.integration_id,
                    [
                        IntegrationTool(
                            input_schema={"type": "object"},
                            integration_id=binding.integration_id,
                            name=binding.name,
                            schema_hash="new",
                        )
                    ],
                )
            return await reader(revalidate=revalidate)

        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        with pytest.raises(ToolError, match="tool_definition_changed"):
            await run_source_tool(
                manager,
                store,
                changing_reader,
                binding,
                {"resource": "site"},
                trace,
                uuid4(),
            )
        assert [a.event for a in store.audit] == ["proposed", "denied"]

    asyncio.run(exercise())


def test_idempotency_key_cannot_move_to_a_new_endpoint() -> None:
    async def exercise() -> None:
        context = await setup_source("http.read", {})
        manager, _, _, binding = context
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        key = uuid4()
        await run_source_tool(*context, {"resource": "site"}, trace, key)
        await manager.update(
            binding.owner_id,
            binding.integration_id,
            IntegrationUpdate(endpoint="https://source.test/changed"),
        )
        with pytest.raises(ToolError, match="idempotency_conflict"):
            await run_source_tool(*context, {"resource": "site"}, trace, key)

    asyncio.run(exercise())


def test_server_schedule_binds_profile_resource_and_due_time(tmp_path) -> None:
    import json

    from pda_persistence.env_config import ServerEnvConfig
    from pda_worker.sources import load_schedules

    path = tmp_path / "schedules.json"
    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "mcp_schedules_ref": path,
        }
    )
    owner, integration, schedule_id = uuid4(), uuid4(), uuid4()
    spec = {
        "id": str(schedule_id),
        "owner_id": str(owner),
        "integration_id": str(integration),
        "profile": "office",
        "name": "http.read",
        "resource": "site",
        "start": "2026-12-24T00:00:00Z",
        "interval_seconds": 60,
    }
    path.write_text(json.dumps([spec]))
    (schedule,) = load_schedules(config.mcp_schedules_ref)
    assert schedule.binding.resources == frozenset({"site"})
    assert schedule.binding.profile == "office"
    assert schedule.arguments == {"resource": "site"}
    assert schedule.due_at(datetime(2026, 12, 24, 0, 1, 2, tzinfo=UTC)).minute == 1
    for extra in (
        {"fields": {"resource": "other"}},
        {"name": "ssh.write"},
        {"start": "2026-12-24"},
    ):
        path.write_text(json.dumps([spec | extra]))
        with pytest.raises(ValueError):
            load_schedules(config.mcp_schedules_ref)


def test_scheduled_home_write_is_bound_to_one_profile_and_claimed_once() -> None:
    import json
    import sys
    from dataclasses import replace
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from unittest.mock import AsyncMock

    from pda_mcp.model import IntegrationKind
    from pda_mcp.sources.config import Target
    from pda_mcp.sources.server import SourceServer

    async def exercise(folder: str) -> None:
        backend = AsyncMock(return_value={"entity": "light.lamp", "requested": "on"})
        profile = Path(folder)
        source = SourceServer(
            source="home",
            resource="lamp",
            writable=True,
            target=Target(
                endpoint="https://home.test",
                address="192.0.2.7",
                options={"entity": "light.lamp", "states": "on"},
            ),
            fetch=backend,
        )
        (profile / "source.json").write_text(
            json.dumps(
                {
                    "source": "home",
                    "resource": "lamp",
                    "writable": True,
                    "target": source.target.model_dump(),
                }
            )
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=frozenset({"pda-source"}),
            transport_factory=lambda _, _secret: source,
        )
        owner = uuid4()
        integration = await manager.register(
            owner,
            IntegrationCreate(
                label="room",
                kind=IntegrationKind.MCP_STDIO,
                command="pda-source",
                args=(profile.name,),
            ),
        )
        store = MemoryToolStore()
        binding = SourceBinding(
            owner,
            integration.id,
            "home.control",
            frozenset({"scheduler"}),
            frozenset({"lamp"}),
            profile.name,
        )
        start = datetime.now(UTC)
        schedule = SourceSchedule(
            uuid4(), binding, {"resource": "lamp", "state": "on"}, start
        )

        async def reader(*, revalidate: bool = False) -> Principal:
            return Principal(
                owner_id=owner,
                session_id=None,
                mode="enforce",
                authenticated=True,
                source="agent",
                role="scheduler",
            )

        for _ in range(2):
            async for receipt in run_source_schedule(manager, store, reader, schedule):
                assert receipt.status == "succeeded"
        backend.assert_awaited_once()
        wrong_profile = replace(
            schedule, id=uuid4(), binding=replace(binding, profile="other")
        )
        with pytest.raises(ToolError, match="tool_definition_changed"):
            await tick_source(manager, store, reader, wrong_profile, start)
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].trace.correlation_id == wrong_profile.id
        invalid = replace(
            schedule, id=uuid4(), arguments={"resource": "lamp", "state": "off"}
        )
        with pytest.raises(ToolError, match="invalid_arguments"):
            await tick_source(manager, store, reader, invalid, start)
        assert store.audit[-1].event == "denied"
        backend.assert_awaited_once()

    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as folder:
        asyncio.run(exercise(folder))
