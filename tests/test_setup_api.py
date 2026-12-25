import asyncio
import logging
import os
import secrets
import time
from pathlib import Path

import httpx2
import pytest
import yaml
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
from pda_api.setup import SetupSettings, install_setup
from pda_persistence.auth import MemoryAuthStore
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import load_install_config
from pda_persistence.providers import InMemoryProviderStore
from pda_persistence.settings import ChatCipher
from test_auth import Authenticator
from test_auth import setup as register_owner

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
        app, AuthSettings(origin=ORIGIN, attempt_limit=200), MemoryAuthStore()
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


@pytest.mark.parametrize(
    "bad_timezone",
    [
        "",
        "   ",
        "+09:00",
        "KST",
        "Mars/Phobos",
        "../Asia/Seoul",
        "Asia/Seoul\x00",
        "A" * 65,
    ],
)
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
        assert validated.json()["errors"] == [
            {
                "field": "timezone",
                "code": "invalid_timezone",
                "message": "유효한 IANA 시간대를 입력해 주세요.",
            }
        ]

        completed = _post_setup(client, "/complete", body)
        assert completed.status_code == 422
        assert completed.json()["code"] == "invalid_server_config"
        assert completed.json()["fields"] == [
            {
                "field": "timezone",
                "code": "invalid_timezone",
                "message": "유효한 IANA 시간대를 입력해 주세요.",
            }
        ]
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
        assert set(raw) == {"schema_version", "server", "providers"}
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
