"""Emergency snapshot projection tests (Issue #37)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from pda_persistence.emergency import (
    ALLOWED_SNAPSHOT_ENTITIES,
    EXCLUDED_SNAPSHOT_ENTITIES,
    FORBIDDEN_PAYLOAD_KEYS,
    CorruptionDetected,
    EmergencyCipher,
    EmergencyStore,
    KeyMismatchError,
    SnapshotBudgetExceeded,
    SnapshotEntity,
    SnapshotExcludedError,
    SnapshotProjector,
    SnapshotValidationError,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


class RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        del details
        self.events.append((event, reason))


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


def test_snapshot_entity_allow_and_exclude_sets() -> None:
    assert "persona" in ALLOWED_SNAPSHOT_ENTITIES
    assert "memory" in ALLOWED_SNAPSHOT_ENTITIES
    assert "secret_ref" in ALLOWED_SNAPSHOT_ENTITIES
    assert "provider" in ALLOWED_SNAPSHOT_ENTITIES
    assert "tombstone" in ALLOWED_SNAPSHOT_ENTITIES
    assert ALLOWED_SNAPSHOT_ENTITIES.isdisjoint(EXCLUDED_SNAPSHOT_ENTITIES)
    for excluded in (
        "message",
        "message_part",
        "conversation_history",
        "attachment",
        "widget",
        "knowledge_document",
        "knowledge_chunk",
        "embedding",
        "search_vector",
        "emotion_event",
        "usage_ledger",
        "gateway_request",
        "provider_audit",
        "tool_call",
        "tool_audit",
        "worker_heartbeat",
        "delivery_log",
        "audit_log",
        "context_capture",
        "realtime_event",
        "mail_body",
        "job_attempt_output",
    ):
        assert excluded in EXCLUDED_SNAPSHOT_ENTITIES
    assert FORBIDDEN_PAYLOAD_KEYS == frozenset(
        {
            "embedding",
            "search_vector",
            "raw_secret",
            "secret_value",
            "api_key",
            "access_token",
            "refresh_token",
            "password",
            "client_secret",
            "private_key",
            "token",
        }
    )


def test_mark_dirty_tracks_allowed_and_skips_excluded_outbox_events(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        persona_id = str(uuid4())
        projector.mark_dirty("persona", persona_id, now=NOW)
        assert projector.dirty_entities() == [("persona", persona_id)]

        skipped = SimpleNamespace(entity_type="message", entity_id=uuid4())
        assert projector.mark_from_outbox_event(skipped) is False
        assert projector.dirty_entities() == [("persona", persona_id)]

        allowed = SimpleNamespace(entity_type="memory", entity_id=uuid4())
        assert projector.mark_from_outbox_event(allowed) is True
        assert ("memory", str(allowed.entity_id)) in projector.dirty_entities()

        with pytest.raises(SnapshotExcludedError):
            projector.mark_dirty("message", str(uuid4()))
        with pytest.raises(SnapshotExcludedError):
            projector.mark_dirty("unknown_entity", str(uuid4()))

        assert projector.clear_dirty() == 2
        assert projector.dirty_entities() == []
    finally:
        store.close()


def test_rebuild_encrypts_versioned_snapshot_and_loads_records(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        persona_id = str(uuid4())
        memory_id = str(uuid4())
        device_id = str(uuid4())
        summary = projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="persona",
                    entity_id=persona_id,
                    payload={"name": "Assistant", "tone": "kind"},
                ),
                SnapshotEntity(
                    entity_type="memory",
                    entity_id=memory_id,
                    payload={"summary": "likes tea"},
                    scope_kind="character",
                    character_id="char-1",
                    entity_version=3,
                ),
                SnapshotEntity(
                    entity_type="device",
                    entity_id=device_id,
                    payload={},
                    entity_version=2,
                    tombstone=True,
                ),
            ],
            now=NOW,
        )
        assert summary.snapshot_version == 1
        assert summary.record_count == 3
        assert len(summary.sha256) == 64
        assert summary.total_encrypted_bytes > 0
        assert summary.snapshot_at == NOW

        meta = store.read_meta()
        assert meta["last_snapshot_version"] == 1
        assert meta["last_snapshot_sha256"] == summary.sha256
        assert meta["last_snapshot_at"] is not None
        assert projector.dirty_entities() == []

        records = {
            (record.entity_type, record.entity_id): record
            for record in projector.load_snapshot()
        }
        assert set(records) == {
            ("persona", persona_id),
            ("memory", memory_id),
            ("device", device_id),
        }
        persona = records[("persona", persona_id)]
        assert persona.payload == {"name": "Assistant", "tone": "kind"}
        assert persona.scope_kind == "owner_shared"
        assert persona.character_id is None
        assert persona.snapshot_version == 1
        memory = records[("memory", memory_id)]
        assert memory.payload == {"summary": "likes tea"}
        assert memory.scope_kind == "character"
        assert memory.character_id == "char-1"
        assert memory.entity_version == 3
        tombstone = records[("device", device_id)]
        assert tombstone.tombstone is True
        assert tombstone.payload is None
        assert tombstone.payload_sha256 is None
        assert tombstone.entity_version == 2

        second = projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="settings",
                    entity_id="settings-1",
                    payload={"timezone": "Asia/Seoul"},
                )
            ],
            now=NOW,
        )
        assert second.snapshot_version == 2
        assert second.sha256 != summary.sha256
        loaded = projector.load_snapshot()
        assert [(record.entity_type, record.entity_id) for record in loaded] == [
            ("settings", "settings-1")
        ]
    finally:
        store.close()


def test_rebuild_validates_entity_scope_and_payload(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        with pytest.raises(SnapshotExcludedError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="message",
                        entity_id="m-1",
                        payload={"text": "hello"},
                    )
                ]
            )
        with pytest.raises(SnapshotValidationError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="memory",
                        entity_id="mem-1",
                        payload={},
                        scope_kind="character",
                    )
                ]
            )
        with pytest.raises(SnapshotValidationError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="memory",
                        entity_id="mem-1",
                        payload={},
                        scope_kind="owner_shared",
                        character_id="char-1",
                    )
                ]
            )
        with pytest.raises(SnapshotExcludedError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="provider",
                        entity_id="provider-1",
                        payload={"raw_secret": "nope"},
                    )
                ]
            )
        with pytest.raises(SnapshotExcludedError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="provider",
                        entity_id="provider-1",
                        payload={"nested": {"embedding": [0.1, 0.2]}},
                    )
                ]
            )
        with pytest.raises(SnapshotValidationError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="persona",
                        entity_id="same",
                        payload={},
                    ),
                    SnapshotEntity(
                        entity_type="persona",
                        entity_id="same",
                        payload={},
                    ),
                ]
            )
        with pytest.raises(SnapshotValidationError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="persona",
                        entity_id="p-1",
                        payload={},
                        entity_version=0,
                    )
                ]
            )
        assert store.read_meta()["last_snapshot_version"] == 0
    finally:
        store.close()


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "access_token",
        "refresh_token",
        "password",
        "client_secret",
        "private_key",
        "token",
    ],
)
def test_provider_secret_payload_keys_are_rejected(tmp_path: Path, key: str) -> None:
    store = make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        with pytest.raises(SnapshotExcludedError):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="provider",
                        entity_id="provider-1",
                        payload={key: "super-secret"},
                    )
                ]
            )
        assert store.read_meta()["last_snapshot_version"] == 0
    finally:
        store.close()


def test_provider_secret_reference_payload_keys_are_allowed(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        summary = projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="provider",
                    entity_id="provider-1",
                    payload={
                        "api_key_ref": "secret://provider/api-key",
                        "token_hash": "abc123",
                        "secret_id": "secret-1",
                        "token_count": 3,
                    },
                )
            ],
            now=NOW,
        )
        assert summary.record_count == 1
    finally:
        store.close()


def test_rebuild_budget_fails_and_notifies_without_truncation(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        notifier = RecordingNotifier()
        projector = SnapshotProjector(
            store,
            max_records=1,
            notifier=notifier,
        )
        with pytest.raises(SnapshotBudgetExceeded):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="persona",
                        entity_id="p-1",
                        payload={},
                    ),
                    SnapshotEntity(
                        entity_type="persona",
                        entity_id="p-2",
                        payload={},
                    ),
                ]
            )
        assert notifier.events == [("snapshot_rejected", "snapshot_budget_exceeded")]
        assert store.read_meta()["last_snapshot_version"] == 0

        payload_projector = SnapshotProjector(
            store,
            max_payload_bytes=8,
            notifier=notifier,
        )
        with pytest.raises(SnapshotBudgetExceeded):
            payload_projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="settings",
                        entity_id="s-1",
                        payload={"timezone": "Asia/Seoul"},
                    )
                ]
            )
        assert store.read_meta()["last_snapshot_version"] == 0

        byte_projector = SnapshotProjector(
            store,
            max_total_bytes=1,
            notifier=notifier,
        )
        with pytest.raises(SnapshotBudgetExceeded):
            byte_projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type="settings",
                        entity_id="s-1",
                        payload={"timezone": "Asia/Seoul"},
                    )
                ]
            )
        assert store.read_meta()["last_snapshot_version"] == 0
        assert len(notifier.events) == 3

        ok_projector = SnapshotProjector(store)
        summary = ok_projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="settings",
                    entity_id="s-1",
                    payload={"timezone": "Asia/Seoul"},
                )
            ]
        )
        assert summary.snapshot_version == 1
    finally:
        store.close()


def test_snapshot_tampering_and_key_mismatch_are_detected(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        projector = SnapshotProjector(store)
        projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="persona",
                    entity_id="p-1",
                    payload={"tone": "kind"},
                )
            ],
            now=NOW,
        )
        with store.write_transaction() as conn:
            conn.execute(
                "UPDATE snapshot_records SET payload_sha256 = ? "
                "WHERE entity_type = 'persona'",
                ("0" * 64,),
            )
        with pytest.raises(CorruptionDetected):
            projector.load_snapshot()

        with store.write_transaction() as conn:
            row = conn.execute(
                "SELECT payload FROM snapshot_records WHERE entity_type = 'persona'"
            ).fetchone()
            assert row is not None
            payload = bytearray(bytes(row[0]))
            payload[0] ^= 0xFF
            conn.execute(
                "UPDATE snapshot_records SET payload = ? WHERE entity_type = 'persona'",
                (bytes(payload),),
            )
        with pytest.raises(CorruptionDetected):
            projector.load_snapshot()

        other_key = tmp_path / "other-keys.json"
        other_cipher = EmergencyCipher.open(other_key, 1, create_if_missing=True)
        with pytest.raises(KeyMismatchError):
            SnapshotProjector(store, other_cipher)
    finally:
        store.close()


def test_projector_requires_matching_cipher_and_valid_limits(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        with pytest.raises(ValueError):
            SnapshotProjector(store, max_records=0)
        with pytest.raises(ValueError):
            SnapshotProjector(store, max_payload_bytes=0)
        with pytest.raises(ValueError):
            SnapshotProjector(store, max_total_bytes=0)
        with pytest.raises(ValueError):
            SnapshotProjector(store, owner_id="")
    finally:
        store.close()
