import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy import event, insert, select, update
from sqlalchemy.exc import IntegrityError

from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_api.character_card import CharacterCardService
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.character_store import PostgresCharacters
from pda_persistence.characters import (
    CharacterActivate,
    CharacterCreate,
    ModelUpdate,
)
from pda_persistence.chat import ChatConflict, ChatMissing
from pda_persistence.db import (
    create_engine,
    create_sessionmaker,
    is_foreign_key_violation,
)
from pda_persistence.postgres import PostgresChat
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.schema import auth_audit, owner, provider
from pda_persistence.schema import conversation as conversation_table
from pda_persistence.settings import ChatCipher


def test_character_registration_mapping_restart_and_model_update(postgres_dsn: str):
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


async def exercise(dsn):
    url = dsn
    await apply_migrations(url, Path("migrations"))
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(url, pool_size=8, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        legacy = await chat.ensure_owner_conversation(owner_id)
        turn = await chat.submit(owner_id, uuid4(), "Synthetic experience", uuid4())
        await chat.cancel(owner_id, turn.id)
        messages = await chat.messages(owner_id, 0, 50)
        source_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(
                insert(provider).values(
                    id=source_id,
                    owner_id=owner_id,
                    kind="tts",
                    provider_key="synthetic-source",
                    adapter_type="openai_compatible",
                    endpoint="https://synthetic.invalid",
                    capabilities=["tts"],
                )
            )
        store = PostgresCharacters(chat)
        with pytest.raises(ChatConflict, match="character_mapping_required"):
            await store.active(owner_id)
        inactive = await store.create(
            owner_id,
            CharacterCreate(
                name="Inactive",
                model_id="iruka",
                provider_id=source_id,
                voice="synthetic",
            ),
        )
        with pytest.raises(ChatConflict, match="character_mapping_required"):
            await store.active(owner_id)
        with pytest.raises(ChatConflict, match="legacy_personality_mismatch"):
            await store.create(
                owner_id,
                CharacterCreate(
                    name="Wrong",
                    model_id="iruka",
                    tone="changed",
                    legacy_persona_id=legacy.persona_id,
                ),
            )
        mapping_key, mapping_trace = uuid4(), uuid4()
        mapping_body = CharacterCreate(
            name="Main character",
            system_prompt="A librarian from the moon. Background: collects stories.",
            model_id="hanaka-haru",
            provider_id=source_id,
            voice="synthetic",
            legacy_persona_id=legacy.persona_id,
        )
        active = await store.create(
            owner_id,
            mapping_body,
            idempotency_key=mapping_key,
            trace_id=mapping_trace,
        )
        repeated = await asyncio.gather(
            *[
                store.create(owner_id, mapping_body, idempotency_key=mapping_key)
                for _ in range(3)
            ]
        )
        assert all(item.id == active.id for item in repeated)
        assert len(await store.list(owner_id)) == 2
        with pytest.raises(ChatConflict, match="character_request_conflict"):
            await store.create(
                owner_id,
                mapping_body.model_copy(update={"name": "Changed"}),
                idempotency_key=mapping_key,
            )
        async with sessions() as session:
            mapping_audit = (
                (
                    await session.execute(
                        select(auth_audit).where(auth_audit.c.trace_id == mapping_trace)
                    )
                )
                .mappings()
                .all()
            )
        assert len(mapping_audit) == 1
        assert "librarian" not in str(dict(mapping_audit[0]))
        assert mapping_audit[0]["event"] == "character.mapped"
        assert mapping_audit[0]["actor_id"] == owner_id
        assert mapping_audit[0]["target_id"] == str(active.id)
        assert active.voice.provider_id == inactive.voice.provider_id == source_id
        assert (
            active.personality.system_prompt
            == "A librarian from the moon. Background: collects stories."
        )
        assert active.persona_id == legacy.persona_id
        assert await chat.messages(owner_id, 0, 50) == messages
        with pytest.raises(ChatConflict, match="persona_already_bound"):
            await store.create(
                owner_id,
                CharacterCreate(
                    name="Duplicate",
                    model_id="iruka",
                    legacy_persona_id=legacy.persona_id,
                ),
            )
        # Storage rejects a cross-character persona even if bypassing HTTP validation.
        with pytest.raises(IntegrityError) as rejected:
            async with sessions() as session, session.begin():
                await session.execute(
                    update(conversation_table)
                    .where(conversation_table.c.id == legacy.id)
                    .values(character_id=inactive.id)
                )
        assert is_foreign_key_violation(rejected.value)
        custom = await store.create(
            owner_id,
            CharacterCreate(
                name="Custom pack",
                model_id="custom-pack-01",
                rig_path="/models/custom-pack-01/rig.json",
            ),
        )
        assert custom.live2d.model_id == "custom-pack-01"
        assert custom.live2d.rig_path == "/models/custom-pack-01/rig.json"
        baek = await store.create(
            owner_id,
            CharacterCreate(name="Baek Sundeok", model_id="baek-sundeok"),
        )
        assert baek.live2d.model_id == "baek-sundeok"
        assert baek.live2d.rig_path == "/models/baek-sundeok/rig.json"
        updated = await store.update_model(
            owner_id,
            active.id,
            ModelUpdate(
                expected_version=1,
                model_id="iruka",
                rig_path="/models/iruka/renamed.json",
            ),
        )
        assert updated.id == active.id and updated.version == 2
        assert updated.persona_id == active.persona_id
        assert updated.personality.system_prompt == active.personality.system_prompt
        with pytest.raises(ChatConflict, match="character_version_conflict"):
            await store.update_model(
                owner_id,
                active.id,
                ModelUpdate(
                    expected_version=1,
                    model_id="iruka",
                    rig_path="/models/iruka/rig.json",
                ),
            )
        turn = await chat.submit(owner_id, uuid4(), "Pending synthetic", uuid4())
        with pytest.raises(ChatConflict, match="conversation_busy"):
            await store.update_model(
                owner_id,
                active.id,
                ModelUpdate(
                    expected_version=2,
                    model_id="iruka",
                    rig_path="/models/iruka/rig.json",
                ),
            )
        claim = await chat.claim(owner_id, uuid4())
        assert (
            claim is not None
            and claim.system_prompt == active.personality.system_prompt
        )
        await chat.finish(claim, "chat.failed", code="test_completed")
        with pytest.raises(ChatMissing):
            await store.get(uuid4(), active.id)
    finally:
        await engine.dispose()
    # A new engine/store, as on process restart, reads the same active aggregate.
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        chat = PostgresChat(sessions, cipher)
        store = PostgresCharacters(chat)
        assert (await store.active(owner_id)) == updated
        assert (
            (await store.active(owner_id)).personality.system_prompt
            == "A librarian from the moon. Background: collects stories."
        )
        conversation = await chat.active(owner_id)
        assert conversation.id == legacy.id
        assert conversation.character_id == updated.id
        assert conversation.bundle_version == 2
        assert conversation.character is not None
        assert (
            conversation.character["live2d"]["rig_path"] == "/models/iruka/renamed.json"
        )
        assert len(await store.list(owner_id)) == 4

        async def authorize(request):
            return owner_id

        app = create_app(authorize=authorize, origin="http://testserver")
        app.state.characters = store
        app.state.chat = chat
        # ASGI client stays on the same loop as the PostgreSQL pool.
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get("/api/v1/characters/active")).json()[
                "version"
            ] == 2
            assert len((await client.get("/api/v1/characters")).json()) == 4
            assert (await client.get(f"/api/v1/characters/{active.id}")).json()[
                "id"
            ] == str(active.id)
            registration_headers = {
                "Origin": "http://testserver",
                "Idempotency-Key": str(uuid4()),
            }
            result = await client.post(
                "/api/v1/characters",
                headers=registration_headers,
                json={"name": "Third", "model_id": "iruka"},
            )
            retry = await client.post(
                "/api/v1/characters",
                headers=registration_headers,
                json={"name": "Third", "model_id": "iruka"},
            )
            assert retry.status_code == 201 and retry.json() == result.json()
            mismatch = await client.post(
                "/api/v1/characters",
                headers=registration_headers,
                json={"name": "Fourth", "model_id": "iruka"},
            )
            assert (
                mismatch.status_code == 409
                and mismatch.json()["code"] == "character_request_conflict"
            )
            assert len((await client.get("/api/v1/characters")).json()) == 5
            assert result.status_code == 201
            assert "secret" not in result.text
            assert result.json()["personality"]["system_prompt"] == ""
            assert (await client.get("/api/v1/conversations/active")).json()[
                "bundle_version"
            ] == 2
            before_edit_messages = await chat.messages(owner_id, 0, 50)
            edit_body = {
                "expected_version": 2,
                "tone": "Warm and precise",
                "system_prompt": "A travelling archivist who protects forgotten stories.",
            }
            changed = await client.patch(
                f"/api/v1/characters/{active.id}/personality",
                headers={"Origin": "http://testserver"},
                json=edit_body,
            )
            assert changed.status_code == 200
            assert (
                changed.json()["id"] == str(active.id)
                and changed.json()["version"] == 3
            )
            assert changed.json()["personality"]["tone"] == "Warm and precise"
            assert (
                changed.json()["personality"]["system_prompt"]
                == edit_body["system_prompt"]
            )
            repeated_edit = await client.patch(
                f"/api/v1/characters/{active.id}/personality",
                headers={"Origin": "http://testserver"},
                json=edit_body,
            )
            assert repeated_edit.json() == changed.json()
            conflict_edit = await client.patch(
                f"/api/v1/characters/{active.id}/personality",
                headers={"Origin": "http://testserver"},
                json={**edit_body, "tone": "Stale change"},
            )
            assert conflict_edit.status_code == 409
            assert await chat.messages(owner_id, 0, 50) == before_edit_messages
            unchanged = await store.get(owner_id, inactive.id)
            assert (
                unchanged.personality.tone == "concise and kind"
                and unchanged.personality.system_prompt == ""
            )
            await chat.submit(owner_id, uuid4(), "After personality edit", uuid4())
            updated_claim = await chat.claim(owner_id, uuid4())
            assert (
                updated_claim is not None and updated_claim.tone == "Warm and precise"
            )
            assert updated_claim.system_prompt == edit_body["system_prompt"]
            busy_edit = await client.patch(
                f"/api/v1/characters/{active.id}/personality",
                headers={"Origin": "http://testserver"},
                json={**edit_body, "expected_version": 3},
            )
            assert (
                busy_edit.status_code == 409
                and busy_edit.json()["code"] == "conversation_busy"
            )
            await chat.finish(updated_claim, "chat.failed", code="test_completed")
            cleared = await client.patch(
                f"/api/v1/characters/{active.id}/personality",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 3,
                    "tone": "Warm and precise",
                    "system_prompt": "",
                },
            )
            assert cleared.status_code == 200 and cleared.json()["version"] == 4
            assert cleared.json()["personality"]["system_prompt"] == ""
            assert (await chat.active(owner_id)).bundle_version == 4
            async with sessions() as session:
                personality_audits = (
                    (
                        await session.execute(
                            select(auth_audit).where(
                                auth_audit.c.event == "character.personality_updated"
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            assert len(personality_audits) == 2
            assert all(
                "archivist" not in str(dict(event)) for event in personality_audits
            )
            voice_body = {
                "expected_version": 4,
                "provider_id": str(source_id),
                "voice": "synthetic-next",
                "style": "warm",
            }
            changed_voice = await client.patch(
                f"/api/v1/characters/{active.id}/voice",
                headers={"Origin": "http://testserver"},
                json=voice_body,
            )
            assert changed_voice.status_code == 200
            assert changed_voice.json()["version"] == 5
            assert changed_voice.json()["voice"]["provider_id"] == str(source_id)
            assert changed_voice.json()["voice"]["voice"] == "synthetic-next"
            assert changed_voice.json()["voice"]["style"] == "warm"
            repeated_voice = await client.patch(
                f"/api/v1/characters/{active.id}/voice",
                headers={"Origin": "http://testserver"},
                json=voice_body,
            )
            assert repeated_voice.json() == changed_voice.json()
            await chat.submit(owner_id, uuid4(), "After voice edit", uuid4())
            busy_voice = await client.patch(
                f"/api/v1/characters/{active.id}/voice",
                headers={"Origin": "http://testserver"},
                json={**voice_body, "expected_version": 5, "style": "calm"},
            )
            assert busy_voice.status_code == 409
            assert busy_voice.json()["code"] == "conversation_busy"
            voice_claim = await chat.claim(owner_id, uuid4())
            assert voice_claim is not None
            await chat.finish(voice_claim, "chat.failed", code="test_completed")
            async with sessions() as session:
                voice_audits = (
                    (
                        await session.execute(
                            select(auth_audit).where(
                                auth_audit.c.event == "character.voice_updated"
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            assert len(voice_audits) == 1
            assert all(
                "synthetic-next" not in str(dict(event)) for event in voice_audits
            )
    finally:
        await engine.dispose()


def test_character_activation_switches_single_active_character(postgres_dsn: str):
    dsn = postgres_dsn
    asyncio.run(exercise_activation(dsn))


async def exercise_activation(dsn):
    url = dsn
    await apply_migrations(url, Path("migrations"))
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        legacy = await chat.ensure_owner_conversation(owner_id)
        store = PostgresCharacters(chat)
        first = await store.create(
            owner_id,
            CharacterCreate(
                name="First",
                model_id="iruka",
                legacy_persona_id=legacy.persona_id,
                tone="concise and kind",
            ),
        )
        second = await store.create(
            owner_id,
            CharacterCreate(name="Second", model_id="hanaka-haru"),
        )
        assert (await store.active(owner_id)).id == first.id
        # Switching rebinds the single active conversation to the target character.
        switched = await store.activate(
            owner_id,
            second.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
            trace_id=uuid4(),
        )
        assert switched.character.id == second.id
        assert (await store.active(owner_id)).id == second.id
        active_conversation = await chat.active(owner_id)
        assert active_conversation.character_id == second.id
        assert active_conversation.persona_id == second.persona_id
        # Exactly one active conversation row exists.
        async with sessions() as session:
            active_count = (
                await session.execute(
                    select(conversation_table.c.id).where(
                        conversation_table.c.owner_id == owner_id,
                        conversation_table.c.active.is_(True),
                    )
                )
            ).all()
        assert len(active_count) == 1
        # Re-activating the already active character is a no-op.
        again = await store.activate(
            owner_id,
            second.id,
            CharacterActivate(expected_version=2, expected_epoch=2),
            idempotency_key=uuid4(),
        )
        assert again.character.id == second.id
        assert again.active.epoch == 2
        # Switching while the active conversation has a pending job cancels it
        # instead of rejecting the switch.
        pending = await chat.submit(owner_id, uuid4(), "Pending activation", uuid4())
        back = await store.activate(
            owner_id,
            first.id,
            CharacterActivate(expected_version=2, expected_epoch=2),
            idempotency_key=uuid4(),
        )
        assert back.character.id == first.id
        assert (await chat.active(owner_id)).character_id == first.id
        cancelled = await chat.cancel(owner_id, pending.id)
        assert cancelled.state == "cancelled"
        # Unknown character is rejected.
        with pytest.raises(ChatMissing):
            await store.activate(
                owner_id,
                uuid4(),
                CharacterActivate(expected_version=3, expected_epoch=3),
                idempotency_key=uuid4(),
            )
    finally:
        await engine.dispose()


def test_character_list_uses_single_join_query(postgres_dsn: str) -> None:
    asyncio.run(_exercise_list_query_count(postgres_dsn))


async def _exercise_list_query_count(dsn: str) -> None:
    url = dsn
    await apply_migrations(url, Path("migrations"))
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        await chat.ensure_owner_conversation(owner_id)
        store = PostgresCharacters(chat)
        await store.create(owner_id, CharacterCreate(name="First", model_id="iruka"))
        await store.create(
            owner_id, CharacterCreate(name="Second", model_id="hanaka-haru")
        )
        statements: list[str] = []

        def record(_conn, _cursor, statement, *_args, **_kwargs) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            listed = await store.list(owner_id)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record)
        assert len(listed) == 2
        assert len(statements) == 1
        assert "JOIN persona" in statements[0]
    finally:
        await engine.dispose()


def test_character_voice_style_description_persistence_and_patch_rules(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_voice_style_description(postgres_dsn, tmp_path))


async def _exercise_voice_style_description(dsn: str, tmp_path: Path) -> None:
    url = dsn
    await apply_migrations(url, Path("migrations"))
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        await chat.ensure_owner_conversation(owner_id)
        store = PostgresCharacters(chat)

        # Existing/omitted values stay NULL and load as None.
        legacy = await store.create(
            owner_id, CharacterCreate(name="Legacy", model_id="iruka")
        )
        assert legacy.voice.voice_style_description is None

        # The description is stored even without a TTS provider binding.
        created = await store.create(
            owner_id,
            CharacterCreate(
                name="Described",
                model_id="iruka",
                voice_style_description="  A calm, low voice.  ",
            ),
        )
        assert created.voice.provider_id is None
        assert created.voice.voice_style_description == "A calm, low voice."
        assert (
            await store.get(owner_id, created.id)
        ).voice.voice_style_description == "A calm, low voice."

        async def authorize(_request):
            return owner_id

        app = create_app(authorize=authorize, origin="http://testserver")
        app.state.characters = store
        app.state.chat = chat
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            registration = await client.post(
                "/api/v1/characters",
                headers={
                    "Origin": "http://testserver",
                    "Idempotency-Key": str(uuid4()),
                },
                json={
                    "name": "HTTP described",
                    "model_id": "iruka",
                    "voice_style_description": "A gentle, clear voice.",
                },
            )
            assert registration.status_code == 201
            assert (
                registration.json()["voice"]["voice_style_description"]
                == "A gentle, clear voice."
            )
            assert registration.json()["voice"]["provider_id"] is None

            personality = await client.patch(
                f"/api/v1/characters/{created.id}/personality",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 1,
                    "tone": "Warm and precise",
                    "system_prompt": "",
                    "voice_style_description": "A brighter, warmer voice.",
                },
            )
            assert personality.status_code == 200
            assert personality.json()["version"] == 2
            assert (
                personality.json()["voice"]["voice_style_description"]
                == "A brighter, warmer voice."
            )

            # Omitting the field preserves the saved value.
            preserved = await client.patch(
                f"/api/v1/characters/{created.id}/personality",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 2,
                    "tone": "Warm and precise",
                    "system_prompt": "",
                },
            )
            assert preserved.status_code == 200
            assert preserved.json()["version"] == 3
            assert (
                preserved.json()["voice"]["voice_style_description"]
                == "A brighter, warmer voice."
            )

            # Explicit null clears it.
            cleared = await client.patch(
                f"/api/v1/characters/{created.id}/personality",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 3,
                    "tone": "Warm and precise",
                    "system_prompt": "",
                    "voice_style_description": None,
                },
            )
            assert cleared.status_code == 200
            assert cleared.json()["version"] == 4
            assert cleared.json()["voice"]["voice_style_description"] is None

            voice_set = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 4,
                    "provider_id": None,
                    "voice": None,
                    "style": None,
                    "voice_style_description": "A soft, breathy voice.",
                },
            )
            assert voice_set.status_code == 200
            assert voice_set.json()["version"] == 5
            assert (
                voice_set.json()["voice"]["voice_style_description"]
                == "A soft, breathy voice."
            )

            # Omitting the field on /voice preserves the saved value.
            voice_preserved = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 5,
                    "provider_id": None,
                    "voice": None,
                    "style": None,
                },
            )
            assert voice_preserved.status_code == 200
            assert voice_preserved.json()["version"] == 6
            assert (
                voice_preserved.json()["voice"]["voice_style_description"]
                == "A soft, breathy voice."
            )

            voice_cleared = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json={
                    "expected_version": 6,
                    "provider_id": None,
                    "voice": None,
                    "style": None,
                    "voice_style_description": None,
                },
            )
            assert voice_cleared.status_code == 200
            assert voice_cleared.json()["version"] == 7
            assert voice_cleared.json()["voice"]["voice_style_description"] is None

            voice_body = {
                "expected_version": 7,
                "provider_id": None,
                "voice": None,
                "style": None,
                "voice_style_description": "A clear, steady voice.",
            }
            voice_final = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json=voice_body,
            )
            assert voice_final.status_code == 200
            assert voice_final.json()["version"] == 8
            replay = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json=voice_body,
            )
            assert replay.json() == voice_final.json()
            mismatch = await client.patch(
                f"/api/v1/characters/{created.id}/voice",
                headers={"Origin": "http://testserver"},
                json={**voice_body, "voice_style_description": "Different voice."},
            )
            assert mismatch.status_code == 409
            assert mismatch.json()["code"] == "character_version_conflict"

            # A failed card-fill leaves saved tone and description untouched.
            provider_store = InMemoryProviderStore(_cipher())
            endpoint = "https://llm.example.test/v1"
            secret = "sk-synthetic"
            await provider_store.create_provider(
                owner_id,
                ProviderCreateRecord(
                    provider_key="neutral-llm",
                    adapter_type="openai_compatible",
                    endpoint=endpoint,
                    capabilities=["llm"],
                    capability_models={"llm": "neutral-model"},
                    api_key=secret,
                    key_scope_hash=compute_key_scope_hash(endpoint, secret),
                    timeout_seconds=10.0,
                    is_default=True,
                    enabled=True,
                    allow_fallback=False,
                    fallback_order=0,
                    usage_policy=UsagePolicyConfig(),
                ),
            )

            slot_root = tmp_path / "slots"
            slot_root.mkdir()
            before = await store.get(owner_id, created.id)
            for content in ("not-json", '{"tone": "차분한 말투"}'):
                app.state.character_card_service = CharacterCardService(
                    provider_store,
                    slot_root=slot_root,
                    transport=httpx2.MockTransport(
                        lambda _request, content=content: httpx2.Response(
                            200,
                            headers={"content-type": "text/event-stream"},
                            content=(
                                "data: "
                                + json.dumps(
                                    {"choices": [{"delta": {"content": content}}]},
                                    ensure_ascii=False,
                                )
                                + "\n\ndata: [DONE]\n\n"
                            ),
                        )
                    ),
                )
                failed = await client.post(
                    "/api/v1/characters/card-fill",
                    headers={"Origin": "http://testserver"},
                    json={"character_card": "기록관"},
                )
                assert failed.status_code == 502
                assert failed.json()["code"] == "invalid_model_output"
                after = await store.get(owner_id, created.id)
                assert after.version == before.version
                assert after.personality.tone == before.personality.tone
                assert (
                    after.voice.voice_style_description
                    == before.voice.voice_style_description
                )
    finally:
        await engine.dispose()


def _cipher() -> ChatCipher:
    return ChatCipher({1: b"x" * 32}, active_version=1)
