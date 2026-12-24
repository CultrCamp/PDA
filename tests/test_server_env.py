from pathlib import Path

from pda_persistence.env_config import (
    ServerEnvConfig,
    build_redis_client,
    ensure_key_ring,
    parse_dotenv,
)


def test_parse_dotenv_and_server_env_config_with_redis_fields(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        """
# comment line
PDA_POSTGRES_DSN=postgresql://u:p@db.example.test:5432/app
REDIS_HOST=redis.example.test
REDIS_PORT=6380
REDIS_USERNAME=app_user
REDIS_PASSWORD=secret!with!bang
REDIS_DB=2
REDIS_KEY_PREFIX=app:
REDIS_CHANNEL_PREFIX=app:ch:
PDA_ORIGIN=https://localhost:9444
PDA_AUTH_MODE=enforce
PDA_LLM_INCLUDE_STREAM_USAGE=0
""",
        encoding="utf-8",
    )
    parsed = parse_dotenv(env_file)
    cfg = ServerEnvConfig.from_mapping(parsed)
    assert cfg.postgres_dsn == "postgresql://u:p@db.example.test:5432/app"
    assert cfg.redis_host == "redis.example.test"
    assert cfg.redis_port == 6380
    assert cfg.redis_username == "app_user"
    assert cfg.redis_password == "secret!with!bang"
    assert cfg.redis_db == 2
    assert cfg.redis_key_prefix == "app:"
    assert cfg.llm_include_stream_usage is False

    client = build_redis_client(cfg)
    assert client is not None
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["host"] == "redis.example.test"
    assert kwargs["port"] == 6380
    assert kwargs["username"] == "app_user"
    assert kwargs["password"] == "secret!with!bang"
    assert kwargs["db"] == 2


def test_ensure_key_ring_is_idempotent(tmp_path: Path) -> None:
    ring_path = tmp_path / "secrets" / "keys.json"
    c1 = ensure_key_ring(ring_path, 1)
    ct, ver = c1.encrypt("hello", b"ctx")
    c2 = ensure_key_ring(ring_path, 1)
    assert c2.decrypt(ct, ver, b"ctx") == "hello"


def test_legacy_tool_approval_key_env_is_ignored_without_error(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        """
PDA_POSTGRES_DSN=postgresql://u:p@db.example.test:5432/app
PDA_TOOL_APPROVAL_KEY_REF=/tmp/old.key
""",
        encoding="utf-8",
    )
    cfg = ServerEnvConfig.from_mapping(parse_dotenv(env_file))
    assert cfg.postgres_dsn == "postgresql://u:p@db.example.test:5432/app"
    assert not hasattr(cfg, "tool_approval_key_ref")
    assert "PDA_TOOL_APPROVAL_KEY_REF" not in ServerEnvConfig.model_fields


def test_mcp_allowlists_default_to_empty_and_parse_comma_lists() -> None:
    base = ServerEnvConfig.from_mapping(
        {"PDA_POSTGRES_DSN": "postgresql://u:p@db.example.test:5432/app"}
    )
    assert base.mcp_http_allowlist == ()
    assert base.mcp_command_allowlist == ()
    assert base.mcp_cwd_allowlist == ()
    assert base.mcp_timeout_seconds == 10.0
    assert base.mcp_max_concurrency == 4
    parsed = ServerEnvConfig.from_mapping(
        {
            "PDA_POSTGRES_DSN": "postgresql://u:p@db.example.test:5432/app",
            "PDA_MCP_HTTP_ALLOWLIST": "mcp.example.test, other.example.test",
            "PDA_MCP_COMMAND_ALLOWLIST": "python,/usr/bin/node",
            "PDA_MCP_CWD_ALLOWLIST": "/srv/mcp, /opt/mcp",
            "PDA_MCP_TIMEOUT_SECONDS": "5",
            "PDA_MCP_MAX_CONCURRENCY": "2",
        }
    )
    assert parsed.mcp_http_allowlist == ("mcp.example.test", "other.example.test")
    assert parsed.mcp_command_allowlist == ("python", "/usr/bin/node")
    assert parsed.mcp_cwd_allowlist == ("/srv/mcp", "/opt/mcp")
    assert parsed.mcp_timeout_seconds == 5.0
    assert parsed.mcp_max_concurrency == 2
