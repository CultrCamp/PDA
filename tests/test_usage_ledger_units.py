"""Usage ledger billing-unit, pricing-version, and period contract tests (#41)."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import insert, select, text

from pda_agent_runtime.provider_router import UsageRecord
from pda_api.speech_usage import SpeechUsageRecord
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.providers import (
    InMemoryProviderStore,
    PostgresProviderStore,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.schema import owner, usage_ledger
from pda_persistence.settings import ChatCipher


def _policy() -> UsagePolicyConfig:
    return UsagePolicyConfig(
        mode="soft",
        metric="audio_seconds",
        window="day",
        threshold=30.0,
        currency="USD",
        version=3,
    )


def _create_record(key: str) -> ProviderCreateRecord:
    return ProviderCreateRecord(
        provider_key=key,
        adapter_type="openai_compatible",
        endpoint=f"https://{key}.example.test/v1",
        capabilities=["llm", "tts"],
        capability_models={"llm": "model-1", "tts": "tts-1"},
        api_key=None,
        key_scope_hash=None,
        timeout_seconds=30.0,
        is_default=True,
        enabled=True,
        allow_fallback=False,
        fallback_order=0,
        usage_policy=_policy(),
    )


def _token_usage(provider_id, provider_key: str, *, pricing_version: int) -> UsageRecord:
    return UsageRecord(
        provider_id=provider_id,
        provider_key=provider_key,
        request_id=uuid4(),
        model="model-1",
        outcome="succeeded",
        error_code=None,
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        measured=True,
        latency_ms=20,
        ttft_ms=10,
        estimated_cost=0.002,
        currency="USD",
        soft_limit_warning=False,
        occurred_at=datetime(2027, 1, 2, 23, 30, tzinfo=UTC),
        pricing_version=pricing_version,
        unit="tokens",
    )


def _audio_usage(
    provider_id,
    provider_key: str,
    *,
    audio_seconds: float,
    measured: bool,
    pricing_version: int,
) -> SpeechUsageRecord:
    return SpeechUsageRecord(
        provider_id=provider_id,
        provider_key=provider_key,
        request_id=uuid4(),
        model="tts-1",
        outcome="succeeded",
        error_code=None,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        measured=measured,
        latency_ms=30,
        ttft_ms=12,
        estimated_cost=None,
        currency="USD",
        soft_limit_warning=True,
        occurred_at=datetime(2027, 1, 3, 1, 0, tzinfo=UTC),
        pricing_version=pricing_version,
        unit="audio_seconds",
        audio_seconds=audio_seconds,
    )


def test_in_memory_usage_ledger_tracks_units_pricing_and_period() -> None:
    async def run() -> None:
        owner_id = uuid4()
        store = InMemoryProviderStore(ChatCipher({1: b"k" * 32}, 1))
        provider = await store.create_provider(owner_id, _create_record("unit-tts"))
        token_entry = await store.record_usage(
            owner_id, _token_usage(provider.id, provider.provider_key, pricing_version=2)
        )
        audio_entry = await store.record_usage(
            owner_id,
            _audio_usage(
                provider.id,
                provider.provider_key,
                audio_seconds=1.5,
                measured=True,
                pricing_version=3,
            ),
        )
        estimated_entry = await store.record_usage(
            owner_id,
            _audio_usage(
                provider.id,
                provider.provider_key,
                audio_seconds=0.5,
                measured=False,
                pricing_version=3,
            ),
        )

        assert token_entry.unit == "tokens"
        assert token_entry.pricing_version == 2
        assert token_entry.audio_seconds is None
        assert token_entry.period_utc == date(2027, 1, 2)
        assert audio_entry.unit == "audio_seconds"
        assert audio_entry.audio_seconds == 1.5
        assert audio_entry.pricing_version == 3
        assert audio_entry.soft_limit_warning is True
        assert estimated_entry.measured is False

        assert (
            await store.windowed_usage(
                owner_id, provider.id, metric="audio_seconds", window="day"
            )
            == 2.0
        )
        assert (
            await store.windowed_usage(
                owner_id, provider.id, metric="tokens", window="day"
            )
            == 15.0
        )
        assert (
            await store.windowed_usage(
                owner_id, provider.id, metric="requests", window="day"
            )
            == 3.0
        )

        summary = await store.usage_summary(owner_id)
        assert summary.total_requests == 3
        assert summary.measured_tokens == 15
        assert summary.measured_audio_seconds == 1.5
        assert summary.estimated_audio_seconds == 0.5
        assert summary.pricing_versions == [2, 3]
        assert summary.recent[0].unit == "audio_seconds"

    asyncio.run(run())


def test_postgres_usage_ledger_persists_units_pricing_and_period(
    postgres_dsn: str,
) -> None:
    async def run() -> None:
        await apply_migrations(postgres_dsn)
        cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
        owner_id = uuid4()
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            store = PostgresProviderStore(sessions, cipher)
            provider = await store.create_provider(
                owner_id, _create_record("pg-unit-tts")
            )
            await store.record_usage(
                owner_id,
                _token_usage(provider.id, provider.provider_key, pricing_version=2),
            )
            await store.record_usage(
                owner_id,
                _audio_usage(
                    provider.id,
                    provider.provider_key,
                    audio_seconds=1.5,
                    measured=True,
                    pricing_version=3,
                ),
            )
            await store.record_usage(
                owner_id,
                _audio_usage(
                    provider.id,
                    provider.provider_key,
                    audio_seconds=0.5,
                    measured=False,
                    pricing_version=3,
                ),
            )
            async with sessions() as session:
                rows = (
                    await session.execute(
                        select(
                            usage_ledger.c.unit,
                            usage_ledger.c.pricing_version,
                            usage_ledger.c.audio_seconds,
                            usage_ledger.c.period_utc,
                        )
                        .where(usage_ledger.c.owner_id == owner_id)
                        .order_by(usage_ledger.c.occurred_at)
                    )
                ).all()
            assert rows[0].unit == "tokens"
            assert rows[0].pricing_version == 2
            assert rows[0].audio_seconds is None
            assert rows[0].period_utc == datetime(2027, 1, 2, tzinfo=UTC).date()
            assert rows[1].unit == "audio_seconds"
            assert rows[1].pricing_version == 3
            assert rows[1].audio_seconds == 1.5
            assert rows[1].period_utc == datetime(2027, 1, 3, tzinfo=UTC).date()
            assert (
                await store.windowed_usage(
                    owner_id, provider.id, metric="audio_seconds", window="day"
                )
                == 2.0
            )
            summary = await store.usage_summary(owner_id)
            assert summary.total_requests == 3
            assert summary.measured_audio_seconds == 1.5
            assert summary.estimated_audio_seconds == 0.5
            assert summary.pricing_versions == [2, 3]
            assert summary.recent[0].unit == "audio_seconds"
            assert summary.recent[0].pricing_version == 3
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_postgres_usage_policy_accepts_audio_seconds_metric(postgres_dsn: str) -> None:
    async def run() -> None:
        await apply_migrations(postgres_dsn)
        owner_id = uuid4()
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                provider_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO provider "
                            "(id, owner_id, kind, provider_key, adapter_type, endpoint) "
                            "VALUES (gen_random_uuid(), :owner, 'tts', 'speech', "
                            "'openai_compatible', 'https://speech.example.test/v1') "
                            "RETURNING id"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO usage_policy "
                        "(provider_id, metric, window_unit, mode, threshold) "
                        "VALUES (:provider, 'audio_seconds', 'month', 'hard', 60)"
                    ),
                    {"provider": provider_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(run())
