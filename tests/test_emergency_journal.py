"""Emergency journal, purge and local outbox tests (Issue #37)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from pda_persistence.emergency import (
    CorruptionDetected,
    EmergencyCipher,
    EmergencyJournal,
    EmergencyOutboxRepository,
    EmergencyStore,
    EphemeralJournalForbidden,
    FenceToken,
    JournalValidationError,
    SnapshotEntity,
    SnapshotProjector,
    StaleEpochError,
    VersionConflictError,
)
from pda_persistence.outbox import OutboxEvent, OutboxPoller

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def make_cipher(tmp_path: Path) -> EmergencyCipher:
    return EmergencyCipher.open(
        tmp_path / "emergency-keys.json",
        1,
        create_if_missing=True,
    )


def make_store(
    tmp_path: Path,
    cipher: EmergencyCipher | None = None,
) -> EmergencyStore:
    return EmergencyStore(
        tmp_path / "emergency.sqlite",
        cipher or make_cipher(tmp_path),
        writer_id="writer-1",
        min_free_bytes=0,
    )


def test_append_writes_journal_entity_version_outbox_and_sequence(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        assert fence == FenceToken(owner_epoch=1, writer_id="writer-1")
        owner_id = uuid4()
        trace_id = uuid4()
        journal = EmergencyJournal(store, owner_id=owner_id)
        entity_id = str(uuid4())
        entry = journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="persona",
            entity_id=entity_id,
            payload={"tone": "kind"},
            expected_version=0,
            trace_id=trace_id,
            now=NOW,
        )
        assert entry.sequence == 1
        assert entry.operation_id == "op-1"
        assert entry.owner_id == str(owner_id)
        assert entry.owner_epoch == 1
        assert entry.expected_version == 0
        assert entry.new_version == 1
        assert entry.tombstone is False
        assert entry.payload == {"tone": "kind"}
        assert entry.key_version == 1
        assert entry.trace_id == str(trace_id)
        assert entry.created_at == NOW

        meta = store.read_meta()
        assert meta["journal_sequence"] == 1
        assert meta["mode"] == "emergency"
        assert meta["owner_epoch"] == 1
        assert meta["writer_id"] == "writer-1"

        entries = journal.entries_after()
        assert len(entries) == 1
        assert entries[0].payload == {"tone": "kind"}
        assert entries[0].sequence == 1

        with store.read_connection() as conn:
            version_row = conn.execute(
                "SELECT version, tombstone, last_sequence FROM entity_versions "
                "WHERE entity_type = 'persona' AND entity_id = ?",
                (entity_id,),
            ).fetchone()
            outbox_row = conn.execute(
                "SELECT topic, retry_state FROM emergency_outbox"
            ).fetchone()
        assert version_row == (1, 0, 1)
        assert outbox_row == ("emergency.journal.upsert", "pending")
    finally:
        store.close()


def test_ephemeral_append_is_rejected_before_touching_the_database(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        journal = EmergencyJournal(store, owner_id=uuid4())
        with pytest.raises(EphemeralJournalForbidden):
            journal.append(
                fence=FenceToken(owner_epoch=0, writer_id="nobody"),
                operation_id="op-eph",
                entity_type="conversation",
                entity_id=str(uuid4()),
                expires_at=NOW + timedelta(minutes=5),
                ephemeral=True,
            )
        assert store.read_meta()["journal_sequence"] == 0
        assert journal.entries_after() == []
    finally:
        store.close()


def test_stale_fence_and_version_conflict_do_not_write(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        entity_id = str(uuid4())
        journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="memory",
            entity_id=entity_id,
            payload={"summary": "tea"},
        )
        with pytest.raises(VersionConflictError):
            journal.append(
                fence=fence,
                operation_id="op-2",
                entity_type="memory",
                entity_id=entity_id,
                payload={"summary": "coffee"},
                expected_version=0,
            )
        assert store.read_meta()["journal_sequence"] == 1
        assert len(journal.entries_after()) == 1

        new_fence = store.claim_epoch("writer-2")
        assert new_fence.owner_epoch == 2
        with pytest.raises(StaleEpochError):
            journal.append(
                fence=fence,
                operation_id="op-3",
                entity_type="memory",
                entity_id=str(uuid4()),
                payload={"summary": "stale"},
            )
        assert store.read_meta()["journal_sequence"] == 1
        assert len(journal.entries_after()) == 1
    finally:
        store.close()


def test_expiry_is_required_for_conversation_and_message(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        for entity_type in ("conversation", "message"):
            with pytest.raises(JournalValidationError):
                journal.append(
                    fence=fence,
                    operation_id=f"op-{entity_type}",
                    entity_type=entity_type,
                    entity_id=str(uuid4()),
                    payload={"text": "hi"},
                )
        with pytest.raises(JournalValidationError):
            journal.append(
                fence=fence,
                operation_id="op-bad-tombstone",
                entity_type="conversation",
                entity_id=str(uuid4()),
                action="upsert",
                tombstone=True,
                expires_at=NOW + timedelta(minutes=5),
            )
        tombstone = journal.append(
            fence=fence,
            operation_id="op-delete",
            entity_type="conversation",
            entity_id=str(uuid4()),
            action="delete",
            tombstone=True,
            expected_version=0,
        )
        assert tombstone.tombstone is True
        assert tombstone.new_version == 1
        assert tombstone.expires_at is None

        expiring = journal.append(
            fence=fence,
            operation_id="op-message",
            entity_type="message",
            entity_id=str(uuid4()),
            payload={"text": "hi"},
            expires_at=NOW + timedelta(minutes=5),
        )
        assert expiring.expires_at == NOW + timedelta(minutes=5)
        non_expiring = journal.append(
            fence=fence,
            operation_id="op-memory",
            entity_type="memory",
            entity_id=str(uuid4()),
            payload={"summary": "tea"},
        )
        assert non_expiring.expires_at is None
    finally:
        store.close()


def test_duplicate_operation_id_is_idempotent(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        entity_id = str(uuid4())
        first = journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="memory",
            entity_id=entity_id,
            payload={"summary": "tea"},
        )
        replay = journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="memory",
            entity_id=entity_id,
            payload={"summary": "different"},
        )
        assert replay.sequence == first.sequence
        assert replay.payload == {"summary": "tea"}
        assert store.read_meta()["journal_sequence"] == 1
        with pytest.raises(JournalValidationError):
            journal.append(
                fence=fence,
                operation_id="op-1",
                entity_type="memory",
                entity_id=str(uuid4()),
                payload={},
            )
        assert store.read_meta()["journal_sequence"] == 1
    finally:
        store.close()


def test_tombstone_updates_snapshot_and_blocks_resurrection(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        projector = SnapshotProjector(store)
        entity_id = str(uuid4())
        journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="device",
            entity_id=entity_id,
            payload={"name": "laptop"},
        )
        projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="device",
                    entity_id=entity_id,
                    payload={"name": "laptop"},
                    entity_version=1,
                )
            ],
            now=NOW,
        )
        deleted = journal.append(
            fence=fence,
            operation_id="op-2",
            entity_type="device",
            entity_id=entity_id,
            action="delete",
            tombstone=True,
            expected_version=1,
            now=NOW + timedelta(seconds=1),
        )
        assert deleted.new_version == 2
        assert deleted.tombstone is True

        records = projector.load_snapshot()
        assert len(records) == 1
        assert records[0].tombstone is True
        assert records[0].payload is None
        assert records[0].entity_version == 2

        with pytest.raises(VersionConflictError):
            journal.append(
                fence=fence,
                operation_id="op-3",
                entity_type="device",
                entity_id=entity_id,
                payload={"name": "resurrected"},
                expected_version=2,
            )
    finally:
        store.close()


def test_purge_expired_removes_payload_and_appends_non_expiring_tombstones(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        conversation_id = str(uuid4())
        message_id = str(uuid4())
        memory_id = str(uuid4())
        journal.append(
            fence=fence,
            operation_id="op-conversation",
            entity_type="conversation",
            entity_id=conversation_id,
            payload={"title": "temporary secret"},
            expires_at=NOW + timedelta(minutes=1),
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-message",
            entity_type="message",
            entity_id=message_id,
            payload={"text": "keep"},
            expires_at=NOW + timedelta(hours=2),
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-memory",
            entity_type="memory",
            entity_id=memory_id,
            payload={"summary": "keep forever"},
            now=NOW,
        )
        result = journal.purge_expired(NOW + timedelta(hours=1), fence)
        assert result.purged_entries == 1
        assert result.tombstones_appended == 1

        entries = journal.entries_after()
        by_op = {entry.operation_id: entry for entry in entries}
        purged = by_op["op-conversation"]
        assert purged.payload is not None
        assert purged.payload.get("expired") is True
        assert "temporary secret" not in str(purged.payload)
        assert by_op["op-message"].payload == {"text": "keep"}
        assert by_op["op-memory"].payload == {"summary": "keep forever"}
        tombstone_op = "purge-tombstone:op-conversation"
        tombstone = by_op[tombstone_op]
        assert tombstone.entity_type == "conversation"
        assert tombstone.action == "delete"
        assert tombstone.tombstone is True
        assert tombstone.expires_at is None
        assert tombstone.new_version == 2
        assert tombstone.payload is not None
        assert tombstone.payload["tombstone"] is True
        assert tombstone.payload["reason"] == "expired"

        with store.read_connection() as conn:
            row = conn.execute(
                "SELECT version, tombstone FROM entity_versions "
                "WHERE entity_type = 'conversation' AND entity_id = ?",
                (conversation_id,),
            ).fetchone()
        assert row == (2, 1)
        assert store.read_meta()["journal_sequence"] == 4

        again = journal.purge_expired(NOW + timedelta(hours=1), fence)
        assert again.purged_entries == 0
        assert again.tombstones_appended == 0
    finally:
        store.close()


def test_journal_tampering_is_detected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        journal = EmergencyJournal(store, owner_id=uuid4())
        journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="memory",
            entity_id=str(uuid4()),
            payload={"summary": "tea"},
        )
        with store.write_transaction() as conn:
            conn.execute(
                "UPDATE journal_entries SET payload_sha256 = ? WHERE sequence = 1",
                ("0" * 64,),
            )
        with pytest.raises(CorruptionDetected):
            journal.entries_after()

        with store.write_transaction() as conn:
            row = conn.execute(
                "SELECT encrypted_payload FROM journal_entries WHERE sequence = 1"
            ).fetchone()
            assert row is not None
            payload = bytearray(bytes(row[0]))
            payload[-1] ^= 0xFF
            conn.execute(
                "UPDATE journal_entries SET encrypted_payload = ? WHERE sequence = 1",
                (bytes(payload),),
            )
        with pytest.raises(CorruptionDetected):
            journal.entries_after()
    finally:
        store.close()


def test_outbox_repository_and_poller_wildcard_dispatch(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        fence = store.claim_epoch("writer-1")
        owner_id = uuid4()
        journal = EmergencyJournal(store, owner_id=owner_id)
        journal.append(
            fence=fence,
            operation_id="op-1",
            entity_type="memory",
            entity_id=str(uuid4()),
            payload={"summary": "tea"},
            now=NOW,
        )
        repo = EmergencyOutboxRepository(store)

        async def run() -> None:
            events = await repo.poll_unpublished(owner_id)
            assert len(events) == 1
            event = events[0]
            assert event.topic == "emergency.journal.upsert"
            assert event.entity_type == "memory"
            assert event.schema_version == 1
            assert event.payload["operation_id"] == "op-1"
            assert event.payload["new_version"] == 1
            assert event.payload["tombstone"] is False

            await repo.mark_retry(event.event_id, NOW)
            retried = await repo.poll_unpublished(owner_id)
            assert [item.event_id for item in retried] == [event.event_id]

            delivered: list[OutboxEvent] = []

            async def handler(item: OutboxEvent) -> None:
                delivered.append(item)

            poller = OutboxPoller(repo, owner_id, {"*": handler})
            assert await poller.tick() == 1
            assert [item.event_id for item in delivered] == [event.event_id]
            assert await repo.poll_unpublished(owner_id) == []
            assert await poller.tick() == 0

            journal.append(
                fence=fence,
                operation_id="op-2",
                entity_type="memory",
                entity_id=str(uuid4()),
                payload={"summary": "coffee"},
                now=NOW + timedelta(seconds=1),
            )
            exact: list[OutboxEvent] = []

            async def exact_handler(item: OutboxEvent) -> None:
                exact.append(item)

            exact_poller = OutboxPoller(
                repo,
                owner_id,
                {
                    "emergency.journal.upsert": exact_handler,
                    "*": handler,
                },
            )
            assert await exact_poller.tick() == 1
            assert len(exact) == 1
            assert exact[0].payload["operation_id"] == "op-2"
            assert len(delivered) == 1

        asyncio.run(run())
    finally:
        store.close()
