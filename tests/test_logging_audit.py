"""Tests for the operational-to-audit coordinator (LOG-15)."""

from __future__ import annotations

import io
import threading
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from pda_logging import (
    LoggingRuntimeConfig,
    configure_logging,
    emit,
    get_logger,
    shutdown_logging,
)
from pda_logging.logging_audit import (
    AuditCoordinator,
    AuditReceipt,
    AuditReconcileSummary,
    AuditRecord,
    InMemoryReceiptStore,
    JsonlFileReceiptStore,
    ReceiptStoreProtocol,
)
from pda_logging.testing import MemoryCaptureSink


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)


def make_record(**overrides: Any) -> AuditRecord:
    values: dict[str, Any] = {
        "event_id": "evt-0001",
        "domain": "auth",
        "action": "login",
        "actor_scope": "user",
        "object_ref": "session:1",
        "outcome": "ok",
        "trace_id": "trace-0001",
    }
    values.update(overrides)
    return AuditRecord(**values)


class FakeTransaction:
    def __init__(self, store: FakeAuditStore) -> None:
        self._store = store
        self.state: dict[str, Any] = {}
        self.audit_rows: list[AuditRecord] = []
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True
        self._store.committed_state = dict(self.state)
        self._store.committed_audit.extend(self.audit_rows)

    def rollback(self) -> None:
        self.rolled_back = True
        self.state.clear()
        self.audit_rows.clear()


class FakeAuditStore:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.records: list[AuditRecord] = []
        self.committed_state: dict[str, Any] = {}
        self.committed_audit: list[AuditRecord] = []

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        if self.fail:
            raise RuntimeError(
                "synthetic audit failure secret=sk-test-secret-1234567890 "
                "/home/alice/private"
            )
        if tx is not None:
            tx.audit_rows.append(record)
        else:
            self.records.append(record)
        return f"audit-{len(self.records) + len(self.committed_audit) + 1}"


class IdempotentAuditStore:
    """Audit store that deduplicates writes by ``dedup_key``."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.rows: list[AuditRecord] = []
        self._lock = threading.Lock()
        self._ids_by_dedup_key: dict[str, str] = {}

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del tx
        with self._lock:
            if self.fail:
                raise RuntimeError(
                    "synthetic audit failure "
                    "secret=sk-test-secret-1234567890 /home/alice/private"
                )
            if dedup_key is not None and dedup_key in self._ids_by_dedup_key:
                return self._ids_by_dedup_key[dedup_key]
            self.rows.append(record)
            record_id = f"audit-{len(self.rows)}"
            if dedup_key is not None:
                self._ids_by_dedup_key[dedup_key] = record_id
            return record_id


class FailingMarkReceiptStore:
    """Receipt store wrapper that simulates a crash on mark_reconciled."""

    def __init__(
        self,
        inner: ReceiptStoreProtocol,
        *,
        fail_key: str,
    ) -> None:
        self._inner = inner
        self._fail_key = fail_key
        self.mark_attempts = 0

    def save_receipt(self, receipt: AuditReceipt) -> bool:
        return self._inner.save_receipt(receipt)

    def list_pending(self) -> tuple[AuditReceipt, ...]:
        return tuple(self._inner.list_pending())

    def mark_reconciled(self, dedup_key: str) -> None:
        self.mark_attempts += 1
        if dedup_key == self._fail_key:
            raise RuntimeError(
                "simulated crash secret=sk-test-secret-1234567890"
            )
        self._inner.mark_reconciled(dedup_key)

    def is_reconciled(self, dedup_key: str) -> bool:
        return self._inner.is_reconciled(dedup_key)


class SelectiveMarkFailureReceiptStore(InMemoryReceiptStore):
    """In-memory store whose mark_reconciled fails for selected keys."""

    def __init__(self, fail_keys: set[str]) -> None:
        super().__init__()
        self._fail_keys = fail_keys
        self.mark_attempts: list[str] = []

    def mark_reconciled(self, dedup_key: str) -> None:
        self.mark_attempts.append(dedup_key)
        if dedup_key in self._fail_keys:
            raise RuntimeError(
                "synthetic mark failure "
                "secret=sk-test-secret-1234567890 /home/alice/private"
            )
        super().mark_reconciled(dedup_key)


class FailingListReceiptStore(InMemoryReceiptStore):
    """In-memory store whose list_pending always fails."""

    def list_pending(self) -> tuple[AuditReceipt, ...]:
        raise RuntimeError(
            "synthetic list failure "
            "secret=sk-test-secret-1234567890 /home/alice/private"
        )


class DenyPolicyWrapper:
    """Policy wrapper that always denies and records the audit decision."""

    def __init__(self, coordinator: AuditCoordinator) -> None:
        self._coordinator = coordinator
        self.allowed = True
        self.denied = False

    def authorize(
        self,
        tx_factory: Any,
        state_change: Any,
        audit_record: AuditRecord,
    ) -> bool:
        self.allowed = False
        self.denied = True
        return self._coordinator.execute_in_transaction(
            tx_factory,
            state_change,
            audit_record,
            denied=True,
        )


def test_execute_in_transaction_commits_state_and_audit_together() -> None:
    store = FakeAuditStore()
    coordinator = AuditCoordinator(store)
    tx = FakeTransaction(store)
    record = make_record()

    def state_change(transaction: FakeTransaction) -> None:
        transaction.state["changed"] = True

    result = coordinator.execute_in_transaction(
        lambda: tx,
        state_change,
        record,
    )

    assert result is True
    assert tx.committed is True
    assert tx.rolled_back is False
    assert store.committed_state == {"changed": True}
    assert store.committed_audit == [record]
    assert store.records == []
    assert coordinator.write_failure_count == 0


def test_execute_in_transaction_rolls_back_state_and_audit_on_audit_failure() -> (
    None
):
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore(fail=True)
    coordinator = AuditCoordinator(store)
    tx = FakeTransaction(store)
    record = make_record()

    def state_change(transaction: FakeTransaction) -> None:
        transaction.state["changed"] = True

    result = coordinator.execute_in_transaction(
        lambda: tx,
        state_change,
        record,
    )

    assert result is False
    assert tx.committed is False
    assert tx.rolled_back is True
    assert store.committed_state == {}
    assert store.committed_audit == []
    assert store.records == []
    assert coordinator.write_failure_count == 1

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.level.value == "error"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "login"
    assert "denied" not in event.fields
    serialized = event.to_json()
    assert "sk-test-secret" not in serialized
    assert "synthetic audit failure" not in serialized
    assert "/home/alice" not in serialized


def test_audit_write_failure_preserves_denial_and_emits_safe_event() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore(fail=True)
    coordinator = AuditCoordinator(store)
    tx = FakeTransaction(store)
    record = make_record(outcome="denied", reason="permission_denied")
    policy = DenyPolicyWrapper(coordinator)

    def state_change(transaction: FakeTransaction) -> None:
        transaction.state["attempted"] = True

    result = policy.authorize(lambda: tx, state_change, record)

    assert result is False
    assert policy.allowed is False
    assert policy.denied is True
    assert tx.rolled_back is True
    assert tx.committed is False
    assert store.committed_state == {}
    assert store.committed_audit == []
    assert coordinator.write_failure_count == 1

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "login"
    assert event.fields["denied"] is True
    serialized = event.to_json()
    assert "sk-test-secret" not in serialized
    assert "synthetic audit failure" not in serialized


def test_state_change_failure_rolls_back_and_skips_audit_write() -> None:
    store = FakeAuditStore()
    coordinator = AuditCoordinator(store)
    tx = FakeTransaction(store)

    def state_change(transaction: FakeTransaction) -> None:
        transaction.state["partial"] = True
        raise RuntimeError("synthetic state failure")

    with pytest.raises(RuntimeError):
        coordinator.execute_in_transaction(
            lambda: tx,
            state_change,
            make_record(),
        )

    assert tx.rolled_back is True
    assert tx.committed is False
    assert store.committed_state == {}
    assert store.committed_audit == []
    assert coordinator.write_failure_count == 0


def test_cross_store_receipt_reconcile_is_idempotent_and_does_not_rerun_effects() -> (
    None
):
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore(fail=True)
    receipts = InMemoryReceiptStore()
    coordinator = AuditCoordinator(
        store,
        receipts,
        clock=lambda: "2026-12-31T00:00:00Z",
    )
    record = make_record(
        metadata={"password": "hunter2", "safe_field": "value"}
    )
    effects = {"external_effect": 0, "slot_release": 0}

    def external_effect() -> None:
        effects["external_effect"] += 1

    def slot_release() -> None:
        effects["slot_release"] += 1

    external_effect()
    slot_release()

    assert coordinator.record_cross_store(record, dedup_key="dedup-1") is False
    assert coordinator.record_cross_store(record, dedup_key="dedup-1") is False

    pending = receipts.list_pending()
    assert len(pending) == 1
    receipt = pending[0]
    assert receipt.dedup_key == "dedup-1"
    assert receipt.record == record
    assert receipt.created_at == "2026-12-31T00:00:00Z"
    assert receipt.attempts == 0
    assert "password" not in receipt.record.metadata
    assert "hunter2" not in repr(receipt)
    assert receipt.record.metadata["safe_field"] == "value"
    assert coordinator.write_failure_count == 2
    assert len(capture.find(event="audit.write_failed")) == 2
    assert effects == {"external_effect": 1, "slot_release": 1}

    store.fail = False
    summary = coordinator.reconcile_receipts()

    assert summary == AuditReconcileSummary(
        reconciled=1,
        failed=0,
        skipped=0,
    )
    assert store.records == [record]
    assert effects == {"external_effect": 1, "slot_release": 1}
    assert receipts.list_pending() == ()

    second_summary = coordinator.reconcile_receipts()
    assert second_summary == AuditReconcileSummary(
        reconciled=0,
        failed=0,
        skipped=0,
    )
    assert store.records == [record]
    assert effects == {"external_effect": 1, "slot_release": 1}

    assert coordinator.record_cross_store(record, dedup_key="dedup-1") is True
    assert store.records == [record]
    assert effects == {"external_effect": 1, "slot_release": 1}


def test_reconcile_failure_keeps_receipt_pending_and_emits_safe_event() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore(fail=True)
    receipts = InMemoryReceiptStore()
    coordinator = AuditCoordinator(
        store,
        receipts,
        clock=lambda: "2026-12-31T00:00:00Z",
    )
    record = make_record()

    assert coordinator.record_cross_store(record, dedup_key="dedup-2") is False
    assert coordinator.write_failure_count == 1

    summary = coordinator.reconcile_receipts()

    assert summary == AuditReconcileSummary(
        reconciled=0,
        failed=1,
        skipped=0,
    )
    assert len(receipts.list_pending()) == 1
    assert coordinator.write_failure_count == 2
    events = capture.find(event="audit.write_failed")
    assert len(events) == 2
    for event in events:
        assert event.reason == "audit_write_failed"
        assert "sk-test-secret" not in event.to_json()


def test_logging_calls_never_create_audit_rows() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore()
    coordinator = AuditCoordinator(store)

    assert emit(
        "audit",
        "audit.auth.login",
        fields={"domain": "auth", "action": "login"},
    ) is True
    assert get_logger("audit").info("audit.auth.login") is True
    assert get_logger("auth").error("synthetic operational error") is True

    assert store.records == []
    assert store.committed_audit == []
    assert coordinator.write_failure_count == 0
    assert len(capture.find(event="audit.auth.login")) >= 1


def test_audit_record_sanitizes_metadata_and_validates_inputs() -> None:
    record = make_record(
        metadata={"password": "hunter2", "safe_field": "value"}
    )

    assert "password" not in record.metadata
    assert "hunter2" not in repr(record)
    assert record.metadata["safe_field"] == "value"

    with pytest.raises(ValueError):
        make_record(domain="unknown")
    with pytest.raises(ValueError):
        make_record(event_id="")
    bad_metadata: Any = {1: "x"}
    with pytest.raises(TypeError):
        make_record(metadata=bad_metadata)

    field_name = "action"
    with pytest.raises(FrozenInstanceError):
        setattr(record, field_name, "other")


def test_in_memory_receipt_store_is_idempotent_and_tracks_reconciliation() -> None:
    store = InMemoryReceiptStore()
    record = make_record()
    receipt = AuditReceipt(
        dedup_key="dedup-3",
        record=record,
        created_at="2026-12-31T00:00:00Z",
    )

    assert store.save_receipt(receipt) is True
    assert store.save_receipt(receipt) is False
    assert list(store.list_pending()) == [receipt]

    store.mark_reconciled("dedup-3")

    assert list(store.list_pending()) == []
    assert store.save_receipt(receipt) is False

    with pytest.raises(ValueError):
        AuditReceipt(
            dedup_key="dedup-4",
            record=record,
            created_at="not-a-timestamp",
        )


def test_jsonl_file_receipt_store_persists_across_instances(
    tmp_path: Path,
) -> None:
    path = tmp_path / "receipts.jsonl"
    store = JsonlFileReceiptStore(path)
    record = make_record(metadata={"safe_field": "value"})
    receipt = AuditReceipt(
        dedup_key="dedup-file",
        record=record,
        created_at="2026-12-31T00:00:00Z",
    )

    assert store.save_receipt(receipt) is True
    assert store.save_receipt(receipt) is False
    assert list(store.list_pending()) == [receipt]

    reopened = JsonlFileReceiptStore(path)
    assert list(reopened.list_pending()) == [receipt]
    assert reopened.is_reconciled("dedup-file") is False
    assert reopened.save_receipt(receipt) is False

    reopened.mark_reconciled("dedup-file")
    assert reopened.is_reconciled("dedup-file") is True
    assert reopened.list_pending() == ()
    assert reopened.save_receipt(receipt) is False

    final = JsonlFileReceiptStore(path)
    assert final.is_reconciled("dedup-file") is True
    assert final.list_pending() == ()
    assert final.save_receipt(receipt) is False


def test_fresh_coordinator_reads_persisted_reconciled_state(
    tmp_path: Path,
) -> None:
    path = tmp_path / "receipts.jsonl"
    store = FakeAuditStore()
    record = make_record()
    first = AuditCoordinator(store, JsonlFileReceiptStore(path))

    assert first.record_cross_store(record, dedup_key="dedup-restart") is True
    assert store.records == [record]

    restarted = AuditCoordinator(store, JsonlFileReceiptStore(path))

    assert restarted.record_cross_store(record, dedup_key="dedup-restart") is True
    assert store.records == [record]


def test_crash_between_write_and_mark_then_fresh_coordinator_avoids_duplicates(
    tmp_path: Path,
) -> None:
    path = tmp_path / "receipts.jsonl"
    store = IdempotentAuditStore()
    durable = JsonlFileReceiptStore(path)
    crashing = FailingMarkReceiptStore(durable, fail_key="dedup-crash")
    record = make_record()
    coordinator = AuditCoordinator(store, crashing)

    assert coordinator.record_cross_store(record, dedup_key="dedup-crash") is True
    assert len(store.rows) == 1
    assert crashing.mark_attempts == 1
    assert durable.is_reconciled("dedup-crash") is False

    restarted = AuditCoordinator(store, JsonlFileReceiptStore(path))

    assert (
        restarted.record_cross_store(record, dedup_key="dedup-crash") is True
    )
    assert len(store.rows) == 1
    assert JsonlFileReceiptStore(path).is_reconciled("dedup-crash") is True


def test_reconcile_crash_between_write_and_mark_replays_idempotently(
    tmp_path: Path,
) -> None:
    path = tmp_path / "receipts.jsonl"
    store = IdempotentAuditStore(fail=True)
    record = make_record()
    initial = AuditCoordinator(
        store,
        JsonlFileReceiptStore(path),
        clock=lambda: "2026-12-31T00:00:00Z",
    )

    assert (
        initial.record_cross_store(record, dedup_key="dedup-reconcile") is False
    )
    assert len(store.rows) == 0

    store.fail = False
    crashing = FailingMarkReceiptStore(
        JsonlFileReceiptStore(path),
        fail_key="dedup-reconcile",
    )
    second = AuditCoordinator(store, crashing)

    summary = second.reconcile_receipts()

    assert summary == AuditReconcileSummary(
        reconciled=0,
        failed=1,
        skipped=0,
    )
    assert len(store.rows) == 1
    assert crashing.mark_attempts == 1
    assert list(JsonlFileReceiptStore(path).list_pending()) == [
        AuditReceipt(
            dedup_key="dedup-reconcile",
            record=record,
            created_at="2026-12-31T00:00:00Z",
        )
    ]

    third = AuditCoordinator(store, JsonlFileReceiptStore(path))
    final_summary = third.reconcile_receipts()

    assert final_summary == AuditReconcileSummary(
        reconciled=1,
        failed=0,
        skipped=0,
    )
    assert len(store.rows) == 1
    assert JsonlFileReceiptStore(path).list_pending() == ()


def test_concurrent_record_cross_store_with_same_dedup_key_writes_once() -> None:
    store = FakeAuditStore()
    coordinator = AuditCoordinator(store, InMemoryReceiptStore())
    record = make_record()
    thread_count = 8
    barrier = threading.Barrier(thread_count)
    results: list[bool] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(
                coordinator.record_cross_store(
                    record,
                    dedup_key="dedup-concurrent",
                )
            )
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=worker) for _ in range(thread_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert results == [True] * thread_count
    assert store.records == [record]
    assert coordinator.write_failure_count == 0


def test_reconcile_mark_failure_isolated_and_continues_remaining_receipts() -> (
    None
):
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore()
    receipts = SelectiveMarkFailureReceiptStore({"dedup-bad"})
    record_bad = make_record(event_id="evt-bad")
    record_good = make_record(event_id="evt-good")
    assert receipts.save_receipt(
        AuditReceipt(
            dedup_key="dedup-bad",
            record=record_bad,
            created_at="2026-12-31T00:00:00Z",
        )
    )
    assert receipts.save_receipt(
        AuditReceipt(
            dedup_key="dedup-good",
            record=record_good,
            created_at="2026-12-31T00:00:00Z",
        )
    )
    coordinator = AuditCoordinator(store, receipts)

    summary = coordinator.reconcile_receipts()

    assert summary == AuditReconcileSummary(
        reconciled=1,
        failed=1,
        skipped=0,
    )
    assert store.records == [record_bad, record_good]
    assert [receipt.dedup_key for receipt in receipts.list_pending()] == [
        "dedup-bad"
    ]
    assert receipts.mark_attempts == ["dedup-bad", "dedup-good"]
    assert coordinator.write_failure_count == 1

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "login"
    assert event.fields["stage"] == "mark_reconciled"
    serialized = event.to_json()
    assert "sk-test-secret" not in serialized
    assert "synthetic mark failure" not in serialized
    assert "/home/alice" not in serialized


def test_reconcile_list_pending_failure_is_safe_and_counted() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    store = FakeAuditStore()
    receipts = FailingListReceiptStore()
    coordinator = AuditCoordinator(store, receipts)

    summary = coordinator.reconcile_receipts()

    assert summary == AuditReconcileSummary(
        reconciled=0,
        failed=1,
        skipped=0,
    )
    assert store.records == []
    assert coordinator.write_failure_count == 1
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.reason == "audit_write_failed"
    assert event.fields["stage"] == "list_pending"
    serialized = event.to_json()
    assert "sk-test-secret" not in serialized
    assert "synthetic list failure" not in serialized
    assert "/home/alice" not in serialized
