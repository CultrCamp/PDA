import asyncio
import json
import logging
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text

from connection_fields import postgres_fields, postgres_input, redis_fields, redis_input
from pda_api.server import (
    ROOT,
    create_server_app,
    create_server_app_from_config,
    load_boot_install_config,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    resolve_config_path,
    write_install_config,
)
from pda_persistence.server_timezone import (
    PostgresServerTimezoneStore,
    ServerTimezoneRecord,
)
from test_auth import Authenticator, post

ORIGIN = "https://testserver"
SECRET = "sk-boot-provider-secret-never-logged"
MODEL = "synthetic-chat"


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


class _SyntheticProvider:
    """Loopback OpenAI-compatible HTTP server requiring the configured API key."""

    def __init__(self, expected_key: str) -> None:
        self.expected_key = expected_key
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def _authorized(self) -> bool:
                return (
                    self.headers.get("Authorization") == f"Bearer {outer.expected_key}"
                )

            def _send_json(self, status: int, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path != "/v1/models":
                    self._send_json(404, {"error": {"message": "not found"}})
                    return
                if not self._authorized():
                    self._send_json(401, {"error": {"message": "unauthorized"}})
                    return
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [{"id": MODEL, "object": "model"}],
                    },
                )

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                if self.path != "/v1/chat/completions":
                    self._send_json(404, {"error": {"message": "not found"}})
                    return
                if not self._authorized():
                    self._send_json(401, {"error": {"message": "unauthorized"}})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                chunks = [
                    {
                        "id": "chatcmpl-boot",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "합성 Provider "},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-boot",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "응답입니다."},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-boot",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    },
                    {
                        "id": "chatcmpl-boot",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 2,
                            "total_tokens": 5,
                        },
                    },
                ]
                for chunk in chunks:
                    self.wfile.write(
                        (
                            "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
                        ).encode("utf-8")
                    )
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = _LoopbackServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _server_config(
    tmp_path: Path,
    postgres_dsn: str,
    redis_url: str,
    *,
    timezone: str = "Asia/Seoul",
) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(redis_url),
            "origin": ORIGIN,
            "timezone": timezone,
            "chat_keys_ref": tmp_path / "chat-keys.json",
            "provider_keys_ref": tmp_path / "provider-keys.json",
            "provider_slot_root": tmp_path / "slots",
            "mcp_schedule_data_dir": tmp_path / "schedule",
            "vapid_keys_ref": tmp_path / "vapid-keys.json",
            "llm_connect_timeout_seconds": 5.0,
        }
    )


def _setup_input(postgres_dsn: str, redis_url: str | None) -> dict[str, object]:
    return {
        "origin": ORIGIN,
        "timezone": "Asia/Seoul",
        "postgres": postgres_input(postgres_dsn),
        "redis": redis_input(redis_url),
    }


def _read_setup_token(capsys: pytest.CaptureFixture[str]) -> str:
    out = capsys.readouterr().out
    for line in out.splitlines():
        if line.startswith("setup_token="):
            return line.split("=", 1)[1]
    raise AssertionError(f"setup token was not printed to stdout: {out!r}")


def _headers(client: TestClient) -> dict[str, str]:
    return {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
    }


def _register_owner(client: TestClient, token: str) -> Authenticator:
    device = Authenticator()
    options = post(client, "setup-options", {"token": token})
    assert options.status_code == 200
    completed = post(
        client,
        "complete",
        {"credential": device.respond(options.json(), register=True)},
    )
    assert completed.status_code == 200
    return device


def test_load_boot_install_config_reports_identifiable_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cases = {
        "corrupt.yaml": ("server: [unterminated", "config_corrupt"),
        "version.yaml": (
            yaml.safe_dump({"schema_version": 99, "server": {}}),
            "unsupported_schema_version",
        ),
        "invalid.yaml": (
            yaml.safe_dump(
                {
                    "schema_version": 1,
                    "server": {
                        "postgres_host": "db.test",
                        "postgres_database": "pda",
                        "postgres_username": "owner",
                        "origin": "http://insecure.test",
                    },
                }
            ),
            "invalid_config",
        ),
    }
    for name, (content, expected_code) in cases.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as error:
            load_boot_install_config(path)
        assert error.value.code == 2
        assert f"install_config_error code={expected_code}" in caplog.text
        assert SECRET not in caplog.text


def test_load_boot_install_config_returns_none_for_missing_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "missing.yaml"
    with caplog.at_level(logging.WARNING):
        assert load_boot_install_config(path) is None
    assert "install_config_missing" in caplog.text
    assert SECRET not in caplog.text


def test_create_server_app_from_config_returns_bootstrap_app_when_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    app = create_server_app_from_config()
    assert len(_read_setup_token(capsys)) >= 40
    assert not list(tmp_path.iterdir())
    with TestClient(app, base_url="https://localhost:9444") as client:
        status = client.get("/api/v1/setup/bootstrap/status")
        assert status.status_code == 200
        assert status.json()["required"] is True
        assert status.json()["config_file"] == "config.yaml"


def test_generated_yaml_reboots_server_applies_providers_and_chats(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)

    with _SyntheticProvider(SECRET) as provider:
        endpoint = f"http://127.0.0.1:{provider.port}/v1"
        app = create_server_app(
            config,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
        )
        with TestClient(app, base_url=ORIGIN) as client:
            device = _register_owner(client, _read_setup_token(capsys))
            created = client.post(
                "/api/v1/providers",
                headers=_headers(client),
                json={
                    "provider_key": "synthetic",
                    "endpoint": endpoint,
                    "capabilities": ["llm"],
                    "capability_models": {"llm": MODEL},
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
            completed = client.post(
                "/api/v1/setup/complete",
                headers=_headers(client),
                json=_setup_input(postgres_dsn, fake_redis_url),
            )
            assert completed.status_code == 200
            integrations = client.get("/api/v1/integrations")
            assert integrations.status_code == 200
            bundled = [
                item
                for item in integrations.json()["items"]
                if item["source"] == "bundled"
            ]
            assert {item["label"] for item in bundled} == {"시계", "달력", "일정"}
            assert all(item["enabled"] for item in bundled)
            by_label = {item["label"]: item for item in bundled}
            clock_tools = client.get(
                f"/api/v1/integrations/{by_label['시계']['id']}/tools"
            )
            assert clock_tools.status_code == 200
            assert {tool["name"] for tool in clock_tools.json()["items"]} == {
                "clock.now",
                "clock.convert",
            }
            calendar_tools = client.get(
                f"/api/v1/integrations/{by_label['달력']['id']}/tools"
            )
            assert calendar_tools.status_code == 200
            assert {tool["name"] for tool in calendar_tools.json()["items"]} == {
                "calendar.today",
                "calendar.add_days",
                "calendar.weekday",
                "calendar.d_day",
            }
            deleted = client.delete(
                f"/api/v1/providers/{provider_id}",
                headers=_headers(client),
            )
            assert deleted.status_code == 204

        assert SECRET in config_path.read_text(encoding="utf-8")
        install = load_install_config(config_path)
        assert install.providers[0].provider_key == "synthetic"
        assert install.providers[0].api_key == SECRET

        restarted = create_server_app(
            install.server,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
            boot_providers=install.providers,
        )
        with (
            caplog.at_level(logging.INFO),
            TestClient(restarted, base_url=ORIGIN) as client,
        ):
            options = post(client, "login-options")
            assert options.status_code == 200
            logged_in = post(
                client,
                "complete",
                {"credential": device.respond(options.json(), register=False)},
            )
            assert logged_in.status_code == 200

            restarted_integrations = client.get("/api/v1/integrations")
            assert restarted_integrations.status_code == 200
            restarted_bundled = [
                item
                for item in restarted_integrations.json()["items"]
                if item["source"] == "bundled"
            ]
            assert {item["label"] for item in restarted_bundled} == {
                "시계",
                "달력",
                "일정",
            }
            providers = client.get("/api/v1/providers")
            assert providers.status_code == 200
            items = providers.json()["items"]
            assert [
                (
                    item["provider_key"],
                    item["endpoint"],
                    item["capability_models"],
                    item["has_secret"],
                )
                for item in items
            ] == [("synthetic", endpoint, {"llm": MODEL}, True)]
            assert SECRET not in providers.text
            assert client.get("/api/v1/setup/status").json()["completed"] is True
            assert client.get("/api/v1/conversations/active").status_code == 200
            turn = client.post(
                "/api/v1/turns",
                headers={
                    **_headers(client),
                    "Idempotency-Key": str(uuid4()),
                },
                json={"text": "안녕"},
            )
            assert turn.status_code == 202
            deadline = time.monotonic() + 10
            messages: list[dict] = []
            while time.monotonic() < deadline:
                messages = client.get("/api/v1/messages").json()["items"]
                if any(
                    item["role"] == "assistant" and item["text"] for item in messages
                ):
                    break
                time.sleep(0.1)
            assert [
                item["text"] for item in messages if item["role"] == "assistant"
            ] == ["합성 Provider 응답입니다."]
            assert SECRET not in caplog.text
            assert "install_providers_applied count=1" in caplog.text


def test_server_boot_wires_and_closes_job_scheduler(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    first = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(first, base_url=ORIGIN) as client:
        device = _register_owner(client, _read_setup_token(capsys))
        assert first.state.job_scheduler is None
        assert first.state.job_repository is None

    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(restarted, base_url=ORIGIN) as client:
        options = post(client, "login-options")
        assert options.status_code == 200
        logged_in = post(
            client,
            "complete",
            {"credential": device.respond(options.json(), register=False)},
        )
        assert logged_in.status_code == 200
        assert restarted.state.job_repository is not None
        assert restarted.state.job_scheduler is not None
        assert restarted.state.job_owner_id is not None
        diagnostics = client.get("/api/v1/ops/diagnostics")
        assert diagnostics.status_code == 200
        assert set(diagnostics.json()["scheduler"]) == {
            "queued",
            "running",
            "paused",
            "retry_wait",
            "cancel_pending",
            "cancelled",
            "succeeded",
            "failed",
            "dead_letter",
        }
    assert restarted.state.job_scheduler is None
    assert restarted.state.job_repository is None
    assert restarted.state.job_owner_id is None


def test_restart_backfills_completed_setup_for_existing_install(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    with _SyntheticProvider(SECRET) as provider:
        endpoint = f"http://127.0.0.1:{provider.port}/v1"
        app = create_server_app(
            config,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
        )
        with TestClient(app, base_url=ORIGIN) as client:
            device = _register_owner(client, _read_setup_token(capsys))
            created = client.post(
                "/api/v1/providers",
                headers=_headers(client),
                json={
                    "provider_key": "synthetic",
                    "endpoint": endpoint,
                    "capabilities": ["llm"],
                    "capability_models": {"llm": MODEL},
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
            assert client.get("/api/v1/setup/status").json()["completed"] is False

        restarted = create_server_app(
            config,
            migrations_dir=ROOT / "migrations",
            config_path=config_path,
        )
        with TestClient(restarted, base_url=ORIGIN) as client:
            options = post(client, "login-options")
            assert options.status_code == 200
            logged_in = post(
                client,
                "complete",
                {"credential": device.respond(options.json(), register=False)},
            )
            assert logged_in.status_code == 200
            status = client.get("/api/v1/setup/status")
            assert status.status_code == 200
            assert status.json()["completed"] is True
            assert SECRET not in status.text
    install = load_install_config(config_path)
    assert [item.provider_key for item in install.providers] == ["synthetic"]
    assert install.providers[0].api_key == SECRET


def test_boot_rejects_invalid_provider_settings_with_identifiable_error(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    app = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        _register_owner(client, _read_setup_token(capsys))

    invalid_provider = InstallProviderConfig(
        provider_key="blocked",
        endpoint="http://169.254.169.254/v1",
    )
    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
        boot_providers=(invalid_provider,),
    )
    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(InstallConfigError) as error,
        TestClient(restarted, base_url=ORIGIN),
    ):
        pass
    assert error.value.code == "provider_apply_failed"
    assert "install_provider_apply_failed" in caplog.text


def test_bootstrap_config_file_keeps_setup_open_until_completed(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    app = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        device = _register_owner(client, _read_setup_token(capsys))
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        assert status.json()["completed"] is False
        assert status.json()["config_file"] == "config.yaml"

    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(restarted, base_url=ORIGIN) as client:
        options = post(client, "login-options")
        assert options.status_code == 200
        logged_in = post(
            client,
            "complete",
            {"credential": device.respond(options.json(), register=False)},
        )
        assert logged_in.status_code == 200
        status = client.get("/api/v1/setup/status")
        assert status.status_code == 200
        assert status.json()["completed"] is False


def test_env_vars_and_dotenv_do_not_affect_config_and_pda_config_file_selects_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "selected.yaml"
    server = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "pda",
            "postgres_username": "owner",
            "origin": "https://companion.example.test",
            "timezone": "Europe/Berlin",
            "auth_mode": "enforce",
            "chat_logging": False,
        }
    )
    write_install_config(config_path, InstallConfig(server=server, providers=()))
    (tmp_path / ".env").write_text(
        "PDA_POSTGRES_DSN=postgresql://evil@127.0.0.1:1/evil\n"
        "PDA_ORIGIN=https://evil.example.test\n"
        "PDA_AUTH_MODE=disabled\n"
        "PDA_CONFIG_FILE=/nonexistent/should-not-be-read-from-dotenv.yaml\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config_path))
    monkeypatch.setenv("PDA_POSTGRES_DSN", "postgresql://evil@127.0.0.1:1/evil")
    monkeypatch.setenv("PDA_ORIGIN", "https://evil.example.test")
    monkeypatch.setenv("PDA_AUTH_MODE", "disabled")
    monkeypatch.setenv("PDA_DEBUG", "1")
    monkeypatch.setenv("PDA_CHAT_LOGGING", "1")
    monkeypatch.setenv("REDIS_HOST", "evil.example.test")

    assert resolve_config_path() == config_path
    loaded = load_boot_install_config(config_path)
    assert loaded is not None
    assert loaded.server.postgres_dsn == server.postgres_dsn
    assert loaded.server.origin == server.origin
    assert loaded.server.timezone == server.timezone

    app = create_server_app_from_config()
    assert app.state.setup_settings.server.postgres_dsn == server.postgres_dsn
    assert app.state.setup_settings.server.origin == server.origin
    assert app.state.setup_settings.server.debug is False
    assert app.state.setup_settings.server.chat_logging is False
    assert app.state.setup_settings.config_path == config_path
    assert app.state.auth.settings.origin == server.origin
    assert app.state.auth.settings.mode == "enforce"

    monkeypatch.delenv("PDA_CONFIG_FILE")
    assert resolve_config_path() == Path("deploy/config.yaml")


def _db_execute(dsn: str, sql: str, params: dict[str, object] | None = None) -> None:
    async def run() -> None:
        engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session, session.begin():
                await session.execute(text(sql), params or {})
        finally:
            await engine.dispose()

    asyncio.run(run())


def _db_row(dsn: str, sql: str, params: dict[str, object] | None = None) -> Any:
    async def run() -> Any:
        engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session:
                return (await session.execute(text(sql), params or {})).first()
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _db_timezone_record(dsn: str) -> ServerTimezoneRecord | None:
    async def run() -> ServerTimezoneRecord | None:
        engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
        sessions = create_sessionmaker(engine)
        try:
            return await PostgresServerTimezoneStore(sessions).get()
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _db_sync_timezone(dsn: str, timezone: str) -> ServerTimezoneRecord:
    async def run() -> ServerTimezoneRecord:
        engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
        sessions = create_sessionmaker(engine)
        try:
            return await PostgresServerTimezoneStore(sessions).sync_from_yaml(timezone)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _raw_timezone_row(dsn: str) -> tuple[object, object]:
    row = _db_row(
        dsn,
        "SELECT value::text, version FROM settings "
        "WHERE scope = 'server' AND key = 'timezone'",
    )
    assert row is not None
    return (row[0], row[1])


def _corrupt_timezone_row(dsn: str, version: int = 7) -> None:
    _db_execute(
        dsn,
        "UPDATE settings SET value = CAST(:value AS jsonb), version = :version "
        "WHERE scope = 'server' AND key = 'timezone'",
        {"value": '{"timezone": "Mars/Phobos"}', "version": version},
    )


def _bundled_by_label(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/v1/integrations")
    assert response.status_code == 200
    return {
        str(item["label"]): item
        for item in response.json()["items"]
        if item["source"] == "bundled"
    }


def _login(client: TestClient, device: Authenticator) -> None:
    options = post(client, "login-options")
    assert options.status_code == 200
    logged_in = post(
        client,
        "complete",
        {"credential": device.respond(options.json(), register=False)},
    )
    assert logged_in.status_code == 200


def test_boot_syncs_db_timezone_from_yaml_and_bundled_mcp_args(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    first = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(first, base_url=ORIGIN) as client:
        device = _register_owner(client, _read_setup_token(capsys))
        assert client.get("/api/v1/settings/timezone").json() == {
            "timezone": "Asia/Seoul",
            "version": 1,
        }

    # Simulate a stale DB row that disagrees with the YAML source of truth.
    assert _db_sync_timezone(postgres_dsn, "America/New_York") == (
        ServerTimezoneRecord("America/New_York", 2)
    )

    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(restarted, base_url=ORIGIN) as client:
        _login(client, device)
        status = client.get("/api/v1/settings/timezone")
        assert status.status_code == 200
        assert status.json() == {"timezone": "Asia/Seoul", "version": 3}
        bundled = _bundled_by_label(client)
        assert tuple(bundled["시계"]["args"]) == (
            "clock",
            "--timezone",
            "Asia/Seoul",
        )
        assert tuple(bundled["달력"]["args"]) == (
            "calendar",
            "--timezone",
            "Asia/Seoul",
        )

    assert _db_timezone_record(postgres_dsn) == ServerTimezoneRecord("Asia/Seoul", 3)
    assert restarted.state.server_timezone_service is None
    assert restarted.state.server_timezone_resolver is None
    assert restarted.state.server_timezone_store is None


def test_corrupt_db_row_falls_back_to_yaml_and_recovers_with_put(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    first = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(first, base_url=ORIGIN) as client:
        device = _register_owner(client, _read_setup_token(capsys))

    _corrupt_timezone_row(postgres_dsn)
    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(restarted, base_url=ORIGIN) as client:
        _login(client, device)
        repaired = client.get("/api/v1/settings/timezone")
        assert repaired.status_code == 200
        assert repaired.json() == {"timezone": "Asia/Seoul", "version": 8}

        _corrupt_timezone_row(postgres_dsn)
        row_before = _raw_timezone_row(postgres_dsn)
        fallback = client.get("/api/v1/settings/timezone")
        assert fallback.status_code == 200
        assert fallback.json() == {"timezone": "Asia/Seoul", "version": 0}
        assert _raw_timezone_row(postgres_dsn) == row_before

        recovered = client.put(
            "/api/v1/settings/timezone",
            headers=_headers(client),
            json={"timezone": "Europe/Berlin", "expected_version": 0},
        )
        assert recovered.status_code == 200
        assert recovered.json() == {
            "timezone": "Europe/Berlin",
            "version": 8,
        }
        resolver = restarted.state.server_timezone_resolver
        assert resolver.timezone_name == "Europe/Berlin"
        assert resolver.snapshot.version == 8
        assert resolver.zoneinfo == ZoneInfo("Europe/Berlin")

    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert _db_timezone_record(postgres_dsn) == ServerTimezoneRecord("Europe/Berlin", 8)
    assert restarted.state.server_timezone_service is None
    assert restarted.state.server_timezone_resolver is None
    assert restarted.state.server_timezone_store is None


def test_runtime_timezone_change_applies_immediately_and_survives_restart(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    schedule_dir = config.mcp_schedule_data_dir
    schedule_dir.mkdir(parents=True, exist_ok=True)
    schedule_file = schedule_dir / "default.json"
    schedule_file.write_text(
        json.dumps(
            {
                "version": 1,
                "resource": "default",
                "items": [
                    {
                        "id": "item-1",
                        "kind": "event",
                        "title": "치과",
                        "at": "2026-01-01T09:00:00+09:00",
                        "at_utc": "2026-01-01T00:00:00Z",
                        "timezone": "Asia/Seoul",
                        "repeat": "none",
                        "created_at": "2025-12-31T00:00:00Z",
                        "updated_at": "2025-12-31T00:00:00Z",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    schedule_before = schedule_file.read_bytes()

    first = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(first, base_url=ORIGIN) as client:
        device = _register_owner(client, _read_setup_token(capsys))

    restarted = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(restarted, base_url=ORIGIN) as client:
        _login(client, device)
        initial = client.get("/api/v1/settings/timezone")
        assert initial.status_code == 200
        assert initial.json() == {"timezone": "Asia/Seoul", "version": 1}
        before_bundled = _bundled_by_label(client)
        assert tuple(before_bundled["시계"]["args"]) == (
            "clock",
            "--timezone",
            "Asia/Seoul",
        )
        assert tuple(before_bundled["달력"]["args"]) == (
            "calendar",
            "--timezone",
            "Asia/Seoul",
        )
        assert tuple(before_bundled["일정"]["args"]) == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Asia/Seoul",
        )
        conversation_before = _db_row(
            postgres_dsn, "SELECT created_at FROM conversation LIMIT 1"
        )
        assert conversation_before is not None

        updated = client.put(
            "/api/v1/settings/timezone",
            headers=_headers(client),
            json={"timezone": "Europe/Berlin", "expected_version": 1},
        )
        assert updated.status_code == 200
        assert updated.json() == {"timezone": "Europe/Berlin", "version": 2}

        resolver = restarted.state.server_timezone_resolver
        assert resolver.timezone_name == "Europe/Berlin"
        assert resolver.zoneinfo == ZoneInfo("Europe/Berlin")
        assert resolver.snapshot.version == 2
        assert client.get("/api/v1/settings/timezone").json() == {
            "timezone": "Europe/Berlin",
            "version": 2,
        }
        after_bundled = _bundled_by_label(client)
        assert tuple(after_bundled["시계"]["args"]) == (
            "clock",
            "--timezone",
            "Europe/Berlin",
        )
        assert tuple(after_bundled["달력"]["args"]) == (
            "calendar",
            "--timezone",
            "Europe/Berlin",
        )
        assert tuple(after_bundled["일정"]["args"]) == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Europe/Berlin",
        )
        # Changing the service timezone must not rewrite already stored items.
        assert schedule_file.read_bytes() == schedule_before

        schedule_integration = after_bundled["일정"]

        async def call_schedule(
            name: str, arguments: dict[str, object]
        ) -> dict[str, object]:
            return await restarted.state.mcp_manager.call_tool(
                UUID(str(schedule_integration["owner_id"])),
                UUID(str(schedule_integration["id"])),
                name,
                arguments,
            )

        portal = client.portal
        assert portal is not None
        created = portal.call(
            call_schedule,
            "schedule.create",
            {
                "resource": "default",
                "kind": "event",
                "title": "새 일정",
                "at": "2026-01-02T09:00:00",
            },
        )
        created_item = cast(dict[str, Any], created["item"])
        assert created_item["timezone"] == "Europe/Berlin"
        assert created_item["at"] == "2026-01-02T09:00:00+01:00"
        assert created_item["at_utc"] == "2026-01-02T08:00:00Z"

        updated_result = portal.call(
            call_schedule,
            "schedule.update",
            {
                "resource": "default",
                "id": "item-1",
                "title": "치과 재방문",
            },
        )
        updated_item = cast(dict[str, Any], updated_result["item"])
        assert updated_item["timezone"] == "Asia/Seoul"
        assert updated_item["at"] == "2026-01-01T09:00:00+09:00"
        assert updated_item["at_utc"] == "2026-01-01T00:00:00Z"

        conversation_after = _db_row(
            postgres_dsn, "SELECT created_at FROM conversation LIMIT 1"
        )
        assert conversation_after == conversation_before

    assert restarted.state.server_timezone_service is None
    assert restarted.state.server_timezone_resolver is None
    assert restarted.state.server_timezone_store is None
    stored_payload = json.loads(schedule_file.read_text(encoding="utf-8"))
    stored_items = {
        cast(str, item["id"]): item
        for item in cast(list[dict[str, Any]], stored_payload["items"])
    }
    assert stored_items["item-1"]["timezone"] == "Asia/Seoul"
    assert stored_items["item-1"]["title"] == "치과 재방문"
    assert stored_items["item-1"]["at_utc"] == "2026-01-01T00:00:00Z"
    new_items = [item for key, item in stored_items.items() if key != "item-1"]
    assert len(new_items) == 1
    assert new_items[0]["timezone"] == "Europe/Berlin"
    assert new_items[0]["at_utc"] == "2026-01-02T08:00:00Z"
    assert load_install_config(config_path).server.timezone == "Europe/Berlin"
    assert _db_timezone_record(postgres_dsn) == ServerTimezoneRecord("Europe/Berlin", 2)

    install = load_install_config(config_path)
    final_app = create_server_app(
        install.server,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
        boot_providers=install.providers,
    )
    with TestClient(final_app, base_url=ORIGIN) as client:
        _login(client, device)
        assert client.get("/api/v1/settings/timezone").json() == {
            "timezone": "Europe/Berlin",
            "version": 2,
        }
        final_bundled = _bundled_by_label(client)
        assert tuple(final_bundled["시계"]["args"]) == (
            "clock",
            "--timezone",
            "Europe/Berlin",
        )
        assert tuple(final_bundled["달력"]["args"]) == (
            "calendar",
            "--timezone",
            "Europe/Berlin",
        )
        assert tuple(final_bundled["일정"]["args"]) == (
            "schedule",
            "--data-dir",
            str(schedule_dir.resolve()),
            "--resources",
            "default",
            "--timezone",
            "Europe/Berlin",
        )
    assert final_app.state.server_timezone_service is None
    assert final_app.state.server_timezone_resolver is None
    assert final_app.state.server_timezone_store is None


def test_runtime_timezone_change_applies_to_notifications_without_restart(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.yaml"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    write_install_config(config_path, InstallConfig(server=config, providers=()))
    fixed = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    app = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=config_path,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        _register_owner(client, _read_setup_token(capsys))
        saved = client.put(
            "/api/v1/settings/notifications",
            headers=_headers(client),
            json={
                "expected_version": 0,
                "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"},
                "quiet_exempt": ["CRITICAL", "HIGH"],
            },
        )
        assert saved.status_code == 200, saved.text
        policy_before = saved.json()

        notifications = app.state.notifications
        assert notifications.timezone == ZoneInfo("Asia/Seoul")
        assert (
            notifications.routing("NORMAL", now=fixed).deferred_by_quiet_hours is True
        )
        orchestrator = app.state.notification_orchestrator
        assert orchestrator is not None
        assert orchestrator.service.timezone == ZoneInfo("Asia/Seoul")

        changed = client.put(
            "/api/v1/settings/timezone",
            headers=_headers(client),
            json={"timezone": "America/New_York", "expected_version": 1},
        )
        assert changed.status_code == 200, changed.text

        assert notifications.timezone == ZoneInfo("America/New_York")
        assert (
            notifications.routing("NORMAL", now=fixed).deferred_by_quiet_hours is False
        )
        assert orchestrator.service.timezone == ZoneInfo("America/New_York")

        policy_after = client.get("/api/v1/settings/notifications")
        assert policy_after.status_code == 200
        assert policy_after.json()["quiet_hours"] == policy_before["quiet_hours"]
        assert policy_after.json()["version"] == policy_before["version"]
