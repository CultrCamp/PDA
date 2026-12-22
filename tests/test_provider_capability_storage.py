import asyncio
import copy
import json
from contextlib import asynccontextmanager
from typing import Any, Literal, cast
from uuid import uuid4

import asyncpg
import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from pda_persistence.providers import (
    PostgresProviderStore,
    ProviderCapabilitySettings,
    ProviderCapabilityView,
    _pack_capability_models,
    _stored_capability,
)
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
    assert json.loads(models)["models"] == {"llm": "fixture-model"}
    assert json.loads(models)["extension"] == {"revision": 2}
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


class RepairConnection:
    def __init__(self, rows):
        self.rows = rows

    @asynccontextmanager
    async def transaction(self):
        before = copy.deepcopy(self.rows)
        try:
            yield
        except BaseException:
            self.rows[:] = before
            raise

    async def fetch(self, _query):
        return [row for row in self.rows if "settings" in row["capability"]]

    async def execute(self, _query, envelope, provider_id):
        row = next(row for row in self.rows if row["id"] == provider_id)
        row["capability_models"] = json.loads(envelope)
        row["capability"].pop("settings")


class RepairPool:
    def __init__(self, rows):
        self.connection = RepairConnection(rows)

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


def test_config_repair_preserves_flags_models_and_probe_and_is_idempotent():
    async def run():
        probe = ProviderCapabilityView(
            settings=ProviderCapabilitySettings(
                supports_streaming=False, supports_usage_reporting=False
            ),
            text_models=["fixture-model"],
            last_test_status="ok",
        ).model_dump()
        rows: list[dict[str, Any]] = [
            {
                "id": uuid4(),
                "capability": probe,
                "capability_models": {
                    "schema_version": 1,
                    "models": {"llm": "fixture-model", "future": "opaque-model"},
                    "extension": 7,
                },
            }
        ]
        store = PostgresProviderStore(
            cast(asyncpg.Pool, RepairPool(rows)), ChatCipher({1: b"x" * 32}, 1)
        )
        before = copy.deepcopy(rows)
        assert await store.migrate_capability_settings() == 1
        assert rows[0]["capability"] == {
            key: value
            for key, value in before[0]["capability"].items()
            if key != "settings"
        }
        assert (
            rows[0]["capability_models"]["settings"]
            == before[0]["capability"]["settings"]
        )
        assert (
            rows[0]["capability_models"]["models"]
            == before[0]["capability_models"]["models"]
        )
        assert rows[0]["capability_models"]["extension"] == 7
        LegacyProbe.model_validate(rows[0]["capability"])
        after = copy.deepcopy(rows)
        assert await store.migrate_capability_settings() == 0
        assert rows == after

    asyncio.run(run())


def test_invalid_config_rolls_back_entire_repair_batch():
    async def run():
        good = ProviderCapabilityView().model_dump()
        bad = {**good, "settings": {"supports_streaming": "invalid"}}
        rows: list[dict[str, Any]] = [
            {"id": uuid4(), "capability": value, "capability_models": {"models": {}}}
            for value in (good, bad)
        ]
        before = copy.deepcopy(rows)
        store = PostgresProviderStore(
            cast(asyncpg.Pool, RepairPool(rows)), ChatCipher({1: b"x" * 32}, 1)
        )
        with pytest.raises(ValidationError):
            await store.migrate_capability_settings()
        assert rows == before

    asyncio.run(run())
