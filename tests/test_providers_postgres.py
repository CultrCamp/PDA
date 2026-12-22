import asyncio
import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest
from pydantic import ValidationError

from pda_agent_runtime.provider_router import UsageRecord, compute_key_scope_hash
from pda_persistence.migrations import apply_migrations
from pda_persistence.providers import (
    PostgresProviderStore,
    ProviderCapabilitySettings,
    ProviderCapabilityView,
    ProviderConflict,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    ProviderUpdateRecord,
    STTSpeechOptions,
    TTSSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher


def test_postgres_provider_store_migration_and_constraints(tmp_path: Path) -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(_exercise(dsn, tmp_path))


async def _exercise(dsn: str, tmp_path: Path) -> None:
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        legacy = tmp_path / "v5"
        legacy.mkdir()
        for path in sorted(Path("migrations").glob("*.sql"))[:5]:
            (legacy / path.name).write_bytes(path.read_bytes())
        assert await apply_migrations(url, legacy) == [1, 2, 3, 4, 5]
        assert await apply_migrations(url, Path("migrations")) == [
            6,
            7,
            8,
            9,
        ]
        assert await apply_migrations(url, Path("migrations")) == []

        cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
        owner_id = uuid4()
        async with asyncpg.create_pool(url, min_size=1, max_size=4) as pool:
            await pool.execute("INSERT INTO owner (id) VALUES ($1)", owner_id)
            store = PostgresProviderStore(pool, cipher)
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
                        tts=TTSSpeechOptions(voice="xunanchuan_v3.1", style="calm"),
                    ),
                ),
            )
            assert created.has_secret is True
            assert created.secret_ref == "secret://provider/pg-openai"
            assert created.capabilities == ["llm", "stt", "tts", "embedding"]
            assert created.capability_models == {"llm": "compat-model-1"}
            assert created.speech_options == ProviderSpeechOptions(
                stt=STTSpeechOptions(language="zh-yue"),
                tts=TTSSpeechOptions(voice="xunanchuan_v3.1", style="calm"),
            )
            assert await store.read_secret(owner_id, created.id) == secret

            # A strict legacy probe reader must not encounter manual settings.
            raw_probe = json.loads(
                await pool.fetchval(
                    "SELECT capability FROM provider WHERE id=$1", created.id
                )
            )
            assert "settings" not in raw_probe
            legacy_settings = ProviderCapabilitySettings(
                supports_streaming=False, supports_usage_reporting=False
            )
            await pool.execute(
                "UPDATE provider SET capability=jsonb_set(capability, '{settings}', $2::jsonb) WHERE id=$1",
                created.id,
                legacy_settings.model_dump_json(),
            )
            assert await store.migrate_capability_settings() == 1
            assert await store.migrate_capability_settings() == 0
            assert (
                await store.get_provider(owner_id, created.id)
            ).capability.settings == legacy_settings
            raw_probe = json.loads(
                await pool.fetchval(
                    "SELECT capability FROM provider WHERE id=$1", created.id
                )
            )
            assert "settings" not in raw_probe

            updated_speech = await store.update_provider(
                owner_id,
                created.id,
                ProviderUpdateRecord(
                    capability_settings=ProviderCapabilitySettings(
                        supports_usage_reporting=False
                    ),
                    speech_options=ProviderSpeechOptions(
                        stt=STTSpeechOptions(language="zh-yue"),
                        tts=TTSSpeechOptions(voice="longanlingxin_v3.1"),
                    ),
                ),
            )
            assert updated_speech.speech_options.tts == TTSSpeechOptions(
                voice="longanlingxin_v3.1"
            )
            listed = await store.list_providers(owner_id)
            assert listed[0].speech_options.tts == TTSSpeechOptions(
                voice="longanlingxin_v3.1"
            )
            fetched = await store.get_provider(owner_id, created.id)
            assert fetched.speech_options.tts == TTSSpeechOptions(
                voice="longanlingxin_v3.1"
            )
            raw_voice = await pool.fetchval(
                "SELECT capability_speech_options->'tts'->>'voice' FROM provider WHERE id = $1",
                created.id,
            )
            assert raw_voice == "longanlingxin_v3.1"

            raw_cipher = await pool.fetchval(
                "SELECT secret_cipher FROM secret_ref WHERE owner_id = $1", owner_id
            )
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
            raw_models = json.loads(
                await pool.fetchval(
                    "SELECT capability_models FROM provider WHERE id=$1", created.id
                )
            )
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
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1",
            database,
        )
        await admin.execute(f"DROP DATABASE IF EXISTS {database}")
        await admin.close()


async def _exercise_temp_tables(dsn: str) -> None:
    """Run real SQL against session-local clones, without changing shared data."""
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    try:
        async with pool.acquire() as connection:
            for table in ("provider", "secret_ref", "usage_policy"):
                await connection.execute(
                    f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)"
                )
            assert (
                await connection.fetchval("SELECT count(*) FROM pg_temp.provider") == 0
            )
        store = PostgresProviderStore(pool, ChatCipher({1: b"x" * 32}, 1))
        owner = uuid4()
        created = await store.create_provider(
            owner,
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
        async with pool.acquire() as connection:
            raw = await connection.fetchval(
                "SELECT capability FROM pg_temp.provider WHERE id=$1", created.id
            )
            assert "settings" not in json.loads(raw)
            legacy = ProviderCapabilitySettings(supports_streaming=False)
            await connection.execute(
                "UPDATE pg_temp.provider SET capability=jsonb_set(capability, '{settings}', $2::jsonb) WHERE id=$1",
                created.id,
                legacy.model_dump_json(),
            )
        assert await store.migrate_capability_settings() == 1
        assert await store.migrate_capability_settings() == 0
        assert (
            await store.get_provider(owner, created.id)
        ).capability.settings.supports_streaming is False
        await store.update_provider(
            owner,
            created.id,
            ProviderUpdateRecord(
                capability_settings=ProviderCapabilitySettings(
                    supports_usage_reporting=False
                )
            ),
        )
        await store.update_capability(
            owner,
            created.id,
            ProviderCapabilityView(
                text_models=["fixture-model"], last_test_status="ok"
            ),
        )
        await store.update_provider(
            owner,
            created.id,
            ProviderUpdateRecord(capability_models={"llm": "fixture-model-2"}),
        )
        saved = await store.get_provider(owner, created.id)
        assert saved.capability.settings.supports_streaming is False
        assert saved.capability.settings.supports_usage_reporting is False
        assert saved.capability_models == {"llm": "fixture-model-2"}
        assert saved.capability.last_test_status == "ok"
        async with pool.acquire() as connection:
            raw = await connection.fetchrow(
                "SELECT capability, capability_models FROM pg_temp.provider WHERE id=$1",
                created.id,
            )
            assert "settings" not in json.loads(raw["capability"])
            assert (
                json.loads(raw["capability_models"])["settings"]["supports_streaming"]
                is False
            )
        invalid = ProviderCapabilityView().model_dump()
        invalid["settings"] = {"supports_streaming": "invalid"}
        async with pool.acquire() as connection:
            await connection.execute(
                "UPDATE pg_temp.provider SET capability=$2::jsonb, capability_models=capability_models-'settings' WHERE id=$1",
                created.id,
                json.dumps(invalid),
            )
        with pytest.raises(ValidationError):
            await store.migrate_capability_settings()
        async with pool.acquire() as connection:
            assert "settings" in json.loads(
                await connection.fetchval(
                    "SELECT capability FROM pg_temp.provider WHERE id=$1", created.id
                )
            )
    finally:
        await pool.close()


def test_postgres_provider_temp_table_compatibility() -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(_exercise_temp_tables(dsn))


def test_postgres_typecast_constraint_forward_migration(tmp_path: Path) -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(_exercise_typecast_constraint_forward_migration(dsn, tmp_path))


async def _exercise_typecast_constraint_forward_migration(
    dsn: str, tmp_path: Path
) -> None:
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        legacy = tmp_path / "v8_stale_constraint"
        legacy.mkdir()
        for path in sorted(Path("migrations").glob("*.sql"))[:8]:
            content = path.read_text(encoding="utf-8")
            if path.name == "0002_providers.sql":
                content = content.replace(
                    "'openai_compatible', 'typecast'", "'openai_compatible'"
                )
            (legacy / path.name).write_text(content, encoding="utf-8")
        assert await apply_migrations(url, legacy) == list(range(1, 9))
        connection = await asyncpg.connect(url)
        try:
            before = await connection.fetchval(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'provider_adapter_type_check'"
            )
            assert "typecast" not in before
        finally:
            await connection.close()
        assert await apply_migrations(url, Path("migrations")) == [9]
        connection = await asyncpg.connect(url)
        try:
            after = await connection.fetchval(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'provider_adapter_type_check'"
            )
            assert "typecast" in after
        finally:
            await connection.close()
    finally:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1",
            database,
        )
        await admin.execute(f"DROP DATABASE IF EXISTS {database}")
        await admin.close()
