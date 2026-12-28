import json
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_emotion import EmotionEngine, InMemoryEmotionStore
from pda_memory import (
    InMemoryPersonalityStore,
    PersonalityEngine,
    PersonalityTraits,
)

ORIGIN = "http://testserver"


def _client(*, neutral_output: str | None = None):
    owner_id = uuid4()
    character_id = uuid4()
    persona_id = uuid4()
    calls: list[str] = []

    async def authorize(_request: Request) -> UUID:
        return owner_id

    store = InMemoryPersonalityStore(
        persona_id=persona_id,
        base_tone="concise and kind",
        base_system_prompt="initial base",
    )
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.personality = PersonalityEngine(store)
    app.state.emotion = EmotionEngine(InMemoryEmotionStore(persona_id=persona_id))

    async def neutral_caller(prompt: str) -> str:
        calls.append(prompt)
        if neutral_output is None:
            return json.dumps(
                {
                    "tone": "warm and concise",
                    "system_prompt": "A calm archivist who collects stories.",
                    "emotion": {"valence": 0.2, "affection": 0.03},
                    "reason": "clarified",
                }
            )
        return neutral_output

    app.state.neutral_caller = neutral_caller
    return (
        TestClient(app, base_url=ORIGIN),
        character_id,
        persona_id,
        app,
        calls,
    )


def test_personality_store_isolates_owners_sharing_same_character() -> None:
    owner_a = uuid4()
    owner_b = uuid4()
    character_id = uuid4()
    persona_id = uuid4()
    current_owner = [owner_a]

    async def authorize(_request: Request) -> UUID:
        return current_owner[0]

    store = InMemoryPersonalityStore(
        persona_id=persona_id,
        base_tone="concise and kind",
        base_system_prompt="initial base",
    )
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.personality = PersonalityEngine(store)
    app.state.emotion = EmotionEngine(InMemoryEmotionStore(persona_id=persona_id))
    headers = {"Origin": ORIGIN}
    traits = {
        "tone_tags": ["warm"],
        "tastes": ["재즈"],
        "habits": ["아침 산책"],
        "relationship": {"warmth": 0.7, "playfulness": 0.4, "formality": 0.3},
    }

    with TestClient(app, base_url=ORIGIN) as client:
        edited = client.patch(
            f"/api/v1/characters/{character_id}/personality/traits",
            headers=headers,
            json={"expected_version": 1, "traits": traits, "reason": "owner a edit"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["version"] == 2

        current_owner[0] = owner_b
        owner_b_state = client.get(
            f"/api/v1/characters/{character_id}/personality/traits"
        )
        assert owner_b_state.status_code == 200
        assert owner_b_state.json()["version"] == 1
        assert owner_b_state.json()["traits"]["tone_tags"] == []

        # Owner B cannot mutate owner A's v2 state by targeting its version.
        stale = client.patch(
            f"/api/v1/characters/{character_id}/personality/traits",
            headers=headers,
            json={
                "expected_version": 2,
                "traits": PersonalityTraits().model_dump(),
            },
        )
        assert stale.status_code == 409

        owner_b_edit = client.patch(
            f"/api/v1/characters/{character_id}/personality/traits",
            headers=headers,
            json={
                "expected_version": 1,
                "traits": {"tone_tags": ["calm"]},
            },
        )
        assert owner_b_edit.status_code == 200, owner_b_edit.text
        assert owner_b_edit.json()["version"] == 2
        assert owner_b_edit.json()["traits"]["tone_tags"] == ["calm"]

        current_owner[0] = owner_a
        owner_a_state = client.get(
            f"/api/v1/characters/{character_id}/personality/traits"
        )
        assert owner_a_state.status_code == 200
        assert owner_a_state.json()["version"] == 2
        assert owner_a_state.json()["traits"] == traits
        history_a = client.get(
            f"/api/v1/characters/{character_id}/personality/traits/history"
        )
        assert history_a.status_code == 200
        assert [item["version"] for item in history_a.json()["items"]] == [2, 1]


def test_personality_endpoints_require_authentication() -> None:
    with TestClient(create_app()) as client:
        assert (
            client.get(f"/api/v1/characters/{uuid4()}/personality/traits").status_code
            == 401
        )
        assert (
            client.get(
                f"/api/v1/characters/{uuid4()}/personality/base/history"
            ).status_code
            == 401
        )


def test_personality_traits_history_restore_and_conflict() -> None:
    client, character_id, _persona, _app, _calls = _client()
    headers = {"Origin": ORIGIN}
    with client:
        initial = client.get(f"/api/v1/characters/{character_id}/personality/traits")
        assert initial.status_code == 200
        assert initial.json()["version"] == 1
        assert initial.json()["traits"]["tone_tags"] == []

        traits = {
            "tone_tags": ["warm"],
            "tastes": ["재즈"],
            "habits": ["아침 산책"],
            "relationship": {"warmth": 0.7, "playfulness": 0.4, "formality": 0.3},
        }
        edited = client.patch(
            f"/api/v1/characters/{character_id}/personality/traits",
            headers=headers,
            json={"expected_version": 1, "traits": traits, "reason": "user edit"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["version"] == 2
        assert edited.json()["traits"] == traits

        stale = client.patch(
            f"/api/v1/characters/{character_id}/personality/traits",
            headers=headers,
            json={
                "expected_version": 1,
                "traits": PersonalityTraits().model_dump(),
            },
        )
        assert stale.status_code == 409

        history = client.get(
            f"/api/v1/characters/{character_id}/personality/traits/history"
        )
        assert history.status_code == 200
        assert [item["version"] for item in history.json()["items"]] == [2, 1]

        restored = client.post(
            f"/api/v1/characters/{character_id}/personality/traits/history/1/restore",
            headers=headers,
            json={"expected_version": 2},
        )
        assert restored.status_code == 200
        assert restored.json()["version"] == 3
        assert restored.json()["traits"]["tone_tags"] == []

        missing = client.post(
            f"/api/v1/characters/{character_id}/personality/traits/history/99/restore",
            headers=headers,
            json={"expected_version": 3},
        )
        assert missing.status_code == 409
        assert missing.json()["code"] == "personality_version_missing"


def test_neutral_calibration_apply_idempotency_failure_and_base_restore() -> None:
    client, character_id, _persona_id, app, calls = _client()
    headers = {"Origin": ORIGIN}
    body = {
        "expected_version": 1,
        "tone": "warm",
        "system_prompt": "A librarian from the moon.",
    }
    key = str(uuid4())
    with client:
        calibrated = client.post(
            f"/api/v1/characters/{character_id}/personality/calibrate",
            headers={**headers, "Idempotency-Key": key},
            json=body,
        )
        assert calibrated.status_code == 200, calibrated.text
        record = calibrated.json()
        assert record["status"] == "succeeded"
        assert record["input_tone"] == "warm"
        assert record["input_system_prompt"] == "A librarian from the moon."
        assert record["proposed_tone"] == "warm and concise"
        assert (
            record["proposed_system_prompt"] == "A calm archivist who collects stories."
        )
        assert record["applied_character_version"] == 2
        assert record["applied_base_version"] == 2
        assert record["emotion_event_id"] is not None
        assert len(calls) == 1
        assert json.loads(calls[0]) == {
            "tone": "warm",
            "system_prompt": "A librarian from the moon.",
        }
        assert app.state.emotion is not None

        repeated = client.post(
            f"/api/v1/characters/{character_id}/personality/calibrate",
            headers={**headers, "Idempotency-Key": key},
            json=body,
        )
        assert repeated.status_code == 200
        assert repeated.json()["id"] == record["id"]
        assert len(calls) == 1

        conflict = client.post(
            f"/api/v1/characters/{character_id}/personality/calibrate",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={**body, "expected_version": 1},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "character_version_conflict"

        history = client.get(
            f"/api/v1/characters/{character_id}/personality/base/history"
        )
        assert history.status_code == 200
        versions = history.json()["items"]
        assert [item["version"] for item in versions] == [2, 1]
        assert versions[0]["editor"] == "neutral_calibration"
        assert versions[0]["system_prompt"] == "A calm archivist who collects stories."
        assert versions[1]["tone"] == "concise and kind"
        assert versions[1]["system_prompt"] == "initial base"

        calibrations = client.get(
            f"/api/v1/characters/{character_id}/personality/calibrations"
        )
        assert calibrations.status_code == 200
        assert len(calibrations.json()["items"]) == 2

        restored = client.post(
            f"/api/v1/characters/{character_id}/personality/base/history/1/restore",
            headers=headers,
            json={"expected_version": 2},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["version"] == 3
        assert restored.json()["tone"] == "concise and kind"
        assert restored.json()["system_prompt"] == "initial base"

    # Invalid output is reported as failure and preserves the base.
    invalid_client, invalid_character, _persona, _app, _calls = _client(
        neutral_output="not json"
    )
    with invalid_client:
        failed = invalid_client.post(
            f"/api/v1/characters/{invalid_character}/personality/calibrate",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={
                "expected_version": 1,
                "tone": "warm",
                "system_prompt": "base",
            },
        )
        assert failed.status_code == 409
        assert failed.json()["code"] == "invalid_calibration_output"
        history = invalid_client.get(
            f"/api/v1/characters/{invalid_character}/personality/base/history"
        )
        assert [item["version"] for item in history.json()["items"]] == [1]
