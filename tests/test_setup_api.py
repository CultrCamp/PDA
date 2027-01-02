import asyncio
import logging
import os
import secrets
import time
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx2
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from connection_fields import (
    postgres_fields,
    postgres_input,
    redis_fields,
    redis_input,
)
from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.provider_service import ProviderAPISettings
from pda_api.providers import install_providers
from pda_api.server_locale import ServerLocaleService
from pda_api.server_timezone import ServerTimezoneError, ServerTimezoneService
from pda_api.setup import (
    SetupSettings,
    backfill_setup_completion,
    install_setup,
)
from pda_file_storage import S3CompatibleConfig, SystemFileIOConfig
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import (
    InstallConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapabilityView,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.server_locale import (
    InMemoryServerLocaleStore,
    ServerLocaleRecord,
    ServerLocaleResolver,
    ServerLocaleSnapshot,
)
from pda_persistence.server_timezone import (
    InMemoryServerTimezoneStore,
    ServerTimezoneRecord,
    ServerTimezoneResolver,
    ServerTimezoneSnapshot,
    ServerTimezoneUnavailable,
)
from pda_persistence.settings import ChatCipher
from pda_persistence.setup_state import InMemorySetupStateStore
from test_auth import Authenticator
from test_auth import setup as register_owner
from timezone_cases import INVALID_TIMEZONE_ERROR, INVALID_TIMEZONES

ORIGIN = "https://testserver"
SECRET = "sk-setup-provider-secret-never-exposed"


def _cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


def _transport() -> httpx2.MockTransport:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://compat.example.test/v1/models":
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "compat-model", "object": "model"},
                        {"id": "compat-embed", "object": "model"},
                    ],
                },
            )
        if str(request.url) == "https://bad-auth.example.test/v1/models":
            return httpx2.Response(401, json={"error": {"message": "unauthorized"}})
        return httpx2.Response(503, json={"error": {"message": "unavailable"}})

    return httpx2.MockTransport(handler)


def _make_app(
    tmp_path: Path,
    *,
    postgres_dsn: str,
    redis_url: str | None,
) -> tuple[TestClient, Path, str]:
    app = create_app(origin=ORIGIN)
    service = install_auth(
        app, AuthSettings(origin=ORIGIN, attempt_limit=200), MemoryNormalizedAuthStore()
    )
    provider_store = InMemoryProviderStore(_cipher())
    slot_root = tmp_path / "slots"
    slot_root.mkdir()
    install_providers(
        app,
        store=provider_store,
        settings=ProviderAPISettings(slot_root=slot_root),
        transport=_transport(),
    )
    config_path = tmp_path / "deploy" / "config.yaml"
    server = ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(redis_url),
            "origin": ORIGIN,
            "timezone": "Asia/Seoul",
        }
    )
    install_setup(
        app,
        settings=SetupSettings(config_path=config_path, server=server),
    )
    token = secrets.token_urlsafe(32)
    asyncio.run(service.bootstrap(token, time.time() + 600))
    return TestClient(app, base_url=ORIGIN), config_path, token


def _attach_timezone(
    client: TestClient,
    config_path: Path,
    *,
    store: InMemoryServerTimezoneStore | None = None,
    snapshot_timezone: str | None = None,
) -> tuple[InMemoryServerTimezoneStore, ServerTimezoneResolver]:
    tz_store = store if store is not None else InMemoryServerTimezoneStore()
    resolver = ServerTimezoneResolver(
        tz_store, config_path, fallback_timezone="Asia/Seoul"
    )
    if snapshot_timezone is not None:
        resolver.set_snapshot(
            ServerTimezoneSnapshot(snapshot_timezone, 0, ZoneInfo(snapshot_timezone))
        )
    service = ServerTimezoneService(tz_store, resolver, config_path)
    app = cast(FastAPI, client.app)
    app.state.server_timezone_store = tz_store
    app.state.server_timezone_resolver = resolver
    app.state.server_timezone_service = service
    return tz_store, resolver


def _attach_locale(
    client: TestClient,
    config_path: Path,
    *,
    locale: str = "ko",
) -> tuple[InMemoryServerLocaleStore, ServerLocaleResolver]:
    locale_store = InMemoryServerLocaleStore()
    asyncio.run(locale_store.sync_from_yaml(locale))
    resolver = ServerLocaleResolver(locale_store, config_path, fallback_locale="ko")
    resolver.set_snapshot(ServerLocaleSnapshot(locale, 1))
    service = ServerLocaleService(locale_store, resolver, config_path)
    app = cast(FastAPI, client.app)
    app.state.server_locale_store = locale_store
    app.state.server_locale_resolver = resolver
    app.state.server_locale_service = service
    return locale_store, resolver


def _server_input(postgres_dsn: str, redis_url: str | None) -> dict[str, object]:
    return {
        "origin": ORIGIN,
        "timezone": "Asia/Seoul",
        "postgres": postgres_input(postgres_dsn),
        "redis": redis_input(redis_url),
    }


def _headers(client: TestClient) -> dict[str, str]:
    return {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
    }


def _post_setup(client: TestClient, path: str, body: dict) -> httpx2.Response:
    return client.post(
        f"/api/v1/setup{path}",
        json=body,
        headers=_headers(client),
    )


def _create_provider(
    client: TestClient,
    *,
    key: str = "primary",
    endpoint: str = "https://compat.example.test/v1",
    api_key: str | None = SECRET,
) -> str:
    response = client.post(
        "/api/v1/providers",
        headers=_headers(client),
        json={
            "provider_key": key,
            "endpoint": endpoint,
            "capabilities": ["llm", "embedding"],
            "capability_models": {"llm": "compat-model"},
            "api_key": api_key,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _test_provider(client: TestClient, provider_id: str) -> httpx2.Response:
    return client.post(
        f"/api/v1/providers/{provider_id}/test",
        headers=_headers(client),
    )


def test_setup_requires_owner_session_and_continues_after_registration(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, _, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        assert client.get("/api/v1/setup/status").status_code == 401
        anonymous_validate = client.post(
            "/api/v1/setup/server/validate",
            json=_server_input(postgres_dsn, fake_redis_url),
            headers={"Origin": ORIGIN},
        )
        assert anonymous_validate.status_code == 401
        anonymous_complete = client.post(
            "/api/v1/setup/complete",
            json=_server_input(postgres_dsn, fake_redis_url),
            headers={"Origin": ORIGIN},
        )
        assert anonymous_complete.status_code == 401

        assert register_owner(client, token, Authenticator()).status_code == 200
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        payload = status.json()
        assert payload["completed"] is False
        assert payload["config_file"] == "config.yaml"
        assert payload["provider_ready"] is False
        assert payload["server"]["origin"] == ORIGIN
        assert payload["server"]["timezone"] == "Asia/Seoul"
        assert payload["server"]["postgres"]["host"] == "127.0.0.1"
        assert payload["server"]["redis"]["host"] == "127.0.0.1"
        assert postgres_dsn not in status.text
        assert fake_redis_url not in status.text

        # Refresh keeps the authenticated setup flow; without the session it stays closed.
        cookies = dict(client.cookies)
    with TestClient(client.app, base_url=ORIGIN, cookies=cookies) as refreshed:
        assert refreshed.get("/api/v1/setup/status").status_code == 200
        missing_csrf = refreshed.post(
            "/api/v1/setup/server/validate",
            json=_server_input(postgres_dsn, fake_redis_url),
            headers={"Origin": ORIGIN},
        )
        assert missing_csrf.status_code == 403
    with TestClient(client.app, base_url=ORIGIN) as anonymous:
        assert anonymous.get("/api/v1/setup/status").status_code == 401


def test_setup_validation_reports_field_errors_and_reachability(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, _, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        register_owner(client, token, Authenticator())
        invalid = _post_setup(
            client,
            "/server/validate",
            {
                "origin": "http://insecure.example.test",
                "timezone": "Mars/Phobos",
                "postgres": {
                    "host": "db.example.test",
                    "port": 70000,
                    "database": "app",
                    "username": "user",
                    "password": "secret",
                },
                "redis": {
                    "host": "redis.example.test",
                    "port": 0,
                    "database": -1,
                },
            },
        )
        assert invalid.status_code == 200
        result = invalid.json()
        assert result["valid"] is False
        assert {item["field"] for item in result["errors"]} == {
            "origin",
            "timezone",
            "postgres.port",
            "redis.port",
            "redis.database",
        }
        codes = {item["field"]: item["code"] for item in result["errors"]}
        assert codes["timezone"] == "invalid_timezone"
        assert "secret" not in invalid.text

        dsn_rejected = _post_setup(
            client,
            "/server/validate",
            {
                "origin": ORIGIN,
                "timezone": "Asia/Seoul",
                "postgres_dsn": "postgresql://user:secret@db.example.test/app",
                "redis_url": "redis://redis.example.test:6379/0",
            },
        )
        assert dsn_rejected.status_code == 422
        assert "secret" not in dsn_rejected.text

        unreachable = _post_setup(
            client,
            "/server/validate",
            _server_input("postgresql://user:secret@127.0.0.1:1/app", None),
        )
        assert unreachable.status_code == 200
        assert unreachable.json()["valid"] is False
        assert unreachable.json()["errors"] == [
            {
                "field": "postgres",
                "code": "postgres_unreachable",
                "message": "PostgreSQL에 연결할 수 없습니다.",
            }
        ]
        assert "secret" not in unreachable.text

        redis_unreachable = _post_setup(
            client,
            "/server/validate",
            _server_input(postgres_dsn, "redis://127.0.0.1:1/0"),
        )
        assert redis_unreachable.json()["valid"] is False
        assert redis_unreachable.json()["errors"][0]["code"] == "redis_unreachable"

        valid = _post_setup(
            client, "/server/validate", _server_input(postgres_dsn, fake_redis_url)
        )
        assert valid.json() == {"valid": True, "errors": []}
        assert postgres_dsn not in valid.text
        assert fake_redis_url not in valid.text


@pytest.mark.parametrize("bad_timezone", INVALID_TIMEZONES)
def test_setup_rejects_invalid_timezone_with_invalid_timezone_field(
    bad_timezone: str,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    body = _server_input(postgres_dsn, fake_redis_url)
    body["timezone"] = bad_timezone
    with client:
        register_owner(client, token, Authenticator())
        validated = _post_setup(client, "/server/validate", body)
        assert validated.status_code == 200
        assert validated.json()["valid"] is False
        assert validated.json()["errors"] == [INVALID_TIMEZONE_ERROR]

        completed = _post_setup(client, "/complete", body)
        assert completed.status_code == 422
        assert completed.json()["code"] == "invalid_server_config"
        assert completed.json()["fields"] == [INVALID_TIMEZONE_ERROR]
        assert not config_path.exists()


def test_setup_complete_trims_changed_timezone(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "  Europe/Berlin  "
        validated = _post_setup(client, "/server/validate", body)
        assert validated.json() == {"valid": True, "errors": []}
        completed = _post_setup(client, "/complete", body)
        assert completed.status_code == 200
        config = load_install_config(config_path)
        assert config.server.timezone == "Europe/Berlin"
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert raw["server"]["timezone"] == "Europe/Berlin"


def test_complete_requires_tested_enabled_provider_and_writes_yaml_without_secrets(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with caplog.at_level(logging.DEBUG), client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)

        blocked = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "provider_test_required"
        assert not config_path.exists()
        assert SECRET not in blocked.text

        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200
        assert completed.json() == {"completed": True, "schema_version": 1}
        assert SECRET not in completed.text
        assert postgres_dsn not in completed.text
        assert fake_redis_url not in completed.text

        config = load_install_config(config_path)
        assert config.schema_version == 1
        assert config.server.origin == ORIGIN
        assert config.server.postgres_dsn == postgres_dsn
        assert config.server.redis_host == "127.0.0.1"
        assert config.server.redis_db == 0
        assert len(config.providers) == 1
        assert config.providers[0].provider_key == "primary"
        assert config.providers[0].api_key == SECRET
        assert config.providers[0].capability_models == {"llm": "compat-model"}
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert set(raw) == {"schema_version", "server", "providers", "file_storage"}
        for forbidden in ("characters", "voice", "memory", "experience", "personal"):
            assert forbidden not in raw

        status = client.get("/api/v1/setup/status")
        assert status.json()["completed"] is True
        assert SECRET not in status.text
        assert postgres_dsn not in status.text

        before = config_path.read_bytes()
        again = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert again.status_code == 409
        assert again.json()["code"] == "setup_already_completed"
        assert config_path.read_bytes() == before
        assert SECRET not in caplog.text
        assert postgres_dsn not in caplog.text


def test_complete_without_body_keeps_current_server_config(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = client.post("/api/v1/setup/complete", headers=_headers(client))
        assert completed.status_code == 200
        config = load_install_config(config_path)
        assert config.server.postgres_dsn == postgres_dsn
        assert config.server.redis_host == "127.0.0.1"
        assert config.server.origin == ORIGIN
        assert config.server.timezone == "Asia/Seoul"
        assert [item.provider_key for item in config.providers] == ["primary"]


def test_complete_requires_enabled_provider_with_passing_last_test(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        register_owner(client, token, Authenticator())
        disabled = _create_provider(client, key="disabled")
        assert _test_provider(client, disabled).json()["status"] == "ok"
        disabled_update = client.patch(
            f"/api/v1/providers/{disabled}",
            headers=_headers(client),
            json={"enabled": False},
        )
        assert disabled_update.status_code == 200
        failing = _create_provider(
            client,
            key="failing",
            endpoint="https://bad-auth.example.test/v1",
            api_key=f"{SECRET}-failing",
        )
        assert _test_provider(client, failing).json()["status"] == "error"

        blocked = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "provider_test_required"
        assert not config_path.exists()

        fixed = client.patch(
            f"/api/v1/providers/{failing}",
            headers=_headers(client),
            json={"endpoint": "https://compat.example.test/v1"},
        )
        assert fixed.status_code == 200
        assert _test_provider(client, failing).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200
        config = load_install_config(config_path)
        assert {
            item.provider_key: (item.enabled, item.api_key) for item in config.providers
        } == {
            "disabled": (False, SECRET),
            "failing": (True, f"{SECRET}-failing"),
        }


def test_complete_preserves_existing_file_on_write_failure_and_retries(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"

        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("previous: content\n", encoding="utf-8")
        env_file = tmp_path / ".env"
        env_file.write_text(
            "PDA_ORIGIN=https://ignored.example.test\n", encoding="utf-8"
        )

        def fail_replace(_source, _target):
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", fail_replace)
        failed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "install_config_write_failed"
        assert config_path.read_text(encoding="utf-8") == "previous: content\n"
        assert [item.name for item in config_path.parent.iterdir()] == ["config.yaml"]
        assert client.get("/api/v1/setup/status").json()["completed"] is False

        monkeypatch.undo()
        retried = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert retried.status_code == 200
        assert load_install_config(config_path).providers[0].provider_key == "primary"
        assert env_file.read_text(encoding="utf-8") == (
            "PDA_ORIGIN=https://ignored.example.test\n"
        )


def test_setup_status_and_complete_without_body_use_effective_timezone(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    tz_store, resolver = _attach_timezone(
        client, config_path, snapshot_timezone="Europe/Berlin"
    )
    with client:
        register_owner(client, token, Authenticator())
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        assert status.json()["server"]["timezone"] == "Europe/Berlin"

        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = client.post("/api/v1/setup/complete", headers=_headers(client))
        assert completed.status_code == 200
        config = load_install_config(config_path)
        assert config.server.timezone == "Europe/Berlin"
        assert asyncio.run(tz_store.get()) == ServerTimezoneRecord("Europe/Berlin", 1)
        assert resolver.timezone_name == "Europe/Berlin"
        assert resolver.snapshot.version == 1
        assert (
            client.get("/api/v1/setup/status").json()["server"]["timezone"]
            == "Europe/Berlin"
        )


def test_setup_complete_with_body_updates_yaml_db_and_resolver_immediately(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    tz_store, resolver = _attach_timezone(
        client, config_path, snapshot_timezone="Asia/Seoul"
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "America/New_York"
        completed = _post_setup(client, "/complete", body)
        assert completed.status_code == 200
        config = load_install_config(config_path)
        assert config.server.timezone == "America/New_York"
        assert asyncio.run(tz_store.get()) == ServerTimezoneRecord(
            "America/New_York", 1
        )
        assert resolver.timezone_name == "America/New_York"
        assert resolver.snapshot.version == 1
        assert (
            client.get("/api/v1/setup/status").json()["server"]["timezone"]
            == "America/New_York"
        )


class _FailingTimezoneStore(InMemoryServerTimezoneStore):
    def __init__(self, failures: int = 1) -> None:
        super().__init__()
        self.failures = failures

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
        if self.failures > 0:
            self.failures -= 1
            raise ServerTimezoneUnavailable
        return await super().sync_from_yaml(timezone)


def test_setup_complete_sync_failure_removes_new_yaml_and_retries(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    tz_store = _FailingTimezoneStore()
    _, resolver = _attach_timezone(
        client,
        config_path,
        store=tz_store,
        snapshot_timezone="Asia/Seoul",
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "Europe/Berlin"

        failed = _post_setup(client, "/complete", body)
        assert failed.status_code == 503
        assert failed.json()["code"] == "storage_unavailable"
        assert not config_path.exists()
        assert client.get("/api/v1/setup/status").json()["completed"] is False
        assert resolver.timezone_name == "Asia/Seoul"
        assert resolver.snapshot.version == 0
        assert asyncio.run(tz_store.get()) is None

        retried = _post_setup(client, "/complete", body)
        assert retried.status_code == 200
        assert load_install_config(config_path).server.timezone == "Europe/Berlin"
        assert asyncio.run(tz_store.get()) == ServerTimezoneRecord("Europe/Berlin", 1)
        assert resolver.timezone_name == "Europe/Berlin"


def test_setup_complete_sync_failure_restores_existing_yaml_and_retries(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    previous_config = InstallConfig(
        server=ServerEnvConfig.model_validate(
            {
                **postgres_fields(postgres_dsn),
                **redis_fields(fake_redis_url),
                "origin": ORIGIN,
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(),
    )
    write_install_config(config_path, previous_config)
    previous_bytes = config_path.read_bytes()
    tz_store = _FailingTimezoneStore()
    _, resolver = _attach_timezone(
        client,
        config_path,
        store=tz_store,
        snapshot_timezone="Asia/Seoul",
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "Europe/Berlin"

        failed = _post_setup(client, "/complete", body)
        assert failed.status_code == 503
        assert failed.json()["code"] == "storage_unavailable"
        assert config_path.read_bytes() == previous_bytes
        assert load_install_config(config_path) == previous_config
        assert client.get("/api/v1/setup/status").json()["completed"] is False
        assert resolver.timezone_name == "Asia/Seoul"
        assert resolver.snapshot.version == 0

        retried = _post_setup(client, "/complete", body)
        assert retried.status_code == 200
        config = load_install_config(config_path)
        assert config.server.timezone == "Europe/Berlin"
        assert len(config.providers) == 1
        assert resolver.timezone_name == "Europe/Berlin"


def test_setup_complete_sync_failure_restores_corrupt_existing_yaml(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_bytes = f"server: [unterminated\n# {SECRET}\n".encode()
    config_path.write_bytes(corrupt_bytes)
    tz_store = _FailingTimezoneStore()
    _, resolver = _attach_timezone(
        client,
        config_path,
        store=tz_store,
        snapshot_timezone="Asia/Seoul",
    )
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "Europe/Berlin"

        failed = _post_setup(client, "/complete", body)
        assert failed.status_code == 503
        assert failed.json()["code"] == "storage_unavailable"
        assert config_path.read_bytes() == corrupt_bytes
        assert [item.name for item in config_path.parent.iterdir()] == ["config.yaml"]
        assert client.get("/api/v1/setup/status").json()["completed"] is False
        assert resolver.timezone_name == "Asia/Seoul"


@pytest.mark.parametrize(
    "error",
    [
        ServerTimezoneError(503, "storage_unavailable", "unavailable"),
        ServerTimezoneError(500, "invalid_config", "invalid"),
    ],
)
def test_setup_complete_maps_direct_timezone_sync_errors(
    error: Exception,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    _, resolver = _attach_timezone(client, config_path, snapshot_timezone="Asia/Seoul")
    service = cast(FastAPI, client.app).state.server_timezone_service

    async def fail_sync(_timezone: str) -> ServerTimezoneRecord:
        raise error

    monkeypatch.setattr(service, "sync_after_setup_write", fail_sync)
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        body = _server_input(postgres_dsn, fake_redis_url)
        body["timezone"] = "Europe/Berlin"
        failed = _post_setup(client, "/complete", body)
        assert failed.status_code == 503
        assert failed.json()["code"] == "storage_unavailable"
        assert not config_path.exists()
        assert client.get("/api/v1/setup/status").json()["completed"] is False
        assert resolver.timezone_name == "Asia/Seoul"


def _offline_server(timezone: str = "Asia/Seoul") -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "pda",
            "postgres_username": "owner",
            "origin": ORIGIN,
            "timezone": timezone,
        }
    )


def _backfill_repository() -> tuple[InMemoryProviderStore, UUID]:
    owner_id = uuid4()
    store = InMemoryProviderStore(_cipher())
    created = asyncio.run(
        store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://compat.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "compat-model"},
                api_key=SECRET,
                key_scope_hash=None,
                timeout_seconds=60.0,
                is_default=True,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
            ),
        )
    )
    asyncio.run(
        store.update_capability(
            owner_id,
            created.id,
            ProviderCapabilityView(last_test_status="ok"),
        )
    )
    return store, owner_id


def test_backfill_setup_completion_syncs_timezone_service(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    server = _offline_server()
    write_install_config(config_path, InstallConfig(server=server, providers=()))
    state = InMemorySetupStateStore()
    repository, owner_id = _backfill_repository()
    tz_store = InMemoryServerTimezoneStore()
    resolver = ServerTimezoneResolver(tz_store, config_path, fallback_timezone="UTC")
    service = ServerTimezoneService(tz_store, resolver, config_path)
    effective_server = server.model_copy(update={"timezone": "Europe/Berlin"})

    result = asyncio.run(
        backfill_setup_completion(
            config_path=config_path,
            server=effective_server,
            state=state,
            repository=repository,
            owner_id=owner_id,
            timezone_service=service,
        )
    )

    assert result is True
    assert state.completed is True
    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert asyncio.run(tz_store.get()) == ServerTimezoneRecord("Europe/Berlin", 1)
    assert resolver.timezone_name == "Europe/Berlin"
    assert resolver.snapshot.version == 1


def test_backfill_setup_completion_returns_false_when_timezone_sync_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = tmp_path / "config.yaml"
    server = _offline_server()
    write_install_config(config_path, InstallConfig(server=server, providers=()))
    state = InMemorySetupStateStore()
    repository, owner_id = _backfill_repository()

    class _UnavailableTimezoneStore(InMemoryServerTimezoneStore):
        async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
            raise ServerTimezoneUnavailable

    tz_store = _UnavailableTimezoneStore()
    resolver = ServerTimezoneResolver(tz_store, config_path, fallback_timezone="UTC")
    service = ServerTimezoneService(tz_store, resolver, config_path)
    with caplog.at_level(logging.WARNING):
        result = asyncio.run(
            backfill_setup_completion(
                config_path=config_path,
                server=server,
                state=state,
                repository=repository,
                owner_id=owner_id,
                timezone_service=service,
            )
        )

    assert result is False
    assert state.completed is False
    assert "setup_completion_backfill_failed code=storage_unavailable" in caplog.text
    assert SECRET not in caplog.text
    assert resolver.initialized is False


def test_setup_errors_follow_active_server_locale(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    _attach_locale(client, config_path, locale="ja")
    with client:
        register_owner(client, token, Authenticator())
        invalid = _post_setup(
            client,
            "/server/validate",
            {
                "origin": "http://insecure.example.test",
                "timezone": "Mars/Phobos",
                "postgres": {
                    "host": "db.example.test",
                    "port": 70000,
                    "database": "app",
                    "username": "user",
                    "password": "secret",
                },
                "redis": None,
            },
        )
        assert invalid.status_code == 200
        errors = {item["field"]: item for item in invalid.json()["errors"]}
        assert errors["origin"]["message"] == translate_server_message(
            "invalid_origin", "ja"
        )
        assert errors["timezone"]["message"] == translate_server_message(
            "invalid_timezone", "ja"
        )
        assert errors["postgres.port"]["message"] == translate_server_message(
            "invalid_postgres_port", "ja"
        )

        unreachable = _post_setup(
            client,
            "/server/validate",
            _server_input("postgresql://user:secret@127.0.0.1:1/app", None),
        )
        assert unreachable.status_code == 200
        assert unreachable.json()["errors"] == [
            {
                "field": "postgres",
                "code": "postgres_unreachable",
                "message": translate_server_message("postgres_unreachable", "ja"),
            }
        ]

        blocked = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "provider_test_required"
        assert blocked.json()["message"] == translate_server_message(
            "provider_test_required", "ja"
        )

        bad_csrf = client.post(
            "/api/v1/setup/server/validate",
            json=_server_input(postgres_dsn, fake_redis_url),
            headers={"Origin": ORIGIN, "X-CSRF-Token": "wrong"},
        )
        assert bad_csrf.status_code == 403
        assert bad_csrf.json()["code"] == "csrf_rejected"
        assert bad_csrf.json()["message"] == translate_server_message(
            "csrf_rejected", "ja"
        )

        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200
        again = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert again.status_code == 409
        assert again.json()["code"] == "setup_already_completed"
        assert again.json()["message"] == translate_server_message(
            "setup_already_completed", "ja"
        )


def test_setup_complete_preserves_put_locale_and_syncs_locale_store(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    server = ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(fake_redis_url),
            "origin": ORIGIN,
            "timezone": "Asia/Seoul",
        }
    )
    write_install_config(config_path, InstallConfig(server=server, providers=()))
    locale_store, resolver = _attach_locale(client, config_path, locale="ko")
    with client:
        register_owner(client, token, Authenticator())
        updated = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert updated.status_code == 200
        assert updated.json() == {"locale": "ja", "version": 2}
        assert load_install_config(config_path).server.locale == "ja"

        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200

        view = client.get("/api/v1/settings/locale")
        assert view.status_code == 200
        assert view.json()["locale"] == "ja"
        assert view.json()["version"] == 2

    assert load_install_config(config_path).server.locale == "ja"
    assert asyncio.run(locale_store.get()) == ServerLocaleRecord("ja", 2)
    assert resolver.locale == "ja"
    assert resolver.snapshot.version == 2


def test_auth_status_warning_and_errors_follow_active_server_locale(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    app = create_app(origin=ORIGIN)
    store = MemoryNormalizedAuthStore()
    install_auth(
        app,
        AuthSettings(origin=ORIGIN, mode="disabled", attempt_limit=200),
        store,
    )
    locale_store = InMemoryServerLocaleStore()
    asyncio.run(locale_store.sync_from_yaml("ja"))
    resolver = ServerLocaleResolver(locale_store, config_path, fallback_locale="ko")
    resolver.set_snapshot(ServerLocaleSnapshot("ja", 1))
    app.state.server_locale_store = locale_store
    app.state.server_locale_resolver = resolver
    app.state.server_locale_service = ServerLocaleService(
        locale_store, resolver, config_path
    )
    with TestClient(app, base_url=ORIGIN) as client:
        status = client.get("/api/v1/auth/status")
        assert status.status_code == 200
        assert status.json()["warning"] == translate_server_message(
            "auth_disabled_warning", "ja"
        )

        rejected = client.post("/api/v1/auth/complete", json={})
        assert rejected.status_code == 403
        assert rejected.json()["code"] == "origin_rejected"
        assert rejected.json()["message"] == translate_server_message(
            "auth_generic_error", "ja"
        )

        store.available = False
        unavailable = client.get("/api/v1/auth/status")
        assert unavailable.status_code == 503
        assert unavailable.json()["message"] == translate_server_message(
            "auth_storage_unavailable", "ja"
        )


def test_setup_complete_preserves_custom_file_storage(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    custom_root = tmp_path / "custom-files"
    previous = InstallConfig(
        server=ServerEnvConfig.model_validate(
            {
                **postgres_fields(postgres_dsn),
                **redis_fields(fake_redis_url),
                "origin": ORIGIN,
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(),
        file_storage=SystemFileIOConfig(root_dir=str(custom_root)),
    )
    write_install_config(config_path, previous)
    with client:
        register_owner(client, token, Authenticator())
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200
    config = load_install_config(config_path)
    assert config.file_storage == SystemFileIOConfig(root_dir=str(custom_root))
    assert [item.provider_key for item in config.providers] == ["primary"]
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": str(custom_root),
    }


def test_backfill_setup_completion_preserves_custom_file_storage(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    server = _offline_server()
    custom_root = tmp_path / "custom-files"
    write_install_config(
        config_path,
        InstallConfig(
            server=server,
            providers=(),
            file_storage=SystemFileIOConfig(root_dir=str(custom_root)),
        ),
    )
    state = InMemorySetupStateStore()
    repository, owner_id = _backfill_repository()

    result = asyncio.run(
        backfill_setup_completion(
            config_path=config_path,
            server=server,
            state=state,
            repository=repository,
            owner_id=owner_id,
        )
    )

    assert result is True
    assert state.completed is True
    config = load_install_config(config_path)
    assert config.file_storage == SystemFileIOConfig(root_dir=str(custom_root))
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": str(custom_root),
    }


def test_setup_complete_preserves_s3_file_storage_without_exposing_secret(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, config_path, token = _make_app(
        tmp_path, postgres_dsn=postgres_dsn, redis_url=fake_redis_url
    )
    s3_secret = "s3-secret-setup-never-exposed"
    s3_storage = S3CompatibleConfig(
        endpoint="https://s3.example.test:9443",
        bucket="pda-files",
        access_key_id="access-key-id",
        secret_access_key=s3_secret,
        prefix="tenant/files",
        path_style=True,
    )
    previous = InstallConfig(
        server=ServerEnvConfig.model_validate(
            {
                **postgres_fields(postgres_dsn),
                **redis_fields(fake_redis_url),
                "origin": ORIGIN,
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(),
        file_storage=s3_storage,
    )
    write_install_config(config_path, previous)
    with caplog.at_level(logging.DEBUG), client:
        register_owner(client, token, Authenticator())
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        assert s3_secret not in status.text

        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = _post_setup(
            client, "/complete", _server_input(postgres_dsn, fake_redis_url)
        )
        assert completed.status_code == 200
        assert completed.json() == {"completed": True, "schema_version": 1}
        assert s3_secret not in completed.text

        final_status = client.get("/api/v1/setup/status")
        assert final_status.status_code == 200
        assert final_status.json()["completed"] is True
        assert s3_secret not in final_status.text

    config = load_install_config(config_path)
    assert isinstance(config.file_storage, S3CompatibleConfig)
    assert config.file_storage == s3_storage
    assert config.file_storage.secret_access_key == s3_secret
    assert [item.provider_key for item in config.providers] == ["primary"]
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["file_storage"]["adapter_type"] == "s3_compatible"
    assert raw["file_storage"]["secret_access_key"] == s3_secret
    assert s3_secret not in caplog.text


def test_backfill_setup_completion_preserves_s3_file_storage_without_exposing_secret(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    server = _offline_server()
    s3_secret = "s3-secret-backfill-never-exposed"
    s3_storage = S3CompatibleConfig(
        endpoint="https://s3.example.test:9443",
        bucket="pda-files",
        access_key_id="access-key-id",
        secret_access_key=s3_secret,
        prefix="tenant/files",
        path_style=True,
    )
    write_install_config(
        config_path,
        InstallConfig(server=server, providers=(), file_storage=s3_storage),
    )
    state = InMemorySetupStateStore()
    repository, owner_id = _backfill_repository()

    with caplog.at_level(logging.DEBUG):
        result = asyncio.run(
            backfill_setup_completion(
                config_path=config_path,
                server=server,
                state=state,
                repository=repository,
                owner_id=owner_id,
            )
        )

    assert result is True
    assert state.completed is True
    config = load_install_config(config_path)
    assert isinstance(config.file_storage, S3CompatibleConfig)
    assert config.file_storage == s3_storage
    assert config.file_storage.secret_access_key == s3_secret
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["file_storage"]["adapter_type"] == "s3_compatible"
    assert raw["file_storage"]["secret_access_key"] == s3_secret
    assert s3_secret not in caplog.text
