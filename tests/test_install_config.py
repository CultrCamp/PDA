import builtins
import copy
import errno
import logging
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from pydantic import ValidationError

import pda_persistence.install_config as install_config_module
from pda_file_storage import DEFAULT_ROOT_DIR, S3CompatibleConfig, SystemFileIOConfig
from pda_persistence.env_config import (
    ServerEnvConfig,
    ServerLoggingConfig,
    validate_timezone,
)
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    load_install_config_for_boot,
    normalize_install_config_mapping,
    normalize_server_logging_mapping,
    parse_normalized_install_yaml,
    render_install_yaml,
    render_normalized_install_yaml,
    write_install_config,
)

SECRET = "sk-install-config-secret-value-never-log"
SMOKE_PREPARE_SCRIPT = (
    Path(__file__).resolve().parents[1] / "deploy" / "prepare_chat_smoke.py"
)
SMOKE_SECRET_FILES = {
    "postgres-password",
    "postgres-url",
    "redis-url",
    "keys.json",
    "owner-password",
    "chat.json",
}


def _prepare_smoke_secrets(directory: Path) -> None:
    prepare = run_path(str(SMOKE_PREPARE_SCRIPT))["prepare"]
    prepare(directory)


def _server(**overrides: object) -> ServerEnvConfig:
    data: dict[str, object] = {
        "postgres_host": "db.example.test",
        "postgres_port": 5432,
        "postgres_database": "pda",
        "postgres_username": "owner",
        "postgres_password": "db-secret",
        "origin": "https://companion.example.test",
        "timezone": "Asia/Seoul",
    }
    data.update(overrides)
    return ServerEnvConfig.model_validate(data)


def _config() -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=_server(),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm", "embedding"],
                capability_models={"llm": "model-a", "embedding": "embed-a"},
                api_key=SECRET,
                queue={"concurrency": 2, "buffer_size": 4},
            ),
        ),
    )


def test_validate_timezone_accepts_iana_names_and_trims_whitespace() -> None:
    assert validate_timezone("Asia/Seoul") == "Asia/Seoul"
    assert validate_timezone("  Europe/Berlin  ") == "Europe/Berlin"
    assert validate_timezone("Asia/Seoul\n") == "Asia/Seoul"
    assert validate_timezone("UTC") == "UTC"
    assert validate_timezone("Etc/GMT+9") == "Etc/GMT+9"
    assert validate_timezone("Asia/Calcutta") == "Asia/Calcutta"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "+09:00",
        "-05:00",
        "KST",
        "Mars/Phobos",
        "../Asia/Seoul",
        "Asia/Seoul/..",
        "/Asia/Seoul",
        "Asia/Seoul/",
        "Asia\\Seoul",
        "Asia Seoul",
        "Asia/Seoul\x00",
        "Asia/Seoul\nUTC",
        "A" * 65,
    ],
)
def test_validate_timezone_rejects_invalid_identifiers(value: str) -> None:
    with pytest.raises(ValueError, match="timezone must be a valid IANA timezone"):
        validate_timezone(value)


def test_install_config_round_trips_and_excludes_unrelated_data(tmp_path: Path) -> None:
    path = tmp_path / "deploy" / "config.yaml"
    config = _config()
    write_install_config(path, config)

    loaded = load_install_config(path)
    assert loaded == config
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(raw) == {"schema_version", "server", "providers", "file_storage"}
    assert raw["schema_version"] == 1
    assert raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": DEFAULT_ROOT_DIR,
    }
    assert raw["server"]["postgres_host"] == "db.example.test"
    assert raw["server"]["postgres_port"] == 5432
    assert raw["server"]["postgres_database"] == "pda"
    assert raw["server"]["postgres_username"] == "owner"
    assert raw["server"]["postgres_password"] == "db-secret"
    assert "postgres_dsn" not in raw["server"]
    assert "redis_url" not in raw["server"]
    assert raw["providers"][0]["api_key"] == SECRET
    for forbidden in ("characters", "voice", "memory", "experience", "personal"):
        assert forbidden not in raw
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_install_config_loads_capture_retention_defaults_on_existing_yaml(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = load_install_config(path)
    assert loaded.server.capture_retention_default_days == 7
    assert loaded.server.capture_retention_min_days == 1
    assert loaded.server.capture_retention_max_days == 30

    round_trip = tmp_path / "round-trip.yaml"
    write_install_config(round_trip, loaded)
    assert load_install_config(round_trip) == loaded


def test_install_config_round_trips_allow_private_network_flag(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    config = _config().model_copy(
        update={"server": _server(allow_private_network=True)}
    )
    write_install_config(path, config)

    loaded = load_install_config(path)
    assert loaded.server.allow_private_network is True
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["allow_private_network"] is True

    legacy = tmp_path / "legacy.yaml"
    legacy.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                },
            }
        ),
        encoding="utf-8",
    )
    assert load_install_config(legacy).server.allow_private_network is False


def test_install_config_ignores_removed_mcp_http_allowlist_on_existing_yaml(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "mcp_http_allowlist": ["mcp.example.test"],
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = load_install_config(path)
    assert loaded.server.postgres_host == "db.example.test"

    rewritten = tmp_path / "rewritten.yaml"
    write_install_config(rewritten, loaded)
    raw = yaml.safe_load(rewritten.read_text(encoding="utf-8"))
    assert "mcp_http_allowlist" not in raw["server"]


def test_install_config_capture_retention_custom_values_round_trip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.yaml"
    config = _config().model_copy(
        update={
            "server": _server(
                capture_retention_default_days=5,
                capture_retention_min_days=2,
                capture_retention_max_days=10,
            )
        }
    )
    write_install_config(path, config)

    loaded = load_install_config(path)
    assert loaded == config
    assert loaded.server.capture_retention_default_days == 5
    assert loaded.server.capture_retention_min_days == 2
    assert loaded.server.capture_retention_max_days == 10
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["capture_retention_default_days"] == 5
    assert raw["server"]["capture_retention_min_days"] == 2
    assert raw["server"]["capture_retention_max_days"] == 10


@pytest.mark.parametrize(
    "overrides",
    [
        {"capture_retention_default_days": 0},
        {"capture_retention_min_days": 0},
        {"capture_retention_max_days": 0},
        {"capture_retention_default_days": 31},
        {"capture_retention_min_days": 5, "capture_retention_default_days": 4},
        {"capture_retention_min_days": 2, "capture_retention_default_days": 1},
        {
            "capture_retention_min_days": 1,
            "capture_retention_default_days": 7,
            "capture_retention_max_days": 6,
        },
    ],
)
def test_server_env_config_rejects_invalid_capture_retention_order(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        _server(**overrides)


def test_install_config_reports_distinct_errors_without_secret_values(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(InstallConfigError) as missing_error:
        load_install_config(missing)
    assert missing_error.value.code == "config_missing"

    corrupt = tmp_path / "corrupt.yaml"
    corrupt.write_text("server: [unterminated", encoding="utf-8")
    with pytest.raises(InstallConfigError) as corrupt_error:
        load_install_config(corrupt)
    assert corrupt_error.value.code == "config_corrupt"

    unsupported = tmp_path / "unsupported.yaml"
    unsupported.write_text(
        yaml.safe_dump({"schema_version": 99, "server": {}}), encoding="utf-8"
    )
    with pytest.raises(InstallConfigError) as version_error:
        load_install_config(unsupported)
    assert version_error.value.code == "unsupported_schema_version"

    missing_version = tmp_path / "missing-version.yaml"
    missing_version.write_text(
        yaml.safe_dump(
            {
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InstallConfigError) as missing_version_error:
        load_install_config(missing_version)
    assert missing_version_error.value.code == "invalid_config"
    assert missing_version_error.value.fields == [
        {"field": "schema_version", "message": "Field required"}
    ]

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": f"not a host {SECRET}",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "origin": "http://insecure.example.test",
                    "timezone": "Mars/Phobos",
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InstallConfigError) as invalid_error:
        load_install_config(invalid)
    assert invalid_error.value.code == "invalid_config"
    assert SECRET not in str(invalid_error.value)
    assert SECRET not in str(invalid_error.value.fields)
    fields = {item["field"] for item in invalid_error.value.fields}
    assert {
        "server.postgres_host",
        "server.origin",
        "server.timezone",
    } <= fields

    dsn_only = tmp_path / "dsn-only.yaml"
    dsn_only.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_dsn": "postgresql://owner:secret@db.example.test/pda"
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InstallConfigError) as dsn_error:
        load_install_config(dsn_only)
    assert dsn_error.value.code == "invalid_config"
    dsn_fields = {item["field"] for item in dsn_error.value.fields}
    assert "server.postgres_dsn" in dsn_fields


def test_install_config_validation_rejects_inconsistent_provider(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        InstallProviderConfig(
            provider_key="bad",
            adapter_type="openai_compatible",
            endpoint="https://llm.example.test/v1",
            capabilities=["decision"],
        )
    with pytest.raises(ValueError):
        InstallProviderConfig(
            provider_key="bad key",
            adapter_type="openai_compatible",
            endpoint="https://llm.example.test/v1",
        )
    rendered = render_install_yaml(_config())
    assert "schema_version: 1" in rendered
    assert "api_key:" in rendered


def test_install_config_write_failure_preserves_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("previous: content\n", encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError):
        write_install_config(path, _config())
    assert path.read_text(encoding="utf-8") == "previous: content\n"
    assert [item.name for item in tmp_path.iterdir()] == ["config.yaml"]


def test_install_config_invalid_render_preserves_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("previous: content\n", encoding="utf-8")
    monkeypatch.setattr(
        "pda_persistence.install_config.render_install_yaml",
        lambda _config: "schema_version: 2\n",
    )
    with pytest.raises(InstallConfigError) as error:
        write_install_config(path, _config())
    assert error.value.code == "invalid_config"
    assert path.read_text(encoding="utf-8") == "previous: content\n"


def test_server_env_config_validates_connection_fields() -> None:
    for overrides in (
        {"origin": "http://insecure.example.test"},
        {"origin": "https://example.test/path"},
        {"origin": "https://example.test:not-a-port"},
        {"timezone": "Mars/Phobos"},
        {"postgres_host": "bad host"},
        {"postgres_port": 0},
        {"postgres_port": 65536},
        {"postgres_database": ""},
        {"postgres_username": ""},
        {"postgres_sslmode": "sometimes"},
        {"redis_host": "redis.example.test", "redis_port": 0},
        {"redis_host": "redis.example.test", "redis_port": 65536},
        {"redis_host": "redis.example.test", "redis_db": -1},
        {"redis_username": "app_user"},
        {"redis_password": "secret"},
        {"context_capture_step_max_bytes": 63},
        {"context_capture_total_max_bytes": 2_147_483_648},
        {
            "context_capture_step_max_bytes": 1024,
            "context_capture_total_max_bytes": 512,
        },
    ):
        with pytest.raises(ValueError):
            _server(**overrides)
    config = _server(
        redis_host="redis.example.test",
        redis_port=6380,
        redis_username="app_user",
        redis_password="redis-secret",
        redis_db=2,
        redis_tls=True,
    )
    assert config.redis_host == "redis.example.test"
    assert config.redis_port == 6380
    assert config.redis_username == "app_user"
    assert config.redis_password == "redis-secret"
    assert config.redis_db == 2
    assert config.redis_tls is True


def test_install_config_round_trips_capture_limits(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    config = InstallConfig(
        schema_version=1,
        server=_server(
            context_capture_step_max_bytes=1024,
            context_capture_total_max_bytes=8192,
        ),
        providers=(),
    )
    write_install_config(path, config)
    loaded = load_install_config(path)
    assert loaded == config
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["context_capture_step_max_bytes"] == 1024
    assert raw["server"]["context_capture_total_max_bytes"] == 8192


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_prepare_chat_smoke_secrets_are_owner_only(tmp_path: Path) -> None:
    directory = tmp_path / ".smoke-secrets"
    _prepare_smoke_secrets(directory)

    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert {item.name for item in directory.iterdir()} == SMOKE_SECRET_FILES
    for name in SMOKE_SECRET_FILES:
        path = directory / name
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_prepare_chat_smoke_secrets_creates_files_and_refuses_existing(
    tmp_path: Path,
) -> None:
    directory = tmp_path / ".smoke-secrets"
    _prepare_smoke_secrets(directory)

    assert {item.name for item in directory.iterdir()} == SMOKE_SECRET_FILES
    previous = {
        name: (directory / name).read_text(encoding="utf-8")
        for name in SMOKE_SECRET_FILES
    }
    with pytest.raises(FileExistsError):
        _prepare_smoke_secrets(directory)
    assert {
        name: (directory / name).read_text(encoding="utf-8")
        for name in SMOKE_SECRET_FILES
    } == previous


_LOGGING_DEFAULTS: dict[str, object] = {
    "level": "info",
    "component_levels": {},
    "third_party_levels": {},
    "format": "console",
    "timestamp_format": "iso8601",
    "timezone": None,
    "file": None,
    "max_bytes": 10 * 1024 * 1024,
    "backup_count": 5,
    "retention_days": None,
    "max_field_length": 2048,
    "max_line_bytes": 16384,
    "sampling": "off",
    "chat_logging": False,
    "log_user_messages": False,
    "log_assistant_responses": False,
    "log_tool_io": False,
    "tool_io_scope": "off",
    "log_raw_model_jsonc": False,
    "log_stream_frames": False,
    "log_network_metadata": False,
    "content_file": None,
}
_CONTENT_TOGGLES = (
    "chat_logging",
    "log_user_messages",
    "log_assistant_responses",
    "log_tool_io",
    "log_raw_model_jsonc",
    "log_stream_frames",
    "log_network_metadata",
)


def test_normalize_server_logging_mapping_migrates_legacy_keys() -> None:
    raw_server = {
        "postgres_host": "db.example.test",
        "chat_logging": True,
        "log_file": "deploy/logs/server.log",
        "log_max_bytes": 2048,
        "log_backup_count": 3,
    }
    original = copy.deepcopy(raw_server)

    normalized = normalize_server_logging_mapping(raw_server)

    assert raw_server == original
    for legacy_key in ("chat_logging", "log_file", "log_max_bytes", "log_backup_count"):
        assert legacy_key not in normalized
    assert normalized["postgres_host"] == "db.example.test"
    logging = normalized["logging"]
    assert logging["chat_logging"] is True
    assert logging["file"] == "deploy/logs/server.log"
    assert logging["max_bytes"] == 2048
    assert logging["backup_count"] == 3
    assert logging["level"] == "info"
    assert logging["log_user_messages"] is False


def test_normalize_server_logging_mapping_prefers_new_keys_over_legacy() -> None:
    raw_server = {
        "logging": {
            "chat_logging": False,
            "file": "deploy/logs/new.log",
            "max_bytes": 4096,
            "backup_count": 7,
        },
        "chat_logging": True,
        "log_file": "deploy/logs/old.log",
        "log_max_bytes": 1024,
        "log_backup_count": 1,
    }
    original = copy.deepcopy(raw_server)

    normalized = normalize_server_logging_mapping(raw_server)

    assert raw_server == original
    for legacy_key in ("chat_logging", "log_file", "log_max_bytes", "log_backup_count"):
        assert legacy_key not in normalized
    logging = normalized["logging"]
    assert logging["chat_logging"] is False
    assert logging["file"] == "deploy/logs/new.log"
    assert logging["max_bytes"] == 4096
    assert logging["backup_count"] == 7


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_normalize_server_logging_mapping_maps_blank_legacy_log_file_to_none(
    blank: str,
) -> None:
    normalized = normalize_server_logging_mapping({"log_file": blank})

    assert "log_file" not in normalized
    assert normalized["logging"]["file"] is None


def test_normalize_server_logging_mapping_derives_debug_level_from_debug_flag() -> None:
    normalized = normalize_server_logging_mapping({"debug": True})

    assert normalized["debug"] is True
    assert normalized["logging"]["level"] == "debug"


@pytest.mark.parametrize("level", ["warning", "info"])
def test_normalize_server_logging_mapping_keeps_explicit_level_with_debug_flag(
    level: str,
) -> None:
    normalized = normalize_server_logging_mapping(
        {"debug": True, "logging": {"level": level}}
    )

    assert normalized["debug"] is True
    assert normalized["logging"]["level"] == level


def test_normalize_server_logging_mapping_treats_null_logging_as_absent() -> None:
    normalized = normalize_server_logging_mapping({"logging": None})

    assert normalized["logging"] == _LOGGING_DEFAULTS


def test_normalize_server_logging_mapping_fills_complete_defaults_off() -> None:
    normalized = normalize_server_logging_mapping({})
    logging = normalized["logging"]

    assert logging == _LOGGING_DEFAULTS
    for toggle in _CONTENT_TOGGLES:
        assert logging[toggle] is False
    assert logging["tool_io_scope"] == "off"
    assert logging["sampling"] == "off"


def test_normalize_install_config_mapping_is_pure_and_preserves_other_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_data: dict[str, object] = {
        "schema_version": 1,
        "server": {
            "postgres_host": "db.example.test",
            "chat_logging": True,
            "log_file": "   ",
        },
        "providers": [{"provider_key": "primary"}],
        "notifications": {"enabled": False},
    }
    original = copy.deepcopy(raw_data)

    def fail_io(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("normalization must not perform file IO")

    monkeypatch.setattr(builtins, "open", fail_io)
    monkeypatch.setattr(os, "open", fail_io)
    monkeypatch.setattr(Path, "read_text", fail_io)
    monkeypatch.setattr(Path, "write_text", fail_io)

    normalized = normalize_install_config_mapping(raw_data)

    assert raw_data == original
    assert set(normalized) == {"schema_version", "server", "providers", "notifications"}
    assert normalized["schema_version"] == 1
    assert normalized["providers"] == [{"provider_key": "primary"}]
    assert normalized["notifications"] == {"enabled": False}
    server = normalized["server"]
    assert server["postgres_host"] == "db.example.test"
    assert "chat_logging" not in server
    assert "log_file" not in server
    assert server["logging"]["chat_logging"] is True
    assert server["logging"]["file"] is None
    for toggle in _CONTENT_TOGGLES:
        if toggle != "chat_logging":
            assert server["logging"][toggle] is False


def test_normalize_install_config_mapping_preserves_non_mapping_server() -> None:
    raw_data = {"schema_version": 1, "server": "not-a-mapping", "providers": []}

    normalized = normalize_install_config_mapping(raw_data)

    assert normalized == raw_data
    assert normalized is not raw_data


@pytest.mark.parametrize(
    "logging_value",
    [
        {"unknown_key": True},
        {"level": "verbose"},
        {"max_bytes": "not-an-int"},
        {"max_bytes": 1},
        {"backup_count": -1},
        {"chat_logging": {"nested": True}},
        {"component_levels": {"unknown_component": "debug"}},
    ],
)
def test_normalize_server_logging_mapping_rejects_invalid_logging(
    logging_value: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        normalize_server_logging_mapping({"logging": logging_value})


@pytest.mark.parametrize("logging_value", [[], 1, "info"])
def test_normalize_server_logging_mapping_rejects_non_mapping_logging(
    logging_value: object,
) -> None:
    with pytest.raises(ValueError):
        normalize_server_logging_mapping({"logging": logging_value})


def _raw_install_data(**server_overrides: object) -> dict[str, object]:
    server: dict[str, object] = {
        "postgres_host": "db.example.test",
        "postgres_port": 5432,
        "postgres_database": "pda",
        "postgres_username": "owner",
        "postgres_password": "db-secret",
        "origin": "https://companion.example.test",
        "timezone": "Asia/Seoul",
    }
    server.update(server_overrides)
    return {"schema_version": 1, "server": server}


def test_normalized_install_yaml_round_trip_preserves_nested_logging(
    tmp_path: Path,
) -> None:
    logging_values: dict[str, object] = {
        "level": "debug",
        "component_levels": {"api": "debug", "worker": "warning"},
        "third_party_levels": {"httpx": "warning"},
        "format": "json",
        "timestamp_format": "iso8601",
        "timezone": "Europe/Berlin",
        "file": "deploy/logs/server.log",
        "max_bytes": 4096,
        "backup_count": 3,
        "retention_days": 14,
        "max_field_length": 512,
        "max_line_bytes": 1024,
        "sampling": 0.25,
        "chat_logging": True,
        "log_user_messages": True,
        "log_assistant_responses": True,
        "log_tool_io": True,
        "tool_io_scope": "both",
        "log_raw_model_jsonc": True,
        "log_stream_frames": True,
        "log_network_metadata": True,
        "content_file": "deploy/logs/content.log",
    }
    raw_data = _raw_install_data(logging=logging_values)

    rendered = render_normalized_install_yaml(raw_data)
    rendered_raw = yaml.safe_load(rendered)
    assert rendered_raw["server"]["logging"] == logging_values

    path = tmp_path / "deploy" / "config.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(rendered, encoding="utf-8")

    loaded = parse_normalized_install_yaml(path.read_text(encoding="utf-8"))
    assert loaded == InstallConfig.model_validate(raw_data)
    assert load_install_config(path) == loaded
    logging = loaded.server.logging
    assert logging is not None
    assert logging.level == "debug"
    assert logging.component_levels == {"api": "debug", "worker": "warning"}
    assert logging.third_party_levels == {"httpx": "warning"}
    assert logging.format == "json"
    assert logging.timestamp_format == "iso8601"
    assert logging.timezone == "Europe/Berlin"
    assert logging.file == "deploy/logs/server.log"
    assert logging.max_bytes == 4096
    assert logging.backup_count == 3
    assert logging.retention_days == 14
    assert logging.max_field_length == 512
    assert logging.max_line_bytes == 1024
    assert logging.sampling == 0.25
    assert logging.chat_logging is True
    assert logging.log_user_messages is True
    assert logging.log_assistant_responses is True
    assert logging.log_tool_io is True
    assert logging.tool_io_scope == "both"
    assert logging.log_raw_model_jsonc is True
    assert logging.log_stream_frames is True
    assert logging.log_network_metadata is True
    assert logging.content_file == "deploy/logs/content.log"


def test_normalized_install_yaml_round_trip_migrates_legacy_logging(
    tmp_path: Path,
) -> None:
    raw_data = _raw_install_data(
        debug=True,
        chat_logging=True,
        log_file="   ",
        log_max_bytes=4096,
        log_backup_count=2,
    )

    rendered = render_normalized_install_yaml(raw_data)
    rendered_raw = yaml.safe_load(rendered)
    rendered_server = rendered_raw["server"]
    for legacy_key in ("chat_logging", "log_file", "log_max_bytes", "log_backup_count"):
        assert legacy_key not in rendered_server
    assert rendered_server["debug"] is True
    rendered_logging = rendered_server["logging"]
    assert rendered_logging["level"] == "debug"
    assert rendered_logging["chat_logging"] is True
    assert rendered_logging["file"] is None
    assert rendered_logging["max_bytes"] == 4096
    assert rendered_logging["backup_count"] == 2
    assert rendered_logging["log_user_messages"] is False
    assert rendered_logging["tool_io_scope"] == "off"
    assert rendered_logging["content_file"] is None

    path = tmp_path / "config.yaml"
    path.write_text(rendered, encoding="utf-8")
    loaded = parse_normalized_install_yaml(path.read_text(encoding="utf-8"))

    assert loaded.server.debug is True
    logging = loaded.server.logging
    assert logging is not None
    assert logging.level == "debug"
    assert logging.chat_logging is True
    assert logging.file is None
    assert logging.max_bytes == 4096
    assert logging.backup_count == 2
    assert logging.log_user_messages is False
    assert logging.tool_io_scope == "off"
    assert logging.content_file is None
    assert loaded.server.chat_logging is False
    assert loaded.server.log_file is None
    assert loaded.server.log_max_bytes == 10 * 1024 * 1024
    assert loaded.server.log_backup_count == 5


@pytest.mark.parametrize(
    "logging_value",
    [
        {"unknown_key": True},
        {"level": "verbose"},
        {"max_bytes": "not-an-int"},
        {"max_bytes": 1},
        {"backup_count": -1},
        {"chat_logging": {"nested": True}},
        {"component_levels": {"unknown_component": "debug"}},
        [],
        1,
        "info",
    ],
)
def test_normalized_install_yaml_rejects_invalid_logging(
    logging_value: object,
) -> None:
    raw_data = _raw_install_data(logging=logging_value)

    with pytest.raises(InstallConfigError) as render_error:
        render_normalized_install_yaml(raw_data)
    assert render_error.value.code == "invalid_config"

    yaml_text = yaml.safe_dump(raw_data, sort_keys=False)
    with pytest.raises(InstallConfigError) as parse_error:
        parse_normalized_install_yaml(yaml_text)
    assert parse_error.value.code == "invalid_config"


def test_normalized_install_yaml_rejects_unknown_server_key() -> None:
    raw_data = _raw_install_data(unknown_key=True)

    with pytest.raises(InstallConfigError) as render_error:
        render_normalized_install_yaml(raw_data)
    assert render_error.value.code == "invalid_config"

    with pytest.raises(InstallConfigError) as parse_error:
        parse_normalized_install_yaml(yaml.safe_dump(raw_data, sort_keys=False))
    assert parse_error.value.code == "invalid_config"


@pytest.mark.parametrize(
    "yaml_text",
    [
        "server: [unterminated",
        "- just\n- a list\n",
        "",
        "null\n",
        "42\n",
    ],
)
def test_parse_normalized_install_yaml_rejects_malformed_or_non_mapping(
    yaml_text: str,
) -> None:
    with pytest.raises(InstallConfigError) as error:
        parse_normalized_install_yaml(yaml_text)
    assert error.value.code == "config_corrupt"


def _write_legacy_install_config(path: Path, **server_overrides: object) -> str:
    text = yaml.safe_dump(
        _raw_install_data(**server_overrides), sort_keys=False
    )
    path.write_text(text, encoding="utf-8")
    return text


def test_boot_loader_backfills_legacy_logging_once_and_request_loader_never_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    original = _write_legacy_install_config(
        path,
        debug=True,
        chat_logging=True,
        log_file="",
        log_max_bytes=4096,
        log_backup_count=2,
    )

    request_loaded = load_install_config(path)
    assert request_loaded.server.chat_logging is True
    assert path.read_text(encoding="utf-8") == original
    assert not (tmp_path / "config.yaml.lock").exists()

    loaded = load_install_config_for_boot(path)
    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.level == "debug"
    assert logging_config.chat_logging is True
    assert logging_config.file is None
    assert logging_config.max_bytes == 4096
    assert logging_config.backup_count == 2
    assert logging_config.log_user_messages is False
    assert logging_config.content_file is None

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    server = raw["server"]
    for legacy_key in ("chat_logging", "log_file", "log_max_bytes", "log_backup_count"):
        assert legacy_key not in server
    assert server["debug"] is True
    assert server["logging"] == {
        **_LOGGING_DEFAULTS,
        "level": "debug",
        "chat_logging": True,
        "max_bytes": 4096,
        "backup_count": 2,
    }
    normalized_text = path.read_text(encoding="utf-8")

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("second boot must not rewrite the YAML")

    monkeypatch.setattr(install_config_module, "_atomic_replace_text", fail_write)
    assert load_install_config_for_boot(path) == loaded
    assert path.read_text(encoding="utf-8") == normalized_text


def test_boot_loader_uses_advisory_lock_fsync_and_atomic_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(path, log_max_bytes=4096)
    lock_calls: list[int] = []
    unlock_calls: list[int] = []
    fsync_calls: list[int] = []
    replace_calls: list[tuple[Path, Path]] = []
    original_try_lock = install_config_module._try_lock_descriptor
    original_release = install_config_module._release_descriptor_lock
    original_fsync = os.fsync
    original_replace = os.replace

    def try_lock(descriptor: int) -> None:
        lock_calls.append(descriptor)
        original_try_lock(descriptor)

    def release(descriptor: int) -> None:
        unlock_calls.append(descriptor)
        original_release(descriptor)

    def fsync(descriptor: int) -> None:
        fsync_calls.append(descriptor)
        original_fsync(descriptor)

    def replace(source: Path, target: Path) -> None:
        replace_calls.append((source, target))
        original_replace(source, target)

    monkeypatch.setattr(install_config_module, "_try_lock_descriptor", try_lock)
    monkeypatch.setattr(install_config_module, "_release_descriptor_lock", release)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)

    load_install_config_for_boot(path)

    assert len(lock_calls) == 1
    assert len(unlock_calls) == 1
    assert len(fsync_calls) >= 1
    assert len(replace_calls) == 1
    source, target = replace_calls[0]
    assert target == path
    assert source.parent == tmp_path
    assert source.name.startswith(".config.yaml.")
    assert source.name.endswith(".tmp")
    assert not source.exists()
    assert (tmp_path / "config.yaml.lock").exists()
    assert not [item for item in tmp_path.iterdir() if item.suffix == ".tmp"]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_boot_loader_rereads_install_yaml_inside_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(path, log_max_bytes=2048)
    original_acquire = install_config_module._acquire_descriptor_lock
    updated = _raw_install_data(
        log_file="deploy/logs/latest.log",
        log_max_bytes=8192,
        log_backup_count=4,
    )

    def acquire_and_rewrite(descriptor: int) -> None:
        original_acquire(descriptor)
        path.write_text(
            yaml.safe_dump(updated, sort_keys=False), encoding="utf-8"
        )

    monkeypatch.setattr(
        install_config_module, "_acquire_descriptor_lock", acquire_and_rewrite
    )

    loaded = load_install_config_for_boot(path)

    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.file == "deploy/logs/latest.log"
    assert logging_config.max_bytes == 8192
    assert logging_config.backup_count == 4
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["logging"]["max_bytes"] == 8192
    assert raw["server"]["logging"]["file"] == "deploy/logs/latest.log"


@pytest.mark.parametrize(
    ("reason", "error"),
    [
        (
            "permission_denied",
            PermissionError(errno.EACCES, "synthetic-secret-denied"),
        ),
        ("read_only_fs", OSError(errno.EROFS, "synthetic-secret-read-only")),
        ("write_failed", OSError("synthetic-secret-disk-full")),
    ],
)
def test_boot_loader_write_failures_degrade_to_in_memory_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: str,
    error: OSError,
) -> None:
    path = tmp_path / "config.yaml"
    original = _write_legacy_install_config(path, log_max_bytes=4096)

    def fail_replace(_source: Path, _target: Path) -> None:
        raise error

    monkeypatch.setattr(os, "replace", fail_replace)
    with caplog.at_level(logging.WARNING):
        loaded = load_install_config_for_boot(path)

    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.max_bytes == 4096
    assert path.read_text(encoding="utf-8") == original
    assert "logging_config_backfill_skipped" in caplog.text
    assert f"reason={reason}" in caplog.text
    assert "filename=config.yaml" in caplog.text
    assert str(path) not in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "synthetic-secret" not in caplog.text
    assert not [item for item in tmp_path.iterdir() if item.suffix == ".tmp"]


def test_boot_loader_lock_failure_degrades_without_failing_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "config.yaml"
    original = _write_legacy_install_config(path, log_max_bytes=4096)

    def fail_lock(_descriptor: int) -> None:
        raise OSError(errno.EINVAL, "synthetic-secret-lock-failed")

    monkeypatch.setattr(install_config_module, "_try_lock_descriptor", fail_lock)
    with caplog.at_level(logging.WARNING):
        loaded = load_install_config_for_boot(path)

    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.max_bytes == 4096
    assert path.read_text(encoding="utf-8") == original
    assert "logging_config_backfill_skipped" in caplog.text
    assert "reason=lock_failed" in caplog.text
    assert "filename=config.yaml" in caplog.text
    assert str(path) not in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "synthetic-secret" not in caplog.text


def test_boot_loader_raises_same_config_errors_as_load_install_config(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.yaml"
    corrupt = tmp_path / "corrupt.yaml"
    corrupt.write_text("server: [unterminated", encoding="utf-8")
    unsupported = tmp_path / "unsupported.yaml"
    unsupported.write_text(
        yaml.safe_dump({"schema_version": 99, "server": {}}), encoding="utf-8"
    )
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        yaml.safe_dump(
            _raw_install_data(origin="http://insecure.example.test"),
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    invalid_logging = tmp_path / "invalid-logging.yaml"
    invalid_logging.write_text(
        yaml.safe_dump(
            _raw_install_data(logging={"unknown_key": True}), sort_keys=False
        ),
        encoding="utf-8",
    )
    cases = [
        (missing, "config_missing"),
        (corrupt, "config_corrupt"),
        (unsupported, "unsupported_schema_version"),
        (invalid, "invalid_config"),
        (invalid_logging, "invalid_config"),
    ]
    for path, expected_code in cases:
        with pytest.raises(InstallConfigError) as request_error:
            load_install_config(path)
        with pytest.raises(InstallConfigError) as boot_error:
            load_install_config_for_boot(path)
        assert request_error.value.code == expected_code
        assert boot_error.value.code == expected_code


def test_boot_loader_concurrent_threads_backfill_without_corruption(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(
        path,
        debug=True,
        chat_logging=True,
        log_max_bytes=4096,
    )
    workers = 8
    barrier = threading.Barrier(workers)

    def boot(_index: int) -> InstallConfig:
        barrier.wait(timeout=10)
        return load_install_config_for_boot(path)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(boot, range(workers)))

    first = results[0]
    assert all(result == first for result in results)
    logging_config = first.server.logging
    assert logging_config is not None
    assert logging_config.level == "debug"
    assert logging_config.chat_logging is True
    assert logging_config.max_bytes == 4096
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["logging"] == {
        **_LOGGING_DEFAULTS,
        "level": "debug",
        "chat_logging": True,
        "max_bytes": 4096,
    }
    assert "chat_logging" not in raw["server"]
    assert load_install_config(path) == first
    assert not [item for item in tmp_path.iterdir() if item.suffix == ".tmp"]


def test_boot_loader_does_not_rewrite_yaml_after_write_install_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    config = InstallConfig(
        schema_version=1,
        server=_server(
            logging=ServerLoggingConfig(
                level="debug",
                file="deploy/logs/server.log",
                max_bytes=4096,
                backup_count=2,
                chat_logging=True,
            )
        ),
        providers=(),
    )
    write_install_config(path, config)
    original = path.read_text(encoding="utf-8")

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise AssertionError(
            "boot after write_install_config must not rewrite the YAML"
        )

    monkeypatch.setattr(install_config_module, "_atomic_replace_text", fail_write)

    loaded = load_install_config_for_boot(path)

    assert loaded == config
    assert path.read_text(encoding="utf-8") == original


def test_boot_loader_backfills_partial_logging_section_with_defaults(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(path, logging={"level": "warning"})

    loaded = load_install_config_for_boot(path)

    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.level == "warning"
    assert logging_config.chat_logging is False
    assert logging_config.max_bytes == _LOGGING_DEFAULTS["max_bytes"]
    assert logging_config.backup_count == _LOGGING_DEFAULTS["backup_count"]
    assert logging_config.log_user_messages is False
    assert logging_config.tool_io_scope == "off"
    assert logging_config.content_file is None
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["logging"] == {
        **_LOGGING_DEFAULTS,
        "level": "warning",
    }


def test_boot_loader_lock_open_failure_degrades_without_failing_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "config.yaml"
    original = _write_legacy_install_config(path, log_max_bytes=4096)
    lock_path = path.with_name(f"{path.name}.lock")
    original_open = os.open

    def fail_lock_open(
        file: str | os.PathLike[str],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if Path(file) == lock_path:
            raise PermissionError(errno.EACCES, "synthetic-secret-denied")
        return original_open(file, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", fail_lock_open)
    with caplog.at_level(logging.WARNING):
        loaded = load_install_config_for_boot(path)

    logging_config = loaded.server.logging
    assert logging_config is not None
    assert logging_config.max_bytes == 4096
    assert path.read_text(encoding="utf-8") == original
    assert "logging_config_backfill_skipped" in caplog.text
    assert "reason=permission_denied" in caplog.text
    assert "filename=config.yaml" in caplog.text
    assert str(path) not in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "synthetic-secret" not in caplog.text


def test_load_install_config_for_boot_legacy_log_file_populates_resolved_logging(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(
        path,
        log_file="deploy/logs/server.log",
        log_max_bytes=4096,
        log_backup_count=3,
        chat_logging=True,
    )

    install = load_install_config_for_boot(path)

    assert install is not None
    resolved = install.server.resolved_logging
    assert resolved.file == "deploy/logs/server.log"
    assert resolved.max_bytes == 4096
    assert resolved.backup_count == 3
    assert resolved.chat_logging is True


def test_install_config_defaults_file_storage_when_missing(tmp_path: Path) -> None:
    path = tmp_path / "legacy.yaml"
    path.write_text(
        yaml.safe_dump(_raw_install_data(), sort_keys=False), encoding="utf-8"
    )

    loaded = load_install_config(path)

    assert loaded.schema_version == 1
    assert loaded.file_storage == SystemFileIOConfig()
    assert isinstance(loaded.file_storage, SystemFileIOConfig)
    assert loaded.file_storage.adapter_type == "system_file_io"
    assert loaded.file_storage.root_dir == DEFAULT_ROOT_DIR


def test_install_config_round_trips_file_storage(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    root = tmp_path / "files"
    config = InstallConfig(
        schema_version=1,
        server=_server(),
        providers=(),
        file_storage=SystemFileIOConfig(root_dir=str(root)),
    )

    write_install_config(path, config)

    loaded = load_install_config(path)
    assert loaded == config
    assert isinstance(loaded.file_storage, SystemFileIOConfig)
    assert loaded.file_storage.root_dir == str(root)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": str(root),
    }


def test_normalized_install_yaml_preserves_file_storage() -> None:
    raw_data = _raw_install_data()
    raw_data["file_storage"] = {
        "adapter_type": "system_file_io",
        "root_dir": "  ./data/files  ",
    }

    rendered = render_normalized_install_yaml(raw_data)
    rendered_raw = yaml.safe_load(rendered)
    assert rendered_raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": "./data/files",
    }

    loaded = parse_normalized_install_yaml(rendered)
    assert isinstance(loaded.file_storage, SystemFileIOConfig)
    assert loaded.file_storage.root_dir == "./data/files"


def test_boot_loader_backfill_records_default_file_storage(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    _write_legacy_install_config(path, log_max_bytes=4096)

    loaded = load_install_config_for_boot(path)

    assert loaded.file_storage == SystemFileIOConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["file_storage"] == {
        "adapter_type": "system_file_io",
        "root_dir": DEFAULT_ROOT_DIR,
    }


@pytest.mark.parametrize(
    "file_storage",
    [
        {"adapter_type": "s3_compatible"},
        {"adapter_type": "unknown"},
        {"adapter_type": "system_file_io", "endpoint": "https://s3.test"},
        {"adapter_type": "system_file_io", "root_dir": ""},
        {"adapter_type": "system_file_io", "root_dir": "   "},
        {"adapter_type": "system_file_io", "root_dir": "a" * 4097},
        {"root_dir": "files", "unknown_key": True},
        [],
    ],
)
def test_install_config_rejects_invalid_file_storage(file_storage: object) -> None:
    raw_data = _raw_install_data()
    raw_data["file_storage"] = file_storage

    with pytest.raises(InstallConfigError) as error:
        parse_normalized_install_yaml(yaml.safe_dump(raw_data, sort_keys=False))

    assert error.value.code == "invalid_config"
    assert any(item["field"].startswith("file_storage") for item in error.value.fields)


def test_install_config_file_storage_error_never_echoes_input() -> None:
    secret = "sk-file-storage-secret-value"
    raw_data = _raw_install_data()
    raw_data["file_storage"] = {"adapter_type": secret}

    with pytest.raises(InstallConfigError) as error:
        parse_normalized_install_yaml(yaml.safe_dump(raw_data, sort_keys=False))

    assert error.value.code == "invalid_config"
    assert secret not in str(error.value)
    assert secret not in str(error.value.fields)
    assert "file_storage" in {item["field"] for item in error.value.fields}


@pytest.mark.parametrize("root_dir", ["files\x00dir", "files\ndir", "files\x7fdir"])
def test_install_config_rejects_control_characters_in_file_storage_root_dir(
    root_dir: str,
) -> None:
    raw_data = _raw_install_data()
    raw_data["file_storage"] = {
        "adapter_type": "system_file_io",
        "root_dir": root_dir,
    }

    with pytest.raises(InstallConfigError) as error:
        parse_normalized_install_yaml(yaml.safe_dump(raw_data, sort_keys=False))

    assert error.value.code == "invalid_config"
    assert [item["field"] for item in error.value.fields] == [
        "file_storage.system_file_io.root_dir"
    ]
    assert all(root_dir not in item["message"] for item in error.value.fields)

    with pytest.raises(ValidationError):
        SystemFileIOConfig(root_dir=root_dir)


def _s3_file_storage_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "adapter_type": "s3_compatible",
        "endpoint": "https://s3.example.test:9443",
        "bucket": "pda-files",
        "access_key_id": "access-key-id",
        "secret_access_key": "s3-secret-value",
    }
    data.update(overrides)
    return data


def test_install_config_loads_s3_file_storage_defaults_and_round_trips(
    tmp_path: Path,
) -> None:
    raw_data = _raw_install_data()
    raw_data["file_storage"] = {
        "adapter_type": "s3_compatible",
        "endpoint": "https://s3.example.test:9443",
        "bucket": "pda-files",
        "access_key_id": "access-key-id",
        "secret_access_key": "s3-secret-value",
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw_data, sort_keys=False), encoding="utf-8")

    loaded = load_install_config(path)

    file_storage = loaded.file_storage
    assert isinstance(file_storage, S3CompatibleConfig)
    assert file_storage.endpoint == "https://s3.example.test:9443"
    assert file_storage.bucket == "pda-files"
    assert file_storage.access_key_id == "access-key-id"
    assert file_storage.secret_access_key == "s3-secret-value"
    assert file_storage.region == "us-east-1"
    assert file_storage.prefix == "pda"
    assert file_storage.path_style is False
    assert file_storage.timeout_seconds == 30.0
    assert file_storage.connect_timeout_seconds == 5.0

    output = tmp_path / "round-trip.yaml"
    write_install_config(output, loaded)
    assert load_install_config(output) == loaded
    raw = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert raw["file_storage"] == {
        "adapter_type": "s3_compatible",
        "endpoint": "https://s3.example.test:9443",
        "region": "us-east-1",
        "bucket": "pda-files",
        "prefix": "pda",
        "access_key_id": "access-key-id",
        "secret_access_key": "s3-secret-value",
        "path_style": False,
        "timeout_seconds": 30.0,
        "connect_timeout_seconds": 5.0,
    }


def test_install_config_round_trips_s3_secret_with_yaml_special_characters(
    tmp_path: Path,
) -> None:
    secret = "p@ss:word#1 & 'single' \"double\" [x] {y} %*!|>`\\?,"
    raw_data = _raw_install_data()
    raw_data["file_storage"] = _s3_file_storage_data(
        secret_access_key=secret,
        prefix="tenant/files",
        path_style=True,
        timeout_seconds=12.5,
        connect_timeout_seconds=2.5,
    )

    rendered = render_normalized_install_yaml(raw_data)
    rendered_raw = yaml.safe_load(rendered)
    assert rendered_raw["file_storage"]["secret_access_key"] == secret

    loaded = parse_normalized_install_yaml(rendered)
    assert isinstance(loaded.file_storage, S3CompatibleConfig)
    assert loaded.file_storage.secret_access_key == secret
    assert loaded.file_storage.prefix == "tenant/files"
    assert loaded.file_storage.path_style is True
    assert loaded.file_storage.timeout_seconds == 12.5
    assert loaded.file_storage.connect_timeout_seconds == 2.5

    path = tmp_path / "config.yaml"
    write_install_config(path, loaded)
    reloaded = load_install_config(path)
    assert reloaded == loaded
    assert isinstance(reloaded.file_storage, S3CompatibleConfig)
    assert reloaded.file_storage.secret_access_key == secret


@pytest.mark.parametrize(
    ("file_storage", "expected_field"),
    [
        (
            _s3_file_storage_data(adapter_type="system_file_io"),
            "file_storage.system_file_io.endpoint",
        ),
        (
            _s3_file_storage_data(root_dir="/tmp/files"),
            "file_storage.s3_compatible.root_dir",
        ),
        (
            _s3_file_storage_data(allow_private_network=True),
            "file_storage.s3_compatible.allow_private_network",
        ),
        (
            _s3_file_storage_data(unknown_key=True),
            "file_storage.s3_compatible.unknown_key",
        ),
        (
            {k: v for k, v in _s3_file_storage_data().items() if k != "endpoint"},
            "file_storage.s3_compatible.endpoint",
        ),
        (
            {k: v for k, v in _s3_file_storage_data().items() if k != "bucket"},
            "file_storage.s3_compatible.bucket",
        ),
        (
            {k: v for k, v in _s3_file_storage_data().items() if k != "access_key_id"},
            "file_storage.s3_compatible.access_key_id",
        ),
        (
            {
                k: v
                for k, v in _s3_file_storage_data().items()
                if k != "secret_access_key"
            },
            "file_storage.s3_compatible.secret_access_key",
        ),
        (
            _s3_file_storage_data(endpoint="ftp://127.0.0.1:9000"),
            "file_storage.s3_compatible.endpoint",
        ),
        (
            _s3_file_storage_data(secret_access_key="s3-secret\x00value"),
            "file_storage.s3_compatible.secret_access_key",
        ),
        (
            {**_s3_file_storage_data(), "adapter_type": "unknown"},
            "file_storage",
        ),
    ],
)
def test_install_config_rejects_invalid_s3_file_storage_without_echoing_secret(
    tmp_path: Path,
    file_storage: dict[str, object],
    expected_field: str,
) -> None:
    raw_data = _raw_install_data()
    raw_data["file_storage"] = file_storage
    yaml_text = yaml.safe_dump(raw_data, sort_keys=False)

    with pytest.raises(InstallConfigError) as parse_error:
        parse_normalized_install_yaml(yaml_text)
    with pytest.raises(InstallConfigError) as render_error:
        render_normalized_install_yaml(raw_data)
    path = tmp_path / "invalid.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    with pytest.raises(InstallConfigError) as load_error:
        load_install_config(path)

    secret_value = file_storage.get("secret_access_key")
    for error in (parse_error.value, render_error.value, load_error.value):
        assert error.code == "invalid_config"
        fields = {item["field"] for item in error.fields}
        assert any(
            field == expected_field or field.startswith(f"{expected_field}.")
            for field in fields
        )
        if isinstance(secret_value, str):
            assert secret_value not in str(error)
            assert secret_value not in str(error.fields)
