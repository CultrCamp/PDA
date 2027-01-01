import asyncio
import hashlib
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from connection_fields import postgres_input, redis_input
from pda_api import bootstrap_setup
from pda_api.bootstrap_setup import create_bootstrap_setup_app
from pda_api.server import ROOT, create_server_app
from pda_api.setup_token import (
    SETUP_TOKEN_TTL_SECONDS,
    hash_setup_token,
    verify_setup_token,
)
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import load_install_config
from test_auth import Authenticator
from test_auth import post as post_webauthn
from test_auth import setup as register_owner
from test_server_boot import _headers, _read_setup_token, _SyntheticProvider
from timezone_cases import INVALID_TIMEZONE_ERROR, INVALID_TIMEZONES

ORIGIN = "https://testserver"
SECRET = "sk-bootstrap-provider-secret-never-exposed"
SETUP_TOKEN_EXPIRED_MESSAGE = (
    "Setup Token이 만료되었습니다. 서버를 다시 시작해 새 Setup Token을 발급받아 주세요."
)


class _FakeTime:
    def __init__(self) -> None:
        self.monotonic_value = 1000.0
        self.wall_value = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.monotonic_value

    def time(self) -> float:
        return self.wall_value


def _app(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    on_saved: Callable[[], None] | None = None,
    token_ttl_seconds: float = SETUP_TOKEN_TTL_SECONDS,
) -> tuple[FastAPI, Path, str]:
    config_path = tmp_path / "config.yaml"
    app = create_bootstrap_setup_app(
        config_path=config_path,
        dist_path=tmp_path / "dist",
        models_path=tmp_path / "models",
        on_saved=on_saved,
        token_ttl_seconds=token_ttl_seconds,
    )
    return app, config_path, _read_setup_token(capsys)


def _input(postgres_dsn: str, redis_url: str | None) -> dict[str, object]:
    return {
        "origin": ORIGIN,
        "timezone": "Asia/Seoul",
        "postgres": postgres_input(postgres_dsn),
        "redis": redis_input(redis_url),
    }


def test_bootstrap_shell_marks_bootstrap_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<!doctype html><html><head></head><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    app = create_bootstrap_setup_app(
        config_path=tmp_path / "config.yaml",
        dist_path=dist,
        models_path=tmp_path / "models",
    )
    _read_setup_token(capsys)
    with TestClient(app, base_url="https://localhost:9444") as client:
        response = client.get("/")
        assert response.status_code == 200
        assert '<meta name="pda-bootstrap" content="true" />' in response.text
        assert response.headers["cache-control"] == "no-cache"


def test_setup_token_hash_and_verify() -> None:
    token = "example-setup-token"
    digest = hash_setup_token(token)
    assert SETUP_TOKEN_TTL_SECONDS == 1800
    assert digest == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert len(digest) == 64
    assert digest != token
    assert verify_setup_token(token, digest) is True
    assert verify_setup_token("wrong-token", digest) is False
    assert verify_setup_token(token, "0" * 64) is False


def test_bootstrap_setup_docstring_declares_stdout_only_token_contract() -> None:
    doc = bootstrap_setup.__doc__ or ""
    assert "stdout" in doc
    assert "volume" not in doc.lower()


def test_bootstrap_token_expiry_rejects_validate_and_complete(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys, token_ttl_seconds=0)
    body = _input(postgres_dsn, fake_redis_url)
    headers = {"X-Setup-Token": token}
    with TestClient(app, base_url="https://localhost:9444") as client:
        validated = client.post(
            "/api/v1/setup/bootstrap/validate", headers=headers, json=body
        )
        assert validated.status_code == 401
        assert validated.json()["code"] == "setup_token_expired"
        assert validated.json()["message"] == SETUP_TOKEN_EXPIRED_MESSAGE

        completed = client.post(
            "/api/v1/setup/bootstrap/complete", headers=headers, json=body
        )
        assert completed.status_code == 401
        assert completed.json()["code"] == "setup_token_expired"
        assert completed.json()["message"] == SETUP_TOKEN_EXPIRED_MESSAGE
    assert not config_path.exists()


def test_bootstrap_status_reports_expired_token_and_guidance(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, _, _ = _app(tmp_path, capsys, token_ttl_seconds=0)
    with TestClient(app, base_url="https://localhost:9444") as client:
        response = client.get("/api/v1/setup/bootstrap/status")
        assert response.status_code == 200
        payload = response.json()
        assert payload["required"] is True
        assert payload["token_expired"] is True
        assert payload["token_guidance"] == SETUP_TOKEN_EXPIRED_MESSAGE


@pytest.mark.parametrize(
    ("base_url", "expected_origin"),
    [
        ("https://localhost:9444", "https://localhost:9444"),
        ("https://pda.example.test", "https://pda.example.test"),
        ("https://pda.example.test:443", "https://pda.example.test"),
        ("https://192.168.0.10:9444", "https://192.168.0.10:9444"),
    ],
)
def test_bootstrap_status_defaults_origin_to_request_host(
    base_url: str,
    expected_origin: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, _, _ = _app(tmp_path, capsys)
    with TestClient(app, base_url=base_url) as client:
        response = client.get("/api/v1/setup/bootstrap/status")
        assert response.status_code == 200
        assert response.json()["defaults"]["origin"] == expected_origin


def test_bootstrap_token_ttl_uses_monotonic_clock_not_wall_clock(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock = _FakeTime()
    monkeypatch.setattr(bootstrap_setup, "time", clock)
    app, config_path, token = _app(tmp_path, capsys, token_ttl_seconds=60)
    body = _input(postgres_dsn, fake_redis_url)
    headers = {"X-Setup-Token": token}
    with TestClient(app, base_url="https://localhost:9444") as client:
        clock.wall_value += 10_000
        still_valid = client.post(
            "/api/v1/setup/bootstrap/validate", headers=headers, json=body
        )
        assert still_valid.status_code == 200
        assert still_valid.json() == {"valid": True, "errors": []}

        clock.monotonic_value += 61
        expired = client.post(
            "/api/v1/setup/bootstrap/validate", headers=headers, json=body
        )
        assert expired.status_code == 401
        assert expired.json()["code"] == "setup_token_expired"
        assert expired.json()["message"] == SETUP_TOKEN_EXPIRED_MESSAGE
    assert not config_path.exists()


def test_bootstrap_complete_is_atomic_one_time(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    saved: list[bool] = []
    app, config_path, token = _app(
        tmp_path, capsys, on_saved=lambda: saved.append(True)
    )
    first_started = threading.Event()
    release_first = threading.Event()
    real_validate = bootstrap_setup.validate_server_connection
    validate_calls: list[object] = []

    async def slow_validate(server, body, locale="ko"):
        validate_calls.append(body)
        first_started.set()
        await asyncio.to_thread(release_first.wait, 10)
        return await real_validate(server, body, locale)

    real_write = bootstrap_setup.write_install_config
    write_calls: list[Path] = []

    def counting_write(path, install):
        write_calls.append(path)
        return real_write(path, install)

    monkeypatch.setattr(bootstrap_setup, "validate_server_connection", slow_validate)
    monkeypatch.setattr(bootstrap_setup, "write_install_config", counting_write)
    body = _input(postgres_dsn, fake_redis_url)
    headers = {"X-Setup-Token": token}
    with (
        TestClient(app, base_url="https://localhost:9444") as client,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        first = pool.submit(
            client.post,
            "/api/v1/setup/bootstrap/complete",
            headers=headers,
            json=body,
        )
        try:
            assert first_started.wait(timeout=5)
            second = pool.submit(
                client.post,
                "/api/v1/setup/bootstrap/complete",
                headers=headers,
                json=body,
            )
            conflict = second.result(timeout=10)
        finally:
            release_first.set()
        completed = first.result(timeout=10)

    assert completed.status_code == 200
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "setup_in_progress"
    assert len(validate_calls) == 1
    assert write_calls == [config_path]
    assert saved == [True]
    assert load_install_config(config_path).server.postgres_dsn == postgres_dsn


def test_bootstrap_token_cannot_be_replayed_after_completion(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    headers = {"X-Setup-Token": token}
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete", headers=headers, json=body
        )
        assert completed.status_code == 200
        config_path.unlink()
        assert not config_path.exists()

        replayed_complete = client.post(
            "/api/v1/setup/bootstrap/complete", headers=headers, json=body
        )
        assert replayed_complete.status_code == 401
        assert replayed_complete.json()["code"] == "setup_token_invalid"

        replayed_validate = client.post(
            "/api/v1/setup/bootstrap/validate", headers=headers, json=body
        )
        assert replayed_validate.status_code == 401
        assert replayed_validate.json()["code"] == "setup_token_invalid"
    assert not config_path.exists()


def test_bootstrap_setup_prints_token_to_stdout_and_validates_connection(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    assert len(token) >= 40
    assert not (tmp_path / "setup-token.txt").exists()
    body = _input(postgres_dsn, fake_redis_url)
    with (
        caplog.at_level(logging.DEBUG),
        TestClient(app, base_url="https://localhost:9444") as client,
    ):
        status = client.get("/api/v1/setup/bootstrap/status")
        assert status.status_code == 200
        payload = status.json()
        assert payload["required"] is True
        assert payload["schema_version"] == 1
        assert payload["config_file"] == "config.yaml"
        assert payload["defaults"] == {
            "origin": "https://localhost:9444",
            "timezone": "Asia/Seoul",
            "auth_mode": "enforce",
        }
        assert payload["token_expired"] is False
        assert payload["token_guidance"] is None
        assert token not in status.text

        missing = client.post("/api/v1/setup/bootstrap/validate", json=body)
        assert missing.status_code == 401
        assert missing.json()["code"] == "setup_token_invalid"
        wrong = client.post(
            "/api/v1/setup/bootstrap/validate",
            json=body,
            headers={"X-Setup-Token": "wrong-token"},
        )
        assert wrong.status_code == 401

        invalid = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"X-Setup-Token": token},
            json={
                "origin": "http://insecure.example.test",
                "timezone": "Mars/Phobos",
                "postgres": {
                    "host": "bad host",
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
        assert invalid.json()["valid"] is False
        assert {item["field"] for item in invalid.json()["errors"]} == {
            "origin",
            "timezone",
            "postgres.host",
            "postgres.port",
            "redis.port",
            "redis.database",
        }
        timezone_errors = [
            item for item in invalid.json()["errors"] if item["field"] == "timezone"
        ]
        assert timezone_errors[0]["code"] == "invalid_timezone"
        assert "secret" not in invalid.text

        dsn_rejected = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"X-Setup-Token": token},
            json={
                "origin": ORIGIN,
                "timezone": "Asia/Seoul",
                "postgres_dsn": "postgresql://user:secret@db.example.test/app",
                "redis_url": "redis://redis.example.test:6379/0",
            },
        )
        assert dsn_rejected.status_code == 422
        assert "secret" not in dsn_rejected.text

        unreachable = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"X-Setup-Token": token},
            json=_input("postgresql://user:secret@127.0.0.1:1/app", None),
        )
        assert unreachable.status_code == 200
        assert unreachable.json()["valid"] is False
        assert unreachable.json()["errors"][0]["code"] == "postgres_unreachable"
        assert unreachable.json()["errors"][0]["field"] == "postgres"
        assert "secret" not in unreachable.text

        valid = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert valid.json() == {"valid": True, "errors": []}
        assert postgres_dsn not in valid.text
        assert fake_redis_url not in valid.text
        assert not config_path.exists()
        assert postgres_dsn not in caplog.text
        assert fake_redis_url not in caplog.text


@pytest.mark.parametrize("bad_timezone", INVALID_TIMEZONES)
def test_bootstrap_rejects_invalid_timezone_with_invalid_timezone_field(
    bad_timezone: str,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    body["timezone"] = bad_timezone
    with TestClient(app, base_url="https://localhost:9444") as client:
        validated = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert validated.status_code == 200
        assert validated.json()["valid"] is False
        assert validated.json()["errors"] == [INVALID_TIMEZONE_ERROR]

        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert completed.status_code == 422
        assert completed.json()["code"] == "invalid_server_config"
        assert completed.json()["fields"] == [INVALID_TIMEZONE_ERROR]
        assert not config_path.exists()


@pytest.mark.parametrize(
    ("submitted", "saved"),
    [
        ("  America/New_York  ", "America/New_York"),
        ("Asia/Calcutta", "Asia/Calcutta"),
    ],
)
def test_bootstrap_complete_trims_timezone_and_preserves_alias(
    submitted: str,
    saved: str,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    body["timezone"] = submitted
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert completed.status_code == 200
    assert load_install_config(config_path).server.timezone == saved


def test_bootstrap_complete_writes_install_yaml_without_secrets(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    saved: list[bool] = []
    app, config_path, token = _app(
        tmp_path, capsys, on_saved=lambda: saved.append(True)
    )
    body = _input(postgres_dsn, fake_redis_url)
    with (
        caplog.at_level(logging.DEBUG),
        TestClient(app, base_url="https://localhost:9444") as client,
    ):
        unauthorized = client.post("/api/v1/setup/bootstrap/complete", json=body)
        assert unauthorized.status_code == 401
        assert not config_path.exists()

        unreachable = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=_input("postgresql://user:secret@127.0.0.1:1/app", None),
        )
        assert unreachable.status_code == 422
        assert unreachable.json()["code"] == "invalid_server_config"
        assert not config_path.exists()
        assert saved == []

        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert completed.status_code == 200
        assert completed.json() == {
            "saved": True,
            "schema_version": 1,
            "restarting": True,
        }
        assert saved == [True]
        assert SECRET not in completed.text
        assert postgres_dsn not in completed.text
        assert fake_redis_url not in completed.text

        install = load_install_config(config_path)
        assert install.schema_version == 1
        assert install.server.origin == ORIGIN
        assert install.server.timezone == "Asia/Seoul"
        assert install.server.postgres_dsn == postgres_dsn
        assert install.server.redis_host == "127.0.0.1"
        assert install.server.redis_db == 0
        assert install.providers == ()
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert set(raw) == {"schema_version", "server", "providers"}
        assert raw["server"]["postgres_host"] == "127.0.0.1"
        assert raw["server"]["postgres_database"] == "postgres"
        assert raw["server"]["postgres_username"] == "postgres"
        assert raw["server"]["redis_host"] == "127.0.0.1"
        assert "postgres_dsn" not in raw["server"]
        assert "redis_url" not in raw["server"]
        if os.name == "posix":
            assert config_path.stat().st_mode & 0o777 == 0o600

        again = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert again.status_code == 409
        assert again.json()["code"] == "setup_already_configured"
        assert client.get("/api/v1/setup/bootstrap/status").json()["required"] is False
        assert postgres_dsn not in caplog.text
        assert fake_redis_url not in caplog.text


def test_bootstrap_complete_write_failure_cleans_up_and_retries(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    with TestClient(app, base_url="https://localhost:9444") as client:

        def fail_replace(_source, _target):
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", fail_replace)
        failed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert failed.status_code == 500
        assert failed.json()["code"] == "install_config_write_failed"
        assert not config_path.exists()
        assert list(config_path.parent.glob(f".{config_path.name}.*")) == []

        monkeypatch.undo()
        retried = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert retried.status_code == 200
        assert retried.json()["restarting"] is False
        assert load_install_config(config_path).server.postgres_dsn == postgres_dsn


def test_bootstrap_flow_boots_full_server_and_completes_without_resending_server_config(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert completed.status_code == 200

    monkeypatch.chdir(tmp_path)
    install = load_install_config(config_path)
    with _SyntheticProvider(SECRET) as provider:
        server_app = create_server_app(
            install.server,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
            boot_providers=install.providers,
        )
        with TestClient(server_app, base_url=ORIGIN) as client:
            setup_token = _read_setup_token(capsys)
            assert setup_token != token
            device = Authenticator()
            assert register_owner(client, setup_token, device).status_code == 200

            status = client.get("/api/v1/setup/status")
            assert status.status_code == 200
            assert status.json()["completed"] is False
            assert status.json()["server"]["origin"] == ORIGIN
            assert status.json()["server"]["postgres"]["host"] == "127.0.0.1"
            assert status.json()["server"]["postgres"]["database"] == "postgres"
            assert status.json()["server"]["redis"]["host"] == "127.0.0.1"
            assert status.json()["server"]["redis"]["port"] > 0
            assert postgres_dsn not in status.text
            assert fake_redis_url not in status.text

            endpoint = f"http://127.0.0.1:{provider.port}/v1"
            created = client.post(
                "/api/v1/providers",
                headers=_headers(client),
                json={
                    "provider_key": "synthetic",
                    "endpoint": endpoint,
                    "capabilities": ["llm"],
                    "capability_models": {"llm": "synthetic-chat"},
                    "api_key": SECRET,
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            tested = client.post(
                f"/api/v1/providers/{provider_id}/test",
                headers=_headers(client),
            )
            assert tested.json()["status"] == "ok"

            done = client.post("/api/v1/setup/complete", headers=_headers(client))
            assert done.status_code == 200
            assert done.json() == {"completed": True, "schema_version": 1}
            assert SECRET not in done.text
            assert postgres_dsn not in done.text

            final = load_install_config(config_path)
            assert final.server.postgres_dsn == postgres_dsn
            assert final.server.redis_host == "127.0.0.1"
            assert final.server.origin == ORIGIN
            assert [item.provider_key for item in final.providers] == ["synthetic"]
            assert final.providers[0].api_key == SECRET
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            assert "postgres_dsn" not in raw["server"]
            assert "redis_url" not in raw["server"]
            assert raw["server"]["postgres_host"] == "127.0.0.1"


def test_bootstrap_timezone_is_shown_in_setup_and_persists_after_restart(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    body["timezone"] = "America/New_York"
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=body,
        )
        assert completed.status_code == 200

    monkeypatch.chdir(tmp_path)
    install = load_install_config(config_path)
    assert install.server.timezone == "America/New_York"
    with _SyntheticProvider(SECRET) as provider:
        server_app = create_server_app(
            install.server,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
            boot_providers=install.providers,
        )
        with TestClient(server_app, base_url=ORIGIN) as client:
            setup_token = _read_setup_token(capsys)
            device = Authenticator()
            assert register_owner(client, setup_token, device).status_code == 200

            status = client.get("/api/v1/setup/status")
            assert status.status_code == 200
            assert status.json()["completed"] is False
            assert status.json()["server"]["timezone"] == "America/New_York"

            endpoint = f"http://127.0.0.1:{provider.port}/v1"
            created = client.post(
                "/api/v1/providers",
                headers=_headers(client),
                json={
                    "provider_key": "synthetic",
                    "endpoint": endpoint,
                    "capabilities": ["llm"],
                    "capability_models": {"llm": "synthetic-chat"},
                    "api_key": SECRET,
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            tested = client.post(
                f"/api/v1/providers/{provider_id}/test",
                headers=_headers(client),
            )
            assert tested.json()["status"] == "ok"

            done = client.post("/api/v1/setup/complete", headers=_headers(client))
            assert done.status_code == 200
            assert done.json() == {"completed": True, "schema_version": 1}

    final = load_install_config(config_path)
    assert final.server.timezone == "America/New_York"
    restarted_app = create_server_app(
        final.server,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
        boot_providers=final.providers,
    )
    with TestClient(restarted_app, base_url=ORIGIN) as client:
        options = post_webauthn(client, "login-options")
        assert options.status_code == 200
        logged_in = post_webauthn(
            client,
            "complete",
            {"credential": device.respond(options.json(), register=False)},
        )
        assert logged_in.status_code == 200
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        assert status.json()["server"]["timezone"] == "America/New_York"


def test_bootstrap_errors_follow_accept_language(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, _, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    headers = {"X-Setup-Token": token}
    with TestClient(app, base_url="https://localhost:9444") as client:
        missing = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={"Accept-Language": "ja-JP"},
            json=body,
        )
        assert missing.status_code == 401
        assert missing.json()["code"] == "setup_token_invalid"
        assert missing.json()["message"] == translate_server_message(
            "setup_token_invalid", "ja"
        )

        default_missing = client.post("/api/v1/setup/bootstrap/validate", json=body)
        assert default_missing.status_code == 401
        assert default_missing.json()["message"] == translate_server_message(
            "setup_token_invalid", "ko"
        )

        bad_timezone = _input(postgres_dsn, fake_redis_url)
        bad_timezone["timezone"] = "Mars/Phobos"
        invalid = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={**headers, "Accept-Language": "en-US"},
            json=bad_timezone,
        )
        assert invalid.status_code == 200
        assert invalid.json()["errors"] == [
            {
                "field": "timezone",
                "code": "invalid_timezone",
                "message": translate_server_message("invalid_timezone", "en"),
            }
        ]

        unreachable = client.post(
            "/api/v1/setup/bootstrap/validate",
            headers={**headers, "Accept-Language": "ja-JP"},
            json=_input("postgresql://user:secret@127.0.0.1:1/app", None),
        )
        assert unreachable.status_code == 200
        assert unreachable.json()["errors"] == [
            {
                "field": "postgres",
                "code": "postgres_unreachable",
                "message": translate_server_message("postgres_unreachable", "ja"),
            }
        ]

        invalid_complete = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={**headers, "Accept-Language": "en-US"},
            json=bad_timezone,
        )
        assert invalid_complete.status_code == 422
        assert invalid_complete.json()["code"] == "invalid_server_config"
        assert invalid_complete.json()["message"] == translate_server_message(
            "invalid_server_config", "en"
        )
        assert invalid_complete.json()["fields"] == [
            {
                "field": "timezone",
                "code": "invalid_timezone",
                "message": translate_server_message("invalid_timezone", "en"),
            }
        ]

        completed = client.post(
            "/api/v1/setup/bootstrap/complete", headers=headers, json=body
        )
        assert completed.status_code == 200
        conflict = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={**headers, "Accept-Language": "ja-JP"},
            json=body,
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "setup_already_configured"
        assert conflict.json()["message"] == translate_server_message(
            "setup_already_configured", "ja"
        )


def test_bootstrap_status_guidance_follows_accept_language(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, _, _ = _app(tmp_path, capsys, token_ttl_seconds=0)
    with TestClient(app, base_url="https://localhost:9444") as client:
        localized = client.get(
            "/api/v1/setup/bootstrap/status",
            headers={"Accept-Language": "ja-JP"},
        )
        assert localized.status_code == 200
        assert localized.json()["token_guidance"] == translate_server_message(
            "bootstrap_token_guidance", "ja"
        )
        default = client.get("/api/v1/setup/bootstrap/status")
        assert default.status_code == 200
        assert default.json()["token_guidance"] == translate_server_message(
            "bootstrap_token_guidance", "ko"
        )


def test_bootstrap_complete_persists_locale_and_defaults_to_ko(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    body["locale"] = "ja"
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token, "Accept-Language": "ja-JP"},
            json=body,
        )
        assert completed.status_code == 200
    assert load_install_config(config_path).server.locale == "ja"
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert raw["server"]["locale"] == "ja"

    default_dir = tmp_path / "default"
    default_dir.mkdir()
    default_app, default_path, default_token = _app(default_dir, capsys)
    with TestClient(default_app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": default_token},
            json=_input(postgres_dsn, fake_redis_url),
        )
        assert completed.status_code == 200
    assert load_install_config(default_path).server.locale == "ko"


def test_bootstrap_complete_accepts_nested_server_locale_alias(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    payload = {
        "server": _input(postgres_dsn, fake_redis_url),
        "locale": "zh-TW",
    }
    with TestClient(app, base_url="https://localhost:9444") as client:
        completed = client.post(
            "/api/v1/setup/bootstrap/complete",
            headers={"X-Setup-Token": token},
            json=payload,
        )
        assert completed.status_code == 200
    assert load_install_config(config_path).server.locale == "zh-TW"


@pytest.mark.parametrize("bad_locale", ["fr", 123, ""])
def test_bootstrap_rejects_invalid_locale_with_accept_language_message(
    bad_locale: object,
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, config_path, token = _app(tmp_path, capsys)
    body = _input(postgres_dsn, fake_redis_url)
    body["locale"] = bad_locale
    headers = {"X-Setup-Token": token, "Accept-Language": "en-US"}
    with TestClient(app, base_url="https://localhost:9444") as client:
        for path in (
            "/api/v1/setup/bootstrap/validate",
            "/api/v1/setup/bootstrap/complete",
        ):
            response = client.post(path, headers=headers, json=body)
            assert response.status_code == 422
            payload = response.json()
            assert payload["code"] == "invalid_locale"
            assert payload["message"] == translate_server_message(
                "invalid_locale", "en"
            )
            assert payload["fields"] == [
                {
                    "field": "locale",
                    "code": "invalid_locale",
                    "message": translate_server_message("invalid_locale", "en"),
                }
            ]
    assert not config_path.exists()
