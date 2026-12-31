"""API and service contracts for atomic character activation (CSI-07, issue #50)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api.character_activation import (
    CharacterActivationService,
    CharacterValidationUnavailable,
)
from pda_api.characters import ActiveCharacterView
from pda_api.main import create_app
from pda_persistence.characters import (
    ActiveCharacterMeta,
    ActiveCharacterState,
    CharacterActivate,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
    activation_request_hash,
)

OWNER_ID = UUID("00000000-0000-0000-0000-000000000051")
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _bundle(name: str = "Synthetic") -> CharacterBundle:
    character_id = uuid4()
    return CharacterBundle(
        id=character_id,
        name=name,
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": character_id, "tone": "kind"},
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
        self.activated: list[tuple[UUID, CharacterActivate, UUID]] = []
        self.replay_result: ActiveCharacterState | None = None

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        assert owner_id == OWNER_ID
        return self.state

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        assert owner_id == OWNER_ID
        if character_id != self.target.id:
            from pda_persistence.chat import ChatMissing

            raise ChatMissing
        return self.target

    async def replay_activation(
        self, owner_id: UUID, idempotency_key: UUID, request_hash: bytes
    ) -> ActiveCharacterState | None:
        assert owner_id == OWNER_ID
        assert len(request_hash) == 32
        return self.replay_result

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
        del trace_id, now
        self.activated.append((character_id, body, idempotency_key))
        assert prevalidated_bundle_version == self.target.version
        self.state = _state(
            self.target,
            version=body.expected_version + 1,
            epoch=body.expected_epoch + 1,
        )
        return self.state


class _UnmappedStore(_Store):
    """Store whose owner has a legacy active conversation but no active_character row."""

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        assert owner_id == OWNER_ID
        raise CharacterConflict("character_mapping_required")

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
        del trace_id, now
        self.activated.append((character_id, body, idempotency_key))
        assert prevalidated_bundle_version == self.target.version
        self.state = _state(self.target, version=1, epoch=1)
        return self.state


class _Validator:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[UUID, UUID]] = []

    async def validate(self, owner_id: UUID, target: CharacterBundle) -> None:
        self.calls.append((owner_id, target.id))
        if self.error is not None:
            raise self.error


class _Stopper:
    def __init__(self) -> None:
        self.calls: list[tuple[str, UUID, str]] = []

    async def stop_owner(self, owner_id: UUID, reason: str = "") -> None:
        self.calls.append(("stop", owner_id, reason))


def _api_app(
    *,
    state: ActiveCharacterState,
    target: CharacterBundle,
    validator: _Validator | None = None,
    stopper: _Stopper | None = None,
    store: _Store | None = None,
):
    store = store or _Store(state, target)
    validator = validator or _Validator()
    speech = stopper or _Stopper()
    voice = _Stopper()

    async def authorize(request):
        del request
        return OWNER_ID

    app = create_app(authorize=authorize, origin="http://testserver")
    app.state.characters = store
    app.state.character_activation_service = CharacterActivationService(
        app=app,
        characters=store,
        validator=validator,
        speech_output=speech,
        voice_sessions=voice,
    )
    return app, store, validator, speech, voice


def test_active_character_api_returns_bundle_and_active_metadata() -> None:
    character = _bundle()
    state = _state(character, version=4, epoch=2)
    app, _store, _validator, _speech, _voice = _api_app(state=state, target=character)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.get("/api/v1/characters/active")
    assert response.status_code == 200
    body = ActiveCharacterView.model_validate(response.json())
    assert body.id == character.id
    assert body.active.generation_id == state.active.generation_id
    assert body.active.epoch == 2
    assert body.active.version == 4


def test_activate_api_requires_body_and_idempotency_and_returns_metadata() -> None:
    current = _bundle("Current")
    target = _bundle("Target")
    state = _state(current, version=1, epoch=1)
    app, store, validator, speech, voice = _api_app(state=state, target=target)
    headers = {
        "Origin": "http://testserver",
        "Idempotency-Key": str(uuid4()),
    }
    with TestClient(app, base_url="http://testserver") as client:
        missing_body = client.post(
            f"/api/v1/characters/{target.id}/activate", headers=headers
        )
        assert missing_body.status_code == 422
        missing_key = client.post(
            f"/api/v1/characters/{target.id}/activate",
            headers={"Origin": "http://testserver"},
            json={"expected_version": 1, "expected_epoch": 1},
        )
        assert missing_key.status_code == 422
        response = client.post(
            f"/api/v1/characters/{target.id}/activate",
            headers=headers,
            json={
                "expected_version": 1,
                "expected_epoch": 1,
                "expected_bundle_version": 1,
            },
        )
    assert response.status_code == 200
    body = ActiveCharacterView.model_validate(response.json())
    assert body.id == target.id
    assert body.active.epoch == 2
    assert body.active.version == 2
    assert validator.calls == [(OWNER_ID, target.id)]
    assert len(store.activated) == 1
    assert speech.calls == [("stop", OWNER_ID, "character_switched")]
    assert len(voice.calls) == 1


def test_activate_api_maps_preflight_and_conflict_errors() -> None:
    current = _bundle("Current")
    target = _bundle("Target")
    headers = {
        "Origin": "http://testserver",
        "Idempotency-Key": str(uuid4()),
    }
    body = {"expected_version": 1, "expected_epoch": 1}
    for error, status, code in (
        (
            CharacterBundleInvalid("live2d_asset_unavailable", "bad"),
            400,
            "live2d_asset_unavailable",
        ),
        (CharacterValidationUnavailable(), 503, "character_validation_unavailable"),
        (
            CharacterConflict("active_character_conflict"),
            409,
            "active_character_conflict",
        ),
    ):
        validator = _Validator(error)
        app, store, _v, _speech, _voice = _api_app(
            state=_state(current, version=1, epoch=1),
            target=target,
            validator=validator,
        )
        if isinstance(error, CharacterConflict):
            # Fast-fail conflict happens before validator; use stale expected version.
            body = {"expected_version": 99, "expected_epoch": 1}
        else:
            body = {"expected_version": 1, "expected_epoch": 1}
        with TestClient(app, base_url="http://testserver") as client:
            response = client.post(
                f"/api/v1/characters/{target.id}/activate",
                headers=headers,
                json=body,
            )
        assert response.status_code == status, response.text
        assert response.json()["code"] == code
        assert store.activated == []


def test_activation_service_replay_returns_without_validation_or_stops() -> None:
    current = _bundle("Current")
    target = _bundle("Target")
    state = _state(current)
    replayed = _state(target, version=2, epoch=2)
    store = _Store(state, target)
    store.replay_result = replayed
    validator = _Validator()
    speech = _Stopper()
    service = CharacterActivationService(
        characters=store,
        validator=validator,
        speech_output=speech,
        voice_sessions=_Stopper(),
    )
    body = CharacterActivate(expected_version=1, expected_epoch=1)
    result = asyncio.run(
        service.activate(
            OWNER_ID,
            target.id,
            body,
            idempotency_key=uuid4(),
            trace_id=uuid4(),
        )
    )
    assert result == replayed
    assert validator.calls == []
    assert speech.calls == []
    assert store.activated == []
    assert activation_request_hash(target.id, body) == activation_request_hash(
        target.id, body
    )


def test_activation_service_fast_failures_and_noop_do_not_stop_output() -> None:
    current = _bundle("Current")
    target = _bundle("Target")
    state = _state(current, version=2, epoch=2)
    store = _Store(state, target)
    validator = _Validator()
    speech = _Stopper()
    service = CharacterActivationService(
        characters=store,
        validator=validator,
        speech_output=speech,
        voice_sessions=_Stopper(),
    )
    with pytest.raises(CharacterConflict, match="active_character_conflict"):
        asyncio.run(
            service.activate(
                OWNER_ID,
                target.id,
                CharacterActivate(expected_version=1, expected_epoch=2),
                idempotency_key=uuid4(),
            )
        )
    with pytest.raises(CharacterConflict, match="character_version_conflict"):
        asyncio.run(
            service.activate(
                OWNER_ID,
                target.id,
                CharacterActivate(
                    expected_version=2, expected_epoch=2, expected_bundle_version=9
                ),
                idempotency_key=uuid4(),
            )
        )
    assert validator.calls == []
    assert speech.calls == []
    assert store.activated == []


def test_activation_service_does_not_stop_output_when_generation_unchanged() -> None:
    current = _bundle("Current")
    target = _bundle("Target")
    state = _state(current)
    store = _Store(state, target)

    async def same_generation(*args, **kwargs):
        del args, kwargs
        return state

    store.activate = same_generation  # type: ignore[method-assign]
    speech = _Stopper()
    service = CharacterActivationService(
        characters=store,
        validator=_Validator(),
        speech_output=speech,
        voice_sessions=_Stopper(),
    )
    result = asyncio.run(
        service.activate(
            OWNER_ID,
            target.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
        )
    )
    assert result == state
    assert speech.calls == []


def test_activation_service_binds_legacy_unmapped_owner_and_rejects_stale() -> None:
    target = _bundle("Target")
    store = _UnmappedStore(_state(target), target)
    app, store, validator, speech, voice = _api_app(
        state=_state(target), target=target, store=store
    )
    headers = {
        "Origin": "http://testserver",
        "Idempotency-Key": str(uuid4()),
    }
    with TestClient(app, base_url="http://testserver") as client:
        for version, epoch in ((2, 1), (1, 2)):
            stale = client.post(
                f"/api/v1/characters/{target.id}/activate",
                headers=headers,
                json={"expected_version": version, "expected_epoch": epoch},
            )
            assert stale.status_code == 409, stale.text
            assert stale.json()["code"] == "active_character_conflict"
        assert validator.calls == []
        assert store.activated == []
        assert speech.calls == []
        response = client.post(
            f"/api/v1/characters/{target.id}/activate",
            headers=headers,
            json={
                "expected_version": 1,
                "expected_epoch": 1,
                "expected_bundle_version": 1,
            },
        )
    assert response.status_code == 200, response.text
    body = ActiveCharacterView.model_validate(response.json())
    assert body.id == target.id
    assert body.active.epoch == 1
    assert body.active.version == 1
    assert validator.calls == [(OWNER_ID, target.id)]
    assert len(store.activated) == 1
    assert speech.calls == [("stop", OWNER_ID, "character_switched")]
    assert len(voice.calls) == 1
