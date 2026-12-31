import asyncio
import copy
from typing import Literal
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import insert, select

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.providers import (
    PostgresProviderStore,
    ProviderCapabilitySettings,
    ProviderCapabilityView,
    _pack_capability_models,
    _stored_capability,
)
from pda_persistence.schema import owner, provider
from pda_persistence.settings import ChatCipher


class LegacyProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    text_models: list[str] = []
    voices: list[str] = []
    supports_streaming: bool = False
    supports_remote_cancel: bool = False
    supports_usage_reporting: bool = False
    last_tested_at: str | None = None
    last_test_status: str = "untested"
    last_test_error_code: str | None = None
    last_test_latency_ms: int | None = None


def test_settings_wire_format_preserves_legacy_readers_and_model_extensions():
    settings = ProviderCapabilitySettings(
        supports_streaming=False, supports_usage_reporting=False
    )
    view = ProviderCapabilityView(
        settings=settings, text_models=["fixture-model"], last_test_status="ok"
    )
    probe = view.model_dump_json(exclude={"settings"})
    models = _pack_capability_models(
        {"llm": "fixture-model"},
        settings=settings,
        existing={"extension": {"revision": 2}},
    )
    assert LegacyProbe.model_validate_json(probe).text_models == ["fixture-model"]
    # Pre-change readers consume only models and ignore other envelope keys.
    assert models["models"] == {"llm": "fixture-model"}
    assert models["extension"] == {"revision": 2}
    assert _stored_capability(probe, models) == view


def test_intermediate_format_is_readable_and_canonical_settings_win():
    old = ProviderCapabilityView(
        settings=ProviderCapabilitySettings(supports_streaming=False)
    )
    assert (
        _stored_capability(
            old.model_dump_json(), {"models": {}}
        ).settings.supports_streaming
        is False
    )
    models = _pack_capability_models(
        {}, settings=ProviderCapabilitySettings(supports_usage_reporting=False)
    )
    assert (
        _stored_capability(old.model_dump_json(), models).settings.supports_streaming
        is True
    )
    assert (
        _stored_capability(
            old.model_dump_json(), models
        ).settings.supports_usage_reporting
        is False
    )
    with pytest.raises(ValidationError):
        _stored_capability({}, {"settings": {"supports_streaming": "false"}})


async def _seed_provider(sessions, owner_id, capability, capability_models) -> UUID:
    provider_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(
            insert(provider).values(
                id=provider_id,
                owner_id=owner_id,
                kind="llm",
                provider_key=f"probe-{provider_id.hex[:8]}",
                adapter_type="openai_compatible",
                endpoint="https://fixture.example.test/v1",
                capabilities=["llm"],
                capability=capability,
                capability_models=capability_models,
            )
        )
    return provider_id


async def _read_provider(sessions, provider_id):
    async with sessions() as session:
        row = (
            (
                await session.execute(
                    select(provider.c.capability, provider.c.capability_models).where(
                        provider.c.id == provider_id
                    )
                )
            )
            .mappings()
            .first()
        )
    return row


def test_config_repair_preserves_flags_models_and_probe_and_is_idempotent(
    postgres_dsn: str,
) -> None:
    async def run():
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            probe = ProviderCapabilityView(
                settings=ProviderCapabilitySettings(
                    supports_streaming=False, supports_usage_reporting=False
                ),
                text_models=["fixture-model"],
                last_test_status="ok",
            ).model_dump()
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            provider_id = await _seed_provider(
                sessions,
                owner_id,
                probe,
                {
                    "schema_version": 1,
                    "models": {"llm": "fixture-model", "future": "opaque-model"},
                    "extension": 7,
                },
            )
            before = copy.deepcopy(await _read_provider(sessions, provider_id))
            store = PostgresProviderStore(sessions, ChatCipher({1: b"x" * 32}, 1))
            assert await store.migrate_capability_settings() == 1
            after_row = await _read_provider(sessions, provider_id)
            assert after_row["capability"] == {
                key: value
                for key, value in before["capability"].items()
                if key != "settings"
            }
            assert (
                after_row["capability_models"]["settings"]
                == before["capability"]["settings"]
            )
            assert (
                after_row["capability_models"]["models"]
                == before["capability_models"]["models"]
            )
            assert after_row["capability_models"]["extension"] == 7
            LegacyProbe.model_validate(after_row["capability"])
            after = copy.deepcopy(after_row)
            assert await store.migrate_capability_settings() == 0
            assert await _read_provider(sessions, provider_id) == after
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_invalid_config_rolls_back_entire_repair_batch(postgres_dsn: str) -> None:
    async def run():
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            good = ProviderCapabilityView().model_dump()
            bad = {**good, "settings": {"supports_streaming": "invalid"}}
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            good_id = await _seed_provider(
                sessions, owner_id, good, {"schema_version": 1, "models": {}}
            )
            bad_id = await _seed_provider(
                sessions, owner_id, bad, {"schema_version": 1, "models": {}}
            )
            before_good = copy.deepcopy(await _read_provider(sessions, good_id))
            before_bad = copy.deepcopy(await _read_provider(sessions, bad_id))
            store = PostgresProviderStore(sessions, ChatCipher({1: b"x" * 32}, 1))
            with pytest.raises(ValidationError):
                await store.migrate_capability_settings()
            assert await _read_provider(sessions, good_id) == before_good
            assert await _read_provider(sessions, bad_id) == before_bad
        finally:
            await engine.dispose()

    asyncio.run(run())
