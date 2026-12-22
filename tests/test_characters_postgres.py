import asyncio
import os
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from pda_api.main import create_app
from pda_persistence.character_store import PostgresCharacters
from pda_persistence.characters import CharacterCreate, ModelUpdate
from pda_persistence.chat import ChatConflict, ChatMissing
from pda_persistence.migrations import apply_migrations
from pda_persistence.postgres import PostgresChat
from pda_persistence.settings import ChatCipher


def test_character_registration_mapping_restart_and_model_update():
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated synthetic test service")
    asyncio.run(exercise(dsn))


async def exercise(dsn):
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    await admin.execute(f"CREATE DATABASE {database}")
    url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
    try:
        await apply_migrations(url, Path("migrations"))
        owner_id = uuid4()
        cipher = ChatCipher({1: b"x" * 32}, 1)
        async with asyncpg.create_pool(url, min_size=1, max_size=8) as pool:
            await pool.execute("INSERT INTO owner(id) VALUES($1)", owner_id)
            chat = PostgresChat(pool, cipher)
            legacy = await chat.ensure_owner_conversation(owner_id)
            turn = await chat.submit(owner_id, uuid4(), "Synthetic experience", uuid4())
            await chat.cancel(owner_id, turn.id)
            messages = await chat.messages(owner_id, 0, 50)
            source_id = uuid4()
            await pool.execute(
                """INSERT INTO provider(id,owner_id,kind,provider_key,adapter_type,endpoint,capabilities)
                VALUES($1,$2,'tts','synthetic-source','openai_compatible','https://synthetic.invalid',ARRAY['tts'])""",
                source_id,
                owner_id,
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
            mapping_audit = await pool.fetch(
                "SELECT * FROM auth_audit WHERE trace_id=$1", mapping_trace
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
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await pool.execute(
                    "UPDATE conversation SET character_id=$1 WHERE id=$2",
                    inactive.id,
                    legacy.id,
                )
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
        # A new pool/store, as on process restart, reads the same active aggregate.
        async with asyncpg.create_pool(url) as pool:
            chat = PostgresChat(pool, cipher)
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
                conversation.character["live2d"]["rig_path"]
                == "/models/iruka/renamed.json"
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
                    updated_claim is not None
                    and updated_claim.tone == "Warm and precise"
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
                personality_audits = await pool.fetch(
                    "SELECT * FROM auth_audit WHERE event='character.personality_updated'"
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
                voice_audits = await pool.fetch(
                    "SELECT * FROM auth_audit WHERE event='character.voice_updated'"
                )
                assert len(voice_audits) == 1
                assert all(
                    "synthetic-next" not in str(dict(event)) for event in voice_audits
                )
    finally:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1",
            database,
        )
        await admin.execute(f"DROP DATABASE {database}")


def test_character_activation_switches_single_active_character():
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated synthetic test service")
    asyncio.run(exercise_activation(dsn))


async def exercise_activation(dsn):
    database = f"pda_activate_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    await admin.execute(f"CREATE DATABASE {database}")
    url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
    try:
        await apply_migrations(url, Path("migrations"))
        owner_id = uuid4()
        cipher = ChatCipher({1: b"x" * 32}, 1)
        async with asyncpg.create_pool(url, min_size=1, max_size=4) as pool:
            await pool.execute("INSERT INTO owner(id) VALUES($1)", owner_id)
            chat = PostgresChat(pool, cipher)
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
            switched = await store.activate(owner_id, second.id)
            assert switched.id == second.id
            assert (await store.active(owner_id)).id == second.id
            active_conversation = await chat.active(owner_id)
            assert active_conversation.character_id == second.id
            assert active_conversation.persona_id == second.persona_id
            # Exactly one active conversation row exists.
            active_count = await pool.fetchval(
                "SELECT count(*) FROM conversation WHERE owner_id=$1 AND active",
                owner_id,
            )
            assert active_count == 1
            # Re-activating the already active character is a no-op.
            again = await store.activate(owner_id, second.id)
            assert again.id == second.id
            # Switching is rejected while the active conversation has a pending job.
            await chat.submit(owner_id, uuid4(), "Pending activation", uuid4())
            with pytest.raises(ChatConflict, match="conversation_busy"):
                await store.activate(owner_id, first.id)
            assert (await store.active(owner_id)).id == second.id
            claim = await chat.claim(owner_id, uuid4())
            assert claim is not None
            await chat.finish(claim, "chat.failed", code="test_completed")
            # After the turn finishes the switch succeeds.
            back = await store.activate(owner_id, first.id)
            assert back.id == first.id
            assert (await chat.active(owner_id)).character_id == first.id
            # Unknown character is rejected.
            with pytest.raises(ChatMissing):
                await store.activate(owner_id, uuid4())
    finally:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1",
            database,
        )
        await admin.execute(f"DROP DATABASE {database}")
        await admin.close()
