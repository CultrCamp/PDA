from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    InMemoryEmotionStore,
)

ORIGIN = "http://testserver"


def _client_with_emotion() -> tuple[TestClient, EmotionEngine, UUID, UUID]:
    owner_id = uuid4()
    persona_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    now = datetime(2026, 12, 22, tzinfo=UTC)
    engine = EmotionEngine(
        InMemoryEmotionStore(persona_id=persona_id, clock=lambda: now),
        clock=lambda: now,
    )
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.emotion = engine
    return TestClient(app, base_url=ORIGIN), engine, owner_id, persona_id


def test_emotion_state_requires_authentication() -> None:
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/emotion/state").status_code == 401
        assert client.get("/api/v1/emotion/events").status_code == 401
        assert client.get("/api/v1/settings/expression").status_code == 401


def test_emotion_state_and_history_round_trip() -> None:
    client, engine, _owner, persona_id = _client_with_emotion()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    with client:
        initial = client.get("/api/v1/emotion/state")
        assert initial.status_code == 200
        body = initial.json()
        assert body["persona_id"] == str(persona_id)
        assert body["emotion"]["valence"] == 0.0
        assert body["expression"]["expression"] == "neutral"
        assert body["expression_intensity"] == 0.7
        assert body["version"] == 0

        import asyncio

        asyncio.run(
            engine.apply(
                persona_id,
                uuid4(),
                EmotionProposal(
                    delta=EmotionDelta(valence=0.2, affection=0.03),
                    reason="synthetic-positive",
                ),
                source="emotion_role",
                context_ref=uuid4(),
                now=now,
            )
        )

        updated = client.get("/api/v1/emotion/state")
        assert updated.status_code == 200
        updated_body = updated.json()
        assert updated_body["version"] == 1
        assert updated_body["emotion"]["valence"] == pytest.approx(0.2)
        assert updated_body["relationship"]["affection"] == pytest.approx(0.43)
        assert updated_body["expression"]["expression"] in {
            "neutral",
            "happy",
            "focused",
            "amused",
            "sleepy",
            "shy",
            "surprised",
            "smug",
        }

        events = client.get("/api/v1/emotion/events?limit=10")
        assert events.status_code == 200
        items = events.json()["items"]
        assert len(items) == 1
        assert items[0]["source"] == "emotion_role"
        assert items[0]["reason"] == "synthetic-positive"
        assert items[0]["validated_delta"]["valence"] == pytest.approx(0.2)


def test_expression_intensity_setting_requires_same_origin_and_valid_range() -> None:
    client, _engine, _owner, _persona = _client_with_emotion()
    with client:
        current = client.get("/api/v1/settings/expression")
        assert current.status_code == 200
        assert current.json() == {"expression_intensity": 0.7}

        cross_origin = client.put(
            "/api/v1/settings/expression",
            json={"expression_intensity": 0.4},
        )
        assert cross_origin.status_code == 403

        saved = client.put(
            "/api/v1/settings/expression",
            json={"expression_intensity": 0.4},
            headers={"Origin": ORIGIN},
        )
        assert saved.status_code == 200
        assert saved.json() == {"expression_intensity": 0.4}
        assert client.get("/api/v1/settings/expression").json() == {
            "expression_intensity": 0.4
        }

        invalid = client.put(
            "/api/v1/settings/expression",
            json={"expression_intensity": 1.5},
            headers={"Origin": ORIGIN},
        )
        assert invalid.status_code == 422
        invalid_type = client.put(
            "/api/v1/settings/expression",
            json={"expression_intensity": "high"},
            headers={"Origin": ORIGIN},
        )
        assert invalid_type.status_code == 422
