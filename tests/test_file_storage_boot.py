"""Boot wiring for the FileStorageProvider (ADR-041, issue #419)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from connection_fields import postgres_fields, redis_fields
from pda_api import server as server_module
from pda_api.server import ROOT, create_server_app
from pda_file_storage import (
    DEFAULT_ROOT_DIR,
    SystemFileIOConfig,
    SystemFileIOProvider,
)
from pda_logging import shutdown_logging
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config

ORIGIN = "https://testserver"


def _server_config(
    tmp_path: Path, postgres_dsn: str, redis_url: str
) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(redis_url),
            "origin": ORIGIN,
            "timezone": "Asia/Seoul",
            "chat_keys_ref": tmp_path / "chat-keys.json",
            "provider_keys_ref": tmp_path / "provider-keys.json",
            "provider_slot_root": tmp_path / "slots",
            "mcp_schedule_data_dir": tmp_path / "schedule",
            "vapid_keys_ref": tmp_path / "vapid-keys.json",
            "llm_connect_timeout_seconds": 5.0,
        }
    )


def _install_config(root: Path) -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "pda",
                "postgres_username": "owner",
                "origin": "https://localhost:9444",
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(),
        file_storage=SystemFileIOConfig(root_dir=str(root)),
    )


def _raw_server() -> dict[str, object]:
    return {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
        "origin": "https://localhost:9444",
        "timezone": "Asia/Seoul",
    }


def test_create_server_app_builds_configured_provider_without_disk_io(
    tmp_path: Path,
) -> None:
    root = tmp_path / "files"
    app = create_server_app(
        _server_config(
            tmp_path,
            "postgresql://owner:pw@db.example.test/pda",
            "redis://127.0.0.1:6379/0",
        ),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.adapter_type == "system_file_io"
    assert provider.fingerprint == SystemFileIOProvider(str(root)).fingerprint
    assert not root.exists()


def test_create_server_app_defaults_to_default_file_storage_config(
    tmp_path: Path,
) -> None:
    app = create_server_app(
        _server_config(
            tmp_path,
            "postgresql://owner:pw@db.example.test/pda",
            "redis://127.0.0.1:6379/0",
        ),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
    )

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(DEFAULT_ROOT_DIR).fingerprint


def test_lifespan_closes_file_storage_on_shutdown(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
) -> None:
    root = tmp_path / "files"
    app = create_server_app(
        _server_config(tmp_path, postgres_dsn, fake_redis_url),
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
        boot_file_storage=SystemFileIOConfig(root_dir=str(root)),
    )
    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert not root.exists()

    with TestClient(app, base_url=ORIGIN):
        assert app.state.file_storage is provider
        assert not root.exists()
        chat = app.state.chat
        assert chat is not None
        assert chat._attachments._file_storage is provider

    assert app.state.file_storage is None


def test_create_server_app_from_config_applies_file_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    root = tmp_path / "custom-files"
    write_install_config(config_path, _install_config(root))
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    try:
        app = server_module.create_server_app_from_config()
    finally:
        shutdown_logging(timeout=2.0)

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(str(root)).fingerprint
    assert not root.exists()


def test_create_server_app_from_config_defaults_when_file_storage_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"schema_version": 1, "server": _raw_server()}, sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    try:
        app = server_module.create_server_app_from_config()
    finally:
        shutdown_logging(timeout=2.0)

    provider = app.state.file_storage
    assert isinstance(provider, SystemFileIOProvider)
    assert provider.fingerprint == SystemFileIOProvider(DEFAULT_ROOT_DIR).fingerprint


def test_create_server_app_from_config_rejects_unknown_file_storage_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-file-storage-secret-never-logged"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": _raw_server(),
                "file_storage": {"adapter_type": secret},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )

    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(SystemExit) as error,
    ):
        server_module.create_server_app_from_config()

    assert error.value.code == 2
    assert "install_config_error code=invalid_config" in caplog.text
    assert secret not in caplog.text
