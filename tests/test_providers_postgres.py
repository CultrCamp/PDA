import asyncio
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from pydantic import ValidationError
from sqlalchemy import cast, insert, select, text, update
from sqlalchemy.dialects.postgresql import JSONB

from pda_agent_runtime.provider_router import UsageRecord, compute_key_scope_hash
from pda_persistence.alembic_runner import apply_migrations, migration_config
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.providers import (
    DecisionProviderOptions,
    PostgresProviderStore,
    ProviderCapabilitySettings,
    ProviderCapabilityView,
    ProviderConflict,
    ProviderCreateRecord,
    ProviderQueueSettings,
    ProviderSpeechOptions,
    ProviderUpdateRecord,
    STTSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.schema import owner, provider, secret_ref
from pda_persistence.settings import ChatCipher


def test_postgres_provider_store_migration_and_constraints(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(_exercise(dsn))


async def _exercise(dsn: str) -> None:
    url = dsn
    await _upgrade_to(url, "9c31aa5d55a6")  # 0005_worker_heartbeat
    assert await apply_migrations(url, Path("migrations")) != []
    assert await apply_migrations(url, Path("migrations")) == []

    cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    owner_id = uuid4()
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresProviderStore(sessions, cipher)
        secret = "sk-pg-encrypted-secret-123"
        scope = compute_key_scope_hash("https://llm.example.test/v1", secret)

        created = await store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="pg-openai",
                adapter_type="openai_compatible",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm", "stt", "tts", "embedding"],
                capability_models={"llm": "compat-model-1"},
                api_key=secret,
                key_scope_hash=scope,
                timeout_seconds=60.0,
                is_default=True,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(mode="unlimited"),
                speech_options=ProviderSpeechOptions(
                    stt=STTSpeechOptions(language="zh-yue"),
                ),
            ),
        )
        assert created.has_secret is True
        assert created.secret_ref == "secret://provider/pg-openai"
        assert created.capabilities == ["llm", "stt", "tts", "embedding"]
        assert created.capability_models == {"llm": "compat-model-1"}
        assert created.queue == ProviderQueueSettings()
        assert created.speech_options == ProviderSpeechOptions(
            stt=STTSpeechOptions(language="zh-yue"),
        )
        assert await store.read_secret(owner_id, created.id) == secret

        # A strict legacy probe reader must not encounter manual settings.
        raw_probe = await _capability_json(sessions, created.id)
        assert "settings" not in raw_probe
        legacy_settings = ProviderCapabilitySettings(
            supports_streaming=False, supports_usage_reporting=False
        )
        async with sessions() as session, session.begin():
            await session.execute(
                update(provider)
                .where(provider.c.id == created.id)
                .values(
                    capability=text(
                        "jsonb_set(capability, '{settings}', cast(:settings as jsonb))"
                    ).bindparams(settings=legacy_settings.model_dump_json())
                )
            )
        async with sessions() as session, session.begin():
            await session.execute(
                update(provider)
                .where(provider.c.id == created.id)
                .values(capability_models=provider.c.capability_models.op("-")("queue"))
            )
        assert (
            await store.get_provider(owner_id, created.id)
        ).queue == ProviderQueueSettings()
        assert await store.migrate_capability_settings() == 1
        assert await store.migrate_capability_settings() == 0
        assert (
            await store.get_provider(owner_id, created.id)
        ).capability.settings == legacy_settings
        raw_probe = await _capability_json(sessions, created.id)
        assert "settings" not in raw_probe

        updated_speech = await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(
                capability_settings=ProviderCapabilitySettings(
                    supports_usage_reporting=False
                ),
                speech_options=ProviderSpeechOptions(
                    stt=STTSpeechOptions(language="cmn-Hans-CN"),
                ),
                queue=ProviderQueueSettings(concurrency=3, buffer_size=0),
            ),
        )
        assert updated_speech.speech_options.stt == STTSpeechOptions(
            language="cmn-Hans-CN"
        )
        listed = await store.list_providers(owner_id)
        assert listed[0].speech_options.stt == STTSpeechOptions(language="cmn-Hans-CN")
        fetched = await store.get_provider(owner_id, created.id)
        assert fetched.speech_options.stt == STTSpeechOptions(language="cmn-Hans-CN")
        assert fetched.queue == ProviderQueueSettings(concurrency=3, buffer_size=0)
        assert fetched.capability_models == {"llm": "compat-model-1"}
        patched_queue = await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(queue=ProviderQueueSettings(buffer_size=6)),
        )
        assert patched_queue.queue == ProviderQueueSettings(
            concurrency=3, buffer_size=6
        )
        assert patched_queue.capability.settings == legacy_settings
        async with sessions() as session:
            raw_language = (
                await session.execute(
                    select(
                        provider.c.capability_speech_options["stt"]["language"].astext
                    ).where(provider.c.id == created.id)
                )
            ).scalar_one()
            assert raw_language == "cmn-Hans-CN"

            raw_cipher = (
                await session.execute(
                    select(secret_ref.c.secret_cipher).where(
                        secret_ref.c.owner_id == owner_id
                    )
                )
            ).scalar_one()
            assert secret.encode() not in bytes(raw_cipher)

        with pytest.raises(ProviderConflict) as exc_info:
            await store.create_provider(
                owner_id,
                ProviderCreateRecord(
                    provider_key="pg-openai-dup",
                    adapter_type="openai_compatible",
                    endpoint="https://llm.example.test/v1",
                    capabilities=["llm"],
                    capability_models={},
                    api_key=secret,
                    key_scope_hash=scope,
                    timeout_seconds=60.0,
                    is_default=False,
                    enabled=True,
                    allow_fallback=True,
                    fallback_order=1,
                    usage_policy=UsagePolicyConfig(mode="unlimited"),
                ),
            )
        assert exc_info.value.code == "duplicate_key_scope"

        updated_cap = await store.update_capability(
            owner_id,
            created.id,
            ProviderCapabilityView(
                text_models=["compat-model-1"],
                supports_streaming=True,
                supports_remote_cancel=False,
                supports_usage_reporting=True,
                last_tested_at=datetime.now(UTC),
                last_test_status="ok",
                last_test_latency_ms=42,
            ),
        )
        assert updated_cap.capability.text_models == ["compat-model-1"]
        assert updated_cap.capability.settings.supports_usage_reporting is False
        assert updated_cap.capability.settings.supports_streaming is False
        # Independent partial changes use the row-locked current state.
        await asyncio.gather(
            store.update_provider(
                owner_id,
                created.id,
                ProviderUpdateRecord(
                    capability_settings=ProviderCapabilitySettings(
                        supports_usage_reporting=True
                    )
                ),
            ),
            store.update_provider(
                owner_id, created.id, ProviderUpdateRecord(timeout_seconds=20)
            ),
        )
        partial = await store.get_provider(owner_id, created.id)
        assert partial.capability.settings.supports_streaming is False
        assert partial.capability.settings.supports_usage_reporting is True
        assert partial.timeout_seconds == 20
        raw_models = await _capability_models_json(sessions, created.id)
        assert raw_models["models"]["llm"] == "compat-model-1"
        assert raw_models["settings"]["supports_streaming"] is False
        await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(
                capability_settings=ProviderCapabilitySettings(
                    supports_usage_reporting=False
                )
            ),
        )
        assert (
            await store.get_provider(owner_id, created.id)
        ).capability.settings.supports_usage_reporting is False

        await store.record_usage(
            owner_id,
            UsageRecord(
                provider_id=created.id,
                provider_key="pg-openai",
                request_id=uuid4(),
                model="compat-model-1",
                outcome="succeeded",
                error_code=None,
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
                measured=True,
                latency_ms=350,
                ttft_ms=80,
                estimated_cost=0.002,
                currency="USD",
                soft_limit_warning=False,
                occurred_at=datetime.now(UTC),
            ),
        )
        summary = await store.usage_summary(owner_id)
        assert summary.total_requests == 1
        assert summary.succeeded_count == 1
        assert summary.measured_tokens == 30
        day_tokens = await store.windowed_usage(
            owner_id, created.id, metric="tokens", window="day"
        )
        assert day_tokens == 30.0
    finally:
        await engine.dispose()


def test_postgres_decision_provider_persistence_and_constraints(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_decision_provider(postgres_dsn))


async def _exercise_decision_provider(dsn: str) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
        store = PostgresProviderStore(sessions, cipher)
        owner_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        created = await store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="pg-decision",
                adapter_type="rest_decisions_v1",
                endpoint="https://decisions.example.test",
                capabilities=["decision"],
                capability_models={},
                api_key="decision-secret",
                key_scope_hash=None,
                timeout_seconds=2.0,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(mode="unlimited"),
                decision_options=DecisionProviderOptions(
                    path="/v1/decisions",
                    health_path="/healthz",
                    evaluate_mode="record",
                    auth_type="service_token",
                    fallback_strategy="fail_fast",
                ),
            ),
        )
        assert created.capabilities == ["decision"]
        assert created.decision_options == DecisionProviderOptions(
            path="/v1/decisions",
            health_path="/healthz",
            evaluate_mode="record",
            auth_type="service_token",
            fallback_strategy="fail_fast",
        )
        raw_models = await _capability_models_json(sessions, created.id)
        assert raw_models["decision"]["path"] == "/v1/decisions"
        assert raw_models["decision"]["health_path"] == "/healthz"
        assert await store.read_secret(owner_id, created.id) == "decision-secret"

        updated = await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(
                decision_options=DecisionProviderOptions(
                    path="/v1/decisions",
                    health_path="/readyz",
                    evaluate_mode="evaluate",
                    auth_type="none",
                    fallback_strategy="secondary_provider",
                    secondary_provider_key="pg-decision-secondary",
                ),
                queue=ProviderQueueSettings(concurrency=2, buffer_size=3),
            ),
        )
        assert updated.decision_options is not None
        assert updated.decision_options.health_path == "/readyz"
        assert updated.decision_options.auth_type == "none"
        assert updated.decision_options.secondary_provider_key == (
            "pg-decision-secondary"
        )
        assert updated.queue == ProviderQueueSettings(concurrency=2, buffer_size=3)
        listed = await store.list_providers(owner_id)
        assert listed[0].decision_options == updated.decision_options
    finally:
        await engine.dispose()


async def _capability_json(sessions, provider_id) -> dict:
    async with sessions() as session:
        raw = (
            await session.execute(
                select(provider.c.capability).where(provider.c.id == provider_id)
            )
        ).scalar_one()
    return raw if isinstance(raw, dict) else json.loads(raw)


async def _capability_models_json(sessions, provider_id) -> dict:
    async with sessions() as session:
        raw = (
            await session.execute(
                select(provider.c.capability_models).where(provider.c.id == provider_id)
            )
        ).scalar_one()
    return raw if isinstance(raw, dict) else json.loads(raw)


async def _upgrade_to(url: str, revision: str) -> None:
    engine = create_engine(url, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, revision)

            await connection.run_sync(upgrade)
            await connection.commit()
    finally:
        await engine.dispose()


async def _exercise_temp_tables(dsn: str) -> None:
    """Exercise the provider repair and update paths on a real migrated schema."""
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresProviderStore(sessions, ChatCipher({1: b"x" * 32}, 1))
        owner_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        created = await store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="sql-fixture",
                adapter_type="openai_compatible",
                endpoint="https://fixture.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "fixture-model"},
                api_key=None,
                key_scope_hash=None,
                timeout_seconds=30,
                is_default=True,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(mode="unlimited"),
            ),
        )
        raw = await _capability_json(sessions, created.id)
        assert "settings" not in raw
        legacy = ProviderCapabilitySettings(supports_streaming=False)
        async with sessions() as session, session.begin():
            await session.execute(
                update(provider)
                .where(provider.c.id == created.id)
                .values(
                    capability=text(
                        "jsonb_set(capability, '{settings}', cast(:settings as jsonb))"
                    ).bindparams(settings=legacy.model_dump_json())
                )
            )
        assert await store.migrate_capability_settings() == 1
        assert await store.migrate_capability_settings() == 0
        assert (
            await store.get_provider(owner_id, created.id)
        ).capability.settings.supports_streaming is False
        await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(
                capability_settings=ProviderCapabilitySettings(
                    supports_usage_reporting=False
                )
            ),
        )
        await store.update_capability(
            owner_id,
            created.id,
            ProviderCapabilityView(
                text_models=["fixture-model"], last_test_status="ok"
            ),
        )
        await store.update_provider(
            owner_id,
            created.id,
            ProviderUpdateRecord(capability_models={"llm": "fixture-model-2"}),
        )
        saved = await store.get_provider(owner_id, created.id)
        assert saved.capability.settings.supports_streaming is False
        assert saved.capability.settings.supports_usage_reporting is False
        assert saved.capability_models == {"llm": "fixture-model-2"}
        assert saved.capability.last_test_status == "ok"
        raw = await _capability_json(sessions, created.id)
        assert "settings" not in raw
        models_raw = await _capability_models_json(sessions, created.id)
        assert models_raw["settings"]["supports_streaming"] is False
        invalid = ProviderCapabilityView().model_dump()
        invalid["settings"] = {"supports_streaming": "invalid"}
        async with sessions() as session, session.begin():
            await session.execute(
                update(provider)
                .where(provider.c.id == created.id)
                .values(
                    capability=invalid,
                    capability_models=cast(provider.c.capability_models, JSONB).op("-")(
                        "settings"
                    ),
                )
            )
        with pytest.raises(ValidationError):
            await store.migrate_capability_settings()
        raw = await _capability_json(sessions, created.id)
        assert "settings" in raw
    finally:
        await engine.dispose()


def test_postgres_provider_temp_table_compatibility(postgres_dsn: str) -> None:
    asyncio.run(_exercise_temp_tables(postgres_dsn))


def test_postgres_typecast_constraint_forward_migration(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(_exercise_typecast_constraint_forward_migration(dsn))


async def _exercise_typecast_constraint_forward_migration(dsn: str) -> None:
    url = dsn
    # Build the schema up to the revision before the typecast constraint repair,
    # then simulate a database whose stored constraint still lacks 'typecast'.
    await _upgrade_to(url, "f5a3ba302cb4")  # 0008_emotion
    engine = create_engine(url, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE provider DROP CONSTRAINT provider_adapter_type_check")
            )
            await connection.execute(
                text(
                    "ALTER TABLE provider ADD CONSTRAINT provider_adapter_type_check "
                    "CHECK (adapter_type IN ('openai_compatible'))"
                )
            )
        async with engine.connect() as connection:
            before = (
                await connection.execute(
                    text(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conname = 'provider_adapter_type_check'"
                    )
                )
            ).scalar_one()
        assert "typecast" not in before
    finally:
        await engine.dispose()
    assert await apply_migrations(url, Path("migrations")) != []
    engine = create_engine(url, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.connect() as connection:
            after = (
                await connection.execute(
                    text(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conname = 'provider_adapter_type_check'"
                    )
                )
            ).scalar_one()
        assert "typecast" in after
    finally:
        await engine.dispose()
