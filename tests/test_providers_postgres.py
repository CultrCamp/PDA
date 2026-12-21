import asyncio
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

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
            10,
            11,
            12,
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
