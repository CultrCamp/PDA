"""Server timezone settings API tests (issue #220, Slice 3)."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.server_timezone import (
    ServerTimezoneError,
    ServerTimezoneService,
    ServerTimezoneUpdateInput,
)
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.server_timezone import (
    InMemoryServerTimezoneStore,
    ServerTimezoneRecord,
    ServerTimezoneResolver,
    ServerTimezoneUnavailable,
)
from test_auth import Authenticator
from test_auth import setup as register_owner
from timezone_cases import INVALID_TIMEZONE_ERROR, INVALID_TIMEZONES

ORIGIN = "https://testserver"
SECRET_API_KEY = "sk-timezone-api-secret-never-exposed"
SECRET_DB_PASSWORD = "db-timezone-api-secret-never-exposed"
SECRET_REDIS_PASSWORD = "redis-timezone-api-secret-never-exposed"


def _config(timezone: str = "Asia/Seoul") -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig(
            postgres_host="db.example.test",
            postgres_port=5432,
            postgres_database="pda",
            postgres_username="owner",
            postgres_password=SECRET_DB_PASSWORD,
            redis_host="redis.example.test",
            redis_port=6379,
            redis_password=SECRET_REDIS_PASSWORD,
            origin=ORIGIN,
            timezone=timezone,
        ),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "model-a"},
                api_key=SECRET_API_KEY,
            ),
        ),
    )


def _make_app(
    tmp_path: Path,
    *,
    store: Any = None,
    timezone: str = "Asia/Seoul",
    on_changed: Any = None,
) -> tuple[TestClient, Path, str, Any, ServerTimezoneResolver]:
    config_path = tmp_path / "deploy" / "config.yaml"
    write_install_config(config_path, _config(timezone))
    store = store if store is not None else InMemoryServerTimezoneStore()
    resolver = ServerTimezoneResolver(store, config_path, fallback_timezone=timezone)
    service = ServerTimezoneService(store, resolver, config_path, on_changed=on_changed)
    app = create_app(origin=ORIGIN)
    auth = install_auth(
        app, AuthSettings(origin=ORIGIN, attempt_limit=200), MemoryNormalizedAuthStore()
    )
    app.state.server_timezone_store = store
    app.state.server_timezone_resolver = resolver
    app.state.server_timezone_service = service
    token = secrets.token_urlsafe(32)
    asyncio.run(auth.bootstrap(token, time.time() + 600))
    return TestClient(app, base_url=ORIGIN), config_path, token, store, resolver


def _headers(
    client: TestClient,
    *,
    origin: str = ORIGIN,
    csrf: str | None = None,
) -> dict[str, str]:
    token = csrf
    if token is None:
        token = client.cookies.get("__Host-pda-csrf", "") or ""
    return {"Origin": origin, "X-CSRF-Token": token}


def test_timezone_api_enforces_auth_csrf_origin_and_no_store(tmp_path: Path) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        assert client.get("/api/v1/settings/timezone").status_code == 401
        assert (
            client.put(
                "/api/v1/settings/timezone",
                json={"timezone": "Europe/Berlin", "expected_version": 0},
                headers={"Origin": ORIGIN},
            ).status_code
            == 401
        )
        assert register_owner(client, token, Authenticator()).status_code == 200

        initial = client.get("/api/v1/settings/timezone")
        assert initial.status_code == 200
        assert initial.json() == {"timezone": "Asia/Seoul", "version": 0}
        assert initial.headers["cache-control"] == "no-store"

        payload = {"timezone": "Europe/Berlin", "expected_version": 0}
        assert (
            client.put(
                "/api/v1/settings/timezone",
                json=payload,
                headers={"Origin": ORIGIN},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/timezone",
                json=payload,
                headers=_headers(client, csrf="wrong-token"),
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/timezone",
                json=payload,
                headers=_headers(client, origin="https://evil.test"),
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/timezone",
                json=payload,
                headers={
                    "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or ""
                },
            ).status_code
            == 403
        )
        assert load_install_config(config_path).server.timezone == "Asia/Seoul"
        assert resolver.timezone_name == "Asia/Seoul"
        assert resolver.snapshot.version == 0
        assert asyncio.run(store.get()) is None

        updated = client.put(
            "/api/v1/settings/timezone",
            json=payload,
            headers=_headers(client),
        )
        assert updated.status_code == 200
        assert updated.json() == {"timezone": "Europe/Berlin", "version": 1}
        assert updated.headers["cache-control"] == "no-store"

    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert asyncio.run(store.get()) == ServerTimezoneRecord("Europe/Berlin", 1)
    assert resolver.timezone_name == "Europe/Berlin"
    assert resolver.snapshot.version == 1
    assert resolver.zoneinfo == ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize("bad_timezone", [None, 123])
def test_timezone_api_rejects_non_string_timezone_with_invalid_timezone_envelope(
    bad_timezone: object, tmp_path: Path
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": bad_timezone, "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 422
        payload = response.json()
        assert payload["code"] == "invalid_timezone"
        assert payload["fields"] == [INVALID_TIMEZONE_ERROR]
        assert "trace_id" in payload

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) is None
    assert resolver.initialized is False


def test_timezone_api_missing_timezone_keeps_invalid_request(tmp_path: Path) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/timezone",
            json={"expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 422
        assert response.json()["code"] == "invalid_request"

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) is None
    assert resolver.initialized is False


@pytest.mark.parametrize("bad_timezone", INVALID_TIMEZONES)
def test_timezone_api_rejects_invalid_iana_timezone(
    bad_timezone: str, tmp_path: Path
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/settings/timezone").json() == {
            "timezone": "Asia/Seoul",
            "version": 0,
        }
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": bad_timezone, "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 422
        payload = response.json()
        assert payload["code"] == "invalid_timezone"
        assert payload["fields"] == [INVALID_TIMEZONE_ERROR]
        assert "trace_id" in payload

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) is None
    assert resolver.timezone_name == "Asia/Seoul"
    assert resolver.snapshot.version == 0


def test_timezone_api_trims_alias_and_preserves_yaml_secrets_and_permissions(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, config_path, token, _, resolver = _make_app(tmp_path)
    original = load_install_config(config_path)
    with caplog.at_level(logging.DEBUG), client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/settings/timezone").json() == {
            "timezone": "Asia/Seoul",
            "version": 0,
        }
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "  Asia/Calcutta  ", "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 200
        assert response.json() == {"timezone": "Asia/Calcutta", "version": 1}
        assert "server_timezone_updated timezone=Asia/Calcutta version=1" in caplog.text
        for secret in (
            SECRET_API_KEY,
            SECRET_DB_PASSWORD,
            SECRET_REDIS_PASSWORD,
        ):
            assert secret not in response.text
            assert secret not in caplog.text

    loaded = load_install_config(config_path)
    assert loaded.server.timezone == "Asia/Calcutta"
    assert loaded.server.postgres_password == SECRET_DB_PASSWORD
    assert loaded.server.redis_password == SECRET_REDIS_PASSWORD
    assert loaded.server.origin == original.server.origin
    assert loaded.server.postgres_host == original.server.postgres_host
    assert loaded.providers == original.providers
    assert loaded.providers[0].api_key == SECRET_API_KEY
    if os.name != "nt":
        assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert resolver.timezone_name == "Asia/Calcutta"
    assert resolver.zoneinfo == ZoneInfo("Asia/Calcutta")


def test_timezone_api_rejects_stale_version_without_changing_state(
    tmp_path: Path,
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/settings/timezone").json()["version"] == 0
        first = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert first.status_code == 200
        yaml_before = config_path.read_bytes()

        stale = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Asia/Seoul", "expected_version": 0},
            headers=_headers(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "server_timezone_conflict"
        future = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Asia/Seoul", "expected_version": 99},
            headers=_headers(client),
        )
        assert future.status_code == 409
        assert future.json()["code"] == "server_timezone_conflict"

    assert config_path.read_bytes() == yaml_before
    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert asyncio.run(store.get()) == ServerTimezoneRecord("Europe/Berlin", 1)
    assert resolver.timezone_name == "Europe/Berlin"
    assert resolver.snapshot.version == 1


def test_timezone_api_keeps_success_when_change_hook_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[str] = []

    async def failing_hook(timezone: str) -> None:
        seen.append(timezone)
        raise RuntimeError("hook failed")

    client, config_path, token, _, resolver = _make_app(
        tmp_path, on_changed=failing_hook
    )
    with caplog.at_level(logging.ERROR), client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/settings/timezone").status_code == 200
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 200
        assert response.json() == {"timezone": "Europe/Berlin", "version": 1}
        assert "server_timezone_change_hook_failed" in caplog.text

    assert seen == ["Europe/Berlin"]
    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert resolver.timezone_name == "Europe/Berlin"


@pytest.mark.parametrize(
    ("state", "expected_status", "expected_code"),
    [
        ("missing", 503, "config_missing"),
        ("unreadable", 503, "config_unreadable"),
        ("corrupt", 500, "config_corrupt"),
        ("invalid", 500, "invalid_config"),
        ("unsupported", 500, "unsupported_schema_version"),
    ],
)
def test_timezone_api_maps_install_config_errors(
    state: str,
    expected_status: int,
    expected_code: str,
    tmp_path: Path,
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    if state == "missing":
        config_path.unlink()
    elif state == "unreadable":
        config_path.unlink()
        config_path.mkdir()
    elif state == "corrupt":
        config_path.write_text(
            f"server: [unterminated\n# {SECRET_API_KEY}\n", encoding="utf-8"
        )
    elif state == "invalid":
        config_path.write_text(
            "schema_version: 1\n"
            "server:\n"
            "  origin: http://insecure.example.test\n"
            f"  postgres_password: {SECRET_DB_PASSWORD}\n",
            encoding="utf-8",
        )
    else:
        config_path.write_text(
            f"schema_version: 99\nserver: {{}}\n# {SECRET_API_KEY}\n",
            encoding="utf-8",
        )
    before = config_path.read_bytes() if config_path.is_file() else None

    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == expected_status
        payload = response.json()
        assert payload["code"] == expected_code
        assert "fields" not in payload
        assert SECRET_API_KEY not in response.text
        assert SECRET_DB_PASSWORD not in response.text
        assert SECRET_REDIS_PASSWORD not in response.text

    if before is not None:
        assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) is None
    assert resolver.initialized is False


def test_timezone_api_maps_yaml_write_failure_to_install_config_write_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    real_replace = os.replace

    def fail_replace(source: object, target: object) -> None:
        if Path(cast(Any, target)) == config_path:
            raise OSError("disk full")
        real_replace(cast(Any, source), cast(Any, target))

    monkeypatch.setattr(os, "replace", fail_replace)
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert response.status_code == 500
        payload = response.json()
        assert payload["code"] == "install_config_write_failed"
        assert payload["message"] == (
            "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다."
        )
        assert SECRET_API_KEY not in response.text

    assert config_path.read_bytes() == before
    assert [item.name for item in config_path.parent.iterdir()] == ["config.yaml"]
    assert asyncio.run(store.get()) is None
    assert resolver.initialized is False


class _UnavailableStore:
    async def get(self) -> ServerTimezoneRecord | None:
        raise ServerTimezoneUnavailable

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
        raise ServerTimezoneUnavailable

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: Any = None,
    ) -> ServerTimezoneRecord:
        raise ServerTimezoneUnavailable


def test_timezone_api_maps_storage_unavailable_and_missing_service(
    tmp_path: Path,
) -> None:
    client, _, token, _, _ = _make_app(tmp_path, store=_UnavailableStore())
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        get_response = client.get("/api/v1/settings/timezone")
        assert get_response.status_code == 503
        assert get_response.json()["code"] == "storage_unavailable"
        put_response = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert put_response.status_code == 503
        assert put_response.json()["code"] == "storage_unavailable"

        cast(FastAPI, client.app).state.server_timezone_service = None
        missing_get = client.get("/api/v1/settings/timezone")
        assert missing_get.status_code == 503
        assert missing_get.json()["code"] == "storage_unavailable"
        missing_put = client.put(
            "/api/v1/settings/timezone",
            json={"timezone": "Europe/Berlin", "expected_version": 0},
            headers=_headers(client),
        )
        assert missing_put.status_code == 503
        assert missing_put.json()["code"] == "storage_unavailable"


@pytest.mark.parametrize(
    ("code", "expected_status"),
    [
        ("config_missing", 503),
        ("config_unreadable", 503),
        ("config_corrupt", 500),
        ("invalid_config", 500),
        ("unsupported_schema_version", 500),
    ],
)
def test_timezone_service_maps_resolver_install_config_errors(
    code: str, expected_status: int, tmp_path: Path
) -> None:
    class _FailingResolver:
        async def resolve(self) -> Any:
            raise InstallConfigError(
                code,
                "internal message with secret",
                fields=[{"field": "secret", "message": SECRET_API_KEY}],
            )

    store = InMemoryServerTimezoneStore()
    service = ServerTimezoneService(
        store,
        cast(Any, _FailingResolver()),
        tmp_path / "config.yaml",
    )

    async def run() -> None:
        with pytest.raises(ServerTimezoneError) as error:
            await service.get_view()
        assert error.value.status_code == expected_status
        assert error.value.code == code
        assert error.value.fields == []
        assert SECRET_API_KEY not in error.value.message
        assert SECRET_API_KEY not in str(error.value)

    asyncio.run(run())


def test_timezone_service_accepts_async_change_hook(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, _config())
    store = InMemoryServerTimezoneStore()
    resolver = ServerTimezoneResolver(store, config_path)
    seen: list[str] = []

    async def hook(timezone: str) -> None:
        seen.append(timezone)

    service = ServerTimezoneService(store, resolver, config_path, on_changed=hook)

    async def run() -> None:
        await resolver.resolve()
        view = await service.update(
            ServerTimezoneUpdateInput(timezone="Europe/Berlin", expected_version=0)
        )
        assert view.timezone == "Europe/Berlin"
        assert view.version == 1

    asyncio.run(run())
    assert seen == ["Europe/Berlin"]
