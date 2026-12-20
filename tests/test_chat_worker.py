import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway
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


def test_worker_records_ready_heartbeat_before_claiming(tmp_path: Path) -> None:
    owner_id = uuid4()
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id)
    gateway = LLMGateway(
        MockLLMProvider(model="mock-text", deltas=("ok",)),
        slot_store=slot_store,
        timeout_seconds=2,
    )
    store = _FakeStore()
    worker = ChatWorker(
        cast(PostgresChat, store), MainAgent(gateway, "mock-text"), owner_id
    )

    assert asyncio.run(worker.tick()) is False
    assert store.calls == [("heartbeat", "ready"), ("claim", owner_id)]


def test_worker_does_not_claim_when_ready_heartbeat_fails(tmp_path: Path) -> None:
    owner_id = uuid4()
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id)
    gateway = LLMGateway(
        MockLLMProvider(model="mock-text", deltas=("ok",)),
        slot_store=slot_store,
        timeout_seconds=2,
    )
    store = _FakeStore(fail_heartbeat=True)
    worker = ChatWorker(
        cast(PostgresChat, store), MainAgent(gateway, "mock-text"), owner_id
    )

    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    assert store.calls == [("heartbeat", "ready")]


def test_worker_records_blocked_heartbeat_without_claiming_when_slot_held(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id)
    with slot_store.locked() as slot:
        assert slot is not None
        assert slot.claim(uuid4())
    gateway = LLMGateway(
        _UnconfirmedCancelProvider(),
        slot_store=slot_store,
        timeout_seconds=2,
    )
    store = _FakeStore()
    worker = ChatWorker(
        cast(PostgresChat, store), MainAgent(gateway, "mock-text"), owner_id
    )

    assert asyncio.run(worker.tick()) is False
    assert store.calls == [("heartbeat", "blocked")]


def test_worker_failure_log_redacts_user_message_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    owner_id = uuid4()
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id)
    gateway = LLMGateway(
        MockLLMProvider(model="mock-text", deltas=(), failure=LLMRateLimited),
        slot_store=slot_store,
        timeout_seconds=2,
    )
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
    worker = ChatWorker(
        cast(PostgresChat, store), MainAgent(gateway, "mock-text"), owner_id
    )

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(worker.tick()) is True

    assert store.finished == [("chat.failed", None, "reply_failed")]
    assert any(str(turn.trace_id) in record.message for record in caplog.records)
    assert all(secret_text not in record.message for record in caplog.records)
    assert all("sk-secret-12345" not in record.message for record in caplog.records)
