"""Character and memory boundary tests for emergency operation and restore (Issue #55)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from pda_persistence.auth_restore import AuthBackupManifest
from pda_persistence.emergency import (
    AUTH_BACKUP_SCHEMA_VERSION,
    TRANSIENT_MEDIA_ENTITIES,
    AssetEntry,
    BackupManifest,
    BackupService,
    CharacterBindingProjection,
    CharacterBoundaryVerifier,
    CharacterDegradationDecision,
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyJournal,
    EmergencyStore,
    EphemeralJournalForbidden,
    FreshnessSnapshot,
    JournalEntry,
    JournalReplayer,
    MemoryScopeRecord,
    ReceiptState,
    ReplayVerification,
    RestoreReport,
    RestoreVerifier,
    SnapshotEntity,
    SnapshotExcludedError,
    SnapshotProjector,
    SnapshotRecord,
    TombstoneApplyResult,
    TombstoneRecord,
    evaluate_character_degradation,
    expected_config_version,
    split_transient_entries,
    validate_package_boundary,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
CFG_VERSION = "emergency-schema:1:secrets:3"


# ---------------------------------------------------------------------------
# 1. Pure boundary validation: packages and personal backups
# ---------------------------------------------------------------------------


def _clean_personal_payload() -> dict[str, Any]:
    return {
        "characters": [
            {
                "character_id": "char-1",
                "bundle_version": 2,
                "active_epoch": 4,
                "live2d_asset_ref": "live2d-main",
                "personality_version": "1",
                "voice_binding_ref": "voice-main",
                "secret_ref": "secret://provider/main",
                "config_version": CFG_VERSION,
                "active": True,
            }
        ],
        "active_character_id": "char-1",
        "active_epoch": 4,
        "config_version": CFG_VERSION,
        "memories": [
            {
                "memory_id": "memory-1",
                "scope_kind": "character",
                "character_id": "char-1",
                "provenance_character_id": "char-1",
                "tombstoned": False,
            },
            {
                "memory_id": "memory-2",
                "scope_kind": "owner_shared",
                "character_id": None,
                "provenance_character_id": None,
                "tombstoned": False,
            },
        ],
    }


def test_validate_package_boundary_accepts_clean_personal_backup() -> None:
    report = validate_package_boundary(
        "personal_backup",
        _clean_personal_payload(),
        expected_cfg_version=CFG_VERSION,
        asset_ids=frozenset({"live2d-main", "voice-main"}),
    )
    assert report.ok is True
    assert report.violations == ()
    assert report.checked_bindings == 1
    assert report.checked_memories == 2
    assert report.package_kind == "personal_backup"


def test_validate_package_boundary_accepts_dataclass_projections() -> None:
    payload: dict[str, Any] = {
        "characters": [
            CharacterBindingProjection(
                character_id="char-1",
                bundle_version=2,
                active_epoch=4,
                live2d_asset_ref="live2d-main",
                personality_version="1",
                voice_binding_ref="voice-main",
                secret_ref="secret://provider/main",
                config_version=CFG_VERSION,
            )
        ],
        "active_character_id": "char-1",
        "active_epoch": 4,
        "config_version": CFG_VERSION,
        "memories": [
            MemoryScopeRecord(
                memory_id="memory-1",
                scope_kind="character",
                character_id="char-1",
                provenance_character_id="char-1",
            )
        ],
    }
    report = validate_package_boundary(
        "personal_backup", payload, expected_cfg_version=CFG_VERSION
    )
    assert report.ok is True
    assert report.violations == ()


def _second_character(
    character_id: str = "char-2", *, active: bool = True
) -> dict[str, Any]:
    return {
        "character_id": character_id,
        "bundle_version": 1,
        "active_epoch": 4,
        "live2d_asset_ref": "live2d-main",
        "personality_version": "1",
        "voice_binding_ref": "voice-main",
        "secret_ref": "secret://provider/main",
        "config_version": CFG_VERSION,
        "active": active,
    }


def _missing_voice(payload: dict[str, Any]) -> dict[str, Any]:
    del payload["characters"][0]["voice_binding_ref"]
    return {}


def _binding_owner_mismatch(payload: dict[str, Any]) -> dict[str, Any]:
    payload["characters"][0]["live2d"] = {
        "character_id": "char-2",
        "asset_ref": "live2d-main",
    }
    return {}


def _raw_secret(payload: dict[str, Any]) -> dict[str, Any]:
    payload["characters"][0]["secret_ref"] = "sk-live-raw-secret"
    return {}


def _multiple_active(payload: dict[str, Any]) -> dict[str, Any]:
    payload["characters"].append(_second_character())
    return {}


def _epoch_mismatch(payload: dict[str, Any]) -> dict[str, Any]:
    payload["active_epoch"] = 5
    return {}


def _zero_active_with_bindings(payload: dict[str, Any]) -> dict[str, Any]:
    payload.pop("active_character_id")
    payload["characters"][0]["active"] = False
    return {}


def _memory_character_id_missing(payload: dict[str, Any]) -> dict[str, Any]:
    payload["memories"].append(
        {"memory_id": "memory-3", "scope_kind": "character", "character_id": None}
    )
    return {}


def _memory_scope_inconsistent(payload: dict[str, Any]) -> dict[str, Any]:
    payload["memories"].append(
        {
            "memory_id": "memory-3",
            "scope_kind": "owner_shared",
            "character_id": "char-1",
        }
    )
    return {}


def _cross_character_memory_leak(payload: dict[str, Any]) -> dict[str, Any]:
    payload["memories"][0]["provenance_character_id"] = "char-2"
    return {}


def _cross_character_experience_leak(payload: dict[str, Any]) -> dict[str, Any]:
    payload["experiences"] = [
        {
            "experience_id": "experience-1",
            "character_id": "char-1",
            "provenance_character_id": "char-2",
        }
    ]
    return {}


def _shared_character_state_forbidden(payload: dict[str, Any]) -> dict[str, Any]:
    payload["emotions"] = [
        {"emotion_id": "emotion-1", "scope_kind": "owner_shared", "character_id": None}
    ]
    return {}


def _memory_resurrection(payload: dict[str, Any]) -> dict[str, Any]:
    payload["memories"][0]["tombstoned"] = True
    payload["memories"][0]["summary"] = "resurrected"
    return {}


def _character_memory_of_deleted_character(payload: dict[str, Any]) -> dict[str, Any]:
    payload["deleted_character_ids"] = ["char-2"]
    payload["memories"].append(
        {
            "memory_id": "memory-3",
            "scope_kind": "character",
            "character_id": "char-2",
            "provenance_character_id": "char-2",
        }
    )
    return {}


def _config_version_mismatch(payload: dict[str, Any]) -> dict[str, Any]:
    payload["config_version"] = "emergency-schema:1:secrets:99"
    payload["characters"][0]["config_version"] = "emergency-schema:1:secrets:99"
    return {}


def _config_version_missing(payload: dict[str, Any]) -> dict[str, Any]:
    payload["config_version"] = ""
    payload["characters"][0]["config_version"] = ""
    return {}


def _config_version_non_string(payload: dict[str, Any]) -> dict[str, Any]:
    payload["config_version"] = 123
    payload["characters"][0]["config_version"] = 123
    return {}


def _transient_media(payload: dict[str, Any]) -> dict[str, Any]:
    payload["transient_media"] = ["audio_chunk"]
    return {}


def _live2d_asset_missing(payload: dict[str, Any]) -> dict[str, Any]:
    del payload
    return {"asset_ids": frozenset({"voice-main"})}


def _voice_asset_missing(payload: dict[str, Any]) -> dict[str, Any]:
    del payload
    return {"asset_ids": frozenset({"live2d-main"})}


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (_missing_voice, "binding_incomplete"),
        (_binding_owner_mismatch, "binding_owner_mismatch"),
        (_raw_secret, "raw_secret_in_binding"),
        (_multiple_active, "multiple_active_characters"),
        (_epoch_mismatch, "active_epoch_mismatch"),
        (_zero_active_with_bindings, "active_epoch_mismatch"),
        (_memory_character_id_missing, "memory_character_id_missing"),
        (_memory_scope_inconsistent, "memory_scope_inconsistent"),
        (_cross_character_memory_leak, "cross_character_memory_leak"),
        (_cross_character_experience_leak, "cross_character_experience_leak"),
        (_shared_character_state_forbidden, "shared_character_state_forbidden"),
        (_memory_resurrection, "memory_resurrection"),
        (
            _character_memory_of_deleted_character,
            "character_memory_of_deleted_character",
        ),
        (_config_version_mismatch, "config_version_mismatch"),
        (_config_version_missing, "config_version_missing"),
        (_config_version_non_string, "config_version_missing"),
        (_transient_media, "transient_media_in_snapshot"),
        (_live2d_asset_missing, "live2d_asset_missing"),
        (_voice_asset_missing, "voice_asset_missing"),
    ],
)
def test_validate_package_boundary_reports_personal_backup_violations(
    mutate: Any, expected: str
) -> None:
    payload = _clean_personal_payload()
    options: dict[str, Any] = mutate(payload)
    report = validate_package_boundary(
        "personal_backup",
        payload,
        expected_cfg_version=CFG_VERSION,
        asset_ids=options.get("asset_ids"),
    )
    assert report.ok is False
    assert expected in report.violations


def test_validate_package_boundary_blocks_tombstoned_memory_revival() -> None:
    payload = _clean_personal_payload()
    payload["tombstones"] = [{"entity_type": "memory", "entity_id": "memory-1"}]
    report = validate_package_boundary(
        "personal_backup", payload, expected_cfg_version=CFG_VERSION
    )
    assert report.ok is False
    assert "memory_resurrection" in report.violations


def test_validate_package_boundary_allows_zero_active_without_character_data() -> None:
    report = validate_package_boundary(
        "personal_backup",
        {"config_version": CFG_VERSION},
        expected_cfg_version=CFG_VERSION,
    )
    assert report.ok is True
    assert report.violations == ()


def test_validate_package_boundary_allows_omitted_config_version() -> None:
    payload = _clean_personal_payload()
    payload.pop("config_version")
    payload["characters"][0].pop("config_version")
    report = validate_package_boundary(
        "personal_backup", payload, expected_cfg_version=CFG_VERSION
    )
    assert report.ok is True
    assert report.violations == ()


@pytest.mark.parametrize("entity_type", sorted(TRANSIENT_MEDIA_ENTITIES))
def test_validate_package_boundary_rejects_each_transient_media_key(
    entity_type: str,
) -> None:
    payload = _clean_personal_payload()
    payload[entity_type] = [{"id": "cue-1"}]
    report = validate_package_boundary(
        "personal_backup", payload, expected_cfg_version=CFG_VERSION
    )
    assert report.ok is False
    assert "transient_media_in_snapshot" in report.violations


def test_validate_package_boundary_accepts_clean_default_settings_package() -> None:
    report = validate_package_boundary(
        "default_settings_package",
        {
            "settings": {"timezone": "UTC"},
            "assets": ["live2d-main"],
            "memories": [],
            "experiences": [],
            "credentials": [],
        },
    )
    assert report.ok is True
    assert report.violations == ()
    assert report.checked_bindings == 0
    assert report.checked_memories == 0
    assert report.package_kind == "default_settings_package"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"memories": [{"memory_id": "m-1"}]}, "default_package_contains_memory"),
        (
            {"experiences": [{"experience_id": "e-1"}]},
            "default_package_contains_experience",
        ),
        ({"emotions": [{"emotion_id": "em-1"}]}, "default_package_contains_experience"),
        ({"relationships": [{"id": "r-1"}]}, "default_package_contains_experience"),
        ({"conversations": [{"id": "c-1"}]}, "default_package_contains_experience"),
        ({"character_bundle": {"id": "cb-1"}}, "default_package_contains_experience"),
        (
            {"characters": [{"character_id": "char-1"}]},
            "default_package_contains_experience",
        ),
        ({"credentials": {"api_key": "raw"}}, "default_package_contains_credentials"),
        ({"settings": {"password": "raw"}}, "default_package_contains_credentials"),
    ],
)
def test_validate_package_boundary_rejects_default_package_personal_data(
    payload: Mapping[str, Any], expected: str
) -> None:
    report = validate_package_boundary("default_settings_package", payload)
    assert report.ok is False
    assert expected in report.violations


def test_expected_config_version_uses_schema_and_secret_generation() -> None:
    manifest = BackupManifest(
        backup_id="bkp-20270102-abcdef12",
        emergency_schema_version=1,
        secret_generation=3,
    )
    assert expected_config_version(manifest) == CFG_VERSION


# ---------------------------------------------------------------------------
# 2. Character degradation decisions
# ---------------------------------------------------------------------------


def _active_binding() -> CharacterBindingProjection:
    return CharacterBindingProjection(
        character_id="char-1",
        bundle_version=2,
        active_epoch=4,
        live2d_asset_ref="live2d-main",
        personality_version="1",
        voice_binding_ref="voice-main",
        secret_ref="secret://provider/main",
        config_version=CFG_VERSION,
    )


_DEFAULT_ACTIVE_BINDING = _active_binding()


def _evaluate(
    *,
    active: CharacterBindingProjection | None = _DEFAULT_ACTIVE_BINDING,
    requested_character_id: str | None = None,
    policy_fresh: bool = True,
    settings_fresh: bool = True,
    ownership_fresh: bool = True,
    available_assets: frozenset[str] | None = frozenset({"live2d-main", "voice-main"}),
    voice_configured: bool = True,
) -> CharacterDegradationDecision:
    return evaluate_character_degradation(
        active=active,
        requested_character_id=requested_character_id,
        policy_fresh=policy_fresh,
        settings_fresh=settings_fresh,
        ownership_fresh=ownership_fresh,
        available_assets=available_assets,
        voice_configured=voice_configured,
    )


def test_evaluate_character_degradation_allows_fresh_configured_character() -> None:
    decision = _evaluate()
    assert decision.action == "allow"
    assert decision.reason == "ok"
    assert decision.active_character_id == "char-1"
    assert decision.allow_silent_character_switch is False
    assert decision.allow_unconfigured_voice is False


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"policy_fresh": False}, "stale_policy"),
        ({"settings_fresh": False}, "stale_settings"),
        ({"ownership_fresh": False}, "stale_ownership"),
        ({"active": None}, "no_active_character"),
        ({"requested_character_id": "char-2"}, "character_switch_blocked"),
    ],
)
def test_evaluate_character_degradation_blocks_stale_or_switch(
    kwargs: dict[str, Any], reason: str
) -> None:
    decision = _evaluate(**kwargs)
    assert decision.action == "block_switch"
    assert decision.reason == reason
    assert decision.allow_silent_character_switch is False
    assert decision.allow_unconfigured_voice is False


def test_evaluate_character_degradation_allows_same_requested_character() -> None:
    decision = _evaluate(requested_character_id="char-1")
    assert decision.action == "allow"
    assert decision.reason == "ok"


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"available_assets": frozenset({"voice-main"})}, "live2d_asset_missing"),
        ({"voice_configured": False}, "voice_unconfigured"),
        ({"available_assets": frozenset({"live2d-main"})}, "voice_unconfigured"),
    ],
)
def test_evaluate_character_degradation_falls_back_to_text(
    kwargs: dict[str, Any], reason: str
) -> None:
    decision = _evaluate(**kwargs)
    assert decision.action == "text_only_fallback"
    assert decision.reason == reason
    assert decision.allow_silent_character_switch is False
    assert decision.allow_unconfigured_voice is False


def test_evaluate_character_degradation_skips_assets_when_inventory_unknown() -> None:
    decision = _evaluate(available_assets=None)
    assert decision.action == "allow"
    assert decision.reason == "ok"


def test_evaluate_character_degradation_text_only_when_binding_refs_empty() -> None:
    empty = CharacterBindingProjection(character_id="char-1")
    decision = _evaluate(active=empty, available_assets=None)
    assert decision.action == "text_only_fallback"
    assert decision.reason == "live2d_asset_missing"


# ---------------------------------------------------------------------------
# 3. Transient media never enters snapshot, journal or replay
# ---------------------------------------------------------------------------


def _make_store(tmp_path: Path) -> EmergencyStore:
    cipher = EmergencyCipher.open(
        tmp_path / "emergency-keys.json", 1, create_if_missing=True
    )
    return EmergencyStore(
        tmp_path / "state" / "emergency.sqlite",
        cipher,
        writer_id="writer-1",
        min_free_bytes=0,
    )


@pytest.mark.parametrize("entity_type", sorted(TRANSIENT_MEDIA_ENTITIES))
def test_snapshot_projector_rejects_transient_media(
    tmp_path: Path, entity_type: str
) -> None:
    store = _make_store(tmp_path)
    try:
        projector = SnapshotProjector(store)
        with pytest.raises(
            SnapshotExcludedError,
            match=f"transient media is excluded from emergency snapshots: {entity_type}",
        ):
            projector.mark_dirty(entity_type, "cue-1", now=NOW)
        with pytest.raises(
            SnapshotExcludedError,
            match="transient media is excluded from emergency snapshots",
        ):
            projector.rebuild(
                [
                    SnapshotEntity(
                        entity_type=entity_type,
                        entity_id="cue-1",
                        payload={"index": 1},
                    )
                ],
                now=NOW,
            )
        assert (
            projector.mark_from_outbox_event(
                SimpleNamespace(entity_type=entity_type, entity_id="cue-1")
            )
            is False
        )
        assert projector.load_snapshot() == []
    finally:
        store.close()


def _emergency_coordinator(store: EmergencyStore) -> EmergencyCoordinator:
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store=store,
        freshness_provider=lambda: FreshnessSnapshot(
            auth_at=NOW,
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        ),
        writer_id="writer-1",
        clock=lambda: NOW,
    )
    coordinator.record_pg_result(False)
    assert coordinator.mode == "emergency"
    return coordinator


def test_journal_append_rejects_all_transient_media_before_write(
    tmp_path: Path,
) -> None:
    store = _make_store(tmp_path)
    try:
        coordinator = _emergency_coordinator(store)
        fence = coordinator.fence
        assert fence is not None
        journal = EmergencyJournal(store)
        for index, entity_type in enumerate(sorted(TRANSIENT_MEDIA_ENTITIES)):
            with pytest.raises(
                EphemeralJournalForbidden,
                match="transient media must never be journaled",
            ):
                journal.append(
                    fence=fence,
                    operation_id=f"op-{index}",
                    entity_type=entity_type,
                    entity_id="cue-1",
                    payload={"index": index},
                    now=NOW,
                )
        assert journal.entries_after(0) == []
        assert store.read_meta()["journal_sequence"] == 0
    finally:
        store.close()


def _journal_entry(
    sequence: int, entity_type: str, *, operation_id: str | None = None
) -> JournalEntry:
    return JournalEntry(
        sequence=sequence,
        operation_id=operation_id or f"op-{sequence}",
        owner_id="owner-1",
        owner_epoch=1,
        entity_type=entity_type,
        entity_id=f"entity-{sequence}",
        scope_kind="owner_shared",
        character_id=None,
        action="upsert",
        expected_version=0,
        new_version=1,
        tombstone=False,
        payload={"value": sequence},
        payload_sha256="0" * 64,
        key_version=1,
        created_at=NOW,
        expires_at=None,
        trace_id=f"trace-{sequence}",
    )


def test_split_transient_entries_separates_all_transient_types() -> None:
    ordered = sorted(TRANSIENT_MEDIA_ENTITIES)
    entries = [_journal_entry(1, "persona")]
    entries.extend(
        _journal_entry(index + 2, entity_type, operation_id=f"op-{entity_type}")
        for index, entity_type in enumerate(ordered)
    )
    replayable, unknown = split_transient_entries(entries)
    assert [entry.sequence for entry in replayable] == [1]
    assert [effect.entity_type for effect in unknown] == ordered
    assert [effect.sequence for effect in unknown] == list(range(2, 2 + len(ordered)))


class LegacyTransientJournal(EmergencyJournal):
    """Journal stub returning legacy entries that still contain transient rows."""

    def __init__(self, store: EmergencyStore, entries: Sequence[JournalEntry]) -> None:
        super().__init__(store)
        self._entries = list(entries)
        self.clear_calls: list[int] = []

    def entries_through(self, sequence: int) -> list[JournalEntry]:
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError("sequence must be >= 0")
        return [entry for entry in self._entries if entry.sequence <= sequence]

    def clear_through(self, sequence: int) -> int:
        self.clear_calls.append(sequence)
        return 0


class FakeReplayTarget:
    def __init__(self) -> None:
        self.upserts: list[JournalEntry] = []
        self.deletes: list[JournalEntry] = []
        self.resyncs: list[tuple[int, int]] = []
        self.verification = ReplayVerification(ok=True, checksum_verified=True)

    def stabilize(self) -> None:
        return None

    def applied_operations(self) -> frozenset[str]:
        return frozenset()

    def get_version(self, entity_type: str, entity_id: str) -> tuple[int, bool]:
        del entity_type, entity_id
        return (0, False)

    def apply_revocation(self, entry: JournalEntry) -> None:
        del entry

    def apply_delete(self, entry: JournalEntry) -> None:
        self.deletes.append(entry)

    def receipt_state(self, entry: JournalEntry) -> ReceiptState:
        del entry
        return "not_started"

    def record_receipt(self, entry: JournalEntry) -> None:
        del entry

    def apply_upsert(self, entry: JournalEntry) -> None:
        self.upserts.append(entry)

    def verify(self, expected_applied: int, frozen_sequence: int) -> ReplayVerification:
        del expected_applied, frozen_sequence
        return self.verification

    def snapshot_entities(self) -> Iterable[SnapshotEntity]:
        return []

    def emit_resync(self, frozen_sequence: int, snapshot_version: int) -> None:
        self.resyncs.append((frozen_sequence, snapshot_version))


def _recovering_coordinator(store: EmergencyStore) -> EmergencyCoordinator:
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        recovery_threshold=2,
        store=store,
        freshness_provider=lambda: FreshnessSnapshot(
            auth_at=NOW,
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        ),
        writer_id="writer-1",
        clock=lambda: NOW,
    )
    coordinator.record_pg_result(False)
    assert coordinator.mode == "emergency"
    store.update_meta(journal_sequence=2)
    coordinator.record_pg_result(True)
    coordinator.record_pg_result(True)
    assert coordinator.mode == "recovering"
    return coordinator


@pytest.mark.parametrize("entity_type", sorted(TRANSIENT_MEDIA_ENTITIES))
def test_journal_replayer_degrades_without_replaying_transient_media(
    tmp_path: Path, entity_type: str
) -> None:
    store = _make_store(tmp_path)
    try:
        coordinator = _recovering_coordinator(store)
        normal = _journal_entry(1, "persona")
        transient = _journal_entry(2, entity_type)
        journal = LegacyTransientJournal(store, [normal, transient])
        target = FakeReplayTarget()
        replayer = JournalReplayer(
            store,
            journal,
            SnapshotProjector(store),
            coordinator,
            target,
        )
        report = replayer.replay()
        assert report.status == "degraded"
        assert report.failure_reason == "unknown_effects"
        assert report.applied_count == 1
        assert [entry.operation_id for entry in target.upserts] == ["op-1"]
        assert [effect.entity_type for effect in report.unknown_effects] == [
            entity_type
        ]
        assert journal.clear_calls == []
        assert coordinator.mode == "recovering"
        assert store.read_meta()["mode"] == "recovering"
        assert target.resyncs == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. Real backup/restore boundary verification and rollback
# ---------------------------------------------------------------------------


class FakePostgresExport:
    def export_logical(self) -> bytes:
        return b'{"logical":true}'


class FakeConfigExport:
    def export_config(self) -> Mapping[str, Any]:
        return {"secret_generation": 3, "server": {"timezone": "UTC"}}


class FakeAssetManifest:
    def list_assets(self) -> Sequence[AssetEntry]:
        return [
            AssetEntry(
                asset_id="live2d-main",
                kind="live2d_model",
                sha256="a" * 64,
                size_bytes=1234,
            ),
            AssetEntry(
                asset_id="voice-main",
                kind="voice_model",
                sha256="b" * 64,
                size_bytes=2345,
            ),
        ]


class FakeAuthManifest:
    def capture(self) -> AuthBackupManifest:
        return AuthBackupManifest(
            revocation_high_water=0,
            audit_row_count=0,
            schema_version=AUTH_BACKUP_SCHEMA_VERSION,
            captured_at=NOW,
            revocations=[],
            revocation_count=0,
        )


class FakeTombstoneSink:
    def existing_tombstones(self) -> frozenset[tuple[str, str]]:
        return frozenset()

    def entity_present(self, entity_type: str, entity_id: str) -> bool:
        del entity_type, entity_id
        return False

    def apply_tombstone(self, record: TombstoneRecord) -> TombstoneApplyResult:
        del record
        return "applied"


class FakeJobState:
    def summarize(self) -> Mapping[str, int]:
        return {"pending": 1, "completed": 2}

    def block_completed(self) -> int:
        return 0


class FakeIndexVerifier:
    def verify(self) -> bool:
        return True


class FakeRedisRebuilder:
    def rebuild(self) -> bool:
        return True


class FakeReceiptTarget:
    def receipt_state(self, entry: JournalEntry) -> ReceiptState:
        del entry
        return "not_started"


class FakeAuthRunner:
    def __call__(self, auth_manifest: dict[str, Any]) -> object:
        del auth_manifest
        return SimpleNamespace(restore_guard_active=False)


@dataclass
class Providers:
    postgres: FakePostgresExport = field(default_factory=FakePostgresExport)
    config: FakeConfigExport = field(default_factory=FakeConfigExport)
    assets: FakeAssetManifest = field(default_factory=FakeAssetManifest)
    auth: FakeAuthManifest = field(default_factory=FakeAuthManifest)
    tombstones: FakeTombstoneSink = field(default_factory=FakeTombstoneSink)
    jobs: FakeJobState = field(default_factory=FakeJobState)
    indexes: FakeIndexVerifier = field(default_factory=FakeIndexVerifier)
    redis: FakeRedisRebuilder = field(default_factory=FakeRedisRebuilder)
    target: FakeReceiptTarget = field(default_factory=FakeReceiptTarget)
    auth_runner: FakeAuthRunner = field(default_factory=FakeAuthRunner)


@dataclass
class BackupFixture:
    store: EmergencyStore
    backup_cipher: EmergencyCipher
    backup_root: Path
    service: BackupService
    providers: Providers


def _build_fixture(tmp_path: Path) -> BackupFixture:
    cipher = EmergencyCipher.open(
        tmp_path / "emergency-keys.json", 1, create_if_missing=True
    )
    store = EmergencyStore(
        tmp_path / "state" / "emergency.sqlite",
        cipher,
        writer_id="writer-1",
        min_free_bytes=0,
    )
    backup_cipher = EmergencyCipher(
        tmp_path / "backup-keys.json", 1, create_if_missing=True
    )
    backup_root = tmp_path / "backups"
    providers = Providers()
    service = BackupService(
        store,
        backup_cipher,
        backup_root,
        chat_keys_ref=tmp_path / "chat-keys.json",
        emergency_keys_ref=cipher.key_path,
        postgres_export=providers.postgres,
        config_export=providers.config,
        asset_manifest=providers.assets,
        auth_manifest=providers.auth,
        job_state=providers.jobs,
        tombstone_sink=providers.tombstones,
    )
    return BackupFixture(
        store=store,
        backup_cipher=backup_cipher,
        backup_root=backup_root,
        service=service,
        providers=providers,
    )


def _character_entity(
    character_id: str = "char-1",
    *,
    active: bool = False,
    config_version: str = CFG_VERSION,
) -> SnapshotEntity:
    payload: dict[str, Any] = {
        "character_id": character_id,
        "bundle_version": 2,
        "active_epoch": 4,
        "live2d_asset_ref": "live2d-main",
        "personality_version": "1",
        "voice_binding_ref": "voice-main",
        "secret_ref": "secret://provider/main",
        "config_version": config_version,
    }
    if active:
        payload["active"] = True
    return SnapshotEntity(
        entity_type="character",
        entity_id=character_id,
        payload=payload,
        entity_version=2,
    )


def _clean_snapshot_entities() -> list[SnapshotEntity]:
    return [
        _character_entity("char-1"),
        SnapshotEntity(
            entity_type="active_character",
            entity_id="active",
            payload={
                "character_id": "char-1",
                "bundle_version": 2,
                "active_epoch": 4,
                "config_version": CFG_VERSION,
            },
            entity_version=1,
        ),
        SnapshotEntity(
            entity_type="config",
            entity_id="config",
            payload={"config_version": CFG_VERSION},
            entity_version=1,
        ),
        SnapshotEntity(
            entity_type="memory",
            entity_id="memory-1",
            payload={
                "summary": "likes tea",
                "provenance_character_id": "char-1",
            },
            scope_kind="character",
            character_id="char-1",
            entity_version=1,
        ),
        SnapshotEntity(
            entity_type="memory",
            entity_id="memory-2",
            payload={"summary": "shared fact"},
            entity_version=1,
        ),
    ]


def _seed_snapshot(store: EmergencyStore, entities: Sequence[SnapshotEntity]) -> int:
    summary = SnapshotProjector(store).rebuild(entities, now=NOW)
    return summary.snapshot_version


def _restore(
    fixture: BackupFixture, backup_id: str, boundary: CharacterBoundaryVerifier
) -> RestoreReport:
    verifier = RestoreVerifier(
        fixture.store,
        fixture.backup_cipher,
        fixture.backup_root,
        auth_restore_runner=fixture.providers.auth_runner,
        tombstone_sink=fixture.providers.tombstones,
        job_state=fixture.providers.jobs,
        index_verifier=fixture.providers.indexes,
        redis_rebuilder=fixture.providers.redis,
        target=fixture.providers.target,
        boundary_verifier=boundary,
    )
    return verifier.verify_and_restore(
        backup_id,
        owner_id="owner-1",
        trace_id="trace-1",
        now=NOW + timedelta(seconds=10),
    )


def test_backup_restore_clean_personal_snapshot_passes_boundary(
    tmp_path: Path,
) -> None:
    fixture = _build_fixture(tmp_path)
    try:
        _seed_snapshot(fixture.store, _clean_snapshot_entities())
        backup = fixture.service.create_backup("owner-1", now=NOW)
        boundary = CharacterBoundaryVerifier(store=fixture.store)
        report = _restore(fixture, backup.backup_id, boundary)
        assert report.status == "completed"
        assert report.transition_ready is True
        assert report.checks["boundary"] == "ok"
        assert boundary.last_report is not None
        assert boundary.last_report.ok is True
        assert boundary.last_report.checked_bindings == 1
        assert boundary.last_report.checked_memories == 2
    finally:
        fixture.store.close()


def _memory_leak_entities() -> list[SnapshotEntity]:
    entities = _clean_snapshot_entities()
    return [
        entity
        if entity.entity_id != "memory-1"
        else SnapshotEntity(
            entity_type="memory",
            entity_id="memory-1",
            payload={
                "summary": "likes tea",
                "provenance_character_id": "char-2",
            },
            scope_kind="character",
            character_id="char-1",
            entity_version=1,
        )
        for entity in entities
    ]


def _multiple_active_entities() -> list[SnapshotEntity]:
    return [*_clean_snapshot_entities(), _character_entity("char-2", active=True)]


def _resurrected_tombstone_entities() -> list[SnapshotEntity]:
    entities = _clean_snapshot_entities()
    return [
        entity
        if entity.entity_id != "memory-1"
        else SnapshotEntity(
            entity_type="memory",
            entity_id="memory-1",
            payload={
                "tombstoned": True,
                "summary": "ghost",
                "provenance_character_id": "char-1",
            },
            scope_kind="character",
            character_id="char-1",
            entity_version=1,
        )
        for entity in entities
    ]


def _config_mismatch_entities() -> list[SnapshotEntity]:
    entities = _clean_snapshot_entities()
    return [
        entity
        if entity.entity_id != "config"
        else SnapshotEntity(
            entity_type="config",
            entity_id="config",
            payload={"config_version": "emergency-schema:1:secrets:999"},
            entity_version=1,
        )
        for entity in entities
    ]


@pytest.mark.parametrize(
    ("entities_factory", "expected_violation"),
    [
        (_memory_leak_entities, "cross_character_memory_leak"),
        (_multiple_active_entities, "multiple_active_characters"),
        (_resurrected_tombstone_entities, "memory_resurrection"),
        (_config_mismatch_entities, "config_version_mismatch"),
    ],
)
def test_backup_restore_boundary_violation_blocks_and_rolls_back(
    tmp_path: Path,
    entities_factory: Any,
    expected_violation: str,
) -> None:
    fixture = _build_fixture(tmp_path)
    try:
        _seed_snapshot(fixture.store, entities_factory())
        backup = fixture.service.create_backup("owner-1", now=NOW)
        _seed_snapshot(fixture.store, _clean_snapshot_entities())
        before = fixture.store.read_meta()["last_snapshot_version"]
        boundary = CharacterBoundaryVerifier(store=fixture.store)
        report = _restore(fixture, backup.backup_id, boundary)
        assert report.status == "blocked"
        assert report.transition_ready is False
        assert report.checks["boundary"] == "failed"
        assert report.failure_reason == "boundary_verification_failed"
        assert boundary.last_report is not None
        assert boundary.last_report.ok is False
        assert expected_violation in boundary.last_report.violations
        assert fixture.store.read_meta()["last_snapshot_version"] == before
        records = SnapshotProjector(fixture.store).load_snapshot()
        memory = next(record for record in records if record.entity_id == "memory-1")
        assert memory.payload is not None
        assert memory.payload["provenance_character_id"] == "char-1"
    finally:
        fixture.store.close()


def test_character_boundary_verifier_uses_injected_records_loader() -> None:
    records: list[Any] = []
    boundary = CharacterBoundaryVerifier(records_loader=lambda: records)
    manifest = BackupManifest(
        backup_id="bkp-20270102-abcdef12",
        emergency_schema_version=1,
        secret_generation=3,
    )
    assert boundary.verify(manifest, {"schema_version": 1}) is True
    assert boundary.last_report is not None
    assert boundary.last_report.ok is True


def test_character_boundary_verifier_fails_closed_on_schema_mismatch() -> None:
    boundary = CharacterBoundaryVerifier(records_loader=list)
    manifest = BackupManifest(
        backup_id="bkp-20270102-abcdef12",
        emergency_schema_version=1,
        secret_generation=3,
    )
    assert boundary.verify(manifest, {"schema_version": 2}) is False
    assert boundary.last_report is not None
    assert "emergency_schema_version_mismatch" in boundary.last_report.violations


def _snapshot_record(
    entity_type: str,
    entity_id: str,
    payload: Mapping[str, Any],
    *,
    scope_kind: Literal["owner_shared", "character", "system"] = "owner_shared",
    character_id: str | None = None,
    entity_version: int = 1,
) -> SnapshotRecord:
    return SnapshotRecord(
        snapshot_version=1,
        entity_type=entity_type,
        entity_id=entity_id,
        owner_id="owner-1",
        scope_kind=scope_kind,
        character_id=character_id,
        entity_version=entity_version,
        tombstone=False,
        payload=dict(payload),
        payload_sha256=None,
        key_version=1,
        updated_at=NOW.isoformat(),
    )


def _realistic_character_records(
    *, config_version: str | None = None
) -> list[SnapshotRecord]:
    bundle_payload: dict[str, Any] = {
        "id": "char-1",
        "name": "PDA",
        "version": 2,
        "model_id": "live2d-main",
        "rig_path": "/models/main/rig.json",
        "voice": "voice-main",
        "live2d_asset_ref": "live2d-main",
        "personality_version": "1",
        "voice_binding_ref": "voice-main",
        "secret_ref": "secret://provider/main",
    }
    active_payload: dict[str, Any] = {
        "character_id": "char-1",
        "bundle_version": 2,
        "generation_id": "generation-1",
        "epoch": 4,
        "version": 1,
    }
    if config_version is not None:
        bundle_payload["config_version"] = config_version
        active_payload["config_version"] = config_version
    return [
        _snapshot_record(
            "character_bundle", "char-1", bundle_payload, entity_version=2
        ),
        _snapshot_record("active_character", "active", active_payload),
        _snapshot_record(
            "memory",
            "memory-1",
            {"summary": "likes tea", "provenance_character_id": "char-1"},
            scope_kind="character",
            character_id="char-1",
        ),
    ]


def _boundary_manifest(*, kind: str = "regular") -> BackupManifest:
    return BackupManifest(
        backup_id="bkp-20270102-abcdef12",
        kind=kind,
        emergency_schema_version=1,
        secret_generation=3,
    )


def _character_changed_payload(
    character_id: str = "char-1", *, epoch: int = 1
) -> dict[str, Any]:
    """Exact ``character_store.py`` ``character.changed`` outbox payload shape."""
    return {
        "character_id": character_id,
        "bundle_version": 2,
        "persona_id": "persona-1",
        "generation_id": f"generation-{character_id}",
        "epoch": epoch,
        "active_version": 1,
        "conversation_id": f"conversation-{character_id}",
        "event_seq": 7,
        "previous": None,
    }


def _character_changed_record(
    character_id: str = "char-1", *, epoch: int = 1
) -> SnapshotRecord:
    return _snapshot_record(
        "character",
        character_id,
        _character_changed_payload(character_id, epoch=epoch),
    )


def test_character_boundary_verifier_accepts_character_changed_activation_payload() -> (
    None
):
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: [_character_changed_record()]
    )
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is True
    assert boundary.last_report is not None
    assert boundary.last_report.ok is True
    assert boundary.last_report.violations == ()
    assert boundary.last_report.package_kind == "personal_backup"
    assert boundary.last_report.checked_bindings == 1
    assert boundary.last_report.checked_memories == 0


def test_character_boundary_verifier_derives_active_from_highest_epoch() -> None:
    records = [
        _character_changed_record("char-1", epoch=1),
        _character_changed_record("char-2", epoch=3),
    ]
    boundary = CharacterBoundaryVerifier(records_loader=lambda: records)
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is True
    assert boundary.last_report is not None
    assert boundary.last_report.ok is True
    assert boundary.last_report.checked_bindings == 2


def test_character_boundary_verifier_rejects_two_activation_records_at_max_epoch() -> (
    None
):
    records = [
        _character_changed_record("char-1", epoch=3),
        _character_changed_record("char-2", epoch=3),
    ]
    boundary = CharacterBoundaryVerifier(records_loader=lambda: records)
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is False
    assert boundary.last_report is not None
    assert "multiple_active_characters" in boundary.last_report.violations


def test_character_boundary_verifier_keeps_strict_binding_when_explicit_keys_present() -> (
    None
):
    payload = _character_changed_payload()
    payload["live2d_asset_ref"] = "live2d-main"
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: [_snapshot_record("character", "char-1", payload)]
    )
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is False
    assert boundary.last_report is not None
    assert "binding_incomplete" in boundary.last_report.violations


def test_character_boundary_verifier_rejects_default_package_with_character_records() -> (
    None
):
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: [_character_changed_record()]
    )
    assert (
        boundary.verify(
            _boundary_manifest(kind="default_settings_package"),
            {"schema_version": 1},
        )
        is False
    )
    assert boundary.last_report is not None
    assert boundary.last_report.package_kind == "default_settings_package"
    assert "default_package_contains_experience" in boundary.last_report.violations


def test_character_boundary_verifier_accepts_realistic_snapshot_without_config_version() -> (
    None
):
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: _realistic_character_records()
    )
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is True
    assert boundary.last_report is not None
    assert boundary.last_report.ok is True
    assert boundary.last_report.package_kind == "personal_backup"
    assert boundary.last_report.checked_bindings == 1
    assert boundary.last_report.checked_memories == 1


def test_character_boundary_verifier_rejects_explicit_config_version_mismatch() -> None:
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: _realistic_character_records(
            config_version="emergency-schema:1:secrets:999"
        )
    )
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is False
    assert boundary.last_report is not None
    assert "config_version_mismatch" in boundary.last_report.violations


def test_character_boundary_verifier_rejects_explicit_empty_config_version() -> None:
    boundary = CharacterBoundaryVerifier(
        records_loader=lambda: _realistic_character_records(config_version="")
    )
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is False
    assert boundary.last_report is not None
    assert "config_version_missing" in boundary.last_report.violations


def test_character_boundary_verifier_rejects_default_package_with_personal_data() -> (
    None
):
    records = [
        _snapshot_record("memory", "memory-1", {"summary": "likes tea"}),
        _snapshot_record(
            "experience",
            "experience-1",
            {"summary": "met yesterday"},
            scope_kind="character",
            character_id="char-1",
        ),
    ]
    boundary = CharacterBoundaryVerifier(records_loader=lambda: records)
    assert (
        boundary.verify(
            _boundary_manifest(kind="default_settings_package"),
            {"schema_version": 1},
        )
        is False
    )
    assert boundary.last_report is not None
    assert boundary.last_report.package_kind == "default_settings_package"
    assert "default_package_contains_memory" in boundary.last_report.violations
    assert "default_package_contains_experience" in boundary.last_report.violations


def test_character_boundary_verifier_honors_settings_declared_default_package() -> None:
    records = [
        _snapshot_record(
            "settings", "settings", {"package_kind": "default_settings_package"}
        ),
        _snapshot_record("memory", "memory-1", {"summary": "likes tea"}),
    ]
    boundary = CharacterBoundaryVerifier(records_loader=lambda: records)
    assert boundary.verify(_boundary_manifest(), {"schema_version": 1}) is False
    assert boundary.last_report is not None
    assert boundary.last_report.package_kind == "default_settings_package"
    assert "default_package_contains_memory" in boundary.last_report.violations


def test_character_boundary_verifier_fails_closed_on_unknown_package_kind() -> None:
    boundary = CharacterBoundaryVerifier(records_loader=list)
    assert (
        boundary.verify(
            _boundary_manifest(kind="mystery_package"), {"schema_version": 1}
        )
        is False
    )
    assert boundary.last_report is not None
    assert boundary.last_report.violations == ("unknown_package_kind",)
