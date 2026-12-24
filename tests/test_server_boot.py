import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient

from pda_api.server import (
    ROOT,
    create_env_app,
    load_boot_install_config,
)
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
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
    tmp_path: Path, postgres_dsn: str, redis_url: str
) -> ServerEnvConfig:
    return ServerEnvConfig.from_mapping(
        {
            "PDA_POSTGRES_DSN": postgres_dsn,
            "PDA_REDIS_URL": redis_url,
            "PDA_ORIGIN": ORIGIN,
            "PDA_TIMEZONE": "Asia/Seoul",
            "PDA_CHAT_KEYS_REF": str(tmp_path / "chat-keys.json"),
            "PDA_PROVIDER_KEYS_REF": str(tmp_path / "provider-keys.json"),
            "PDA_PROVIDER_SLOT_ROOT": str(tmp_path / "slots"),
            "PDA_VAPID_KEYS_REF": str(tmp_path / "vapid-keys.json"),
            "PDA_CONFIG_FILE": str(tmp_path / "config.yaml"),
            "PDA_LLM_CONNECT_TIMEOUT_SECONDS": "5",
        }
    )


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
        "missing.yaml": (None, "config_missing"),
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
                        "postgres_dsn": "postgresql://db.test/pda",
                        "origin": "http://insecure.test",
                    },
                }
            ),
            "invalid_config",
        ),
    }
    for name, (content, expected_code) in cases.items():
        path = tmp_path / name
        if content is not None:
            path.write_text(content, encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as error:
            load_boot_install_config(path)
        assert error.value.code == 2
        assert f"install_config_error code={expected_code}" in caplog.text
        assert SECRET not in caplog.text


def test_generated_yaml_reboots_server_applies_providers_and_chats(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    token_path = tmp_path / "setup-token.txt"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)

    with _SyntheticProvider(SECRET) as provider:
        endpoint = f"http://127.0.0.1:{provider.port}/v1"
        app = create_env_app(
            config,
            migrations_dir=ROOT / "migrations",
            setup_token_output=token_path,
            config_path=config_path,
        )
        with TestClient(app, base_url=ORIGIN) as client:
            device = _register_owner(client, token_path.read_text().strip())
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
                json={
                    "origin": ORIGIN,
                    "timezone": "Asia/Seoul",
                    "postgres_dsn": postgres_dsn,
                    "redis_url": fake_redis_url,
                },
            )
            assert completed.status_code == 200
            deleted = client.delete(
                f"/api/v1/providers/{provider_id}",
                headers=_headers(client),
            )
            assert deleted.status_code == 204

        assert SECRET in config_path.read_text(encoding="utf-8")
        install = load_install_config(config_path)
        assert install.providers[0].provider_key == "synthetic"
        assert install.providers[0].api_key == SECRET

        restarted = create_env_app(
            install.server,
            migrations_dir=ROOT / "migrations",
            setup_token_output=tmp_path / "token2.txt",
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


def test_boot_rejects_invalid_provider_settings_with_identifiable_error(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_path = tmp_path / "config.yaml"
    token_path = tmp_path / "setup-token.txt"
    config = _server_config(tmp_path, postgres_dsn, fake_redis_url)
    app = create_env_app(
        config,
        migrations_dir=ROOT / "migrations",
        setup_token_output=token_path,
        config_path=config_path,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        _register_owner(client, token_path.read_text().strip())

    invalid_provider = InstallProviderConfig(
        provider_key="blocked",
        endpoint="http://169.254.169.254/v1",
    )
    restarted = create_env_app(
        config,
        migrations_dir=ROOT / "migrations",
        setup_token_output=tmp_path / "token2.txt",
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
