import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.provider_router import (
    LLMQuotaExceeded,
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    UsageRecord,
    compute_key_scope_hash,
)
from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMRequest,
    LLMTextDelta,
    LLMTimeout,
    LLMUsage,
)
from pda_providers.mock_llm import MockLLMProvider


class _UnconfirmableHangingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls: list[UUID] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"compat-a"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.calls.append(request.request_id)
        self.started.set()
        yield LLMTextDelta(request.request_id, "partial")
        await self.release.wait()
        yield LLMCompleted(request.request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        return CancelResult.UNCONFIRMED


class _UsageMockProvider(MockLLMProvider):
    def __init__(self, *, model: str, deltas: tuple[str, ...], usage: LLMUsage) -> None:
        super().__init__(model=model, deltas=deltas)
        self._usage = usage

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        async for event in super().stream(request):
            if isinstance(event, LLMCompleted):
                yield LLMCompleted(
                    event.request_id, usage=self._usage, remote_id="rmt-1"
                )
            else:
                yield event


def _make_request(model: str = "compat-a") -> LLMRequest:
    return LLMRequest(uuid4(), model, (LLMMessage("user", "synthetic hello"),))


def test_slot_tracks_owner_epoch_unknown_state_and_safe_operator_release(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=uuid4())
        initial = slot_store.state()
        assert initial.lifecycle_state == "idle"
        assert initial.owner_epoch == 0
        assert initial.request_id is None

        provider = _UnconfirmableHangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.05)
        first = _make_request()

        async with aclosing(gateway.stream(first)) as stream:
            assert await anext(stream) == LLMTextDelta(first.request_id, "partial")
            with pytest.raises(LLMTimeout):
                await anext(stream)

        stuck = gateway.slot_state()
        assert stuck.lifecycle_state == "unknown"
        assert stuck.request_id == first.request_id
        assert stuck.owner_epoch == 1
        assert stuck.unknown_reason is not None

        # Wrong epoch or wrong request ID must be rejected.
        with pytest.raises(LLMSlotUnavailable):
            gateway.operator_release(
                first.request_id, expected_epoch=99, reason="wrong epoch"
            )
        with pytest.raises(LLMSlotUnavailable):
            gateway.operator_release(
                uuid4(), expected_epoch=stuck.owner_epoch, reason="wrong request"
            )
        with pytest.raises(ValueError):
            gateway.operator_release(
                first.request_id, expected_epoch=stuck.owner_epoch, reason="   "
            )

        # Still blocked until valid operator release.
        with pytest.raises(LLMGatewayBusy):
            async for _ in gateway.stream(_make_request()):
                pass

        released = gateway.operator_release(
            first.request_id,
            expected_epoch=stuck.owner_epoch,
            reason="operator verified remote request ended",
        )
        assert released.lifecycle_state == "idle"
        assert released.request_id is None
        assert released.owner_epoch == 2

        # Next request now succeeds and advances epoch again.
        provider.release.set()
        second = _make_request()
        events = [event async for event in gateway.stream(second)]
        assert isinstance(events[-1], LLMCompleted)
        final = gateway.slot_state()
        assert final.lifecycle_state == "idle"
        assert final.owner_epoch == 3

    asyncio.run(asyncio.wait_for(run(), timeout=3))


def test_operator_release_blocked_while_live_stream_owns_slot(tmp_path: Path) -> None:
    async def run() -> None:
        slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=uuid4())
        provider = _UnconfirmableHangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=5)
        req = _make_request()

        async with aclosing(gateway.stream(req)) as stream:
            await anext(stream)
            active = gateway.slot_state()
            assert active.lifecycle_state == "active"
            assert active.owner_epoch == 1
            with pytest.raises(LLMSlotUnavailable):
                gateway.operator_release(
                    req.request_id,
                    expected_epoch=active.owner_epoch,
                    reason="premature release",
                )
            provider.release.set()
            assert isinstance(await anext(stream), LLMCompleted)

    asyncio.run(asyncio.wait_for(run(), timeout=3))


def test_auth_error_before_deltas_releases_slot(tmp_path: Path) -> None:
    class _AuthFailProvider(MockLLMProvider):
        async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
            if False:
                yield  # pragma: no cover
            raise LLMAuthenticationError("bad credentials")

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=uuid4())
        gateway = LLMGateway(
            _AuthFailProvider(model="compat-a", deltas=()),
            slot_store=slot_store,
            timeout_seconds=2,
        )
        with pytest.raises(LLMAuthenticationError):
            async for _ in gateway.stream(_make_request()):
                pass
        assert gateway.slot_state().lifecycle_state == "idle"

    asyncio.run(run())


def test_router_rejects_duplicate_key_scope_across_routes(tmp_path: Path) -> None:
    key_hash = compute_key_scope_hash("https://llm.example.test/v1", "sk-shared-key")
    gw1 = LLMGateway(
        MockLLMProvider(model="m1", deltas=("a",)),
        slot_store=LLMSlotStore.initialize(tmp_path / "s1", subscription_id=uuid4()),
        timeout_seconds=2,
    )
    gw2 = LLMGateway(
        MockLLMProvider(model="m2", deltas=("b",)),
        slot_store=LLMSlotStore.initialize(tmp_path / "s2", subscription_id=uuid4()),
        timeout_seconds=2,
    )
    route1 = ProviderRoute(
        provider_id=uuid4(),
        provider_key="primary",
        model="m1",
        key_scope_hash=key_hash,
        gateway=gw1,
        policy=UsagePolicy(mode="unlimited"),
    )
    route2 = ProviderRoute(
        provider_id=uuid4(),
        provider_key="fallback-bypass",
        model="m2",
        key_scope_hash=key_hash,
        gateway=gw2,
        policy=UsagePolicy(mode="unlimited"),
    )
    with pytest.raises(ValueError, match="duplicate key scope"):
        PolicyLLMRouter([route1, route2], allow_fallback=True)


def test_router_enforces_hard_soft_unlimited_quotas_and_authorized_fallback(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        records: list[UsageRecord] = []
        primary_id = uuid4()
        fallback_id = uuid4()

        primary_gw = LLMGateway(
            _UsageMockProvider(
                model="m-primary",
                deltas=("primary",),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            ),
            slot_store=LLMSlotStore.initialize(
                tmp_path / "p", subscription_id=primary_id
            ),
            timeout_seconds=2,
        )
        fallback_gw = LLMGateway(
            _UsageMockProvider(
                model="m-fallback",
                deltas=("fallback-ok",),
                usage=LLMUsage(prompt_tokens=4, completion_tokens=3, total_tokens=7),
            ),
            slot_store=LLMSlotStore.initialize(
                tmp_path / "f", subscription_id=fallback_id
            ),
            timeout_seconds=2,
        )

        # Hard quota already exhausted on primary (used=100, limit=100)
        usage_totals = {primary_id: 100.0, fallback_id: 10.0}

        routes = [
            ProviderRoute(
                provider_id=primary_id,
                provider_key="primary",
                model="m-primary",
                key_scope_hash=compute_key_scope_hash(
                    "https://a.example.test/v1", "key-a"
                ),
                gateway=primary_gw,
                policy=UsagePolicy(mode="hard", metric="requests", threshold=100),
            ),
            ProviderRoute(
                provider_id=fallback_id,
                provider_key="fallback",
                model="m-fallback",
                key_scope_hash=compute_key_scope_hash(
                    "https://b.example.test/v1", "key-b"
                ),
                gateway=fallback_gw,
                policy=UsagePolicy(mode="soft", metric="requests", threshold=5),
            ),
        ]

        # When allow_fallback=False, hard limit blocks without falling back.
        strict_router = PolicyLLMRouter(
            routes,
            allow_fallback=False,
            usage_reader=lambda pid, _policy: usage_totals.get(pid, 0.0),
            usage_recorder=records.append,
        )
        with pytest.raises(LLMQuotaExceeded):
            async for _ in strict_router.stream(_make_request("m-primary")):
                pass
        assert records[-1].outcome == "quota_blocked"
        assert records[-1].provider_id == primary_id

        # When allow_fallback=True, distinct fallback executes and marks soft limit warning.
        fallback_router = PolicyLLMRouter(
            routes,
            allow_fallback=True,
            usage_reader=lambda pid, _policy: usage_totals.get(pid, 0.0),
            usage_recorder=records.append,
        )
        req = _make_request("m-primary")
        events = [event async for event in fallback_router.stream(req)]
        assert events[0] == LLMTextDelta(req.request_id, "fallback-ok")
        assert isinstance(events[-1], LLMCompleted)
        assert records[-1].provider_id == fallback_id
        assert records[-1].outcome == "succeeded"
        assert records[-1].soft_limit_warning is True
        assert records[-1].total_tokens == 7
        assert records[-1].measured is True

    asyncio.run(run())


def test_router_never_falls_back_on_partial_failure_or_slot_busy(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        primary_id = uuid4()
        fallback_id = uuid4()
        records: list[UsageRecord] = []

        primary_gw = LLMGateway(
            MockLLMProvider(model="m1", deltas=("partial",), failure=LLMTimeout),
            slot_store=LLMSlotStore.initialize(
                tmp_path / "p", subscription_id=primary_id
            ),
            timeout_seconds=2,
        )
        fallback_gw = LLMGateway(
            MockLLMProvider(model="m2", deltas=("should-not-run",)),
            slot_store=LLMSlotStore.initialize(
                tmp_path / "f", subscription_id=fallback_id
            ),
            timeout_seconds=2,
        )
        router = PolicyLLMRouter(
            [
                ProviderRoute(
                    provider_id=primary_id,
                    provider_key="primary",
                    model="m1",
                    key_scope_hash=compute_key_scope_hash(
                        "https://a.example.test/v1", "k1"
                    ),
                    gateway=primary_gw,
                    policy=UsagePolicy(mode="unlimited"),
                ),
                ProviderRoute(
                    provider_id=fallback_id,
                    provider_key="fallback",
                    model="m2",
                    key_scope_hash=compute_key_scope_hash(
                        "https://b.example.test/v1", "k2"
                    ),
                    gateway=fallback_gw,
                    policy=UsagePolicy(mode="unlimited"),
                ),
            ],
            allow_fallback=True,
            usage_recorder=records.append,
        )

        # Partial failure yields delta then raises LLMTimeout without touching fallback.
        req = _make_request("m1")
        events = []
        with pytest.raises(LLMTimeout):
            async for event in router.stream(req):
                events.append(event)
        assert events == [LLMTextDelta(req.request_id, "partial")]
        assert all(r.provider_id == primary_id for r in records)
        assert records[-1].outcome == "timeout"

        # Now primary slot is held in unknown state -> must raise LLMGatewayBusy, NOT bypass to fallback!
        with pytest.raises(LLMGatewayBusy):
            async for _ in router.stream(_make_request("m1")):
                pass
        assert all(r.provider_id == primary_id for r in records)

    asyncio.run(run())


def test_v1_slot_database_migrates_safely_to_v2(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    directory = tmp_path / "legacy-slot"
    directory.mkdir(mode=0o700)
    (directory / "slot.lock").touch(mode=0o600)
    sub_id = uuid4()
    inflight_id = uuid4()
    with closing(sqlite3.connect(directory / "slot.sqlite3", autocommit=True)) as conn:
        conn.execute("""
            CREATE TABLE slot (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                subscription_id TEXT NOT NULL,
                request_id TEXT
            ) STRICT
        """)
        conn.execute(
            "INSERT INTO slot (singleton, subscription_id, request_id) VALUES (1, ?, ?)",
            (str(sub_id), str(inflight_id)),
        )
        conn.execute("PRAGMA user_version = 1")

    reopened = LLMSlotStore(directory, subscription_id=sub_id)
    state = reopened.state()
    assert state.request_id == inflight_id
    assert state.lifecycle_state == "unknown"
    assert state.owner_epoch == 1
    assert state.unknown_reason == "migrated_inflight"


def test_worker_runtime_streams_openai_compatible_and_rejects_parallel_config(
    tmp_path: Path,
) -> None:
    import json
    from typing import cast

    import httpx2
    from pydantic import ValidationError

    from pda_persistence.chat import Turn
    from pda_persistence.postgres import Claim, PostgresChat
    from pda_worker.runtime import (
        ProviderRuntimeConfig,
        WorkerLLMConfig,
        build_chat_worker,
    )

    key_file = tmp_path / "openai.key"
    key_file.write_text("sk-worker-secret-777\n", encoding="utf-8")
    slot_dir = tmp_path / "worker-slot"
    provider_id = uuid4()

    with pytest.raises(ValidationError):
        ProviderRuntimeConfig.model_validate(
            {
                "provider_id": provider_id,
                "provider_key": "bad-parallel",
                "base_url": "https://llm.example.test/v1",
                "model": "model-x",
                "api_key_ref": key_file,
                "slot_directory": slot_dir,
                "max_concurrent_requests": 2,
            }
        )

    LLMSlotStore.initialize(slot_dir, subscription_id=provider_id)
    config = WorkerLLMConfig(
        primary=ProviderRuntimeConfig(
            provider_id=provider_id,
            provider_key="personal-openai",
            base_url="https://llm.example.test/v1",
            model="model-live-compat",
            api_key_ref=key_file,
            slot_directory=slot_dir,
        )
    )

    async def handler(_request: httpx2.Request) -> httpx2.Response:
        sse = (
            f"data: {json.dumps({'id': 'c1', 'choices': [{'delta': {'content': 'Hello '}}]})}\n\n"
            f"data: {json.dumps({'id': 'c1', 'choices': [{'delta': {'content': 'world'}}], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}})}\n\n"
            "data: [DONE]\n\n"
        ).encode()
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse
        )

    owner_id = uuid4()
    turn = Turn(
        id=uuid4(),
        conversation_id=uuid4(),
        state="running",
        trace_id=uuid4(),
        version=1,
    )
    claim = Claim(
        turn=turn,
        request_id=uuid4(),
        worker_id=uuid4(),
        input_sequence=1,
        core_version=1,
        tone="concise",
    )

    class _MinimalStore:
        def __init__(self) -> None:
            self.deltas: list[str] = []
            self.finished: list[tuple[str, str | None, str | None]] = []

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def worker_lock(self):
            yield True

        async def record_worker_heartbeat(self, _worker_id, _status) -> None:
            pass

        async def claim(self, _owner_id, _worker_id):
            return claim

        async def context(self, _claim):
            return [("user", "hi")]

        async def delta(self, _claim, text: str) -> bool:
            self.deltas.append(text)
            return True

        async def finish(self, _claim, event_type, *, reply=None, code=None) -> None:
            self.finished.append((event_type, reply, code))

    records: list[UsageRecord] = []
    store = _MinimalStore()
    worker = build_chat_worker(
        cast(PostgresChat, store),
        owner_id,
        config,
        transport=httpx2.MockTransport(handler),
        usage_recorder=records.append,
    )
    assert asyncio.run(worker.tick()) is True
    assert store.deltas == ["Hello ", "world"]
    assert store.finished == [("chat.completed", "Hello world", None)]
    assert len(records) == 1
    assert records[0].outcome == "succeeded"
    assert records[0].total_tokens == 7
