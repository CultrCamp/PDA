"""Server UI locale settings API, manifest, and setup integration tests (issue #229)."""

from __future__ import annotations

import asyncio
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_api.auth import AuthSettings, install_auth
from pda_api.bootstrap_setup import create_bootstrap_setup_app
from pda_api.main import create_app
from pda_api.provider_service import ProviderAPISettings
from pda_api.providers import install_providers
from pda_api.server_locale import ServerLocaleService
from pda_api.setup import (
    SetupSettings,
    backfill_setup_completion,
    install_setup,
)
from pda_api.static_routes import install_pwa_static_routes
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.env_config import SUPPORTED_LOCALES, ServerEnvConfig
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import (
    InstallConfig,
    InstallProviderConfig,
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
    ServerLocaleUnavailable,
)
from pda_persistence.settings import ChatCipher
from pda_persistence.setup_state import InMemorySetupStateStore
from test_auth import Authenticator
from test_auth import setup as register_owner

ORIGIN = "https://testserver"
PUBLIC_DIR = Path(__file__).resolve().parents[1] / "apps/web/public"
SECRET_API_KEY = "sk-locale-api-secret-never-exposed"
SECRET_DB_PASSWORD = "db-locale-api-secret-never-exposed"
SECRET_REDIS_PASSWORD = "redis-locale-api-secret-never-exposed"


def _config(locale: str = "ko") -> InstallConfig:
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
            timezone="Asia/Seoul",
            locale=locale,
        ),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "model-a"},
                api_key=SECRET_API_KEY,
            ),
        ),
    )


def _offline_server(locale: str = "ko") -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "pda",
            "postgres_username": "owner",
            "origin": ORIGIN,
            "timezone": "Asia/Seoul",
            "locale": locale,
        }
    )


def _make_app(
    tmp_path: Path,
    *,
    store: Any = None,
    locale: str = "ko",
) -> tuple[TestClient, Path, str, Any, ServerLocaleResolver]:
    config_path = tmp_path / "deploy" / "config.yaml"
    write_install_config(config_path, _config(locale))
    store = store if store is not None else InMemoryServerLocaleStore()
    resolver = ServerLocaleResolver(store, config_path, fallback_locale=locale)
    asyncio.run(resolver.initialize())
    service = ServerLocaleService(store, resolver, config_path)
    app = create_app(origin=ORIGIN)
    auth = install_auth(
        app, AuthSettings(origin=ORIGIN, attempt_limit=200), MemoryNormalizedAuthStore()
    )
    app.state.server_locale_store = store
    app.state.server_locale_resolver = resolver
    app.state.server_locale_service = service
    install_pwa_static_routes(
        app,
        dist_path=tmp_path / "dist",
        models_path=tmp_path / "models",
        public_fallback_dir=PUBLIC_DIR,
    )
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


def test_locale_get_public_and_setup_mode_returns_nulls(tmp_path: Path) -> None:
    app = create_app(origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/settings/locale")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "locale": None,
            "version": None,
            "supported": list(SUPPORTED_LOCALES),
        }


def test_bootstrap_setup_app_locale_and_manifest_use_setup_mode(
    tmp_path: Path,
) -> None:
    app = create_bootstrap_setup_app(
        config_path=tmp_path / "config.yaml",
        dist_path=tmp_path / "dist",
        models_path=tmp_path / "models",
    )
    with TestClient(app, base_url="https://localhost:9444") as client:
        locale_response = client.get("/api/v1/settings/locale")
        assert locale_response.status_code == 200
        assert locale_response.headers["cache-control"] == "no-store"
        assert locale_response.json() == {
            "locale": None,
            "version": None,
            "supported": list(SUPPORTED_LOCALES),
        }
        manifest = client.get("/manifest.webmanifest")
        assert manifest.status_code == 200
        assert manifest.json()["lang"] == "ko"


def test_locale_api_enforces_auth_csrf_origin_and_no_store(tmp_path: Path) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        assert client.get("/api/v1/settings/locale").status_code == 200
        assert (
            client.put(
                "/api/v1/settings/locale",
                json={"locale": "ja", "expected_version": 1},
                headers={"Origin": ORIGIN},
            ).status_code
            == 401
        )
        assert register_owner(client, token, Authenticator()).status_code == 200

        initial = client.get("/api/v1/settings/locale")
        assert initial.status_code == 200
        assert initial.json() == {
            "locale": "ko",
            "version": 1,
            "supported": list(SUPPORTED_LOCALES),
        }
        assert initial.headers["cache-control"] == "no-store"

        payload = {"locale": "ja", "expected_version": 1}
        assert (
            client.put(
                "/api/v1/settings/locale",
                json=payload,
                headers={"Origin": ORIGIN},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/locale",
                json=payload,
                headers=_headers(client, csrf="wrong-token"),
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/locale",
                json=payload,
                headers=_headers(client, origin="https://evil.test"),
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/v1/settings/locale",
                json=payload,
                headers={
                    "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or ""
                },
            ).status_code
            == 403
        )
        assert load_install_config(config_path).server.locale == "ko"
        assert resolver.locale == "ko"
        assert resolver.snapshot.version == 1
        assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)

        updated = client.put(
            "/api/v1/settings/locale",
            json=payload,
            headers=_headers(client),
        )
        assert updated.status_code == 200
        assert updated.json() == {"locale": "ja", "version": 2}
        assert updated.headers["cache-control"] == "no-store"

    assert load_install_config(config_path).server.locale == "ja"
    assert asyncio.run(store.get()) == ServerLocaleRecord("ja", 2)
    assert resolver.locale == "ja"
    assert resolver.snapshot.version == 2


@pytest.mark.parametrize("bad_locale", [None, 123])
def test_locale_api_rejects_non_string_locale_with_invalid_locale_envelope(
    bad_locale: object, tmp_path: Path
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/locale",
            json={"locale": bad_locale, "expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == 422
        payload = response.json()
        assert payload["code"] == "invalid_locale"
        assert payload["message"] == translate_server_message("invalid_locale", "ko")
        assert payload["fields"] == [
            {
                "field": "locale",
                "code": "invalid_locale",
                "message": translate_server_message("invalid_locale", "ko"),
            }
        ]
        assert "trace_id" in payload

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
    assert resolver.locale == "ko"
    assert resolver.snapshot.version == 1


def test_locale_api_missing_locale_keeps_invalid_request(tmp_path: Path) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/locale",
            json={"expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == 422
        assert response.json()["code"] == "invalid_request"

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
    assert resolver.locale == "ko"


@pytest.mark.parametrize(
    "bad_locale",
    ["", "   ", "fr", "ko-KR", "zh", "ja-JP", "en-US", "KO", "zh-cn", "ko\nja"],
)
def test_locale_api_rejects_unsupported_locale(
    bad_locale: str, tmp_path: Path
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/locale",
            json={"locale": bad_locale, "expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == 422
        payload = response.json()
        assert payload["code"] == "invalid_locale"
        assert payload["message"] == translate_server_message("invalid_locale", "ko")
        assert payload["fields"] == [
            {
                "field": "locale",
                "code": "invalid_locale",
                "message": translate_server_message("invalid_locale", "ko"),
            }
        ]
        assert "trace_id" in payload

    assert config_path.read_bytes() == before
    assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
    assert resolver.locale == "ko"
    assert resolver.snapshot.version == 1


def test_locale_api_trims_and_preserves_yaml_secrets_and_permissions(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, config_path, token, _, resolver = _make_app(tmp_path)
    original = load_install_config(config_path)
    with caplog.at_level("INFO"), client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/locale",
            json={"locale": "  ja  ", "expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == 200
        assert response.json() == {"locale": "ja", "version": 2}
        assert "server_locale_updated locale=ja version=2" in caplog.text
        for secret in (
            SECRET_API_KEY,
            SECRET_DB_PASSWORD,
            SECRET_REDIS_PASSWORD,
        ):
            assert secret not in response.text
            assert secret not in caplog.text

    loaded = load_install_config(config_path)
    assert loaded.server.locale == "ja"
    assert loaded.server.timezone == original.server.timezone
    assert loaded.server.postgres_password == SECRET_DB_PASSWORD
    assert loaded.server.redis_password == SECRET_REDIS_PASSWORD
    assert loaded.server.origin == original.server.origin
    assert loaded.server.postgres_host == original.server.postgres_host
    assert loaded.providers == original.providers
    assert loaded.providers[0].api_key == SECRET_API_KEY
    if os.name != "nt":
        assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert resolver.locale == "ja"


def test_locale_api_rejects_stale_version_without_changing_state(
    tmp_path: Path,
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/settings/locale").json()["version"] == 1
        first = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert first.status_code == 200
        yaml_before = config_path.read_bytes()

        stale = client.put(
            "/api/v1/settings/locale",
            json={"locale": "en", "expected_version": 1},
            headers=_headers(client),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "server_locale_conflict"
        assert stale.json()["message"] == translate_server_message(
            "server_locale_conflict", "ja"
        )
        future = client.put(
            "/api/v1/settings/locale",
            json={"locale": "en", "expected_version": 99},
            headers=_headers(client),
        )
        assert future.status_code == 409
        assert future.json()["code"] == "server_locale_conflict"

    assert config_path.read_bytes() == yaml_before
    assert load_install_config(config_path).server.locale == "ja"
    assert asyncio.run(store.get()) == ServerLocaleRecord("ja", 2)
    assert resolver.locale == "ja"
    assert resolver.snapshot.version == 2


@pytest.mark.parametrize("target_locale", ["ja", "en"])
def test_locale_api_live_switch_translates_subsequent_errors(
    target_locale: str, tmp_path: Path
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        switched = client.put(
            "/api/v1/settings/locale",
            json={"locale": target_locale, "expected_version": 1},
            headers=_headers(client),
        )
        assert switched.status_code == 200
        assert switched.json() == {"locale": target_locale, "version": 2}
        assert resolver.locale == target_locale

        conflict = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ko", "expected_version": 1},
            headers=_headers(client),
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "server_locale_conflict"
        assert conflict.json()["message"] == translate_server_message(
            "server_locale_conflict", target_locale
        )

        invalid = client.put(
            "/api/v1/settings/locale",
            json={"locale": "fr", "expected_version": 2},
            headers=_headers(client),
        )
        assert invalid.status_code == 422
        payload = invalid.json()
        assert payload["code"] == "invalid_locale"
        assert payload["message"] == translate_server_message(
            "invalid_locale", target_locale
        )
        assert payload["fields"] == [
            {
                "field": "locale",
                "code": "invalid_locale",
                "message": translate_server_message("invalid_locale", target_locale),
            }
        ]

        current = client.get("/api/v1/settings/locale")
        assert current.status_code == 200
        assert current.json() == {
            "locale": target_locale,
            "version": 2,
            "supported": list(SUPPORTED_LOCALES),
        }

    assert load_install_config(config_path).server.locale == target_locale
    assert asyncio.run(store.get()) == ServerLocaleRecord(target_locale, 2)
    assert resolver.locale == target_locale


@pytest.mark.parametrize(
    ("state", "expected_status", "expected_code"),
    [
        ("missing", 503, "server_locale_yaml_missing"),
        ("corrupt", 500, "server_locale_yaml_invalid"),
    ],
)
def test_locale_api_maps_yaml_missing_and_corrupt(
    state: str,
    expected_status: int,
    expected_code: str,
    tmp_path: Path,
) -> None:
    client, config_path, token, store, resolver = _make_app(tmp_path)
    if state == "missing":
        config_path.unlink()
        before = None
    else:
        config_path.write_text(
            f"server: [unterminated\n# {SECRET_API_KEY}\n", encoding="utf-8"
        )
        before = config_path.read_bytes()

    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == expected_status
        payload = response.json()
        assert payload["code"] == expected_code
        assert payload["message"] == translate_server_message(expected_code, "ko")
        assert "fields" not in payload
        assert SECRET_API_KEY not in response.text
        assert SECRET_DB_PASSWORD not in response.text
        assert SECRET_REDIS_PASSWORD not in response.text

    if before is not None:
        assert config_path.read_bytes() == before
    else:
        assert not config_path.exists()
    assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
    assert resolver.locale == "ko"
    assert resolver.snapshot.version == 1


def test_locale_api_maps_yaml_write_failure_and_preserves_state(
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
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert response.status_code == 500
        payload = response.json()
        assert payload["code"] == "server_locale_write_failed"
        assert payload["message"] == translate_server_message(
            "server_locale_write_failed", "ko"
        )
        assert SECRET_API_KEY not in response.text

    assert config_path.read_bytes() == before
    assert [item.name for item in config_path.parent.iterdir()] == ["config.yaml"]
    assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
    assert resolver.locale == "ko"
    assert resolver.snapshot.version == 1


class _FailingUpdateStore(InMemoryServerLocaleStore):
    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: Any = None,
    ) -> ServerLocaleRecord:
        raise ServerLocaleUnavailable


class _UnavailableStore:
    async def get(self) -> ServerLocaleRecord | None:
        raise ServerLocaleUnavailable

    async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord:
        raise ServerLocaleUnavailable

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: Any = None,
    ) -> ServerLocaleRecord:
        raise ServerLocaleUnavailable


def test_locale_api_maps_storage_unavailable_and_missing_service(
    tmp_path: Path,
) -> None:
    client, config_path, token, store, resolver = _make_app(
        tmp_path, store=_FailingUpdateStore()
    )
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        put_response = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert put_response.status_code == 503
        assert put_response.json()["code"] == "server_locale_unavailable"
        assert put_response.json()["message"] == translate_server_message(
            "server_locale_unavailable", "ko"
        )
        assert config_path.read_bytes() == before
        assert asyncio.run(store.get()) == ServerLocaleRecord("ko", 1)
        assert resolver.locale == "ko"

        cast(FastAPI, client.app).state.server_locale_service = None
        missing_get = client.get("/api/v1/settings/locale")
        assert missing_get.status_code == 200
        assert missing_get.json() == {
            "locale": None,
            "version": None,
            "supported": list(SUPPORTED_LOCALES),
        }
        missing_put = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert missing_put.status_code == 503
        assert missing_put.json()["code"] == "server_locale_unavailable"


def test_locale_api_maps_unavailable_store_on_get(tmp_path: Path) -> None:
    client, config_path, token, _, _ = _make_app(
        tmp_path, store=_UnavailableStore()
    )
    before = config_path.read_bytes()
    with client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        response = client.get("/api/v1/settings/locale")
        assert response.status_code == 503
        assert response.json()["code"] == "server_locale_unavailable"
        assert response.json()["message"] == translate_server_message(
            "server_locale_unavailable", "ko"
        )
    assert config_path.read_bytes() == before


def test_manifest_reflects_current_locale(tmp_path: Path) -> None:
    setup_app = create_app(origin=ORIGIN)
    install_pwa_static_routes(
        setup_app,
        dist_path=tmp_path / "dist",
        models_path=tmp_path / "models",
        public_fallback_dir=PUBLIC_DIR,
    )
    with TestClient(setup_app, base_url=ORIGIN) as setup_client:
        setup_manifest = setup_client.get("/manifest.webmanifest")
        assert setup_manifest.status_code == 200
        assert setup_manifest.headers["content-type"].startswith(
            "application/manifest+json"
        )
        assert setup_manifest.headers["cache-control"] == "no-store"
        assert setup_manifest.json()["lang"] == "ko"

    client, config_path, token, store, resolver = _make_app(tmp_path)
    with client:
        initial = client.get("/manifest.webmanifest")
        assert initial.status_code == 200
        assert initial.json()["lang"] == "ko"

        assert register_owner(client, token, Authenticator()).status_code == 200
        first = client.put(
            "/api/v1/settings/locale",
            json={"locale": "ja", "expected_version": 1},
            headers=_headers(client),
        )
        assert first.status_code == 200
        after_ja = client.get("/manifest.webmanifest")
        assert after_ja.status_code == 200
        assert after_ja.headers["cache-control"] == "no-store"
        assert after_ja.json()["lang"] == "ja"

        second = client.put(
            "/api/v1/settings/locale",
            json={"locale": "en", "expected_version": 2},
            headers=_headers(client),
        )
        assert second.status_code == 200
        after_en = client.get("/manifest.webmanifest")
        assert after_en.status_code == 200
        assert after_en.json()["lang"] == "en"

    assert load_install_config(config_path).server.locale == "en"
    assert asyncio.run(store.get()) == ServerLocaleRecord("en", 3)
    assert resolver.locale == "en"


def _cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


def _transport() -> httpx2.MockTransport:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://compat.example.test/v1/models":
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"id": "compat-model", "object": "model"}],
                },
            )
        return httpx2.Response(503, json={"error": {"message": "unavailable"}})

    return httpx2.MockTransport(handler)


def _create_provider(client: TestClient) -> str:
    response = client.post(
        "/api/v1/providers",
        headers=_headers(client),
        json={
            "provider_key": "primary",
            "endpoint": "https://compat.example.test/v1",
            "capabilities": ["llm"],
            "capability_models": {"llm": "compat-model"},
            "api_key": SECRET_API_KEY,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _test_provider(client: TestClient, provider_id: str) -> httpx2.Response:
    return client.post(
        f"/api/v1/providers/{provider_id}/test",
        headers=_headers(client),
    )


def test_setup_complete_preserves_saved_locale_and_syncs_locale_store(
    tmp_path: Path,
) -> None:
    app = create_app(origin=ORIGIN)
    auth = install_auth(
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
    install_setup(
        app,
        settings=SetupSettings(config_path=config_path, server=_offline_server()),
    )
    locale_store = InMemoryServerLocaleStore()
    asyncio.run(locale_store.sync_from_yaml("ja"))
    resolver = ServerLocaleResolver(locale_store, config_path, fallback_locale="ko")
    resolver.set_snapshot(ServerLocaleSnapshot("ja", 1))
    locale_service = ServerLocaleService(locale_store, resolver, config_path)
    app.state.server_locale_store = locale_store
    app.state.server_locale_resolver = resolver
    app.state.server_locale_service = locale_service
    token = secrets.token_urlsafe(32)
    asyncio.run(auth.bootstrap(token, time.time() + 600))

    with TestClient(app, base_url=ORIGIN) as client:
        assert register_owner(client, token, Authenticator()).status_code == 200
        provider_id = _create_provider(client)
        assert _test_provider(client, provider_id).json()["status"] == "ok"
        completed = client.post("/api/v1/setup/complete", headers=_headers(client))
        assert completed.status_code == 200

        locale_view = client.get("/api/v1/settings/locale")
        assert locale_view.status_code == 200
        assert locale_view.json() == {
            "locale": "ja",
            "version": 1,
            "supported": list(SUPPORTED_LOCALES),
        }

    assert load_install_config(config_path).server.locale == "ja"
    assert asyncio.run(locale_store.get()) == ServerLocaleRecord("ja", 1)
    assert resolver.locale == "ja"
    assert resolver.snapshot.version == 1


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
                api_key=SECRET_API_KEY,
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


def test_backfill_setup_completion_syncs_locale_service(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    server = _offline_server(locale="ko")
    write_install_config(config_path, InstallConfig(server=server, providers=()))
    state = InMemorySetupStateStore()
    repository, owner_id = _backfill_repository()
    locale_store = InMemoryServerLocaleStore()
    resolver = ServerLocaleResolver(locale_store, config_path, fallback_locale="ko")
    service = ServerLocaleService(locale_store, resolver, config_path)
    effective_server = server.model_copy(update={"locale": "ja"})

    result = asyncio.run(
        backfill_setup_completion(
            config_path=config_path,
            server=effective_server,
            state=state,
            repository=repository,
            owner_id=owner_id,
            locale_service=service,
        )
    )

    assert result is True
    assert state.completed is True
    assert load_install_config(config_path).server.locale == "ja"
    assert asyncio.run(locale_store.get()) == ServerLocaleRecord("ja", 1)
    assert resolver.locale == "ja"
    assert resolver.snapshot.version == 1
