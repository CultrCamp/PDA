import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_persistence.chat import (
    ChatRole,
    ChatUnavailable,
    EventType,
    Turn,
    WorkerStatus,
)
from pda_persistence.postgres import Claim, PostgresChat
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMEvent,
    LLMRateLimited,
    LLMRequest,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker


class _FakeStore:
    def __init__(
        self,
        *,
        fail_heartbeat: bool = False,
        claim_result: Claim | None = None,
        history: list[tuple[ChatRole, str]] | None = None,
    ) -> None:
        self.calls: list[tuple[str, object]] = []
        self._fail_heartbeat = fail_heartbeat
        self._claim_result = claim_result
        self._history = history or []
        self.finished: list[tuple[EventType, str | None, str | None]] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(
        self, worker_id: UUID, status: WorkerStatus
    ) -> None:
        self.calls.append(("heartbeat", status))
        if self._fail_heartbeat:
            raise ChatUnavailable

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        self.calls.append(("claim", owner_id))
        return self._claim_result

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        return list(self._history)

    async def delta(self, claim: Claim, text: str) -> bool:
        return True

    async def renew_lease(self, claim: Claim) -> bool:
        return False

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
    ) -> None:
        self.finished.append((event_type, reply, code))


class _UnconfirmedCancelProvider:
    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"mock-text"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if False:
            yield  # pragma: no cover

    async def cancel(self, request_id: UUID) -> CancelResult:
        return CancelResult.UNCONFIRMED


def _make_worker(
    tmp_path: Path,
    store: _FakeStore,
    *,
    owner_id: UUID,
    provider: object | None = None,
    hold_slot: bool = False,
    lease_renew_interval_seconds: float = 2.0,
) -> ChatWorker:
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id)
    if hold_slot:
        with slot_store.locked() as slot:
            assert slot is not None
            assert slot.claim(uuid4())
    llm = provider or MockLLMProvider(model="mock-text", deltas=("ok",))
    gateway = LLMGateway(
        cast(MockLLMProvider, llm),
        slot_store=slot_store,
        timeout_seconds=2,
    )
    return ChatWorker(
        cast(PostgresChat, store),
        MainAgent(gateway, "mock-text"),
        owner_id,
        lease_renew_interval_seconds=lease_renew_interval_seconds,
    )


def test_worker_preserves_lease_while_waiting_for_first_token_and_between_chunks(
    tmp_path: Path,
) -> None:
    class ExpiringStore(_FakeStore):
        deadline = 0.0
        renewals = 0

        async def claim(self, owner_id, worker_id):
            self.deadline = asyncio.get_running_loop().time() + 0.03
            return await super().claim(owner_id, worker_id)

        def check_lease(self):
            if asyncio.get_running_loop().time() >= self.deadline:
                raise ChatUnavailable

        async def renew_lease(self, claim):
            self.check_lease()
            self.renewals += 1
            self.deadline = asyncio.get_running_loop().time() + 0.03
            return False

        async def delta(self, claim, text):
            self.check_lease()
            return True

        async def finish(self, claim, event_type, *, reply=None, code=None):
            self.check_lease()
            await super().finish(claim, event_type, reply=reply, code=code)

    class SlowProvider(MockLLMProvider):
        async def stream(self, request):
            async for event in super().stream(request):
                await asyncio.sleep(0.06)
                yield event

    owner_id = uuid4()
    claim = Claim(
        Turn(
            id=uuid4(),
            conversation_id=uuid4(),
            state="running",
            trace_id=uuid4(),
            version=2,
        ),
        uuid4(),
        uuid4(),
        1,
        1,
        "concise",
    )
    store = ExpiringStore(claim_result=claim, history=[("user", "synthetic")])
    worker = _make_worker(
        tmp_path,
        store,
        owner_id=owner_id,
        provider=SlowProvider(model="mock-text", deltas=("first", "second")),
        lease_renew_interval_seconds=0.005,
    )
    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.completed", "firstsecond", None)]
    assert store.renewals >= 2


def test_lease_loss_closes_upstream_without_finishing_or_releasing_unknown_slot(
    tmp_path: Path,
) -> None:
    closed = []

    class FailingLease(_FakeStore):
        async def renew_lease(self, claim):
            raise ChatUnavailable

    class HangingProvider(MockLLMProvider):
        async def stream(self, request):
            try:
                await asyncio.Future()
                if False:
                    yield
            finally:
                closed.append(True)

    owner_id = uuid4()
    claim = Claim(
        Turn(
            id=uuid4(),
            conversation_id=uuid4(),
            state="running",
            trace_id=uuid4(),
            version=2,
        ),
        uuid4(),
        uuid4(),
        1,
        1,
        "concise",
    )
    store = FailingLease(claim_result=claim, history=[("user", "synthetic")])
    worker = _make_worker(
        tmp_path,
        store,
        owner_id=owner_id,
        provider=HangingProvider(model="mock-text", deltas=()),
        lease_renew_interval_seconds=0.005,
    )
    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())
    assert closed == [True]
    assert store.finished == []
    state = LLMSlotStore(tmp_path / "slot", subscription_id=owner_id).state()
    assert state.lifecycle_state == "unknown"
    assert state.request_id == claim.request_id


def test_worker_records_ready_heartbeat_before_claiming(tmp_path: Path) -> None:
    owner_id = uuid4()
    store = _FakeStore()
    worker = _make_worker(tmp_path, store, owner_id=owner_id)

    assert asyncio.run(worker.tick()) is False
    assert store.calls == [("heartbeat", "ready"), ("claim", owner_id)]


def test_worker_does_not_claim_when_ready_heartbeat_fails(tmp_path: Path) -> None:
    owner_id = uuid4()
    store = _FakeStore(fail_heartbeat=True)
    worker = _make_worker(tmp_path, store, owner_id=owner_id)

    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    assert store.calls == [("heartbeat", "ready")]


def test_worker_records_blocked_heartbeat_without_claiming_when_slot_held(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    store = _FakeStore()
    worker = _make_worker(
        tmp_path,
        store,
        owner_id=owner_id,
        provider=_UnconfirmedCancelProvider(),
        hold_slot=True,
    )

    assert asyncio.run(worker.tick()) is False
    assert store.calls == [("heartbeat", "blocked")]


def test_worker_failure_log_redacts_user_message_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    owner_id = uuid4()
    turn = Turn(
        id=uuid4(),
        conversation_id=uuid4(),
        state="running",
        trace_id=uuid4(),
        version=2,
    )
    claim = Claim(
        turn=turn,
        request_id=uuid4(),
        worker_id=uuid4(),
        input_sequence=1,
        core_version=1,
        tone="concise",
    )
    secret_text = "합성 비밀 사용자 입력 sk-secret-12345"
    store = _FakeStore(claim_result=claim, history=[("user", secret_text)])
    worker = _make_worker(
        tmp_path,
        store,
        owner_id=owner_id,
        provider=MockLLMProvider(model="mock-text", deltas=(), failure=LLMRateLimited),
    )

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(worker.tick()) is True

    assert store.finished == [("chat.failed", None, "reply_failed")]
    assert any(str(turn.trace_id) in record.message for record in caplog.records)
    assert all(secret_text not in record.message for record in caplog.records)
    assert all("sk-secret-12345" not in record.message for record in caplog.records)


def test_failed_reply_records_finish_and_log_when_lease_renewal_is_unavailable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class FailingRenew(_FakeStore):
        async def renew_lease(self, claim):
            raise ChatUnavailable

    class BusyGateway:
        active_request_id = None

        def stream(self, request):
            raise LLMGatewayBusy("slot held")

    owner_id = uuid4()
    turn = Turn(
        id=uuid4(),
        conversation_id=uuid4(),
        state="running",
        trace_id=uuid4(),
        version=2,
    )
    claim = Claim(
        turn=turn,
        request_id=uuid4(),
        worker_id=uuid4(),
        input_sequence=1,
        core_version=1,
        tone="concise",
    )
    store = FailingRenew(claim_result=claim, history=[("user", "synthetic")])
    worker = ChatWorker(
        cast(PostgresChat, store),
        MainAgent(cast(LLMGateway, BusyGateway()), "mock-text"),
        owner_id,
    )

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(worker.tick()) is True

    assert store.finished == [("chat.failed", None, "provider_busy")]
    assert any(
        f"chat_failed code=provider_busy trace_id={turn.trace_id}" in record.message
        for record in caplog.records
    )


def test_failed_reply_logs_and_fails_closed_when_finish_loses_lease(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class LostLease(_FakeStore):
        async def renew_lease(self, claim):
            raise ChatUnavailable

        async def finish(self, claim, event_type, *, reply=None, code=None):
            raise ChatUnavailable

    owner_id = uuid4()
    turn = Turn(
        id=uuid4(),
        conversation_id=uuid4(),
        state="running",
        trace_id=uuid4(),
        version=2,
    )
    claim = Claim(
        turn=turn,
        request_id=uuid4(),
        worker_id=uuid4(),
        input_sequence=1,
        core_version=1,
        tone="concise",
    )
    store = LostLease(claim_result=claim, history=[("user", "synthetic")])
    worker = _make_worker(
        tmp_path,
        store,
        owner_id=owner_id,
        provider=MockLLMProvider(model="mock-text", deltas=(), failure=LLMRateLimited),
    )

    with caplog.at_level(logging.WARNING), pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    assert store.finished == []
    assert any(
        f"chat_failed code=reply_failed trace_id={turn.trace_id}" in record.message
        for record in caplog.records
    )
