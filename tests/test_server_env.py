from pathlib import Path

import pytest

from pda_persistence.env_config import (
    ServerEnvConfig,
    build_redis_client,
    ensure_key_ring,
)
from pda_persistence.install_config import resolve_config_path, specified_config_path


def test_server_config_with_redis_fields() -> None:
    cfg = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "app",
            "postgres_username": "u",
            "postgres_password": "p",
            "redis_host": "redis.example.test",
            "redis_port": 6380,
            "redis_username": "app_user",
            "redis_password": "secret!with!bang",
            "redis_db": 2,
            "redis_tls": True,
            "redis_key_prefix": "app:",
            "redis_channel_prefix": "app:ch:",
            "origin": "https://localhost:9444",
            "auth_mode": "enforce",
            "llm_include_stream_usage": False,
            "chat_logging": True,
        }
    )
    assert cfg.postgres_dsn == "postgresql://u:p@db.example.test:5432/app"
    assert cfg.redis_host == "redis.example.test"
    assert cfg.redis_port == 6380
    assert cfg.redis_username == "app_user"
    assert cfg.redis_password == "secret!with!bang"
    assert cfg.redis_db == 2
    assert cfg.redis_tls is True
    assert cfg.redis_key_prefix == "app:"
    assert cfg.llm_include_stream_usage is False
    assert cfg.chat_logging is True

    client = build_redis_client(cfg)
    assert client is not None
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["host"] == "redis.example.test"
    assert kwargs["port"] == 6380
    assert kwargs["username"] == "app_user"
    assert kwargs["password"] == "secret!with!bang"
    assert kwargs["db"] == 2


def test_postgres_dsn_is_built_from_individual_fields_with_escaping() -> None:
    cfg = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 6543,
            "postgres_database": "app db",
            "postgres_username": "user@example",
            "postgres_password": "p@ss:word/with?chars",
            "postgres_sslmode": "require",
        }
    )
    assert cfg.postgres_dsn == (
        "postgresql://user%40example:p%40ss%3Aword%2Fwith%3Fchars@"
        "db.example.test:6543/app%20db?sslmode=require"
    )


def test_ensure_key_ring_is_idempotent(tmp_path: Path) -> None:
    ring_path = tmp_path / "secrets" / "keys.json"
    c1 = ensure_key_ring(ring_path, 1)
    ct, ver = c1.encrypt("hello", b"ctx")
    c2 = ensure_key_ring(ring_path, 1)
    assert c2.decrypt(ct, ver, b"ctx") == "hello"


def test_config_path_env_var_only_selects_the_config_file(
    tmp_path: Path, monkeypatch
) -> None:
    selected = tmp_path / "custom.yaml"
    monkeypatch.setenv("PDA_CONFIG_FILE", str(selected))
    assert specified_config_path() == selected
    assert resolve_config_path() == selected
    assert resolve_config_path(tmp_path / "explicit.yaml") == tmp_path / "explicit.yaml"
    monkeypatch.delenv("PDA_CONFIG_FILE")
    assert specified_config_path() is None
    assert resolve_config_path() == Path("deploy/config.yaml")


def test_env_config_variables_do_not_change_server_config(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PDA_POSTGRES_DSN", "postgresql://evil@127.0.0.1:1/evil")
    monkeypatch.setenv("PDA_ORIGIN", "https://evil.example.test")
    monkeypatch.setenv("PDA_AUTH_MODE", "disabled")
    monkeypatch.setenv("REDIS_HOST", "evil.example.test")
    monkeypatch.setenv("PDA_DEBUG", "1")
    monkeypatch.setenv("PDA_CHAT_LOGGING", "1")
    cfg = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "pda",
            "postgres_username": "owner",
            "origin": "https://companion.example.test",
        }
    )
    assert cfg.postgres_dsn == "postgresql://owner@db.example.test:5432/pda"
    assert cfg.origin == "https://companion.example.test"
    assert cfg.auth_mode == "enforce"
    assert cfg.redis_host is None
    assert cfg.debug is False
    assert cfg.chat_logging is False
    assert "PDA_TOOL_APPROVAL_KEY_REF" not in ServerEnvConfig.model_fields


def test_log_file_defaults_to_none_and_accepts_a_path(tmp_path: Path) -> None:
    base = {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
    }
    assert ServerEnvConfig.model_validate(base).log_file is None
    assert ServerEnvConfig.model_validate({**base, "log_file": ""}).log_file is None
    assert ServerEnvConfig.model_validate({**base, "log_file": "  "}).log_file is None
    target = tmp_path / "logs" / "server.log"
    configured = ServerEnvConfig.model_validate({**base, "log_file": str(target)})
    assert configured.log_file == target


def test_log_rotation_config_defaults_and_validation() -> None:
    base = {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
    }
    default = ServerEnvConfig.model_validate(base)
    assert default.log_max_bytes == 10 * 1024 * 1024
    assert default.log_backup_count == 5

    configured = ServerEnvConfig.model_validate(
        {**base, "log_max_bytes": 2048, "log_backup_count": 0}
    )
    assert configured.log_max_bytes == 2048
    assert configured.log_backup_count == 0

    for overrides in (
        {"log_max_bytes": 0},
        {"log_max_bytes": 1023},
        {"log_max_bytes": 1_073_741_825},
        {"log_backup_count": -1},
        {"log_backup_count": 101},
    ):
        with pytest.raises(ValueError):
            ServerEnvConfig.model_validate({**base, **overrides})


def test_mcp_cwd_allowlist_is_part_of_server_config() -> None:
    cfg = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "mcp_cwd_allowlist": ["/srv/mcp", "/opt/mcp"],
        }
    )
    assert cfg.mcp_cwd_allowlist == ("/srv/mcp", "/opt/mcp")
    default = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
        }
    )
    assert default.mcp_cwd_allowlist == ()
    assert default.context_capture_step_max_bytes == 262_144
    assert default.context_capture_total_max_bytes == 52_428_800


def test_context_capture_limit_config_validation() -> None:
    base = {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
    }
    configured = ServerEnvConfig.model_validate(
        {
            **base,
            "context_capture_step_max_bytes": 1024,
            "context_capture_total_max_bytes": 4096,
        }
    )
    assert configured.context_capture_step_max_bytes == 1024
    assert configured.context_capture_total_max_bytes == 4096
    boundary = ServerEnvConfig.model_validate(
        {
            **base,
            "context_capture_step_max_bytes": 64,
            "context_capture_total_max_bytes": 64,
        }
    )
    assert boundary.context_capture_step_max_bytes == 64
    assert boundary.context_capture_total_max_bytes == 64
    for overrides in (
        {"context_capture_step_max_bytes": 63},
        {"context_capture_total_max_bytes": 2_147_483_648},
        {
            "context_capture_step_max_bytes": 1024,
            "context_capture_total_max_bytes": 512,
        },
    ):
        with pytest.raises(ValueError):
            ServerEnvConfig.model_validate({**base, **overrides})
