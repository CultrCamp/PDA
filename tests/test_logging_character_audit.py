"""Character and personality audit bridge alignment (LOG-32, spec §16-§17)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api.character_activation import (
    CHARACTER_DOMAIN,
    CHARACTER_POLICY_VERSION,
    CharacterActivationService,
    CharacterAuditBridge,
    _BoundedAuditStore,
    character_audit_record,
)
from pda_api.main import create_app
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.audit_bridge import (
    AUDIT_BRIDGE_SOURCE,
    should_ignore_for_audit_write,
)
from pda_logging.logging_audit import AuditRecord
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.characters import (
    ActiveCharacterMeta,
    ActiveCharacterState,
    CharacterActivate,
    CharacterBundle,
    CharacterConflict,
)

OWNER_ID = UUID("00000000-0000-0000-0000-000000000530")
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
SYSTEM_PROMPT_SECRET = "TOP-SECRET-SYSTEM-PROMPT-never-in-audit"
TONE_SECRET = "TOP-SECRET-TONE-TEXT-never-in-audit"
VOICE_SECRET = "TOP-SECRET-VOICE-STYLE-never-in-audit"
API_KEY_SECRET = "sk-character-secret-never-in-audit-1234567890"


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)


def _configure_capture() -> MemoryCaptureSink:
    capture = MemoryCaptureSink()
    configure_logging(LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture]))
    return capture


class _FailingAuditStore:
    def __init__(self) -> None:
        self.calls = 0

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del record, tx, dedup_key
        self.calls += 1
        raise RuntimeError(
            "synthetic character audit failure "
            f"secret={API_KEY_SECRET} /home/alice/private"
        )


def _assert_no_secret_values(serialized: str) -> None:
    assert SYSTEM_PROMPT_SECRET not in serialized
    assert TONE_SECRET not in serialized
    assert VOICE_SECRET not in serialized
    assert API_KEY_SECRET not in serialized
    assert "sk-character-secret" not in serialized
    assert "/home/alice" not in serialized


def _bundle(name: str = "Synthetic", *, version: int = 1) -> CharacterBundle:
    character_id = uuid4()
    return CharacterBundle(
        id=character_id,
        name=name,
        version=version,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={
            "character_id": character_id,
            "tone": "kind",
            "system_prompt": "",
        },
        voice={"character_id": character_id, "provider_id": None, "voice": None},
    )


def _state(
    character: CharacterBundle,
    *,
    version: int = 1,
    epoch: int = 1,
    generation_id: UUID | None = None,
) -> ActiveCharacterState:
    return ActiveCharacterState(
        character=character,
        active=ActiveCharacterMeta(
            character_id=character.id,
            bundle_version=character.version,
            generation_id=generation_id or uuid4(),
            epoch=epoch,
            version=version,
            updated_at=NOW,
        ),
    )


class _Store:
    def __init__(self, state: ActiveCharacterState, target: CharacterBundle) -> None:
        self.state = state
        self.target = target

    async def replay_activation(
        self, owner_id: UUID, idempotency_key: UUID, request_hash: bytes
    ) -> ActiveCharacterState | None:
        del owner_id, idempotency_key, request_hash
        return None

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        assert owner_id == OWNER_ID
        return self.state

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        assert owner_id == OWNER_ID
        assert character_id == self.target.id
        return self.target

    async def activate(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: CharacterActivate,
        *,
        idempotency_key: UUID,
        trace_id: UUID | None = None,
        prevalidated_bundle_version: int | None = None,
        now: datetime | None = None,
    ) -> ActiveCharacterState:
        del owner_id, character_id, idempotency_key, trace_id, now
        assert prevalidated_bundle_version == self.target.version
        self.state = _state(
            self.target,
            version=body.expected_version + 1,
            epoch=body.expected_epoch + 1,
        )
        return self.state


class _Validator:
    async def validate(self, owner_id: UUID, target: CharacterBundle) -> None:
        assert owner_id == OWNER_ID
        assert target.id is not None


class _RaisingBridge:
    def _raise(self, **kwargs: Any) -> None:
        del kwargs
        raise RuntimeError(
            "synthetic character bridge failure "
            f"secret={API_KEY_SECRET} /home/alice/private"
        )

    def record_switch(self, **kwargs: Any) -> None:
        self._raise(**kwargs)

    def record_binding_update(self, **kwargs: Any) -> None:
        self._raise(**kwargs)


def test_character_audit_record_carries_required_fields_for_all_actions() -> None:
    actions = (
        "switch",
        "core_edit",
        "binding_update",
        "package_import",
        "package_export",
    )
    for action in actions:
        record = character_audit_record(
            action=action,
            actor_scope=f"owner:{OWNER_ID}",
            object_ref="character:11111111-1111-1111-1111-111111111111",
            outcome="ok",
            previous_version=1,
            new_version=2,
            generation=2,
            trace_id="trace-character-1",
            request_id="req-character-1",
            changed_fields=["tone", "system_prompt"],
        )

        assert record.domain == CHARACTER_DOMAIN
        assert record.event_id.startswith("character-")
        assert record.action == action
        assert record.actor_scope == f"owner:{OWNER_ID}"
        assert record.object_ref.startswith("character:")
        assert record.outcome == "ok"
        assert record.trace_id == "trace-character-1"
        assert record.request_id == "req-character-1"
        assert record.policy_version == CHARACTER_POLICY_VERSION
        assert record.metadata == {
            "previous_version": "1",
            "new_version": "2",
            "generation": 2,
            "changed_fields": ["tone", "system_prompt"],
        }
        assert isinstance(record.metadata["generation"], int)


def test_character_audit_record_includes_bundle_version_only_when_provided() -> None:
    without = character_audit_record(
        action="core_edit",
        actor_scope=f"owner:{OWNER_ID}",
        object_ref="character:11111111-1111-1111-1111-111111111111",
        outcome="ok",
        previous_version=1,
        new_version=2,
        generation=2,
    )
    assert "bundle_version" not in without.metadata

    with_bundle = character_audit_record(
        action="binding_update",
        actor_scope=f"owner:{OWNER_ID}",
        object_ref="character:11111111-1111-1111-1111-111111111111",
        outcome="ok",
        previous_version=1,
        new_version=2,
        generation=2,
        bundle_version=3,
    )
    assert with_bundle.metadata["bundle_version"] == "3"


def test_character_switch_audit_and_bridge_event_share_transition() -> None:
    capture = _configure_capture()
    current_bundle = _bundle("Current")
    target = _bundle("Target")
    store = _Store(_state(current_bundle, version=3, epoch=2), target)
    bridge = CharacterAuditBridge()
    service = CharacterActivationService(
        characters=store,
        validator=_Validator(),
        audit_bridge=bridge,
    )
    trace_id = uuid4()

    state = asyncio.run(
        service.activate(
            OWNER_ID,
            target.id,
            CharacterActivate(expected_version=3, expected_epoch=2),
            idempotency_key=uuid4(),
            trace_id=trace_id,
            request_id="req-character-switch",
        )
    )

    assert state.active.version == 4
    assert state.active.epoch == 3
    store_audit = bridge.audit_store
    assert isinstance(store_audit, _BoundedAuditStore)
    records = store_audit.records
    assert len(records) == 1
    record = records[0]
    assert record.domain == "character"
    assert record.action == "switch"
    assert record.actor_scope == f"owner:{OWNER_ID}"
    assert record.object_ref == f"character:{target.id}"
    assert record.outcome == "ok"
    assert record.trace_id == str(trace_id)
    assert record.request_id == "req-character-switch"
    assert record.event_id.startswith("character-")
    assert record.policy_version == CHARACTER_POLICY_VERSION
    assert record.metadata == {
        "previous_version": "3",
        "new_version": "4",
        "generation": 3,
        "bundle_version": "1",
    }

    events = capture.find(event="audit.character.switch")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "ok"
    assert event.fields["bridge_depth"] == 1
    assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert event.fields["audit_bridge"] is True
    assert event.fields["audit_record_id"] == record.event_id
    assert event.fields["actor_scope"] == record.actor_scope
    assert event.fields["object_ref"] == record.object_ref
    assert event.fields["policy_version"] == record.policy_version
    assert event.fields["previous_version"] == "3"
    assert event.fields["new_version"] == "4"
    assert event.fields["generation"] == 3
    assert event.fields["bundle_version"] == "1"
    assert event.trace == {
        "trace_id": str(trace_id),
        "request_id": "req-character-switch",
    }
    assert should_ignore_for_audit_write(event) is True
    assert bridge.logging_bridge.emitted_count == 1
    assert bridge.logging_bridge.loop_blocked_count == 0
    assert bridge.logging_bridge.failure_count == 0
    assert bridge.write_failure_count == 0


def test_character_switch_generation_uses_epoch_and_policy_version_is_consistent() -> (
    None
):
    _configure_capture()
    target = _bundle("Target")
    bridge = CharacterAuditBridge()

    success_store = _Store(_state(_bundle("Current"), version=3, epoch=2), target)
    success_service = CharacterActivationService(
        characters=success_store,
        validator=_Validator(),
        audit_bridge=bridge,
    )
    state = asyncio.run(
        success_service.activate(
            OWNER_ID,
            target.id,
            CharacterActivate(expected_version=3, expected_epoch=2),
            idempotency_key=uuid4(),
        )
    )
    assert state.active.version == 4
    assert state.active.epoch == 3

    denied_store = _Store(_state(_bundle("Current"), version=3, epoch=2), target)
    denied_service = CharacterActivationService(
        characters=denied_store,
        validator=_Validator(),
        audit_bridge=bridge,
    )
    with pytest.raises(CharacterConflict):
        asyncio.run(
            denied_service.activate(
                OWNER_ID,
                target.id,
                CharacterActivate(expected_version=3, expected_epoch=1),
                idempotency_key=uuid4(),
            )
        )

    store = bridge.audit_store
    assert isinstance(store, _BoundedAuditStore)
    records = store.records
    assert len(records) == 2
    success, denied = records
    assert success.outcome == "ok"
    assert success.policy_version == CHARACTER_POLICY_VERSION
    assert success.metadata == {
        "previous_version": "3",
        "new_version": "4",
        "generation": 3,
        "bundle_version": "1",
    }
    assert denied.outcome == "denied"
    assert denied.policy_version == CHARACTER_POLICY_VERSION
    assert denied.metadata == {
        "previous_version": "3",
        "new_version": None,
        "generation": 2,
    }


def test_default_character_audit_store_is_bounded() -> None:
    bridge = CharacterAuditBridge()
    store = bridge.audit_store
    assert isinstance(store, _BoundedAuditStore)
    assert store.maxlen == 1000

    for index in range(1005):
        store.write_audit(
            character_audit_record(
                action="switch",
                actor_scope=f"owner:{OWNER_ID}",
                object_ref="character:11111111-1111-1111-1111-111111111111",
                outcome="ok",
                previous_version=index,
                new_version=index + 1,
                generation=index + 1,
                event_id=f"character-bounded-{index}",
            ),
            dedup_key=f"dedup-{index}",
        )

    records = store.records
    assert len(records) == 1000
    assert records[0].event_id == "character-bounded-5"
    assert records[-1].event_id == "character-bounded-1004"
    assert store.dedup_key_count == 1000


def test_character_switch_bridge_error_emits_safe_write_failed_event() -> None:
    capture = _configure_capture()
    target = _bundle("Target")
    store = _Store(_state(_bundle("Current"), version=1, epoch=1), target)
    service = CharacterActivationService(
        characters=store,
        validator=_Validator(),
        audit_bridge=_RaisingBridge(),
    )
    state = asyncio.run(
        service.activate(
            OWNER_ID,
            target.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
        )
    )

    assert state.active.version == 2
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "character"
    assert event.fields["action"] == "switch"
    _assert_no_secret_values(event.to_json())


class _RouteStore:
    def __init__(self) -> None:
        self.fail_personality = False

    def _updated(self, body: Any) -> CharacterBundle:
        return _bundle(version=body.expected_version + 1)

    async def update_personality(
        self, owner_id: UUID, character_id: UUID, body: Any, *, trace_id: Any = None
    ) -> CharacterBundle:
        del owner_id, character_id, trace_id
        if self.fail_personality:
            raise CharacterConflict("character_version_conflict")
        return self._updated(body)

    async def update_model(
        self, owner_id: UUID, character_id: UUID, body: Any, *, trace_id: Any = None
    ) -> CharacterBundle:
        del owner_id, character_id, trace_id
        return self._updated(body)

    async def update_voice(
        self, owner_id: UUID, character_id: UUID, body: Any, *, trace_id: Any = None
    ) -> CharacterBundle:
        del owner_id, character_id, trace_id
        return self._updated(body)


def _route_client(
    bridge: CharacterAuditBridge | _RaisingBridge,
    store: _RouteStore | None = None,
) -> TestClient:
    async def authorize(request: Any) -> UUID:
        del request
        return OWNER_ID

    app = create_app(authorize=authorize, origin="http://testserver")
    app.state.characters = store or _RouteStore()
    app.state.character_audit_bridge = bridge
    return TestClient(app, base_url="http://testserver")


def test_character_core_edit_and_binding_routes_audit_without_raw_content() -> None:
    capture = _configure_capture()
    bridge = CharacterAuditBridge()
    character_id = uuid4()
    client = _route_client(bridge)
    headers = {"Origin": "http://testserver"}
    with client:
        personality = client.patch(
            f"/api/v1/characters/{character_id}/personality",
            headers=headers,
            json={
                "expected_version": 1,
                "tone": TONE_SECRET,
                "system_prompt": SYSTEM_PROMPT_SECRET,
            },
        )
        assert personality.status_code == 200, personality.text
        model = client.patch(
            f"/api/v1/characters/{character_id}/model",
            headers=headers,
            json={
                "expected_version": 1,
                "model_id": "iruka",
                "rig_path": "/models/iruka/rig.json",
            },
        )
        assert model.status_code == 200, model.text
        voice = client.patch(
            f"/api/v1/characters/{character_id}/voice",
            headers=headers,
            json={
                "expected_version": 1,
                "provider_id": None,
                "voice": "nova",
                "style": VOICE_SECRET,
            },
        )
        assert voice.status_code == 200, voice.text

    store = bridge.audit_store
    assert isinstance(store, _BoundedAuditStore)
    records = store.records
    assert [record.action for record in records] == [
        "core_edit",
        "binding_update",
        "binding_update",
    ]
    for record in records:
        assert record.domain == "character"
        assert record.actor_scope == f"owner:{OWNER_ID}"
        assert record.object_ref == f"character:{character_id}"
        assert record.outcome == "ok"
        assert record.trace_id
        assert record.request_id is None
        assert record.policy_version == CHARACTER_POLICY_VERSION
        assert record.metadata["previous_version"] == "1"
        assert record.metadata["new_version"] == "2"
        assert record.metadata["generation"] == 2
        assert isinstance(record.metadata["generation"], int)
    assert records[0].metadata["changed_fields"] == [
        "tone",
        "system_prompt",
        "voice_style_description",
    ]
    assert "bundle_version" not in records[0].metadata
    assert records[1].metadata["changed_fields"] == ["model_id", "rig_path"]
    assert records[1].metadata["bundle_version"] == "2"
    assert records[2].metadata["changed_fields"] == [
        "provider_id",
        "voice",
        "style",
        "voice_style_description",
    ]
    assert records[2].metadata["bundle_version"] == "2"

    core_events = capture.find(event="audit.character.core_edit")
    binding_events = capture.find(event="audit.character.binding_update")
    assert len(core_events) == 1
    assert len(binding_events) == 2
    for event in (*core_events, *binding_events):
        assert event.fields["bridge_depth"] == 1
        assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
        assert event.fields["previous_version"] == "1"
        assert event.fields["new_version"] == "2"
        assert event.fields["generation"] == 2
        assert should_ignore_for_audit_write(event) is True
    assert all("bundle_version" not in event.fields for event in core_events)
    assert all(event.fields["bundle_version"] == "2" for event in binding_events)
    _assert_no_secret_values(json.dumps([record.metadata for record in records]))
    _assert_no_secret_values(
        json.dumps([event.to_dict() for event in (*core_events, *binding_events)])
    )
    assert bridge.logging_bridge.loop_blocked_count == 0


def test_character_route_bridge_error_emits_safe_write_failed_event() -> None:
    capture = _configure_capture()
    client = _route_client(_RaisingBridge())
    character_id = uuid4()
    with client:
        response = client.patch(
            f"/api/v1/characters/{character_id}/model",
            headers={"Origin": "http://testserver"},
            json={
                "expected_version": 1,
                "model_id": "iruka",
                "rig_path": "/models/iruka/rig.json",
            },
        )

    assert response.status_code == 200, response.text
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "character"
    assert event.fields["action"] == "binding_update"
    _assert_no_secret_values(event.to_json())


def test_character_audit_write_failure_emits_safe_event_and_keeps_denial() -> None:
    capture = _configure_capture()
    failing_store = _FailingAuditStore()
    bridge = CharacterAuditBridge(failing_store)
    character_id = uuid4()

    result = bridge.record_switch(
        actor_scope=f"owner:{OWNER_ID}",
        character_id=character_id,
        previous_version=1,
        new_version=None,
        generation=1,
        outcome="denied",
        reason="active_character_conflict",
        trace_id="trace-character-failed",
        request_id="req-character-failed",
        denied=True,
    )

    assert result.committed is False
    assert result.record.outcome == "denied"
    assert result.record.reason == "active_character_conflict"
    assert failing_store.calls == 1
    assert bridge.write_failure_count == 1
    assert capture.find(event="audit.character.switch") == []

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "character"
    assert event.fields["action"] == "switch"
    assert event.fields["denied"] is True
    _assert_no_secret_values(event.to_json())
    _assert_no_secret_values(json.dumps(result.record.metadata))


def test_character_denied_route_keeps_conflict_when_audit_storage_fails() -> None:
    capture = _configure_capture()
    failing_store = _FailingAuditStore()
    bridge = CharacterAuditBridge(failing_store)
    route_store = _RouteStore()
    route_store.fail_personality = True
    client = _route_client(bridge, route_store)
    character_id = uuid4()
    with client:
        response = client.patch(
            f"/api/v1/characters/{character_id}/personality",
            headers={"Origin": "http://testserver"},
            json={
                "expected_version": 1,
                "tone": TONE_SECRET,
                "system_prompt": SYSTEM_PROMPT_SECRET,
            },
        )

    assert response.status_code == 409
    assert response.json()["code"] == "character_version_conflict"
    assert failing_store.calls == 1
    assert capture.find(event="audit.character.core_edit") == []
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.fields["domain"] == "character"
    assert event.fields["action"] == "core_edit"
    assert event.fields["denied"] is True
    _assert_no_secret_values(event.to_json())


class _RacingConflictStore(_Store):
    async def activate(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: CharacterActivate,
        *,
        idempotency_key: UUID,
        trace_id: UUID | None = None,
        prevalidated_bundle_version: int | None = None,
        now: datetime | None = None,
    ) -> ActiveCharacterState:
        del (
            owner_id,
            character_id,
            body,
            idempotency_key,
            trace_id,
            prevalidated_bundle_version,
            now,
        )
        raise CharacterConflict("character_version_conflict")


def test_character_concurrent_version_conflict_audits_denied_not_ok() -> None:
    _configure_capture()
    current = _bundle("Current")
    target = _bundle("Target", version=2)
    store = _RacingConflictStore(_state(current, version=3, epoch=2), target)
    bridge = CharacterAuditBridge()
    service = CharacterActivationService(
        characters=store,
        validator=_Validator(),
        audit_bridge=bridge,
    )
    trace_id = uuid4()

    with pytest.raises(CharacterConflict, match="character_version_conflict"):
        asyncio.run(
            service.activate(
                OWNER_ID,
                target.id,
                CharacterActivate(expected_version=3, expected_epoch=2),
                idempotency_key=uuid4(),
                trace_id=trace_id,
                request_id="req-character-conflict",
            )
        )

    store_audit = bridge.audit_store
    assert isinstance(store_audit, _BoundedAuditStore)
    records = store_audit.records
    assert len(records) == 1
    record = records[0]
    assert record.action == "switch"
    assert record.outcome == "denied"
    assert record.reason == "character_version_conflict"
    assert record.trace_id == str(trace_id)
    assert record.metadata["previous_version"] == "3"
    assert record.metadata["new_version"] is None
    assert record.metadata["generation"] == 2
    assert record.metadata["bundle_version"] == "2"
    assert all(item.outcome != "ok" for item in records)


def test_character_audit_bridge_emits_once_and_blocks_loop_recursion() -> None:
    capture = _configure_capture()
    bridge = CharacterAuditBridge()
    character_id = uuid4()
    event_id = "character-evt-once"
    kwargs: dict[str, Any] = {
        "action": "binding_update",
        "actor_scope": f"owner:{OWNER_ID}",
        "object_ref": f"character:{character_id}",
        "outcome": "ok",
        "previous_version": 1,
        "new_version": 2,
        "generation": 2,
        "trace_id": "trace-character-once",
        "request_id": "req-character-once",
        "changed_fields": ["model_id", "rig_path"],
        "event_id": event_id,
    }

    first = bridge.record_operation(**kwargs)
    second = bridge.record_operation(**kwargs)

    assert first.committed is True
    assert second.committed is True
    events = capture.find(event="audit.character.binding_update")
    assert len(events) == 1
    event = events[0]
    assert event.fields["audit_record_id"] == event_id
    assert should_ignore_for_audit_write(event) is True
    assert should_ignore_for_audit_write(event.to_dict()) is True

    store = bridge.audit_store
    assert isinstance(store, _BoundedAuditStore)
    assert len(store.records) == 1

    # Layer 3: a bridge-originated record/event must never become another row.
    bridged_record = AuditRecord(
        event_id="character-evt-bridged",
        domain="character",
        action="switch",
        actor_scope=f"owner:{OWNER_ID}",
        object_ref=f"character:{character_id}",
        outcome="ok",
        metadata={
            "bridge_depth": 1,
            "source": AUDIT_BRIDGE_SOURCE,
            "audit_bridge": True,
        },
    )
    ignored = bridge.record_audit_record(bridged_record)
    assert ignored.committed is False
    assert len(store.records) == 1
    assert capture.find(event="audit.character.switch") == []
    assert bridge.logging_bridge.emitted_count == 1
    assert bridge.logging_bridge.loop_blocked_count == 0
    assert bridge.logging_bridge.failure_count == 0


def test_character_package_audit_records_and_bridge_events() -> None:
    capture = _configure_capture()
    bridge = CharacterAuditBridge()
    character_id = uuid4()

    imported = bridge.record_package_import(
        actor_scope=f"owner:{OWNER_ID}",
        character_id=character_id,
        previous_version=2,
        new_version=3,
        generation=3,
        outcome="ok",
        trace_id="trace-package-import",
        request_id="req-package-import",
        event_id="character-pkg-import",
    )
    exported = bridge.record_package_export(
        actor_scope=f"owner:{OWNER_ID}",
        character_id=character_id,
        previous_version=3,
        new_version=3,
        generation=3,
        outcome="ok",
        trace_id="trace-package-export",
        request_id="req-package-export",
        event_id="character-pkg-export",
    )

    assert imported.committed is True
    assert exported.committed is True
    store = bridge.audit_store
    assert isinstance(store, _BoundedAuditStore)
    records = store.records
    assert [record.action for record in records] == ["package_import", "package_export"]
    assert records[0].metadata == {
        "previous_version": "2",
        "new_version": "3",
        "generation": 3,
    }
    assert records[1].metadata == {
        "previous_version": "3",
        "new_version": "3",
        "generation": 3,
    }

    import_events = capture.find(event="audit.character.package_import")
    export_events = capture.find(event="audit.character.package_export")
    assert len(import_events) == 1
    assert len(export_events) == 1
    assert import_events[0].fields["previous_version"] == "2"
    assert import_events[0].fields["new_version"] == "3"
    assert import_events[0].fields["generation"] == 3
    assert export_events[0].fields["previous_version"] == "3"
    assert export_events[0].fields["new_version"] == "3"
    assert export_events[0].fields["generation"] == 3
    assert should_ignore_for_audit_write(import_events[0]) is True
    assert should_ignore_for_audit_write(export_events[0]) is True
    assert bridge.logging_bridge.loop_blocked_count == 0
